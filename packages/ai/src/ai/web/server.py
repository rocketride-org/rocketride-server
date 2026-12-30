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
WebServer — FastAPI/Uvicorn wrapper for AI service HTTP endpoints.

This module provides the WebServer class which wires together:
    - A FastAPI application instance with CORS, auth middleware, and lifespan hooks
    - A Uvicorn server instance configured from an optional dict of settings
    - Route registration helpers for both HTTP routes and WebSocket endpoints
    - A chain-of-responsibility authenticator system that validates incoming requests
    - Dynamic module loading via the /use endpoint and the use() method
    - Standard built-in routes: /ping, /use, /shutdown, /status, /version,
      /auth/callback

Usage::

    from ai.web.server import WebServer


    async def startup():
        print('Server ready')


    server = WebServer(
        config={'port': 8080, 'host': 'localhost'},
        on_startup=startup,
    )
    server.run()  # blocking — use server.serve() inside an async context
"""

import os
import re
import secrets
import signal
import socket
import sys
import threading
import urllib.parse
import uvicorn
import asyncio
import importlib
import time
from ai.common.server_env import load_server_dotenv
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Dict, Any, Callable, Awaitable, List, Optional, Set, Union, Tuple
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from ai.web import oauth_resource
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import BaseRoute, compile_path
import rocketlib
from rocketlib import debug, warning
from rocketride import CONST_WS_PING_INTERVAL, CONST_WS_PING_TIMEOUT
from ai.constants import (
    CONST_DEFAULT_WEB_HOST,
    CONST_DEFAULT_WEB_PORT,
    CONST_WEB_STOP_TIMEOUT_SECONDS,
    CONST_WEB_WS_MAX_SIZE,
)
from ai.web import exception, error, Result
from ai.account import account, AccountInfo, Reporter
from ai.common.retired_tokens import RETIRED_TASK_TOKEN_AUTH_MESSAGE, is_retired_task_token
from ai.common.server_env import CLIENT_KEY_ONLY_MESSAGE
from ai.modules import ALL as ALLOWED_MODULES
from .access_log import install_access_log_redaction
from .middleware import AuthMiddleware, PUBLIC_BY_PREDICATE
from .endpoints import use, ping, version, shutdown, status, auth_callback, vscode_oauth_bounce
from .denied import (
    CONST_ACCESS_DENIED_HTML,
    CONST_ACCESS_DENIED_TEXT,
    CONST_OTHER_HTML,
    CONST_OTHER_TEXT,
)

__all__ = ['WebServer', 'AccountInfo']

try:
    from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol as _BaseWSProtocol
except ImportError:  # pragma: no cover
    _BaseWSProtocol = None

if _BaseWSProtocol is not None:

    class _ReleasingWebSocketsProtocol(_BaseWSProtocol):
        """Release each received Frame's payload ref once handed to the ASGI queue.

        websockets' Sans-IO ``Protocol.parse()`` generator keeps its local
        ``frame`` bound across ``yield from self.reader.at_eof()``, pinning the
        last binary payload in live RAM per idle connection until another frame
        arrives. Clearing ``event.data`` once ``self.frames`` takes ownership
        lets the payload be freed as soon as the app consumes it.
        """

        def handle_bytes(self, event: Any) -> None:
            try:
                super().handle_bytes(event)
            finally:
                event.data = b''

        def handle_text(self, event: Any) -> None:
            try:
                super().handle_text(event)
            finally:
                event.data = b''

        def handle_cont(self, event: Any) -> None:
            try:
                super().handle_cont(event)
            finally:
                event.data = b''

    _WS_PROTOCOL: Any = _ReleasingWebSocketsProtocol
else:  # pragma: no cover
    _WS_PROTOCOL = 'auto'

# Remove event loop - use default which should be ProactorEventLoop
# # Check if running on Windows
# if platform.system() == 'Windows':
#     # Windows needs SelectorEventLoop for stability when spawning processes
#     asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# ASCII art banner printed to stdout when the server starts (serve() only).
# Shared definition: the task node prints the same art at launch so the run
# log's console opens with it.
from ai.logo import LOGO as logo


def _ensure_signing_key() -> None:
    """
    Give this process a key for its ``/task/fetch`` links when the operator set none.

    A fetch link is a signed claim for a store path, so its key must be one no
    one outside the process can know. With ``RR_SIGNING_KEY`` unset or empty a
    random key is drawn and published in this process's environment, where the
    minting side (``ai.account.file_store``) and the verifying side
    (``ai.modules.task.fetch``) both read it. No task receives it: the name is
    one the engine never passes to a subprocess
    (``task_engine.CONST_SUBPROCESS_ENV_NEVER``).

    The key lives as long as the process: links it signed stop verifying at the
    next start, and a second engine process cannot verify them at all. An
    operator who needs either sets ``RR_SIGNING_KEY``.

    Returns:
        None. ``os.environ['RR_SIGNING_KEY']`` is non-empty afterwards.
    """
    # An operator's key is used as it is, and so is the one an earlier
    # WebServer of this process drew: links already handed out stay valid
    if os.environ.get('RR_SIGNING_KEY'):
        return

    # 48 random bytes, well past what HS256 needs; drawn before any route is
    # served, so no link is ever minted or verified without it
    os.environ['RR_SIGNING_KEY'] = secrets.token_urlsafe(48)

    # Say so once, without the key: the operator learns why links die at a restart
    warning(
        'RR_SIGNING_KEY is not set: signing /task/fetch links with a key made for this process. '
        'Links will not survive a restart; set RR_SIGNING_KEY to keep them valid.'
    )


def _url_host(host: str) -> str:
    """
    Write a bind host the way a URL's authority holds it: an IPv6 literal in brackets, exactly once.

    ``RR_BASE_URL`` is built as ``scheme://host:port``; an unbracketed IPv6
    literal (``::1``) makes the port indistinguishable from the address, so
    no client can parse the URL.

    Args:
        host: The configured bind host: a name, an IPv4 or IPv6 literal, or an
            IPv6 literal already in brackets.

    Returns:
        str: The host in URL form; a name or an IPv4 literal unchanged.
    """
    # A host already in brackets is in URL form: take the literal out so it is bracketed once
    bare = host[1:-1] if host.startswith('[') and host.endswith(']') else host

    # Only an IPv6 literal holds a colon; names and IPv4 literals are written as they are
    return f'[{bare}]' if ':' in bare else bare


def is_engine_cancelled() -> bool:
    """Return whether the C++ engine has already received a stop signal."""
    check = getattr(rocketlib, 'isCancelled', None)
    if check is None:
        return False
    try:
        return bool(check())
    except Exception:
        return False


def _is_restorable_signal_handler(handler: Any) -> bool:
    """Return True when Python's signal.signal() accepts the saved handler."""
    return handler in (signal.SIG_IGN, signal.SIG_DFL) or callable(handler)


def _build_signal_safe_capture(server: uvicorn.Server):
    """
    Build a Uvicorn-compatible signal capture context manager.

    Some embedded or supervisor-driven runtimes can leave a C-level signal
    handler installed. Python exposes that previous handler as None, but rejects
    None when a later signal.signal(sig, handler) call tries to restore it.
    Uvicorn's default capture_signals() restores every saved handler verbatim,
    which makes shutdown/restart noisy with:
        TypeError: signal handler must be signal.SIG_IGN, signal.SIG_DFL, or a callable object

    This preserves Uvicorn's normal behavior while skipping handlers Python
    cannot restore.
    """
    uvicorn_server_module = getattr(uvicorn, 'server', None)
    handled_signals = getattr(uvicorn_server_module, 'HANDLED_SIGNALS', None)
    if handled_signals is None:
        return None

    @contextmanager
    def capture_signals():
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        original_handlers = {}
        for sig in handled_signals:
            try:
                original_handlers[sig] = signal.signal(sig, server.handle_exit)
            except (OSError, RuntimeError, ValueError) as exc:
                debug(f'Unable to install signal handler for {sig}: {exc}')

        try:
            yield
        finally:
            for sig, handler in original_handlers.items():
                if not _is_restorable_signal_handler(handler):
                    debug(f'Skipping unrestorable signal handler for {sig}: {handler!r}')
                    continue
                signal.signal(sig, handler)

            for captured_signal in reversed(getattr(server, '_captured_signals', [])):
                signal.raise_signal(captured_signal)

    return capture_signals


