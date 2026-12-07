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
A node's credential fetch (``credential.get``, credential call design §2), through the real channel dispatch.

The engine double's ``binding_control`` is the server's record of its bindings. The control, the node's
declaration, the credential type and the row's grant are stood in where each case needs them; the scope
names are checked by today's own ``_declared``, and a login type's tiers by today's own ``Template``.
"""

import uuid
from types import SimpleNamespace

import pytest

from ai.egress.credential_types import LoginAuth, Template
from ai.egress.identity import IdentityError
from ai.modules.task import credential_mint, credential_scrub, node_credentials, task_credentials
from ai.modules.task.fetch_token import binding_token
from ai.modules.task.task_channel import ChannelStreams, handle

#: The values a row's secret holds in these tests: long enough to be masked
API_KEY = 'placeholder-apikey-value'
WRITE_PASSWORD = 'write-PASSWORD-abcdef'
READ_PASSWORD = 'read-PASSWORD-ghijkl'
ACCESS_TOKEN = 'ya29.minted-ACCESS-token'
PRIVATE_KEY = '-----BEGIN PRIVATE KEY-----MIIE'


class _Order:
    """A control's index map: components in stack order (here, as listed)."""

    @staticmethod
    def order(components):
        return list(components)


def _control(node_id='store_1', provider='qdrant', type_name='qdrant', names=(), targets=('docs',), per_call=False):
    """A control whose pipeline has one node, with the row the run's start chose for it."""
    account = SimpleNamespace(row_id='row-' + uuid.uuid4().hex[:8], provider=type_name)
    return SimpleNamespace(
        key='=control/' + uuid.uuid4().hex,
        pipeline={'components': [{'id': node_id, 'provider': provider}]},
        config=[{}],
        index_map=_Order(),
        credentials={
            node_id: SimpleNamespace(
                account=account, scopes=SimpleNamespace(names=tuple(names), targets=tuple(targets), per_call=per_call)
            )
        },
    )


class _Engine:
    """The engine a request came from, and the server's record of its bindings."""

    def __init__(self, bindings, self_driven=False):
        self.id = 'task-1'
        self.streams = ChannelStreams()
        self._bindings = bindings
        self.self_driven = self_driven

    def binding_control(self, correlation_id):
        return self._bindings.get(correlation_id or '')


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


async def _fetch(engine, correlation_id='', *, token=None, node='store_1', type_name='qdrant', scopes=None):
    """One ``credential.get``; the reply body, or raises with the refusal's text."""
    arguments = {'node': node, 'type': type_name, 'scopes': list(scopes or [])}
    if correlation_id:
        arguments['correlationId'] = correlation_id
        arguments['fetchToken'] = binding_token(correlation_id) if token is None else token
    response = await handle(
        engine, _Client(), engine.streams, {'command': 'credential.get', 'arguments': arguments}, startup_open=False
    )
    if not response['success']:
        raise RuntimeError(response['message'])
    return response['body']


def _grant(
    fields=None, secrets=None, scopes=(), targets=('docs',), row_id='row-1', origin='https://qdrant.example:6333'
):
    """A row's grant as ``grant_for_row`` returns one."""
    fields = dict(fields or {'url': 'https://qdrant.example:6333'})
    secrets = dict(secrets or {'apikey': API_KEY})

    def value(name):
        return secrets.get(name, fields.get(name))

    return SimpleNamespace(
        fields=fields,
        secrets=secrets,
        scopes=tuple(scopes),
        targets=tuple(targets),
        value=value,
        row_id=row_id,
        provider='qdrant',
        origin=origin,
    )


