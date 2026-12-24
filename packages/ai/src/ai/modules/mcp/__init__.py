# Copyright 2026 Aparavi Software AG. MIT License.
"""In-process Streamable-HTTP MCP server module."""

import contextlib
import ipaddress
import json
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from starlette.routing import Mount, Route
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from ai.constants import CONST_DEFAULT_WEB_HOST, CONST_DEFAULT_WEB_PORT
from ai.web import oauth_resource, openai_apps_challenge

from . import apps as apps_mod
from . import auth
from . import identity
from . import ratelimit
from .apps import origin_of
from .engine import client_transport, http_base_url, make_engine_client
from .handlers import build_mcp_server
from .registry import TaskRegistry

logger = logging.getLogger(__name__)

_MOUNT_PATH = '/mcp'

# The request paths an MCP client may address: the advertised resource
# identifier (bare, no slash -- what spec clients POST to) and its slash form.
_ENDPOINT_PATHS = (_MOUNT_PATH, _MOUNT_PATH + '/')

# Representative paths fed through ``is_public_route`` at startup. The endpoint
# paths alone are not enough: public entries are PATTERNS (compiled with
# Starlette's ``compile_path``), so ``/mcp/{path}`` or ``/mcp/{rest:path}``
# would make AuthMiddleware skip requests the Mount still forwards to
# ``handle_mcp`` -- without ever matching ``/mcp`` or ``/mcp/`` themselves.
# One single-segment and one multi-segment descendant catch both shapes.
#
# Probing can never be exhaustive, though: a CONVERTER narrows the compiled
# regex to values no fixed probe string satisfies (``/mcp/{id:int}`` matches
# only digits, ``{x:uuid}`` only UUIDs), so the registered pattern STRINGS are
# read as well -- see ``_registered_public_patterns``.
_PUBLIC_PROBE_PATHS = _ENDPOINT_PATHS + (
    _MOUNT_PATH + '/probe',
    _MOUNT_PATH + '/probe/nested',
)

# Where a server keeps its registered public route PATTERNS. The real
# ``WebServer`` uses ``_public_paths`` (a list ``is_public_route`` compiles);
# test doubles keep a plain ``public`` set. ``initModule``'s dev bypass already
# writes to whichever is present, so the guard reads both the same way.
_PUBLIC_PATTERN_ATTRS = ('_public_paths', 'public')


class _AsgiEndpoint:
    """Hand a raw ASGI callable to a Starlette ``Route``.

    ``Route`` wraps a plain function as a ``request -> response`` endpoint;
    any other callable is served as an ASGI app, method-agnostic.
    """

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self._app(scope, receive, send)


def _claims_mcp_path(path: Optional[str]) -> bool:
    """Report whether a registered route path lies in the MCP namespace."""
    return bool(path) and (path == _MOUNT_PATH or path.startswith(_MOUNT_PATH + '/'))


def _claims_mcp_pattern(pattern: Any) -> bool:
    """Report whether a route PATTERN is rooted at the MCP mount.

    Textual, not a match test: ``/mcp/{id:int}`` matches no probe literal the
    guard could guess, but it is unmistakably inside the namespace the Mount
    forwards. Normalised first so the spelling does not decide -- surrounding
    whitespace is stripped and one or more trailing slashes are dropped, which
    is what makes ``/mcp/`` equal to ``/mcp``.

    The prefix must be a whole segment: ``/mcpx`` and ``/mcp-server`` are
    different routes the Mount never sees, and refusing them would stop the
    engine booting over nothing.

    Args:
        pattern: A registered public path pattern (any stringable value).

    Returns:
        bool: True when the pattern is ``/mcp`` or a descendant of it.
    """
    text = str(pattern or '').strip()
    if len(text) > 1:
        text = text.rstrip('/') or '/'
    return _claims_mcp_path(text)


def _registered_public_patterns(server: Any) -> Tuple[str, ...]:
    """Collect the public route patterns a server has registered, if any.

    Both shapes in ``_PUBLIC_PATTERN_ATTRS`` are optional and a server may
    expose neither -- reading them must never be what stops an engine booting,
    so an absent (or non-iterable) registry simply contributes nothing.

    Args:
        server: The WebServer (or test double) being mounted onto.

    Returns:
        Tuple[str, ...]: Every registered pattern found, as strings.
    """
    patterns: list = []
    for attr in _PUBLIC_PATTERN_ATTRS:
        registered = getattr(server, attr, None)
        if not registered:
            continue
        try:
            patterns.extend(str(pattern) for pattern in registered)
        except TypeError:  # not iterable -- nothing to inspect here
            continue
    return tuple(patterns)


def _refuse_existing_claimants(server: Any) -> None:
    """Fail engine boot if anything already owns or opens the MCP paths.

    ``WebServer.add_route`` rejects duplicate ``(method, path)`` pairs, but
    the endpoint below is registered through ``add_raw_route``, which does
    not, so a clash would go unnoticed. A route at ``/mcp`` would shadow the
    bare endpoint (a GET-only page answers ``POST /mcp`` with 405), and a
    public pattern matching it -- or any of its DESCENDANTS, since the Mount
    forwards ``/mcp/anything`` to ``handle_mcp`` just the same -- would make
    AuthMiddleware skip those MCP requests.

    Public entries are patterns, not literals, so the registered pattern
    strings are read directly here (``_registered_public_patterns``), and
    once the endpoint is mounted ``_refuse_public_probes`` probes the
    endpoint paths alongside representative descendants. Probing alone is
    not enough: a converter-typed pattern such as ``/mcp/{id:int}`` compiles
    to a regex no fixed probe satisfies, yet still disarms auth for every
    ``/mcp/<digits>`` the Mount forwards.

    The module's own ``apps.UPLOAD_PATH`` (``/mcp/upload/{nonce}``, public,
    plan 3.7) is registered by ``initModule`` AFTER this check and ahead of
    the Mount, so it is never a claimant on first mount -- and is exactly the
    claimant that makes a second mount on the same server fail here.

    Raises:
        RuntimeError: naming the claimant(s).
    """
    claimants = sorted({p for p in (getattr(r, 'path', None) for r in server.app.router.routes) if _claims_mcp_path(p)})
    public = {pattern for pattern in _registered_public_patterns(server) if _claims_mcp_pattern(pattern)}
    claimants += [f'public:{pattern}' for pattern in sorted(public)]
    if claimants:
        raise _claimed(claimants)


