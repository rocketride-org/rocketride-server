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
A node's credential fetch (``credential.get``), through the real channel dispatch.

Bindings are admitted on a real ``TaskEngine`` (``__init__`` bypassed), rows are read from a keyring backend
stand-in through the real ``keyring_backend``, and another caller's row comes from the real choice ladder. The
node's declaration is stood in except where a case reads a real service's.
"""

import contextlib
import socket
import threading
import uuid
from types import SimpleNamespace

import pytest

from ai.modules.task import node_credentials, task_credentials
from ai.modules.task.task_channel import ChannelStreams, handle

#: The real declaration reader, before any fixture stands it in
_REAL_NODE_CREDENTIAL = task_credentials.node_credential

#: The org every caller and control below is in, unless a case says otherwise
ORG = 'org-1'

URL = 'https://qdrant.example:6333'
NO_CONNECTION = 'credential.get: unavailable: the node has no connection of this type in this run'


class _Keyring:
    """A keyring backend with rows by owner and each level's choice for the node; ``read`` records every row read."""

    def __init__(self):
        self.rows = {}
        self.choices = {}
        self.read = []
        self.error = None

    def add(self, row_id, kind, owner, apikey, *, provider='qdrant', chosen=True, scopes=('docs',)):
        from ai.credentials.keyring import AccountRef

        ref = AccountRef(row_id, kind, provider, row_id, URL, {'url': URL}, tuple(scopes))
        self.rows[row_id] = (ref, owner, '{"apikey": "' + apikey + '"}')
        if chosen:
            self.choices[(kind, owner)] = row_id

    def choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id):
        if org_id != ORG or node_id != 'store_1' or pipeline_key != task_credentials.pipeline_key_for('proj-1'):
            return None
        return self.choices.get((owner_kind, owner_id))

    def get(self, row_id):
        if self.error is not None:
            raise self.error
        self.read.append(row_id)
        entry = self.rows.get(row_id)
        return entry[0] if entry else None

    def secret(self, row_id):
        self.read.append(row_id)
        return self.rows[row_id][2]

    def usable(self, *, org_id, user_id, team_id, provider):
        levels = {('user', user_id), ('team', team_id), ('org', org_id)}
        return [ref for ref, owner, _ in self.rows.values() if (ref.scope, owner) in levels]


@pytest.fixture
def keyring(monkeypatch):
    """The keyring stand-in as the server's backend; every node declares ``qdrant``."""
    from ai.credentials.keyring import set_keyring_backend

    backend = _Keyring()
    set_keyring_backend(backend)
    monkeypatch.setattr(
        task_credentials, 'node_credential', lambda provider, stored: SimpleNamespace(type='qdrant', matches=())
    )
    yield backend
    set_keyring_backend(None)


class _Resolver:
    """
    A name lookup in ``getaddrinfo``'s shape: each name's addresses, a failure for a name it does not know.

    A name answered by a ``threading.Event`` blocks until the event is set, then fails: a lookup that never answers
    in time. ``asked`` records every ``(name, port)`` looked up.
    """

    def __init__(self, answers=None):
        self.answers = dict(answers or {})
        self.asked = []

    def __call__(self, name, port, type=0):
        self.asked.append((name, port))
        answer = self.answers.get(name)
        if isinstance(answer, threading.Event):
            answer.wait(10)
            answer = None
        if answer is None:
            raise socket.gaierror(socket.EAI_NONAME, 'not known')
        return [
            (socket.AF_INET6 if ':' in address else socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, 0))
            for address in answer
        ]


@pytest.fixture(autouse=True)
def resolver(monkeypatch):
    """Every case's name lookup: a stand-in that knows no name until a case says so; no real DNS is asked."""
    stand_in = _Resolver()
    monkeypatch.setattr(node_credentials, '_RESOLVER', stand_in, raising=False)
    yield stand_in
    # A lookup left blocking by a case is let go
    for answer in stand_in.answers.values():
        if isinstance(answer, threading.Event):
            answer.set()


class _Order:
    """A control's index map: components in stack order (here, as listed)."""

    @staticmethod
    def order(components):
        return list(components)


def _control(row_id, *, caller_id='user-a', provider='store_qdrant', type_name='qdrant'):
    """Caller A's control in ORG: one node, ``store_1``, whose start chose ``row_id`` and resolved no scopes."""
    return SimpleNamespace(
        key='=control/' + uuid.uuid4().hex,
        control_id='control-1',
        pipeline={'schema': 2, 'components': [{'id': 'store_1', 'provider': provider}]},
        config=[{}],
        index_map=_Order(),
        credentials={
            'store_1': SimpleNamespace(
                account=SimpleNamespace(row_id=row_id, provider=type_name), scopes=task_credentials.NodeScopes()
            )
        },
        orgId=ORG,
        caller_id=caller_id,
        userId=caller_id,
        by_reference=None,
        run_kind='dev',
        project_id='proj-1',
        developer_id='',
        # The control resolved no rail node: its lookups see the engine's alone (TaskControl.own_nodes)
        own_nodes=contextlib.nullcontext,
    )


def _engine(*controls, shared=False, self_driven=False):
    """A real TaskEngine holding ``controls``, with only what the fetch reads (``__init__`` bypassed)."""
    from ai.modules.task.task_engine import TaskEngine
    from ai.modules.task.types import TaskError

    by_key = {control.key: control for control in controls}

    def control_by_key(key):
        if key not in by_key:
            raise TaskError(TaskError.NOT_REGISTERED, 'gone')
        return by_key[key]

    engine = TaskEngine.__new__(TaskEngine)
    engine._server = SimpleNamespace(node_id='n1', control_by_key=control_by_key)
    engine.engine_id = 3
    engine.id = 'task-3'
    engine.shared = shared
    engine.self_driven = self_driven
    engine._holds = {key: 0 for key in by_key}
    engine._bindings = {}
    engine._task_metrics = None
    engine.streams = ChannelStreams()
    engine.handed_rows = set()
    return engine