def _build_bound_port_publisher(server: uvicorn.Server, on_bound: Callable[[], Any]):
    """
    Wrap ``server.startup`` so ``on_bound`` runs as soon as the listening sockets exist.

    uvicorn binds its sockets inside ``Server.startup``, after the lifespan
    startup hook, so with ``port=0`` the port the OS assigned is unknown until
    that call returns. Without this, the real port (and ``RR_BASE_URL``, which
    ``FileStore.get_url`` needs for a local store's fetch links) was resolved
    only when an HTTP task route happened to call ``WebServer.get_port``; a
    server driven over DAP alone (the test launchers and the IDE start engines
    with ``--port=0``) never had it, and every ``files.url`` failed.

    Args:
        server: The uvicorn server whose ``startup`` is wrapped.
        on_bound: Called once ``startup`` has bound at least one socket.

    Returns:
        The replacement coroutine function for ``server.startup``.
    """
    startup = server.startup

    async def startup_then_publish(*args, **kwargs):
        # Step 1: uvicorn's own startup: the lifespan hook, then the bind
        await startup(*args, **kwargs)

        # Step 2: the sockets exist; a startup that bound none has nothing to publish
        if getattr(server, 'servers', None):
            on_bound()

        # Step 3: uvicorn skips "Uvicorn running on" when given pre-bound sockets
        # (assuming a worker manager already logged it); log it here once started
        sockets = kwargs.get('sockets') if 'sockets' in kwargs else (args[0] if args else None)
        if sockets and getattr(server, 'started', False):
            log_started = getattr(server, '_log_started_message', None)
            if callable(log_started):
                log_started(sockets)

    return startup_then_publish


def _build_stop_notifier(server: uvicorn.Server, on_stopping: Callable[[], List[asyncio.Future]]):
    """
    Wrap uvicorn's ``shutdown`` so ``on_stopping`` runs before it.

    uvicorn's shutdown waits for the open calls, up to its bound, and only then
    runs the lifespan's shutdown hook, so whatever an open call itself waits for
    has to be ended before that wait: the hook would come too late.

    After a second Ctrl+C uvicorn waits for no hook, and once its shutdown returns
    the event loop cancels every task it still has. What ``on_stopping`` began is
    waited for here first, up to ``CONST_WEB_STOP_TIMEOUT_SECONDS`` from the start of the stop.

    Args:
        server: The uvicorn server whose ``shutdown`` is wrapped.
        on_stopping: Called once, on the event loop, before uvicorn's own shutdown;
            returns the work it began.

    Returns:
        The replacement for ``server.shutdown``.
    """
    shutdown = server.shutdown

    async def notify_then_shutdown(*args, **kwargs):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CONST_WEB_STOP_TIMEOUT_SECONDS
        begun = on_stopping()
        await shutdown(*args, **kwargs)
        if begun:
            _, unfinished = await asyncio.wait(begun, timeout=max(0, deadline - loop.time()))
            if unfinished:
                warning(
                    f'The server exits before {len(unfinished)} of its stop steps ended '
                    f'({CONST_WEB_STOP_TIMEOUT_SECONDS} s): a task that was starting may have left its container, '
                    'Job or process behind'
                )

    return notify_then_shutdown


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """
    FastAPI lifespan context manager that calls WebServer startup and shutdown hooks.

    FastAPI executes the code before the ``yield`` when the application starts and the
    code after the ``yield`` when the application is shutting down.  The WebServer
    instance is retrieved from ``app.state.server`` which is set in WebServer.__init__.

    Args:
        app (FastAPI): The FastAPI application instance whose lifespan is being managed.

    Yields:
        None: Control is yielded to the running application between startup and shutdown.
    """
    # Call the startup method
    server = app.state.server
    await server._on_startup()
    server._lifespan_started = True
    try:
        yield
    finally:
        # Call the shutdown method
        await server._on_shutdown()


# Set around authenticate_request's call to _authenticate_credential_inner so
# HTTP requests skip UI app-manifest assembly while keeping the 1-arg signature
# of _authenticate_credential_inner intact for existing callers and tests.
_HEADLESS_AUTH: ContextVar[bool] = ContextVar('_headless_auth', default=False)


# The MCP upload route (ai.modules.mcp.apps.UPLOAD_PATH), the one door MCP Apps widgets send to.
_WIDGET_UPLOAD_PREFIX = '/mcp/upload/'


class WidgetUploadCORS:
    """CORS for MCP Apps widgets on the upload route only, and without credentials.

    Widgets run on their hosts' sandbox origins (Claude's ``*.claudemcpcontent.com``, ChatGPT's
    ``*.web-sandbox.oaiusercontent.com``), listed in ``RR_CORS_WIDGET_ORIGINS``, comma-separated,
    where ``*`` stands for one host label. A request from one of them to the upload route gets its
    preflight answered here and ``Access-Control-Allow-Origin`` on its response, never
    ``Access-Control-Allow-Credentials``: the upload link authorizes itself, so nothing else opens
    to a widget origin. Every other request passes through to the engine's own CORS.
    """

    def __init__(self, app: Any, origins: List[str]):
        self.app = app
        self.origins = re.compile('|'.join(re.escape(origin).replace(r'\*', '[a-z0-9-]+') for origin in origins))

    async def __call__(self, scope: Dict[str, Any], receive: Callable, send: Callable) -> None:
        headers = dict(scope.get('headers') or []) if scope['type'] == 'http' else {}
        origin = headers.get(b'origin', b'').decode('latin-1')
        if not scope.get('path', '').startswith(_WIDGET_UPLOAD_PREFIX) or not self.origins.fullmatch(origin):
            await self.app(scope, receive, send)
            return
        allow = [(b'access-control-allow-origin', origin.encode('latin-1')), (b'vary', b'Origin')]
        if scope['method'] == 'OPTIONS' and b'access-control-request-method' in headers:
            preflight = [
                (b'access-control-allow-methods', b'PUT, POST'),
                (b'access-control-allow-headers', b'content-type'),
                (b'access-control-max-age', b'600'),
            ]
            await send({'type': 'http.response.start', 'status': 204, 'headers': allow + preflight})
            await send({'type': 'http.response.body', 'body': b''})
            return

        async def send_allowed(message: Dict[str, Any]) -> None:
            if message['type'] == 'http.response.start':
                kept = [(k, v) for k, v in message.get('headers', []) if not k.lower().startswith(b'access-control-')]
                message = {**message, 'headers': kept + allow}
            await send(message)

        await self.app(scope, receive, send_allowed)


