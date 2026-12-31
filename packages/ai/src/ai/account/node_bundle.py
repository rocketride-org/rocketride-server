# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
A custom node's bundle: its packages, prepared once when it is published.

A node runs in a container of its own, a box, that installs nothing: the server sends it an archive of the node's
files and unpacked packages (``ai/nodebox/bundle.py``). The archive is made at upload by a box too, so nothing of an
uploaded node is resolved or run in the server. That box has no owner and gets no key.

What came out is the version's ``box`` field:

    route     'light': a box of its own runs the node. 'whole': a container runs its whole pipeline, engine included
    reasons   why it is 'whole', in words for the author
    sha256, size, hooks   the archive's digest and size, and the hooks the node's class defines ('light' only)

A version without the field was published by a server that starts no boxes, and runs as it did then. The archive is
stored beside the version's package, so deleting the version deletes both.
"""

import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
import socket
import tempfile
import threading
import uuid
import zipfile
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Set, Tuple

from rocketlib import debug, warning

from ai.common.node_packages import NodePackageInvalid, content_digest, pack

from .node_deploy import PACKAGE_FILE, _read_requirement_files, package_path

BUNDLE_FILE = 'bundle-amd64.rrbox'

#: Seconds a whole build may take, the start of its box included
BUILD_SECONDS = 420

#: The most builds of this server at once; one more waits, inside its BUILD_SECONDS
MAX_BUILDS = 3

#: Seconds a box that was killed gets to be seen as ended
_END_SECONDS = 30

#: The largest archive taken from a build box: the packages' cap and the largest node, neither compressed
MAX_BUNDLE_BYTES = 600 * 1024 * 1024

#: The piece a file crosses the link in, and the largest part of a frame read from a build box
_PIECE = 1024 * 1024
_MAX_READ = 4 * _PIECE

_AGAIN = 'Nothing was added. Upload it again in a few minutes'

#: The orgs with a build under way
_building: Set[str] = set()
_slots: Optional[asyncio.Semaphore] = None
_base: Optional[Dict[str, str]] = None
#: The node versions that were said to run with their whole pipeline, since their bundle is for another image
_moved: Set[Tuple[Any, Any]] = set()


class BundleUnavailable(RuntimeError):
    """The build did not take place, for no fault of the node."""


def is_light(node: Dict[str, Any]) -> bool:
    """
    Whether a node version runs in a box of its own.

    Not one whose bundle was made for another base image: a box of this server's would refuse it. It runs with
    the whole pipeline, from its package, until it is uploaded again.
    """
    box = node.get('box')
    if not isinstance(box, dict) or box.get('route') != 'light':
        return False
    made_for, image = box.get('base'), _image_base()
    if not isinstance(made_for, dict) or not image:  # published before this was kept, or no list to compare with
        return True
    if all(image.get(name) == found for name, found in made_for.items()):
        return True
    version = node.get('nodeId'), node.get('version')
    if version not in _moved:  # said once: nothing else tells why it now counts as a whole pipeline
        _moved.add(version)
        warning(
            f'[custom-node] {version[0]} version {version[1]} was prepared for another box image: it runs with its '
            'whole pipeline until it is uploaded again'
        )
    return False


def _image_base() -> Dict[str, str]:
    """The packages of this version's box image, name to version (``nodebox/base-freeze.txt``); none where it is not kept."""
    global _base
    if _base is None:
        from ai.nodebox import bundle

        try:
            _base = bundle.read_base(os.path.join(os.path.dirname(bundle.__file__), 'base-freeze.txt'))
        except OSError:
            _base = {}
    return _base