def _caller(user_id, teams=('team-t',), *, org=ORG, org_admin=False, sys_admin=False):
    """A request's account in ``org``: its home team first; an org admin or a sys admin where asked."""
    from ai.account.models import AccountInfo

    return AccountInfo(
        userId=user_id,
        teamOrder=list(teams),
        sysPermissions=['sys.admin'] if sys_admin else [],
        organization={
            'id': org,
            'name': 'Org',
            'permissions': ['org.admin'] if org_admin else [],
            'teams': [{'id': team, 'name': team, 'permissions': []} for team in teams],
        },
    )


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


async def _fetch(engine, correlation_id='', *, node='store_1', type_name='qdrant'):
    """One ``credential.get``; the reply body, or raises with the refusal's text."""
    arguments = {'node': node, 'type': type_name, 'scopes': []}
    if correlation_id:
        arguments['correlationId'] = correlation_id
    response = await handle(
        engine, _Client(), engine.streams, {'command': 'credential.get', 'arguments': arguments}, startup_open=False
    )
    if not response['success']:
        raise RuntimeError(response['message'])
    return response['body']


def _bound(control, caller=None, correlation_id='cid-1'):
    """A real engine holding ``control``, with one binding admitted for ``caller``."""
    engine = _engine(control)
    engine.admit_binding(correlation_id, control.key, caller)
    return engine


# ==== Answered ===================================================================================


@pytest.mark.asyncio
async def test_a_binding_gets_its_controls_row_as_stored(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')

    body = await _fetch(_bound(_control('row-a')), 'cid-1')

    assert body == {'type': 'qdrant', 'fields': {'url': URL, 'apikey': 'placeholder-a-key', 'scopes': ['docs']}}


@pytest.mark.asyncio
@pytest.mark.parametrize('self_driven', [True, False])
async def test_engine_level_work_on_a_private_engine_gets_its_one_controls_row(keyring, self_driven):
    """A self-driven source, or a C++ node's endpoint on a request-driven engine: the control's own row."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')

    body = await _fetch(_engine(_control('row-a'), self_driven=self_driven))

    assert body['fields']['apikey'] == 'placeholder-a-key'


@pytest.mark.asyncio
async def test_an_engine_level_fetch_registers_its_values_for_masking(keyring):
    """A C++ node's endpoint asks with no binding: what it is handed is masked in that control's output too.

    The masking is the HANDLER's, registered before it replies, so it cannot depend on who asked - and this is
    what lets a C++ node's fetch (engine-level, no correlationId) need no masking code of its own.
    """
    from ai.modules.task import credential_scrub

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    control = _control('row-a')
    try:
        body = await _fetch(_engine(control))

        # Served in the clear to the asker, which is the point of the call
        assert body['fields']['apikey'] == 'placeholder-a-key'

        # And held against that control's output from now on
        line = 'request failed: placeholder-a-key was refused'
        assert credential_scrub.mask(line, [control.key]) == 'request failed: *** was refused'
    finally:
        credential_scrub.release_control(control.key)


@pytest.mark.asyncio
async def test_a_fetch_writes_nothing_to_disk(keyring, monkeypatch):
    import builtins

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    engine = _bound(_control('row-a'))
    real_open = builtins.open

    def no_writes(file, mode='r', *args, **kwargs):
        if any(flag in mode for flag in 'wax+'):
            raise AssertionError(f'a fetch opened {file!r} for writing')
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', no_writes)
    assert (await _fetch(engine, 'cid-1'))['fields']['apikey'] == 'placeholder-a-key'


def test_a_replys_repr_names_its_members_and_never_a_value():
    from ai.modules.task.task_channel import ChannelReply

    reply = ChannelReply(body={'type': 'qdrant', 'fields': {'apikey': 'placeholder-a-key'}}, data=b'x')

    assert 'placeholder-a-key' not in repr(reply)
    assert repr(reply) == "ChannelReply(body_members=['fields', 'type'], data=bytes)"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('granted', 'served', 'withheld'),
    [
        (('read',), {'readUser', 'readPassword'}, {'user', 'password'}),
        (('write',), {'user', 'password'}, {'readUser', 'readPassword'}),
        (('read', 'write'), {'user', 'password', 'readUser', 'readPassword'}, set()),
    ],
)
async def test_a_login_connection_serves_only_the_logins_of_the_tiers_it_is_granted(
    keyring, monkeypatch, granted, served, withheld
):
    """The real postgres type: a connection granted read only is never handed its write user."""
    from ai.credentials.keyring import AccountRef

    plain = {'host': 'db.example', 'user': 'writer', 'readUser': 'reader'}
    sealed = '{"password": "placeholder-write-password", "readPassword": "placeholder-read-password"}'
    keyring.rows['row-p'] = (AccountRef('row-p', 'user', 'postgres', 'db', '', plain, granted), 'user-a', sealed)
    monkeypatch.setattr(task_credentials, 'node_credential', lambda provider, stored: SimpleNamespace(type='postgres'))

    body = await _fetch(_bound(_control('row-p', type_name='postgres')), 'cid-1', type_name='postgres')

    assert served <= set(body['fields']) and not withheld & set(body['fields'])
    assert body['fields']['host'] == 'db.example'


@pytest.mark.asyncio
async def test_a_row_holding_its_url_only_as_its_origin_serves_it_as_url(keyring):
    """A connection saved before its type had a url field keeps working: the real qdrant type reads url."""
    from ai.credentials.keyring import AccountRef

    keyring.rows['row-old'] = (
        AccountRef('row-old', 'user', 'qdrant', 'old', URL, {}, ('docs',)),
        'user-a',
        '{"apikey": "placeholder-old-key"}',
    )

    body = await _fetch(_bound(_control('row-old')), 'cid-1')

    assert body['fields'] == {'url': URL, 'apikey': 'placeholder-old-key', 'scopes': ['docs']}


# ==== The binding ================================================================================


@pytest.mark.asyncio
async def test_an_ended_or_unknown_binding_gets_nothing_and_nothing_is_read(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    engine = _bound(_control('row-a'))
    engine.end_binding('cid-1')

    for correlation_id in ('cid-1', 'cid-unknown'):
        with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
            await _fetch(engine, correlation_id)
    assert keyring.read == []


@pytest.mark.asyncio
async def test_a_binding_another_engine_holds_names_none_on_this_one(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    control = _control('row-a')
    _bound(control)

    with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
        await _fetch(_engine(control), 'cid-1')
    assert keyring.read == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('shared', 'controls'), [(True, 1), (True, 2), (False, 2)], ids=['shared', 'shared-two', 'private-two']
)
async def test_engine_level_work_is_refused_on_a_shared_engine_or_one_holding_two_controls(keyring, shared, controls):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    engine = _engine(*[_control('row-a') for _ in range(controls)], shared=shared)

    with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
        await _fetch(engine)
    assert keyring.read == []


# ==== The declaration and the row ================================================================


@pytest.mark.asyncio
async def test_a_node_not_in_the_pipeline_or_a_type_it_does_not_declare_is_refused(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    engine = _bound(_control('row-a'))

    with pytest.raises(RuntimeError, match=r'^credential\.get: not_declared: '):
        await _fetch(engine, 'cid-1', node='store_2')
    with pytest.raises(RuntimeError, match=r'^credential\.get: not_declared: '):
        await _fetch(engine, 'cid-1', type_name='openai')
    assert keyring.read == []


@pytest.mark.asyncio
@pytest.mark.parametrize(('stored', 'declared'), [({}, True), ({'webhookUrl': 'https://hooks.example/abc'}, False)])
async def test_a_real_declarations_when_decides_whether_the_node_may_fetch(keyring, monkeypatch, stored, declared):
    """tool_slack's own services.json: its slack connection applies only while no webhook URL is set."""
    monkeypatch.setattr(task_credentials, 'node_credential', _REAL_NODE_CREDENTIAL)
    keyring.add('row-s', 'user', 'user-a', 'placeholder-slack-key', provider='slack')
    control = _control('row-s', provider='rocketride.tool_slack', type_name='slack')
    control.config = [stored]
    engine = _bound(control)

    if declared:
        assert (await _fetch(engine, 'cid-1', type_name='slack'))['type'] == 'slack'
    else:
        with pytest.raises(RuntimeError, match=r'^credential\.get: not_declared: '):
            await _fetch(engine, 'cid-1', type_name='slack')
        assert keyring.read == []


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['no-connection', 'gone', 'other-type', 'bad-secret'])
async def test_a_node_with_no_usable_row_is_unavailable(keyring, how):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key', provider='openai' if how == 'other-type' else 'qdrant')
    control = _control('row-gone' if how == 'gone' else 'row-a')
    if how == 'no-connection':
        control.credentials = {}
    if how == 'bad-secret':
        ref, owner, _ = keyring.rows['row-a']
        keyring.rows['row-a'] = (ref, owner, 'not-the-sealed-form')

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(_bound(control), 'cid-1')