@pytest.fixture
def served(monkeypatch):
    """The declaration, the type and the grant, stood in; ``served.calls`` records each grant_for_row call."""
    state = SimpleNamespace(
        decl=SimpleNamespace(type='qdrant'),
        ctype=SimpleNamespace(name='qdrant', protocol=None, token_flow=None),
        grant=_grant(),
        error=None,
        calls=[],
    )
    monkeypatch.setattr(task_credentials, 'node_credential', lambda provider, stored: state.decl)
    monkeypatch.setattr(
        'ai.egress.credential_types.credential_types', lambda: {state.ctype.name: state.ctype} if state.ctype else {}
    )

    async def grant_for_row(ctype, row_id, **kwargs):
        state.calls.append((row_id, kwargs))
        if state.error is not None:
            raise state.error
        return state.grant

    monkeypatch.setattr('ai.egress.task_identity.grant_for_row', grant_for_row)
    yield state
    node_credentials._fetches.clear()
    node_credentials._endpoint_fetches.clear()


# ==== Answered: the row the run's start chose, as it is now ======================================


@pytest.mark.asyncio
async def test_a_binding_gets_its_controls_row_with_its_fields_and_targets(served):
    control = _control()
    engine = _Engine({'cid-1': control})

    body = await _fetch(engine, 'cid-1')

    assert body == {
        'type': 'qdrant',
        'fields': {'url': 'https://qdrant.example:6333', 'apikey': API_KEY},
        'targets': ['docs'],
        'connection': node_credentials.connection_id(
            'row-1', 'qdrant', 'https://qdrant.example:6333', {'url': 'https://qdrant.example:6333'}
        ),
        'expires': None,
    }
    ((row_id, kwargs),) = served.calls
    assert row_id == control.credentials['store_1'].account.row_id
    assert kwargs['control_id'] == control.key and kwargs['account'] == 'store_1' and kwargs['targets'] == ('docs',)


@pytest.mark.asyncio
async def test_the_connection_id_is_one_per_row_and_names_nothing_secret(served):
    """Status's ask: a node keys a non-secret cache by it; same row, same id; another row or new fields, another."""
    first = (await _fetch(_Engine({'cid-1': _control()}), 'cid-1'))['connection']
    again = (await _fetch(_Engine({'cid-2': _control(names=('docs',))}), 'cid-2', scopes=['docs']))['connection']
    served.grant = _grant(row_id='row-2')
    other_row = (await _fetch(_Engine({'cid-3': _control()}), 'cid-3'))['connection']
    served.grant = _grant(fields={'url': 'https://qdrant-2.example:6333'})
    new_fields = (await _fetch(_Engine({'cid-4': _control()}), 'cid-4'))['connection']
    served.grant = _grant(secrets={'apikey': 'another-placeholder-key'})
    new_secret = (await _fetch(_Engine({'cid-5': _control()}), 'cid-5'))['connection']

    assert first == again, 'another node, another scope ask, one row: one id'
    assert len({first, other_row, new_fields}) == 3
    assert new_secret == first, 'a secret is not an input'
    assert len(first) == 43 and 'row-1' not in first and 'qdrant' not in first


@pytest.mark.asyncio
async def test_the_connection_id_is_not_masked(served):
    control = _control()
    connection = (await _fetch(_Engine({'cid-1': control}), 'cid-1'))['connection']

    assert credential_scrub.mask(f'cache {connection}', [control.key]) == f'cache {connection}'
    credential_scrub.release_control(control.key)


@pytest.mark.asyncio
async def test_a_per_call_node_is_granted_every_target_its_connection_lists(served):
    """Parity with today's proxy: a per-call node's targets are None, so grant_for_row grants the connection's list."""
    engine = _Engine({'cid-1': _control(per_call=True)})

    await _fetch(engine, 'cid-1')

    assert served.calls[0][1]['targets'] is None


@pytest.mark.asyncio
async def test_engine_level_work_on_a_self_driven_engine_gets_its_controls_row(served):
    control = _control()
    engine = _Engine({'': control}, self_driven=True)

    body = await _fetch(engine)

    assert body['fields']['apikey'] == API_KEY


