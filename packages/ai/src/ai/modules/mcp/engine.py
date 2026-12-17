# Copyright 2026 Aparavi Software AG. MIT License.
"""Engine access seam for the MCP module.

The MCP tool/resource logic depends only on the ``EngineClient`` protocol. The
v0 implementation reuses the ``RocketRideClient`` WS SDK so the server runs
today; a later revision can swap in direct in-process ``modules/task`` calls
without touching any tool code.
"""

import asyncio
import os
import weakref
from typing import Any, Dict, List, Optional, Protocol, Tuple, runtime_checkable
from urllib.parse import urlsplit

from ai.common.server_env import server_api_key
from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

# The URI schemes the RocketRide client connects over TLS. It connects every
# other scheme, and a URI with none, as plain ws://.
_ENCRYPTED_SCHEMES = ('https', 'wss')

# The engine admits at most CONST_MAX_UNAUTHED_CONNS_PER_IP sockets from one
# address that have not authenticated yet, and closes any past it (1008). Every
# per-caller client this module builds connects from this server's one address
# and holds such a slot from its socket's open until its login is answered, so
# a burst of concurrent tool calls would trip the guard. Handshakes queue for
# one of these slots instead; half the engine's allowance leaves the rest to
# the host's other clients (an IDE, a CLI, another MCP server).
MAX_CONCURRENT_HANDSHAKES = CONST_MAX_UNAUTHED_CONNS_PER_IP // 2

# One handshake gate per event loop: an asyncio primitive is bound to the loop
# it first waits on, and the gate dies with its loop.
_HANDSHAKE_GATES: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]' = (
    weakref.WeakKeyDictionary()
)


def _handshake_gate() -> asyncio.Semaphore:
    """Return the running loop's gate on concurrent connect-and-login handshakes.

    Returns:
        asyncio.Semaphore: ``MAX_CONCURRENT_HANDSHAKES`` slots, shared by every
        ``WsEngineClient`` on this loop.

    Raises:
        RuntimeError: No event loop is running.
    """
    loop = asyncio.get_running_loop()
    gate = _HANDSHAKE_GATES.get(loop)
    # The loop's first handshake creates its gate
    if gate is None:
        gate = _HANDSHAKE_GATES[loop] = asyncio.Semaphore(MAX_CONCURRENT_HANDSHAKES)
    return gate


def client_transport(uri: str) -> Tuple[bool, str]:
    """Read an engine URI's scheme and transport the way the RocketRide client does.

    Mirrors the scheme steps of ``ConnectionMixin.normalize_uri`` and
    ``_get_websocket_uri`` in the Python client: a bare port names that port
    on ``localhost``, a URI without ``://`` gets ``http://`` prepended, the
    scheme is compared lower-cased (``urlsplit`` lower-cases it, as the
    client's ``urlparse`` does), and only ``https``/``wss`` connect with TLS.

    The client's default-port step is NOT mirrored: a URI with no port is
    returned with no port. The client connects such a URI on its default
    port 5565 (a ``rocketride.ai`` host excepted), so the URI returned here
    names the host the client reaches, not always its port.

    Args:
        uri: The engine URI as configured.

    Returns:
        Tuple[bool, str]: Whether the client connects over TLS, and the URI
        with the scheme the client assumes when it has none (its port, or
        lack of one, as written).
    """
    # A bare port is that port on this host, as the client reads it
    if uri.isdigit():
        uri = f'localhost:{uri}'
    # No scheme separator: the client prepends http://, a cleartext connection
    if '://' not in uri:
        uri = f'http://{uri}'
    # Any scheme other than https/wss, including an unknown one, connects plain
    return urlsplit(uri).scheme in _ENCRYPTED_SCHEMES, uri