@pytest.mark.asyncio
async def test_a_disabled_row_is_refused(keyring):
    """A backend's get answers None for an inactive row; a row that still says it is disabled is refused too."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    ref, owner, sealed = keyring.rows['row-a']
    keyring.rows['row-a'] = (SimpleNamespace(provider='qdrant', fields=ref.fields, status='disabled'), owner, sealed)

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(_bound(_control('row-a')), 'cid-1')


@pytest.mark.asyncio
@pytest.mark.parametrize('error', ['gone', 'file'])
async def test_a_keyring_read_failure_it_expects_is_unavailable(keyring, error):
    """A row gone between the reads, or a key file the keyring cannot read: no connection, not an internal error."""
    from ai.credentials.credentials_file import AccountNotFound, CredentialsFileError

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    keyring.error = AccountNotFound('row-a') if error == 'gone' else CredentialsFileError('unreadable')

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(_bound(_control('row-a')), 'cid-1')


@pytest.mark.asyncio
async def test_an_unexpected_failure_is_a_fixed_refusal_that_quotes_nothing(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    keyring.error = ValueError('something holding placeholder-a-key')

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(_control('row-a')), 'cid-1')
    assert str(refused.value) == 'credential.get: internal: the credential could not be read'


# ==== A binding whose caller is not the control's: the ladder walked again for that caller ==============


@pytest.mark.asyncio
async def test_the_controls_own_caller_gets_the_row_its_start_chose_without_the_ladder(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.choices.clear()

    body = await _fetch(_bound(_control('row-a'), _caller('user-a')), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-a-personal-key'


@pytest.mark.asyncio
@pytest.mark.parametrize('who', ['member', 'org_admin', 'sys_admin'])
async def test_another_caller_never_gets_the_controls_personal_row(keyring, who):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    caller = _caller('user-b', org_admin=who == 'org_admin', sys_admin=who == 'sys_admin')

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(_control('row-a'), caller), 'cid-1')

    # The refusal for no connection at all: nothing says A has one
    assert str(refused.value) == NO_CONNECTION
    assert 'row-a' not in keyring.read


@pytest.mark.asyncio
@pytest.mark.parametrize('org_admin', [False, True])
async def test_another_caller_gets_a_team_row_by_their_own_ladder(keyring, org_admin):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-t', 'team', 'team-t', 'placeholder-team-t-key')

    body = await _fetch(_bound(_control('row-a'), _caller('user-b', org_admin=org_admin)), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-team-t-key'
    assert 'row-a' not in keyring.read


@pytest.mark.asyncio
async def test_a_team_row_of_a_team_the_caller_is_not_in_is_refused(keyring):
    keyring.add('row-u', 'team', 'team-u', 'placeholder-team-u-key')

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(_bound(_control('row-u'), _caller('user-b')), 'cid-1')
    assert 'row-u' not in keyring.read


@pytest.mark.asyncio
async def test_another_callers_own_choice_comes_before_the_controls_row(keyring):
    keyring.add('row-o', 'org', ORG, 'placeholder-org-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')

    body = await _fetch(_bound(_control('row-o'), _caller('user-b')), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-b-personal-key'


@pytest.mark.asyncio
async def test_the_controls_own_user_acting_in_another_org_is_refused_before_any_row_is_read(keyring):
    """The same person in another org is another caller: never handed the control's row."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(_control('row-a'), _caller('user-a', org='org-2')), 'cid-1')

    assert str(refused.value) == NO_CONNECTION
    assert keyring.read == []