# ==== Refused: no binding the server knows ======================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['unknown', 'ended'])
async def test_a_binding_the_server_never_minted_or_that_ended_gets_nothing(served, case):
    engine = _Engine({} if case == 'ended' else {'cid-1': _control()})

    with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
        await _fetch(engine, 'cid-2' if case == 'unknown' else 'cid-1')
    assert served.calls == [], 'nothing was read'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'token', ['', 'forged', binding_token('cid-other')], ids=['missing', 'forged', 'another-bindings']
)
async def test_a_missing_or_wrong_fetch_token_reads_as_an_unknown_binding(served, token):
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
        await _fetch(engine, 'cid-1', token=token)
    assert served.calls == []


@pytest.mark.asyncio
async def test_another_callers_live_binding_on_a_shared_engine_is_refused_without_its_token(served):
    """Two callers' controls of one shape on one engine: naming the other's correlationId with one's own token fails."""
    mine, theirs = _control(), _control()
    engine = _Engine({'cid-mine': mine, 'cid-theirs': theirs})

    with pytest.raises(RuntimeError, match='no_binding'):
        await _fetch(engine, 'cid-theirs', token=binding_token('cid-mine'))
    body = await _fetch(engine, 'cid-mine')

    assert body['fields']['apikey'] == API_KEY
    assert [row for row, _ in served.calls] == [mine.credentials['store_1'].account.row_id]


@pytest.mark.asyncio
async def test_engine_level_work_on_an_engine_that_does_not_drive_itself_is_refused(served):
    engine = _Engine({'': _control()}, self_driven=False)

    with pytest.raises(RuntimeError, match=r'no_binding: a credential is fetched inside a request'):
        await _fetch(engine)


# ==== Refused: the node, its declaration, its scopes ============================================


@pytest.mark.asyncio
async def test_a_node_not_in_the_pipeline_is_refused(served):
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(RuntimeError, match=r'^credential\.get: not_declared: '):
        await _fetch(engine, 'cid-1', node='other_node')


@pytest.mark.asyncio
@pytest.mark.parametrize('decl', [None, SimpleNamespace(type='pinecone')], ids=['when-rules-it-out', 'another-type'])
async def test_a_type_the_node_does_not_declare_is_refused(served, decl):
    served.decl = decl
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(RuntimeError, match='not_declared'):
        await _fetch(engine, 'cid-1')
    assert served.calls == []


@pytest.mark.asyncio
async def test_a_scope_name_the_node_does_not_declare_is_refused_before_anything_is_read(served):
    """Parity: today's _declared refuses it, with today's code."""
    engine = _Engine({'cid-1': _control(names=('read',))})

    with pytest.raises(RuntimeError, match=r'^credential\.get: scope_not_granted: '):
        await _fetch(engine, 'cid-1', scopes=['write'])
    assert served.calls == []


@pytest.mark.asyncio
async def test_todays_refusals_keep_their_codes(served):
    served.error = IdentityError(403, 'scope_not_granted', 'The qdrant connection does not allow write')
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(
        RuntimeError, match=r'^credential\.get: scope_not_granted: The qdrant connection does not allow write$'
    ):
        await _fetch(engine, 'cid-1')


@pytest.mark.asyncio
async def test_a_keyring_that_cannot_be_read_is_a_retryable_refusal(served):
    served.error = IdentityError(503, 'keyring_unavailable', 'The keyring could not be read; try again')
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(RuntimeError, match=r'^credential\.get: keyring_unavailable: '):
        await _fetch(engine, 'cid-1')


@pytest.mark.asyncio
async def test_a_row_gone_since_the_start_is_unavailable(served):
    served.grant = None
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(RuntimeError, match=r'^credential\.get: unavailable: '):
        await _fetch(engine, 'cid-1')


