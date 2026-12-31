"""
The host's side of a bundle (../bundle.py): one image takes a node version's files and packages from an archive.

A node's container is sent the archive and puts it on its import path:

    arriving = Incoming(path, size, sha256)
    while not arriving.piece(data): ...
    unpack(path, folder)
    module = attach(folder)                 # then import the node as usual

Nothing is installed and nothing is resolved there: the folder holds unpacked wheels chosen at publish. A bundle made
for another Python, another machine or another base image is refused before any of it is imported.

A build container (``Builder``) is sent the uploaded package instead, makes the archive and hands it back.
"""

import hashlib
import json
import os
import platform
import site
import subprocess
import sys
import tarfile
import zipfile
from importlib import metadata

FORMAT = 1


#: The largest piece a file crosses the link in
PIECE_BYTES = 1 << 20

#: What reading or loading the node may take while its container is built, its imports included
LOOK_SECONDS = 90


class BundleRefused(RuntimeError):
    """The bundle does not fit this host."""


class Incoming:
    """A file that arrives in pieces, of a size (and a digest, when one is given) said beforehand."""

    def __init__(self, path, size, sha256=None):
        self.path, self._left, self._sha256 = path, size, sha256
        self._digest, self._file = hashlib.sha256(), open(path, 'wb')

    def piece(self, data):
        """Take the next piece. True once the file is whole; BundleRefused when it is not the one announced."""
        self._left -= len(data)
        if self._left < 0 or not data:
            self._file.close()
            raise BundleRefused('the file that arrived is not of the size announced')
        self._digest.update(data)
        self._file.write(data)
        if self._left:
            return False
        self._file.close()
        if self._sha256 and self._digest.hexdigest() != self._sha256:
            raise BundleRefused('the file that arrived is not the one announced')
        return True


def _machine():
    return {'amd64': 'x86_64', 'arm64': 'aarch64'}.get(platform.machine().lower(), platform.machine().lower())


def attach(folder):
    """
    Put a bundle's packages and its node on the import path.

    Args:
        folder: The bundle folder: bundle.json, site/, nodes/MODULE/.

    Returns:
        The module to import the node as (``nodes.MODULE``).

    Raises:
        BundleRefused: The bundle is for another format, Python, machine or base image.
    """
    folder = os.path.abspath(folder)
    with open(os.path.join(folder, 'bundle.json'), encoding='utf-8') as file:
        manifest = json.load(file)
    running = '%d.%d' % sys.version_info[:2]
    machine = _machine()
    if manifest.get('format') != FORMAT:
        raise BundleRefused(f'the bundle has format {manifest.get("format")}, this host reads {FORMAT}')
    if manifest['python'] != running:
        raise BundleRefused(f'the bundle is for Python {manifest["python"]}, this host runs {running}')
    if manifest['platform'] != 'any' and not manifest['platform'].startswith(machine + '-'):
        raise BundleRefused(f'the bundle is for {manifest["platform"]}, this host runs on {machine}')
    for name, version in manifest['base'].items():
        try:
            found = metadata.version(name)
        except metadata.PackageNotFoundError:
            found = None
        if found != version:
            raise BundleRefused(f'the bundle was made for a base image with {name} {version}, this one has {found}')
    # The bundle holds no package the base image has, so the order of the two on the path decides nothing.
    # addsitedir, not sys.path: the packages that ship a .pth file need it read
    site.addsitedir(os.path.join(folder, 'site'))
    sys.path.append(folder)
    return manifest['module']


def unpack(archive, folder):
    """Unpack a bundle archive into an empty folder; a member that would leave the folder is refused (the data filter)."""
    os.makedirs(folder)
    with tarfile.open(archive, mode='r:*') as tar:
        tar.extractall(folder, filter='data')


class NotLoaded(RuntimeError):
    """The node could not be read or loaded here, with the last line it said."""