def _refuse_public_probes(server: Any, mcp_routes: Tuple[Any, ...]) -> None:
    """Fail, and unmount ``mcp_routes``, if any probed MCP path is public once they are mounted.

    Runs after the mount: a public-path predicate (the shell's public pages)
    answers for the current route table, so before the mount it counts an
    MCP path its catch-all would answer as public.

    A refusal leaves nothing of this module under ``/mcp``: the upload door
    (``apps.UPLOAD_PATH``), registered just before the mount, goes with it,
    together with its public pattern and its route registration
    (``WebServer.remove_route``), so a retry on the same server is not
    refused by what this attempt left. ``_refuse_existing_claimants`` ran
    first, so a route or public pattern at that path can only be this call's
    own.

    Args:
        server: The WebServer (or test double) the endpoint was mounted onto.
        mcp_routes: The routes just mounted, removed again on refusal.

    Raises:
        RuntimeError: naming the public paths.
    """
    is_public = getattr(server, 'is_public_route', None)
    if is_public is None:
        return
    public = [f'public:{path}' for path in _PUBLIC_PROBE_PATHS if is_public(path)]
    if not public:
        return
    routes = server.app.router.routes
    routes[:] = [route for route in routes if not any(route is mounted for mounted in mcp_routes)]
    remove_route = getattr(server, 'remove_route', None)
    if remove_route is not None:
        remove_route(apps_mod.UPLOAD_PATH)
    else:
        # A test double without remove_route keeps no registrations to undo
        routes[:] = [route for route in routes if getattr(route, 'path', None) != apps_mod.UPLOAD_PATH]
    raise _claimed(public)


def _claimed(claimants: List[str]) -> RuntimeError:
    """The error that refuses the mount, naming what already claims the MCP paths.

    Args:
        claimants: Route paths, and public paths or patterns as ``public:<path>``.

    Returns:
        The error to raise.
    """
    return RuntimeError(
        f'{_MOUNT_PATH} and {_MOUNT_PATH}/* are reserved for the MCP API, but already claimed by: '
        + ', '.join(claimants)
    )


def _base_url_from_uri(uri: str) -> str:
    """Normalize a configured ``rocketride_uri`` to its HTTP(S) origin.

    The same ``http_base_url`` as ``WsEngineClient.base_url`` (``https`` when
    the client connects with TLS, ``http`` otherwise, no trailing slash), from
    the raw configured string so callers that only need the origin don't build a client.
    """
    return http_base_url(uri or '')


def _make_engine_factory(config: Dict[str, Any], engine_uri: Optional[Callable[[], str]] = None) -> Any:
    """Build the zero-arg engine-client factory closure.

    Two paths, chosen per call by ``identity.CALLER_AUTH``:

    - Set (a per-request caller credential is bound, see ``handle_mcp``): a
      FRESH client is built from ``{**config, 'rocketride_auth': auth}`` --
      never cached -- and appended to the ``identity.REQUEST_CLIENTS`` bucket
      when one is bound, so ``handle_mcp`` can close it after the request.
    - Unset: the pre-integrations lazy-singleton path, unchanged -- the first
      call builds one long-lived client from ``config`` alone and every later
      call (with CALLER_AUTH still unset) returns that same instance.

    The mutable singleton state is exposed as ``factory._state`` so
    `initModule`'s shutdown hook can still close the shared client without a
    second closure variable escaping this function.

    Args:
        config: The configuration every client is built from.
        engine_uri: Zero-arg callable answering the engine URI, read each time
            a client is built and placed in ``config['rocketride_uri']``: a
            server started on port 0 knows its port only once it has bound.
            None builds from ``config`` as given.

    Returns:
        The factory, with its singleton state as ``factory._state``.
    """
    _state: Dict[str, Any] = {'client': None}

    def factory() -> Any:
        # The configuration as it stands now: the engine URI on the port the server listens on
        build_config = config if engine_uri is None else {**config, 'rocketride_uri': engine_uri()}

        # A bound caller credential: a fresh client of the caller's own, closed with the request
        caller_auth = identity.CALLER_AUTH.get()
        if caller_auth is not None:
            client = make_engine_client({**build_config, 'rocketride_auth': caller_auth})
            bucket = identity.REQUEST_CLIENTS.get()
            if bucket is not None:
                bucket.append(client)
            return client

        # No caller credential: the one shared client, built on first use
        if _state['client'] is None:
            _state['client'] = make_engine_client(build_config)
        return _state['client']

    factory._state = _state
    return factory


def _bind_host(server: 'Any', config: Dict[str, Any]) -> str:
    """Return the server's configured bind host.

    Reads the configured value rather than the resolved address — a hostname
    that merely *resolves* to loopback is not treated as loopback. An empty or
    absent host means bind-all in most ASGI stacks, so it is never coerced to
    a loopback literal.

    Args:
        server: The WebServer (or test double) that may carry a ``config``.
        config: Module configuration dict, used as a fallback.

    Returns:
        str: The configured host, or ``''`` when unset.
    """
    server_config = getattr(server, 'config', None) or {}
    # The fallback MUST be the same constant WebServer binds with (server.py):
    # a divergent copy here fails open — the guard would answer 'localhost'
    # while the server binds something wider, and is_loopback_bind() would
    # wave MCP_DEV_NO_AUTH through on a publicly reachable bind.
    host = server_config.get('host', config.get('host', CONST_DEFAULT_WEB_HOST))
    return str(host) if host is not None else ''


def _host_is_configured(server: 'Any', config: Dict[str, Any]) -> bool:
    """Report whether a bind host was set anywhere, or merely defaulted.

    ``CONST_DEFAULT_WEB_HOST`` is ``'localhost'``, so an engine that never sets
    a host is judged loopback and quietly behaves as a *local* engine. That is
    correct on a laptop and a silent misconfiguration in a deployment, and the
    two are indistinguishable from the resolved host alone -- hence this flag,
    which is what makes the startup log able to say which one it is looking at.

    Args:
        server: The WebServer (or test double) that may carry a ``config``.
        config: Module configuration dict.

    Returns:
        bool: True when ``host`` is present in either config.
    """
    server_config = getattr(server, 'config', None) or {}
    return 'host' in server_config or 'host' in config


def _bind_port(server: 'Any', config: Dict[str, Any]) -> int:
    """Return the server's configured port, with the same fallback as WebServer.

    Args:
        server: The WebServer (or test double) that may carry a ``config``.
        config: Module configuration dict, used as a fallback.

    Returns:
        int: The configured port (``CONST_DEFAULT_WEB_PORT`` when unset).
    """
    server_config = getattr(server, 'config', None) or {}
    return int(server_config.get('port', config.get('port', CONST_DEFAULT_WEB_PORT)))


def _listening_port(server: 'Any', bind_port: int) -> int:
    """Return the port this server listens on, or 0 while a port-0 server has not bound yet.

    A configured port is the listening port. Port 0 asks the OS for one when
    uvicorn binds, which is after this module is initialized; ``WebServer.get_port``
    answers the assigned port once the sockets exist (the same moment it
    publishes ``RR_BASE_URL``).

    Args:
        server: The WebServer (or test double); one without ``get_port`` never learns a bound port.
        bind_port: The configured port (see ``_bind_port``).

    Returns:
        int: The listening port, or 0 when it is not known yet.
    """
    # A configured port is where the server listens from the start
    if bind_port:
        return bind_port

    # Port 0: the port the OS assigned, once the server has bound one
    get_port = getattr(server, 'get_port', None)
    return int(get_port() or 0) if callable(get_port) else 0