@pytest.mark.asyncio
async def test_a_caller_of_another_org_is_refused_before_any_row_is_read(keyring):
    keyring.add('row-o', 'org', ORG, 'placeholder-org-key')

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(_bound(_control('row-o'), _caller('user-b', org='org-2')), 'cid-1')
    assert keyring.read == []


@pytest.mark.asyncio
async def test_two_callers_of_one_control_each_get_their_own_row(keyring):
    """A per-caller IGlobal fetches through its own caller's binding: A gets A's row, B gets B's."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    control = _control('row-a')
    engine = _engine(control)
    engine.admit_binding('cid-a', control.key, _caller('user-a'))
    engine.admit_binding('cid-b', control.key, _caller('user-b'))

    first = await _fetch(engine, 'cid-a')
    second = await _fetch(engine, 'cid-b')

    assert first['fields']['apikey'] == 'placeholder-a-personal-key'
    assert second['fields']['apikey'] == 'placeholder-b-personal-key'


@pytest.mark.asyncio
async def test_another_callers_own_row_is_recorded_on_the_control_and_the_controls_own_is_not(keyring):
    """The row a fetch chose for another caller is kept on the control, so a write of it can reach the IGlobal.

    The control's own row is in its credentials already; only the rows its other callers' fetches chose are not.
    """
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    control = _control('row-a')
    control.caller_rows = set()
    engine = _engine(control)
    engine.admit_binding('cid-a', control.key, _caller('user-a'))
    engine.admit_binding('cid-b', control.key, _caller('user-b'))

    await _fetch(engine, 'cid-a')
    assert control.caller_rows == set()

    await _fetch(engine, 'cid-b')
    assert control.caller_rows == {'row-b'}


@pytest.mark.asyncio
async def test_every_row_handed_to_an_engine_is_recorded_on_the_engine(keyring):
    """Failing first: only the control kept the rows, and it goes when its engine stops.

    An engine a stop left running still holds what it was handed, after its controls are gone: the engine keeps
    every row a fetch handed it, any caller's, so a revocation of one signals its stop again.
    """
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    control = _control('row-a')
    engine = _engine(control)
    engine.handed_rows = set()
    engine.admit_binding('cid-a', control.key, _caller('user-a'))
    engine.admit_binding('cid-b', control.key, _caller('user-b'))

    await _fetch(engine, 'cid-a')
    await _fetch(engine, 'cid-b')

    assert engine.handed_rows == {'row-a', 'row-b'}


# ==== Another caller's row is held to the checks the start made of the control's own ===================


def _real_node_control(monkeypatch, provider, type_name, stored, row_id='row-a'):
    """
    A control whose one node is a real service's, with the scopes the run's start resolved for it.

    The scopes come from the real reading a start makes (``read_scopes``), as ``resolve_credentials`` keeps them.
    """
    monkeypatch.setattr(task_credentials, 'node_credential', _REAL_NODE_CREDENTIAL)
    decl = _REAL_NODE_CREDENTIAL(provider, stored)
    control = _control(row_id, provider=provider, type_name=type_name)
    control.config = [stored]
    control.credentials['store_1'].scopes = task_credentials.read_scopes(decl, provider, stored, 'store_1')
    return control


def _login_row(keyring, row_id, owner, scopes):
    """A personal postgres row of ``owner``'s, chosen for the node, with both logins and the given scopes."""
    from ai.credentials.keyring import AccountRef

    plain = {'host': 'db.example', 'user': f'{owner}-writer', 'readUser': f'{owner}-reader'}
    sealed = f'{{"password": "placeholder-{owner}-password", "readPassword": "placeholder-{owner}-read-password"}}'
    keyring.rows[row_id] = (AccountRef(row_id, 'user', 'postgres', row_id, '', plain, tuple(scopes)), owner, sealed)
    keyring.choices[('user', owner)] = row_id


