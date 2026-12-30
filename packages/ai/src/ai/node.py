import argparse
import glob
import io
import json
import os
import shutil
import sys
import tempfile
import asyncio
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

# Remove auto-added script directory to avoid import conflicts with the ai package
if sys.path and (sys.path[0].endswith('ai') or sys.path[0].endswith('ai\\') or sys.path[0].endswith('ai/')):
    sys.path.pop(0)

# Make this task's /proc entries private before any pipeline code loads (see
# ai.proc_privacy). A task that should be private and cannot be refuses to run.
from ai.proc_privacy import make_process_private, should_make_private

_proc_private_error = None
if should_make_private():
    try:
        make_process_private()
    except Exception as e:
        _proc_private_error = str(e) or type(e).__name__


# Import directly from C++
from engLib import debug, warning


class TaskNotPrivateError(RuntimeError):
    """The task should be private and is not; __main__ exits non-zero on it."""


class TaskRequirementsError(RuntimeError):
    """A node on disk cannot be installed with the engine, or two cannot together; __main__ exits non-zero on it."""


class TaskNodesError(RuntimeError):
    """A node the pipeline names could not be installed; __main__ exits non-zero on it."""


# The commands a run asks the server for its nodes with (ai.modules.task.node_fetch)
_NODE_MANIFESTS_COMMAND = 'node.manifests'
_NODE_FETCH_COMMAND = 'node.fetch'

# How long one run waits for another that is installing the same node, and the
# age past which the other's lock is taken to be left by a run that died. A
# live install renews its lock with every chunk of the package (_HeldPackage),
# so the age is the time since its last chunk, never the length of the transfer
_NODE_LOCK_WAIT_SECONDS = 120.0
#: How long a rollback (``_remove_installed``) waits for a node's lock: a run that holds it longer is installing
#: that node itself, and the folder is its to keep
_NODE_LOCK_ROLLBACK_WAIT_SECONDS = 5.0
_NODE_LOCK_STALE_SECONDS = 300.0
_NODE_LOCK_POLL_SECONDS = 0.1


# Total budget for the shared WebServer to come up: the startup callback plus
# the wait for a bound listener share this one deadline, so a slow start cannot
# spend it twice. The callback marks uvicorn entering its serve loop, which
# happens before the socket is bound — proof of a listener comes from
# Server.started, which is polled separately.
_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS = 10.0

# Gap between readiness polls. This runs on the subprocess's main thread while
# uvicorn starts on another, so a spin would compete with the startup it waits on.
_SHARED_SERVER_POLL_INTERVAL_SECONDS = 0.02

# Bound for waiting on ``serve()`` after ``server.stop()`` — guards
# against a stuck uvicorn hanging subprocess shutdown forever.
_SHARED_SERVER_SHUTDOWN_TIMEOUT_SECONDS = 5.0

# Module-level reference to the shared subprocess WebServer.
# Set by `run()` when `--data_port` is provided in `sys.argv`; remains None
# otherwise. Source nodes (webhook, telegram) discover this from inside
# their `_run()` via `from ai.node import shared_web_server`.
shared_web_server: Optional[Any] = None

# Global shared event loop for async operations in worker threads
# Usage: from ai.node import server_loop
#        future = asyncio.run_coroutine_threadsafe(my_async_func(), server_loop)
#        result = future.result()


def _create_loop():
    """Create the event loop immediately."""
    loop = asyncio.new_event_loop()

    def run_loop():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    thread = threading.Thread(target=run_loop, daemon=True, name='GlobalEventLoop')
    thread.start()
    return loop


# Initialize at module import time
server_loop = _create_loop()
_loop_thread = None
_loop_ready = threading.Event()


def _start_event_loop():
    """Log that event loop is ready (already started at import time)."""
    pass


def _stop_event_loop():
    """Stop the global event loop."""
    global server_loop, _loop_thread

    if server_loop:
        server_loop.call_soon_threadsafe(server_loop.stop)
        if _loop_thread:
            _loop_thread.join(timeout=5)
        server_loop = None
        _loop_thread = None


def _parse_data_host_port(argv: Optional[List[str]] = None) -> Tuple[str, Optional[int]]:
    """Parse ``--data_host`` / ``--data_port`` from ``sys.argv``.

    The FIRST occurrence of each wins, as for ``--data_token_sha256``: the
    engine's come before any pipeline args (``launcher.base.task_argv``), and
    the engine drops a pipeline's own copy besides (task_engine
    ``CONST_OPERATOR_ONLY_ARGS``). argparse alone takes the LAST, which would
    let a pipeline's ``--data_host`` repoint the task's data channel. No
    abbreviations (``--data_h=`` is not taken for ``--data_host``), and the
    port is read as text so a later bad copy cannot end the task in argparse.

    Args:
        argv: The command line (default: ``sys.argv``).

    Returns:
        ``(data_host, data_port)``; ``data_port`` is None when the flag is absent
        (the caller decides whether that is an error).

    Raises:
        ValueError: The first ``--data_port`` is not an integer.
    """
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--data_host', type=str, action='append', default=None)
    parser.add_argument('--data_port', type=str, action='append', default=None)
    args, _unknown = parser.parse_known_args(sys.argv if argv is None else argv)
    host = (args.data_host or ['127.0.0.1'])[0]
    port = (args.data_port or [None])[0]
    return host, None if port is None else int(port)


def _parse_data_token_sha256() -> Optional[str]:
    """Parse ``--data_token_sha256`` from ``sys.argv``.

    The engine keeps the channel token and hands this process only its hex
    SHA-256, which is safe on argv: the token cannot be recovered from it.
    The first occurrence wins: the engine's comes before any pipeline args,
    so a pipeline cannot substitute its own.

    Returns:
        The hash, or ``None`` when the flag is absent or empty.
    """
    # No abbreviations, so e.g. --data_token=... is not taken for it
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--data_token_sha256', type=str, action='append', default=None)
    args, _unknown = parser.parse_known_args(sys.argv)
    return (args.data_token_sha256 or [None])[0] or None


def _channel_signal(state: str, channel_id: Optional[str] = None) -> None:
    """Tell the engine about the data channel through the monitor's stdout.

    ``>CHN*1`` — the listener is up, dial it; with ``channel_id``, that
    connection has ended, dial again. ``>CHN*2`` — the task is about to load
    its pipeline, startup-only commands are over. The monitor's own sink is
    used, not ``print``: it serialises with the engine's C++ output.

    Args:
        state: ``'1'`` or ``'2'``.
        channel_id: The engine's name for the connection that ended.
    """
    from rocketlib import monitorOther

    monitorOther('CHN', state if channel_id is None else f'{state}*{channel_id}')


