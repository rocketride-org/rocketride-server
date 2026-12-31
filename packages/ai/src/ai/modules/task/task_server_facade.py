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
The server's own connections to its TaskServer, made in-process: no socket, no login of its own.

- ``start_server_task`` / ``start_server_task_as_team``: launch a task.
- ``InProcessClient``: an SDK client for a caller the server has already
  authenticated (the HTTP data door), connected to a ``TaskConn`` of its own
  through a pair of in-process transports.
"""

import asyncio
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Optional, Set, Tuple, Union

from rocketride import RocketRideClient
from rocketride.core import DAPClient

from ai.account.models import AccountInfo
from ai.common.dap import TransportBase

from .task_conn import TaskConn
from .task_control import Attribution, DeploymentRef, Listing

if TYPE_CHECKING:
    from .task_server import TaskServer


# =============================================================================
# PUBLIC
# =============================================================================


class ServerTaskAuthError(Exception):
    """Token authentication failed; distinct from transient execution errors."""


async def start_server_task(server: 'TaskServer', token: str, pipeline: Dict[str, Any]) -> str:
    """Authenticate ``token`` and execute ``pipeline`` on ``server``; return the task address.

    Raises:
        ServerTaskAuthError: Authentication failed.
        RuntimeError: Execute request did not succeed.
    """
    conn = _InProcessConn(server)

    try:
        await conn.request('auth', arguments={'auth': token})
    except RuntimeError as exc:
        raise ServerTaskAuthError(str(exc)) from exc

    exec_response = await conn.request('execute', arguments={'pipeline': pipeline})

    return exec_response['body']['token']


async def start_server_task_as_team(
    server: 'TaskServer',
    pipeline: Dict[str, Any],
    *,
    attribution: Attribution,
    deployment: DeploymentRef,
    trigger: str = 'schedule',
    ttl: Optional[int] = None,
    trace_level: Optional[str] = None,
    debug_out: bool = False,
    developer_id: str = '',
    version: Optional[int] = None,
    pinned: bool = False,
    caller_account: Any = None,
    deployment_epoch: Optional[float] = None,
    listing: Optional[Listing] = None,
    launch: Optional[Dict[str, Any]] = None,
) -> str:
    """Execute ``pipeline`` as a DEPLOYMENT run — no stored credential; return the control's KEY.

    The trusted dispatch path for published runs (a ``submit(name)`` start,
    a schedule fire, a run-now): instead of replaying a user token, the
    connection's identity is CONSTRUCTED server-side from the run's row of
    the rung table (``attribution``, plan 8.3), which rides the connection
    as a trusted attribute read by on_execute — never as DAP arguments, so
    remote clients cannot spoof a deploy run or pick who pays.

      - The OWNER (``attribution.owner_kind``/``owner_id``) is where the run
        lives: a user (``@me``, a caller's ``@public``), a team (``@team``,
        one control per caller) or the org (``@org``, an unattended
        ``@public``).
      - The payer, the ledger user and the ledger team are the row's: a run
        with no caller has no user but on ``@me``, and ``@org``/``@public``
        no team. The ORG mode (an org-owned run with no caller) carries no
        user and no team at all, only the org.
      - The environment is the row's: the caller's org, home team and user
        on every rung; a run with no caller takes org and the publication's
        team, with the publisher's own user layer on ``@me``.
      - The deployment the run resolved through (``deployment``) rides the
        same trusted channel: the publisher's disable/remove releases the
        run's hold.
      - ``developer_id`` is the address namespace when it is not the paying
        org's own: a ``@public`` run is billed to the caller's org while its
        address stays the publisher's.
      - ``version`` is the artifact version the run starts from; ``pinned``
        says the call named it (the rung's published version included, plan
        3.2), so the control has an identity of its own.
      - ``caller_account`` is the caller's own session (a ``submit(name)``
        start): the pipeline's declared roots resolve through it (plan 2.5).
        None for a run with no caller.
      - ``listing`` is the store listing of that version (plan 8.4): what
        the control's store gate re-checks per request; default free.
      - ``launch`` is an isolated name call's own ``threads`` and ``args``
        (``--isolated`` among them): they ride the execute arguments, so the
        run starts on an isolated engine of the caller's with them. None for
        every other run.

    Returns:
        The started control's registry KEY (an in-process handle for the
        scheduler and the manual-run door) — never sent to a client; the
        client-facing name is the control's ``address``.

    Raises:
        RuntimeError: Execute request did not succeed.
        PermissionError: The org has no developer id.
    """
    from ai.account import account
    from ai.account.app_deploy import developer_id_required
    from ai.account.models import AccountInfo

    # The address namespace comes from the org, not from a session, unless
    # the run's address lives in the publisher's namespace (@public)
    developer_id = developer_id or await account.get_developer_id(attribution.org_id)
    if not developer_id:
        raise PermissionError(developer_id_required('Running a deployment'))

    # Trusted entry point, but still validate the owner: a run with no owner
    # id would have no storage anchor and no run-log tree, so it would run
    # with storage tools refused and no log, both SILENTLY. Fail loud.
    if not attribution.owner_id:
        raise ValueError(f'A {attribution.owner_kind}-owned run requires its owner id')

    conn = _InProcessConn(server, deploy_dispatch=True)

    # Server-constructed identity: the ledger user (none for a run with no
    # caller but an unattended @me) and full task permissions on the ledger
    # team, if any, nothing else. No userToken — deploy runs hold no
    # credential. The org mode carries no team and the org-level grant.
    team_id = attribution.team_id
    conn._account_info = AccountInfo(
        userId=attribution.user_id,
        displayName='',
        email='',
        devTeam=team_id,
        teamOrder=[team_id] if team_id else [],
        organization={
            'id': attribution.org_id,
            'name': '',
            'permissions': ['org.admin'] if attribution.owner_kind == 'org' else [],
            'teams': (
                [
                    {
                        'id': team_id,
                        'name': '',
                        'permissions': ['task.control', 'task.monitor', 'task.data', 'task.store'],
                    }
                ]
                if team_id
                else []
            ),
            'developerId': developer_id,
        },
        capabilities=list(account.capabilities),
    )
    conn._authenticated = True

    # The trusted, non-wire channel for the run's classification
    conn._trusted_attribution = attribution
    conn._trusted_trigger = trigger
    conn._trusted_deployment = deployment
    conn._trusted_version = version
    conn._trusted_pinned = pinned
    conn._trusted_caller_account = caller_account
    conn._trusted_deployment_epoch = deployment_epoch
    conn._trusted_listing = listing

    # The schedule's run window rides the execute arguments: start_task
    # reads 'ttl', and a deploy run ALWAYS sends it. 0 means no window
    # (run until the pipeline exits); N means seconds until shutdown (the
    # 'fixed window' schedule option). Omitting it would silently apply
    # the server's DEFAULT idle timeout, which is a caller's run's policy.
    # The per-source execution settings ride the same way as a sent pipeline's:
    # 'pipelineTraceLevel' plus '--trace=debugOut' in the task args.
    arguments: Dict[str, Any] = {'pipeline': pipeline, 'ttl': int(ttl) if ttl else 0}
    if trace_level:
        arguments['pipelineTraceLevel'] = trace_level
    if debug_out:
        arguments['args'] = ['--trace=debugOut']
    # An isolated name call's own engine settings, as it sent them
    for name in ('threads', 'args'):
        if (launch or {}).get(name) is not None:
            arguments[name] = launch[name]
    exec_response = await conn.request('execute', arguments=arguments)

    # The response carries the control id in the token slot (plan section
    # 1): the registry key the in-process callers hold. Nothing is resolved
    # through the caller rungs: for a @me publication the synthetic account
    # IS the owning user, so a name walk would hand back that user's own
    # control of the same pipeline (same address), a pipeline they sent
    # included, instead of this run.
    return server.control_by_key(exec_response['body']['token']).key


class InProcessClient(RocketRideClient):
    """
    An SDK client for a caller this server has already authenticated, connected to the server in-process.

    The HTTP data door authenticates its caller once, in the web server's
    middleware. It then needs what an SDK caller has: pipes, the one-request
    ``process``, streamed writes, the caller's files, a target's interfaces.
    This is that client, unchanged but for how it connects: ``connect()``
    makes a ``TaskConn`` for the caller and joins the two with a pair of
    in-process transports (``_PairedTransport``), where an ordinary client
    opens a WebSocket to the server and logs in over it.

    Every message still goes through ``TaskConn.on_receive`` and its command
    handlers, so the control lookup, the permission checks, the credit check
    and the caller stamp are the ones a WebSocket caller's messages get. What
    is not repeated is the authentication: the connection's login is answered
    with the account the middleware resolved (``_HandedOverConn``).

    Use it as the door does: ``await client.connect()``, the work, then
    ``await client.disconnect()``, which ends the connection's session and
    releases what it still holds, as a socket's close does.
    """

    def __init__(self, server: 'TaskServer', account: AccountInfo) -> None:
        """
        Build the client; nothing is connected yet.

        Args:
            server: The task server the caller's requests go to.
            account: The caller's account, as the web server's middleware authenticated it.
        """
        # No address and no credential of its own: the environment's are not read for either
        super().__init__(uri='http://in-process', auth=_HANDED_OVER, env={})
        self._task_server = server
        self._handed_over = account

    async def _connect_a_transport(self, timeout: Optional[float] = None) -> None:
        """
        Join this client to a new ``TaskConn`` of the server, in place of opening a socket.

        Args:
            timeout: Unused: nothing here waits on a network.
        """
        if self.is_attached():
            return
        server = self._task_server
        near, far = _PairedTransport(), _PairedTransport()
        near.peer, far.peer = far, near

        # The server's side: a connection like any caller's, registered and released as a socket's is
        conn = _HandedOverConn(server._next_connection_id(), server, far, self._handed_over)
        await server._dapbase_on_connected(conn)
        far.on_closed = lambda: server._dapbase_on_disconnected(conn)
        await far.connect()

        # This side: the client's transport, as _connect_a_transport installs a socket's
        self._clear_session_pipes()
        self._authenticated = False
        self._connect_result = None
        self._transport = near
        self._bind_transport(near)
        await DAPClient.connect(self, timeout)


# =============================================================================
# PRIVATE
# =============================================================================

#: What an in-process client sends where a credential goes. It is no credential: nothing accepts it but the
#: connection made for that client, which never reads it (``_HandedOverConn``)
_HANDED_OVER = 'in-process'


class _HandedOverConn(TaskConn):
    """
    A caller's connection whose login is answered with the account the server already resolved for that caller.

    Everything else of a login runs as for a socket (``TaskConn.on_auth``):
    the protocol, the session lock, the dashboard event, the features named
    in the answer. Reachable only through the ``_PairedTransport`` its
    ``InProcessClient`` holds, never from a socket.
    """

    def __init__(self, connection_id: int, server: 'TaskServer', transport: TransportBase, account: AccountInfo):
        """
        Build the connection for one authenticated caller.

        Args:
            connection_id: The connection's id on the server.
            server: The task server.
            transport: The server's end of the pair.
            account: The caller's account.
        """
        super().__init__(connection_id, server, transport)
        self._handed_over = account

    async def _authenticate(self, credential: str) -> Union[AccountInfo, Tuple[str, str]]:
        """The caller's account, whatever the login sent: the middleware has authenticated this caller."""
        return self._handed_over