def test_a_postgres_node_for_database_hr_needs_write_and_hr():
    """The real db_postgres declaration, as the cases below rely on it: the tier and the database it opens."""
    decl = _REAL_NODE_CREDENTIAL('rocketride.db_postgres', {'database': 'hr'})

    scopes = task_credentials.read_scopes(decl, 'rocketride.db_postgres', {'database': 'hr'}, 'store_1')

    assert (scopes.names, scopes.targets, scopes.per_call) == (('write',), ('hr',), False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('allowed', 'served'),
    [
        (('write', 'sales'), False),  # another database: the node would open hr on a login that does not list it
        (('read', 'hr'), False),  # the read tier only: the node needs write
        (('write', 'hr'), True),
    ],
)
async def test_another_callers_row_must_allow_what_the_node_needs(keyring, monkeypatch, allowed, served):
    """A db_postgres node for database hr: another caller's own connection is served only if it allows write and hr."""
    control = _real_node_control(monkeypatch, 'rocketride.db_postgres', 'postgres', {'database': 'hr'})
    _login_row(keyring, 'row-a', 'user-a', ('write', 'hr'))
    _login_row(keyring, 'row-b', 'user-b', allowed)
    engine = _bound(control, _caller('user-b'))

    if served:
        body = await _fetch(engine, 'cid-1', type_name='postgres')
        assert body['fields']['user'] == 'user-b-writer'
        assert body['fields']['password'] == 'placeholder-user-b-password'
    else:
        with pytest.raises(RuntimeError) as refused:
            await _fetch(engine, 'cid-1', type_name='postgres')
        # The text of no connection at all: nothing says what the caller's row lists
        assert str(refused.value) == NO_CONNECTION
    assert 'row-a' not in keyring.read


@pytest.mark.asyncio
@pytest.mark.parametrize(('allowed', 'served'), [((), False), (('docs',), True)])
async def test_another_callers_row_for_a_per_call_node_must_list_a_target(keyring, monkeypatch, allowed, served):
    """The Qdrant store chooses its collection per call: a row listing none would refuse every call, so it is refused."""
    control = _real_node_control(monkeypatch, 'rocketride.qdrant', 'qdrant', {})
    assert control.credentials['store_1'].scopes.per_call
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key', scopes=allowed)
    engine = _bound(control, _caller('user-b'))

    if served:
        assert (await _fetch(engine, 'cid-1'))['fields']['apikey'] == 'placeholder-b-personal-key'
    else:
        with pytest.raises(RuntimeError) as refused:
            await _fetch(engine, 'cid-1')
        assert str(refused.value) == NO_CONNECTION


@pytest.mark.asyncio
async def test_the_controls_own_caller_still_gets_the_row_its_start_chose(keyring, monkeypatch):
    """The start checked the control's own row: its caller is served it as before, no ladder walked."""
    control = _real_node_control(monkeypatch, 'rocketride.db_postgres', 'postgres', {'database': 'hr'})
    _login_row(keyring, 'row-a', 'user-a', ('write', 'hr'))
    _login_row(keyring, 'row-b', 'user-b', ('write', 'hr'))
    keyring.choices.clear()

    body = await _fetch(_bound(control, _caller('user-a')), 'cid-1', type_name='postgres')

    assert body['fields']['user'] == 'user-a-writer'
    assert 'row-b' not in keyring.read


# ==== The hosted server's TLS rule for a database login ===========================================


#: Public addresses (a public resolver's), and private ones
PUBLIC_V4, PUBLIC_V6 = '8.8.8.8', '2001:4860:4860::8888'
PRIVATE_V4, PRIVATE_V4_OTHER = '10.0.0.7', '192.168.1.2'


async def _hosted_login(keyring, monkeypatch, type_name, host, stored, *, hosted=True, port=None):
    """The ``sslmode`` a ``type_name`` row on ``host`` is served, the server hosted or not."""
    from ai.credentials.keyring import AccountRef
    from ai.modules.task import task_engine

    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: hosted)
    plain = {'host': host, 'user': 'writer'}
    if port is not None:
        plain['port'] = port
    if stored is not None:
        plain['sslmode'] = stored
    sealed = '{"password": "placeholder-write-password"}'
    keyring.rows['row-p'] = (AccountRef('row-p', 'user', type_name, 'db', '', plain, ('write',)), 'user-a', sealed)
    monkeypatch.setattr(task_credentials, 'node_credential', lambda provider, stored: SimpleNamespace(type=type_name))

    body = await _fetch(_bound(_control('row-p', type_name=type_name)), 'cid-1', type_name=type_name)

    assert body['fields']['password'] == 'placeholder-write-password'
    return body['fields'].get('sslmode')


@pytest.mark.asyncio
@pytest.mark.parametrize('type_name', ['postgres', 'mysql', 'mariadb'])
@pytest.mark.parametrize('stored', ['disable', 'prefer', None])
async def test_a_login_to_a_public_name_on_the_hosted_server_is_served_verify_full(
    keyring, monkeypatch, resolver, type_name, stored
):
    """PostgreSQL and the MySQL family read one sslmode field: a host on a public address gets verify-full."""
    resolver.answers['db.example'] = [PUBLIC_V4]

    assert await _hosted_login(keyring, monkeypatch, type_name, 'db.example', stored) == 'verify-full'
    assert resolver.asked == [('db.example', None)]


@pytest.mark.asyncio
@pytest.mark.parametrize('type_name', ['postgres', 'mysql', 'mariadb'])
@pytest.mark.parametrize('stored', ['disable', None])
async def test_a_login_off_the_hosted_server_is_served_as_stored_and_nothing_is_looked_up(
    keyring, monkeypatch, resolver, type_name, stored
):
    resolver.answers['db.example'] = [PUBLIC_V4]

    assert await _hosted_login(keyring, monkeypatch, type_name, 'db.example', stored, hosted=False) == stored
    assert resolver.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize('type_name', ['postgres', 'mysql'])