def _channel_authenticator(token_sha256: Optional[str]):
    """Build the authenticator that makes the task's HTTP accept only the channel token.

    Without it a request falls through to the account authenticator, which
    takes the engine's own key — or any bearer when none is set.

    Args:
        token_sha256: Hex SHA-256 of the run's channel token; ``None`` refuses all.

    Returns:
        callable: ``async (credential) -> AccountInfo``; raises ``PermissionError``
        for anything but the token, which stops the chain before the fallback.
    """
    from ai.account.models import AccountInfo
    from ai.modules.data.data_server import token_matches

    async def authenticate(credential: str):
        if not token_matches(credential, token_sha256):
            raise PermissionError('the task accepts only its channel token')
        return AccountInfo(auth=credential, userId='task')

    return authenticate


def _setup_shared_web_server() -> Tuple[Optional[Any], Optional[Any]]:
    """Bootstrap the shared subprocess WebServer, if this process asked for one.

    EaaS spawns every subprocess with ``--data_port=N`` so DAP traffic
    (data flow, profiling, future trace control) can reach this process
    on ``ws://127.0.0.1:N/task/data`` regardless of pipeline shape. This
    function constructs the WebServer on the existing ``server_loop``
    daemon thread, without the standard endpoints (``/use``, ``/ping``,
    ``/shutdown``, ``/auth/callback``), registers the ``data`` module
    (which exposes ``/task/data``) with the hash of the run's channel
    token from ``--data_token_sha256``, and blocks until the server
    signals it is up. Without the hash ``/task/data`` refuses every
    connection. HTTP on the server accepts only that token too. The
    ``task_channel`` is bound to ``server_loop`` so the task can send the
    engine requests once it connects.

    Source nodes (webhook, telegram) discover the server via
    ``from ai.node import shared_web_server`` from inside their
    ``_run()`` method, then write ``state.target`` for the ``data``
    module to pick up lazily.

    Without ``--data_port`` there is nothing to bind, so no server is
    created and ``(None, None)`` is returned. That is not an error: a
    pipeline with no Python source node (a catalog-mode scan, say) never
    needs the DAP channel. Nodes that DO need it raise their own error
    when they find ``shared_web_server`` unset — see
    ``webhook``/``telegram`` ``_run()``.

    Returns:
        A tuple ``(server, future)`` — the WebServer instance and the
        concurrent future returned by ``asyncio.run_coroutine_threadsafe``
        so the caller can clean it up in a ``finally`` block. Both are
        ``None`` when ``--data_port`` was not supplied.
    """
    data_host, data_port = _parse_data_host_port()

    if data_port is None:
        debug('no --data_port supplied; skipping the shared WebServer for this subprocess')
        return None, None

    from ai.web import WebServer

    # Set when uvicorn enters its serve loop — which happens before the socket
    # is bound, so this is a liveness hint, not proof of a listener.
    startup_ready = threading.Event()

    async def _on_startup() -> None:
        startup_ready.set()

    # Only the engine may use /task/data; without the hash it fails closed
    token_sha256 = _parse_data_token_sha256()
    if token_sha256 is None:
        warning('no --data_token_sha256 supplied; /task/data will refuse every connection')

    # load_env=False: this process runs pipeline code on the allowlisted
    # environment the engine handed it; reading the engine's .env here would
    # put the excluded names straight back.
    server = WebServer(
        config={'host': data_host, 'port': data_port},
        on_startup=_on_startup,
        load_env=False,
        standardEndpoints=False,
    )
    server.add_authenticator(_channel_authenticator(token_sha256))

    # Mount `/task/data` — the WebSocket EaaS uses to send DAP traffic
    # (data ops, cprofile, future trace control). A closed connection asks
    # the engine to dial again.
    server.use('data', {'token_sha256': token_sha256, 'on_closed': lambda cid: _channel_signal('1', cid)})

    from ai.modules.data.channel import task_channel

    task_channel.bind(server_loop)

    future = asyncio.run_coroutine_threadsafe(server.serve(), server_loop)

    # Read at call time: tests override the constant on the module.
    timeout = _SHARED_SERVER_STARTUP_TIMEOUT_SECONDS
    deadline = time.monotonic() + timeout

    # In slices, so a serve() that dies before ever firing the callback is
    # noticed now rather than at the deadline.
    while not startup_ready.is_set():
        if future.done():
            future.result()
            break

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break

        startup_ready.wait(timeout=min(_SHARED_SERVER_POLL_INTERVAL_SECONDS, remaining))

    signalled = startup_ready.is_set()

    # Now wait for a listener to exist: uvicorn sets Server.started only after
    # create_server() returns. future.done() goes first on every pass so a child
    # that already died beats a stale readiness flag.
    while True:
        if future.done():
            # Re-raises a bind error, permission denied or port-already-in-use.
            future.result()

            # It returned instead: serve() ended on its own, so /task/data would
            # stay unreachable for the rest of this subprocess.
            if not getattr(getattr(server, 'server', None), 'started', False):
                warning(f'shared WebServer stopped before it began listening on {data_host}:{data_port}')
            break

        if getattr(getattr(server, 'server', None), 'started', False):
            break

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            warning(
                f'shared WebServer never began listening on {data_host}:{data_port} '
                f'within {timeout}s; proceeding anyway'
            )
            break

        time.sleep(min(_SHARED_SERVER_POLL_INTERVAL_SECONDS, remaining))

    if not signalled:
        debug(f'shared WebServer startup did not signal within {timeout}s; proceeding anyway')

    return server, future


def _is_listening(server: Optional[Any]) -> bool:
    """Tell whether the shared WebServer has a bound listener.

    Args:
        server: The WebServer from ``_setup_shared_web_server``, or ``None``.

    Returns:
        bool: True when uvicorn reports ``started``.
    """
    return bool(getattr(getattr(server, 'server', None), 'started', False))


#: The run's own folder once its nodes' packages are resolved there (``_prepare_environment``), else None
_env_dir: Optional[str] = None

#: True when the run's nodes are unpacked into its own folder too (it was started ``--nodes=<env>/nodes``);
#: False for a run of a server with node sources, whose downloaded nodes go beside the engine as before
_env_holds_nodes: bool = False