@pytest.mark.asyncio
async def test_an_unexpected_failure_is_a_fixed_refusal_that_quotes_nothing(served):
    served.error = ValueError(f'something holding {API_KEY}')
    engine = _Engine({'cid-1': _control()})

    with pytest.raises(RuntimeError) as refused:
        await _fetch(engine, 'cid-1')
    assert str(refused.value) == 'credential.get: internal: the credential could not be read'


# ==== The fields: a login type's tier, a flow's token ==========================================


def _login_type(protocol):
    return SimpleNamespace(
        name=protocol,
        protocol=protocol,
        token_flow=None,
        login=LoginAuth(Template.parse('$user', 'user'), Template.parse('$password', 'password')),
        read_tier=LoginAuth(Template.parse('$readUser', 'readUser'), Template.parse('$readPassword', 'readPassword')),
    )


def _login_grant(scopes, read_user='reader'):
    return _grant(
        fields={'host': 'db.example', 'database': 'sales', 'user': 'writer', 'readUser': read_user},
        secrets={'password': WRITE_PASSWORD, 'readPassword': READ_PASSWORD},
        scopes=scopes,
        targets=('sales',),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['postgres', 'mysql', 'mariadb'])
async def test_a_login_type_granted_read_gets_the_read_only_user_never_the_write_one(served, protocol):
    served.ctype, served.decl, served.grant = (
        _login_type(protocol),
        SimpleNamespace(type=protocol),
        _login_grant(('read',)),
    )
    engine = _Engine({'cid-1': _control(provider='db_x', type_name=protocol)})

    body = await _fetch(engine, 'cid-1', type_name=protocol)

    assert body['fields'] == {
        'host': 'db.example',
        'database': 'sales',
        'user': 'reader',
        'password': READ_PASSWORD,
        'tier': 'read',
    }
    assert WRITE_PASSWORD not in str(body)


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['postgres', 'mysql', 'mariadb'])
async def test_a_login_type_granted_write_gets_the_connections_user_only(served, protocol):
    served.ctype, served.decl, served.grant = (
        _login_type(protocol),
        SimpleNamespace(type=protocol),
        _login_grant(('write', 'read')),
    )
    engine = _Engine({'cid-1': _control(provider='db_x', type_name=protocol)})

    body = await _fetch(engine, 'cid-1', type_name=protocol)

    assert (body['fields']['user'], body['fields']['password'], body['fields']['tier']) == (
        'writer',
        WRITE_PASSWORD,
        'write',
    )
    assert READ_PASSWORD not in str(body) and 'readUser' not in body['fields']


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['postgres', 'mysql', 'mariadb'])
async def test_a_login_type_with_neither_tier_or_no_read_user_is_refused(served, protocol):
    served.ctype, served.decl = _login_type(protocol), SimpleNamespace(type=protocol)
    engine = _Engine({'cid-1': _control(provider='db_x', type_name=protocol)})

    served.grant = _login_grant(())
    with pytest.raises(RuntimeError, match='scope_not_granted'):
        await _fetch(engine, 'cid-1', type_name=protocol)
    served.grant = _login_grant(('read',), read_user='')
    with pytest.raises(RuntimeError, match=r'unavailable: the connection has no read-only user'):
        await _fetch(engine, 'cid-1', type_name=protocol)


class _Flow:
    """A token flow: mints an access token from a private key the reply never carries."""

    secret = frozenset({'privateKey'})

    def __init__(self, error=None):
        self.error = error

    async def fields(self, grant, client):
        if self.error is not None:
            raise self.error
        return {'accessToken': ACCESS_TOKEN}


@pytest.mark.asyncio
async def test_a_flow_type_gets_the_minted_token_never_the_key_behind_it(served, monkeypatch):
    monkeypatch.setattr(credential_mint, 'mint_client', lambda: object())
    monkeypatch.setattr(credential_mint, 'handler_flow', lambda flow: flow)
    served.ctype = SimpleNamespace(name='google', protocol=None, token_flow=_Flow())
    served.decl = SimpleNamespace(type='google')
    served.grant = _grant(fields={'projectId': 'p-1'}, secrets={'privateKey': PRIVATE_KEY})
    engine = _Engine({'cid-1': _control(provider='gcs', type_name='google')})

    body = await _fetch(engine, 'cid-1', type_name='google')

    assert body['fields'] == {'projectId': 'p-1', 'accessToken': ACCESS_TOKEN}
    assert PRIVATE_KEY not in str(body)


