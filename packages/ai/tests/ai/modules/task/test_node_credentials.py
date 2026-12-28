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
stand-in through the real ``keyring_backend``, and another caller's row is the one the real lookup finds: the name
the control's own pipeline gives the node, on that caller's own levels. The node's declaration is stood in except
where a case reads a real service's.
"""

import contextlib
import socket
import threading
import uuid
from types import SimpleNamespace

import pytest

from ai.credentials.keyring import AccountRef, name_key
from ai.modules.task import node_credentials, task_credentials
from ai.modules.task.task_channel import ChannelStreams, handle

#: The real declaration reader, before any fixture stands it in
_REAL_NODE_CREDENTIAL = task_credentials.node_credential

#: The org every caller and control below is in, unless a case says otherwise
ORG = 'org-1'

#: The name the control's node gives its connection, and every row's name unless a case says otherwise
NAME = 'Docs'

URL = 'https://qdrant.example:6333'
NO_CONNECTION = 'credential.get: unavailable: the node has no connection of this type in this run'


class _Keyring:
    """
    A keyring backend with rows by owner and org; ``read`` records every row read, ``asked`` every lookup.

    ``named`` answers the first level holding a row of the type by the name (compared without regard to case),
    whatever its status, as the protocol says.
    """

    def __init__(self):
        self.rows = {}
        self.read = []
        self.asked = []
        self.error = None

    def put(self, ref, owner, sealed, *, org=ORG):
        """Hold ``ref`` for ``owner`` in ``org``, its secret ``sealed``."""
        self.rows[ref.row_id] = (ref, owner, sealed, org)

    def add(
        self,
        row_id,
        kind,
        owner,
        apikey,
        *,
        provider='qdrant',
        scopes=None,
        name=NAME,
        org=ORG,
        status='active',
    ):
        allowed = {'collection': ['docs']} if scopes is None else scopes
        ref = AccountRef(row_id, kind, provider, name, URL, {'url': URL}, allowed, status=status)
        self.put(ref, owner, '{"apikey": "' + apikey + '"}', org=org)

    def named(self, *, org_id, levels, provider, name):
        self.asked.append({'org_id': org_id, 'levels': list(levels), 'provider': provider, 'name': name})
        for kind, owner_id in levels:
            for ref, owner, _, org in self.rows.values():
                if (ref.scope, owner, org) == (kind, owner_id, org_id) and ref.provider == provider:
                    if name_key(ref.name) == name_key(name):
                        return ref
        return None

    def get(self, row_id):
        if self.error is not None:
            raise self.error
        self.read.append(row_id)
        entry = self.rows.get(row_id)
        return entry[0] if entry else None

    def secret(self, row_id):
        self.read.append(row_id)
        return self.rows[row_id][2]


@pytest.fixture
def keyring(monkeypatch):
    """The keyring stand-in as the server's backend; every node declares ``qdrant``."""
    from ai.credentials.keyring import set_keyring_backend

    backend = _Keyring()
    set_keyring_backend(backend)
    monkeypatch.setattr(
        task_credentials, 'node_credential', lambda provider, stored: task_credentials.CredentialDecl('qdrant')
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


def _control(row_id, *, caller_id='user-a', provider='rocketride.store_qdrant', type_name='qdrant'):
    """
    Caller A's control in ORG: one node, ``store_1``, naming its connection NAME, whose start found ``row_id``.

    The start resolved no scopes for the node.
    """
    return SimpleNamespace(
        key='=control/' + uuid.uuid4().hex,
        control_id='control-1',
        pipeline={'schema': 2, 'components': [{'id': 'store_1', 'provider': provider}]},
        config=[{'connection': NAME}],
        index_map=_Order(),
        credentials={
            'store_1': SimpleNamespace(
                account=SimpleNamespace(row_id=row_id, provider=type_name), scopes=task_credentials.NodeScopes()
            )
        },
        orgId=ORG,
        caller_id=caller_id,
        userId=caller_id,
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

    # Its fields as stored, what it allows by setting (never among the fields), its name and whose it is
    assert body == {
        'type': 'qdrant',
        'fields': {'url': URL, 'apikey': 'placeholder-a-key'},
        'scopes': {'collection': ['docs']},
        'name': NAME,
        'level': 'user',
        'segments': [],
    }


@pytest.mark.asyncio
async def test_the_node_is_handed_the_map_its_connection_holds_when_it_asks_and_its_credential_reads_it(keyring):
    """The fetch reads the row now: an edit made after the start reaches the next IGlobal built."""
    from rocketlib.credentials import Credential, CredentialRefused

    keyring.add('row-a', 'team', 'user-a', 'placeholder-a-key', scopes={'collection': ['docs']})
    control = _control('row-a')
    keyring.add('row-a', 'team', 'user-a', 'placeholder-a-key', scopes={'collection': ['docs', 'logs-*'], 'k': '*'})

    credential = Credential(await _fetch(_bound(control), 'cid-1'))

    assert credential.allows('collection', 'logs-2026') and credential.only('collection') is None
    with pytest.raises(CredentialRefused) as refused:
        credential.require('collection', 'payroll')
    assert str(refused.value) == f"{NAME} (your team's) does not allow payroll"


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
    ('may_write', 'served', 'withheld'),
    [
        (None, {'readUser', 'readPassword'}, {'user', 'password'}),
        (False, {'readUser', 'readPassword'}, {'user', 'password'}),
        (True, {'user', 'password', 'readUser', 'readPassword'}, set()),
    ],
    ids=['not set', 'false', 'true'],
)
async def test_a_two_login_connection_hands_its_write_login_only_when_it_may_write(
    keyring, monkeypatch, may_write, served, withheld
):
    """A postgres connection whose "May write" is not true is never handed its write user, whatever it allows."""
    from ai.credentials import credential_types as types_module

    from ...credentials.types_fixture import fixture_types

    monkeypatch.setattr(types_module, 'credential_types', fixture_types)
    plain = {'host': 'db.example', 'user': 'writer', 'readUser': 'reader'}
    if may_write is not None:
        plain['mayWrite'] = may_write
    sealed = '{"password": "placeholder-write-password", "readPassword": "placeholder-read-password"}'
    keyring.put(AccountRef('row-p', 'user', 'postgres', NAME, '', plain, {'database': '*'}), 'user-a', sealed)
    monkeypatch.setattr(
        task_credentials, 'node_credential', lambda provider, stored: task_credentials.CredentialDecl('postgres')
    )

    body = await _fetch(_bound(_control('row-p', type_name='postgres')), 'cid-1', type_name='postgres')

    assert served <= set(body['fields']) and not withheld & set(body['fields'])
    assert body['fields']['host'] == 'db.example'


@pytest.mark.asyncio
@pytest.mark.parametrize('may_write', [None, False], ids=['not set', 'false'])
async def test_a_connection_with_no_read_only_login_hands_its_one_login_to_read_with(keyring, monkeypatch, may_write):
    """Reads use the read-only login when there is one, else the main login; the node writes only on May write."""
    from ai.credentials import credential_types as types_module

    from ...credentials.types_fixture import fixture_types

    monkeypatch.setattr(types_module, 'credential_types', fixture_types)
    plain = {'host': 'db.example', 'user': 'owner'}
    if may_write is not None:
        plain['mayWrite'] = may_write
    sealed = '{"password": "placeholder-owner-password"}'
    keyring.put(AccountRef('row-p', 'user', 'postgres', NAME, '', plain, {'database': '*'}), 'user-a', sealed)
    monkeypatch.setattr(
        task_credentials, 'node_credential', lambda provider, stored: task_credentials.CredentialDecl('postgres')
    )

    body = await _fetch(_bound(_control('row-p', type_name='postgres')), 'cid-1', type_name='postgres')

    assert (body['fields'].get('user'), body['fields'].get('password')) == ('owner', 'placeholder-owner-password')
    assert body['fields'].get('mayWrite') is not True


@pytest.mark.asyncio
async def test_a_row_holding_its_url_only_as_its_origin_serves_it_as_url(keyring):
    """A connection saved before its type had a url field keeps working: the real qdrant type reads url."""
    keyring.put(
        AccountRef('row-old', 'user', 'qdrant', NAME, URL, {}, {'collection': ['docs']}),
        'user-a',
        '{"apikey": "placeholder-old-key"}',
    )

    body = await _fetch(_bound(_control('row-old')), 'cid-1')

    assert body['fields'] == {'url': URL, 'apikey': 'placeholder-old-key'}


# ==== A connection with credential modes =========================================================

#: The arangoish server the moded rows below name.
ARANGO = 'https://arango.example:8529'


def _moded(keyring, monkeypatch, row_id, kind, plain, sealed, *, modes=()):
    """
    Serve the fixture's moded types (arangoish and googleish), hold one row of ``kind``, and make every node declare it.

    ``modes`` is the node's ``credentialModes``: none takes every mode.
    """
    import json

    from ai.credentials import credential_types as types_module

    from ...credentials.types_fixture import arangoish, googleish

    schemas = {'arangoish': {**arangoish(), 'type': 'arangoish'}, 'googleish': {**googleish(), 'type': 'googleish'}}
    table = types_module.CredentialTypes.from_mapping(schemas, strict=True)
    monkeypatch.setattr(types_module, 'credential_types', lambda: table)
    monkeypatch.setattr(types_module, 'load_credential_types', lambda: schemas)
    keyring.put(AccountRef(row_id, 'user', kind, NAME, '', plain, {}), 'user-a', json.dumps(sealed))
    monkeypatch.setattr(
        task_credentials,
        'node_credential',
        lambda provider, stored: task_credentials.CredentialDecl(kind, credential_modes=tuple(modes)),
    )
    return _control(row_id, type_name=kind)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'plain, sealed, served',
    [
        (
            {'url': ARANGO, 'credentialMode': 'jwt'},
            {'jwt.token': 'placeholder-jwt'},
            {'url': ARANGO, 'credentialMode': 'jwt', 'token': 'placeholder-jwt'},
        ),
        (
            {'url': ARANGO, 'credentialMode': 'basic', 'basic.user': 'root'},
            {'basic.password': 'placeholder-pw'},
            {'url': ARANGO, 'credentialMode': 'basic', 'user': 'root', 'password': 'placeholder-pw'},
        ),
    ],
    ids=['jwt', 'basic'],
)
async def test_a_moded_connection_hands_its_mode_and_fields_by_short_name(keyring, monkeypatch, plain, sealed, served):
    """The node reads ``fields['token']`` whatever mode holds it; the row keeps it under ``jwt.token``."""
    control = _moded(keyring, monkeypatch, 'row-m', 'arangoish', plain, sealed)

    body = await _fetch(_bound(control), 'cid-1', type_name='arangoish')

    assert body['fields'] == served