@pytest.mark.parametrize(
    ('host', 'answers', 'expected'),
    [
        # A private address, as a literal or a name answering only private ones: the connection's own mode
        ('10.0.0.5', {}, 'disable'),
        ('db.internal', {'db.internal': [PRIVATE_V4, PRIVATE_V4_OTHER]}, 'disable'),
        # One public answer among private ones is enough
        ('db.example', {'db.example': [PRIVATE_V4, PUBLIC_V4]}, 'verify-full'),
        # A name that does not resolve: taken as public
        ('nowhere.invalid', {}, 'verify-full'),
        # A public IPv6 literal, bracketed as the host field writes one, or bare
        (f'[{PUBLIC_V6}]', {}, 'verify-full'),
        (PUBLIC_V6, {}, 'verify-full'),
    ],
)
async def test_the_hosted_rule_goes_by_the_hosts_addresses(
    keyring, monkeypatch, resolver, type_name, host, answers, expected
):
    resolver.answers.update(answers)

    assert await _hosted_login(keyring, monkeypatch, type_name, host, 'disable') == expected
    # A literal address is never looked up
    if not answers and host != 'nowhere.invalid':
        assert resolver.asked == []


@pytest.mark.asyncio
async def test_a_lookup_that_does_not_answer_in_time_is_taken_as_public(keyring, monkeypatch, resolver):
    monkeypatch.setattr(node_credentials, '_LOOKUP_TIMEOUT', 0.05)
    resolver.answers['slow.example'] = threading.Event()

    assert await _hosted_login(keyring, monkeypatch, 'postgres', 'slow.example', 'disable') == 'verify-full'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('answers', 'expected'),
    [
        ({'db1.internal': [PRIVATE_V4], 'db2.example': [PUBLIC_V4]}, 'verify-full'),
        ({'db1.internal': [PRIVATE_V4], 'db2.example': [PRIVATE_V4_OTHER]}, 'require'),
    ],
)
async def test_every_host_of_a_postgres_host_list_is_judged(keyring, monkeypatch, resolver, answers, expected):
    """A host list, each with its own port or the connection's: verify-full if any host is public."""
    resolver.answers.update(answers)

    mode = await _hosted_login(
        keyring, monkeypatch, 'postgres', 'db1.internal,db2.example:5433,[fd00::5]', 'require', port=5432
    )

    assert mode == expected
    assert sorted(resolver.asked) == [('db1.internal', '5432'), ('db2.example', '5433')]


@pytest.mark.asyncio
async def test_a_type_with_no_login_is_served_as_stored_on_the_hosted_server(keyring, monkeypatch):
    from ai.modules.task import task_engine

    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: True)
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')

    body = await _fetch(_bound(_control('row-a')), 'cid-1')

    assert body['fields'] == {'url': URL, 'apikey': 'placeholder-a-key', 'scopes': ['docs']}


# ==== A record of each served fetch ===============================================================


@pytest.fixture
def logged(monkeypatch):
    """Every line the handler logs."""
    lines = []
    monkeypatch.setattr(node_credentials, 'debug', lambda text: lines.append(str(text)))
    return lines


@pytest.mark.asyncio
async def test_a_served_fetch_is_logged_by_its_ids_and_never_a_value(keyring, monkeypatch, logged):
    """The control's own caller and another caller: one line each, naming who and which row, quoting no field."""
    control = _real_node_control(monkeypatch, 'rocketride.db_postgres', 'postgres', {'database': 'hr'})
    _login_row(keyring, 'row-a', 'user-a', ('write', 'read', 'hr'))
    _login_row(keyring, 'row-b', 'user-b', ('write', 'read', 'hr'))
    engine = _engine(control)
    engine.admit_binding('cid-a', control.key, _caller('user-a'))
    engine.admit_binding('cid-b', control.key, _caller('user-b'))

    await _fetch(engine, 'cid-a', type_name='postgres')
    await _fetch(engine, 'cid-b', type_name='postgres')

    assert logged == [
        'Task task-3: credential.get served: control control-1, node store_1, caller control, row row-a, type postgres',
        'Task task-3: credential.get served: control control-1, node store_1, caller user-b, row row-b, type postgres',
    ]
    text = '\n'.join(logged)
    for value in ('placeholder-', 'writer', 'reader', 'db.example', 'hr', 'read', "['"):
        assert value not in text


@pytest.mark.asyncio
async def test_a_refused_fetch_logs_no_served_line(keyring, logged):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')

    with pytest.raises(RuntimeError):
        await _fetch(_bound(_control('row-a'), _caller('user-b')), 'cid-1')
    assert not [line for line in logged if 'served' in line]


def test_the_handler_is_registered_on_the_data_channel():
    from ai.modules.task import task_channel

    assert node_credentials.COMMAND == 'credential.get'
    assert 'credential.get' in task_channel._commands


# ==== Another caller's row is recorded before it is read, for a write of it that lands meanwhile ==========