def http_base_url(uri: str) -> str:
    """Return the HTTP(S) base of the engine REST surface for an engine URI.

    The scheme follows the transport the client uses (``https`` when it
    connects with TLS, ``http`` otherwise); host, port and path stay as
    written, without a trailing slash. A ``user:password@`` in the URI is
    dropped: the base is what callers are handed (the file-drop page link,
    the widget CSP origin), and the operator's credential never goes with it.

    A URI with no port gives a base with no port, which is the scheme's own
    default port (443 or 80): the public origin a TLS proxy serves, as an
    ``MCP_RESOURCE_IDENTIFIER``-derived ``wss://<host>`` is documented to be
    (docs/public/mcp/http/self-hosting.md). The client's WebSocket to the same
    port-less URI goes to its default port 5565 instead (``client_transport``),
    so an engine URI whose REST links and connection must meet carries an
    explicit port.

    Args:
        uri: The engine URI as configured.

    Returns:
        str: The HTTP(S) base URL.
    """
    # Same reading as the connection itself, so the REST calls match its transport
    encrypted, normalized = client_transport(uri)
    # The authority without its userinfo, then the path (and anything after it) as written
    authority = urlsplit(normalized).netloc
    rest = normalized.partition('://')[2][len(authority) :]
    return f'{"https" if encrypted else "http"}://{authority.rpartition("@")[2]}{rest}'.rstrip('/')


class LogNotFound(KeyError):
    """A requested run-log chapter or trace is absent or evicted.

    Raised by the log seam (``log_traces`` on an unknown ``chapter_begin_seq``,
    ``log_trace`` on a ``begin_seq`` below the retention horizon) so the tool
    layer can catch this exact condition without also swallowing incidental
    ``KeyError``s from unrelated dict lookups. Subclasses ``KeyError`` to keep
    the seam's original contract.
    """