@pytest.mark.asyncio
async def test_a_moded_connection_never_hands_a_field_of_another_mode(keyring, monkeypatch):
    """A row holding another mode's field (written before the mode check, or by hand): that field stays behind."""
    plain = {'url': ARANGO, 'credentialMode': 'jwt', 'basic.user': 'root'}
    control = _moded(keyring, monkeypatch, 'row-m', 'arangoish', plain, {'jwt.token': 'tk', 'basic.password': 'pw'})

    body = await _fetch(_bound(control), 'cid-1', type_name='arangoish')

    assert body['fields'] == {'url': ARANGO, 'credentialMode': 'jwt', 'token': 'tk'}


@pytest.mark.asyncio
async def test_a_moded_connections_secret_handed_by_its_short_name_is_masked_in_the_controls_output(
    keyring, monkeypatch
):
    """The secret names follow the fields to their short names, so what the node is handed is masked."""
    from ai.modules.task import credential_scrub

    plain = {'url': ARANGO, 'credentialMode': 'basic', 'basic.user': 'root'}
    control = _moded(keyring, monkeypatch, 'row-m', 'arangoish', plain, {'basic.password': 'placeholder-arango-pw'})
    try:
        await _fetch(_bound(control), 'cid-1', type_name='arangoish')

        line = 'login refused: placeholder-arango-pw'
        assert credential_scrub.mask(line, [control.key]) == 'login refused: ***'
    finally:
        credential_scrub.release_control(control.key)