def _redacted_uri(uri: str) -> str:
    """Drop userinfo, query and fragment from a URI so it is safe to log."""
    parts = urlsplit(uri if '://' in uri else '//' + uri)
    scheme = f'{parts.scheme}://' if parts.scheme else ''
    return f'{scheme}{parts.netloc.rpartition("@")[2]}{parts.path}'


def _targets_loopback_host(uri: str) -> bool:
    """Report whether a URI addresses an engine on this machine.

    Deliberately NOT ``auth.is_loopback_bind``: that judges a configured BIND
    string against exact literals, while this reads the TARGET out of a URI
    netloc -- userinfo and port removed, IPv6 brackets unwrapped -- and has to
    accept the whole ``127.0.0.0/8`` range a bind never names. ``ipaddress``
    settles the literals; ``auth.LOOPBACK_HOSTS`` stays the one place the
    by-name allowlist (``localhost``) is written down.

    Args:
        uri: The resolved engine URI (a bare ``host:port`` is tolerated).

    Returns:
        bool: True only when the target is a loopback name or literal.
    """
    host = (urlsplit(uri if '://' in uri else '//' + uri).hostname or '').strip()
    if not host:
        return False
    if host in auth.LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # a hostname, not an IP literal -- names decide above
        return False


def _refuse_cleartext_engine_uri(uri: str, source_value: str, source_name: str) -> None:
    """Fail boot when an engine URI would put the credential on a real wire.

    ``handle_mcp`` binds the CALLER's credential to the per-request engine
    client, and ``WsEngineClient`` sends it in the first DAP ``auth`` frame. On
    a cleartext connection that frame is plaintext, so every MCP caller's API
    key or OAuth token is exposed to anything on the path.

    The URI is read the way the client will connect to it
    (``engine.client_transport``): the scheme compared lower-cased, and only
    ``wss``/``https`` encrypted. ``WS://``, ``tcp://`` and a URI with no
    scheme at all (the client prepends ``http://``) are all cleartext.

    The rule keys on the TARGET HOST, not on the bind, and every resolved URI
    goes through it -- explicit or derived, on any bind. A loopback-bound MCP
    server pointed at a remote engine still puts the credential on the network,
    so the bind can never excuse the check. A credential sent to
    ``ws://127.0.0.1:5565`` never reaches a wire anyone can tap, so there is
    nothing to protect -- and refusing it would be a real deployment hazard:
    the loopback default this module derives is exactly that URI, and an
    operator's ``RR_MCP_ENGINE_URI`` naming this host would be refused at boot
    over a credential that never leaves it. Only a non-loopback target is refused.

    Args:
        uri: The resolved engine URI.
        source_value: The value the operator actually set (which may be an
            ``http://`` resource identifier the URI was derived from).
        source_name: The variable that value came from, for the message.

    Raises:
        RuntimeError: naming the offending value and where it came from.
    """
    # An encrypted connection protects the credential wherever it goes
    encrypted, normalized = client_transport(uri)
    if encrypted:
        return
    # Cleartext is allowed only to the host the client will actually connect to
    # when that host is this machine (a bare port is localhost, as the client reads it)
    if _targets_loopback_host(normalized):
        return
    raise RuntimeError(
        f'MCP refuses a cleartext engine transport to a non-loopback engine host: {source_name}='
        f'{_redacted_uri(source_value)} resolves to {_redacted_uri(uri)}. The caller credential is sent to '
        'the engine in the first DAP auth message, so it must not ride an unencrypted connection -- use '
        'wss:// (or an https:// resource identifier).'
    )


def _wildcard_family(bind_host: Optional[str]) -> Optional[int]:
    """Return the IP version (4 or 6) of a bind-all host, or None if it is not one.

    ``''`` and unset count as IPv4 (asyncio binds them to both families; 127.0.0.1
    serves). Any spelling of the unspecified address counts (``0.0.0.0``, ``::``,
    ``::0``, ``0:0:0:0:0:0:0:0``, bracketed ``[::]``); see _resolve_engine_uri.
    """
    if not bind_host:
        return 4
    try:
        addr = ipaddress.ip_address(bind_host.strip('[]'))
    except ValueError:
        return None
    return addr.version if addr.is_unspecified else None


def _self_default(bind_host: Optional[str], bind_port: int) -> Tuple[str, str]:
    """Return ``host:port`` of this server on a non-loopback bind, and the rule that chose it.

    The default both ``_resolve_engine_uri`` (rules 4 to 6) and
    ``_resolve_mcp_origin`` take when ``MCP_RESOURCE_IDENTIFIER`` is not set:
    the built-in identifier names RocketRide Cloud, so nothing on a self-hosted
    engine may be derived from it.

    - ``self default`` -- a bind-all host is reached on the loopback address of
      its family. asyncio binds ``''`` to IPv4 and IPv6, ``0.0.0.0`` to IPv4
      only and ``::`` to IPv6 only (IPV6_V6ONLY), so each needs the loopback
      it serves.
    - ``bind address`` -- a socket bound to one IP address is listened on only
      there, so loopback would be refused (IPv6 bracketed).
    - ``bind name default`` -- a bind host that is a NAME may resolve to another
      machine on a later lookup, so it is not trusted with a credential over
      cleartext; loopback is the safe default.

    Args:
        bind_host: The configured bind host (see ``_bind_host``), not a loopback one.
        bind_port: The configured bind port (see ``_bind_port``).

    Returns:
        Tuple[str, str]: ``host:port`` and the name of the rule.
    """
    wildcard_family = _wildcard_family(bind_host)
    if wildcard_family:
        host = '[::1]' if wildcard_family == 6 else '127.0.0.1'
        return f'{host}:{bind_port}', 'self default'
    try:
        ipaddress.ip_address(bind_host)
    except ValueError:
        return f'127.0.0.1:{bind_port}', 'bind name default'
    host = f'[{bind_host}]' if ':' in bind_host else bind_host
    return f'{host}:{bind_port}', 'bind address'


