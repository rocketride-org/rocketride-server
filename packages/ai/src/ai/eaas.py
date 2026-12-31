"""
EaasServer: WebSocket Proxy for DAP-Based Mid-Tier Services.

This module implements the middle layer in a three-tier distributed pipeline.
It serves as a proxy that forwards Debug Adapter Protocol (DAP) traffic over WebSockets
between clients (such as ALB servers) and backend engines.

Primary Responsibilities:
-------------------------
1. Acts as the mid-tier of the pipeline stack, bridging the frontend ALB layer with backend engine nodes.
2. Accepts incoming WebSocket connections on `/task/service`.
3. On receiving an 'execute' command, it initiates a new backend engine with the appropriate pipeline configuration.
4. On 'terminate', it stops the task and tears down associated WebSocket connections.
5. Commands with no handler on the connection are refused explicitly rather than silently accepted.

Modules:
--------
- pipe: Pipeline management
- chat: Chat/conversation handling
- dropper: File drop handling
- clients: Client connection management
- task: Task execution and management
- task_http: HTTP task endpoints
- profiler: Performance profiling

Usage:
    engine ai/eaas.py [options]
"""

# Remove auto-added script directory to avoid import conflicts with the ai package
import sys as _sys

if _sys.path and (_sys.path[0].endswith('ai') or _sys.path[0].endswith('ai\\') or _sys.path[0].endswith('ai/')):
    _sys.path.pop(0)

# Started as the server: every certificate this process checks is checked against the operating system's trust
# store from here on (ai.common.ssl). Before any other import, so no library this process loads can keep a
# reference to the ssl.SSLContext class the switch replaces (botocore and pymongo do, and recurse without end
# when they build a context on it after the switch). Not when this file is imported as a module (the tests)
if __name__ == '__main__':
    from ai.common.ssl import ensure as _use_os_trust_store

    _use_os_trust_store()

import argparse
import asyncio
import errno
import logging
import os
import re
import socket
import tempfile
from typing import Any, Dict, List, Optional

from rocketlib import warning

from ai.common.server_env import check_server_environment
from ai.constants import CONST_EAAS_SOCKET_BUFFER_BYTES, CONST_TASK_DATA_PATH
from ai.modules.task.launcher import RUNTIMES
from ai.proc_privacy import make_process_private, should_make_private
from ai.web import WebServer
from ai.web.server import is_engine_cancelled