@runtime_checkable
class EngineClient(Protocol):
    @property
    def base_url(self) -> str: ...
    async def list_tasks(self) -> List[dict]: ...
    async def list_nodes(self) -> List[dict]: ...
    async def send(
        self,
        token: str,
        data: Any,
        objinfo: Optional[Dict[str, Any]] = None,
        mimetype: Optional[str] = None,
        on_sse: Optional[Any] = None,
    ) -> Any: ...
    async def get_services(self) -> Dict[str, Any]: ...
    async def get_service(self, name: str) -> Optional[Dict[str, Any]]: ...
    async def validate(self, pipeline: dict, source: Optional[str] = None) -> Dict[str, Any]: ...
    async def resolve_config(self, provider: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
    async def use(self, **kwargs: Any) -> Dict[str, Any]: ...
    async def terminate(self, token: str) -> None: ...
    async def send_files(self, files: List[Any], token: str) -> Any: ...
    async def fs_read_string(self, path: str) -> str: ...
    async def fs_list_dir(self, path: str = '') -> Dict[str, Any]: ...
    async def save_template(self, template_id: str, pipeline: dict) -> None: ...
    async def get_template(self, template_id: str) -> Dict[str, Any]: ...
    async def get_task_status(self, token: str) -> Dict[str, Any]: ...
    async def fs_stat(self, path: str) -> Dict[str, Any]: ...
    async def fs_get_url(self, path: str, expires_in: int = 3600, download_name: Optional[str] = None) -> str: ...
    # Deployments: one method per ``rocketride.deploy.DeployApi`` call, same
    # parameter names (pinned against the real SDK by test_engine.py).
    async def deploy_add(
        self, pipeline: dict, *, comment: Optional[str] = None, deploy_to: Optional[str] = None
    ) -> Dict[str, Any]: ...
    async def deploy_list(
        self,
        *,
        team_id: Optional[str] = None,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
        search: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
        sort: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]: ...
    async def deploy_get(self, project_id: str, team_id: str) -> Dict[str, Any]: ...
    async def deploy_versions(
        self, project_id: str, *, page: Optional[int] = None, page_size: Optional[int] = None
    ) -> Dict[str, Any]: ...
    async def deploy_deploy(self, project_id: str, version: int, team_id: str) -> Dict[str, Any]: ...
    async def deploy_set_schedule(
        self, project_id: str, source_id: str, schedule: Optional[str], team_id: str, *, ttl: Optional[int] = None
    ) -> Dict[str, Any]: ...
    async def deploy_enable(self, project_id: str, team_id: str) -> Dict[str, Any]: ...
    async def deploy_disable(self, project_id: str, team_id: str) -> Dict[str, Any]: ...
    async def deploy_remove(self, project_id: str, team_id: str) -> Dict[str, Any]: ...
    async def log_chapters(self, project_id: str, source: str, team_id: str = '') -> Dict[str, Any]: ...
    async def log_read(
        self,
        project_id: str,
        source: str,
        team_id: str = '',
        *,
        from_seq: Optional[int] = None,
        cursor: Optional[int] = None,
        max_events: Optional[int] = None,
        max_bytes: Optional[int] = None,
        types: Optional[List[str]] = None,
    ) -> Dict[str, Any]: ...
    async def log_traces(
        self,
        project_id: str,
        source: str,
        team_id: str = '',
        *,
        n: int = 20,
        chapter_begin_seq: Optional[int] = None,
    ) -> Dict[str, Any]: ...
    async def log_trace(
        self, project_id: str, source: str, team_id: str = '', *, begin_seq: int = 0
    ) -> Dict[str, Any]: ...
    async def get_environment_keys(self) -> List[str]: ...
    async def credential_types(self) -> List[Dict[str, Any]]: ...
    async def credential_list(self) -> List[Dict[str, Any]]: ...
    async def credential_context(self) -> Dict[str, Any]: ...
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

        self._client = RocketRideClient(uri=uri, auth=auth, env=env)
        self._uri = uri
        self._connected = False
        self._connect_lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        """HTTP(S) base for the engine REST surface, derived from the WS/HTTP uri.

        The data-ingress endpoint (`/task/data`) is HTTP, but the engine URI
        may be a ``ws://`` URL, or have no scheme at all. See ``http_base_url``.
        """
        return http_base_url(self._uri)

    async def _ensure_connected(self) -> None:
        """Connect and log in once, queueing the handshake behind the loop's gate.

        The wait for a gate slot and the handshake itself run inside the
        caller's own ``wait_for`` budget, so a call that cannot get a slot in
        time times out as any slow engine call does instead of failing at once.
        """
        if self._connected:
            return
        async with self._connect_lock:
            if not self._connected:
                # The socket is unauthenticated until connect() returns (its
                # login answered): hold a gate slot for exactly that window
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

    async def _request(self, command: str) -> dict:
        async def _do() -> Any:
            req = self._client.build_request(command=command)
            return await self._client.request(req)

        resp = await self._guarded(_do)
        return (resp or {}).get('body') or {}

    async def list_tasks(self) -> List[dict]:
        return (await self._request('rrext_get_tasks')).get('tasks', [])

    async def list_nodes(self) -> List[dict]:
        return (await self._request('rrext_get_nodes')).get('nodes', [])

    async def send(
        self,
        token: str,
        data: Any,
        objinfo: Optional[Dict[str, Any]] = None,
        mimetype: Optional[str] = None,
        on_sse: Optional[Any] = None,
    ) -> Any:
        return await self._guarded(
            lambda: self._client.send(token, data, objinfo=objinfo, mimetype=mimetype, on_sse=on_sse)
        )

    async def get_services(self) -> Dict[str, Any]:
        # The services list: each node's summary (its credential needs
        # included); one node's full definition comes from get_service()
        return await self._guarded(lambda: self._client.get_services())

    async def get_service(self, name: str) -> Optional[Dict[str, Any]]:
        return await self._guarded(lambda: self._client.get_service(name))

    async def validate(self, pipeline: dict, source: Optional[str] = None) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.validate(pipeline, source=source))

    async def resolve_config(self, provider: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.resolve_config(provider, config))

    async def use(self, **kwargs: Any) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.use(**kwargs))

    async def terminate(self, token: str) -> None:
        await self._guarded(lambda: self._client.terminate(token))

    async def send_files(self, files: List[Any], token: str) -> Any:
        return await self._guarded(lambda: self._client.send_files(files, token))

    async def fs_read_string(self, path: str) -> str:
        return await self._guarded(lambda: self._client.fs_read_string(path))

    async def fs_list_dir(self, path: str = '') -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.fs_list_dir(path))

    async def save_template(self, template_id: str, pipeline: dict) -> None:
        await self._guarded(lambda: self._client.save_template(template_id, pipeline))

    async def get_template(self, template_id: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.get_template(template_id))

    async def get_task_status(self, token: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.get_task_status(token))

    async def fs_stat(self, path: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.fs_stat(path))

    async def fs_get_url(self, path: str, expires_in: int = 3600, download_name: Optional[str] = None) -> str:
        return await self._guarded(
            lambda: self._client.fs_get_url(path, expires_in=expires_in, download_name=download_name)
        )

    # -- deployments ----------------------------------------------------------
    # Thin passthroughs to ``client.deploy`` (rocketride.deploy.DeployApi).
    # Arguments go by keyword under the SDK's own parameter names, so a
    # renamed or reordered SDK parameter fails loudly instead of silently
    # swapping ids; test_engine.py binds every call to the real signatures.

    async def deploy_add(
        self, pipeline: dict, *, comment: Optional[str] = None, deploy_to: Optional[str] = None
    ) -> Dict[str, Any]:
        return await self._guarded(
            lambda: self._client.deploy.add(pipeline=pipeline, comment=comment, deploy_to=deploy_to)
        )

    async def deploy_list(
        self,
        *,
        team_id: Optional[str] = None,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
        search: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
        sort: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        return await self._guarded(
            lambda: self._client.deploy.list(
                team_id=team_id, page=page, page_size=page_size, search=search, filters=filters, sort=sort
            )
        )

    async def deploy_get(self, project_id: str, team_id: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.deploy.get(project_id=project_id, team_id=team_id))

    async def deploy_versions(
        self, project_id: str, *, page: Optional[int] = None, page_size: Optional[int] = None
    ) -> Dict[str, Any]:
        return await self._guarded(
            lambda: self._client.deploy.versions(project_id=project_id, page=page, page_size=page_size)
        )

    async def deploy_deploy(self, project_id: str, version: int, team_id: str) -> Dict[str, Any]:
        return await self._guarded(
            lambda: self._client.deploy.deploy(project_id=project_id, version=version, team_id=team_id)
        )

    async def deploy_set_schedule(
        self, project_id: str, source_id: str, schedule: Optional[str], team_id: str, *, ttl: Optional[int] = None
    ) -> Dict[str, Any]:
        return await self._guarded(
            lambda: self._client.deploy.set_schedule(
                project_id=project_id, source_id=source_id, schedule=schedule, team_id=team_id, ttl=ttl
            )
        )

    async def deploy_enable(self, project_id: str, team_id: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.deploy.enable(project_id=project_id, team_id=team_id))

    async def deploy_disable(self, project_id: str, team_id: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.deploy.disable(project_id=project_id, team_id=team_id))

    async def deploy_remove(self, project_id: str, team_id: str) -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.deploy.remove(project_id=project_id, team_id=team_id))

    async def log_chapters(self, project_id: str, source: str, team_id: str = '') -> Dict[str, Any]:
        return await self._guarded(lambda: self._client.log.chapters(project_id, source, team_id=team_id))

    async def log_read(
        self,
        project_id: str,
        source: str,
        team_id: str = '',
        *,
        from_seq: Optional[int] = None,
        cursor: Optional[int] = None,
        max_events: Optional[int] = None,
        max_bytes: Optional[int] = None,
        types: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        return await self._guarded(
            lambda: self._client.log.read(
                project_id,
                source,
                team_id=team_id,
                from_seq=from_seq,
                cursor=cursor,
                max_events=max_events,
                max_bytes=max_bytes,
                types=types,
            )
        )

    async def log_traces(
        self,
        project_id: str,
        source: str,
        team_id: str = '',
        *,
        n: int = 20,
        chapter_begin_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return the SDK's raw trace-summary shape verbatim: ``{'open': [...], 'closed': [...]}``.

        This seam is a faithful transport — it does not flatten or reshape the
        SDK result. Callers (the ``log_traces`` MCP tool) are responsible for
        picking the right list(s) out of the two buckets.

        By default (``chapter_begin_seq=None``) the session seeks ``'live'``,
        so traces come back for whatever is most recent. Passing
        ``chapter_begin_seq`` instead addresses a specific past run: it looks
        up that chapter via ``log.chapters()`` (matching its ``beginSeq``),
        then seeks to that chapter's ``endTime`` (or ``'live'`` if the
        chapter has no ``endTime`` — i.e. it is still open) before reading
        traces, so the result reflects that run's activity rather than the
        latest one. No matching chapter raises ``LogNotFound(chapter_begin_seq)``
        — callers (the ``log_traces`` MCP tool) map that to a structured
        not-found result the same way ``log_trace`` already maps an expired
        ``beginSeq``.
        """
        await self._ensure_connected()
        session = self._client.log.open_event_stream(project_id, source, team_id=team_id)
        try:
            if chapter_begin_seq is None:
                await session.seek('live')
            else:
                chapters_result = await self._client.log.chapters(project_id, source, team_id=team_id)
                chapters = (chapters_result or {}).get('chapters') or []
                chapter = next((c for c in chapters if c.get('beginSeq') == chapter_begin_seq), None)
                if chapter is None:
                    raise LogNotFound(chapter_begin_seq)
                end_time = chapter.get('endTime')
                await session.seek('live' if end_time is None else end_time)
            return await session.get_traces(n)
        except (ConnectionError, RuntimeError) as exc:
            self._note_transport_error(exc)
            raise
        finally:
            session.close_event_stream()

    async def log_trace(self, project_id: str, source: str, team_id: str = '', *, begin_seq: int = 0) -> Dict[str, Any]:
        """Return the SDK's raw trace-detail shape verbatim: ``{'summary': {...}, 'events': [...]}``.

        This seam is a faithful transport — it does not unwrap ``events`` out
        of the result. Callers (the ``log_trace`` MCP tool) are responsible
        for picking the fields they need out of the dict.
        """
        await self._ensure_connected()
        session = self._client.log.open_event_stream(project_id, source, team_id=team_id)
        try:
            await session.seek('live')
            try:
                return await session.get_trace(begin_seq)
            except KeyError as exc:
                # get_trace() contracts a plain KeyError for a begin_seq with
                # no trace — never recorded, or expired below the retention
                # horizon (log_stream.py). Translate it to the module's typed
                # LogNotFound at this seam so the tool layer's catch cannot
                # swallow unrelated KeyErrors.
                raise LogNotFound(begin_seq) from exc
        except (ConnectionError, RuntimeError) as exc:
            self._note_transport_error(exc)
            raise
        finally:
            session.close_event_stream()

    async def get_environment_keys(self) -> List[str]:
        return await self._guarded(lambda: self._client.account.get_environment_keys())

    async def credential_types(self) -> List[Dict[str, Any]]:
        # The credential types this server serves (rrext_credentials types);
        # a node whose type is not among them cannot run here
        return await self._guarded(lambda: self._client.credentials.types())

    async def credential_list(self) -> List[Dict[str, Any]]:
        # Every connection the caller sees, of every type: their own, their
        # teams' and the org's, whatever the status; one read serves every
        # type a call needs, and a record never carries a secret
        return await self._guarded(lambda: self._client.credentials.list())

    async def credential_context(self) -> Dict[str, Any]:
        # Who the caller is to Agent Connections: their home team among it,
        # the one team whose connections serve their own runs
        return await self._guarded(lambda: self._client.credentials.context())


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
    # The server's own key is read as the server compares it (server_api_key: no whitespace around it), so a
    # key mounted from a secret file with a line break still opens this engine
    auth = config.get('rocketride_auth') or os.environ.get('RR_MCP_ENGINE_AUTH') or server_api_key() or ''
    if not uri:
        raise ValueError('Missing engine URI: set config rocketride_uri or env RR_MCP_ENGINE_URI')
    if not auth:
        raise ValueError('Missing engine auth: set config rocketride_auth or env RR_MCP_ENGINE_AUTH/RR_APIKEY')
    return WsEngineClient(uri=uri, auth=auth, env=None if config.get('local_engine') else {})