def _resolve_engine_uri(config: Dict[str, Any], bind_host: str, bind_port: int) -> Tuple[str, str]:
    """Resolve the engine URI the MCP tools connect back to.

    The single source for this value: the shared and per-caller engine
    clients and the widget CSP origin derive from what this returns. The
    user-facing upload links do not: they name this server's own
    origin (``_resolve_mcp_origin``). Rules, first match wins:

    1. ``explicit`` -- ``config['rocketride_uri']`` or env ``RR_MCP_ENGINE_URI``,
       used as-is. (``ROCKETRIDE_URI`` is the address a CLIENT connects to;
       ``.env.template`` ships it for the SDKs, so it is never read here.)
    2. ``loopback default`` -- a loopback-only bind talks to this engine
       itself, ``ws://<host>:<port>``, so an unconfigured laptop engine never
       silently drives RocketRide's cloud. ``localhost`` maps to
       ``127.0.0.1`` (uvicorn binds a non-literal host as IPv4); ``::1`` is
       bracketed.
    3. ``public default`` -- any other bind (including bind-all / unset) with
       ``MCP_RESOURCE_IDENTIFIER`` set uses the public origin of that
       identifier: path dropped, ``https`` -> ``wss``, ``http`` -> ``ws``.
    4. ``self default`` -- a bind-all host (``''``, unset, ``0.0.0.0`` or ``::``)
       with ``MCP_RESOURCE_IDENTIFIER`` NOT set connects back to this engine on
       the loopback address that reaches that socket: ``ws://127.0.0.1:<port>``,
       or ``ws://[::1]:<port>`` for ``::`` (an IPv6 wildcard socket is
       IPv6-only, so 127.0.0.1 is refused). The built-in identifier default is
       RocketRide Cloud's address; deriving from it on a self-hosted engine
       (for example the Docker image, which binds ``0.0.0.0``) sent every tool
       call, and the caller's key, to the cloud.
    5. ``bind address`` -- a specific non-loopback IP literal (IPv4 or IPv6)
       with neither variable set listens only on that address, so loopback
       would be refused; the engine connects to ``ws://<bind_host>:<port>``
       instead (IPv6 bracketed). The cleartext check does not apply: the
       target is an address of this machine's own socket, so the credential is
       delivered locally. Failing at boot is not used because
       ``server.use('mcp')`` runs inside engine start-up, and an exception
       there stops the whole engine, including deployments that never use MCP.
       ``initModule`` logs a warning naming ``RR_MCP_ENGINE_URI``.
    6. ``bind name default`` -- a specific bind host that is a NAME (for
       example ``engine.internal``) with neither variable set. A name is not
       assumed to resolve back to this machine (a later DNS lookup could point
       at another one, and the caller's key would then travel over ``ws://``),
       so the rule falls back to ``ws://127.0.0.1:<port>``. Nothing may listen
       there; ``initModule`` logs a warning naming ``RR_MCP_ENGINE_URI``.

    Rules 4 to 6 are ``_self_default``, which this server's own origin takes
    too (``_resolve_mcp_origin``).

    Whatever rule wins, the resolved URI requires ENCRYPTED transport whenever
    it addresses a REMOTE engine: the caller's own credential is handed to the
    engine client, so a cleartext value (any scheme but ``wss``/``https`` in
    any letter case, or none) -- explicit or derived -- pointed at a
    non-loopback host is refused rather than quietly used. The
    check keys on the TARGET host, never on the bind: a loopback-bound MCP
    server still puts the credential on the network when the engine lives
    somewhere else. Cleartext to a loopback target stays allowed, since that
    credential never reaches a wire. See ``_refuse_cleartext_engine_uri``.

    ``bind_host`` therefore only selects the DEFAULT URI (rules 2 to 6); it
    has no say in whether a value is encrypted enough.

    Args:
        config: Module configuration dict.
        bind_host: The configured bind host (see ``_bind_host``).
        bind_port: The configured bind port (see ``_bind_port``).

    Returns:
        Tuple[str, str]: The URI and the name of the rule that chose it.

    Raises:
        RuntimeError: when the resolved engine URI is cleartext and addresses a
            non-loopback host.
    """
    explicit = config.get('rocketride_uri') or os.environ.get('RR_MCP_ENGINE_URI')
    if explicit:
        source_name = 'rocketride_uri' if config.get('rocketride_uri') else 'RR_MCP_ENGINE_URI'
        _refuse_cleartext_engine_uri(explicit, explicit, source_name)
        return explicit, 'explicit'
    if auth.is_loopback_bind(bind_host):
        host = '[::1]' if bind_host == '::1' else '127.0.0.1'
        return f'ws://{host}:{bind_port}', 'loopback default'
    if not os.environ.get(oauth_resource.ENV_RESOURCE):
        # Only the built-in default would apply; it names RocketRide Cloud, not
        # this engine. A deployment that wants the derivation sets the variable.
        netloc, rule = _self_default(bind_host, bind_port)
        return f'ws://{netloc}', rule
    resource = oauth_resource.resource_identifier()
    parts = urlsplit(resource)
    scheme = {'https': 'wss', 'http': 'ws'}.get(parts.scheme, parts.scheme)
    uri = f'{scheme}://{parts.netloc.rpartition("@")[2]}'
    _refuse_cleartext_engine_uri(uri, resource, oauth_resource.ENV_RESOURCE)
    return uri, 'public default'


def _resolve_mcp_origin(bind_host: str, bind_port: int) -> Tuple[str, str]:
    """Resolve THIS MCP server's own public HTTP(S) origin.

    The upload route (``apps.UPLOAD_PATH``) is served by this server and its
    links live in this server's registry, so the links the
    tools hand out must name this origin -- never the engine the tools talk
    to (``_resolve_engine_uri``), which is another host whenever
    ``rocketride_uri`` is explicit. The rules mirror that function's
    defaults, first match wins:

    1. ``loopback`` -- a loopback-only bind is reached at
       ``http://<host>:<port>`` (``localhost`` as ``127.0.0.1``, ``::1``
       bracketed), the same literal the loopback engine default uses.
    2. ``public`` -- any other bind with ``MCP_RESOURCE_IDENTIFIER`` set is
       reached at the origin of that identifier, the URL clients already POST
       ``/mcp`` to.
    3. ``self default``, ``bind address`` or ``bind name default`` -- any other
       bind with ``MCP_RESOURCE_IDENTIFIER`` NOT set is reached at
       ``http://<host>:<port>`` of ``_self_default``, the address the engine
       default takes in the same case. The built-in identifier names
       RocketRide Cloud: an upload link derived from it sent a self-hosted
       user's files to a server that does not hold the link. ``initModule``
       logs a warning naming ``MCP_RESOURCE_IDENTIFIER``.

    Args:
        bind_host: The configured bind host (see ``_bind_host``).
        bind_port: The configured bind port (see ``_bind_port``).

    Returns:
        Tuple[str, str]: The origin (scheme and netloc only, no trailing
        slash) and the name of the rule that chose it.
    """
    if auth.is_loopback_bind(bind_host):
        host = '[::1]' if bind_host == '::1' else '127.0.0.1'
        return f'http://{host}:{bind_port}', 'loopback'
    if not os.environ.get(oauth_resource.ENV_RESOURCE):
        netloc, rule = _self_default(bind_host, bind_port)
        return f'http://{netloc}', rule
    parts = urlsplit(oauth_resource.resource_identifier())
    return f'{parts.scheme}://{parts.netloc.rpartition("@")[2]}', 'public'