class Builder:
    """
    What a build container does: the uploaded package in, the bundle and what the server records about it out.

    Its calls, in order: ``build`` names the node and the size of its package, ``piece`` takes the package and answers
    the last piece with the result, ``fetch`` hands out the archive from an offset, until it answers with nothing.

    The archive is made, and its digest taken, before the node's classes are imported. Until then only its package's
    ``__init__.py`` runs, in the process that reads its files for what cannot run in a container of its own. The
    classes are imported once, in a process of its own, to list the hooks of its class.
    """

    METHODS = ('build', 'piece', 'fetch')

    def __init__(self, folder, host=None, uv_args=()):
        """
        Args:
            folder: An empty folder with room for the packages.
            host: nodehost.py; the one beside this file when None.
            uv_args: More arguments for uv (tests).
        """
        self._folder, self._uv_args = folder, uv_args
        self._host = host or os.path.join(os.path.dirname(os.path.realpath(__file__)), 'nodehost.py')
        self._module = self._arriving = self._archive = None

    def serve(self, method, args):
        """Run one of METHODS."""
        if method == 'build':
            self._module = args[0]['module']
            self._arriving = Incoming(os.path.join(self._folder, 'package'), args[0]['size'])
            return None
        if method == 'piece':
            return self._build() if self._arriving.piece(args[0]) else None
        self._archive.seek(args[0])
        return self._archive.read(PIECE_BYTES)

    def _build(self):
        """The result: ``hooks``, ``unfit``, ``sha256``, ``size``, ``files``, ``base`` and ``error``; see answer()."""
        from ai.nodebox import bundle

        def answer(**known):
            # error: the upload is refused with it. unfit: why the node runs with the whole pipeline instead
            return {'hooks': [], 'unfit': [], 'sha256': '', 'size': 0, 'files': 0, 'base': {}, 'error': None, **known}

        sources, out = os.path.join(self._folder, 'src'), os.path.join(self._folder, 'bundle')
        with zipfile.ZipFile(self._arriving.path) as package:
            package.extractall(os.path.join(sources, 'nodes'))
        # Before the packages: a node that cannot run in a container of its own needs none of them
        only = {'RR_NODEHOST_MODULE': f'nodes.{self._module}', 'PYTHONPATH': sources}
        try:
            reasons, looked = self._look('--check', only), True
        except NotLoaded:  # its __init__.py wants a package: looked at again once they are here
            reasons, looked = [], False
        if reasons:
            return answer(unfit=reasons)
        try:
            node = os.path.join(sources, 'nodes', self._module)
            made = bundle.build(node, out, self._module, uv_args=self._uv_args)
        except bundle.TooLarge as large:
            return answer(unfit=[f'{large}: it runs with the whole pipeline, not in a container of its own'])
        except bundle.BundleError as refused:
            return answer(error=str(refused))
        if made['platform'] != 'any' and not made['platform'].startswith(_machine() + '-'):
            why = f'its packages hold compiled code for {made["platform"].partition("-")[0]} and this server is not one'
            return answer(unfit=[f'{why}: it runs with the whole pipeline, not in a container of its own'])
        path = os.path.join(self._folder, 'archive')
        sha256 = bundle.pack(out, path)
        self._archive = open(path, 'rb')
        with_packages = {'RR_NODEHOST_BUNDLE': out}
        try:
            reasons = [] if looked else self._look('--check', with_packages)
            if reasons:
                return answer(unfit=reasons)
            hooks = self._look('--describe', with_packages)
        except NotLoaded as e:
            return answer(
                unfit=[f'the node does not load in a container of its own ({e}): it runs with the whole pipeline']
            )
        return answer(hooks=hooks, sha256=sha256, size=os.path.getsize(path), files=made['files'], base=made['base'])

    def _look(self, option, env):
        """What ``nodehost.py --check`` or ``--describe`` prints of the node, in a process of its own."""
        path = os.pathsep.join(filter(None, (env.get('PYTHONPATH'), os.environ.get('PYTHONPATH'))))
        env = {**os.environ, **env, 'PYTHONPATH': path, 'PYTHONDONTWRITEBYTECODE': '1'}
        try:
            done = subprocess.run(
                [sys.executable, self._host, option],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=LOOK_SECONDS,
            )
        except subprocess.TimeoutExpired:
            raise NotLoaded(f'it took over {LOOK_SECONDS} seconds') from None
        try:
            said = json.loads(done.stdout.decode('utf-8', 'replace').strip().rpartition('\n')[2])
            if isinstance(said, list):
                return said
        except ValueError:
            pass
        raise NotLoaded((done.stderr.decode('utf-8', 'replace').strip().rpartition('\n')[2] or 'it said nothing')[:300])