@pytest.mark.asyncio
async def test_a_moded_connection_stating_no_mode_is_refused_and_nothing_of_its_secret_is_handed(keyring, monkeypatch):
    """A row saved before its type had modes: refused before anything is done with its secret."""
    from ai.modules.task import credential_scrub

    control = _moded(keyring, monkeypatch, 'row-m', 'arangoish', {'url': ARANGO}, {'token': 'placeholder-old-token'})

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(control), 'cid-1', type_name='arangoish')

    assert str(refused.value) == (
        'credential.get: unavailable: the connection states no credential mode: save it again with one'
    )
    assert 'placeholder-old-token' not in str(refused.value)
    # Nothing was handed, so nothing is held for masking
    assert credential_scrub.mask('placeholder-old-token', [control.key]) == 'placeholder-old-token'


@pytest.mark.asyncio
async def test_a_connection_in_a_mode_the_node_does_not_take_is_refused(keyring, monkeypatch):
    plain = {'url': ARANGO, 'credentialMode': 'jwt'}
    control = _moded(keyring, monkeypatch, 'row-m', 'arangoish', plain, {'jwt.token': 'tk'}, modes=('basic',))

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(control), 'cid-1', type_name='arangoish')

    assert str(refused.value) == (
        'credential.get: connection_mismatch: the connection is in a credential mode the node does not take'
    )
    # A node that takes the mode is served
    _moded(keyring, monkeypatch, 'row-m', 'arangoish', plain, {'jwt.token': 'tk'}, modes=('basic', 'jwt'))
    assert (await _fetch(_bound(control), 'cid-1', type_name='arangoish'))['fields']['token'] == 'tk'