def split(published: Dict[str, Dict[str, Any]], boxes: bool) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    How one run's published nodes run.

    All in boxes, or none: a pipeline with one node that needs the whole-pipeline container runs there, and its
    other nodes with it.

    Args:
        published: The published nodes the run names, by provider.
        boxes: Whether this server can start boxes.

    Returns:
        ``(nodes, box_nodes)``: the ones the run's engine loads itself, and the ones it stands in for.
    """
    if boxes and all(is_light(node) for node in published.values()):
        return {}, dict(published)
    return dict(published), {}


def has_endpoint(module: str, data: bytes) -> bool:
    """Whether the package holds an IEndpoint: such a node runs with the whole pipeline, and nothing is built for it."""
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        return bool({f'{module}/IEndpoint.py', f'{module}/IEndpoint/__init__.py'} & set(package.namelist()))


def require_no_build(org_id: str) -> None:
    """
    Refuse while another upload of ``org_id`` is being built.

    Raises:
        BundleUnavailable: One is.
    """
    if org_id in _building:
        raise BundleUnavailable(f'Another node of your organization is being uploaded. {_AGAIN}')


async def build_bundle(
    launcher: Any, org_id: str, module: str, data: bytes, starting: Optional[Callable[[], None]] = None
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Build the bundle of an uploaded package, before anything of the version is stored.

    Args:
        launcher: The runtime of this server's custom nodes, or None without one.
        org_id: The uploading org; it has one build at a time.
        module: The node's folder name (``inspect_package``).
        data: The package, already checked by ``inspect_package``.
        starting: Called once, as the build's container is about to be asked for. A build that fails before
            it started nothing.

    Returns:
        ``(box, path)``: the version's ``box`` field, None on a server that starts no boxes; and for a 'light' node
        the archive, in a temporary file the caller removes.

    Raises:
        NodePackageInvalid: The node's packages cannot be prepared; the message is for the author.
        BundleUnavailable: The build did not take place.
    """
    global _slots
    if getattr(launcher, 'isolated', None) is not True:
        return None, None
    if has_endpoint(module, data):
        _refuse_moved(module, data)
        return _whole(['the node has an IEndpoint: it runs with the whole pipeline']), None
    require_no_build(org_id)
    _slots = _slots or asyncio.Semaphore(MAX_BUILDS)
    _building.add(org_id)
    path, kept = None, False
    try:
        handle, path = tempfile.mkstemp(suffix='.rrbox')
        os.close(handle)
        async with asyncio.timeout(BUILD_SECONDS):
            async with _slots:
                answer = await _in_a_box(launcher, module, data, path, starting)
        if answer['error']:
            raise NodePackageInvalid(answer['error'])
        if answer['unfit']:
            _refuse_moved(module, data)
            return _whole(answer['unfit']), None
        kept = True
        kept_fields = ('sha256', 'size', 'hooks', 'base')
        return {'route': 'light', 'reasons': [], **{name: answer[name] for name in kept_fields}}, path
    except TimeoutError:
        raise BundleUnavailable(
            f"Preparing the node's packages took over {BUILD_SECONDS} seconds. {_AGAIN}, or ask for fewer packages"
        ) from None
    finally:
        _building.discard(org_id)
        if path and not kept:
            os.remove(path)


def _whole(reasons: List[str]) -> Dict[str, Any]:
    return {'route': 'whole', 'reasons': reasons}


def _engine_base() -> Dict[str, str]:
    """The engine's own packages, name to version (rocketlib's base constraints); none where they are not compiled."""
    from depends import engine_cache_dir

    from ai.nodebox import bundle

    try:
        return bundle.read_base(os.path.join(engine_cache_dir(), 'base-constraints.txt'))
    except OSError:
        return {}