@pytest.mark.asyncio
async def test_a_mint_that_fails_is_token_failed(served, monkeypatch):
    from ai.egress.flows import FlowError

    monkeypatch.setattr(credential_mint, 'mint_client', lambda: object())
    monkeypatch.setattr(credential_mint, 'handler_flow', lambda flow: flow)
    served.ctype = SimpleNamespace(
        name='google', protocol=None, token_flow=_Flow(FlowError(502, 'token_endpoint', 'Google did not answer'))
    )
    served.decl = SimpleNamespace(type='google')
    served.grant = _grant(fields={}, secrets={'privateKey': PRIVATE_KEY})
    engine = _Engine({'cid-1': _control(provider='gcs', type_name='google')})

    with pytest.raises(
        RuntimeError, match=r'^credential\.get: token_failed: Google did not answer \(token_endpoint\)$'
    ):
        await _fetch(engine, 'cid-1', type_name='google')


# ==== The cap, and the masking ===================================================================


@pytest.mark.asyncio
async def test_a_binding_fetches_at_most_its_cap_and_its_count_ends_with_it(served):
    engine = _Engine({'cid-1': _control()})

    for _ in range(node_credentials.MAX_FETCHES_PER_BINDING):
        await _fetch(engine, 'cid-1')
    with pytest.raises(RuntimeError, match=r'^credential\.get: too_many: '):
        await _fetch(engine, 'cid-1')

    await node_credentials.release_binding(engine, 'cid-1')
    assert dict(node_credentials.counts()).get('cid-1') is None


@pytest.mark.asyncio
async def test_every_secret_handed_out_is_masked_in_its_controls_text_until_the_control_ends(served):
    control = _control()
    engine = _Engine({'cid-1': control})

    await _fetch(engine, 'cid-1')

    line = f'node said: connecting with {API_KEY} to https://qdrant.example:6333'
    assert credential_scrub.mask(line, [control.key]) == 'node said: connecting with *** to https://qdrant.example:6333'
    # The plain fields (the URL) are not secrets and stay readable
    credential_scrub.release_control(control.key)
    assert credential_scrub.mask(line, [control.key]) == line


@pytest.mark.asyncio
async def test_a_user_and_password_handed_out_are_masked_as_a_basic_header_too(served):
    """A login type's user and password also appear base64-encoded in an HTTP Basic header."""
    import base64

    served.ctype, served.decl, served.grant = (
        _login_type('postgres'),
        SimpleNamespace(type='postgres'),
        _login_grant(('read',)),
    )
    control = _control(provider='db_x', type_name='postgres')
    engine = _Engine({'cid-1': control})

    await _fetch(engine, 'cid-1', type_name='postgres')

    basic = base64.b64encode(f'reader:{READ_PASSWORD}'.encode()).decode()
    assert credential_scrub.mask(f'Authorization: Basic {basic}', [control.key]) == 'Authorization: Basic ***'
    credential_scrub.release_control(control.key)


# ==== Through today's own grant_for_row and a keyring backend (no stand-in for the row's read) ===========


class _Keyring:
    """A keyring backend holding one qdrant row; with ``changing`` its row differs at every read."""

    def __init__(self, changing=False):
        self.changing = changing
        self.reads = 0

    def get(self, row_id):
        from ai.egress.keyring import AccountRef

        self.reads += 1
        name = f'qdrant {self.reads}' if self.changing else 'qdrant'
        url = 'https://qdrant.example:6333'
        return AccountRef(row_id, 'user', 'qdrant', name, url, {'url': url}, ('docs',))

    def secret(self, row_id):
        return '{"apikey": "' + API_KEY + '"}'