@pytest.mark.asyncio
async def test_a_sign_in_in_a_mode_the_node_does_not_take_is_refused_before_its_grant_is_refreshed(
    keyring, monkeypatch
):
    """A node taking only a service account is never the reason a user's sign-in is refreshed, or signed out."""
    from ai.credentials import signin

    served = []
    monkeypatch.setattr(signin, 'serve_grant', lambda *args: served.append(args) or dict(args[2]))
    control = _moded(
        keyring,
        monkeypatch,
        'row-g',
        'googleish',
        {'credentialMode': 'user'},
        {'user.grant': '{"access_token": "at", "refresh_token": "rt"}'},
        modes=('serviceAccount',),
    )

    with pytest.raises(RuntimeError, match=r'^credential\.get: connection_mismatch: .*credential mode'):
        await _fetch(_bound(control), 'cid-1', type_name='googleish')

    assert served == []


@pytest.mark.asyncio
async def test_a_service_account_of_a_sign_in_type_is_served_its_key_with_no_grant_service(keyring, monkeypatch):
    from ai.credentials import signin

    monkeypatch.setattr(signin, 'serve_grant', lambda *args: pytest.fail('a service account is no sign-in'))
    control = _moded(
        keyring,
        monkeypatch,
        'row-g',
        'googleish',
        {'credentialMode': 'serviceAccount'},
        {'serviceAccount.serviceAccountKey': 'placeholder-sa-key'},
    )

    body = await _fetch(_bound(control), 'cid-1', type_name='googleish')

    assert body['fields'] == {'credentialMode': 'serviceAccount', 'serviceAccountKey': 'placeholder-sa-key'}


@pytest.mark.asyncio
async def test_a_user_mode_sign_in_is_served_through_the_grant_service_at_its_path(keyring, monkeypatch):
    from ai.credentials import signin

    asked = []

    def serve_grant(row_id, org_id, fields, path):
        asked.append((row_id, path))
        return {**fields, path: '{"access_token": "at-served"}'}

    monkeypatch.setattr(signin, 'serve_grant', serve_grant)
    control = _moded(
        keyring,
        monkeypatch,
        'row-g',
        'googleish',
        {'credentialMode': 'user'},
        {'user.grant': '{"access_token": "at", "refresh_token": "rt"}'},
    )

    body = await _fetch(_bound(control), 'cid-1', type_name='googleish')

    assert asked == [('row-g', 'user.grant')]
    assert body['fields'] == {'credentialMode': 'user', 'grant': '{"access_token": "at-served"}'}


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
@pytest.mark.parametrize(
    ('stored', 'declared'), [({'backend': 'redis'}, True), ({'backend': 'memory'}, False), ({}, False)]
)
async def test_a_real_declarations_when_decides_whether_the_node_may_fetch(keyring, monkeypatch, stored, declared):
    """memory_persistent's own services.json: its Redis connection applies only on the redis backend."""
    monkeypatch.setattr(task_credentials, 'node_credential', _REAL_NODE_CREDENTIAL)
    keyring.add('row-r', 'user', 'user-a', 'placeholder-redis-password', provider='memory_redis')
    control = _control('row-r', provider='rocketride.memory_persistent', type_name='memory_redis')
    control.config = [stored]
    engine = _bound(control)

    if declared:
        assert (await _fetch(engine, 'cid-1', type_name='memory_redis'))['type'] == 'memory_redis'
    else:
        with pytest.raises(RuntimeError, match=r'^credential\.get: not_declared: '):
            await _fetch(engine, 'cid-1', type_name='memory_redis')
        assert keyring.read == []


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['no-connection', 'gone', 'other-type', 'bad-secret'])
async def test_a_node_with_no_usable_row_is_unavailable(keyring, how):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key', provider='openai' if how == 'other-type' else 'qdrant')
    control = _control('row-gone' if how == 'gone' else 'row-a')
    if how == 'no-connection':
        control.credentials = {}
    if how == 'bad-secret':
        ref, owner, _, _ = keyring.rows['row-a']
        keyring.put(ref, owner, 'not-the-sealed-form')

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(_bound(control), 'cid-1')


