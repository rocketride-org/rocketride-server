"""
Unit tests for ai.modules.task.task_conn.TaskConn.

TaskConn is the per-WebSocket DAP dispatcher that combines seven command
mixins (TaskEngine, Data, Monitor, Debug, Misc, Account, App) on top of DAPConn.
Constructing a real instance pulls in every mixin's __init__ and wires the
full server stack, so tests bypass __init__ via ``__new__`` and bind real
methods to a minimal namespace of attributes.

Focus areas:

- ``on_receive`` — pre-auth allowlist and post-auth dispatch
- ``on_auth`` — info-only probe, attempt cap, auth success / failure flow
- ``has_permission`` / ``verify_permission`` — permission gating
- ``verify_plans`` — pipeline plan validation
- ``get_token_slot`` — the control id from the token slot
- ``get_task`` — resolution under the caller's account
- ``send`` — message-counter bookkeeping
- ``on_rrext_ping`` — sanity ping
- ``get_connection_id`` — accessor
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


import pytest

from ai.modules.task.task_conn import TaskConn


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn(
    *,
    connection_id: int = 1,
    authenticated: bool = True,
    account_info=None,
    server=None,
):
    """
    Build a TaskConn whose multi-mixin __init__ is bypassed.

    Attributes consumed by the methods under test are set explicitly:
    ``_server``, ``_transport``, ``_account_info``, ``_authenticated``,
    ``_connection_id``, ``_client_ip``, ``_auth_attempts``, the session
    epoch and lock, counters,
    ``_messages_in/out``, ``_last_activity``, ``_monitors`` (empty),
    ``_protocol`` (2, the server's own, as before any login).

    Real DAPConn helpers (``build_response``, ``build_error``,
    ``build_event``, ``debug_message``) are stubbed with MagicMocks that
    return predictable shapes so assertions can inspect their args.

    Args:
        connection_id: identifier assigned to the connection.
        authenticated: initial auth state.
        account_info: optional AccountInfo-shaped stub.
        server: optional TaskServer-shaped stub.

    Returns:
        TaskConn: a test-ready instance with all interactions observable on
        its attributes.
    """
    conn = TaskConn.__new__(TaskConn)
    conn._task_order = asyncio.Lock()
    conn._connection_id = connection_id
    conn._client_ip = '127.0.0.1'
    conn._authenticated = authenticated
    conn._account_info = account_info
    conn._auth_attempts = 0
    conn._session_epoch = 0
    conn._session_lock = asyncio.Lock()
    conn._session_transition = False
    conn._messages_in = 0
    conn._messages_out = 0
    conn._last_activity = 0.0
    conn._connected_at = 0.0
    conn._client_info = {}
    conn._protocol = 2
    conn._monitors = {}
    conn._continuum_monitors = set()
    conn._server = server or MagicMock()

    transport = MagicMock()
    transport.send = AsyncMock()
    transport.disconnect = MagicMock()
    conn._transport = transport

    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.build_error = MagicMock(side_effect=lambda req, msg: {'type': 'response', 'success': False, 'message': msg})
    conn.build_event = MagicMock(
        side_effect=lambda evt, id='', body=None: {'type': 'event', 'event': evt, 'body': body}
    )
    conn.debug_message = MagicMock()
    return conn


def _make_account_info(*, auth: str = 'ak_user_token', user_id: str = 'user-1', dev_team: str = 'team-1', teams=None):
    """
    Build a minimal AccountInfo-shaped object covering the attributes
    TaskConn touches: ``auth`` (the credential string), ``userId``,
    ``userToken``, ``devTeam``, and ``organization`` (whose membership
    teams feed ``has_permission``'s union walk — devTeam itself carries
    no authorization meaning).

    Args:
        auth: credential string (an ``ak_``-prefixed API key in these tests).
        user_id: opaque user identifier.
        dev_team: the dev team id (billing/env only — never permissions).
        teams: membership team dicts; defaults to one entry for ``dev_team``.

    Returns:
        SimpleNamespace: a stand-in object with the expected attributes.
    """
    return SimpleNamespace(
        auth=auth,
        userId=user_id,
        userToken='token-' + user_id,
        devTeam=dev_team,
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': [],
            'teams': teams if teams is not None else [{'id': dev_team, 'name': 'Development', 'permissions': []}],
        },
        sysPermissions=[],
        waitlisted=False,
    )


# ---------------------------------------------------------------------------
# on_receive — auth gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_receive_allows_auth_before_authentication():
    """``auth`` requests are dispatched even when the connection is unauthenticated."""
    conn = _make_conn(authenticated=False)
    # Stub the parent on_receive — we only care that it was reached.
    parent_called = AsyncMock()

    async def fake_parent(msg):
        """Capture the dispatched message for assertion."""
        await parent_called(msg)

    # Bypass super() chain by replacing on_receive's downstream call site.
    # The simplest way: monkey-patch the bound method's __func__ via an
    # attribute that the method consults — but here we instead patch the
    # MRO's next class. We just verify that build_error / disconnect were
    # NOT called and on_receive returned normally.
    conn.build_error = MagicMock()
    await TaskConn.on_receive(conn, {'type': 'request', 'command': 'auth'})

    # No 'Not authenticated' error path triggered.
    conn.build_error.assert_not_called()
    conn._transport.disconnect.assert_not_called()


@pytest.mark.asyncio
async def test_on_receive_rejects_non_auth_when_unauthenticated():
    """Any non-auth command before auth is rejected with an error and disconnect."""
    conn = _make_conn(authenticated=False)
    await TaskConn.on_receive(conn, {'type': 'request', 'command': 'execute'})

    conn.build_error.assert_called_once()
    args, _ = conn.build_error.call_args
    assert args[1] == 'Not authenticated'
    conn._transport.send.assert_awaited_once()
    conn._transport.disconnect.assert_called_once()


@pytest.mark.asyncio
async def test_on_receive_increments_inbound_counter_and_activity():
    """Every received message updates `_messages_in` and `_last_activity`."""
    conn = _make_conn(authenticated=False)
    before = conn._messages_in
    await TaskConn.on_receive(conn, {'type': 'request', 'command': 'execute'})
    assert conn._messages_in == before + 1
    assert conn._last_activity > 0


@pytest.mark.asyncio
async def test_on_receive_handles_none_message():
    """Passing message=None coerces to {} and walks the unauthenticated path."""
    conn = _make_conn(authenticated=False)
    await TaskConn.on_receive(conn, None)
    # Empty dict -> type != 'request' -> falls to !authenticated branch.
    conn.build_error.assert_called_once()


@pytest.mark.asyncio
async def test_on_receive_refuses_launch_as_an_unsupported_command():
    """The DAP ``launch`` command is gone: it is answered as any unknown command, and nothing starts."""
    server = MagicMock()
    server.start_task = AsyncMock()
    conn = _make_conn(account_info=_make_account_info(), server=server)
    request = {
        'type': 'request',
        'command': 'launch',
        'seq': 7,
        'arguments': {'pipeline': {'schema': 2, 'components': []}},
    }

    assert not hasattr(TaskConn, 'on_launch')
    await TaskConn.on_receive(conn, request)

    # TaskConn.on_command answers it with an error naming the command; the connection stays open
    conn.build_error.assert_called_once_with(request, 'Unsupported command: launch')
    conn._transport.send.assert_awaited_once()
    assert conn._transport.send.await_args.args[0]['success'] is False
    conn._transport.disconnect.assert_not_called()
    server.start_task.assert_not_called()


# ---------------------------------------------------------------------------
# on_auth — auth flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_auth_caps_attempts_and_disconnects():
    """Beyond CONST_AUTH_MAX_ATTEMPTS_PER_CONN, further auth requests are rejected."""
    from ai.constants import CONST_AUTH_MAX_ATTEMPTS_PER_CONN

    conn = _make_conn(authenticated=False)
    conn._auth_attempts = CONST_AUTH_MAX_ATTEMPTS_PER_CONN  # next call goes over

    await TaskConn.on_auth(conn, {'command': 'auth', 'arguments': {'auth': 'something'}})

    conn.build_error.assert_called_once()
    assert 'Too many authentication attempts' in conn.build_error.call_args[0][1]
    conn._transport.disconnect.assert_called_once()


@pytest.mark.asyncio
async def test_on_auth_failed_credential_sends_error_and_disconnects():
    """authenticate_credential returning a (code, message) tuple is treated as failure."""
    server = MagicMock()
    server._server = MagicMock()
    server._server.authenticate_credential = AsyncMock(return_value=(401, 'bad credential'))
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(authenticated=False, server=server)

    await TaskConn.on_auth(conn, {'command': 'auth', 'arguments': {'auth': 'wrong'}})

    server.broadcast_server_event.assert_awaited_once()
    conn.build_error.assert_called_once()
    assert conn.build_error.call_args[0][1] == 'bad credential'
    conn._transport.disconnect.assert_called_once()
    assert conn._authenticated is False


@pytest.mark.asyncio
async def test_on_auth_success_sets_account_and_releases_unauthed_slot():
    """Successful auth captures account info, releases the IP slot, and broadcasts."""
    account = _make_account_info()
    account.to_connect_result = MagicMock(return_value={'session': 'abc'})

    server = MagicMock()
    server._server = MagicMock()
    server._server.authenticate_credential = AsyncMock(return_value=account)
    server.release_unauthed_slot = MagicMock()
    server.broadcast_server_event = AsyncMock()
    conn = _make_conn(authenticated=False, server=server)

    request = {
        'command': 'auth',
        'arguments': {
            'auth': 'secret-key',
            'clientName': 'rocketride-py',
            'clientVersion': '1.2.3',
        },
    }
    response = await TaskConn.on_auth(conn, request)

    assert conn._authenticated is True
    assert conn._account_info is account
    server.release_unauthed_slot.assert_called_once_with(conn._client_ip)
    assert conn._client_info == {'name': 'rocketride-py', 'version': '1.2.3'}
    server.broadcast_server_event.assert_awaited_once()
    # The answer names what this server does beyond the protocol's base: an SDK sends a one-frame request, and
    # drops its per-pipe SSE subscription, only to a server that says so
    assert response == {'type': 'response', 'body': {'session': 'abc', 'serverFeatures': ['process', 'stream']}}


def _logged_in_server(account, during_broadcast):
    """A server whose login accepts ``account`` and runs ``during_broadcast(conn)`` inside the dashboard broadcast."""
    server = MagicMock()
    server._server = MagicMock()
    server._server.authenticate_credential = AsyncMock(return_value=account)
    server.release_unauthed_slot = MagicMock()
    holder = {}

    async def broadcast(*_args, **_kwargs):
        during_broadcast(holder['conn'])

    server.broadcast_server_event = AsyncMock(side_effect=broadcast)
    conn = _make_conn(authenticated=False, server=server)
    holder['conn'] = conn
    return conn


@pytest.mark.asyncio
async def test_a_push_installed_during_the_login_broadcast_is_in_the_login_answer():
    """The push may reach the client before the answer: the answer then carries the same account, not the older one."""
    # This login created the user: only the login knows it, a rebuilt account cannot
    account = _make_account_info()
    account.isNewUser = True
    account.to_connect_result = MagicMock(
        return_value={'userId': 'user-1', 'userToken': account.userToken, 'isNewUser': True, 'apps': []}
    )
    fresh = _make_account_info()
    fresh.isNewUser = None
    fresh.to_connect_result = MagicMock(
        return_value={'userId': 'user-1', 'userToken': 'token-other', 'isNewUser': None, 'apps': [{'id': 'acme.clock'}]}
    )

    def install_fresh(conn):
        conn._account_info = fresh

    conn = _logged_in_server(account, install_fresh)
    response = await TaskConn.on_auth(conn, {'command': 'auth', 'arguments': {'auth': 'secret-key'}})

    # The account is the one installed now; the token, and whether the login
    # created the user, stay this login's
    assert response['body'] == {
        'userId': 'user-1',
        'userToken': account.userToken,
        'isNewUser': True,
        'apps': [{'id': 'acme.clock'}],
        'serverFeatures': ['process', 'stream'],
    }


@pytest.mark.asyncio
async def test_an_identity_of_another_user_installed_meanwhile_is_never_the_login_answer():
    """Only the same user's newer account replaces the one this login built."""
    account = _make_account_info()
    account.to_connect_result = MagicMock(return_value={'userId': 'user-1', 'userToken': account.userToken, 'apps': []})
    other = _make_account_info(user_id='user-2')
    other.to_connect_result = MagicMock(return_value={'userId': 'user-2', 'userToken': '', 'apps': []})

    def install_other(conn):
        conn._account_info = other

    conn = _logged_in_server(account, install_other)
    response = await TaskConn.on_auth(conn, {'command': 'auth', 'arguments': {'auth': 'secret-key'}})

    assert response['body']['userId'] == 'user-1'
    assert response['body']['userToken'] == account.userToken


# ---------------------------------------------------------------------------
# on_auth — wire protocol negotiation
# ---------------------------------------------------------------------------


def _auth_server():
    """A server stub whose credential check succeeds, with the account it returns."""
    account = _make_account_info()
    account.to_connect_result = MagicMock(return_value={'session': 'abc'})
    server = MagicMock()
    server._server = MagicMock()
    server._server.authenticate_credential = AsyncMock(return_value=account)
    server.release_unauthed_slot = MagicMock()
    server.broadcast_server_event = AsyncMock()
    return server


def _login(**arguments):
    """An ``auth`` request carrying a key and the given extra arguments."""
    return {'type': 'request', 'command': 'auth', 'seq': 1, 'arguments': {'auth': 'rr_key', **arguments}}


def _connection_added(server):
    """The body of the one ``connection_added`` dashboard event the login broadcast."""
    server.broadcast_server_event.assert_awaited_once()
    body = server.broadcast_server_event.await_args.args[1]['body']
    assert body['action'] == 'connection_added'
    return body


@pytest.mark.asyncio
async def test_on_auth_protocol_2_is_stored_and_reported():
    """A login naming protocol 2 is a protocol-2 connection, and the dashboard event says so."""
    server = _auth_server()
    conn = _make_conn(authenticated=False, server=server)

    await TaskConn.on_auth(conn, _login(protocol=2, clientName='rocketride-py', clientVersion='2.0.0'))

    assert conn._authenticated is True
    assert conn._protocol == 2
    body = _connection_added(server)
    assert body['protocol'] == 2
    assert (body['clientName'], body['clientVersion']) == ('rocketride-py', '2.0.0')


@pytest.mark.asyncio
async def test_on_auth_without_protocol_is_protocol_1():
    """A 1.x SDK sends no protocol: the connection is protocol 1 while the flag is on."""
    server = _auth_server()
    conn = _make_conn(authenticated=False, server=server)

    await TaskConn.on_auth(conn, _login(clientName='rocketride-py', clientVersion='1.6.0'))

    assert conn._authenticated is True
    assert conn._protocol == 1
    assert _connection_added(server)['protocol'] == 1


def _assert_version_mismatch(conn, server, client_protocol):
    """The login was refused with the structured error and nothing was authenticated."""
    server._server.authenticate_credential.assert_not_awaited()
    server.broadcast_server_event.assert_not_awaited()
    assert conn._authenticated is False
    assert conn._protocol == 2
    conn._transport.disconnect.assert_called_once()
    conn._transport.send.assert_awaited_once()
    refusal = conn._transport.send.await_args.args[0]
    assert refusal['success'] is False
    assert refusal['command'] == 'auth'
    assert refusal['code'] == 'TASK_VERSION_MISMATCH'
    assert 'protocol 2' in refusal['message']
    if client_protocol is not None:
        assert repr(client_protocol) in refusal['message']


@pytest.mark.asyncio
async def test_on_auth_without_protocol_is_refused_when_protocol_1_is_off(monkeypatch):
    """With CONST_ACCEPT_PROTOCOL_1 off, a login naming no protocol is a version mismatch."""
    from ai.modules.task import task_conn as tc_mod

    monkeypatch.setattr(tc_mod, 'CONST_ACCEPT_PROTOCOL_1', False)
    server = _auth_server()
    conn = _make_conn(authenticated=False, server=server)

    assert await TaskConn.on_auth(conn, _login(clientVersion='1.6.0')) is None

    _assert_version_mismatch(conn, server, None)


@pytest.mark.asyncio
@pytest.mark.parametrize('accept_protocol_1', [True, False])
@pytest.mark.parametrize('protocol', [3, 1, 0, '2', 2.0, True, None])
async def test_on_auth_refuses_a_protocol_it_does_not_speak(monkeypatch, accept_protocol_1, protocol):
    """Any ``protocol`` other than the integer 2 is refused, whatever the protocol-1 flag says."""
    from ai.modules.task import task_conn as tc_mod

    monkeypatch.setattr(tc_mod, 'CONST_ACCEPT_PROTOCOL_1', accept_protocol_1)
    server = _auth_server()
    conn = _make_conn(authenticated=False, server=server)

    assert await TaskConn.on_auth(conn, _login(protocol=protocol)) is None

    _assert_version_mismatch(conn, server, protocol)


def test_negotiate_protocol_names_both_sides_on_the_error():
    """The refusal carries the server's protocol and the one the client sent."""
    from ai.modules.task.types import TaskError

    with pytest.raises(TaskError) as refused:
        TaskConn._negotiate_protocol({'protocol': 3})

    assert refused.value.code == TaskError.VERSION_MISMATCH
    assert refused.value.serverProtocol == 2
    assert refused.value.clientProtocol == 3


@pytest.mark.asyncio
async def test_protocol_2_connection_is_not_translated():
    """The two guards are inert on a protocol-2 connection: old spellings pass through untouched."""
    conn = _make_conn()
    conn.on_rrext_process = AsyncMock(return_value=None)
    request = {'type': 'request', 'command': 'rrext_process', 'seq': 1, 'arguments': {'pipe_id': 4}}

    await TaskConn.on_receive(conn, request)
    conn.on_rrext_process.assert_awaited_once_with(request)

    response = {'type': 'response', 'command': 'rrext_process', 'success': True, 'body': {'pipeId': 4}}
    await TaskConn.send(conn, response)
    conn._transport.send.assert_awaited_once_with(response)
    assert response['body'] == {'pipeId': 4}


# ---------------------------------------------------------------------------
# has_permission / verify_permission
# ---------------------------------------------------------------------------


def test_has_permission_returns_false_without_account_info(monkeypatch):
    """An unauthenticated connection lacks all permissions."""
    conn = _make_conn(authenticated=False)
    assert conn.has_permission('task.control') is False
    assert conn.has_permission(['task.control', 'task.data']) is False


def test_has_permission_resolves_team_permissions(monkeypatch):
    """has_permission delegates to ``resolve_team_permissions`` and matches any granted perm."""
    from ai.modules.task import task_conn as tc_mod

    monkeypatch.setattr(tc_mod, 'resolve_team_permissions', lambda info, team: {'task.control', 'task.data'})

    conn = _make_conn(account_info=_make_account_info())
    assert conn.has_permission('task.control') is True
    assert conn.has_permission(['task.monitor', 'task.data']) is True
    assert conn.has_permission('task.admin') is False


def test_has_permission_swallows_permission_error(monkeypatch):
    """resolve_team_permissions raising PermissionError yields False instead of bubbling."""
    from ai.modules.task import task_conn as tc_mod

    def _raise(info, team):
        """Stand-in resolver that always denies."""
        raise PermissionError('no access')

    monkeypatch.setattr(tc_mod, 'resolve_team_permissions', _raise)

    conn = _make_conn(account_info=_make_account_info())
    assert conn.has_permission('task.control') is False


def test_has_permission_unions_membership_teams(monkeypatch):
    """The perm may come from ANY membership team — devTeam is irrelevant.

    The visibility model: what a session may do ambiently is the union of
    its memberships. A grant on the SECOND team suffices even though the
    dev team (billing/env only) holds nothing.
    """
    from ai.modules.task import task_conn as tc_mod

    grants = {'team-1': set(), 'team-2': {'task.control'}}
    monkeypatch.setattr(tc_mod, 'resolve_team_permissions', lambda info, team: grants[team])

    teams = [{'id': 'team-1', 'name': 'A', 'permissions': []}, {'id': 'team-2', 'name': 'B', 'permissions': []}]
    conn = _make_conn(account_info=_make_account_info(dev_team='team-1', teams=teams))
    assert conn.has_permission('task.control') is True


def test_has_permission_ignores_stale_dev_team(monkeypatch):
    """A stale devTeam (no membership) cannot affect the answer either way.

    The #373 class — a devTeam pointing outside the membership list — is
    structurally impossible now: the union walks memberships only, so the
    stale pointer neither denies (the old flood) nor grants.
    """
    from ai.modules.task import task_conn as tc_mod

    monkeypatch.setattr(tc_mod, 'resolve_team_permissions', lambda info, team: {'task.monitor'})

    teams = [{'id': 'team-2', 'name': 'B', 'permissions': []}]
    conn = _make_conn(account_info=_make_account_info(dev_team='team-gone', teams=teams))
    assert conn.has_permission('task.monitor') is True

    # No memberships at all: denied quietly, never raising.
    conn = _make_conn(account_info=_make_account_info(dev_team='team-gone', teams=[]))
    assert conn.has_permission('task.monitor') is False


def test_has_permission_superusers_pass_without_memberships(monkeypatch):
    """sys.admin/internal hold everything even with zero membership rows."""
    info = _make_account_info(teams=[])
    info.sysPermissions = ['sys.admin']
    conn = _make_conn(account_info=info)
    assert conn.has_permission('task.control') is True


def test_verify_permission_raises_on_missing(monkeypatch):
    """verify_permission turns a missing permission into a PermissionError."""
    from ai.modules.task import task_conn as tc_mod

    monkeypatch.setattr(tc_mod, 'resolve_team_permissions', lambda info, team: set())
    conn = _make_conn(account_info=_make_account_info())
    with pytest.raises(PermissionError, match="'task.control' denied"):
        conn.verify_permission('task.control')


def test_verify_permission_passes_when_present(monkeypatch):
    """verify_permission is a no-op when the permission is granted."""
    from ai.modules.task import task_conn as tc_mod

    monkeypatch.setattr(tc_mod, 'resolve_team_permissions', lambda info, team: {'task.control'})
    conn = _make_conn(account_info=_make_account_info())
    conn.verify_permission('task.control')  # must not raise


# ---------------------------------------------------------------------------
# verify_team_permission — real resolver, real org shapes
# ---------------------------------------------------------------------------


def _org(team_perms, *, team_id='team-1', org_perms=()):
    """One-org/one-team organization dict in the AccountInfo session shape."""
    return {
        'id': 'org-1',
        'permissions': list(org_perms),
        'teams': [{'id': team_id, 'name': 'Team One', 'permissions': list(team_perms)}],
    }


def test_verify_team_permission_grants_on_that_team():
    """The permission is resolved against the ADDRESSED team, not devTeam."""
    account = _make_account_info(dev_team='team-other')
    account.organization = _org(['task.control'], team_id='team-1')
    conn = _make_conn(account_info=account)
    conn.verify_team_permission('team-1', 'task.control')  # must not raise


def test_verify_team_permission_denies_missing_permission():
    """Membership without the required permission is denied."""
    account = _make_account_info()
    account.organization = _org(['task.monitor'])
    conn = _make_conn(account_info=account)
    with pytest.raises(PermissionError, match="'task.control' denied"):
        conn.verify_team_permission('team-1', 'task.control')


def test_verify_team_permission_denies_foreign_team_uniformly():
    """A team outside the caller's org denies exactly like a no-permission team
    (no existence leak).
    """
    account = _make_account_info()
    account.organization = _org(['task.control'])
    conn = _make_conn(account_info=account)
    with pytest.raises(PermissionError, match='no permissions for team'):
        conn.verify_team_permission('team-foreign', 'task.control')


def test_verify_team_permission_denies_without_org():
    """A no-org session holds no team permissions at all."""
    account = _make_account_info()
    account.organization = None
    conn = _make_conn(account_info=account)
    with pytest.raises(PermissionError, match='no permissions for team'):
        conn.verify_team_permission('team-1', 'task.control')


def test_verify_team_permission_org_admin_expands():
    """org.admin implies the full team permission set (resolver expansion)."""
    account = _make_account_info()
    account.organization = _org([], org_perms=['org.admin'])
    conn = _make_conn(account_info=account)
    conn.verify_team_permission('team-1', 'task.control')  # must not raise


def test_verify_team_permission_sys_admin_bypasses():
    """sys.admin bypasses team scoping entirely, even for foreign teams."""
    account = _make_account_info()
    account.organization = None
    account.sysPermissions = ['sys.admin']
    conn = _make_conn(account_info=account)
    conn.verify_team_permission('team-anything', 'task.control')  # must not raise


def test_verify_team_permission_requires_authentication():
    """No account info -> PermissionError before any resolution."""
    conn = _make_conn(authenticated=False, account_info=None)
    with pytest.raises(PermissionError, match='Not authenticated'):
        conn.verify_team_permission('team-1', 'task.control')


# ---------------------------------------------------------------------------
# require_zitadel_auth
# ---------------------------------------------------------------------------


def test_require_zitadel_auth_raises_when_unauthenticated():
    """Unauthenticated connection raises PermissionError."""
    conn = _make_conn(authenticated=False, account_info=None)
    with pytest.raises(PermissionError, match='Not authenticated'):
        conn.require_zitadel_auth()


def test_require_zitadel_auth_passes_when_authenticated():
    """Authenticated connection with account_info passes silently."""
    conn = _make_conn(authenticated=True, account_info=_make_account_info())
    conn.require_zitadel_auth()  # must not raise


# ---------------------------------------------------------------------------
# verify_plans
# ---------------------------------------------------------------------------


def test_verify_plans_returns_true_when_validation_succeeds(monkeypatch):
    """verify_plans returns True when the validator accepts the pipeline."""
    from ai.modules.task import task_conn as tc_mod

    fake_validator = MagicMock()
    fake_validator.validate = MagicMock(return_value=True)
    monkeypatch.setattr(tc_mod, 'AccountPipelineValidation', lambda: fake_validator)

    conn = _make_conn()
    assert conn.verify_plans(_make_account_info(), {'schema': 2, 'source': 's', 'components': []}) is True


def test_verify_plans_raises_when_validation_fails(monkeypatch):
    """A False validation result becomes a PermissionError."""
    from ai.modules.task import task_conn as tc_mod

    fake_validator = MagicMock()
    fake_validator.validate = MagicMock(return_value=False)
    monkeypatch.setattr(tc_mod, 'AccountPipelineValidation', lambda: fake_validator)

    conn = _make_conn()
    with pytest.raises(PermissionError, match='Invalid account plan'):
        conn.verify_plans(_make_account_info(), {})


# ---------------------------------------------------------------------------
# get_token_slot
# ---------------------------------------------------------------------------

CONTROL_ID = '=control/0123456789abcdef0123456789abcdef'


def test_get_token_slot_unauthenticated_raises():
    """get_token_slot without auth raises PermissionError."""
    conn = _make_conn(account_info=None)
    with pytest.raises(PermissionError, match='Not authenticated'):
        conn.get_token_slot({})


def test_get_token_slot_reads_the_token_slot_of_arguments():
    """The control id rides ``arguments.token``; a root-level token is not read."""
    conn = _make_conn(account_info=_make_account_info(auth='ak_user-key'))

    assert conn.get_token_slot({'arguments': {'token': CONTROL_ID}}) == CONTROL_ID
    assert conn.get_token_slot({'token': CONTROL_ID, 'arguments': {}}) == ''
    assert conn.get_token_slot({}) == ''


# ---------------------------------------------------------------------------
# get_task / get_control — the control by its id, re-checked against the caller
# ---------------------------------------------------------------------------


def test_get_task_propagates_the_lookups_refusal():
    """The lookup's verdict is the access check: a refusal propagates unchanged."""
    server = MagicMock()
    server.control_by_id = MagicMock(side_effect=PermissionError('Access denied: not your control'))

    conn = _make_conn(
        account_info=_make_account_info(auth='ak_user-1', user_id='user-1'),
        server=server,
    )

    with pytest.raises(PermissionError, match='Access denied'):
        conn.get_task({'arguments': {'token': CONTROL_ID}}, permissions='task.control')
    server.control_by_id.assert_called_once_with(CONTROL_ID, conn._account_info, 'task.control')


def test_get_task_returns_the_controls_task():
    """The control id, the caller's account and the required permission reach the
    lookup on every call; the control's task comes back.
    """
    target_task = SimpleNamespace(name='target')
    server = MagicMock()
    server.control_by_id = MagicMock(return_value=SimpleNamespace(teamId='team-1', owner_id='team-1', task=target_task))

    conn = _make_conn(
        account_info=_make_account_info(auth='ak_user-1', user_id='user-1'),
        server=server,
    )

    assert conn.get_task({'arguments': {'token': CONTROL_ID}}, permissions='task.control') is target_task
    server.control_by_id.assert_called_once_with(CONTROL_ID, conn._account_info, 'task.control')
    # No permission named: the lookup still runs with the account (reachability only).
    conn.get_control({'arguments': {'token': CONTROL_ID}})
    assert server.control_by_id.call_args.args == (CONTROL_ID, conn._account_info, None)


def test_get_control_refuses_an_address_in_the_token_slot():
    """The control verbs take the control id only (hard break inside the branch): an address is refused."""
    from ai.modules.task.task_server import TaskServer

    server = MagicMock()
    server.control_by_id = MagicMock(
        side_effect=lambda token, account, require: TaskServer.control_by_id(server, token, account, require)
    )
    conn = _make_conn(account_info=_make_account_info(auth='ak_user-1', user_id='user-1'), server=server)

    with pytest.raises(PermissionError, match='control id'):
        conn.get_control({'arguments': {'token': 'acme.pipe.src'}})


# ---------------------------------------------------------------------------
# send — outbound counter bookkeeping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_increments_outbound_counter_and_activity():
    """Each send() bumps _messages_out and refreshes _last_activity."""
    conn = _make_conn()
    before_count = conn._messages_out
    await TaskConn.send(conn, {'type': 'response'})
    assert conn._messages_out == before_count + 1
    assert conn._last_activity > 0
    conn._transport.send.assert_awaited_once_with({'type': 'response'})


# ---------------------------------------------------------------------------
# get_connection_id / on_rrext_ping
# ---------------------------------------------------------------------------


def test_get_connection_id_returns_init_value():
    """get_connection_id mirrors the integer passed at construction time."""
    conn = _make_conn(connection_id=42)
    assert conn.get_connection_id() == 42


@pytest.mark.asyncio
async def test_on_rrext_ping_returns_pong():
    """The ping handler returns a response with ``{'pong': True}``."""
    conn = _make_conn()
    response = await TaskConn.on_rrext_ping(conn, {'command': 'rrext_ping'})
    assert response == {'type': 'response', 'body': {'pong': True}}


# ---------------------------------------------------------------------------
# request / on_command — debug routing
# ---------------------------------------------------------------------------


def test_debug_handlers_are_gone():
    """The VSCode debugger surface is no longer reachable on TaskConn.

    Both the debugpy forwarding path (``request`` / ``on_command``) and every
    DebugCommands handler were removed with the pipeline debugger; nothing may
    resurrect them via the mixin chain.
    """
    for name in (
        'request',
        'on_initialize',
        'on_attach',
        'on_pause',
        'on_continue',
        'on_configurationDone',
        'on_threads',
        'on_disconnect',
    ):
        assert not hasattr(TaskConn, name), f'TaskConn still exposes {name}'


@pytest.mark.asyncio
async def test_unhandled_command_is_refused_not_silently_accepted():
    """A command with no handler must come back as an explicit failure.

    DAPConn's own fallback builds a default SUCCESS response, so without
    on_command a misspelled rrext_* — or a stale client still sending the
    removed debugger commands — would read as "it worked".
    """
    conn = _make_conn()

    for command in ('setBreakpoints', 'pause', 'rrext_bogus_xyz'):
        response = await TaskConn.on_command(conn, {'command': command})
        assert response['success'] is False, f'{command} was not refused'
        assert command in response['message']


def test_rrext_handlers_still_dispatch_by_name():
    """Deleting request()/on_command() also dropped their ``rrext_`` guard.

    That guard only ever rejected *unknown* rrext_ commands on their way to
    debugpy — every real one dispatches by name via ``on_{command}`` and never
    reached it. Assert the real handlers all still resolve, so the guard's
    removal is provably not a loss of admin surface.
    """
    # A floor, not a census: the exact count moves with unrelated work (the
    # app handlers were consolidated 6-into-1 upstream), so pin only that the
    # surface is still wholesale present.
    handlers = [n for n in dir(TaskConn) if n.startswith('on_rrext_')]
    assert len(handlers) >= 30, f'rrext surface shrank to {len(handlers)}'
    for name in ('on_rrext_dashboard', 'on_rrext_deploy', 'on_rrext_store', 'on_rrext_account_me'):
        assert callable(getattr(TaskConn, name, None)), f'{name} no longer dispatches'


@pytest.mark.asyncio
async def test_log_segment_response_offloads_to_send_text_raw_and_enforces_r324(monkeypatch):
    """Regression R14-C07-05-b2: large successful rrext_log segment responses offload
    backstop + JSON encoding to send_text_raw and withhold the reply if the session
    standing changes during the offload (R324).
    """
    import asyncio
    import json
    from ai.modules.task import run_log_seal

    sent_raw: list[str] = []
    sent_fallback: list[dict] = []

    class _RawTransport:
        def _debug_protocol_on(self) -> bool:
            return False

        async def send_text_raw(self, text: str) -> None:
            sent_raw.append(text)

        async def send(self, msg: dict) -> None:
            sent_fallback.append(msg)

    conn = _make_conn()
    conn._transport = _RawTransport()
    conn._protocol = 2
    conn._session_epoch = 1
    conn._account_info = MagicMock(userId='alice', organization={'id': 'org-1'})

    # 1. Large segment chunk with a well-formed sealed token -> offloaded via send_text_raw and scrubbed by backstop
    fake_token = f'{run_log_seal.TOKEN_START}rr2.1.{"a" * 16}.{"b" * 24}{run_log_seal.TOKEN_END}'
    big_data = ('line\n' * 15000) + fake_token
    msg = {
        'type': 'response',
        'request_seq': 7,
        'command': 'rrext_log',
        'success': True,
        'body': {'segment': 0, 'offset': 0, 'data': big_data, 'size': len(big_data), 'nextOffset': None, 'final': True},
    }
    await TaskConn.send(conn, msg)
    assert len(sent_raw) == 1 and not sent_fallback
    parsed = json.loads(sent_raw[0])
    assert fake_token not in parsed['body']['data']
    assert run_log_seal.MASK in parsed['body']['data']

    # 2. Session standing changes while asyncio.to_thread runs -> chunk withheld, SessionChanged sent
    sent_raw.clear()
    real_to_thread = asyncio.to_thread

    async def mutating_to_thread(fn, *a, **kw):
        res = await real_to_thread(fn, *a, **kw)
        conn._session_epoch += 1
        conn._account_info = None
        return res

    monkeypatch.setattr(asyncio, 'to_thread', mutating_to_thread)
    await TaskConn.send(conn, msg)
    assert not sent_raw
    assert len(sent_fallback) == 1
    assert sent_fallback[0]['success'] is False
    assert sent_fallback[0]['request_seq'] == 7

    # 3. Same-principal re-auth downgrading _protocol from 2 to 1 during offload re-encodes with legacy_wire
    from ai.modules.task import legacy_wire

    sent_raw.clear()
    sent_fallback.clear()
    conn._protocol = 2
    conn._account_info = MagicMock(userId='alice', organization={'id': 'org-1'})
    switched = False
    legacy_calls: list[int] = []
    real_legacy_encode = legacy_wire.encode

    def tracking_legacy_encode(payload):
        legacy_calls.append(1)
        return real_legacy_encode(payload)

    monkeypatch.setattr(legacy_wire, 'encode', tracking_legacy_encode)

    async def downgrading_to_thread(fn, *a, **kw):
        nonlocal switched
        res = await real_to_thread(fn, *a, **kw)
        if not switched:
            switched = True
            conn._protocol = 1
        return res

    monkeypatch.setattr(asyncio, 'to_thread', downgrading_to_thread)
    await TaskConn.send(conn, msg)
    assert len(sent_raw) == 1 and not sent_fallback
    assert legacy_calls == [1]