# The rules of _self_default whose address is one this server listens on.
_LISTENING_DEFAULTS = ('self default', 'bind address')


def _warn_defaulted_addresses(engine_uri: str, engine_uri_rule: str, mcp_origin: str, mcp_origin_rule: str) -> None:
    """Log one warning when an address clients are handed is a default.

    A defaulted address works for the machine itself and for no one the
    operator did not think about, and nothing else says so. Exactly one
    warning is logged, by the first case that applies:

    - The engine address is a default. This server's own origin is then the
      same default (both come from ``_self_default``), so one sentence covers
      the upload links (own origin) and the widget addresses (engine address).
    - The engine address is explicit and only this server's own origin is a
      default: the upload links alone are affected.

    Args:
        engine_uri: The resolved engine URI.
        engine_uri_rule: The rule that chose it (see ``_resolve_engine_uri``).
        mcp_origin: This server's own origin.
        mcp_origin_rule: The rule that chose it (see ``_resolve_mcp_origin``).
    """
    if engine_uri_rule in _LISTENING_DEFAULTS:
        logger.warning(
            'MCP engine address defaulted to %s because neither RR_MCP_ENGINE_URI nor MCP_RESOURCE_IDENTIFIER is set. '
            'Upload links and widget addresses use that address, so they work only for clients '
            'that can reach it. Set MCP_RESOURCE_IDENTIFIER to the address clients on other machines use to reach '
            'this engine (RR_MCP_ENGINE_URI moves the engine address alone; upload links follow '
            'MCP_RESOURCE_IDENTIFIER).',
            _redacted_uri(engine_uri),
        )
    elif engine_uri_rule == 'bind name default':
        logger.warning(
            'MCP engine address defaulted to loopback (%s) because the bind host is a name, not an IP address. '
            'Nothing may be listening there. Set RR_MCP_ENGINE_URI to the address MCP tool calls should use, and '
            'MCP_RESOURCE_IDENTIFIER to the address upload links should name.',
            _redacted_uri(engine_uri),
        )
    elif mcp_origin_rule in _LISTENING_DEFAULTS:
        logger.warning(
            'MCP own address defaulted to %s because MCP_RESOURCE_IDENTIFIER is not set. Upload links use that '
            'address, so they work only for clients that can reach it. Set MCP_RESOURCE_IDENTIFIER to the address '
            'clients on other machines use to reach this server.',
            mcp_origin,
        )
    elif mcp_origin_rule == 'bind name default':
        logger.warning(
            'MCP own address defaulted to loopback (%s) because the bind host is a name, not an IP address, and '
            'MCP_RESOURCE_IDENTIFIER is not set. Nothing may be listening there. Set MCP_RESOURCE_IDENTIFIER to '
            'the address upload links should name.',
            mcp_origin,
        )


ENV_UI_DOMAIN = 'MCP_UI_DOMAIN'


_HOST_LABEL = re.compile(r'(?!-)[a-z0-9-]{1,63}(?<!-)')
# A browser parses a host whose last label is a number as an IPv4 address (the URL
# standard's "ends in a number" rule), so such a host must be a dotted-quad address.
_NUMERIC_LABEL = re.compile(r'[0-9]+|0x[0-9a-f]*')


def _valid_host(host: str) -> bool:
    """Whether ``host`` (lowercase, no brackets) is a host a browser reads as written.

    ``urlsplit`` does not validate the host, so a value such as
    ``https://widgets example.test`` would otherwise pass as an origin. Accepted:
    an IPv6 address without a scope ID, a dotted-quad IPv4 address, or an ASCII
    DNS name whose last label is not a number. An internationalized name must be
    given in its ``xn--`` form: Python's ``idna`` codec follows IDNA 2003, which
    maps some names differently from browsers.
    """
    if ':' in host:
        try:
            return ipaddress.IPv6Address(host).scope_id is None
        except ValueError:
            return False
    labels = host.split('.')
    if _NUMERIC_LABEL.fullmatch(labels[-1]):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            return False
        return True
    return len(host) <= 253 and all(_HOST_LABEL.fullmatch(label) for label in labels)


def _widget_domain(value: str) -> Optional[str]:
    """Return ``value`` as an origin, or None if it is not a usable widget domain.

    It must be a bare https origin (http only on a loopback host, a local
    engine) with a valid host: no path, query, fragment or user info.
    """
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises ValueError for a bad port
    except ValueError:
        return None
    if parts.path not in ('', '/') or parts.query or parts.fragment or '@' in parts.netloc:
        return None
    if not _valid_host(parts.hostname or ''):
        return None
    origin = origin_of(value)
    if origin is None:
        return None
    if origin.startswith('http://') and not _targets_loopback_host(origin):
        return None
    return origin


def _resolve_ui_domain() -> Optional[str]:
    """Resolve the ChatGPT widget domain from ``MCP_UI_DOMAIN``, or None.

    Each host has its own format for a widget domain, and Claude shows an error
    instead of the app when the value is not the one it derives from the
    connector URL. So the domain is only ever sent as ChatGPT's own key,
    ``openai/widgetDomain`` (see ``apps.ui_meta``), and only when the operator
    sets it. A value that is not an https origin (or http on loopback) is
    ignored with one warning; it never stops the engine.
    """
    value = (os.environ.get(ENV_UI_DOMAIN) or '').strip()
    if not value:
        return None
    domain = _widget_domain(value)
    if domain is None:
        # Name the variable, never the value: a malformed value can carry a credential
        # where a parser would not find user info to strip.
        logger.warning(
            'Ignoring %s for the MCP widget domain: it must be an https origin (http only on loopback) whose host is '
            'an IP address or an ASCII name (the xn-- form for an internationalized name), with no path, query or '
            'user info. No widget domain is sent.',
            ENV_UI_DOMAIN,
        )
    return domain


