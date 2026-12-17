# Copyright 2026 Aparavi Software AG. MIT License.
"""Engine access seam for the MCP module.

Every tool call reaches the engine through the caller's own Python SDK client
(``EngineClient.with_sdk``). The upload route also forwards bytes and checks a
run's status through ``send`` and ``get_task_status``.
"""

import asyncio
import os
import weakref
from typing import Any, Awaitable, Callable, Dict, Optional, Protocol, Tuple, runtime_checkable
from urllib.parse import urlsplit

from ai.common.server_env import server_api_key
from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

_ENCRYPTED_SCHEMES = ('https', 'wss')

# Queue per-caller connect+login handshakes below the engine's per-IP unauthenticated socket limit (1008).
MAX_CONCURRENT_HANDSHAKES = CONST_MAX_UNAUTHED_CONNS_PER_IP // 2

_HANDSHAKE_GATES: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]' = (
    weakref.WeakKeyDictionary()
)


def _handshake_gate() -> asyncio.Semaphore:
    """Return the running loop's gate on concurrent connect-and-login handshakes."""
    loop = asyncio.get_running_loop()
    gate = _HANDSHAKE_GATES.get(loop)
    if gate is None:
        gate = _HANDSHAKE_GATES[loop] = asyncio.Semaphore(MAX_CONCURRENT_HANDSHAKES)
    return gate


def client_transport(uri: str) -> Tuple[bool, str]:
    """Read an engine URI's scheme and transport the way the RocketRide client does."""
    if uri.isdigit():
        uri = f'localhost:{uri}'
    if '://' not in uri:
        uri = f'http://{uri}'
    return urlsplit(uri).scheme in _ENCRYPTED_SCHEMES, uri


def http_base_url(uri: str) -> str:
    """Return the HTTP(S) base of the engine REST surface for an engine URI, stripping userinfo."""
    encrypted, normalized = client_transport(uri)
    authority = urlsplit(normalized).netloc
    rest = normalized.partition('://')[2][len(authority) :]
    return f'{"https" if encrypted else "http"}://{authority.rpartition("@")[2]}{rest}'.rstrip('/')


@runtime_checkable
class EngineClient(Protocol):
    async def with_sdk(self, call: Callable[[Any], Awaitable[Any]]) -> Any: ...
    async def close(self) -> None: ...


class WsEngineClient:
    """v0 seam impl: wraps the RocketRideClient WS/DAP SDK.

    ``RocketRideClient.request()``/``use()``/``send()`` do not auto-connect —
    the underlying DAP ``request()`` raises ``RuntimeError('Server is not
    connected')`` unless ``connect()`` has already succeeded (constructor only
    builds the client; the transport is created by ``connect()``/``attach()``).
    This shim connects lazily on first use and reuses the connection for the
    lifetime of the client, guarded by a lock so concurrent calls don't race
    to open the socket twice.
    """

    def __init__(self, uri: str, auth: str, *, env: Optional[Dict[str, str]] = None) -> None:
        """Build the SDK client (no connection yet).

        Args:
            uri: Engine address.
            auth: Credential the SDK connects with.
            env: Passed to the SDK as-is, which reads it only for its own
                connection (``ROCKETRIDE_URI``, ``ROCKETRIDE_APIKEY``) and
                sends none of it with a run. ``None`` keeps the SDK default
                (``os.environ`` plus ``./.env``); ``{}`` reads none.
        """
        from rocketride import RocketRideClient  # deferred import; SDK on the engine env

        self._uri = uri
        self._client = RocketRideClient(uri=uri, auth=auth, env=env)
        self._connected = False
        self._connect_lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        """HTTP(S) base for the engine REST surface, derived from the WS/HTTP uri."""
        return http_base_url(self._uri)

    async def _ensure_connected(self) -> None:
        if self._connected:
            return
        async with self._connect_lock:
            if not self._connected:
                async with _handshake_gate():
                    await self._client.connect()
                self._connected = True

    def _note_transport_error(self, exc: BaseException) -> None:
        """Clear the cached connected flag when ``exc`` signals a lost transport.

        Without this, the process-wide singleton latches ``_connected`` and
        every later call fails with the SDK's ``RuntimeError('Server is not
        connected')`` until the process restarts. The RuntimeError match is
        narrowed to that message: clearing the flag on an unrelated
        RuntimeError would make the next call re-``connect()`` an already-live
        SDK client.
        """
        if isinstance(exc, ConnectionError) or (isinstance(exc, RuntimeError) and 'not connected' in str(exc).lower()):
            self._connected = False

    async def _guarded(self, call: Any) -> Any:
        """Connect lazily, await ``call()``, and un-latch on transport loss
        so the next tool call reconnects instead of failing forever.
        """
        await self._ensure_connected()
        try:
            return await call()
        except (ConnectionError, RuntimeError) as exc:
            self._note_transport_error(exc)
            raise

    async def with_sdk(self, call: Callable[[Any], Awaitable[Any]]) -> Any:
        """Await ``call(client)`` on this caller's connected Python SDK client.

        The function table (``functions.py``) runs every SDK method and helper through this, so
        each runs with the caller's own credentials and a lost transport un-latches as here.
        """
        return await self._guarded(lambda: call(self._client))

    async def close(self) -> None:
        """Tear down the connection. Safe to call even if never connected.

        Takes the connect lock so a concurrent ``_ensure_connected`` cannot
        mark the client connected while teardown runs; the flag clears even
        if ``disconnect()`` raises.
        """
        async with self._connect_lock:
            if self._connected:
                try:
                    await self._client.disconnect()
                finally:
                    self._connected = False


def make_engine_client(config: Dict[str, Any]) -> EngineClient:
    """Build the seam client. ``config`` keys (``rocketride_uri``,
    ``rocketride_auth``) take precedence; the server's own settings are the
    fallback: ``RR_MCP_ENGINE_URI``, and ``RR_MCP_ENGINE_AUTH`` then the
    server's API key ``RR_APIKEY`` (on a standalone server, the key that opens
    this engine). ``ROCKETRIDE_URI``/``ROCKETRIDE_APIKEY`` are what a CLIENT
    reads, and this module is part of the server, so it reads neither.

    The MCP module always passes a resolved ``rocketride_uri`` (explicit,
    loopback default or public default -- see
    ``ai.modules.mcp._resolve_engine_uri``), so ``RR_MCP_ENGINE_URI`` is
    optional there; only a direct caller with neither set hits the URI error below.

    ``local_engine`` (injected by ``ai.modules.mcp.initModule``, true only on a
    loopback bind) keeps the SDK's default env. Otherwise the client is built
    with ``env={}``, so this process's ``ROCKETRIDE_URI`` and key never stand
    in for the connection the caller configured. The SDK sends no env with a
    run on either bind.
    """
    config = config or {}
    uri = config.get('rocketride_uri') or os.environ.get('RR_MCP_ENGINE_URI') or ''
    auth = config.get('rocketride_auth') or os.environ.get('RR_MCP_ENGINE_AUTH') or server_api_key() or ''
    if not uri:
        raise ValueError('Missing engine URI: set config rocketride_uri or env RR_MCP_ENGINE_URI')
    if not auth:
        raise ValueError('Missing engine auth: set config rocketride_auth or env RR_MCP_ENGINE_AUTH/RR_APIKEY')
    return WsEngineClient(uri=uri, auth=auth, env=None if config.get('local_engine') else {})