@pytest.mark.asyncio
async def test_another_callers_row_is_recorded_on_the_control_before_it_is_read(keyring, monkeypatch):
    """A write of the row that lands while it is read still finds the control: it is recorded before the read."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    control = _control('row-a')
    control.caller_rows = set()
    engine = _engine(control)
    engine.admit_binding('cid-b', control.key, _caller('user-b'))
    seen = []
    read = node_credentials._read_row

    def reading(*args, **kwargs):
        seen.append(set(control.caller_rows))
        return read(*args, **kwargs)

    monkeypatch.setattr(node_credentials, '_read_row', reading)
    await _fetch(engine, 'cid-b')

    assert seen == [{'row-b'}]


@pytest.mark.asyncio
async def test_the_row_is_recorded_on_the_engine_before_it_is_read(keyring, monkeypatch):
    """Failing first: the engine kept the row after its secret was read, so a revocation landing meanwhile missed it."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    control = _control('row-a')
    engine = _engine(control)
    engine.admit_binding('cid-a', control.key, _caller('user-a'))
    seen = []
    read = node_credentials._read_row

    def reading(*args, **kwargs):
        seen.append(set(engine.handed_rows))
        return read(*args, **kwargs)

    monkeypatch.setattr(node_credentials, '_read_row', reading)
    await _fetch(engine, 'cid-a')

    assert seen == [{'row-a'}]


# ==== An engine whose component ids are not the control's: the node is named through the stack index ====


def _shaped(ids, rows, *, caller_id='user-a'):
    """A control whose pipeline is a source then one store per row: ``ids`` in stack order, ``rows`` by store id."""
    from ai.modules.task.engine_key import IndexMap

    control = _control('', caller_id=caller_id)
    control.pipeline = {
        'schema': 2,
        'components': [{'id': ids[0], 'provider': 'rocketride.webhook'}]
        + [{'id': node_id, 'provider': 'store_qdrant'} for node_id in ids[1:]],
    }
    control.config = [{} for _ in ids]
    control.index_map = IndexMap(list(ids), len(ids), engine_indexes=True)
    control.credentials = {
        node_id: SimpleNamespace(
            account=SimpleNamespace(row_id=row_id, provider='qdrant'), scopes=task_credentials.NodeScopes()
        )
        for node_id, row_id in rows.items()
    }
    control.draining = []
    return control


def _shared(engine_ids, *controls):
    """A shared engine built with ``engine_ids`` (its first starter's, in stack order), one binding per control."""
    from ai.modules.task.engine_key import IndexMap

    engine = _engine(*controls, shared=True)
    engine._index_cache = IndexMap(list(engine_ids), len(engine_ids), engine_indexes=True)
    for number, control in enumerate(controls, start=1):
        engine.admit_binding(f'cid-{number}', control.key, None)
    return engine


@pytest.mark.asyncio
async def test_a_holder_whose_ids_differ_from_the_engines_gets_its_own_connection(keyring):
    """The node asks by the engine's id; the control that wrote other ids for the same shape is served its own row."""
    keyring.add('row-first', 'user', 'user-a', 'placeholder-first-key')
    keyring.add('row-second', 'user', 'user-b', 'placeholder-second-key')
    first = _shaped(['hook_e', 'store_e'], {'store_e': 'row-first'})
    second = _shaped(['hook_2', 'store_2'], {'store_2': 'row-second'}, caller_id='user-b')
    engine = _shared(['hook_e', 'store_e'], first, second)

    assert (await _fetch(engine, 'cid-2', node='store_e'))['fields']['apikey'] == 'placeholder-second-key'
    # The first starter, whose ids are the engine's, is still served its own row
    assert (await _fetch(engine, 'cid-1', node='store_e'))['fields']['apikey'] == 'placeholder-first-key'


@pytest.mark.asyncio
async def test_ids_swapped_between_two_holders_each_name_their_own_controls_row(keyring):
    """Two stores whose ids one control wrote the other way round: each stack position gets that control's row for it."""
    for row_id in ('row-first-1', 'row-first-2', 'row-second-1', 'row-second-2'):
        keyring.add(row_id, 'user', 'user-a', f'placeholder-{row_id}-key')
    first = _shaped(['hook', 'store_1', 'store_2'], {'store_1': 'row-first-1', 'store_2': 'row-first-2'})
    # The second control calls the store at stack index 1 'store_2', and the one at index 2 'store_1'
    second = _shaped(['hook', 'store_2', 'store_1'], {'store_2': 'row-second-1', 'store_1': 'row-second-2'})
    engine = _shared(['hook', 'store_1', 'store_2'], first, second)

    served = {
        (cid, node): (await _fetch(engine, cid, node=node))['fields']['apikey']
        for cid in ('cid-1', 'cid-2')
        for node in ('store_1', 'store_2')
    }

    assert served == {
        ('cid-1', 'store_1'): 'placeholder-row-first-1-key',
        ('cid-1', 'store_2'): 'placeholder-row-first-2-key',
        ('cid-2', 'store_1'): 'placeholder-row-second-1-key',
        ('cid-2', 'store_2'): 'placeholder-row-second-2-key',
    }


@pytest.mark.asyncio
async def test_another_callers_ladder_is_walked_for_the_controls_own_node_id(keyring):
    """A choice is stored by the id the control's pipeline wrote, so that is the id the ladder is asked for."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-t', 'team', 'team-t', 'placeholder-team-t-key')
    control = _shaped(['hook_1', 'store_1'], {'store_1': 'row-a'})
    engine = _shared(['hook_e', 'store_e'], control)
    engine.admit_binding('cid-b', control.key, _caller('user-b'))

    body = await _fetch(engine, 'cid-b', node='store_e')

    assert body['fields']['apikey'] == 'placeholder-team-t-key'
    assert 'row-a' not in keyring.read


@pytest.mark.asyncio
async def test_a_request_still_open_on_an_engine_the_control_moved_off_is_named_by_the_pipeline_it_opened_under(
    keyring,
):
    """The control's new pipeline put another component at the store's stack index: the old engine still gets the store's row."""
    from ai.modules.task.engine_key import IndexMap
    from ai.modules.task.task_control import Drain

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    control = _shaped(['hook_1', 'store_0', 'store_1'], {'store_1': 'row-a'})
    engine = _shared(['hook_e', 'store_e'], control)
    # The pipeline the open request began under: the store was at stack index 1
    control.draining = [Drain(engine=engine, global_key='gk-old', index_map=IndexMap(['hook_1', 'store_1'], 2, True))]

    assert (await _fetch(engine, 'cid-1', node='store_e'))['fields']['apikey'] == 'placeholder-a-key'


