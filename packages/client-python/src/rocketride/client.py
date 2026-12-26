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
RocketRide Python Client - Main Interface.

This module provides the primary RocketRideClient class for interacting with RocketRide servers.
Use this client to connect to RocketRide services, execute pipelines, chat with AI, and manage data operations.

Basic Usage:
    # Connect and execute a pipeline
    client = RocketRideClient(uri="http://localhost:5565")
    result = await client.connect("your_api_key")
    token = await client.use(filepath="pipeline.json")
    await client.send(token, "Hello, world!")
    await client.disconnect()

    # Chat with AI
    from rocketrideschema import Question
    question = Question()
    question.addQuestion("What is machine learning?")
    response = await client.chat(token="chat_token", question=question)
"""

import os
from functools import cached_property
from .core import DAPClient, CommandException, RocketRideException, CONST_DEFAULT_WEB_CLOUD
from .account import AccountApi
from .billing import BillingApi
from .consent import ConsentApi
from .credentials import CredentialsApi
from .database import DatabaseApi
from .deploy import DeployApi
from .log import LogApi
from .mixins.connection import ConnectionMixin
from .mixins.execution import ExecutionMixin
from .mixins.data import DataMixin
from .mixins.chat import ChatMixin
from .mixins.events import EventMixin
from .mixins.ping import PingMixin
from .mixins.services import ServicesMixin
from .mixins.dashboard import DashboardMixin
from .mixins.cprofile import CProfileMixin
from .mixins.store import StoreMixin
from .mixins.apps import AppsMixin
from typing import Any, Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from .types.client import DAPMessage, ServerInfoResult

# Module-level counter used to generate unique client identifiers (CLIENT-0, CLIENT-1, …)
# so multiple client instances running in the same process are distinguishable in logs.
client_id = 0

__all__ = [
    'RocketRideClient',
    'RocketRideException',
]


class RocketRideClient(
    ConnectionMixin,
    ExecutionMixin,
    DataMixin,
    ChatMixin,
    EventMixin,
    PingMixin,
    ServicesMixin,
    DashboardMixin,
    CProfileMixin,
    StoreMixin,
    AppsMixin,
    DAPClient,
):
    """
    Main RocketRide client for connecting to RocketRide servers and services.

    This client combines all functionality needed to work with RocketRide:
    - Connection management (connect/disconnect)
    - Pipeline execution (start, monitor, terminate pipelines)
    - Data operations (send data, upload files, streaming)
    - AI chat functionality (ask questions, get responses)
    - Event handling (monitor pipeline progress, receive notifications)
    - Server connectivity testing (ping operations)

    The client supports both synchronous and asynchronous usage patterns
    and can be used as a context manager for automatic connection handling.

    Args:
        uri (str, optional): Service URI of the RocketRide server (e.g., "http://localhost:5565").
            If not provided, uses ROCKETRIDE_URI environment variable or default service.
        auth (str, optional): Your API key or access token for authentication.
            If not provided, uses ROCKETRIDE_APIKEY environment variable. Required at connect time.
        **kwargs: Additional configuration options like custom module name

    Raises:
        ValueError: If auth is not provided and ROCKETRIDE_APIKEY env var is not set
        ConnectionError: If unable to connect to the specified server

    Example:
        # Explicit connection management
        client = RocketRideClient(uri="http://localhost:5565")
        result = await client.connect("your_api_key")  # returns ConnectResult
        try:
            token = await client.use(filepath="my_pipeline.json")
            await client.send(token, "Process this data")
        finally:
            await client.disconnect()

        # Using ROCKETRIDE_APIKEY env var (connect() falls back to it when no credential given)
        client = RocketRideClient()
        result = await client.connect()
        try:
            token = await client.use(filepath="my_pipeline.json")
        finally:
            await client.disconnect()
    """

    def __init__(
        self,
        uri: str = '',
        auth: str = '',
        **kwargs,
    ):
        """
        Create a new RocketRide client instance.

        Args:
            uri: WebSocket URI of your RocketRide server (e.g., "ws://localhost:5565").
                Optional; uses ROCKETRIDE_URI from env or .env if empty.
            auth: Your API key or access token. Optional; uses ROCKETRIDE_APIKEY from env or .env if empty.
            **kwargs: Additional options:
                - env: Dictionary of environment variables to use instead of os.environ and
                    .env, read only for the client's own connection (ROCKETRIDE_URI,
                    ROCKETRIDE_APIKEY); nothing from it is sent to a run
                - module: Custom module name for client identification
                - ws_path: Custom WebSocket path override (default: '/task/service').
                    Use '/models' for the model server.
                - request_timeout: Default timeout in ms for individual requests (default: no timeout)
                - max_retry_time: Max total time in ms to keep retrying connections (default: forever)
                - persist: Enable automatic reconnection with exponential backoff (default: False)
                - on_protocol_message: Callable[[str], None] for logging raw DAP messages
                - on_debug_message: Callable[[str], None] for debug output

        Raises:
            ValueError: If URI is empty or not a string
        """
        global client_id

        # Get or load environment variables
        env = kwargs.get('env', None)
        if env is None:
            # Start with process environment so ROCKETRIDE_* vars work out of the box.
            self._env = dict(os.environ)

            # Try to load .env file
            try:
                # Resolve the .env path relative to the current working directory
                env_path = os.path.join(os.getcwd(), '.env')
                if os.path.exists(env_path):
                    with open(env_path, 'r', encoding='utf-8') as f:
                        for line in f:
                            line = line.strip()
                            # Skip comments and empty lines
                            if not line or line.startswith('#'):
                                continue
                            # Parse KEY=VALUE format
                            if '=' in line:
                                key, value = line.split('=', 1)
                                key = key.strip()
                                value = value.strip()
                                # Remove quotes if present
                                if (value.startswith('"') and value.endswith('"')) or (
                                    value.startswith("'") and value.endswith("'")
                                ):
                                    value = value[1:-1]
                                # A process variable wins, even when empty; one of the two settings this
                                # client connects with, set to nothing or to whitespace alone, is unset, so it
                                # never hides the file's value (the CLIs' loader's rule for its connection names)
                                current = self._env.get(key)
                                connection_setting = key in ('ROCKETRIDE_URI', 'ROCKETRIDE_APIKEY')
                                if current is None or (connection_setting and not current.strip()):
                                    self._env[key] = value
            except Exception:
                # File doesn't exist or can't be read - that's okay
                pass
        else:
            # Use the provided env dictionary; copy it so the caller's dict is not mutated
            self._env = dict(env)

        # If we didn't get the URI, look at the env. If not there,
        # use the default
        if not uri:
            uri = self._env.get('ROCKETRIDE_URI', CONST_DEFAULT_WEB_CLOUD)

        # If no explicit auth credential was given, fall back to the environment variable
        if not auth:
            auth = self._env.get('ROCKETRIDE_APIKEY', None)

        # Normalize the URI into a fully-formed WebSocket address
        from .mixins.connection import ConnectionMixin

        # Convert the HTTP/HTTPS URI (or bare host:port) to a wss:// or ws:// URI.
        # ws_path defaults to '/task/service'; model server clients pass '/models'.
        self._ws_path = kwargs.get('ws_path', '/task/service')
        self._uri = ConnectionMixin._get_websocket_uri(uri, self._ws_path)
        self._apikey = auth

        # Initialize chat question counter — each chat request gets a unique sequential ID
        self._next_chat_id = 1

        # Synchronous mode support (advanced usage)
        self._loop = None  # background event loop thread for sync wrappers
        self._thread = None  # background thread that runs the event loop

        # Debug Adapter Protocol integration
        self._dap_attempted = False  # True once the DAP layer has attempted a connection
        self._dap_send = None  # Optional callable injected by DAP tooling to intercept sends

        # Create unique client identifier
        client_name = f'CLIENT-{client_id}'
        client_id += 1

        # Client identification for auth handshake
        from rocketride import __version__

        # Use caller-supplied display name/version if provided; fall back to SDK defaults
        self._client_display_name = kwargs.get('client_name', None) or 'Python SDK'
        self._client_display_version = kwargs.get('client_version', None) or __version__

        # Trace callback for observing all call() traffic
        self._on_trace: 'Callable[[int, DAPMessage], None] | None' = kwargs.get('on_trace', None)

        # Public mode — permanently unauthenticated, only rrext_public_* commands. Read by
        # connect(), which attaches without logging in when it is set.
        self._public = kwargs.get('public', False)

        # Pop kwargs consumed by this constructor so they don't collide
        # with the explicit keyword arguments passed to super().__init__().
        module = kwargs.pop('module', client_name)
        kwargs.pop('ws_path', None)
        kwargs.pop('client_name', None)
        kwargs.pop('client_version', None)
        kwargs.pop('public', None)
        kwargs.pop('on_trace', None)
        kwargs.pop('env', None)

        # Initialize the underlying DAP client; transport is created in _internal_connect
        super().__init__(transport=None, module=module, **kwargs)

    # =========================================================================
    # ASYNC CONTEXT MANAGER
    # =========================================================================

    async def __aenter__(self):
        """Enter async context."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Exit async context."""
        await self.disconnect()

    # =========================================================================
    # CALL — PUBLIC DAP COMMAND INTERFACE
    # =========================================================================

    # Trace type constants (mirrors TypeScript TraceType enum)
    TRACE_REQUEST = 0
    TRACE_SUCCESS = 1
    TRACE_ERROR = 2

    async def call(self, command: str, *, token: str = None, timeout: float = None, **kwargs) -> dict:
        """
        Send a DAP command, unwrap the response body, and raise on failure.

        This is the single public entry point for all typed DAP operations.
        The :attr:`account` and :attr:`billing` namespaces delegate here.

        If an ``on_trace`` callback was provided in the constructor kwargs,
        it is invoked before the request (TRACE_REQUEST) and after completion
        (TRACE_SUCCESS or TRACE_ERROR).

        Args:
            command: DAP command name (e.g. "rrext_account_me").
            token: Optional task/session token for scoped calls.
            timeout: Optional per-request timeout in ms.
            **kwargs: Key/value arguments forwarded in the request.

        Returns:
            The ``body`` field of a successful DAP response.

        Raises:
            CommandException: If the server signals failure; ``code`` says why, when the server sends one.
        """
        # Build the raw DAP request
        message = self.build_request(command=command, token=token, arguments=kwargs)

        # Trace: outbound request
        if self._on_trace:
            self._on_trace(self.TRACE_REQUEST, message)

        response = await self.request(message, timeout=timeout)

        if self.did_fail(response):
            if self._on_trace:
                self._on_trace(self.TRACE_ERROR, response)
            raise CommandException({**response, 'message': response.get('message') or f'{command} failed'})

        # Trace: success response
        if self._on_trace:
            self._on_trace(self.TRACE_SUCCESS, response)

        return response.get('body') or {}

    async def tool(
        self,
        *,
        tool: str,
        address: str = None,
        token: str = None,
        node_id: str = '',
        input: dict = None,
        timeout: float = None,
    ) -> Any:
        """
        Invoke a @tool_function on a pipeline node.

        Sends a ``tool`` subcommand through the DAP data connection.  The
        server borrows a pipeline instance from the pool, dispatches the tool
        call through the control plane, and returns the result directly -- no
        Question, Answer, or SSE overhead.

        A standalone tool call is a binding of its own: it resolves the
        address the way :meth:`submit` does and STARTS the publication's
        engine when it is dormant, so a front end may call a node of a pipe
        nobody has used recently. A node the entry source did not load fails
        at the engine.

        Args:
            tool: Name of the @tool_function to invoke (e.g. ``'search'``,
                ``'list'``, ``'execute'``).
            address: The pipe's address (``[<root>/]developerId.pipelineId[.source]``),
                or the ``address`` a :meth:`use`/:meth:`submit` result
                returned beside its control id. Pass the same address an
                :meth:`interfaces` call was made with (a rooted
                ``@<team>/...`` one included), so discovery and execution
                land on the same publication.
            token: Deprecated spelling of ``address``; one of the two is
                required.
            node_id: Target node ID.  When empty the call broadcasts to all
                tool-lane nodes; the first node that owns the tool handles it.
            input: Arguments forwarded to the tool function.
            timeout: Optional per-request timeout in ms.

        Returns:
            The tool's return value (typically a dict).

        Raises:
            ValueError: Neither ``address`` nor ``token`` was given.
            RuntimeError: If the server signals failure or no node handles the
                requested tool.
        """
        target = address or token
        if not target:
            raise ValueError('tool() needs the pipe address (address=)')
        args = {'subcommand': 'tool', 'tool': tool, 'nodeId': node_id, 'input': input or {}}
        result = await self.call('rrext_process', token=target, timeout=timeout, **args)
        return result.get('result')

    async def interfaces(self, address: str) -> dict:
        """
        What the publication that answers ``address`` offers a front end.

        One pure read -- no engine is started, no hold is taken, nothing is
        billed. The address resolves the way :meth:`submit` resolves a name
        (your ``@me`` publication, your teams in team order, the publisher's
        ``@public`` one; a rooted address such as
        ``@Production/acme.docBrain`` reads only that rung) and the pinned
        version's spec is projected server-side, so the spec never leaves the
        server. Sources sit under
        their own address (``acme.docBrain.chat``), every other node under the
        pipe address (``acme.docBrain``, the default source). A front end
        filters with plain equality on the catalog classType word: ``chat``,
        ``dropper``, ``database``.

        Args:
            address: ``[<root>/]developerId.pipelineId[.source]``; a source
                segment resolves as it does for :meth:`submit`, and the map
                covers the whole pipe whichever source is named.

        Returns:
            ``{'address', 'rung', 'version', 'name'?, 'teamId'?, 'handle'?, 'app'?, 'runKind'?,
            'interfaces', 'sources', 'permission', 'parameters'}`` (``name`` is the
            pipeline's display name, its own ``name``, absent when it has
            none; ``teamId`` and ``handle`` are there when a team's rung
            answers: the team as a deployment row names it,
            ``=team/<id>``, passed back unchanged, and the name to show,
            ``@Development``; ``app`` is ``{'appId', 'pipe', 'version'}`` when
            your live run of an app's own pipe answers, the app version it was
            loaded from; ``runKind`` is there when a live run answers:
            ``deploy`` for a publication's run, a run-now included, whose
            ``version`` may be None, and ``dev`` for a pipeline you sent)
            where ``interfaces`` is
            ``{address: {classType: [{'nodeId', 'name'}]}}``; ``sources`` is
            what each source is, by the source's address,
            ``{address: {'nodeId', 'name', 'title', 'kind', 'entry', 'lanes',
            'stores'?}}``
            (``kind`` is its service's ``sourceKind``: ``request``,
            ``listener`` or ``scan``, a service that declares none being a
            scan; ``entry`` is ``tool`` for a source that hosts tools or is
            one, else ``data``; ``lanes`` are those it declares on
            ``_source``; ``stores`` is ``[{'nodeId', 'lanes'}]``, the store
            nodes (catalog classType ``store``, the File Store included) its
            data is wired to through any number of nodes, and the store's own
            input lanes it arrives on, followed by the lanes each node's
            service declares: no proof that anything was stored, empty when
            it is wired to none by those lanes, absent when the server did
            not say); ``permission`` is the most the pipeline can do,
            ``read``, ``write`` or ``destructive``: the most permissive of its
            nodes' (a node that declares none, one you are not served, and a
            node a user published count as ``destructive``); and
            ``parameters`` is the pipeline's per-call parameters as a caller
            sees them, ``[{'name', 'default', 'tool', 'type'?, 'title'?,
            'description'?, 'enum'?, 'minimum'?, 'maximum'?, 'items'?}]``
            (``tool`` says whether an LLM may set it; ``items`` is ``{'type'}``,
            the item type of a list parameter whose items are single values; no
            node or field is told).

        Raises:
            RuntimeError: No published rung serves you (``TASK_NOT_REGISTERED``),
                or the address is outside a scoped key's endpoints.
        """
        return await self.call('rrext_deploy_pipe', subcommand='interfaces', address=address)

    # =========================================================================
    # NAMESPACED API ACCESSORS
    # =========================================================================

    @cached_property
    def account(self) -> AccountApi:
        """Account management operations (profile, keys, org, members, teams)."""
        return AccountApi(self)

    @cached_property
    def billing(self) -> BillingApi:
        """Billing and subscription operations (plans, checkout, credits)."""
        return BillingApi(self)

    @cached_property
    def credentials(self) -> CredentialsApi:
        """The signed-in person's connections, which a node names in its config: context, types, test, and managing (create, list, get, update, delete)."""
        return CredentialsApi(self)

    @cached_property
    def consent(self) -> ConsentApi:
        """A connection owner's answers to a refused start's question (``DAPException.consent``): answer, request, list, revoke, refuse."""
        return ConsentApi(self)

    @cached_property
    def database(self) -> DatabaseApi:
        """Direct database query operations (raw SQL/Cypher execution)."""
        return DatabaseApi(self)

    @cached_property
    def deploy(self) -> DeployApi:
        """Deployment management operations (add, remove, list, status, update)."""
        return DeployApi(self)

    @cached_property
    def log(self) -> LogApi:
        """Run-log continuum operations (chapters, ranged reads, delete)."""
        return LogApi(self)

    # =========================================================================
    # TASK METHODS
    # =========================================================================

    async def get_task_token(self, project_id: str, source: str, *, team_id: str = '') -> str:
        """
        Resolve a running task's control id from its project ID and source component.

        The control id is what terminate, restart, send and the status verbs
        take. Use it to find a control another session started (the id a
        ``use()`` or ``submit()`` returned stays valid across a restart).

        The scope IS the kind: pass ``team_id`` to resolve the team's
        DEPLOYED run. Omit it and the first run that answers is resolved:
        your own run of a pipeline you sent, your own deployment's, your
        teams' in team order, your organization's, then yours on the store,
        so it may be a deployment's.

        RAISES when there is no such run, and when there is one the caller may
        not see: the server resolves the run and checks ``task.monitor``
        through one path, so a missing run and a refused one both come back as
        an error rather than as a value. There is no "not found" return to
        read -- a successful answer always carries the control id.

        Args:
            project_id: The pipeline's own id, or its full name
                (``developerId.pipelineId``, as a deployment row has it);
                your run of another publisher's store pipeline is found by
                the full name only.
            source: The source component identifier.
            team_id: Address the team's deploy run: a deployment row's
                ``teamId`` passed back unchanged (a row of your
                organization's place or of the store (``@public``) finds the
                run there; on the store's, only your own run, and a
                schedule's or a run-now's run there only on a local install,
                where you and the organization have one id), or a team id;
                empty for the first run that answers (above).

        Returns:
            The control id.

        Raises:
            Exception: No such run, or one this caller may not monitor.
        """
        args = {'projectId': project_id, 'source': source}
        if team_id:
            args['teamId'] = team_id
        body = await self.call('rrext_get_token', **args)
        # A successful answer always carries it: the server returns the control id in the token
        # slot, and a run it cannot resolve raises instead of answering without one.
        return body['token']

    async def get_task_pipeline(self, token: str) -> 'dict | None':
        """
        Retrieve the unresolved pipeline for a running task.

        The pipeline is returned exactly as stored on the task.

        Args:
            token: The control id returned by :meth:`get_task_token`.

        A run of another organization's published pipeline is refused: only
        the publisher's organization reads a published pipeline's source.

        RAISES when there is no such task, and when there is one the caller may
        not see: the server resolves the control and checks ``task.monitor``
        through one path, so a missing task and a refused one both come back as
        an error.

        Returns:
            The unresolved pipeline dict, or None when the control carries no
            pipeline -- which is a control's state, not a lookup failure.
        """
        body = await self.call('rrext_get_pipeline', token=token)
        return body.get('pipeline')

    # =========================================================================
    # SERVER INFO — PRE-AUTH PROBE
    # =========================================================================

    @staticmethod
    async def get_server_info(uri: str, timeout: float = None) -> 'ServerInfoResult':
        """
        Probe a server for its capabilities without authenticating.

        Creates a temporary public connection and sends an
        ``rrext_public_probe`` command. The server responds with version,
        capabilities, platform, and public apps without requiring credentials.

        Args:
            uri: Server URI (e.g. ``"localhost:5565"`` or ``"https://cloud.example.com"``).
            timeout: Optional timeout in milliseconds for the entire operation.

        Returns:
            A :class:`~rocketride.types.ServerInfoResult` dict with ``version``,
            ``capabilities``, ``platform``, and ``apps`` keys, plus
            ``stripePublishableKey`` when the server has billing configured.
            ``endpoints`` is always present with both keys resolved to
            absolute URLs (see :meth:`resolve_endpoints`).

        Raises:
            RuntimeError: If the server is unreachable or does not support probes.

        Example::

            info = await RocketRideClient.get_server_info('localhost:5565')
            if 'saas' in info.get('capabilities', []):
                # Show cloud sign-in options
                pass
        """
        # Build a throwaway public client — permanently unauthenticated
        client = RocketRideClient(uri=uri, auth='', persist=False, public=True)
        try:
            # Open a public connection (no auth handshake)
            await client.connect(timeout=timeout)

            # Send rrext_public_probe — allowed on unauthenticated connections
            message = client.build_request('rrext_public_probe', arguments={})
            response = await client.request(message, timeout=timeout)

            if client.did_fail(response):
                raise RuntimeError(response.get('message', 'Server info request failed'))

            # `or {}` (not a default) — a present-but-None body must also
            # normalize, exactly like call() and the TS SDK's `?? {}`.
            body = response.get('body') or {}
            # `version` is documented as a string, and the server sends an OBJECT there:
            # rocketlib.getVersion() returns {version, hash, stamp}. So the string is taken out of
            # it and the object is kept whole under `build`. A server that sends a plain string is
            # left alone and gets no `build`, which is what an older one does. Nothing invents a
            # version: a probe without one stays without one rather than reporting an empty string
            # as though the server had answered. The TypeScript SDK does the same, in getServerInfo.
            reported = body.get('version')
            if isinstance(reported, dict):
                body['build'] = reported
                inner = reported.get('version')
                if isinstance(inner, str):
                    body['version'] = inner
                else:
                    body.pop('version', None)
            # Resolve the endpoints HERE, where the probed URI is known, so
            # consumers always receive absolute URLs and never branch on
            # presence — a pre-endpoints server or an 'origin' sentinel both
            # resolve to the address this probe was made to.
            body['endpoints'] = RocketRideClient.resolve_endpoints(body.get('endpoints'), uri)
            return body
        finally:
            await client.disconnect()

    @staticmethod
    def resolve_endpoints(endpoints: 'dict | None', probed_uri: str) -> 'dict':
        """
        Resolve a probe's ``endpoints`` block against the URI that was probed.

        The wire value for each key is an absolute URL or the literal
        ``'origin'`` — the server's way of saying "wherever you reached me"
        (a server behind a proxy cannot know its public name). Absent keys
        and a missing block (pre-endpoints servers) mean ``'origin'`` too,
        so the ONE conditional in the whole scheme lives here and callers
        get a complete ``{api, ui}`` of absolute URLs unconditionally.

        Args:
            endpoints: The raw ``endpoints`` value from the probe body, if any.
            probed_uri: The URI :meth:`get_server_info` connected to.

        Returns:
            Dict with ``api`` and ``ui`` resolved to absolute URLs.
        """
        origin = RocketRideClient.normalize_uri(probed_uri)
        raw = endpoints or {}

        def _resolve(value: 'str | None') -> str:
            # Step: absent or the 'origin' sentinel -> the probed address.
            return origin if not value or value == 'origin' else value

        return {'api': _resolve(raw.get('api')), 'ui': _resolve(raw.get('ui'))}