def _bind_listen_sockets(server: Any) -> List[socket.socket]:
    """Bind a fixed TCP port before ``init_account`` writes to the store.

    Returns the bound sockets (passed to ``server.serve(sockets=...)`` so there
    is no TOCTOU gap), or an empty list for ephemeral port 0, UDS/FD configs,
    or test doubles. Exits with uvicorn's ``STARTUP_FAILURE`` code (3) if a
    resolved address cannot be bound (e.g. ``EADDRINUSE``).
    """
    uvicorn_server = getattr(server, 'server', None)
    cfg = getattr(uvicorn_server, 'config', None)
    if cfg is None or cfg.uds is not None or cfg.fd is not None or not cfg.port:
        return []
    try:
        infos = socket.getaddrinfo(cfg.host or None, cfg.port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    except OSError as exc:
        detail = exc.strerror.lower() if exc.strerror else str(exc)
        logging.getLogger('uvicorn.error').error(
            'error while attempting to bind on address %r: %s', (cfg.host, cfg.port), detail
        )
        raise SystemExit(3) from None

    seen = set()
    sockets: List[socket.socket] = []
    last_skipped: Optional[OSError] = None
    for af, socktype, proto, _canonname, sockaddr in infos:
        key = (af, socktype, proto, sockaddr)
        if key in seen:
            continue
        seen.add(key)
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(af, socktype, proto)
            if os.name == 'posix':
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if af == socket.AF_INET6 and hasattr(socket, 'IPV6_V6ONLY'):
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind(sockaddr)
            sock.listen(getattr(cfg, 'backlog', 2048))
        except OSError as exc:
            if sock is not None:
                sock.close()
            if exc.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                last_skipped = exc
                continue
            for bound in sockets:
                bound.close()
            detail = exc.strerror.lower() if exc.strerror else str(exc)
            logging.getLogger('uvicorn.error').error(
                'error while attempting to bind on address %r: %s', sockaddr[:2], detail
            )
            raise SystemExit(3) from None
        sockets.append(sock)

    if not sockets and last_skipped is not None:
        raise last_skipped
    return sockets


def _make_engine_private() -> None:
    """Make the engine's /proc entries private when hosted or opted in (see ai.proc_privacy).

    Logged, never fatal: the engine keeps serving rather than crash-looping.
    """
    if not should_make_private():
        return
    try:
        make_process_private()
    except Exception as e:
        warning(f'could not make the engine process private: {e}')


def _require_current_settings() -> None:
    """Refuse to serve with a retired ROCKETRIDE_* spelling of a server setting in the environment.

    The server's own settings are RR_* names (ai.common.server_env): a retired
    spelling would reach every pipeline and every engine, and would be ignored.
    On a hosted engine the environment its tasks would be handed is checked
    too (an ``RR_SUBPROCESS_ENV`` entry it would have to narrow, a credentialed
    package index or proxy), so a bad entry stops the boot rather than every
    task's start. Hosted is told as every task's start tells it
    (``_is_saas_engine``): the ``--saas`` startup argument, or the account's
    ``saas`` capability, which is readable here: ``ai.account`` is imported,
    and its provider chosen by ``--saas``, when this module's imports load the
    task engine, and the capability is a class attribute the ``.env`` does not
    change.
    """
    from ai.modules.task.task_engine import _is_saas_engine

    try:
        check_server_environment(hosted=_is_saas_engine())
    except EnvironmentError as e:
        raise SystemExit(str(e))


#: The interpreter's switch interval when RR_SWITCH_INTERVAL_MS names none, in milliseconds (Python's own is 5).
DEFAULT_SWITCH_INTERVAL_MS = 1.0

#: The values RR_SWITCH_INTERVAL_MS may take, in milliseconds.
SWITCH_INTERVAL_RANGE_MS = (0.5, 5.0)


def switch_interval_seconds(environ: Any = os.environ) -> float:
    """
    The interpreter's switch interval for this server, in seconds: RR_SWITCH_INTERVAL_MS, else 1 ms.

    One thread's CPU-bound work (a frame-sized bound list being written, a
    large result being shaped) makes every I/O-bound thread wait up to the
    switch interval each time it takes the interpreter back, so a shorter interval
    keeps other callers' reads short with the busy call no slower. The value trades a little switching overhead in CPU-heavy
    work for shorter waits for everything else; an operator can put it back
    without a release.

    Args:
        environ: The environment it is read from.

    Returns:
        The interval in seconds.

    Raises:
        SystemExit: The value is not a number from 0.5 to 5: the server does not start.
    """
    text = str(environ.get('RR_SWITCH_INTERVAL_MS', '') or '').strip()
    if not text:
        return DEFAULT_SWITCH_INTERVAL_MS / 1000.0
    low, high = SWITCH_INTERVAL_RANGE_MS
    try:
        value = float(text)
    except ValueError:
        value = float('nan')
    if not low <= value <= high:
        raise SystemExit(
            f'RR_SWITCH_INTERVAL_MS is {text!r}: it must be a number of milliseconds from {low:g} to {high:g} '
            f'(the interpreter switch interval; unset means {DEFAULT_SWITCH_INTERVAL_MS:g})'
        )
    return value / 1000.0


def _set_switch_interval() -> None:
    """Set the interpreter's switch interval once, at server start, and say so (RR_SWITCH_INTERVAL_MS)."""
    seconds = switch_interval_seconds()
    _sys.setswitchinterval(seconds)
    print(f'  Switch interval: {seconds * 1000:g} ms')


def _require_writable_task_data(path: str = CONST_TASK_DATA_PATH) -> None:
    """Refuse to serve when tasks could not write their data.

    In the self-hosted image this is the /opt/data volume. One created by an older
    image belongs to that image's user (uid 999), not uid 1000: the server would look
    healthy and every pipeline would fail with Permission denied.
    """
    try:
        os.makedirs(path, exist_ok=True)
        # A real write: os.access does not see read-only mounts
        with tempfile.NamedTemporaryFile(dir=path):
            pass
    except OSError as e:
        uid, gid = os.getuid(), os.getgid()
        raise SystemExit(
            f'{path} is not writable by uid {uid}: {e}\n'
            f'A volume created by an older image is owned by its old user. Fix it once with:\n'
            f'  docker run --rm -v <volume>:{path} alpine chown -R {uid}:{gid} {path}'
        )


_STORE_URL_TOKEN = re.compile(r'[^\s"\'<>()\[\]{},]+')


async def _require_store() -> None:
    """Refuse to serve when the store RR_STORE_URL names is missing or cannot be reached.

    The server never creates its store: a missing bucket or container stops the
    start, naming it, rather than letting the server look healthy while every
    file operation fails. The check is the store's own probe (``IStore.probe``):
    one test file written, read back and deleted under the store's own prefix,
    at most ``PROBE_TIMEOUT_SECONDS``, made here once, in the server
    process only. A store URL that cannot be opened at all is refused the same
    way. No credential reaches the sentence: URLs in it are redacted and a name
    with ``userinfo@`` is masked.

    Raises:
        SystemExit: The store is missing, cannot be reached, or cannot be opened; the message says what to do.
    """
    from ai.account.store import Store, StoreUnavailable, store_display_url
    from ai.account.store_providers.filesystem.filesystem import defer_startup_sweep
    from ai.web.access_log import redact_text

    def redact(text: str) -> str:
        """Mask userinfo in store URLs even when the secret holds ``/``, ``?`` or ``#`` before ``@``."""

        def mask_token(match: re.Match) -> str:
            word = match.group(0)
            return store_display_url(word) if '://' in word else word

        # Mask userinfo before redact_text so a '?' or sensitive query parameter inside a secret cannot hide the '@'
        return redact_text(_STORE_URL_TOKEN.sub(mask_token, text))

    reach = (
        "Check the server's credentials and network for it (RR_STORE_SECRET_KEY, or the server's own cloud "
        'identity), then start the server again.'
    )
    try:
        with defer_startup_sweep():
            store = Store.instance()
    except Exception as e:  # noqa: BLE001 - any failure to open the store refuses the start, named
        raise SystemExit(redact(f'The store RR_STORE_URL names could not be opened: {e}. {reach}')) from None
    try:
        await store.raw_store().probe()
    except StoreUnavailable as e:
        if e.missing:
            raise SystemExit(
                redact(
                    f'{e.what} (RR_STORE_URL) does not exist. The server never creates its store: create it, '
                    'or point RR_STORE_URL at one that exists, then start the server again.'
                )
            ) from None
        raise SystemExit(redact(f'{e.what} (RR_STORE_URL) could not be reached: {e.reason}. {reach}')) from None


def _normalize_modelserver(address: str) -> str:
    """Give a bare --modelserver port ('5590') the host it names: localhost.

    Tasks receive the address as given. Naming the host here means every task gets
    the same explicit address, and a launcher that runs tasks outside this host
    (the docker runtime planned in #2593) has a loopback host to rewrite; a bare
    port has none. HOST:PORT and full URLs pass through unchanged.
    """
    if address and address.isdigit():
        return f'localhost:{address}'
    return address


def _int_in_range(minimum: int, maximum: Optional[int] = None):
    """Return an argparse type validator requiring an integer within ``[minimum, maximum]``."""

    def parse(value: str) -> int:
        try:
            parsed = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f'invalid int value: {value!r}') from None
        if parsed < minimum or (maximum is not None and parsed > maximum):
            bound = f'between {minimum} and {maximum}' if maximum is not None else f'at least {minimum}'
            raise argparse.ArgumentTypeError(f'must be {bound} (got {parsed})')
        return parsed

    return parse