@pytest.fixture
def keyring(monkeypatch):
    """The real grant_for_row over a keyring backend; the node's declaration stood in."""
    from ai.egress.keyring import set_keyring_backend

    backend = _Keyring()
    set_keyring_backend(backend)
    monkeypatch.setattr(task_credentials, 'node_credential', lambda provider, stored: SimpleNamespace(type='qdrant'))
    yield backend
    set_keyring_backend(None)
    node_credentials._fetches.clear()


@pytest.mark.asyncio
async def test_the_real_row_read_serves_the_rows_fields(keyring):
    control = _control(provider='store_qdrant', targets=('docs',))
    control.credentials['store_1'].account = SimpleNamespace(row_id='row-1', provider='qdrant')
    engine = _Engine({'cid-1': control})

    body = await _fetch(engine, 'cid-1')

    assert body['fields']['apikey'] == API_KEY and body['fields']['url'] == 'https://qdrant.example:6333'
    assert keyring.reads >= 2, 'read as it is now: get, secret, get again'


@pytest.mark.asyncio
async def test_a_row_changing_on_every_read_is_a_retryable_refusal(keyring):
    keyring.changing = True
    control = _control(provider='store_qdrant', targets=('docs',))
    control.credentials['store_1'].account = SimpleNamespace(row_id='row-1', provider='qdrant')
    engine = _Engine({'cid-1': control})

    with pytest.raises(RuntimeError, match=r'^credential\.get: keyring_unavailable: '):
        await _fetch(engine, 'cid-1')


# ==== Through the real TaskEngine.binding_control ===============================================


def _real_engine(controls, *, shared=False, self_driven=False):
    """A TaskEngine with only what the fetch reads, __init__ bypassed: its holds, its bindings, its server's controls."""
    from ai.modules.task.task_engine import TaskEngine
    from ai.modules.task.types import TaskError

    def control_by_key(key):
        if key not in controls:
            raise TaskError(TaskError.NOT_REGISTERED, 'gone')
        return controls[key]

    engine = TaskEngine.__new__(TaskEngine)
    engine._server = SimpleNamespace(node_id='n1', control_by_key=control_by_key)
    engine.engine_id = 3
    engine.id = 'task-3'
    engine.shared = shared
    engine.self_driven = self_driven
    engine._holds = {key: 0 for key in controls}
    engine._bindings = {}
    engine._task_metrics = None
    engine.streams = ChannelStreams()
    return engine


@pytest.mark.asyncio
async def test_a_real_engines_admitted_binding_is_answered_and_its_ended_one_is_not(served):
    control = _control()
    engine = _real_engine({'c-1': control})
    engine.admit_binding('cid-1', 'c-1', None)

    assert (await _fetch(engine, 'cid-1'))['fields']['apikey'] == API_KEY
    engine.end_binding('cid-1')
    with pytest.raises(RuntimeError, match='no_binding'):
        await _fetch(engine, 'cid-1')


@pytest.mark.asyncio
async def test_no_correlation_id_on_a_shared_self_driven_engine_is_nobodys(served):
    """A shared engine names no owner for engine-level work, self-driven or not: nothing is read."""
    engine = _real_engine({'c-1': _control(), 'c-2': _control()}, shared=True, self_driven=True)

    with pytest.raises(RuntimeError, match='no_binding'):
        await _fetch(engine)
    assert served.calls == []


@pytest.mark.asyncio
async def test_no_correlation_id_on_a_private_self_driven_engine_is_its_one_controls(served):
    control = _control()
    engine = _real_engine({'c-1': control}, self_driven=True)

    assert (await _fetch(engine))['fields']['apikey'] == API_KEY
    assert served.calls[0][1]['control_id'] == control.key


# ==== Nothing is read where the request is refused, and the engine-level cap ===================