def _log_bind_mode(bind_host: str, local_engine: bool, host_configured: bool) -> None:
    """Log the bind mode MCP resolved, and what that mode grants.

    ``auth.is_loopback_bind`` judges the CONFIGURED host by name, and the
    fallback that host defaults to is ``CONST_DEFAULT_WEB_HOST`` --
    ``'localhost'``. A deployment that never sets ``host`` therefore lands in
    local mode: the dev bypass becomes available, ``upload_file`` may download
    from any address, and engine clients forward this process's SDK
    env as the caller's env. None of that is visible from behaviour until
    something goes wrong, so it is stated outright in the first lines of the
    log instead.

    The loopback-BY-FALLBACK case -- local privileges granted because nobody
    said otherwise, rather than because someone asked -- is the silent
    misconfiguration, and is warned about rather than merely noted.

    Args:
        bind_host: The configured bind host (see ``_bind_host``).
        local_engine: The resolved mode (see ``auth.is_loopback_bind``).
        host_configured: Whether a host was set anywhere, or merely defaulted.
    """
    shown = bind_host or '<unset/bind-all>'
    if local_engine:
        logger.info(
            'MCP bind mode: local/loopback (host=%s) -- MCP_DEV_NO_AUTH bypass available, upload_file downloads '
            'from any address, engine SDK env forwarded as caller env',
            shown,
        )
    else:
        logger.info(
            'MCP bind mode: public/deployed (host=%s) -- MCP_DEV_NO_AUTH bypass refused, upload_file downloads '
            'from public addresses only, '
            'no engine SDK env forwarded to callers',
            shown,
        )
    if local_engine and not host_configured:
        logger.warning(
            'MCP bind mode is local/loopback only because no host is configured (defaulted to %r). If this is a '
            'deployed engine, set host explicitly: it is currently granting local-engine privileges.',
            CONST_DEFAULT_WEB_HOST,
        )


def _transport_security(local_engine: bool, mcp_origin: str) -> Optional[TransportSecuritySettings]:
    """The ``Host`` and ``Origin`` checks against DNS rebinding, for an engine bound to loopback.

    A local engine answers only to loopback names and its own public origin (on any port: a
    client may reach it through a local proxy or tunnel). A browser page whose name was rebound
    to 127.0.0.1 sends its own ``Host`` and ``Origin``, so the transport refuses it (421 or 403).
    A deployed engine is reached under names this process does not know (its public host, its
    cluster name), and every call needs a bearer credential a rebound page never has, so its
    checks are left off.
    """
    if not local_engine:
        return None
    names = ('127.0.0.1', 'localhost', '[::1]')
    own = urlsplit(mcp_origin)
    hosts = [*names, *(f'{name}:*' for name in names), own.netloc]
    origins = [
        *(f'{scheme}://{name}' for scheme in ('http', 'https') for name in names),
        *(f'{scheme}://{name}:*' for scheme in ('http', 'https') for name in names),
        f'{own.scheme}://{own.netloc}',
    ]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)