def create_parser() -> argparse.ArgumentParser:
    """Create argument parser for EAAS server."""
    parser = argparse.ArgumentParser(
        prog='eaas-server',
        description='EAAS WebSocket Proxy Server',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Start with defaults (port 5565)
  engine ai/eaas.py

  # With model server on default port
  engine ai/eaas.py --modelserver=5590

  # With model server on remote host
  engine ai/eaas.py --modelserver=192.168.1.100:5590

  # Custom port and model server
  engine ai/eaas.py --port=5566 --modelserver=5590

  # Verbose logging
  engine ai/eaas.py --verbose
""",
    )

    # Server configuration
    parser.add_argument(
        '--host',
        default='localhost',
        help='Server host/interface to bind (default: localhost). Use 0.0.0.0 for all interfaces.',
    )
    parser.add_argument(
        '--port',
        type=int,
        default=5565,
        help='Server port (default: 5565)',
    )

    # Model server
    parser.add_argument(
        '--modelserver',
        metavar='ADDRESS',
        default=None,
        help='Model server address (PORT or HOST:PORT). Passed to tasks for AI model inference.',
    )

    # Task port allocation
    parser.add_argument(
        '--base_port',
        type=_int_in_range(1, 65535),
        default=20000,
        help='Base port for task data/debug allocation (default: 20000, range: base to base+port_window-1)',
    )
    parser.add_argument(
        '--port_window',
        type=_int_in_range(1),
        default=10000,
        help='Number of task ports allocated from base_port (default: 10000, range: base to base+port_window-1)',
    )

    # Task runtime
    parser.add_argument(
        '--runtime',
        choices=RUNTIMES,
        default=RUNTIMES[0],
        help='How tasks run: spawn (a child process of this engine, the default), docker (a container per '
        'task) or k8s (a Kubernetes Job per task)',
    )

    # Logging
    parser.add_argument(
        '--verbose',
        '-v',
        action='store_true',
        help='Enable verbose/debug logging',
    )

    # SaaS mode — load the SaaS account implementation instead of OSS
    parser.add_argument(
        '--saas',
        action='store_true',
        help='Enable SaaS account implementation (requires extension overlay)',
    )

    # No longer read; accepted so a launcher that still passes it starts
    parser.add_argument('--node_path', help=argparse.SUPPRESS)

    return parser


async def _watch_cancel(target: asyncio.Task[Any], interval: float = 0.05) -> None:
    """Cancel ``target`` as soon as the engine's global cancel flag is set."""
    while not is_engine_cancelled():
        await asyncio.sleep(interval)
    target.cancel()


async def _shutdown_prepared_server(server: Any) -> None:
    """Run registered module shutdown hooks when startup aborts before ``server.serve()``."""
    on_shutdown = getattr(server, '_on_shutdown', None)
    if not callable(on_shutdown):
        return
    try:
        await on_shutdown()
    except Exception as exc:  # noqa: BLE001 - best-effort startup rollback
        warning(f'Cleanup of partially initialized server failed: {exc}')


async def _prepare_server(
    config: Dict[str, Any],
    prepared: Dict[str, Any],
) -> WebServer | None:
    """Run startup checks and register modules, recording the server for ``run()`` rollback on abort."""
    if is_engine_cancelled():
        return None

    _require_writable_task_data()
    if is_engine_cancelled():
        return None

    # Create the server. Every connection it accepts gets the server's socket buffers, unless the caller named
    # a size of its own
    config.setdefault('socketBufferBytes', CONST_EAAS_SOCKET_BUFFER_BYTES)
    server = WebServer(config=config, standardEndpoints=False)
    if is_engine_cancelled():
        return None

    # After WebServer, which loads the engine's .env: a retired ROCKETRIDE_*
    # spelling of a server setting refuses the start before anything reads one
    _require_current_settings()

    # After the .env is loaded (RR_SWITCH_INTERVAL_MS may live there), before anything runs: one value for the
    # whole server process
    _set_switch_interval()

    # After WebServer, which loads the engine's .env (RR_PROC_PRIVATE may live
    # there), and before serving, so before any task exists.
    _make_engine_private()
    if is_engine_cancelled():
        return None

    # After the .env is loaded (RR_STORE_URL may live there), before any module reads the store: a missing or
    # unreachable store stops the start here, naming it, instead of failing every file operation later
    await _require_store()
    if is_engine_cancelled():
        return None

    # Add our modules
    server.use('clients')
    # The task module checks the operator's outbound setting as it starts: one it cannot use
    # stops the boot here, naming the variable, as the checks above do
    from ai.modules.task.task_server import OutboundStartError

    # An engine starts with no node, and the server scans no installed node: it loads the shared core alone,
    # which holds the field definitions a node's settings form is resolved with, and each request resolves
    # the nodes it needs from the rail. A server started --nodes=<folder> (a developer's, a test suite's)
    # also reads that folder of node sources, so a node that exists only there, a test node or one being
    # written, can be run: such a node is the engine's own
    from ai import ensure_nodes_namespace
    from rocketlib import loadInstalledNodes

    ensure_nodes_namespace()
    loadInstalledNodes([])
    if is_engine_cancelled():
        return None

    from ai.modules.task.run_log import recover_spool_root

    await recover_spool_root()
    if is_engine_cancelled():
        return None

    try:
        server.use('task')
    except OutboundStartError as e:
        raise SystemExit(str(e)) from None

    prepared['server'] = server

    server.use('task_http')
    server.use('shell')
    server.use('mcp')
    if is_engine_cancelled():
        return None

    # Uniform entry point — OSS is a no-op; SaaS registers all HTTP routes
    # (Zitadel callback, Stripe webhook, Stripe Connect, Marketplace) and
    # initialises the database schema before the server starts accepting connections.
    from ai.account import account

    # Claim the listening port before seeding/init touches the store so a second
    # server that loses a port clash exits without writing anything
    prepared['sockets'] = _bind_listen_sockets(server)

    await account.init_account(server)
    if is_engine_cancelled():
        return None

    # Start the build worker after init_account so incomplete-deploy recovery
    # finishes before the startup build sweep inspects queued rows
    server.app.state.app_build.start()

    # The credential declarations of the platform's public nodes, from the rail's rows: the credential types
    # are settled from them. After init_account, which makes the rail readable and, on OSS, seeds it
    from ai.modules.task import node_store

    await node_store.refresh_declarations()
    if is_engine_cancelled():
        return None
    # A rail that cannot be read at the start stops the start, as a store that cannot be reached does: the
    # reason is in the log line above. A rail that is read and holds no node yet (a seed still running)
    # does not: a request that names a node whose type is not held reads them again (node_store._learn_types)
    unreadable = node_store.unavailable()
    if unreadable:
        raise SystemExit(f'{unreadable}. Start the server again once the rail can be read.')

    # The hold releases of the other server processes, on the bus
    # init_account just installed (SaaS's Redis one; OSS keeps the in-process
    # bus), before any command is served
    server.app.state.task.subscribe_server_bus()

    # The public-page catch-all registers LAST, after every module and account
    # route, so every real route wins (FastAPI matches in registration order).
    # It then builds the first page aggregate from the published app manifests.
    # Bounded: a slow store starts the engine on the legacy page list while the
    # build finishes in the background; a failed build keeps the legacy list
    # until the next platform app deploy event or the refresh backstop.
    from ai.modules.shell import register_public_pages

    await register_public_pages(server)
    if is_engine_cancelled():
        return None

    # Launch the filesystem store's stale-temporary sweep only after Uvicorn
    # has bound its listening sockets so a large store never contends for the
    # GIL during server boot.
    from ai.account.store import Store

    start_sweep = getattr(Store.instance().raw_store(), 'start_sweep', None)
    on_bound = getattr(server, 'on_bound', None)
    if callable(start_sweep) and callable(on_bound):
        on_bound(start_sweep)

    return server


async def run(config: Dict[str, Any] = None) -> None:
    """
    Entrypoint to run the EAAS WebSocket proxy server.

    Loads port and host from command-line arguments (or uses defaults),
    configures the server, and starts listening for connections.

    Args:
        config: Configuration dict (from argparse or programmatic use)
    """
    if is_engine_cancelled():
        return

    if config is None:
        config = {}

    # Parse command line if not provided programmatically
    if 'port' not in config:
        parser = create_parser()
        args = parser.parse_args()

        config['host'] = args.host
        config['port'] = args.port
        config['modelserver'] = args.modelserver
        config['base_port'] = args.base_port
        config['port_window'] = args.port_window
        config['runtime'] = args.runtime
        config['verbose'] = args.verbose
        if args.node_path is not None:
            warning("--node_path is no longer read: put a custom node in the engine's nodes/ directory")

    if 'base_port' in config:
        base_port = config['base_port']
        if isinstance(base_port, bool) or not isinstance(base_port, int) or not (1 <= base_port <= 65535):
            raise SystemExit(f'--base_port must be between 1 and 65535 (got {base_port!r})')
    if 'port_window' in config:
        port_window = config['port_window']
        if isinstance(port_window, bool) or not isinstance(port_window, int) or port_window < 1:
            raise SystemExit(f'--port_window must be at least 1 (got {port_window!r})')

    if config.get('modelserver'):
        config['modelserver'] = _normalize_modelserver(config['modelserver'])
        print(f'  Model Server: {config["modelserver"]}')
    if config.get('runtime') and config['runtime'] != 'spawn':
        print(f'  Task runtime: {config["runtime"]}')
    if config.get('verbose'):
        print('  Verbose logging: enabled')

    current = asyncio.current_task()
    watcher = asyncio.create_task(_watch_cancel(current)) if current is not None else None
    prepared: Dict[str, Any] = {'server': None, 'sockets': []}
    server: WebServer | None = None
    pending_exc: BaseException | None = None
    try:
        server = await _prepare_server(config, prepared)
    except asyncio.CancelledError as exc:
        if is_engine_cancelled():
            if current is not None:
                current.uncancel()
        else:
            pending_exc = exc
    except BaseException as exc:
        pending_exc = exc
    finally:
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                if current is not None and current.cancelling() > 0:
                    if is_engine_cancelled():
                        current.uncancel()
                    elif pending_exc is None:
                        pending_exc = asyncio.CancelledError()
                    if not watcher.done():
                        try:
                            await watcher
                        except asyncio.CancelledError:
                            pass

    rollback_target = server or prepared['server']
    sockets: List[socket.socket] = prepared['sockets']
    if pending_exc is not None:
        for sock in sockets:
            sock.close()
        if rollback_target is not None:
            await _shutdown_prepared_server(rollback_target)
        raise pending_exc

    if server is None or is_engine_cancelled():
        for sock in sockets:
            sock.close()
        if rollback_target is not None:
            await _shutdown_prepared_server(rollback_target)
        return

    # Start the FastAPI server loop on the port claimed before init_account (WebServer.serve owns shutdown on
    # early exit or lifespan completion)
    try:
        if sockets:
            await server.serve(sockets=sockets)
        else:
            await server.serve()
    finally:
        for sock in sockets:
            sock.close()


def main():
    """Run the EaaS server."""
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        # Ctrl-C is a clean stop (exit 0). A SystemExit — e.g. the stale-schema
        # exit raised by verify_database — is deliberately NOT caught: it carries
        # the intended exit code (1) to the caller and, being SystemExit, prints
        # no traceback at the top level.
        pass


if __name__ == '__main__':
    main()