@pytest.mark.asyncio
async def test_a_refused_request_reads_nothing(served):
    engine = _Engine({'cid-1': _control()})

    for kwargs in ({'node': 'other_node'}, {'token': 'forged'}):
        with pytest.raises(RuntimeError):
            await _fetch(engine, 'cid-1', **kwargs)
    with pytest.raises(RuntimeError):
        await _fetch(_Engine({'': _control()}, self_driven=False))
    assert served.calls == []


@pytest.mark.asyncio
async def test_the_101st_fetch_reads_nothing(served):
    engine = _Engine({'cid-1': _control()})
    for _ in range(node_credentials.MAX_FETCHES_PER_BINDING):
        await _fetch(engine, 'cid-1')
    calls = len(served.calls)

    with pytest.raises(RuntimeError, match='too_many'):
        await _fetch(engine, 'cid-1')
    assert len(served.calls) == calls


@pytest.mark.asyncio
async def test_engine_level_work_is_capped_per_control_per_minute(served):
    control = _control()
    engine = _Engine({'': control}, self_driven=True)
    for _ in range(node_credentials.MAX_ENDPOINT_FETCHES_PER_MINUTE):
        await _fetch(engine)

    with pytest.raises(RuntimeError, match=r'too_many: engine-level work fetches at most'):
        await _fetch(engine)
    node_credentials.release_control(control.key)
    await _fetch(engine)


@pytest.mark.asyncio
async def test_a_fetch_writes_nothing_to_disk(served, monkeypatch):
    """No task file, environment file or log file is opened while a fetch is answered."""
    import builtins

    engine = _Engine({'cid-1': _control()})
    real_open = builtins.open

    def no_writes(file, mode='r', *args, **kwargs):
        if any(flag in mode for flag in 'wax+'):
            raise AssertionError(f'a fetch opened {file!r} for writing')
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', no_writes)
    assert (await _fetch(engine, 'cid-1'))['fields']['apikey'] == API_KEY


@pytest.mark.asyncio
async def test_a_login_password_and_a_minted_token_handed_out_are_masked(served, monkeypatch):
    served.ctype, served.decl, served.grant = (
        _login_type('mysql'),
        SimpleNamespace(type='mysql'),
        _login_grant(('write',)),
    )
    login = _control(provider='db_x', type_name='mysql')
    await _fetch(_Engine({'cid-1': login}), 'cid-1', type_name='mysql')
    assert credential_scrub.mask(f'denied for {WRITE_PASSWORD}', [login.key]) == 'denied for ***'

    monkeypatch.setattr(credential_mint, 'mint_client', lambda: object())
    monkeypatch.setattr(credential_mint, 'handler_flow', lambda flow: flow)
    served.ctype = SimpleNamespace(name='google', protocol=None, token_flow=_Flow())
    served.decl = SimpleNamespace(type='google')
    served.grant = _grant(fields={}, secrets={'privateKey': PRIVATE_KEY})
    minted = _control(provider='gcs', type_name='google')
    await _fetch(_Engine({'cid-2': minted}), 'cid-2', type_name='google')
    assert credential_scrub.mask(f'Bearer {ACCESS_TOKEN}', [minted.key]) == 'Bearer ***'
    credential_scrub.release_control(login.key)
    credential_scrub.release_control(minted.key)


#: A login's PEM client key (sslkey), in its shape: engine output arrives a line per event, so it is never whole in
#: one string. Placeholder lines, not a key
PEM_BODY = ['placeholder-pem-body-line-number-one', 'placeholder-pem-body-line-number-two']
PEM_ARMOUR = '-----BEGIN EXAMPLE-----'
SSL_KEY = PEM_ARMOUR + '\n' + '\n'.join(PEM_BODY) + '\n-----END EXAMPLE-----\n'