def _refuse_moved(module: str, data: bytes) -> None:
    """
    Refuse a node that runs with its whole pipeline and asks for another version of a package the engine holds.

    Its packages are installed there beside the engine's, whose versions are fixed: its pipeline would be refused
    as it starts. A package its overrides.txt names is left to that install, and so is a line with a marker.

    Raises:
        NodePackageInvalid: A requirement the engine's version of the package does not meet; names both.
    """
    try:
        from packaging.requirements import InvalidRequirement, Requirement
        from packaging.utils import canonicalize_name
    except ImportError:  # as rocketlib's depends: nothing to compare with, and the start still refuses it
        return

    def asked(text: bytes) -> List[Any]:
        found = []
        for line in text.decode('utf-8-sig', 'replace').splitlines():
            with contextlib.suppress(InvalidRequirement):
                found.append(Requirement(line.split('#', 1)[0].strip()))
        return found

    base, files = _engine_base(), _read_requirement_files(data, module)
    overridden = {canonicalize_name(wanted.name) for wanted in asked(files.pop('overrides.txt', b''))}
    for file, text in sorted(files.items()):
        for wanted in asked(text):
            name = canonicalize_name(wanted.name)
            if name not in base or name in overridden or wanted.marker:
                continue
            if not wanted.specifier.contains(base[name], prereleases=True):
                raise NodePackageInvalid(
                    f'{file}: {name} is part of the engine at version {base[name]}, and a node that runs with its '
                    f'whole pipeline cannot change it (asked: {wanted}). Remove the version, or use '
                    f'{name}=={base[name]}'
                )