class WebServer:
    """
    Manage and run a FastAPI web server with exception handling, SSL support, and event loop management.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None, **kwargs):
        """
        Initialize the WebServer instance with the FastAPI app and configuration.

        Args:
            config (Dict[str, Any], optional):
                Configuration parameters for the server.
                - "tlsCertFile" (str, optional): Path to the SSL certificate file.
                - "tlsKeyFile" (str, optional): Path to the SSL key file.
                - "port" (int, optional): Port number to run the server on (default: 5565).
                - "host" (str, optional): Hostname or IP address to bind to (default: "0.0.0.0").

            kwargs (Any, optional): Additional optional parameters.
                - "app" (FastAPI, optional): A pre-existing FastAPI instance. If not provided, a new one is created.
                - "title" (str, optional): Title of the API (used if a new FastAPI instance is created).
                - "version" (str, optional): API version (used if a new FastAPI instance is created).
                - "on_startup" (Callable[[], Awaitable[None]], optional): A callback function to run on server startup.
                - "on_shutdown" (Callable[[], Awaitable[None]], optional): A callback function to run on server shutdown.

        Attributes:
            app (FastAPI): The FastAPI instance, either user-provided or created internally.
            config (Dict[str, Any]): The server configuration dictionary.
            loop (asyncio.AbstractEventLoop): The event loop for handling async tasks.
            server (uvicorn.Server): The configured Uvicorn server instance.

        Behavior:
            - If an `app` is provided in `kwargs`, it is used. Otherwise, a new FastAPI app is created.
            - CORS middleware is added to allow unrestricted API access.
            - The OpenAPI schema is reset to avoid caching issues.
            - The Uvicorn server is configured immediately.
            - The event loop is stored for handling asynchronous operations.
        """
        # Directory containing engine.exe
        exec_dir = os.path.dirname(sys.executable)

        # Do this early on to read the .env file and put it in the environment.
        # Task subprocesses pass load_env=False: they inherit an allowlisted
        # environment from the engine (task_engine.filter_subprocess_env) and
        # must not pull the excluded names back in from the file.
        if kwargs.get('load_env', True):
            # A variable the environment sets wins over the .env; a server secret it sets to nothing is unset,
            # so the .env fills it (server_env.BLANK_IS_UNSET_SECRETS)
            load_server_dotenv(exec_dir + '/.env')

            # The engine's own server signs and verifies /task/fetch links: it
            # needs a key before any route can run, and after the .env (the
            # operator's key, when there is one) has been read. A task
            # subprocess does neither, so it gets none.
            _ensure_signing_key()

        # Authenticators, given an authorization string, return a structure of the decode key info
        self._authenticators: List[Callable[[str], Awaitable[Optional[AccountInfo]]]] = []
        # Single-use, short-TTL in-process tokens handed from HTTP routes
        # (/webhook, /task/data) to their loopback WebSocket client so an
        # already-authenticated HTTP call never re-runs full authentication.
        self._loopback_tokens: Dict[str, Tuple[AccountInfo, float]] = {}

        # Save the users startup/shutdown callbacks
        self._user_shutdown = kwargs.get('on_shutdown', None)
        self._user_startup = kwargs.get('on_startup', None)
        self._lifespan_started = False
        self._on_bound_callbacks: List[Callable[[], Any]] = []
        self._on_stopping_callbacks: List[Callable[[], Optional[List[asyncio.Future]]]] = []

        # Define our callbacks to gather status information
        self._statusCallbacks: List[Callable[[Dict[str, any]], None]] = []
        self._startTime = None

        # Create a new one web app
        title = kwargs.get('title', 'RocketRide Web Services')
        webversion = kwargs.get('version', '0.1.0')

        # Create a new FastAPI app instance with the specified title and version
        self.app = FastAPI(title=title, version=webversion, lifespan=_lifespan)

        # Every route the app router builds refuses a request a public-path
        # predicate let through (see _refuse_public_by_predicate). The guard is
        # in the route's class, so a route has it before it joins the route
        # table; add_route builds a public route with a class of its own, which
        # tells it from a route put straight into the table.
        base = self.app.router.route_class
        self._public_route_class = type('PublicRoute', (base,), {})
        self._private_route_class = self._guarded_route_class(base)
        self.app.router.route_class = self._private_route_class

        # See if we need standard endpoints added
        register_standard_endpoints = kwargs.get('standardEndpoints', True)

        # Define the basic public endpoints
        self._private_paths = []
        self._public_paths = ['/redoc', '/openapi.json']
        self._compiled_public_paths = None
        self._compiled_private_paths = None
        # Dynamic public-path predicates (data-driven routes, e.g. the shell's
        # public pages), consulted after the static patterns.
        self._public_predicates: List[Callable[[str], bool]] = []
        # Predicates whose last call raised: each failure streak logs once.
        self._failed_predicates: Set[Callable[[str], bool]] = set()
        self._catch_all: Optional[BaseRoute] = None

        # Add our metrics middleware to the app
        self.app.add_middleware(AuthMiddleware)

        # Declare the port
        self._port = None

        # Configure CORS origins and credentials.
        # When RR_CORS_ORIGINS is set, only those origins are allowed.
        # When empty (default for local dev), any localhost/127.0.0.1 origin
        # is accepted on any port so the dynamic engine port works with
        # browser access.
        cors_origins_env = os.environ.get('RR_CORS_ORIGINS', '')
        if cors_origins_env:
            cors_origins = [o.strip() for o in cors_origins_env.split(',') if o.strip()]
        else:
            cors_origins = []

        # Fail fast when RR_CORS_ORIGINS is explicitly set but parsed to zero
        # valid origins — this indicates a misconfiguration (e.g. only whitespace
        # or empty comma-separated values) and should not silently fall back to
        # the permissive localhost regex.
        if cors_origins_env and not cors_origins:
            debug(
                f'WARNING: RR_CORS_ORIGINS is set to {cors_origins_env!r} but '
                f'parsed to zero valid origins. Falling back to localhost regex. '
                f'Check the value — origins must be comma-separated URLs.'
            )

        if cors_origins:
            self.app.add_middleware(
                CORSMiddleware,
                allow_origins=cors_origins,
                allow_credentials=True,
                allow_methods=['*'],
                allow_headers=['*'],
            )
        else:
            # Allow any localhost origin (any port) with credentials
            self.app.add_middleware(
                CORSMiddleware,
                allow_origin_regex=r'^https?://(localhost|127\.0\.0\.1)(:\d+)?$',
                allow_credentials=True,
                allow_methods=['*'],
                allow_headers=['*'],
            )

        # MCP Apps widgets may send to the upload route only. Added after the CORS above, so it
        # sits outside it and answers the widgets' preflights itself.
        widget_origins = [
            o.strip().lower() for o in os.environ.get('RR_CORS_WIDGET_ORIGINS', '').split(',') if o.strip()
        ]
        if widget_origins:
            self.app.add_middleware(WidgetUploadCORS, origins=widget_origins)

        # Compress responses. Without it the engine served the shell's ~4MB of
        # JavaScript raw, which is what a CDN was put in front of it to hide
        # (10-20s first paint on staging). It wraps the routes and compresses
        # their response body; the security-headers middleware below is added
        # after it, so it sits outside and only adds headers. Starlette skips
        # text/event-stream and already-encoded responses, and never touches
        # WebSockets.
        self.app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)

        # Security headers the CDN used to add (its response-headers policy),
        # set here so they hold without one: HSTS, nosniff, referrer policy.
        # Not X-XSS-Protection (deprecated by browsers) and not X-Frame-Options
        # (the CDN only set it on static files; site-wide it could break
        # legitimate embedding). setdefault: a route that sets its own wins.
        @self.app.middleware('http')
        async def _security_headers(request, call_next):
            response = await call_next(request)
            response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
            response.headers.setdefault('X-Content-Type-Options', 'nosniff')
            response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
            return response

        # Store the server configuration
        self.config = config if config is not None else {}

        # Register a global exception handler for catching unexpected errors
        self.app.exception_handler(Exception)(self._general_exception_handler)

        # Reset the OpenAPI schema to avoid caching issues
        self.app.openapi_schema = None

        # Save our server
        self.app.state.server = self

        # Store the modules that are loaded
        self.app.state.modules = {}

        # Add the our two management routes
        if register_standard_endpoints:
            self.add_route('/ping', ping, ['GET'], public=True)
            self.add_route('/use', use, ['POST'])
            self.add_route('/shutdown', shutdown, ['POST'])
            self.add_route('/auth/callback', auth_callback, ['GET'], public=True)

        # These are always there - no way to turn them off
        self.add_route('/status', status, ['GET'])
        self.add_route('/version', version, ['GET'], public=True)
        # OAuth bounce endpoints must stay registered even when standardEndpoints
        # is off (cloud/eaas), else the Gmail-tool Google OAuth deep-link 401s.
        # One route per provider: the bounce derives the editor deep-link path
        # (/auth/<provider>) from the route's last segment.
        self.add_route('/auth/vscode/google', vscode_oauth_bounce, ['GET'], public=True)
        self.add_route('/auth/vscode/microsoft', vscode_oauth_bounce, ['GET'], public=True)

        # Configure the Uvicorn server immediately upon initialization
        self.server = self._configure_server()

        # Setup our accounting info
        self.account = account
        self.report = Reporter()

        # Don't pass on to super as this is the final class
        return

    def _get_file_path(self, path: str):
        """
        Resolve the absolute file path from a URL-encoded path.

        Args:
            path (str): The file path (can be URL-encoded).

        Returns:
            str: The absolute path if it exists.

        Raises:
            FileNotFoundError: If the file does not exist.

        Behavior:
            - Decodes URL-encoded file paths.
            - Checks if the file path exists.
            - If the file does not exist, raises an exception.
        """
        if path is None:
            return None

        # Decode the URL-encoded path
        decoded_path = urllib.parse.unquote(path)

        # Resolve the real path (resolves symlinks AND '..' components)
        resolved_path = os.path.realpath(decoded_path)

        # Paths must be absolute — relative paths are ambiguous
        if not os.path.isabs(resolved_path):
            raise ValueError(f'File path must be absolute: {path}')

        # Reject paths that still contain traversal sequences after resolution
        if '..' in resolved_path.split(os.sep):
            raise ValueError(f'Path traversal detected in: {path}')

        # Return the valid file path if it exists
        if os.path.exists(resolved_path):
            return resolved_path
        else:
            raise FileNotFoundError(f'File {path} not found')

    async def _general_exception_handler(self, request: Request, exc: Exception) -> Result:
        """
        Global exception handler for FastAPI. Captures unexpected errors and formats them in a structured response.

        Args:
            request (Request): The incoming HTTP request that triggered the exception.
            exc (Exception): The exception that was raised.

        Returns:
            exception
        """
        # Delegate to the module-level exception() helper which formats the error
        # into a structured JSON response with the appropriate HTTP status code.
        return exception(exc)

    def _format_request_error(self, request, message: str = 'Access denied', status_code: int = 401):
        """
        Format an HTTP error response according to the client's 'Accept' header.

        Reuses existing templates (CONST_ACCESS_DENIED_*, CONST_OTHER_*) when available.

        Args:
            request: The incoming HTTP request whose Accept header is inspected.
            message (str): The human-readable error detail to embed in the response body.
            status_code (int): The HTTP status code for the response (default 401).

        Returns:
            Response: An HTMLResponse, PlainTextResponse, or JSON error response
                      depending on the client's Accept header.
        """
        # Read the Accept header to determine the client's preferred response format
        accept_type = (request.headers.get('accept') or '').lower()

        # Return an HTML error page when the client prefers HTML (e.g. a browser)
        if 'text/html' in accept_type:
            html_template = CONST_ACCESS_DENIED_HTML if status_code == 401 else CONST_OTHER_HTML
            return HTMLResponse(
                content=html_template.format(message),
                status_code=status_code,
            )
        elif 'text/plain' in accept_type:
            # Return a plain-text error body for clients that explicitly requested text/plain
            text_template = CONST_ACCESS_DENIED_TEXT if status_code == 401 else CONST_OTHER_TEXT
            return PlainTextResponse(
                content=text_template.format(message),
                status_code=status_code,
            )
        else:
            # Default to a JSON error response for API clients and any unspecified Accept types
            text_template = CONST_ACCESS_DENIED_TEXT if status_code == 401 else CONST_OTHER_TEXT
            return error(
                message=text_template.format(message),
                httpStatus=status_code,
            )

    def _configure_server(self):
        """
        Configure and returns a Uvicorn Server instance.

        Returns:
            uvicorn.Server: The configured Uvicorn server instance.

        Behavior:
            - Retrieves configuration parameters for SSL/TLS and network settings.
            - Uses `_getFilePath()` to validate SSL certificate and key paths.
            - Creates and returns a `Uvicorn.Server` instance.
        """
        # Extract SSL certificate and key file paths
        ssl_certfile = self._get_file_path(self.config.get('tlsCertFile', None))
        ssl_keyfile = self._get_file_path(self.config.get('tlsKeyFile', None))

        # Get server host and port
        port = self.config.get('port', CONST_DEFAULT_WEB_PORT)
        host = self.config.get('host', CONST_DEFAULT_WEB_HOST)

        # Save the port
        self._port = port

        # Publish the server's base URL so components (e.g. FileStore JWT
        # signing) can construct URLs without needing a reference to the
        # web server instance.  Only set if not already overridden by the
        # operator via .env or environment. The IPv4 wildcard is published as
        # localhost; any other host goes in as written, in URL form.
        self._base_url_scheme = 'https' if ssl_certfile else 'http'
        self._base_url_host = 'localhost' if host == '0.0.0.0' else _url_host(host)
        if not os.environ.get('RR_BASE_URL'):
            if port != 0:
                os.environ['RR_BASE_URL'] = f'{self._base_url_scheme}://{self._base_url_host}:{port}'
            # When port is 0 the OS assigns the real port at bind time;
            # get_port() publishes RR_BASE_URL once uvicorn has bound (the
            # startup wrapper below calls it then).

        # Setup the Uvicorn configuration
        config = uvicorn.Config(
            self.app,
            log_level='info',
            host=host,
            port=port,
            ssl_keyfile=ssl_keyfile,
            ssl_certfile=ssl_certfile,
            ws=_WS_PROTOCOL,
            ws_max_size=CONST_WEB_WS_MAX_SIZE,
            ws_ping_interval=CONST_WS_PING_INTERVAL,
            ws_ping_timeout=CONST_WS_PING_TIMEOUT,
            # Past it uvicorn cancels the calls still open and runs the shutdown hook
            timeout_graceful_shutdown=CONST_WEB_STOP_TIMEOUT_SECONDS,
        )

        # Keep OAuth codes, ``?auth=`` credentials and signed fetch tokens out
        # of the request log. A filter on the uvicorn loggers runs before any
        # handler, covers the WebSocket handshake lines on uvicorn.error as
        # well as the HTTP access line, and survives uvicorn's dictConfig (which
        # Config.__init__ has just run). The ASGI scope is not touched.
        install_access_log_redaction()

        # Return the configured server instance
        server = uvicorn.Server(config)

        signal_safe_capture = _build_signal_safe_capture(server)
        if signal_safe_capture is not None:
            server.capture_signals = signal_safe_capture

        # Close the window between startup checks and Uvicorn installing its own
        # signal handlers: once capture_signals() has run, abort before binding
        # sockets if the C++ engine was already cancelled or handle_exit fired.
        original_serve = getattr(server, '_serve', None)
        if callable(original_serve):

            async def _serve_unless_cancelled(sockets=None):
                if is_engine_cancelled() or server.should_exit:
                    return
                await original_serve(sockets=sockets)

            server._serve = _serve_unless_cancelled

        # If the C++ Signal Listener thread finishes setting globalCancelFlag
        # right after _serve_unless_cancelled ran, exit main_loop on the next tick.
        original_on_tick = getattr(server, 'on_tick', None)
        if callable(original_on_tick):

            async def _on_tick_or_cancelled(counter: int) -> bool:
                if is_engine_cancelled():
                    server.should_exit = True
                    return True
                return await original_on_tick(counter)

            server.on_tick = _on_tick_or_cancelled

        # Resolve the bound port (and publish RR_BASE_URL) the moment the
        # sockets exist, not when the first HTTP task route asks for it
        server.startup = _build_bound_port_publisher(server, self._on_server_bound)

        # Tell the modules that the stop begins while the calls are still open
        server.shutdown = _build_stop_notifier(server, self._on_server_stopping)

        return server

    def on_bound(self, callback: Callable[[], Any]) -> None:
        """Register a callback to run once Uvicorn has bound its listening sockets."""
        self._on_bound_callbacks.append(callback)

    def _on_server_bound(self) -> None:
        self.get_port()
        for callback in list(self._on_bound_callbacks):
            try:
                callback()
            except Exception as exc:
                warning(f'Post-bind callback failed: {exc}')

    def on_stopping(self, callback: Callable[[], Optional[List[asyncio.Future]]]) -> None:
        """
        Register a callback to run when the server's stop begins, before Uvicorn waits for the open calls.

        It runs on the event loop and ends, or starts to end, what an open call
        waits for. The tasks it returns are not cancelled by a forced exit:
        the server waits for them before it exits, for at most
        ``CONST_WEB_STOP_TIMEOUT_SECONDS`` from the start of the stop. The
        shutdown hook runs once the calls have ended or were cancelled at
        that same bound.
        """
        self._on_stopping_callbacks.append(callback)

    def _on_server_stopping(self) -> List[asyncio.Future]:
        begun: List[asyncio.Future] = []
        for callback in list(self._on_stopping_callbacks):
            try:
                begun.extend(callback() or ())
            except Exception as exc:
                warning(f'Stop callback failed: {exc}')
        return begun

    async def _on_startup(self):
        """
        Perform any startup tasks required by the server.

        This method is called when the FastAPI application starts up.
        """
        # Save the event loop in case anyone needs it
        self.eventLoop = asyncio.get_running_loop()

        # If the user has a startup function
        if self._user_startup is not None:
            await self._user_startup()

    async def _on_shutdown(self):
        """
        Perform any shutdown tasks required by the server.

        This method is called when the FastAPI application shuts down.
        """
        # Invoke the user-supplied shutdown callback if one was provided at construction time
        if self._user_shutdown is not None:
            await self._user_shutdown()

    _LOOPBACK_AUTH_PREFIX = '__rr_loopback__:'
    _LOOPBACK_AUTH_TTL_S = 5.0

    def mint_loopback_auth(self, account_info: AccountInfo) -> str:
        """Mint a single-use, short-TTL token carrying an already-authenticated AccountInfo."""
        tokens = getattr(self, '_loopback_tokens', None)
        if tokens is None:
            tokens = self._loopback_tokens = {}
        now = time.monotonic()
        if len(tokens) > 64:
            expired = [k for k, (_, exp) in tokens.items() if exp <= now]
            for k in expired:
                tokens.pop(k, None)
        token = f'{self._LOOPBACK_AUTH_PREFIX}{secrets.token_urlsafe(24)}'
        tokens[token] = (account_info, now + self._LOOPBACK_AUTH_TTL_S)
        return token

    def revoke_loopback_auth(self, token: Optional[str]) -> None:
        """Discard an unused loopback auth token."""
        if token:
            tokens = getattr(self, '_loopback_tokens', None)
            if tokens is not None:
                tokens.pop(token, None)

    def _consume_loopback_auth(self, token: str) -> Optional[AccountInfo]:
        """Consume a single-use loopback auth token if valid and unexpired."""
        tokens = getattr(self, '_loopback_tokens', None)
        if tokens is None:
            return None
        entry = tokens.pop(token, None)
        if entry is None or entry[1] <= time.monotonic():
            return None
        return entry[0]

    async def _authenticate_credential_inner(self, authorization: str) -> Union[AccountInfo, Tuple[int, str]]:
        """
        Authenticate a normalized credential string (chain + account fallback).
        Returns AccountInfo on success, (error_code, error_message) on failure.

        Args:
            authorization (str): The stripped credential string (Bearer prefix removed).

        Returns:
            Union[AccountInfo, Tuple[int, str]]:
                AccountInfo on success; a (http_status_code, message) tuple on failure.
        """
        # Walk each registered authenticator in registration order.
        # The first one that returns a non-None AccountInfo wins; the rest are skipped.
        #
        # On exception, the client gets a generic message; the actual exception
        # text goes to the server-side debug log only. Returning str(e) to the
        # client used to leak library internals (JWT verifier internals, crypto
        # error specifics, occasional file paths) — CodeQL py/stack-trace-exposure
        # alerts #5 and #6 flagged this taint flow into the HTMLResponse /
        # PlainTextResponse error path.
        for authenticator in self._authenticators:
            try:
                account_info = await authenticator(authorization)
                if not account_info:
                    # This authenticator did not recognise the credential; try the next one
                    continue
                return account_info
            except PermissionError as e:
                # Authenticator explicitly denied access (known-bad credential)
                debug(f'auth: PermissionError from authenticator: {str(e)}')
                if is_retired_task_token(authorization):
                    return (401, RETIRED_TASK_TOKEN_AUTH_MESSAGE)
                return (401, 'Authentication failed')
            except Exception as e:
                # Authenticator raised an unexpected error — treat as a bad-request failure
                debug(f'auth: authenticator raised unexpected error: {str(e)}')
                return (400, 'Bad request')

        # No registered authenticator matched; fall back to the built-in account authenticator
        try:
            if _HEADLESS_AUTH.get() and hasattr(self.account, 'authenticate_headless'):
                account_info = await self.account.authenticate_headless(authorization)
            else:
                account_info = await self.account.authenticate(authorization)
            if not account_info:
                # Built-in authenticator also rejected the credential
                if is_retired_task_token(authorization):
                    return (401, RETIRED_TASK_TOKEN_AUTH_MESSAGE)
                return (401, 'Invalid authorization provided')
            if (
                isinstance(account_info, tuple)
                and len(account_info) == 2
                and account_info[0] == 401
                and is_retired_task_token(authorization)
                and account_info[1] != CLIENT_KEY_ONLY_MESSAGE
            ):
                return (401, RETIRED_TASK_TOKEN_AUTH_MESSAGE)
            return account_info
        except Exception as e:
            # Built-in authenticator raised an unexpected error
            debug(f'auth: built-in account authenticator raised: {str(e)}')
            return (400, 'Bad request')

    async def authenticate_request(
        self,
        request: Request,
        return_tuple: bool = False,
    ) -> Optional[Union[Response, Tuple[int, str]]]:
        """
        Authenticate incoming requests using registered authentication providers.

        This method handles authentication for both HTTP and WebSocket requests using
        a chain-of-responsibility pattern. It attempts authentication through registered
        authenticators first, then falls back to the built-in account authenticator.

        Authentication Flow:
        1. Extract authorization from the Authorization header
        2. Try each registered authenticator in order
        3. If all fail, try built-in account authentication
        4. On success: Store account info in request.state and return None
        5. On failure: Return formatted error response

        Args:
            request (Request): FastAPI request object (HTTP or WebSocket)

        Returns:
            Optional[Response]:
                - None if authentication succeeds (account info stored in request.state.account)
                - Response object with error details if authentication fails

        Note:
            For WebSocket requests, the returned Response is used to reject the
            HTTP upgrade handshake with appropriate error details.

        Examples:
            >>> # In middleware
            >>> error_response = await server.authenticate_request(request)
            >>> if error_response:
            >>>     return error_response  # Authentication failed
            >>> # Otherwise continue - request.state.account contains AccountInfo
        """

        # ============================================================================
        # Helper Functions for Error Formatting
        # ============================================================================
        def _format_error(
            message: str,
            error_code: int,
            html_message: str,
            text_message: str,
        ) -> Response:
            """
            Format error response based on client's Accept header.

            Supports content negotiation to return errors in the format
            preferred by the client (HTML, plain text, or JSON).

            Args:
                message: Error message to send to client
                error_code: HTTP status code (e.g., 401, 400)
                html_message: HTML template with {} placeholder for message
                text_message: Plain text template with {} placeholder for message

            Returns:
                Response in the requested format (HTML, text, or JSON)
            """
            # If the caller wants the tuple directly, return it
            if return_tuple:
                return (error_code, message)

            # Determine what format the client wants based on Content-Type and Accept headers
            content_type = request.headers.get('Content-Type', 'application/json').lower()
            accept_type = request.headers.get('Accept', '').lower()

            # If no Accept header specified, use Content-Type as fallback
            if not accept_type or accept_type == '*/*':
                accept_type = content_type

            # Return response in requested format
            if accept_type.startswith('text/html'):
                return HTMLResponse(
                    content=html_message.format(message),
                    status_code=error_code,
                )
            elif accept_type.startswith('text/plain'):
                return PlainTextResponse(
                    content=text_message.format(message),
                    status_code=error_code,
                )
            else:
                # Default to JSON response
                return error(
                    message=text_message.format(message),
                    httpStatus=error_code,
                )

        def _format_auth_error(message: str) -> Response:
            """
            Format authentication error (401 Unauthorized).

            For paths belonging to an OAuth protected resource, the response
            carries an RFC 6750 `WWW-Authenticate` challenge advertising the
            RFC 9728 metadata document. That header is how a client which has
            never been configured (Claude, ChatGPT) discovers which
            authorization server to authenticate against.

            Args:
                message: Specific error message describing why auth failed

            Returns:
                Response with 401 status and formatted error message
            """
            text_message = CONST_OTHER_TEXT if message == RETIRED_TASK_TOKEN_AUTH_MESSAGE else CONST_ACCESS_DENIED_TEXT
            result = _format_error(
                message,
                error_code=401,
                text_message=text_message,
                html_message=CONST_ACCESS_DENIED_HTML,
            )
            # _format_error hands back a bare (code, message) tuple when the
            # caller asked for one; only a real Response can carry headers.
            if isinstance(result, Response) and oauth_resource.covers_request_path(request.url.path):
                # RFC 6750 3.1: a challenge for a *missing* credential carries
                # no error code; only a rejected one does.
                missing = message == 'No authorization provided'
                result.headers['WWW-Authenticate'] = oauth_resource.www_authenticate_value(
                    error=None if missing else 'invalid_token',
                    description='' if missing else message,
                )
            return result

        def _format_other_error(message: str, error_code: int = 400) -> Response:
            """
            Format general error (400 Bad Request or other).

            Args:
                message: Specific error message
                error_code: HTTP status code (default: 400)

            Returns:
                Response with specified status code and formatted error message
            """
            return _format_error(
                message,
                error_code=error_code,
                text_message=CONST_OTHER_TEXT,
                html_message=CONST_OTHER_HTML,
            )

        # ============================================================================
        # Step 1: Extract Authorization Credentials
        # ============================================================================

        # The credential rides the Authorization header and NOTHING else: a
        # query-string credential lands in access logs, browser history and
        # Referer headers, so ``?auth=`` is not honored on any HTTP door.
        # (WebSocket clients authenticate with a DAP auth message after
        # connecting; the shell's one-shot app-page hand-off is consumed
        # client-side and never reaches a request.)
        authorization = request.headers.get('authorization', '')

        # If no authorization credentials provided at all, reject immediately
        if not authorization:
            return _format_auth_error(message='No authorization provided')

        # Strip "Bearer " prefix if present (OAuth 2.0 convention)
        authorization = authorization.removeprefix('Bearer ').strip()

        # If credentials are empty after stripping, reject
        if not authorization:
            return _format_auth_error(message='No authorization provided')

        # Run the credential through the authenticator chain; HTTP requests
        # never consume AccountInfo.apps, so skip UI app/desktop assembly.
        token = _HEADLESS_AUTH.set(True)
        try:
            result = await self._authenticate_credential_inner(authorization)
        finally:
            _HEADLESS_AUTH.reset(token)
        if isinstance(result, tuple):
            error_code, message = result
            if return_tuple:
                return result
            if error_code == 401:
                return _format_auth_error(message=message)
            return _format_other_error(message, error_code=error_code)

        # Authentication succeeded — attach the AccountInfo to the request state
        # so downstream handlers can read it without re-authenticating.
        request.state.account = result
        return None

    async def authenticate_credential(self, authorization: str) -> Union[AccountInfo, Tuple[int, str]]:
        """
        Authenticate using a raw credential string (e.g. from DAP auth command).

        Used when the credential is not on the request (e.g. first WebSocket
        message after connect). Runs the same authenticator chain and account
        authentication as authenticate_request(request).

        Args:
            authorization: Credential string (api key, token, etc.)

        Returns:
            AccountInfo on success; (error_code, error_message) on failure.
        """
        # Reject completely empty credentials before touching the authenticator chain
        if not authorization:
            return (401, 'No authorization provided')

        # Normalise by stripping the optional "Bearer " prefix
        authorization = authorization.removeprefix('Bearer ').strip()

        # Reject credentials that are empty after stripping
        if not authorization:
            return (401, 'No authorization provided')

        # Single-use in-process loopback handoff from HTTP doors (/webhook, /task/data):
        # never accept an unknown/expired loopback-prefixed token, even in keyless OSS mode.
        if authorization.startswith(self._LOOPBACK_AUTH_PREFIX):
            handed = self._consume_loopback_auth(authorization)
            if handed is None:
                return (401, 'Invalid authorization provided')
            return handed

        # Delegate to the shared inner authentication method
        return await self._authenticate_credential_inner(authorization)

    def get_port(self) -> int:
        """
        Get the port number on which the server is running.

        Resolved from the bound socket on first use: with port=0 the OS
        assigns the real port at bind time, which uvicorn does *after* the
        lifespan startup hook. The startup wrapper
        (``_build_bound_port_publisher``) calls this right after the bind, so
        the port and ``RR_BASE_URL`` are known before the first request.

        Returns:
            int: The port number actually bound by uvicorn.

        Example:
            >>> port = get_port()
            5565
        """
        if not self._port and self.server is not None:
            for srv in getattr(self.server, 'servers', None) or []:
                for sock in getattr(srv, 'sockets', None) or []:
                    try:
                        bound = sock.getsockname()
                    except OSError:
                        continue  # closed/bad socket; try the next one
                    bound_port = bound[1] if isinstance(bound, tuple) and len(bound) >= 2 else None
                    if bound_port:
                        self._port = bound_port
                        # Deferred from _create_server when port was 0
                        if not os.environ.get('RR_BASE_URL'):
                            os.environ['RR_BASE_URL'] = f'{self._base_url_scheme}://{self._base_url_host}:{bound_port}'
                        return self._port
        return self._port

    def registerStatusCallback(self, callback: Callable[[Dict[str, any]], None]) -> None:
        """
        Register a callback function to be called to gather the server status.

        Args:
            callback (Callable[[Dict[str, any]], None]): A function that accepts a
                dictionary and populates it with status information. Called by the
                /status endpoint handler to collect metrics from all registered providers.
        """
        # Append the callback to the list; /status iterates all registered callbacks
        self._statusCallbacks.append(callback)

    async def report(self, apikey: str, token: str, metrics: Dict[str, Any]) -> None:
        """
        Report data to the server using the provided API key.

        Args:
            apikey (str): The API key for authentication.
            metrics (Dict[str, Any]): The data to be reported.

        Behavior:
            - This function is a placeholder and should be implemented in subclasses.
            - It is expected to send the data to a remote server or service.

        Example:
            >>> report('abc123', {'key': 'value'})
        """
        # Log the report data at debug level; no remote call is made in this base implementation
        debug(f'REPORT: apikey={apikey}, metrics={metrics}')
        return

    def is_public_route(self, path: str) -> bool:
        """
        Check if a given path is a public route that does not require authorization.

        Args:
            path (str): The URL path to check (e.g., "/process").

        Returns:
            bool: True if the path is a public endpoint, False otherwise.
        """
        return self.public_route_kind(path) is not None

    def public_route_kind(self, path: str) -> Optional[str]:
        """
        Say whether a path needs no authorization, and why.

        Args:
            path (str): The URL path to check (e.g., "/process").

        Returns:
            Optional[str]: ``'route'`` when a public pattern (a route registered
            ``public=True``) matches the path, ``'predicate'`` when only a
            public-path predicate claims it, ``None`` when it is private.
        """
        # Pre-compile public routes for efficiency
        if self._compiled_public_paths is None:
            self._compiled_public_paths = []

            # Add all of our patterns
            for pattern in self._public_paths:
                # compile_path converts FastAPI path syntax into a compiled regex
                regex, _, _ = compile_path(pattern)
                self._compiled_public_paths.append(regex)

            # # For any well knowns, we will add them to public, so they get a not found,
            # # not an unauthorized error. Anything the we do service, great, if not okay as well
            # regex, _, _ = compile_path('/.well-known/{path:path}')
            # self._compiled_public_paths.append(regex)

        # Precompiled the private routes for efficiency
        if self._compiled_private_paths is None:
            self._compiled_private_paths = []

            # Add all of our patterns
            for pattern in self._private_paths:
                # compile_path converts FastAPI path syntax into a compiled regex
                regex, _, _ = compile_path(pattern)
                self._compiled_private_paths.append(regex)

        # See if it specifically matches a private route; private overrides public
        for regex in self._compiled_private_paths:
            if regex.match(path):
                return None

        # Now, find out if this is public or not
        for regex in self._compiled_public_paths:
            if regex.match(path):
                return 'route'

        # Data-driven public paths (e.g. the shell's public pages). A predicate
        # that raises fails closed: the path stays private.
        for predicate in self._public_predicates:
            try:
                public = predicate(path)
            except Exception as exc:
                if predicate not in self._failed_predicates:
                    self._failed_predicates.add(predicate)
                    warning(f'public-path predicate failed for {path!r}: {exc} (not logged again until it succeeds)')
                continue
            self._failed_predicates.discard(predicate)
            if public:
                return 'predicate'

        # Path did not match any public pattern — treat as private by default
        return None

    def add_public_predicate(self, predicate: Callable[[str], bool]) -> None:
        """
        Register a dynamic ``path -> bool`` public-route predicate.

        For routes whose public paths are data, not registrations (one
        catch-all serving a changing set of paths): registering the
        catch-all ``public=True`` would make every path public, private API
        routes included. A predicate marks only the paths it claims.
        Private routes still override it.

        Args:
            predicate: Called with the request path; True means no auth required.
        """
        self._public_predicates.append(predicate)

    def add_authenticator(
        self,
        authenticator: Callable[[str], Awaitable[Dict[str, Any]]],
    ):
        """
        Register an additional authenticator in the authentication chain.

        Registered authenticators are tried in registration order before the
        built-in account authenticator.  The first authenticator that returns
        a non-None AccountInfo wins; all others are skipped.

        Args:
            authenticator (Callable[[str], Awaitable[Dict[str, Any]]]):
                An async callable that accepts a credential string and returns
                either an AccountInfo dict (success) or None (not recognised).
                It may raise PermissionError to signal an explicit denial (401)
                or any other exception to signal a bad-request error (400).
        """
        # Save it
        self._authenticators.append(authenticator)

    def add_route(
        self,
        path: str,
        routeHandler: Callable,
        methods: List[str],
        *,
        public: bool = False,
        private: bool = False,
        deprecated: bool = False,
    ):
        """
        Register a new API route in the FastAPI application.

        Args:
            path (str): The URL path for the new route (e.g., "/process").
            routeHandler (Callable): The function that handles requests to this route.
            methods (List[str]): A list of allowed HTTP methods (e.g., ["GET", "POST"]).
            public (bool): If True, the route is considered public and does not require authorization.
            recursive (bool): If public route, applies to all child routes as well.

        Behavior:
            - The function dynamically adds a new route to `app.router` at runtime.
            - Resets the OpenAPI schema to ensure that the new route is reflected in the API docs.

        Example:
            >>> server.addRoute('/hello', hello_handler, ['GET', 'POST'])

        Raises:
            ValueError: If any (method, path) pair was already registered.
                FastAPI accepts duplicates silently and serves whichever
                route was registered first, so a clash (e.g. a marketing
                deep link vs. a future API endpoint on the same path) would
                otherwise shadow one handler without any signal.
        """
        # (method, path) pairs already registered — FastAPI accepts
        # duplicates silently, so track them here. Created lazily to keep
        # the duplicate check self-contained within add_route().
        if not hasattr(self, '_registered_routes'):
            self._registered_routes: set = set()

        # Reject duplicate (method, path) registrations before touching the
        # router so a failed call leaves no partial state behind. Track pairs
        # seen within this call too, so e.g. methods=['GET', 'get'] is caught.
        pending_routes: set = set()
        for method in methods:
            route_key = (method.upper(), path)
            if route_key in self._registered_routes or route_key in pending_routes:
                raise ValueError(f'Route already registered: {method.upper()} {path}')
            pending_routes.add(route_key)

        # Add the route to the FastAPI application's router. The router's route
        # class refuses a request a public-path predicate let through; a public
        # route is built with the public class, as it answers anyone.
        self.app.router.add_api_route(
            path,
            routeHandler,
            methods=methods,
            deprecated=deprecated,
            route_class_override=self._public_route_class if public else None,
        )
        self._keep_catch_all_last()

        # Record the pairs only once the router has accepted them, so a
        # rejected registration stays retryable.
        self._registered_routes.update(pending_routes)

        # Reset the OpenAPI schema to reflect the new route in documentation
        self.app.openapi_schema = None

        if public:
            # If this is a public endpoint, add it to the public endpoints set
            self._public_paths.append(path)
            # Invalidate the compiled cache so it is rebuilt on the next is_public_route() call
            self._compiled_public_paths = None

        if private:
            # If this is a private endpoint, specifically add it to the private endpoints set
            self._private_paths.append(path)
            # Invalidate the compiled cache so it is rebuilt on the next is_public_route() call
            self._compiled_private_paths = None

    def remove_route(self, path: str) -> None:
        """
        Undo ``add_route`` for ``path``: its routes, their (method, path) registrations and its public and private entries.

        For a module whose load is refused after it registered a route, so a
        retry on the same server is not refused by what the first attempt
        left. Every route at ``path`` goes, so every public and private entry
        equal to it goes too: one call per method leaves one entry each, and
        an entry left behind would classify whatever is registered there
        next. A path with nothing registered is left alone.

        Args:
            path (str): The path exactly as it was passed to ``add_route``.
        """
        # Drop the routes (never the catch-all), then the pairs, so the path can be registered again
        routes = self.app.router.routes
        routes[:] = [route for route in routes if route is self._catch_all or getattr(route, 'path', None) != path]
        if hasattr(self, '_registered_routes'):
            self._registered_routes = {key for key in self._registered_routes if key[1] != path}
        self.app.openapi_schema = None

        if path in self._public_paths:
            self._public_paths[:] = [entry for entry in self._public_paths if entry != path]
            # Invalidate the compiled cache so it is rebuilt on the next is_public_route() call
            self._compiled_public_paths = None

        if path in self._private_paths:
            self._private_paths[:] = [entry for entry in self._private_paths if entry != path]
            # Invalidate the compiled cache so it is rebuilt on the next is_public_route() call
            self._compiled_private_paths = None

    def add_catch_all(self, route: BaseRoute) -> None:
        """Register ``route`` to match after every other route, including routes ``add_route`` and ``add_raw_route`` add later.

        A route put straight into the table (``app.add_route``, ``app.mount``,
        ``app.include_router``, ``app.router.routes.append``) stays behind it
        until the next ``add_route`` or ``add_raw_route``, which guards it
        and moves it ahead.

        Args:
            route: The catch-all route (the public-page handler), registered
                once at the end of startup.
        """
        self._catch_all = route
        self.app.router.routes.append(route)
        self._keep_catch_all_last()

    def add_raw_route(self, route: BaseRoute) -> None:
        """Register a prebuilt Starlette route (a ``Mount``, an ASGI ``Route``) ahead of the catch-all.

        For routes ``add_route`` cannot build. Unlike ``add_route``, it checks
        no duplicates, registers no public or private path and adds nothing
        to the OpenAPI schema.

        Args:
            route: The route to match before the catch-all.
        """
        # Guarded before it joins the route table, so no request finds it unguarded
        self._refuse_public_by_predicate(route)
        self.app.router.routes.append(route)
        self._keep_catch_all_last()

    # A request let through by a public-path predicate is meant for the
    # catch-all. The auth middleware judges its path on the route table as it
    # is, and the router matches it a few awaits later: a route added in
    # between (a module loaded through /use, in a worker thread) that matches
    # the path would get an unauthenticated request. Every route that is not
    # public refuses such a request, whatever the route table looks like when
    # it is routed (rocketride-org/rocketride-server#3166). A route the app
    # router builds has the guard in its class; any other is wrapped before it
    # matches ahead of the catch-all.

    async def _refuse(self, scope, receive, send) -> None:
        """Answer 401, as authentication does, to a request a public-path predicate let through."""
        request = Request(scope, receive)
        response = self._format_request_error(request, 'Authentication required')
        # The same challenge authenticate_request sends, so a client refused
        # here can still discover the authorization server. No credential was
        # checked, so it carries no error code (RFC 6750 3.1).
        if oauth_resource.covers_request_path(request.url.path):
            response.headers['WWW-Authenticate'] = oauth_resource.www_authenticate_value()
        await response(scope, receive, send)

    def _guarded_route_class(self, base: type) -> type:
        """A subclass of the router's route class whose routes refuse a request a public-path predicate let through.

        Args:
            base: The route class to extend (FastAPI's ``APIRoute``, or the
                class the app router was given).

        Returns:
            The guarded route class.
        """
        server = self

        class GuardedRoute(base):
            async def handle(self, scope, receive, send):
                if scope.get(PUBLIC_BY_PREDICATE):
                    await server._refuse(scope, receive, send)
                    return
                await super().handle(scope, receive, send)

        return GuardedRoute

    def _refuse_public_by_predicate(self, route: BaseRoute) -> None:
        """Make a ``route`` the app router did not build refuse a request a public-path predicate let through.

        A route that is registered public, already refuses such a request or
        was wrapped before is left as it is.

        Args:
            route: A prebuilt route, or one put straight into the route table.
        """
        if isinstance(route, (self._public_route_class, self._private_route_class)):
            return
        if getattr(route, '_refuses_public_by_predicate', False):
            return
        inner = route.handle

        async def guarded(scope, receive, send):
            if scope.get(PUBLIC_BY_PREDICATE):
                await self._refuse(scope, receive, send)
                return
            await inner(scope, receive, send)

        route.handle = guarded
        route._refuses_public_by_predicate = True

    def _keep_catch_all_last(self) -> None:
        """Move the catch-all back behind the routes appended after it, each guarded first."""
        if self._catch_all is None:
            return
        # Keep the catch-all last, or a route added after it (a module
        # loaded through /use, in a worker thread) would never match. One
        # slice assignment, so no request sees a table without it.
        # A request judged public on the old table (an unrouted path) can be
        # routed on the new one, so every route that is not public refuses it.
        # A route put straight into the table gets that guard here, before
        # the assignment moves it ahead of the catch-all.
        routes = self.app.router.routes
        ahead = [route for route in routes if route is not self._catch_all]
        for route in ahead:
            self._refuse_public_by_predicate(route)
        routes[:] = ahead + [self._catch_all]

    def add_socket(
        self,
        path: str,
        listener: Callable,
        *,
        public: bool = False,
        private: bool = False,
    ):
        """
        Register a new API websocket in the FastAPI application.

        Args:
            path (str): The URL path for the new route (e.g., "/process").
            listener (Callable): The function that accepts the socket connection request.
            public (bool): If True, the route is considered public and does not require authorization.
            recursive (bool): If public route, applies to all child routes as well.

        Behavior:
            - The function dynamically adds a new route to `app.router` at runtime.
            - Resets the OpenAPI schema to ensure that the new route is reflected in the API docs.

        Example:
            >>> server.addRoute('/hello', hello_handler, ['GET', 'POST'])
        """
        # Register the WebSocket handler with FastAPI's router
        self.app.router.add_api_websocket_route(path, listener)

        # Reset the OpenAPI schema to reflect the new route in documentation
        self.app.openapi_schema = None

        if public:
            # If this is a public endpoint, add it to the public endpoints set
            self._public_paths.append(path)
            # Invalidate the compiled cache so it is rebuilt on the next is_public_route() call
            self._compiled_public_paths = None

        if private:
            # If this is a private endpoint, specifically add it to the private endpoints set
            self._private_paths.append(path)
            # Invalidate the compiled cache so it is rebuilt on the next is_public_route() call
            self._compiled_private_paths = None

    def use(self, moduleName: str, config: Optional[Dict[str, Any]] = None):
        """
        Dynamically loads a service module and enables its API endpoints.

        Args:
            module (str): The name of the service module to load.

        Returns:
            module: The loaded module instance.

        Behavior:
            - Uses `importlib.import_module()` to dynamically import a module.
            - The module is expected to exist within the `ai.modules.<module>.endpoints` namespace.
            - This allows API endpoints from the specified module to be registered dynamically.

        Example:
            >>> use('analytics')
            <module 'ai.modules.analytics.endpoints' from 'path/to/module.py'>
        """
        # Clean it up
        moduleName = moduleName.lower().strip()

        # Validate against the allowlist: a request may select a module named on
        # it (imported here if it is not loaded yet); any other name is refused
        # before importlib.import_module() is reached.
        if moduleName not in ALLOWED_MODULES:
            raise ValueError(
                f'Module {moduleName!r} is not allowed. Permitted modules: {", ".join(sorted(ALLOWED_MODULES))}'
            )

        # If it is already loaded, return success
        if moduleName in self.app.state.modules:
            return

        # Dynamically import the module using its fully-qualified package path
        moduleHandle = importlib.import_module(f'ai.modules.{moduleName}')

        # Init the module and register the module's endpoints with the server
        moduleHandle.initModule(self, config if config is not None else {})

        # Track the loaded module so duplicate load attempts are short-circuited above
        self.app.state.modules[moduleName] = moduleHandle

    def stop(self):
        """
        Signal the Uvicorn server to exit cleanly on the next event loop iteration.

        Sets Uvicorn's ``should_exit`` flag to True, which causes the server's
        main loop to break after completing any in-flight requests.
        """
        # Set the shutdown flag to True
        self.server.should_exit = True

    def run(self):
        """
        Start the FastAPI server with the pre-configured Uvicorn instance.

        run is to be used when we do not have a running asyncio event loop. If
        and event loop is running, use the .serve API.

        Behavior:
            - Ensures the server is configured before running.
            - Runs the Uvicorn server, blocking until it stops.

        Example:
            >>> server = WebServer(config)
            >>> server.run()
        """
        if self.server is None:
            raise RuntimeError('Server is not configured. Something went wrong during initialization.')

        if is_engine_cancelled():
            return

        # Get the server start time
        self._startTime = time.time()

        # Start the Uvicorn server
        self.server.run()

    async def serve(self, sockets: Optional[List[socket.socket]] = None):
        """
        Start the FastAPI server with the pre-configured Uvicorn instance.

        serve is to be used when we have a running asyncio event loop. If
        an event loop is not running, use the .run API.

        Behavior:
            - Ensures the server is configured before running.
            - Runs the Uvicorn server, blocking until it stops.

        Example:
            >>> server = WebServer(config)
            >>> server.run()
        """
        if self.server is None:
            raise RuntimeError('Server is not configured. Something went wrong during initialization.')

        self._lifespan_started = False
        try:
            if is_engine_cancelled():
                return

            # Record the wall-clock time at which the server began serving; used by
            # the /status endpoint to calculate uptime.
            self._startTime = time.time()

            # Print the ASCII art banner so operators can confirm the process started
            print(logo)

            # Start the Uvicorn server; this coroutine blocks until the server exits
            if sockets is not None:
                await self.server.serve(sockets=sockets)
            else:
                await self.server.serve()
        finally:
            if not self._lifespan_started:
                await self._on_shutdown()