@pytest.mark.asyncio
async def test_each_line_of_a_multi_line_secret_handed_out_is_masked_on_its_own(served):
    """Security review N3: a login hands out its PEM client key raw; a line printed alone is masked, the armour is not."""
    grant = _login_grant(('write',))
    grant.secrets['sslkey'] = SSL_KEY
    served.ctype, served.decl, served.grant = _login_type('postgres'), SimpleNamespace(type='postgres'), grant
    control = _control(provider='db_x', type_name='postgres')

    await _fetch(_Engine({'cid-1': control}), 'cid-1', type_name='postgres')

    for line in PEM_BODY:
        assert credential_scrub.mask(f'stderr: {line}', [control.key]) == 'stderr: ***'
    assert credential_scrub.mask(PEM_ARMOUR, [control.key]) == PEM_ARMOUR
    credential_scrub.release_control(control.key)


@pytest.mark.asyncio
async def test_any_plain_field_with_any_secret_is_masked_as_a_basic_header(served):
    """Security review N3: a client may send a client id and its secret as user:password, not only user and password."""
    import base64

    served.grant = _grant(
        fields={'url': 'https://api.example', 'clientId': 'client-1234'}, secrets={'clientSecret': API_KEY}
    )
    control = _control()

    await _fetch(_Engine({'cid-1': control}), 'cid-1')

    basic = base64.b64encode(f'client-1234:{API_KEY}'.encode()).decode()
    assert credential_scrub.mask(f'Authorization: Basic {basic}', [control.key]) == 'Authorization: Basic ***'
    credential_scrub.release_control(control.key)


def _keyring_control(provider='qdrant', names=()):
    """A control whose node's row is the keyring backend's one row."""
    control = _control(provider='store_qdrant', names=names, targets=('docs',))
    control.credentials['store_1'].account = SimpleNamespace(row_id='row-1', provider=provider)
    return control


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('code', 'how'),
    [
        ('scope_not_granted', 'an undeclared scope'),
        ('unavailable', 'a row of another type'),
        ('no_binding', 'an ended binding'),
        ('not_declared', 'a type the node does not declare'),
    ],
    ids=['scope_not_granted', 'unavailable', 'no_binding', 'not_declared'],
)
async def test_each_refusal_reads_nothing_from_the_real_keyring(keyring, code, how):
    """Security review M3: counted on the real backend's own reads, each refusal matching its code."""
    if how == 'an undeclared scope':
        fetching = _fetch(_Engine({'cid-1': _keyring_control()}), 'cid-1', scopes=['secret-collection'])
    elif how == 'a row of another type':
        fetching = _fetch(_Engine({'cid-1': _keyring_control(provider='pinecone')}), 'cid-1')
    elif how == 'an ended binding':
        engine = _real_engine({'c-1': _keyring_control()})
        engine.admit_binding('cid-1', 'c-1', None)
        engine.end_binding('cid-1')
        fetching = _fetch(engine, 'cid-1')
    else:
        fetching = _fetch(_Engine({'cid-1': _keyring_control()}), 'cid-1', type_name='pinecone')

    with pytest.raises(RuntimeError, match=rf'^credential\.get: {code}: '):
        await fetching
    assert keyring.reads == 0


@pytest.mark.asyncio
async def test_a_control_that_ends_while_its_fetch_is_out_is_handed_nothing_and_nothing_is_registered(
    served, monkeypatch
):
    """F5: the binding is read again after the awaits; an ended one gets no answer and leaves no value behind."""
    control = _control()
    engine = _Engine({'cid-1': control})

    async def grant_for_row(ctype, row_id, **kwargs):
        # The control ends while the row is read: its binding goes with it
        engine._bindings.pop('cid-1', None)
        return served.grant

    monkeypatch.setattr('ai.egress.task_identity.grant_for_row', grant_for_row)

    with pytest.raises(RuntimeError, match=r'^credential\.get: no_binding: '):
        await _fetch(engine, 'cid-1')
    assert credential_scrub.held_count(control.key) == 0