@pytest.mark.asyncio
async def test_a_stack_index_the_control_has_no_component_at_is_refused(keyring):
    """The engine's id is never looked up in the control's pipeline, where it may name a different component."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    # The control's pipeline stops short of the engine's second store, and calls its own first store by that id
    control = _shaped(['hook_1', 'store_e2'], {'store_e2': 'row-a'})
    engine = _shared(['hook_e', 'store_e1', 'store_e2'], control)

    with pytest.raises(RuntimeError, match=r'^credential\.get: not_declared: '):
        await _fetch(engine, 'cid-1', node='store_e2')
    assert keyring.read == []


@pytest.mark.asyncio
async def test_a_mid_run_credential_refusal_reports_to_status_and_output_without_leaking_on_shared(
    keyring, monkeypatch
):
    """A disabled-connection refusal records on private status + output, and on shared only to the owning trace."""
    from rocketride import EVENT_TYPE

    # Private engine: disabled connection populates _status.errors and forwards console output
    control = _control('row-a')
    engine = _bound(control, _caller('user-a'))
    engine._status = SimpleNamespace(errors=[])
    engine._status_updated = False
    engine._holds = {control.key: True}
    engine._runs_here = lambda key: key == control.key
    forwarded = []

    async def capture_forward(ev_type, msg):
        forwarded.append((ev_type, msg))

    engine._forward_task_event = capture_forward
    engine.build_event = lambda name, body=None, **kw: {'event': name, 'body': body or {}}

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(engine, 'cid-1')

    assert engine._status_updated is True
    assert len(engine._status.errors) == 1
    assert 'store_1' in engine._status.errors[0]
    assert 'unavailable' in engine._status.errors[0]
    assert len(forwarded) == 1
    assert forwarded[0][0] == EVENT_TYPE.OUTPUT
    assert 'store_1' in forwarded[0][1]['body']['output']
    assert 'unavailable' in forwarded[0][1]['body']['output']

    # Shared engine: never writes _status.errors; emits output only for a live trace owned by the control
    forwarded.clear()
    shared_engine = _bound(control, _caller('user-a'))
    shared_engine.shared = True
    shared_engine._status = SimpleNamespace(errors=[])
    shared_engine._status_updated = False
    shared_engine._holds = {control.key: True}
    shared_engine._runs_here = lambda key: key == control.key
    shared_engine._forward_task_event = capture_forward
    shared_engine.build_event = lambda name, body=None, **kw: {'event': name, 'body': body or {}}
    shared_engine.trace_ref = lambda tid: f'1.1.{tid}'
    trace_map = {
        '1.1.7': SimpleNamespace(control_key=control.key, late=False),
        '1.1.8': SimpleNamespace(control_key=control.key, late=True),
        '1.1.9': SimpleNamespace(control_key='other-control', late=False),
    }
    shared_engine._server.trace_owners = SimpleNamespace(owner=trace_map.get)

    # Without a bound trace_id: nothing emitted, status.errors untouched
    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(shared_engine, 'cid-1')
    assert shared_engine._status.errors == []
    assert shared_engine._status_updated is False
    assert forwarded == []

    # Late or foreign-owned trace: nothing emitted on shared engine
    for tid in (8, 9):
        shared_engine._bindings['cid-1'] = shared_engine._bindings['cid-1']._replace(trace_id=tid)
        with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
            await _fetch(shared_engine, 'cid-1')
    assert forwarded == []

    # Live trace owned by the control: emitted with traceId, status.errors & _status_updated untouched
    shared_engine._bindings['cid-1'] = shared_engine._bindings['cid-1']._replace(trace_id=7)
    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(shared_engine, 'cid-1')
    assert shared_engine._status.errors == []
    assert shared_engine._status_updated is False
    assert len(forwarded) == 1
    assert forwarded[0][1]['body']['traceId'] == '1.1.7'
    assert 'store_1' in forwarded[0][1]['body']['output']

    # Step 4b no_binding (binding ended mid-read): never writes _status.errors or emits output
    forwarded.clear()
    keyring.add('row-live', 'user', 'user-a', 'placeholder-live-key')
    ending_control = _control('row-live')
    ending_engine = _bound(ending_control, _caller('user-a'))
    ending_engine._status = SimpleNamespace(errors=[])
    ending_engine._status_updated = False
    ending_engine._holds = {ending_control.key: True}
    ending_engine._runs_here = lambda key: key == ending_control.key
    ending_engine._forward_task_event = capture_forward
    ending_engine.build_event = lambda name, body=None, **kw: {'event': name, 'body': body or {}}
    real_read = node_credentials._read_row

    def end_during_read(*args, **kwargs):
        ending_engine._bindings.pop('cid-1', None)
        return real_read(*args, **kwargs)

    monkeypatch.setattr(node_credentials, '_read_row', end_during_read)
    with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
        await _fetch(ending_engine, 'cid-1')
    assert ending_engine._status.errors == []
    assert ending_engine._status_updated is False
    assert forwarded == []