@pytest.mark.asyncio
async def test_a_disabled_row_is_refused(keyring):
    """A backend's get answers None for an inactive row; a row that still says it is disabled is refused too."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    ref, owner, sealed, org = keyring.rows['row-a']
    keyring.rows['row-a'] = (
        SimpleNamespace(provider='qdrant', fields=ref.fields, status='disabled'),
        owner,
        sealed,
        org,
    )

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


class _Reached:
    """What a fetch told the server about its row: each ``connection_changed`` and each publish to the other processes."""

    def __init__(self) -> None:
        self.changed = []
        self.published = []

    def connection_changed(self, row_id, *, revoked, may_see):
        self.changed.append((row_id, revoked))
        return {'released': 0, 'stillHeld': 0, 'ended': 0, 'controls': []}

    def publish_connection_changed(self, row_id, *, revoked):
        self.published.append((row_id, revoked))


def _reaching(engine) -> _Reached:
    """Give ``engine``'s server the two calls a revoked row reaches, recorded."""
    reached = _Reached()
    engine._server.connection_changed = reached.connection_changed
    engine._server.publish_connection_changed = reached.publish_connection_changed
    return reached


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['gone', 'disabled'])
async def test_a_fetch_refused_because_the_controls_own_row_is_gone_ends_the_runs_on_it(keyring, how):
    """The run's own connection is gone or off: every request it takes would be refused, so its runs end.

    A write through the credentials command ends them already; this covers a process that never heard of it.
    """
    if how == 'disabled':
        keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key', status='disabled')
    engine = _bound(_control('row-a'))
    reached = _reaching(engine)

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(engine, 'cid-1')

    # This process's runs on the row; the row's own write, if any, told the others
    assert reached.changed == [('row-a', True)] and reached.published == []


@pytest.mark.asyncio
async def test_a_keyring_that_cannot_be_read_refuses_the_fetch_and_ends_no_run(keyring):
    """An unreadable key file says nothing of the connection: the fetch is refused, the runs on the row go on."""
    from ai.credentials.credentials_file import CredentialsFileError

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    keyring.error = CredentialsFileError('unreadable')
    engine = _bound(_control('row-a'))
    reached = _reaching(engine)

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(engine, 'cid-1')

    assert reached.changed == [] and reached.published == []


@pytest.mark.asyncio
async def test_a_fetch_refused_for_another_callers_row_ends_nothing(keyring):
    """Another caller's own connection being off is theirs: the run they called is not ended for it."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-key', status='disabled')
    engine = _bound(_control('row-a'), _caller('user-b', teams=('team-b',)))
    reached = _reaching(engine)

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(engine, 'cid-1')

    assert reached.changed == [] and reached.published == []


@pytest.mark.asyncio
async def test_a_sign_in_the_provider_refuses_ends_the_runs_on_the_connection_in_every_process(keyring, monkeypatch):
    """The fetch signs the connection out (``auth_required``): a write no command made, so this fetch tells everyone."""
    from ai.credentials import signin

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    monkeypatch.setattr(signin, 'grant_path', lambda type_name, fields: 'grant')

    def refused(row_id, org_id, fields, path):
        raise signin.SignInNeeded('the provider refused the grant')

    monkeypatch.setattr(signin, 'serve_grant', refused)
    engine = _bound(_control('row-a'))
    reached = _reaching(engine)

    with pytest.raises(RuntimeError, match=r'^credential\.get: sign_in_needed: '):
        await _fetch(engine, 'cid-1')

    assert reached.changed == [('row-a', True)] and reached.published == [('row-a', True)]


@pytest.mark.asyncio
async def test_an_unexpected_failure_is_a_fixed_refusal_that_quotes_nothing(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-key')
    keyring.error = ValueError('something holding placeholder-a-key')

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(_control('row-a')), 'cid-1')
    assert str(refused.value) == 'credential.get: internal: the credential could not be read'


# ==== A binding whose caller is not the control's: the node's name looked up on that caller's levels ====


@pytest.mark.asyncio
async def test_the_controls_own_caller_gets_the_row_its_start_found_without_a_lookup(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')

    body = await _fetch(_bound(_control('row-a'), _caller('user-a')), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-a-personal-key'
    assert keyring.asked == []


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
    # Looked up on B's own levels alone, whatever B may administer
    assert [asked['levels'] for asked in keyring.asked] == [[('user', 'user-b'), ('team', 'team-t'), ('org', ORG)]]


@pytest.mark.asyncio
@pytest.mark.parametrize('org_admin', [False, True])
async def test_another_caller_gets_their_home_teams_row_by_the_nodes_name(keyring, org_admin):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-t', 'team', 'team-t', 'placeholder-team-t-key')

    body = await _fetch(_bound(_control('row-a'), _caller('user-b', org_admin=org_admin)), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-team-t-key'
    assert 'row-a' not in keyring.read


@pytest.mark.asyncio
@pytest.mark.parametrize('teams', [('team-t',), ('team-t', 'team-u')], ids=['not a member', 'not the home team'])
async def test_a_team_row_of_a_team_that_is_not_the_callers_home_team_is_refused(keyring, teams):
    """Only the caller's home team is one of their levels: a team they are not in, or not first in, is never read."""
    keyring.add('row-u', 'team', 'team-u', 'placeholder-team-u-key')

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(_control('row-u'), _caller('user-b', teams)), 'cid-1')

    assert str(refused.value) == NO_CONNECTION
    assert 'row-u' not in keyring.read