def initModule(server: 'Any', config: Dict[str, Any]) -> None:
    """Mount the Streamable-HTTP MCP endpoint on the engine web server.

    Builds a lazy-singleton EngineClient (deferred until first request so
    missing credentials don't crash the engine at boot; used whenever a
    request carries no caller credential -- see ``_make_engine_factory``),
    wires a stateless StreamableHTTPSessionManager at ``/mcp``, runs its
    lifespan across app startup/shutdown, and applies the auth seam.

    Args:
        server: The WebServer (or FakeServer in tests) providing ``.app``,
            ``add_raw_route`` and optional public-path registration hooks.
        config: Module configuration dict. Recognised keys:

            - ``mcp_dev_no_auth`` (bool): skip auth for ``/mcp`` and
              ``/mcp/`` in dev (loopback binds only).

    Raises:
        RuntimeError: If a route already claims ``/mcp`` or ``/mcp/*``, if a
            public pattern is rooted at (or matches) the endpoint or any of its
            descendants, or if the resolved engine URI is cleartext (any
            scheme but ``wss``/``https``, or none) and addresses a
            non-loopback host. That last
            check keys on the engine's TARGET host, not on the MCP bind.
    """
    # ------------------------------------------------------------------
    # 1. Hoisted TaskRegistry
    # Created before the engine factory so the same registry instance is
    # handed to build_mcp_server below.
    # ------------------------------------------------------------------
    _refuse_existing_claimants(server)
    task_registry = TaskRegistry()

    # ------------------------------------------------------------------
    # 2. Engine URI + client factory
    # The URI and local_engine are resolved ONCE and injected into a copy of
    # config so every client the factory builds (shared or per-caller) uses
    # exactly these values. With a configured port that happens here; with
    # port 0 the OS assigns the port when uvicorn binds, after this module is
    # initialized, so the addresses are resolved on the first request (see
    # resolved_addresses). The cleartext refusal keys on the target host, never
    # the port, so it stops the boot either way.
    # Deferring make_engine_client means a missing RR_MCP_ENGINE_AUTH/RR_APIKEY
    # doesn't raise ValueError at engine boot — only on first request.
    # Per-caller requests (identity.CALLER_AUTH set by handle_mcp below) get
    # a fresh client instead of the shared singleton — see _make_engine_factory.
    # ------------------------------------------------------------------
    bind_host = _bind_host(server, config)
    # Local engine: loopback-only bind, so the engine host is the caller's own
    # machine. Decided once here; gates the host-filesystem tools and whether
    # engine clients forward this process's SDK env (see make_engine_client).
    local_engine = auth.is_loopback_bind(bind_host)
    # The bypass decision is made ONCE, here, and reused by both the public-path
    # registration below and auth.authorize -- see auth.dev_bypass_active.
    dev_no_auth = auth.dev_bypass_active(config, bind_host)
    _log_bind_mode(bind_host, local_engine, _host_is_configured(server, config))
    bind_port = _bind_port(server, config)
    addresses: Dict[str, str] = {}

    def resolved_addresses() -> Dict[str, str]:
        """Resolve the engine URI and this server's own origin on the port the server listens on.

        Kept once the port is known, so every later call answers the same
        values. Before a port-0 server has bound, the values name port 0 and
        are not kept: the boot uses them for the cleartext refusal alone.

        Returns:
            Dict[str, str]: ``engine_uri``; ``engine_origin``, its HTTP(S)
            origin for the widget CSP; and ``mcp_origin``, this server's own
            origin for the upload links.

        Raises:
            RuntimeError: when the engine URI is cleartext and addresses a
                non-loopback host (see ``_refuse_cleartext_engine_uri``).
        """
        if addresses:
            return addresses

        port = _listening_port(server, bind_port)
        engine_uri, engine_uri_rule = _resolve_engine_uri(config, bind_host, port)
        # This server's own origin: where the upload route is served and
        # where its links point (apps.py); the engine may be another host.
        mcp_origin, mcp_origin_rule = _resolve_mcp_origin(bind_host, port)
        current = {'engine_uri': engine_uri, 'engine_origin': _base_url_from_uri(engine_uri), 'mcp_origin': mcp_origin}

        if not port:
            return current

        logger.info('MCP engine URI: %s (%s)', _redacted_uri(engine_uri), engine_uri_rule)
        logger.info('MCP own origin: %s (%s)', mcp_origin, mcp_origin_rule)
        _warn_defaulted_addresses(engine_uri, engine_uri_rule, mcp_origin, mcp_origin_rule)
        addresses.update(current)
        return addresses

    resolved_addresses()
    if not addresses:
        logger.info('MCP engine URI and own origin: resolved on the first request, once the port 0 bind is known')

    engine_factory = _make_engine_factory(
        {**config, 'local_engine': local_engine}, lambda: resolved_addresses()['engine_uri']
    )

    # ------------------------------------------------------------------
    # 3. Build MCP server + stateless StreamableHTTP session manager
    # engine_origin is derived from the resolved URI string (not built via
    # engine_factory()) so widget CSP stamping never has to construct --
    # and, on the per-caller path, bucket for later close -- a whole
    # EngineClient just to read a string. See handlers.py's docstring.
    # Both origins are read per request, so a port-0 server names its bound port.
    # ------------------------------------------------------------------
    ui_domain = _resolve_ui_domain()
    logger.info('MCP widget domain for ChatGPT: %s', ui_domain or 'not set')
    # Per-account rate limits, read once here. Every mount shares these two windows, so one account
    # has one budget per engine process.
    limits = ratelimit.limits_from_env(local_engine)
    logger.info(
        'MCP rate limit per account: %d requests and %d tool calls a minute (0 is no limit)',
        limits.requests_per_minute,
        limits.calls_per_minute,
    )
    request_window = ratelimit.SlidingWindow(limits.requests_per_minute)
    mcp_server = build_mcp_server(
        engine_factory,
        task_registry,
        engine_origin=lambda: resolved_addresses()['engine_origin'],
        mcp_origin=lambda: resolved_addresses()['mcp_origin'],
        local_engine=local_engine,
        ui_domain=ui_domain,
        call_limiter=ratelimit.SlidingWindow(limits.calls_per_minute),
    )

    session_manager = StreamableHTTPSessionManager(
        app=mcp_server,
        event_store=None,
        json_response=False,
        stateless=True,
        security_settings=_transport_security(local_engine, resolved_addresses()['mcp_origin']),
    )

    # ------------------------------------------------------------------
    # 4. Route the raw ASGI handler at /mcp and /mcp/
    # app.add_api_route / add_route expect FastAPI callables with Request
    # signatures, so the handler goes in through add_raw_route. A Mount only
    # matches /mcp/..., and bare /mcp -- the advertised resource identifier
    # spec clients POST to -- would otherwise get a 307 to /mcp/ (or be
    # shadowed by any route at /mcp), so an exact, method-agnostic Route
    # serves the bare path too. The session manager is path-agnostic, so
    # both forms behave identically.
    #
    # The audience guard runs first: a Zitadel token must be stamped for the
    # MCP project, or it does not reach the session manager. Static API keys
    # and credential-less dev requests pass straight through — see auth.py.
    #
    # The upload door every upload_file link points at (apps.UPLOAD_PATH,
    # plan 4.4) is the ONE sanctioned public descendant of /mcp, and it goes
    # onto the router BEFORE the Mount so the router reaches it first: a
    # request to it never arrives at handle_mcp. It is public because the
    # request carries no credential -- the single-use link in the path is the
    # authorization, and the route checks it itself. _refuse_existing_claimants
    # ran above, so a second initModule on the same server still trips on this route.
    # ------------------------------------------------------------------
    if hasattr(server, 'add_route'):
        apps_mod.register_upload_route(server, engine_factory, task_registry)

    async def _reject(send: Any, message: str) -> None:
        """Send a 401 carrying the discovery challenge, in raw ASGI."""
        body = json.dumps({'error': message}).encode()
        await send(
            {
                'type': 'http.response.start',
                'status': 401,
                'headers': [
                    (b'content-type', b'application/json'),
                    (
                        b'www-authenticate',
                        oauth_resource.www_authenticate_value(error='invalid_token', description=message).encode(
                            'latin-1'
                        ),
                    ),
                    (b'content-length', str(len(body)).encode()),
                ],
            }
        )
        await send({'type': 'http.response.body', 'body': body})

    async def _too_many(send: Any, wait: int) -> None:
        """Send a 429 with Retry-After for an account over its request limit, in raw ASGI."""
        message = (
            f'This account reached its limit of {ratelimit.plural(request_window.limit, "request")} a minute to '
            f'RocketRide, so this request did not go through. Try again in {ratelimit.plural(wait, "second")}.'
        )
        body = json.dumps({'error': message, 'retry_after': wait}).encode()
        await send(
            {
                'type': 'http.response.start',
                'status': 429,
                'headers': [
                    (b'content-type', b'application/json'),
                    (b'retry-after', str(wait).encode()),
                    (b'content-length', str(len(body)).encode()),
                ],
            }
        )
        await send({'type': 'http.response.body', 'body': body})

    async def handle_mcp(scope: Any, receive: Any, send: Any) -> None:
        # AuthMiddleware is a BaseHTTPMiddleware, which only wraps 'http'
        # scopes — a websocket routed here by Mount would arrive with no
        # authentication having run at all. The transport is HTTP/SSE only,
        # so refuse anything else rather than hand it to the session manager.
        if scope.get('type') != 'http':
            if scope.get('type') == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008})
            return

        denial = auth.authorize(scope, bind_host=bind_host, dev_bypass=dev_no_auth)
        if denial is not None:
            await _reject(send, denial)
            return

        # This server's own origin, resolved before any context is bound so
        # nothing is left set if it fails
        mcp_origin = resolved_addresses()['mcp_origin']

        # Only past the auth gate does the stashed credential (if any) become
        # the per-request caller identity — presence of mcp_credential alone
        # does not imply an authorized request (auth.authorize stashes it on
        # rejected requests too, but those never reach here).
        # Counted only after sign-in, so a refused request builds no engine client.
        key = ratelimit.account_key(scope)
        wait = request_window.check(key) if key is not None else None
        if wait is not None:
            await _too_many(send, wait)
            return

        caller_auth = identity.credential_from_scope(scope)
        auth_token = identity.CALLER_AUTH.set(caller_auth)
        key_token = identity.CALLER_KEY.set(key)
        # Bind the bucket to a local name and pass THAT object to .set() --
        # draining `bucket` below (rather than calling REQUEST_CLIENTS.get()
        # again) means a downstream .set() (e.g. a nested/re-entrant call
        # sharing this context) can never swap the ContextVar out from under
        # the drain and orphan the clients engine_factory() actually appended
        # into this request's bucket.
        bucket: list = []
        clients_token = identity.REQUEST_CLIENTS.set(bucket)
        # The origin links back to this server ride the same context: a tool
        # composing /mcp/upload/{nonce} reads it rather than the engine URI.
        origin_token = identity.MCP_ORIGIN.set(mcp_origin)
        local_token = identity.LOCAL_REQUEST.set(local_engine and auth.is_local_request(scope))
        try:
            await session_manager.handle_request(scope, receive, send)
        finally:
            # `pending` carries a cancellation (or other non-Exception
            # BaseException) delivered while closing a client. Catching it
            # per-client keeps the drain going instead of abandoning the rest
            # of `bucket`, and stashing it here — rather than letting it
            # propagate immediately — means the ContextVar resets in the
            # inner `finally` below are never skipped by an in-flight
            # cancellation. It is re-raised once cleanup has fully run so the
            # caller's cancellation still lands.
            pending: Optional[BaseException] = None
            try:
                for client in bucket:
                    try:
                        await client.close()
                    except Exception:  # noqa: BLE001 - one failed close must not skip the rest
                        logger.exception('failed to close per-request MCP engine client')
                    except BaseException as exc:  # noqa: BLE001 - see `pending` note above
                        logger.warning('per-request MCP engine client close interrupted by %r; continuing drain', exc)
                        pending = exc
            finally:
                identity.LOCAL_REQUEST.reset(local_token)
                identity.MCP_ORIGIN.reset(origin_token)
                identity.REQUEST_CLIENTS.reset(clients_token)
                identity.CALLER_AUTH.reset(auth_token)
                identity.CALLER_KEY.reset(key_token)
            if pending is not None:
                raise pending

    # Through add_raw_route, so MCP matches ahead of the public-page catch-all
    # even when loaded after register_public_pages. That settles route order
    # and the startup guard only: MCP loaded after the server has started
    # also needs its session manager started, and step 5 starts it from the
    # lifespan only. Production never loads it late (eaas routes no /use).
    mcp_routes = (
        Mount(_MOUNT_PATH, app=handle_mcp),
        Route(_MOUNT_PATH, endpoint=_AsgiEndpoint(handle_mcp), include_in_schema=False),
    )
    for route in mcp_routes:
        server.add_raw_route(route)
    _refuse_public_probes(server, mcp_routes)

    # ------------------------------------------------------------------
    # 5. Session-manager lifespan + engine-client teardown
    #
    # Strategy: register via app.router.add_event_handler for the
    # FakeServer case (no custom lifespan → router events fire).
    # For the real WebServer (which uses a custom _lifespan context that
    # does NOT fire router events), we chain into _user_startup/_user_shutdown
    # so the manager's run() context spans the app lifetime correctly.
    # ------------------------------------------------------------------
    _stack = contextlib.AsyncExitStack()
    # Idempotency: hooks are registered on BOTH the router events and the
    # _user_startup/_user_shutdown slots below. A server that fires both
    # paths must not enter session_manager.run() twice or double-close the
    # shared engine client.
    _lifecycle = {'started': False, 'stopped': False}

    async def _startup() -> None:
        if _lifecycle['started']:
            return
        # Flag only after the transition succeeds: a failed enter must leave
        # the other lifecycle path free to retry instead of returning early
        # against a session manager that never actually started.
        await _stack.enter_async_context(session_manager.run())
        _lifecycle['started'] = True

    async def _shutdown() -> None:
        if _lifecycle['stopped']:
            return
        # Stop the session manager first so in-flight requests drain, then
        # release the shared engine client. try/finally guarantees the client
        # is closed even if session-manager teardown raises, and that the
        # session-manager context is exited even if client.close() raises.
        # The stopped flag is set only after both complete, so a raising
        # teardown stays retryable from the other lifecycle path.
        try:
            await _stack.aclose()
        finally:
            singleton = engine_factory._state['client']
            if singleton is not None:
                await singleton.close()
        _lifecycle['stopped'] = True

    # Always register on the router — fires when there is no custom lifespan
    # (FakeServer / plain FastAPI).
    server.app.router.add_event_handler('startup', _startup)
    server.app.router.add_event_handler('shutdown', _shutdown)

    # Real WebServer: also chain into the user startup/shutdown slots so the
    # session manager's run() context actually fires through _lifespan.
    #
    # Ordering contract: this snapshots whatever is currently in
    # _user_startup/_user_shutdown and wraps it, so chaining is strictly
    # additive — the previous hook (if any) still runs, just before/after
    # ours. This only holds as long as every later registrant does the same
    # snapshot-and-wrap dance. If a future overlay (e.g. a SaaS module
    # composing modules after `mcp`) ever ASSIGNS `_user_startup`/
    # `_user_shutdown` directly instead of chaining through the existing
    # value, it would silently clobber the closures below and the MCP
    # session-manager lifespan (and engine-client teardown) would stop
    # firing. `mcp` must keep being registered so it composes with, not
    # after-and-blind-to, whatever is already installed.
    if hasattr(server, '_user_startup') or hasattr(server, '_user_shutdown'):
        _prev_startup = getattr(server, '_user_startup', None)
        _prev_shutdown = getattr(server, '_user_shutdown', None)

        async def _chained_startup() -> None:
            await _startup()
            if _prev_startup is not None:
                await _prev_startup()

        async def _chained_shutdown() -> None:
            # finally: a failing earlier hook must not leave the session
            # manager and shared EngineClient open during partial shutdown.
            try:
                if _prev_shutdown is not None:
                    await _prev_shutdown()
            finally:
                await _shutdown()

        server._user_startup = _chained_startup
        server._user_shutdown = _chained_shutdown

    # ------------------------------------------------------------------
    # 6. Auth seam
    #
    # /mcp is an OAuth 2.0 protected resource. Publish its RFC 9728 metadata
    # document first — that document is public by necessity, since it is what
    # an unauthenticated client reads in order to discover which authorization
    # server to log in against. Registering it through add_route(public=True)
    # is what places it on the auth middleware's bypass list.
    #
    # Then apply the dev bypass, which is about /mcp itself, not the document.
    # Real WebServer: _public_paths is the backing list; we append and
    #   invalidate the compiled-regex cache.
    # FakeServer / test double: keeps a plain `public` set.
    # ------------------------------------------------------------------
    if hasattr(server, 'add_route'):
        oauth_resource.register_routes(server)
        openai_apps_challenge.register_routes(server)

    # dev_no_auth was decided once in section 2 via auth.dev_bypass_active --
    # the same answer handle_mcp passes to auth.authorize. Asking for the
    # bypass on a public bind is refused (auth stays on) rather than failing
    # engine boot, so say so instead of leaving the setting looking effective.
    if auth.dev_bypass_requested(config) and not dev_no_auth:
        logger.warning(
            'MCP_DEV_NO_AUTH ignored: server binds %s (non-loopback); /mcp stays authenticated',
            bind_host or '<unset/bind-all>',
        )
    if dev_no_auth:
        # Exactly the two endpoint paths -- never a /mcp/{path} pattern, and
        # never outside this loopback-only branch.
        if hasattr(server, '_public_paths'):
            server._public_paths.extend(_ENDPOINT_PATHS)
            # Invalidate the compiled-regex cache so the next is_public_route()
            # call re-builds from the updated list.
            if hasattr(server, '_compiled_public_paths'):
                server._compiled_public_paths = None
        if hasattr(server, 'public'):
            server.public.update(_ENDPOINT_PATHS)