async def _in_a_box(
    launcher: Any, module: str, data: bytes, path: str, starting: Optional[Callable[[], None]] = None
) -> Dict[str, Any]:
    """Start a build box, have it build, and end it, however that goes. The box's answer (``_checked``)."""
    from ai.modules.task.launcher.base import BoxSpec, finish_through_cancels
    from ai.nodebox import wire

    ours, theirs = await asyncio.to_thread(lambda: (wire.identity(), wire.identity()))
    # Before the box exists: whatever fails here leaves nothing to end
    secured = await asyncio.to_thread(wire.link, *ours, theirs[0], False)
    line = json.dumps({'certificate': theirs[0], 'key': theirs[1], 'pipeline': ours[0]}).encode() + b'\n'
    box_id = f'rr-box-{uuid.uuid4().hex[:12]}'
    if starting is not None:
        starting()
    try:
        launch = await launcher.start_box(BoxSpec(box_id=box_id, link=line, kind='build'))
    except Exception as e:
        warning(f'[custom-node] build box {box_id} did not start: {e}')
        raise BundleUnavailable(f"The node's packages could not be prepared. {_AGAIN}") from e

    said = bytearray()
    readers = [
        asyncio.ensure_future(_read_log(stream, said))
        for stream in (launch.process.stdout, launch.process.stderr)
        if stream is not None
    ]
    link = _Link(launch.address, secured)
    working = asyncio.ensure_future(asyncio.to_thread(link.build, module, data, path))
    ending = asyncio.ensure_future(launch.wait())
    try:
        await asyncio.wait({working, ending}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done():
            # The box ended first; what it had already sent is still read. Its port may refuse for ever: stop dialling
            await asyncio.wait({working}, timeout=1)
            link.stop()
        return await working
    except Exception as e:
        await asyncio.wait({ending}, timeout=2)  # the connection ends a moment before the box does
        oom = launch.returncode is not None and await launch.oom_killed()
        tail = bytes(said[-2000:]).decode('utf-8', 'replace').strip()
        # The text is the uploader's code's own: cut, and on one line
        warning(f'[custom-node] build box {box_id} failed: {type(e).__name__}: {str(e)[:300]!r}; out of memory: {oom}')
        debug(f'[custom-node] build box {box_id} said: {" | ".join(tail.splitlines())}')
        if oom:
            return {
                'error': None,
                'unfit': ['preparing its packages ran out of memory: it runs with the whole pipeline'],
            }
        raise BundleUnavailable(f"The node's packages could not be prepared. {_AGAIN}") from e
    finally:
        link.stop()

        async def end() -> None:
            with contextlib.suppress(ProcessLookupError):
                if launch.returncode is None:
                    launch.kill()
            await asyncio.wait({ending}, timeout=_END_SECONDS)
            for reader in readers:
                reader.cancel()
            try:
                await launch.cleanup()
            except Exception as e:  # the runtime keeps it among its leftovers and tries again
                warning(f'[custom-node] build box {box_id} could not be removed: {e}')
            await asyncio.wait({working})  # its connection is closed, so its thread ends
            working.exception()

        # The end takes every cancel that comes meanwhile, so that the box is never left behind. One that came
        # is raised once it is over: a caller that gave up, or the build's time limit, is not answered
        task = asyncio.current_task()
        cancels = task.cancelling()
        await finish_through_cancels(end())
        if task.cancelling() > cancels:
            raise asyncio.CancelledError


async def _read_log(stream: asyncio.StreamReader, said: bytearray) -> None:
    """Keep the end of what the box writes, and never let it wait for a reader."""
    while piece := await stream.read(65536):
        said += piece
        del said[:-8192]


class _Link:
    """The server's end of the link to one build box, used on a thread of its own."""

    def __init__(self, address: str, context: Any) -> None:
        host, _, port = address.rpartition(':')
        self._address, self._context = (host.strip('[]'), int(port)), context
        self._stopped, self._channel = threading.Event(), None

    def stop(self) -> None:
        """End whatever the thread waits for."""
        self._stopped.set()
        if self._channel is not None:
            self._channel.close()

    def _connect(self) -> Any:
        """The connection, tried until the host listens. A box that proves another key is not tried again."""
        from ai.nodebox import wire

        class Bounded(wire.Channel):
            """The box ran the uploader's code: it may announce any size and is given only so much of our memory."""

            def _exactly(self, size: int, until: Optional[float] = None) -> bytes:
                if size > _MAX_READ:
                    raise wire.Malformed(f'a frame of {size} bytes from a build box')
                return super()._exactly(size, until)

        def nothing(method: str, *_: Any) -> None:
            raise wire.NotForwarded(method)

        while not self._stopped.is_set():
            try:
                sock = wire.secure(socket.create_connection(self._address, 5), self._context, False)
            except OSError:
                self._stopped.wait(0.1)
                continue
            channel = self._channel = Bounded(sock, nothing)
            channel.limit(BUILD_SECONDS)
            if self._stopped.is_set():  # stop() may have come before there was a channel to close
                channel.close()
            return channel
        raise wire.Lost('the build box ended before it answered')

    def build(self, module: str, data: bytes, path: str) -> Dict[str, Any]:
        """Send the package, and write the archive the box made of it to ``path``. The box's answer, checked."""
        channel = self._connect()
        channel.call('build', [{'module': module, 'size': len(data)}])
        answer = None
        for start in range(0, len(data), _PIECE):
            answer = channel.call('piece', [data[start : start + _PIECE]])
        answer = _checked(answer)
        if answer['error'] or answer['unfit']:
            return answer
        digest, left = hashlib.sha256(), answer['size']
        with open(path, 'wb') as file:
            while left:
                piece = channel.call('fetch', [answer['size'] - left])
                if not isinstance(piece, bytes) or not 0 < len(piece) <= left:
                    raise ValueError('the archive is not of the size the build box said')
                digest.update(piece)
                file.write(piece)
                left -= len(piece)
        if digest.hexdigest() != answer['sha256']:
            raise ValueError('the archive is not the one the build box made')
        return answer


def _checked(answer: Any) -> Dict[str, Any]:
    """
    The box's answer, each member of the type and within the bounds the server stores.

    Raises:
        ValueError: It is not such an answer.
    """
    from ai.nodebox.wire import HOOK_NAMES

    if not isinstance(answer, dict):
        raise ValueError('the build box did not answer with a result')
    error, unfit, hooks = answer.get('error'), answer.get('unfit'), answer.get('hooks')
    if error:
        return {'error': str(error)[:1000], 'unfit': []}
    if not isinstance(unfit, list) or not isinstance(hooks, list):
        raise ValueError('the build box did not answer with a result')
    if unfit:
        return {'error': None, 'unfit': [str(reason)[:600] for reason in unfit[:20]]}
    # Each name becomes a method of the stand-in
    if not all(isinstance(name, str) and name in HOOK_NAMES for name in hooks) or len(set(hooks)) != len(hooks):
        raise ValueError('the build box named something that is not a hook of a node')
    size, sha256 = answer.get('size'), answer.get('sha256')
    if type(size) is not int or not 0 < size <= MAX_BUNDLE_BYTES or not re.fullmatch('[0-9a-f]{64}', str(sha256)):
        raise ValueError('the build box did not say which archive it made')
    # The base image's packages the bundle counts on: a server whose image has others runs the node elsewhere
    base = answer.get('base')
    if (
        not isinstance(base, dict)
        or len(base) > 2000
        or not all(type(item) is str for pair in base.items() for item in pair)
    ):
        raise ValueError('the build box did not say which base image it built for')
    return {'error': None, 'unfit': [], 'hooks': hooks, 'size': size, 'sha256': sha256, 'base': base}


# ==== The store ====================================================================


def _bundle_path(org_id: str, entry: Dict[str, Any]) -> str:
    return package_path(org_id, entry)[: -len(PACKAGE_FILE)] + BUNDLE_FILE


async def write_bundle(org_id: str, user_id: str, entry: Dict[str, Any], path: str) -> None:
    """Store a version's archive from ``path``, beside its package; a failure raises for the door, as for the package."""
    from ai.account.models import RequestContext
    from ai.account.store import Store

    fs = Store.file_store(RequestContext.internal('node-deploy'), client_id=user_id)
    handle = await fs.open_write(_bundle_path(org_id, entry))
    try:
        with open(path, 'rb') as file:
            while piece := await asyncio.to_thread(file.read, 4 * _PIECE):
                await fs.write_chunk(handle, piece)
        await fs.close_write(handle)
    except BaseException:
        await fs._force_close_handle(handle, discard=True)
        raise


async def read_bundle(node: Dict[str, Any]) -> AsyncIterator[bytes]:
    """The archive of a resolved 'light' node version (``resolve_nodes``), in pieces of 1 MB at most."""
    from ai.account.models import RequestContext
    from ai.account.store import Store

    fs = Store.file_store(RequestContext.internal('node-deploy'), client_id=node['orgId'])
    handle = (await fs.open_read(_bundle_path(node['orgId'], node)))['handle']
    try:
        offset = 0
        while piece := await fs.read_chunk(handle, offset, _PIECE):
            yield piece
            offset += len(piece)
    finally:
        await fs.close_read(handle)


# ==== What an engine gets of a light node ==========================================

#: The stand-in's two modules. The engine imports each by name; make() builds the pair from the folder's box.json
_STANDIN = {
    '__init__.py': '# The stand-in of a custom node that runs in a container of its own\n',
    'IGlobal.py': 'import os\n\nfrom ai.nodebox.standin import make\n\n'
    'IGlobal, IInstance = make(os.path.dirname(os.path.realpath(__file__)))\n',
    'IInstance.py': 'from .IGlobal import IInstance  # noqa: F401\n',
}


async def standin_package(node: Dict[str, Any]) -> Tuple[str, bytes]:
    """
    The package an engine is handed in place of a light node's own: none of its code or packages.

    It holds the node's definition, what the stand-in needs to know (``box.json``) and the lines that make the
    stand-in. The same version gives the same bytes, so an engine keeps the copy it has.

    Args:
        node: The resolved version.

    Returns:
        ``(digest, package)``: the digest of its files, as an unpacked copy records it, and the ``.rrnode``.
    """
    from ai.modules.task.node_store import definition_of

    module, box = str(node['module']), node['box']
    known = {'module': module, 'version': int(node.get('version') or 0), 'sha256': box['sha256'], 'hooks': box['hooks']}
    files = {name: text.encode() for name, text in _STANDIN.items()}
    files['services.json'] = json.dumps(await definition_of(node), sort_keys=True).encode()
    files['box.json'] = json.dumps(known, sort_keys=True).encode()
    return content_digest(files), pack(module, files)