def _nodes_dir() -> str:
    """The folder this run's downloaded nodes are unpacked into.

    The run's own ``<env>/nodes`` when it was started with that folder as its
    node folder (``_prepare_environment``), so two runs hold two versions of
    a node side by side. Otherwise ``nodes`` beside the executable.
    """
    if _env_dir and _env_holds_nodes:
        return os.path.join(_env_dir, 'nodes')
    return os.path.join(os.path.dirname(os.path.abspath(sys.executable)), 'nodes')


def _same_folder(one: str, other: str) -> bool:
    """Whether two paths name one folder, however each is spelled."""
    return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


def _read_task_file() -> Dict[str, Any]:
    """The task file the engine was started with, as JSON; empty when there is none or it cannot be read.

    Read with the standard library only: the first reader is
    ``_prepare_environment``, before any third-party package may load. A file
    that cannot be read is reported by the engine itself when it loads it.
    """
    from ai.task_file import task_file_path

    path = task_file_path(sys.argv)
    if not path:
        return {}
    try:
        with open(path, encoding='utf-8') as handle:
            task = json.load(handle)
    except (OSError, ValueError) as e:
        debug(f'the task file {path} could not be read: {e}')
        return {}
    return task if isinstance(task, dict) else {}


def _write_requirement_files(nodes_dir: str, module: str, files: Dict[str, Any]) -> str:
    """Write one node's requirement files into the run's folder, each exactly as the task file carries it.

    The text is not read: it is written where the node's package is later
    unpacked (``<nodes_dir>/<module>/<path>``), so the installer finds the
    files in the node's folder and the node's own later install of the same
    file is one already done.

    Args:
        nodes_dir: The run's node folder (``<env>/nodes``).
        module: The node's folder name.
        files: ``{path inside the node, with '/': text}``.

    Returns:
        The node's folder.

    Raises:
        TaskRequirementsError: The folder name or a path would leave the node's folder.
    """
    # Each refusal is warned as well, as the run's other refusals are: the server reads why from the warning
    if not module or module in ('.', '..') or any(char in module for char in '/\\:'):
        message = f'Refusing to run: the task file names a node folder that is not a name ({module!r})'
        warning(message)
        raise TaskRequirementsError(message)
    folder = os.path.join(nodes_dir, module)
    for relative, text in files.items():
        parts = str(relative).split('/')
        if any(part in ('', '.', '..') or '\\' in part or ':' in part for part in parts):
            message = (
                f'Refusing to run: the task file carries a requirement file outside its node ({module}: {relative!r})'
            )
            warning(message)
            raise TaskRequirementsError(message)
        path = os.path.join(folder, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # newline='': the text as it sits on the rail, its line ends included
        with open(path, 'w', encoding='utf-8', newline='') as handle:
            handle.write(str(text))
    return folder


def _prepare_environment() -> None:
    """Resolve the packages of this run's nodes in the run's own folder, before anything else is imported.

    The server gives every launch a folder of its own (``RR_ENV_DIR``) and
    writes the requirement files of the pipeline's nodes into the task file
    (``nodeRequirements``: ``{node folder: {path: text}}``), each as the
    version it serves this run holds it. Here, before the run imports any
    third-party package:

    1. the files are written to ``<env>/nodes/<folder>/``, where the node is
       later unpacked. A node the node sources define (a server started
       ``--nodes=<sources>``) is read from its source folder instead;
    2. ``<env>/site-libs`` goes first on the import path;
    3. the installer resolves those nodes (``depends.install_nodes``). When
       a node needs another version of a package the engine holds, that
       version is installed into ``site-libs`` now, for this run alone:
       nothing is loaded yet, so the run imports that version. A node's own
       packages are installed there when the node asks for them, as before
       (``depends(<its file>)``), at the versions resolved here.

    A run started with no node folder at all (a container or a pod of a
    server with node sources, which it cannot see) writes the files to
    ``<env>/nodes/<folder>/`` too, so its nodes are resolved the same way; the
    nodes themselves it unpacks beside its engine, which is its own alone.

    A run that was given no folder (an engine started by hand) skips all of
    it and installs as a node asks, into the engine's own packages.

    Raises:
        TaskRequirementsError: The task file carries a path outside a node's folder, a node cannot be
            installed with the engine, two nodes cannot be installed together, or the install failed.
    """
    global _env_dir, _env_holds_nodes
    import engLib

    env_dir = os.environ.get('RR_ENV_DIR') or ''
    sources = engLib.nodesSourceDir()
    if not env_dir:
        return
    env_dir = os.path.abspath(env_dir)
    env_nodes = os.path.join(env_dir, 'nodes')
    site_libs = os.path.join(env_dir, 'site-libs')
    holds_nodes = bool(sources) and _same_folder(sources, env_nodes)

    carried = _read_task_file().get('nodeRequirements')
    folders: List[str] = []
    try:
        os.makedirs(env_nodes, exist_ok=True)
        os.makedirs(site_libs, exist_ok=True)
        for module, files in (carried if isinstance(carried, dict) else {}).items():
            module = str(module)
            if holds_nodes or not sources:
                # Where the installer reads them: the run's own nodes folder. With no node folder given
                # (a container of a server with node sources) the node itself is unpacked beside the
                # engine, and these files stand for it in the resolve
                folders.append(_write_requirement_files(env_nodes, module, files if isinstance(files, dict) else {}))
            elif _has_definition(sources, module) and not _is_compiled_source(sources, module):
                # The node sources define it: that folder is the one that runs, with its own files
                folders.append(os.path.join(sources, module))
            # Any other node of a server with node sources is unpacked beside the engine and installs
            # as it loads, into the engine's own packages
    except OSError as e:
        message = f"Refusing to run: the run's folder {env_dir} could not be written ({e})"
        warning(message)
        raise TaskRequirementsError(message) from e

    # First on the path: a package a node brought at another version is the one this run imports
    sys.path.insert(0, site_libs)
    # A run that holds its nodes imports them as nodes.<name> from <env>/nodes. The engine puts <env> on the
    # path only if it exists as the engine starts, resolved; a container's is made above
    if holds_nodes and not any(p and _same_folder(p, env_dir) for p in sys.path):
        sys.path.insert(1, env_dir)

    from depends import install_nodes, use_environment, use_node_folders

    use_environment(env_dir)
    use_node_folders(folders)
    try:
        install_nodes()
    except RuntimeError as e:
        # RequirementsConflict names the node, or the two nodes; any other failure refuses the run as well
        message = f'Refusing to run: {e}'
        warning(message)
        raise TaskRequirementsError(message) from e
    _env_dir, _env_holds_nodes = env_dir, holds_nodes


def _acquire_node_lock(path: str, wait: Optional[float] = None) -> None:
    """Take the lock file of one node's folder, waiting for another run that holds it.

    Runs on one host share the nodes folder, and two that need the same node
    must not unpack it at once. The lock is a file created exclusively; one
    older than ``_NODE_LOCK_STALE_SECONDS`` was left by a run that died and
    is taken over. A run that is still fetching keeps its lock younger than
    that (``_HeldPackage``).

    Args:
        path: The lock file.
        wait: How long to wait for another run's lock, in seconds; ``_NODE_LOCK_WAIT_SECONDS`` when None.

    Raises:
        TaskNodesError: Another run still holds the lock after the wait.
    """
    deadline = time.monotonic() + (_NODE_LOCK_WAIT_SECONDS if wait is None else wait)
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > _NODE_LOCK_STALE_SECONDS:
                    os.remove(path)
                    continue
            except FileNotFoundError:
                # Released between the two calls: try again
                continue
            except OSError:
                # A lock that can be neither read nor removed is waited on like a held one, to the deadline
                pass
        if time.monotonic() >= deadline:
            raise TaskNodesError(f'Refusing to run: another run is still installing {os.path.basename(path)}')
        time.sleep(_NODE_LOCK_POLL_SECONDS)


class _HeldPackage(io.BytesIO):
    """The package a run fetches while it holds a node's lock: each chunk that arrives renews the lock.

    A lock older than ``_NODE_LOCK_STALE_SECONDS`` is taken over as a dead
    run's. The channel bounds the wait for each chunk, so a fetch that is
    still going writes here well within that age and its lock is never taken
    from it, however long the whole transfer takes.
    """

    def __init__(self, lock: str) -> None:
        """Start an empty package.

        Args:
            lock: The lock file this run holds for the node.
        """
        super().__init__()
        self._lock = lock

    def write(self, chunk) -> int:
        """Renew the lock, then keep the chunk.

        Args:
            chunk: The bytes that arrived.

        Returns:
            The number of bytes kept.

        Raises:
            OSError: The lock is gone: this run no longer holds the node.
        """
        os.utime(self._lock)
        return super().write(chunk)


def _has_definition(sources: str, module: str) -> bool:
    """Whether a folder of the node sources defines a node: it holds a services file.

    A folder a branch switch left behind (a ``__pycache__`` and nothing else)
    defines none, and the node is then installed like any other.

    Args:
        sources: The node sources folder (``--nodes=<folder>``).
        module: The node's folder name.

    Returns:
        True when the folder holds a ``services*.json``.
    """
    return bool(glob.glob(os.path.join(glob.escape(os.path.join(sources, module)), 'services*.json')))


def _is_compiled_source(sources: str, module: str) -> bool:
    """Whether a node of the node sources is built by cmake into a library the sources do not hold.

    The build's own test for a C++ node (``nodes/scripts/tasks.js``): its
    folder has a ``CMakeLists.txt``.

    Args:
        sources: The node sources folder (``--nodes=<folder>``).
        module: The node's folder name.

    Returns:
        True for a compiled node.
    """
    return os.path.isfile(os.path.join(sources, module, 'CMakeLists.txt'))


def _required_nodes() -> List[str]:
    """The nodes this run's pipeline needs, from the task file the engine was started with.

    Returns:
        The node names (``rocketlib.requiredNodes``); empty when the engine was given no task file or it
        cannot be read, which the engine itself reports when it loads it.
    """
    from rocketlib import requiredNodes

    return requiredNodes(_read_task_file())


def _install_nodes() -> Optional[List[str]]:
    """Install the nodes the pipeline needs that this engine does not have at the version the rail serves.

    1. The engine names the nodes its pipeline needs (``_required_nodes``).
    2. The server returns their manifests (``node.manifests``): for each node
       the rail serves this run's owner, its folder under the nodes folder and
       the digest of the version served.
    3. A node the node sources define (``--nodes=<folder>``, ``_has_definition``) is used from there,
       unless it is a compiled one (``_is_compiled_source``): its sources hold
       no library, so it is installed like any other and the engine takes its
       definition from the sources and its library from the nodes folder.
       One already in the nodes folder under that digest is kept.
    4. Any other is fetched (``node.fetch``): the server hands over the package
       of the version it serves the owner.
    5. It is unpacked into the nodes folder, replacing another version's copy.

    The caller then has the engine load those nodes, and no other folder of
    the nodes folder (``loadInstalledNodes``). Called between the two channel
    signals: both commands are start-up commands, answered only until the run
    says its pipeline is loading.

    Returns:
        The folder names of the nodes the rail serves this run, installed or already in place; None when the
        run has no manifests to ask for (no data channel, no task file) and so loads every node on disk.

    Raises:
        TaskNodesError: The server did not answer or refused a node, served one folder at two versions, a
            package did not match its digest, or one could not be unpacked into the nodes folder.
    """
    from ai.common import node_packages
    from ai.modules.data.channel import ChannelError, ChannelUnavailable, task_channel
    from rocketlib import monitorStatus, nodesSourceDir

    if not task_channel.available:
        # No data channel: an engine started by hand, with whatever nodes it has on disk
        return None
    required = _required_nodes()
    if not required:
        return None
    try:
        reply = task_channel.request_sync(_NODE_MANIFESTS_COMMAND, {'nodes': required}).body or {}
    except (ChannelError, ChannelUnavailable) as e:
        # A run with a data channel was started by a server, which resolved each node's version for its
        # owner: with no answer the nodes folder may hold another version of one, so nothing on disk is
        # taken for it (as a fetch that gets no answer refuses the run, below)
        raise TaskNodesError(f"Refusing to run: the manifests of this run's nodes could not be fetched ({e})") from e
    # A node no rung serves the owner is on disk already (the shared core, a node of the node
    # sources) or is refused by name when the pipeline loads
    if reply.get('notServed'):
        debug(f'not served by the rail, expected on disk: {", ".join(reply["notServed"])}')

    sources = nodesSourceDir()
    nodes_dir = _nodes_dir()
    served = reply.get('nodes') or []
    # Folder -> the digest it is served at, in the server's order. Settled before anything is installed:
    # one folder can hold several of the run's nodes and holds one version of them all, so a second digest
    # for it would be unpacked over the first and one of the nodes would run on another version's files
    modules: Dict[str, str] = {}
    for node in served:
        if modules.setdefault(str(node['module']), str(node['sha256'])) != str(node['sha256']):
            raise TaskNodesError(
                f'Refusing to run: node {node["provider"]} and another node of this run share the folder '
                f'{node["module"]} and are served at two versions of it'
            )

    def _digest(folder: str, provider: str) -> Optional[str]:
        try:
            return node_packages.digest_of(folder)
        except (OSError, UnicodeDecodeError) as e:
            raise TaskNodesError(f'Refusing to run: node {provider} could not be installed ({e})') from e

    for node in served:
        provider, module, sha256 = str(node['provider']), str(node['module']), str(node['sha256'])
        # The node sources first: a node defined there is the one that runs
        if sources and _has_definition(sources, module) and not _is_compiled_source(sources, module):
            continue
        folder = os.path.join(nodes_dir, module)
        if _digest(folder, provider) == sha256:
            continue
        lock = os.path.join(nodes_dir, f'.rrnode-lock-{module}')
        try:
            os.makedirs(nodes_dir, exist_ok=True)
            _acquire_node_lock(lock)
        except OSError as e:
            # A nodes folder this run cannot write to: said as a refusal, like any node it cannot install
            raise TaskNodesError(f'Refusing to run: node {provider} could not be installed ({e})') from e
        try:
            # Another run may have installed it while this one waited
            current = _digest(folder, provider)
            if current == sha256:
                continue
            if _env_dir and _env_holds_nodes and current is None:
                # The run's own folder holds only the node's requirement files so far
                # (_prepare_environment); the package brings the same files with the rest of the node
                shutil.rmtree(folder, ignore_errors=True)
            monitorStatus(f'Installing node {provider}')
            package = _HeldPackage(lock)
            try:
                task_channel.request_sync(_NODE_FETCH_COMMAND, {'provider': provider}, sink=package)
            except (ChannelError, ChannelUnavailable, OSError) as e:
                raise TaskNodesError(f'Refusing to run: node {provider} could not be fetched ({e})') from e
            replace_unmarked = (
                bool(_env_dir) and bool(sources) and not _env_holds_nodes and not _same_folder(sources, nodes_dir)
            )
            was_unmarked = replace_unmarked and os.path.isdir(folder) and _digest(folder, provider) is None
            backup_dir: Optional[str] = None
            backup_copy: Optional[str] = None
            if was_unmarked:
                # Keep the replaced unmarked copy inside a staging folder beside nodes/ until the run can no
                # longer be refused (_install_and_resolve), so a refused run restores the engine's original
                # folder instead of deleting it. Uses node_packages._STAGING so _sweep also cleans it up after a hard crash.
                backup_dir = tempfile.mkdtemp(prefix=node_packages._STAGING, dir=nodes_dir)
                backup_copy = os.path.join(backup_dir, module)
                try:
                    shutil.move(folder, backup_copy)
                except OSError as e:
                    shutil.rmtree(backup_dir, ignore_errors=True)
                    raise TaskNodesError(f'Refusing to run: node {provider} could not be installed ({e})') from e
            try:
                node_packages.unpack(module, package.getvalue(), sha256, nodes_dir, replace_unmarked=replace_unmarked)
            except (node_packages.NodePackageInvalid, OSError, UnicodeDecodeError) as e:
                if backup_copy is not None and backup_dir is not None:
                    _restore_kept(folder, backup_copy, backup_dir)
                raise TaskNodesError(f'Refusing to run: node {provider} could not be installed ({e})') from e
            if was_unmarked:
                warning(f'Replaced unmarked node folder {folder} with served {provider}')
            # Only a folder this run wrote: unpack keeps a folder with no digest mark (the engine's own copy)
            try:
                installed = _digest(folder, provider) == sha256
            except TaskNodesError:
                if backup_copy is not None and backup_dir is not None:
                    # The copy just unpacked over the engine's folder cannot be told apart: put the engine's back
                    shutil.rmtree(folder, ignore_errors=True)
                    _restore_kept(folder, backup_copy, backup_dir)
                raise
            if installed:
                _installed_now.append((folder, sha256))
                if backup_copy is not None and backup_dir is not None:
                    _replaced_now[folder] = (backup_copy, backup_dir)
            elif backup_copy is not None and backup_dir is not None:
                _restore_kept(folder, backup_copy, backup_dir)
            debug(f'installed node {provider} v{node.get("version")} into {folder}')
        finally:
            try:
                os.remove(lock)
            except OSError:
                pass
    return list(modules)


#: The node folders this run unpacked (``_install_nodes``) with the digest it unpacked into each, for
#: ``_remove_installed``
_installed_now: List[Tuple[str, str]] = []

#: Kept backups of unmarked node folders replaced by ``_install_nodes``: folder -> (backup_copy, backup_dir)
_replaced_now: Dict[str, Tuple[str, str]] = {}


def _restore_kept(folder: str, backup_copy: str, backup_dir: str) -> None:
    """Put a replaced unmarked folder's kept copy back where nothing stands now, then drop its emptied staging folder."""
    if not os.path.exists(folder) and os.path.isdir(backup_copy):
        try:
            shutil.move(backup_copy, folder)
        except OSError:
            pass
    if not os.path.isdir(backup_copy):
        shutil.rmtree(backup_dir, ignore_errors=True)


def _discard_replaced() -> None:
    """Delete the kept copies of unmarked node folders once the run can no longer be refused."""
    while _replaced_now:
        _, (_, backup_dir) = _replaced_now.popitem()
        shutil.rmtree(backup_dir, ignore_errors=True)


def _remove_installed() -> None:
    """Remove the node folders this run unpacked, after their requirements could not be compiled.

    Every engine process compiles its constraints from all of the nodes folder as it starts, the server's
    too. A node this run brought that cannot be installed with what is there would refuse every one of
    them, not only this run, until someone deleted the folder by hand: the run that brought it takes it
    away again. A folder that was there before this run stays (and an unmarked folder this run replaced
    is restored from its kept copy).

    The nodes folder is shared by every run on the host, and ``_install_nodes`` releases a node's lock as
    soon as the node is unpacked: another run may have installed its own version into the folder since, or
    be loading it. So each folder is taken away (or restored) only under its lock and only while it still
    holds the digest this run unpacked; otherwise the folder is another run's now and stays, and only this
    run's kept copy of the replaced folder is dropped. A run that found this digest already in place took
    no lock and is not seen here: its folder is still removed (or restored) under it.
    """
    from ai.common import node_packages

    while _installed_now:
        folder, sha256 = _installed_now.pop()
        replaced = _replaced_now.pop(folder, None)
        parent, module = os.path.dirname(folder), os.path.basename(folder)
        if not parent or not module:
            if replaced is not None:
                shutil.rmtree(replaced[1], ignore_errors=True)
            continue
        lock = os.path.join(parent, f'.rrnode-lock-{module}')
        try:
            _acquire_node_lock(lock, wait=min(_NODE_LOCK_ROLLBACK_WAIT_SECONDS, _NODE_LOCK_WAIT_SECONDS))
        except (TaskNodesError, OSError) as e:
            # Another run holds the folder: it is that run's to install, so this one leaves it as it is
            debug(f'kept {folder}: its lock could not be taken to remove it ({e})')
            if replaced is not None:
                shutil.rmtree(replaced[1], ignore_errors=True)
            continue
        try:
            try:
                current = node_packages.digest_of(folder)
            except (OSError, UnicodeDecodeError):
                current = None
            if current is None and not os.path.exists(folder):
                # The folder is gone already (nothing of another run stands there): put the engine's kept copy back
                if replaced is not None:
                    _restore_kept(folder, *replaced)
                    debug(f'restored {folder} from kept copy: the folder was gone at rollback')
                else:
                    debug(f'{folder} was gone at rollback: nothing to remove')
                continue
            if current != sha256:
                # Another run installed its own version here after this one released the lock (or took it away)
                debug(f'kept {folder}: another run installed it since')
                if replaced is not None:
                    shutil.rmtree(replaced[1], ignore_errors=True)
                continue
            shutil.rmtree(folder, ignore_errors=True)
            if replaced is not None:
                backup_copy, backup_dir = replaced
                try:
                    if os.path.isdir(backup_copy) and not os.path.exists(folder):
                        shutil.move(backup_copy, folder)
                    debug(f'restored {folder} from kept copy after refusing the run')
                except OSError as e:
                    # The rollback goes on: the other folders still go, and the run reports its own refusal
                    warning(f'could not restore {folder} from its kept copy {backup_copy} ({e})')
                finally:
                    if not os.path.isdir(backup_copy):
                        shutil.rmtree(backup_dir, ignore_errors=True)
            else:
                debug(f'removed {folder}: its requirements could not be compiled with the nodes already here')
        finally:
            try:
                os.remove(lock)
            except OSError:
                pass


def _open_channel_and_install(server: Optional[Any], future: Optional[Any] = None) -> Optional[List[str]]:
    """Let the engine connect, install the run's nodes over the channel, then close the start-up phase.

    ``>CHN*1`` tells the engine the listener is up; it dials in, and the
    run's start-up requests (``_install_nodes``) are answered until
    ``>CHN*2``. A listener that is not up yet is announced when it binds
    (``_announce_channel``): that run goes on with the nodes on disk, since
    the pipeline must not wait on a server that may never bind.

    Args:
        server: The WebServer from ``_setup_shared_web_server``, or ``None``.
        future: The ``serve()`` future, or ``None`` when there is no server.

    Returns:
        ``_install_nodes``'s result: the folder names of this run's nodes, or None when it loads every node
        on disk.

    Raises:
        TaskNodesError: A node the pipeline names could not be installed.
    """
    if not _is_listening(server):
        _announce_channel(server, future)
        return None
    _channel_signal('1')
    try:
        return _install_nodes()
    except TaskNodesError:
        # The run is refused before its nodes' requirements were ever compiled together: what it unpacked
        # so far is taken away again, as after a compile that fails (``_remove_installed``)
        _remove_installed()
        raise
    finally:
        # Whatever happened, the start-up phase ends: the engine must not wait on it
        _channel_signal('2')


def _announce_channel(server: Optional[Any], future: Optional[Any] = None) -> None:
    """Tell the engine the listener is up, then that startup requests are over, whenever the listener binds.

    The path for a listener that was not up when the run reached this point
    (``_open_channel_and_install`` is the usual one): no start-up request is
    made, so the startup phase closes at once. A server that
    never bound gets no signal: the engine would dial a port nobody holds.

    A listener that is not up yet, on a server that is still starting (a
    loaded machine can take longer than the startup budget), is announced
    when it binds, by a watcher, and not never: the startup wait gives up
    after its budget so the subprocess goes on, and before this the engine
    was then never told, so it never dialled the data channel and the
    pipeline's input never arrived. The watcher stops without a signal if
    ``serve()`` ends first.

    Args:
        server: The WebServer from ``_setup_shared_web_server``, or ``None``.
        future: The ``serve()`` future, or ``None`` when there is no server.
    """
    if _is_listening(server):
        _channel_signal('1')
        _channel_signal('2')
        return
    if server is None or future is None or future.done():
        return

    def announce_when_listening() -> None:
        """Poll until the listener binds (signal) or ``serve()`` ends (no signal)."""
        while not future.done():
            if _is_listening(server):
                debug('shared WebServer began listening after the startup wait; announcing the channel now')
                _channel_signal('1')
                _channel_signal('2')
                return
            time.sleep(_SHARED_SERVER_POLL_INTERVAL_SECONDS)

    threading.Thread(target=announce_when_listening, name='announce-channel', daemon=True).start()


def require_shared_web_server(node_name: str) -> Any:
    """Return the shared WebServer, or explain why there isn't one.

    For source nodes that cannot work without an HTTP listener (webhook,
    chat, dropper, telegram-in-webhook-mode). Without this guard the
    caller dereferences ``None`` and the pipeline fails with a bare
    ``AttributeError: 'NoneType' object has no attribute 'app'`` raised
    out of ``scanObjects``, which says nothing about the cause.

    The server only exists when ``node.py`` was the process entry point
    AND ``--data_port`` was supplied — see :pyfunc:`_setup_shared_web_server`.

    Args:
        node_name: Node reporting the failure, used in the message.

    Returns:
        The shared ``WebServer`` instance.

    Raises:
        RuntimeError: When no shared WebServer was created.
    """
    server = shared_web_server
    if server is None:
        raise RuntimeError(
            f'The `{node_name}` node needs the shared web server that `ai/node.py` '
            f'creates, but none exists in this process. It is created only when '
            f'`node.py` is the entry point and `--data_port=N` is passed — which is '
            f'what EaaS does for every pipeline subprocess. A pipeline whose source '
            f'is `{node_name}` cannot run outside that path.'
        )
    return server


def _teardown_shared_web_server(server: Optional[Any], future: Optional[Any]) -> None:
    """Stop the shared WebServer and wait briefly for serve() to return.

    Called from ``run()``'s ``finally`` block. Must be exception-safe so
    cleanup never masks the original error path. A failure here is logged
    via ``debug`` but never re-raised.

    Args:
        server: The WebServer instance returned by ``_setup_shared_web_server``.
            ``None`` for legacy invocations — the function is a no-op.
        future: The concurrent future returned by ``run_coroutine_threadsafe``.
            ``None`` is tolerated for symmetry / partial-setup paths.
    """
    if server is None:
        return

    try:
        server.stop()
    except Exception as e:
        debug(f'shared WebServer stop() raised: {e}')

    # `server.stop()` only flips `should_exit`; `serve()` keeps running
    # until uvicorn closes sockets, drains in-flight requests, and fires
    # `on_shutdown`. Wait for `serve()` to actually return BEFORE the
    # caller's `_stop_event_loop()` closes `server_loop` underneath it.
    # Swallow any exception so cleanup never masks the original error
    # path that triggered teardown.
    if future is not None:
        try:
            future.result(timeout=_SHARED_SERVER_SHUTDOWN_TIMEOUT_SECONDS)
        except Exception as e:
            debug(f'shared WebServer serve() future raised: {e}')


def _compile_requirements(modules: Optional[List[str]]) -> None:
    """Resolve the requirement files of this run's nodes, and of no other node, before any loads.

    The installer resolves the engine's own set by itself and keeps its
    versions fixed (``depends.ensure_constraints``). The folders of the nodes
    this run's pipeline uses are named to it here, each where the run loads it
    from (the node sources of ``--nodes=<folder>``, else the nodes folder), so
    one compile covers exactly this run's nodes, under those fixed versions. A
    node folder another run left in the nodes folder is no input. Doing it
    here, rather than in the first node's own install, ends a run whose nodes
    cannot be installed (with the engine, or together) before the pipeline
    loads, with the node, or the two nodes, named.

    Args:
        modules: The folder names of this run's nodes (``_install_nodes``), or None for a run with no
            manifests to go by.

    Raises:
        TaskRequirementsError: A node cannot be installed with the engine, two of them cannot together, or
            the constraints could not be compiled at all.
    """
    from depends import depends, use_node_folders
    from rocketlib import nodesSourceDir

    sources = nodesSourceDir()
    nodes_dir = _nodes_dir()
    if modules is None:
        # No manifests to go by: the engine loads every folder it holds, so every one is this run's
        modules = sorted(name for name in os.listdir(nodes_dir)) if os.path.isdir(nodes_dir) else []
    folders = []
    for module in modules:
        # The shared core is the engine's own, resolved with it
        if module == 'core':
            continue
        in_sources = os.path.join(sources, module) if sources else ''
        folders.append(in_sources if in_sources and os.path.isdir(in_sources) else os.path.join(nodes_dir, module))
    use_node_folders(folders)
    try:
        depends()
    except RuntimeError as e:
        # RequirementsConflict names the nodes; any other failure of the compile refuses the run as well:
        # every install of this run would be made against constraints that are not there
        message = f'Refusing to run: {e}'
        warning(message)
        # What this run unpacked is taken away again, or the same failure meets every later engine start
        _remove_installed()
        raise TaskRequirementsError(message) from e


def _install_and_resolve(server: Optional[Any], future: Optional[Any] = None) -> Optional[List[str]]:
    """Install this run's nodes, then resolve their requirements, in the order ``run()`` needs.

    A run with a folder of its own resolved its nodes' packages before it imported anything
    (``_prepare_environment``), so once its nodes are installed it can no longer be refused: the kept
    copies of unmarked folders it replaced (``_replaced_now``, made only with ``_env_dir`` set) are
    discarded here. Any other run compiles the constraints its nodes install against
    (``_compile_requirements``), and keeps no copies.

    Args:
        server: The WebServer from ``_setup_shared_web_server``, or ``None``.
        future: The ``serve()`` future, or ``None`` when there is no server.

    Returns:
        ``_open_channel_and_install``'s result.

    Raises:
        TaskNodesError: A node the pipeline names could not be installed.
        TaskRequirementsError: The run's nodes' requirements could not be compiled.
    """
    modules = _open_channel_and_install(server, future)
    if _env_dir:
        _discard_replaced()
    else:
        _compile_requirements(modules)
    if os.environ.get('RR_CUSTOM_NODES'):
        _install_requirements(modules)
    return modules


def _install_requirements(modules: Optional[List[str]]) -> None:
    """Install the requirement files of each node this run fetched, in a container for custom nodes.

    A published node that runs in a container of its own gets its packages with its bundle and need not ask
    for them (``load_depends``). The same node runs here when it cannot run there, and must find them
    before its first import.

    Args:
        modules: The folder names of this run's nodes (``_install_nodes``); None for a run that fetched none.

    Raises:
        TaskRequirementsError: A node's packages could not be installed.
    """
    from depends import depends

    for module in modules or []:
        try:
            # The files its bundle is made of (ai.nodebox.bundle): every requirement*.txt at the node's top
            for path in sorted(
                glob.glob(os.path.join(glob.escape(os.path.join(_nodes_dir(), module)), 'requirement*.txt'))
            ):
                depends(path)
        except RuntimeError as e:
            message = f'Refusing to run: {e}'
            warning(message)
            raise TaskRequirementsError(message) from e


def run():
    """
    Execute the script.
    """
    # See the module top: a task that should hide its /proc entries and could
    # not must not run pipeline code.
    if _proc_private_error:
        message = f'Refusing to run: could not make the task process private ({_proc_private_error})'
        warning(message)
        raise TaskNotPrivateError(message)

    # The packages of this run's nodes, into the run's own folder. Before every import below: a node may
    # bring another version of a package they load, and this run must import that one
    _prepare_environment()

    # Every certificate this run checks is checked against the operating system's trust store from here on
    # (ai.common.ssl). Right after the run's packages are resolved, so what the switch imports is the run's own
    # version, and before the rest of the run's imports, so no library this run loads can keep a reference to the
    # ssl.SSLContext class the switch replaces (botocore and pymongo do, and recurse without end when they build
    # a context on it after the switch)
    from ai.common.ssl import ensure as use_os_trust_store

    use_os_trust_store()

    # The engine's metrics next, before any node code is loaded: importing
    # them hands the engine its snapshot and task hooks once, and an
    # engine whose C++ and Python halves do not match fails here, at its start
    import ai.web.metrics  # noqa: F401

    # Inject mock modules path if set (for testing): RR_MOCK, which the server
    # hands its engines by name. Imported here, not at the top: importing
    # ai.common resolves its requirements, which this process does later anyway
    from ai.common.server_env import mocks_path

    mock_path = mocks_path()
    if mock_path:
        sys.path.insert(0, mock_path)

    # The operator's outbound proxy and CA file (RR_OUTBOUND_PROXY, RR_OUTBOUND_CA_FILE), from this task's
    # own environment, before any node is loaded: every node's own client takes them from here. A value
    # that cannot be used (a CA file that is not in this task, say) stops the task now, in words that
    # name the variable, not on its first call out
    from ai.common.utils import outbound

    # Normalised first, in this process's environment: the engine's C++ connectors read the CA file's
    # path from there (engLib/egress), with no stripping and following no symbolic link
    outbound.normalize_environment()
    outbound.set_current(outbound.read_settings())

    # Start the global event loop for async operations
    _start_event_loop()

    # Bootstrap the shared subprocess WebServer (if EaaS passed --data_port).
    # Must happen BEFORE processArguments because that call blocks the main
    # thread for the pipeline's lifetime; the WebServer runs concurrently
    # on the existing server_loop daemon thread. Exposing as a module
    # global so source nodes can pick it up later via
    # `from ai.node import shared_web_server` inside their _run().
    global shared_web_server
    shared_web_server, _shared_web_server_future = _setup_shared_web_server()

    # CRITICAL — `__main__` vs `ai.node` module duality.
    #
    # engine.exe spawns this file as a script, so Python loads it as
    # `sys.modules['__main__']`. The `global shared_web_server` above
    # therefore writes to `__main__.shared_web_server`. When source nodes
    # later do `from ai import node`, Python would otherwise
    # import the file AGAIN as `sys.modules['ai.node']` — a SEPARATE module
    # that would re-run all top-level code, INCLUDING creating a second
    # `server_loop` daemon thread (see `_create_loop()` at module top).
    # Source nodes would then see `ai.node.server_loop` (loop B) while the
    # shared `WebServer.serve()` was scheduled on `__main__.server_loop`
    # (loop A) — two unaware event loops, broken cross-thread scheduling.
    #
    # Aliasing `ai.node` to this very module object via `setdefault` makes
    # both names resolve to the same module: same `server_loop`, same
    # `shared_web_server`, no second module evaluation.
    #
    # Thread-safety: this runs ONCE on the main thread before
    # `processArguments` starts the C engine (which is what eventually
    # spawns the source-node threads). Single-writer, sequenced-before
    # any reader. No lock needed; Python's GIL guarantees atomicity of
    # the attribute store.
    try:
        _ai_node_mod = sys.modules.setdefault('ai.node', sys.modules[__name__])
        _ai_node_mod.shared_web_server = shared_web_server
    except Exception as e:
        debug(f'failed to mirror shared_web_server into ai.node: {e}')

    # Let the engine connect now, before the pipeline exists, and install the
    # nodes the pipeline names that are not on disk at the version the rail serves
    modules = _install_and_resolve(shared_web_server, _shared_web_server_future)

    # An engine starts with no node. Now that this run's are installed, load
    # them: the node folder it was started with (--nodes=<folder>) first, then
    # the shared core and this run's own folders of the nodes folder beside the
    # engine, and no other run's. A run whose nodes are all in its own folder
    # names none beside the engine: a folder of that name there is another
    # run's version
    from ai import ensure_nodes_namespace
    from rocketlib import loadInstalledNodes

    ensure_nodes_namespace()
    loadInstalledNodes([] if _env_dir and _env_holds_nodes and modules is not None else modules)

    # Block direct GPU library imports (torch, tensorflow, etc.) when running
    # in model server mode — all GPU inference goes through ModelClient RPC
    from ai.common.models.gpu_guard import install_gpu_guard

    install_gpu_guard()

    # This will actually do the dependency loading and start the main process
    from rocketlib import processArguments, monitorStatus

    # The node packages' shared baseline (requests, numpy, ...) installs HERE,
    # on the engine's run path, never at import: `nodes` is a namespace
    # package with no `__init__.py`, so a validator import (CONFIG mode,
    # plan 5.6.6) resolves no pip. Every `nodes` root contributes its own.
    from ai import install_node_baseline

    install_node_baseline()

    # Update the status
    monitorStatus('Loading pipeline')

    try:
        # Start the main engine process (this will block)
        processArguments(sys.argv)
    finally:
        # Tear down the shared WebServer (if any) before the event loop
        # closes — its serve() coroutine is running on server_loop.
        _teardown_shared_web_server(shared_web_server, _shared_web_server_future)
        shared_web_server = None
        # Mirror the reset to ai.node (see comment at the assignment above).
        try:
            _ai_node_mod = sys.modules.get('ai.node')
            if _ai_node_mod is not None:
                _ai_node_mod.shared_web_server = None
        except Exception:
            pass
        # Stop the event loop on exit
        _stop_event_loop()


if __name__ == '__main__':
    try:
        run()

    except TaskNodesError as e:
        # Said where the engine reads it, then the same non-zero exit
        warning(str(e))
        sys.exit(1)

    except (TaskNotPrivateError, TaskRequirementsError):
        # Non-zero exit with no >EXIT event: the engine records the task as
        # ended abnormally rather than completed.
        sys.exit(1)

    except Exception as e:
        if os.environ.get('RR_CUSTOM_NODES'):
            # In a container for custom nodes, a run that failed before the engine took it over (an import that
            # fails, say) is not a completed one
            warning(f'Refusing to run: {type(e).__name__}: {e}')
            sys.exit(1)
        debug(e)

    except (KeyboardInterrupt, SystemExit):
        pass