class _PairedTransport(TransportBase):
    """
    One end of a connection made of two transports in one process: what one sends, the other receives.

    A message is handed over as it is, a dict with its ``bytes`` still bytes:
    nothing is encoded, and nothing crosses a socket. Each message received
    is handled in a task of its own, as a socket's messages are, so a request
    that takes long (a pipe's close, which runs the pipeline) does not hold
    the ones after it, and a cancel reaches a request still running.
    """

    def __init__(self) -> None:
        """Start unconnected and unpaired; the maker sets ``peer`` on both ends."""
        super().__init__()
        #: The other end
        self.peer: Optional['_PairedTransport'] = None
        #: Called once when the connection closes, for what its owner releases then
        self.on_closed: Optional[Callable[[], Awaitable[None]]] = None
        self._draining = False
        self._handlers: Set['asyncio.Task'] = set()

    async def connect(self, timeout: Optional[float] = None) -> None:
        """Mark this end connected and tell its owner."""
        self._connected = True
        await self._transport_connected(None)

    async def send(self, message: Dict[str, Any]) -> None:
        """
        Hand a message to the other end.

        Args:
            message: The DAP message.

        Raises:
            ConnectionError: The connection is closed.
        """
        peer = self.peer
        if not self._connected or peer is None or not peer._connected:
            raise ConnectionError('The in-process connection is closed')
        # A closing end takes nothing new, as a draining socket discards what arrives
        if peer._draining:
            return
        task = asyncio.ensure_future(peer._transport_receive(message))
        peer._handlers.add(task)
        task.add_done_callback(peer._handled)

    def _handled(self, task: 'asyncio.Task') -> None:
        """Forget a finished handler, and say what one failed on: nothing else would."""
        self._handlers.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self._debug_message(f'A message handler failed: {task.exception()}')

    def disconnect(self) -> 'asyncio.Task':
        """
        Begin closing the connection, both ends; the task ends when it is closed.

        Returns:
            The close in flight; a second call returns the same one.
        """
        if self._drain_task is None:
            self._draining = True
            self._drain_task = asyncio.ensure_future(self._close())
        return self._drain_task

    async def _close(self) -> None:
        """Stop both ends, let the handlers in flight finish, then tell both owners."""
        ends = [end for end in (self, self.peer) if end is not None]
        for end in ends:
            end._draining = True
        # As soon as nothing more arrives, before the handlers are waited for (TaskConn.on_closing
        # closes the pipes the connection still holds)
        for end in ends:
            await end._transport_closing()
        # A handler that asked for this close is not waited for: it would wait for itself
        current = asyncio.current_task()
        pending = [task for end in ends for task in end._handlers if task is not current and not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for end in ends:
            was_connected, end._connected = end._connected, False
            if was_connected:
                await end._transport_disconnected(None, False)
            closed, end.on_closed = end.on_closed, None
            if closed is not None:
                await closed()


class _InProcessConn(TaskConn):
    """TaskConn wired to an _InProcessTransport instead of a real socket."""

    logs_refusals = False

    def __init__(self, server: 'TaskServer', *, deploy_dispatch: bool = False):
        """
        Build an in-process connection to ``server``.

        Args:
            server: The server the requests go to.
            deploy_dispatch: True for the trusted deploy dispatch's connection
                (``start_server_task_as_team``), which holds no credential; a
                connection that authenticates a token is not the dispatch.
        """
        super().__init__(server._next_connection_id(), server, _InProcessTransport())
        self.deploy_dispatch = deploy_dispatch
        # The exception behind the last error response, so the in-process
        # caller gets it itself: a TaskError keeps its code and fields
        # (engine_start_failed, not_found ...) instead of a flattened message
        self._last_exception: Optional[BaseException] = None

    def build_exception(self, message: Dict[str, Any], exc: BaseException) -> Dict[str, Any]:
        """Record the handler's exception beside the error response it becomes."""
        self._last_exception = exc
        return super().build_exception(message, exc)

    async def request(
        self,
        command: str,
        *,
        token: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        data: Union[bytes, str] = None,
    ) -> Dict[str, Any]:
        request = self.build_request(command, token=token, arguments=arguments, data=data)
        self._last_exception = None
        await self.on_receive(request)
        response = self._transport.get_response()
        if not response or not response.get('success'):
            if self._last_exception is not None:
                raise self._last_exception
            reason = (response.get('message') or 'no reason') if response else 'no response'
            raise RuntimeError(f'{command} failed: {reason}')
        return response


class _InProcessTransport(TransportBase):
    """DAP transport that keeps the last sent response."""

    def __init__(self) -> None:
        super().__init__()
        self._connected = True
        self._last_response: Optional[Dict[str, Any]] = None

    async def send(self, message: Dict[str, Any]) -> None:
        # Currently, other types of messages are not processed in the in-process context
        if message.get('type') == 'response':
            self._last_response = message

    def disconnect(self) -> 'asyncio.Task':
        self._connected = False

        async def _noop() -> None:
            return None

        return asyncio.ensure_future(_noop())

    def get_response(self) -> Optional[Dict[str, Any]]:
        return self._last_response