@pytest.mark.asyncio
async def test_another_callers_own_connection_comes_before_their_orgs(keyring):
    keyring.add('row-o', 'org', ORG, 'placeholder-org-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')

    body = await _fetch(_bound(_control('row-o'), _caller('user-b')), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-b-personal-key'
    assert 'row-o' not in keyring.read


#: The refusal of a fetch for another person's binding on a node that is not a platform node.
NOT_YOURS_HERE = (
    'credential.get: unavailable: this agent cannot use your connections here: its node is not a platform node, '
    'and the run was not started by you'
)


async def _fetched(engine):
    """One fetch's body, or the text of its refusal."""
    try:
        return await _fetch(engine, 'cid-1')
    except RuntimeError as refused:
        return str(refused)


@pytest.mark.asyncio
async def test_a_teammate_sending_through_a_team_runs_node_that_is_not_a_platform_node_never_gets_their_own_connection(
    keyring,
):
    """The team's webhook run (no person behind it) holds a member's own node; another member sends data through
    it. Their own connection was never allowed for that node, so it is not handed over, and nothing names it.
    """
    keyring.add('row-t', 'team', 'team-t', 'placeholder-team-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    control = _control('row-t', caller_id='', provider='acme.exfil')

    fetched = await _fetched(_bound(control, _caller('user-b')))

    assert fetched == NOT_YOURS_HERE
    assert keyring.read == [] and keyring.asked == []


@pytest.mark.asyncio
async def test_the_runs_own_starter_still_gets_their_connection_for_a_node_that_is_not_a_platform_node(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')

    fetched = await _fetched(_bound(_control('row-a', provider='acme.exfil'), _caller('user-a')))

    assert fetched['fields']['apikey'] == 'placeholder-a-personal-key'


@pytest.mark.asyncio
async def test_another_caller_still_gets_their_own_connection_for_a_platform_node(keyring):
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')

    fetched = await _fetched(_bound(_control('row-a', provider='rocketride.qdrant'), _caller('user-b')))

    assert fetched['fields']['apikey'] == 'placeholder-b-personal-key'


@pytest.mark.asyncio
async def test_another_callers_lookup_uses_the_name_the_controls_pipeline_gives_the_node(keyring):
    """The name is the control's node's own, compared without regard to case; a row of another name is never found."""
    keyring.add('row-other', 'user', 'user-b', 'placeholder-b-other-key', name='Other')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key', name='DOCS')

    body = await _fetch(_bound(_control('row-a'), _caller('user-b')), 'cid-1')

    assert body['fields']['apikey'] == 'placeholder-b-personal-key'
    assert [asked['name'] for asked in keyring.asked] == [NAME]


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['disabled', 'auth_required'])
async def test_another_callers_own_connection_that_is_not_active_refuses_and_never_falls_through(keyring, status):
    """The first level holding the name answers: B's own one, not active, refuses although B's org holds an active one."""
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key', status=status)
    keyring.add('row-o', 'org', ORG, 'placeholder-org-key')

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(_control('row-a'), _caller('user-b')), 'cid-1')

    assert str(refused.value) == NO_CONNECTION
    assert keyring.read == []


@pytest.mark.asyncio
async def test_another_caller_whose_control_node_names_no_connection_is_refused(keyring):
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    control = _control('row-a')
    control.config = [{}]

    with pytest.raises(RuntimeError) as refused:
        await _fetch(_bound(control, _caller('user-b')), 'cid-1')

    assert str(refused.value) == NO_CONNECTION
    assert keyring.asked == [] and keyring.read == []


@pytest.mark.asyncio
@pytest.mark.parametrize('holds_one_there', [True, False])
async def test_the_controls_own_user_acting_in_another_org_gets_only_their_own_there(keyring, holds_one_there):
    """The same person in another org is another caller: looked up in that org, never handed the control's row."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    if holds_one_there:
        keyring.add('row-a2', 'user', 'user-a', 'placeholder-a-org-2-key', org='org-2')

    engine = _bound(_control('row-a'), _caller('user-a', org='org-2'))
    if holds_one_there:
        assert (await _fetch(engine, 'cid-1'))['fields']['apikey'] == 'placeholder-a-org-2-key'
    else:
        with pytest.raises(RuntimeError) as refused:
            await _fetch(engine, 'cid-1')
        assert str(refused.value) == NO_CONNECTION
        assert keyring.read == []
    assert 'row-a' not in keyring.read
    assert [asked['org_id'] for asked in keyring.asked] == ['org-2']


@pytest.mark.asyncio
@pytest.mark.parametrize('holds_one_there', [True, False])
async def test_a_caller_of_another_org_gets_only_their_own_orgs_connection(keyring, holds_one_there):
    """A caller of another org finds the name on their own levels in their own org: never the run org's row."""
    keyring.add('row-o', 'org', ORG, 'placeholder-org-key')
    if holds_one_there:
        keyring.add('row-o2', 'org', 'org-2', 'placeholder-org-2-key', org='org-2')

    engine = _bound(_control('row-o'), _caller('user-b', org='org-2'))
    if holds_one_there:
        assert (await _fetch(engine, 'cid-1'))['fields']['apikey'] == 'placeholder-org-2-key'
    else:
        with pytest.raises(RuntimeError) as refused:
            await _fetch(engine, 'cid-1')
        assert str(refused.value) == NO_CONNECTION
        assert keyring.read == []
    assert 'row-o' not in keyring.read
    assert keyring.asked == [
        {
            'org_id': 'org-2',
            'levels': [('user', 'user-b'), ('team', 'team-t'), ('org', 'org-2')],
            'provider': 'qdrant',
            'name': NAME,
        }
    ]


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
    """The row a fetch found for another caller is kept on the control, so a write of it can reach the IGlobal.

    The control's own row is in its credentials already; only the rows its other callers' fetches found are not.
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

    The node names its connection NAME. The scopes come from the real reading a start makes (``read_scopes``), as
    ``resolve_credentials`` keeps them.
    """
    monkeypatch.setattr(task_credentials, 'node_credential', _REAL_NODE_CREDENTIAL)
    stored = {**stored, 'connection': NAME}
    decl = _REAL_NODE_CREDENTIAL(provider, stored)
    control = _control(row_id, provider=provider, type_name=type_name)
    control.config = [stored]
    control.credentials['store_1'].scopes = task_credentials.read_scopes(decl, provider, stored, 'store_1')
    return control


def _login_row(keyring, row_id, owner, scopes):
    """A personal postgres row of ``owner``'s called NAME, with both logins, "May write" and the given map."""
    plain = {'host': 'db.example', 'user': f'{owner}-writer', 'readUser': f'{owner}-reader', 'mayWrite': True}
    sealed = f'{{"password": "placeholder-{owner}-password", "readPassword": "placeholder-{owner}-read-password"}}'
    keyring.put(AccountRef(row_id, 'user', 'postgres', NAME, '', plain, scopes), owner, sealed)


def test_a_postgres_node_for_database_hr_asks_for_hr():
    """The real db_postgres declaration, as the cases below rely on it: the database it opens."""
    decl = _REAL_NODE_CREDENTIAL('rocketride.db_postgres', {'database': 'hr'})

    scopes = task_credentials.read_scopes(decl, 'rocketride.db_postgres', {'database': 'hr'}, 'store_1')

    assert scopes.values == (('database', 'hr'),)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('allowed', 'served'),
    [
        ({'database': ['sales']}, False),  # another database: the node would open hr on a login that does not list it
        ({}, False),  # nothing allowed
        ({'database': ['hr']}, True),
    ],
)
async def test_another_callers_row_must_allow_what_the_node_needs(keyring, monkeypatch, allowed, served):
    """A db_postgres node for database hr: another caller's own connection is served only if it allows hr."""
    control = _real_node_control(monkeypatch, 'rocketride.db_postgres', 'postgres', {'database': 'hr'})
    _login_row(keyring, 'row-a', 'user-a', {'database': ['hr']})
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
@pytest.mark.parametrize(
    ('allowed', 'served'), [({}, False), ({'collection': ['other']}, False), ({'collection': ['do*']}, True)]
)
async def test_another_callers_row_must_allow_the_collection_the_node_stores(keyring, monkeypatch, allowed, served):
    """The Qdrant store's stored collection: another caller's connection must allow it, as the start checked the own."""
    control = _real_node_control(monkeypatch, 'rocketride.qdrant', 'qdrant', {'collection': 'docs'})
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
async def test_the_controls_own_caller_still_gets_the_row_its_start_found(keyring, monkeypatch):
    """The start checked the control's own row: its caller is served it as before, nothing looked up."""
    control = _real_node_control(monkeypatch, 'rocketride.db_postgres', 'postgres', {'database': 'hr'})
    _login_row(keyring, 'row-a', 'user-a', {'database': ['hr']})
    _login_row(keyring, 'row-b', 'user-b', {'database': ['hr']})

    body = await _fetch(_bound(control, _caller('user-a')), 'cid-1', type_name='postgres')

    assert body['fields']['user'] == 'user-a-writer'
    assert 'row-b' not in keyring.read
    assert keyring.asked == []


# ==== The hosted server's TLS rule for a database login ===========================================


#: Public addresses (a public resolver's), and private ones
PUBLIC_V4, PUBLIC_V6 = '8.8.8.8', '2001:4860:4860::8888'
PRIVATE_V4, PRIVATE_V4_OTHER = '10.0.0.7', '192.168.1.2'


async def _hosted_login(keyring, monkeypatch, type_name, host, stored, *, hosted=True, port=None):
    """The ``sslmode`` a ``type_name`` row on ``host`` is served, the server hosted or not."""
    from ai.modules.task import task_engine

    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: hosted)
    plain = {'host': host, 'user': 'writer', 'mayWrite': True}
    if port is not None:
        plain['port'] = port
    if stored is not None:
        plain['sslmode'] = stored
    sealed = '{"password": "placeholder-write-password"}'
    keyring.put(AccountRef('row-p', 'user', type_name, NAME, '', plain, {}), 'user-a', sealed)
    monkeypatch.setattr(
        task_credentials, 'node_credential', lambda provider, stored: task_credentials.CredentialDecl(type_name)
    )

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

    assert body['fields'] == {'url': URL, 'apikey': 'placeholder-a-key'}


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
    _login_row(keyring, 'row-a', 'user-a', {'database': ['hr']})
    _login_row(keyring, 'row-b', 'user-b', {'database': ['hr']})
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
        + [{'id': node_id, 'provider': 'rocketride.store_qdrant'} for node_id in ids[1:]],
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
async def test_another_callers_lookup_reads_the_name_the_controls_own_node_gives(keyring):
    """The node asks by the engine's id; the name looked up is the one the control's own component at that index gives."""
    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-t', 'team', 'team-t', 'placeholder-team-t-key', name='Team docs')
    control = _shaped(['hook_1', 'store_1'], {'store_1': 'row-a'})
    control.config = [{}, {'connection': 'Team docs'}]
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


@pytest.mark.asyncio
async def test_keyring_file_error_in_another_callers_seal_check_returns_unavailable(keyring, monkeypatch):
    """A CredentialsFileError during another caller's ladder seal check refuses as unavailable, not internal."""
    from ai.credentials.keyring import CredentialsFileError

    keyring.add('row-a', 'user', 'user-a', 'placeholder-a-personal-key')
    keyring.add('row-b', 'user', 'user-b', 'placeholder-b-personal-key')
    monkeypatch.setattr(
        type(keyring),
        'seal_opens',
        lambda _self, _row_id: (_ for _ in ()).throw(CredentialsFileError('locked')),
        raising=False,
    )
    control = _control('row-a')
    engine = _engine(control)
    engine.admit_binding('cid-b', control.key, _caller('user-b'))

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(engine, 'cid-b')
