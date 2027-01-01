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
A sign-in connection's fetch: the server refreshes its grant, stores it, and serves the access token alone.

Each case fetches through the real channel dispatch (``credential.get``) on a real ``TaskEngine`` (``__init__``
bypassed), from a keyring stand-in that records its writes. The ``google`` type is a sign-in in the engine's
resolved types (its ``grant`` field is ``oauth2``); the broker is the server's outbound opener, stood in: no request
leaves the process. Every case runs on a server that does not know sign-in types too, and fails there on what it
checks.
"""

import contextlib
import dataclasses
import io
import json
import time
import urllib.error
import uuid
from types import SimpleNamespace

import pytest

from ai.credentials import credential_types, signin
from ai.credentials.keyring import RUN_LOG_KEY_TYPE, AccountRef, RevisionStale, set_keyring_backend
from ai.common.utils import outbound
from ai.modules.task import task_credentials
from ai.modules.task.task_channel import ChannelStreams, handle

ORG = 'org-1'
BROKER = 'https://oauth2.rocketride.ai/refresh'

#: The ``google`` type as the engine resolves it: a sign-in grant. What a connection allows is kept beside its
#: fields (the ref's scopes map), never as one of them
GOOGLE = {
    'type': 'google',
    'label': 'Google',
    'properties': [
        {'name': 'grant', 'path': 'grant', 'type': 'oauth2', 'secret': True, 'required': True},
    ],
}


class _Keyring:
    """One row's keyring: its ref and sealed secret, each read of the secret, and every update made to it, in order."""

    def __init__(self, grant, *, status='active', provider='google', fields=None, path='grant'):
        """A row holding ``grant`` at ``path`` in its secret, ``fields`` its plain fields (none by default)."""
        held = dict(fields or {})
        self.ref = AccountRef('row-g', 'user', provider, 'Google', '', held, {'sheetsAccess': ['write']}, status=status)
        self.sealed = json.dumps({path: json.dumps(grant)} if grant is not None else {})
        self.secret_reads = []
        self.updates = []

    def get(self, row_id):
        return self.ref if row_id == self.ref.row_id else None

    def secret(self, row_id):
        self.secret_reads.append(row_id)
        return self.sealed

    def named(self, **kwargs):
        return self.ref

    def update(self, row_id, *, org_id, secret_edit=None, status=None, **kwargs):
        self.updates.append(
            {
                'row': row_id,
                'org': org_id,
                'status': status,
                'secret': dict(secret_edit.fields) if secret_edit is not None else None,
            }
        )
        if secret_edit is not None:
            # Applied to the fields held at the write, as both keyrings apply it
            self.sealed = json.dumps(secret_edit.apply(json.loads(self.sealed)))
        return self.ref


class _Broker:
    """
    The outbound opener, stood in: records each request and answers with ``answer``.

    ``answer`` is a dict (sent as JSON), bytes (sent as they are) or an exception (raised). ``during``, when set, is
    called before the answer: a write that lands while the broker is asked.
    """

    def __init__(self, answer):
        self.answer = answer
        self.requests = []
        self.during = None

    def open(self, request, timeout=None):
        self.requests.append({'url': request.full_url, 'body': json.loads(request.data)})
        if self.during is not None:
            self.during()
        if isinstance(self.answer, Exception):
            raise self.answer
        return io.BytesIO(self.answer if isinstance(self.answer, bytes) else json.dumps(self.answer).encode())


@pytest.fixture
def broker(monkeypatch):
    """A broker that answers a new token valid for an hour; a case replaces its answer."""
    stand_in = _Broker({'access_token': 'fresh-token', 'expiry_date': int((time.time() + 3600) * 1000)})
    monkeypatch.setattr(outbound, 'urllib_opener', lambda *handlers: stand_in)
    return stand_in


#: The ``google`` type with two credential modes, as the engine resolves its selector: the sign-in (``user``, its
#: grant kept under ``user.grant``) or a service account's key
GOOGLE_MODES = {
    'type': 'google',
    'label': 'Google',
    'properties': [
        {
            'name': 'credentialMode',
            'path': 'credentialMode',
            'type': 'string',
            'enum': {
                'user': {
                    'title': 'Google account',
                    'properties': [
                        {'name': 'grant', 'path': 'user.grant', 'type': 'oauth2', 'secret': True, 'required': True},
                    ],
                },
                'serviceAccount': {
                    'title': 'Service account',
                    'properties': [
                        {
                            'name': 'serviceAccountKey',
                            'path': 'serviceAccount.serviceAccountKey',
                            'type': 'string',
                            'secret': True,
                            'required': True,
                        },
                    ],
                },
            },
        },
    ],
}


def _serve_types(monkeypatch, google):
    """``google`` as the engine answers it, read afresh: the table is built from this answer, never a kept one."""
    monkeypatch.setattr(credential_types, 'load_credential_types', lambda: {'google': google})
    monkeypatch.setattr(credential_types, '_answer', None)
    monkeypatch.setattr(credential_types, '_built', None)


@pytest.fixture(autouse=True)
def google_type(monkeypatch):
    """``google`` is a sign-in type in the engine's answer; every node declares it."""
    _serve_types(monkeypatch, GOOGLE)
    monkeypatch.setattr(
        task_credentials, 'node_credential', lambda provider, stored: task_credentials.CredentialDecl('google')
    )


def _grant(*, expires_in, access='old-token', refresh='refresh-1', broker_url=BROKER):
    """A stored grant whose token expires ``expires_in`` seconds from now."""
    return {
        'access_token': access,
        'refresh_token': refresh,
        'expiry_date': int((time.time() + expires_in) * 1000),
        'scope': 'https://www.googleapis.com/auth/spreadsheets',
        'token_type': 'Bearer',
        'oauth_server_url': broker_url,
    }


@contextlib.contextmanager
def _backend(keyring):
    set_keyring_backend(keyring)
    try:
        yield keyring
    finally:
        set_keyring_backend(None)


class _Order:
    @staticmethod
    def order(components):
        return list(components)


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


def _engine():
    """A real TaskEngine holding one control whose node ``sheets_1`` names its Google connection, bound as ``cid-1``."""
    from ai.modules.task.task_engine import TaskEngine
    from ai.modules.task.types import TaskError

    control = SimpleNamespace(
        key='=control/' + uuid.uuid4().hex,
        control_id='control-1',
        pipeline={'schema': 2, 'components': [{'id': 'sheets_1', 'provider': 'tool_sheets'}]},
        config=[{'connection': 'Google'}],
        index_map=_Order(),
        credentials={
            'sheets_1': SimpleNamespace(
                account=SimpleNamespace(row_id='row-g', provider='google'), scopes=task_credentials.NodeScopes()
            )
        },
        orgId=ORG,
        caller_id='user-a',
        userId='user-a',
        own_nodes=contextlib.nullcontext,
    )

    def control_by_key(key):
        if key != control.key:
            raise TaskError(TaskError.NOT_REGISTERED, 'gone')
        return control

    engine = TaskEngine.__new__(TaskEngine)
    engine._server = SimpleNamespace(node_id='n1', control_by_key=control_by_key)
    engine.engine_id = 3
    engine.id = 'task-3'
    engine.shared = False
    engine.self_driven = False
    engine._holds = {control.key: 0}
    engine._bindings = {}
    engine._task_metrics = None
    engine.streams = ChannelStreams()
    engine.handed_rows = set()
    engine.admit_binding('cid-1', control.key, None)
    return engine


async def _fetch():
    """One ``credential.get`` of the Google connection: ``(succeeded, body or refusal text)``."""
    engine = _engine()
    arguments = {'node': 'sheets_1', 'type': 'google', 'correlationId': 'cid-1'}
    response = await handle(
        engine, _Client(), engine.streams, {'command': 'credential.get', 'arguments': arguments}, startup_open=False
    )
    return response['success'], response.get('body') if response['success'] else response['message']


def _served_grant(body):
    return json.loads(body['fields']['grant'])


# ==== Refreshed and stored =======================================================================


@pytest.mark.asyncio
async def test_an_expired_token_is_refreshed_and_the_new_one_served(broker):
    with _backend(_Keyring(_grant(expires_in=-60))):
        ok, body = await _fetch()

    assert ok, body
    assert _served_grant(body)['access_token'] == 'fresh-token'
    assert broker.requests == [{'url': BROKER, 'body': {'refresh_token': 'refresh-1'}}]


@pytest.mark.asyncio
async def test_the_refreshed_grant_is_stored_in_the_keyring_with_its_refresh_token(broker):
    broker.answer = {'access_token': 'fresh-token', 'expiry_date': 4102444800000, 'refresh_token': 'refresh-2'}
    with _backend(_Keyring(_grant(expires_in=-60))) as keyring:
        await _fetch()

    stored = [update for update in keyring.updates if update['secret'] is not None]
    assert len(stored) == 1, keyring.updates
    grant = json.loads(stored[0]['secret']['grant'])
    assert (grant['access_token'], grant['refresh_token'], grant['expiry_date']) == (
        'fresh-token',
        'refresh-2',
        4102444800000,
    )
    assert (stored[0]['row'], stored[0]['org']) == ('row-g', ORG)


@pytest.mark.asyncio
async def test_a_token_that_expires_within_five_minutes_is_refreshed(broker):
    with _backend(_Keyring(_grant(expires_in=120))):
        ok, body = await _fetch()

    assert ok, body
    assert _served_grant(body)['access_token'] == 'fresh-token'


@pytest.mark.asyncio
async def test_a_fresh_token_is_served_without_a_refresh(broker):
    with _backend(_Keyring(_grant(expires_in=3600))) as keyring:
        ok, body = await _fetch()

    assert ok, body
    assert _served_grant(body)['access_token'] == 'old-token'
    assert broker.requests == [] and keyring.updates == []


@pytest.mark.asyncio
async def test_a_node_is_never_served_the_refresh_token_or_the_broker(broker):
    with _backend(_Keyring(_grant(expires_in=3600))):
        ok, body = await _fetch()

    assert ok, body
    assert set(_served_grant(body)) == {'access_token', 'expiry_date', 'scope', 'token_type'}
    assert 'refresh-1' not in body['fields']['grant'] and 'oauth2.rocketride.ai' not in body['fields']['grant']


# ==== Refused ====================================================================================


#: The refusal a run is given when the provider cannot renew its sign-in now
UNREACHABLE = 'credential.get: unavailable: the sign-in provider could not be reached: try again later'


@pytest.fixture
def ended(monkeypatch):
    """The rows whose runs a fetch ends (``node_credentials._revoked``), recorded instead of ended."""
    from ai.modules.task import node_credentials

    rows = []
    monkeypatch.setattr(node_credentials, '_revoked', lambda task, row_id, *, publish: rows.append((row_id, publish)))
    return rows


def _status(code, body):
    """The broker answering with an error status and this body."""
    return urllib.error.HTTPError(BROKER, code, 'error', {}, io.BytesIO(body))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'answer',
    [
        _status(400, b'{"error": "invalid_grant", "error_description": "Token has been expired or revoked."}'),
        _status(400, b'{"error": "interaction_required"}'),
        _status(400, b'{"error": "admin_policy_enforced"}'),
        {'error': 'invalid_grant'},
    ],
    ids=['invalid_grant status', 'interaction_required', 'admin_policy_enforced', 'invalid_grant body'],
)
async def test_a_grant_the_provider_refuses_marks_the_connection_auth_required(broker, ended, answer):
    broker.answer = answer
    with _backend(_Keyring(_grant(expires_in=-60))) as keyring:
        ok, text = await _fetch()

    assert [update['status'] for update in keyring.updates] == ['auth_required']
    assert ended == [('row-g', True)]
    assert not ok and text == 'credential.get: sign_in_needed: the connection needs signing in again'


@pytest.mark.asyncio
async def test_a_refused_grant_is_kept_marked_as_needing_a_sign_in(broker, ended):
    """The mark rides in the sealed grant, so it outlives a status an admin changes (disable, then enable)."""
    broker.answer = {'error': 'invalid_grant'}
    with _backend(_Keyring(_grant(expires_in=-60))) as keyring:
        await _fetch()

    [update] = keyring.updates
    assert json.loads(update['secret']['grant']).get('signedOut') is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'answer',
    [
        _status(503, b''),
        _status(502, b'<html>Bad gateway</html>'),
        _status(500, b'{"error": "temporarily_unavailable"}'),
        _status(429, b'{"error": "rate_limit_exceeded"}'),
        _status(407, b''),
        _status(400, b'{"error": "invalid_client"}'),
        _status(400, b'{}'),
        urllib.error.URLError('connection refused'),
        TimeoutError('timed out'),
        {},
        b'not json',
    ],
    ids=[
        '503',
        '502 page',
        '500 temporarily_unavailable',
        '429',
        '407 proxy',
        'invalid_client',
        '400 no error',
        'unreachable',
        'timeout',
        'no token',
        'not json',
    ],
)
async def test_a_refresh_that_fails_now_keeps_the_grant_and_ends_nothing(broker, ended, answer):
    """Only the provider's word that the grant is no longer valid signs the connection out."""
    broker.answer = answer
    keyring = _Keyring(_grant(expires_in=-60))
    held = keyring.sealed
    with _backend(keyring):
        ok, text = await _fetch()

    assert (keyring.updates, keyring.sealed, ended) == ([], held, [])
    assert not ok and text == UNREACHABLE


@pytest.mark.asyncio
async def test_a_grant_naming_an_untrusted_broker_is_never_sent_there(broker):
    grant = _grant(expires_in=-60, broker_url='https://broker.attacker.example/refresh')
    with _backend(_Keyring(grant)) as keyring:
        ok, _text = await _fetch()

    assert broker.requests == []
    assert [update['status'] for update in keyring.updates] == ['auth_required']
    assert not ok


@pytest.mark.asyncio
async def test_the_operators_own_broker_host_is_trusted(broker, monkeypatch):
    monkeypatch.setenv('RR_OAUTH_BROKER_URL', 'https://oauth.example.org')
    grant = _grant(expires_in=-60, broker_url='https://oauth.example.org/refresh')
    with _backend(_Keyring(grant)):
        ok, body = await _fetch()

    assert ok, body
    assert broker.requests[0]['url'] == 'https://oauth.example.org/refresh'


# ==== A write that lands while the broker is asked ===============================================


def _file_keyring(tmp_path, secret, fields=None):
    """The OSS file keyring holding one ``google`` connection with these secret and plain fields: ``(backend, row id)``."""
    from ai.credentials.credentials_file import FileKeyringBackend

    backend = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    row = backend.create(ORG, 'user', 'user-a', 'google', 'Google', json.dumps(secret), fields=fields or {})
    return backend, row.id


def _held_after(backend, row_id):
    """The row's status, and its secret fields read once it is active again."""
    status = backend.named(org_id=ORG, levels=[('user', 'user-a')], provider='google', name='Google').status
    if status != 'active':
        backend.update(row_id, org_id=ORG, status='active')
    return status, json.loads(backend.secret(row_id))


def _serve(row_id, stale):
    """``serve_grant`` for a fetch that read ``stale``: ``('served', grant)`` or the exception's name."""
    try:
        return 'served', json.loads(signin.serve_grant(row_id, ORG, {'grant': json.dumps(stale)}, 'grant')['grant'])
    except (signin.SignInNeeded, signin.SignInUnavailable) as refused:
        return type(refused).__name__, None


def test_a_refresh_never_overwrites_a_sign_in_made_while_it_ran(broker, tmp_path):
    """A person signs in again, with another account, while a refresh of the old grant is at the broker."""
    from ai.credentials.keyring import SecretEdit

    stale = _grant(expires_in=-60)
    newer = _grant(expires_in=3600, access='new-account-token', refresh='new-account-refresh')
    backend, row_id = _file_keyring(tmp_path, {'grant': json.dumps(stale)})
    broker.during = lambda: backend.update(row_id, org_id=ORG, secret_edit=SecretEdit.of({'grant': json.dumps(newer)}))
    with _backend(backend):
        outcome, served = _serve(row_id, stale)

    status, held = _held_after(backend, row_id)
    assert (status, json.loads(held['grant'])['refresh_token']) == ('active', 'new-account-refresh')
    assert (outcome, served['access_token']) == ('served', 'new-account-token')


def test_a_refresh_never_undoes_a_disconnect_made_while_it_ran(broker, tmp_path):
    """A person disconnects, to cut access, while a refresh is at the broker: the grant stays gone."""
    from ai.credentials.keyring import SecretEdit

    stale = _grant(expires_in=-60)
    backend, row_id = _file_keyring(tmp_path, {'grant': json.dumps(stale)})
    broker.during = lambda: backend.update(row_id, org_id=ORG, secret_edit=SecretEdit.of({}, clear=['grant']))
    with _backend(backend):
        outcome, _served = _serve(row_id, stale)

    assert _held_after(backend, row_id) == ('auth_required', {})
    assert outcome == 'SignInNeeded'


def test_a_grant_gone_before_the_refresh_is_never_refreshed_from_the_fetchs_copy(broker, tmp_path):
    """The fetch read a grant, then the person disconnected: the copy the fetch holds is not sent or stored."""
    stale = _grant(expires_in=-60)
    backend, row_id = _file_keyring(tmp_path, {})
    with _backend(backend):
        outcome, _served = _serve(row_id, stale)

    assert (broker.requests, _held_after(backend, row_id), outcome) == ([], ('auth_required', {}), 'SignInNeeded')


def test_a_refused_grant_never_signs_out_a_sign_in_made_while_it_was_refused(broker, tmp_path):
    """The provider refuses the old grant while the person signs in again: the new sign-in stays, active."""
    from ai.credentials.keyring import SecretEdit

    stale = _grant(expires_in=-60)
    newer = _grant(expires_in=3600, access='new-account-token', refresh='new-account-refresh')
    backend, row_id = _file_keyring(tmp_path, {'grant': json.dumps(stale)})
    broker.answer = _status(400, b'{"error": "invalid_grant"}')
    broker.during = lambda: backend.update(row_id, org_id=ORG, secret_edit=SecretEdit.of({'grant': json.dumps(newer)}))
    with _backend(backend):
        outcome, served = _serve(row_id, stale)

    status, held = _held_after(backend, row_id)
    assert (status, json.loads(held['grant'])['refresh_token']) == ('active', 'new-account-refresh')
    assert (outcome, served['access_token']) == ('served', 'new-account-token')


# ==== The fixture and the server's own rows ======================================================


def test_the_google_type_these_cases_fetch_is_one_the_server_reads():
    """The fixture's form is a sign-in type the server's own reading of a type takes."""
    table = credential_types.CredentialTypes.from_mapping({'google': GOOGLE})

    assert (table.refusal('google'), signin.grant_path('google', {})) == (None, 'grant')


def test_a_row_of_the_servers_internal_type_is_never_read_refreshed_or_written(broker):
    """An org's run-log key row handed to the grant service: its secret is not read, no broker asked, nothing stored."""
    keyring = _Keyring(_grant(expires_in=-60), provider=RUN_LOG_KEY_TYPE)
    with _backend(keyring):
        try:
            signin.serve_grant('row-g', ORG, {'grant': json.dumps(_grant(expires_in=-60))}, 'grant')
            refused = False
        except signin.SignInNeeded:
            refused = True

    assert (refused, keyring.secret_reads, broker.requests, keyring.updates) == (True, [], [], [])


# ==== A sign-in is a credential mode: the grant lives in the mode that holds it ==================


def test_a_connection_is_a_sign_in_only_in_the_mode_that_holds_the_grant(monkeypatch):
    """The grant's path is decided by the connection's mode; a type with no modes keeps its grant at ``grant``."""
    assert signin.grant_path('google', {}) == 'grant'
    _serve_types(monkeypatch, GOOGLE_MODES)

    assert signin.grant_path('google', {'credentialMode': 'user'}) == 'user.grant'
    for fields in ({'credentialMode': 'serviceAccount'}, {}, {'credentialMode': 'nope'}):
        assert signin.grant_path('google', fields) is None, fields
    assert signin.grant_path('nosuchtype', {'credentialMode': 'user'}) is None


@pytest.mark.asyncio
async def test_a_user_mode_grant_is_refreshed_stored_under_its_path_and_served_by_its_short_name(broker, monkeypatch):
    _serve_types(monkeypatch, GOOGLE_MODES)
    keyring = _Keyring(_grant(expires_in=-60), fields={'credentialMode': 'user'}, path='user.grant')
    with _backend(keyring):
        ok, body = await _fetch()

    assert ok, body
    # The node reads its mode and its grant by short name, as a connection with no modes is read
    assert set(body['fields']) == {'credentialMode', 'grant'} and body['fields']['credentialMode'] == 'user'
    assert _served_grant(body)['access_token'] == 'fresh-token'
    assert 'refresh-1' not in json.dumps(body)
    # Stored where the row keeps it, never under the short name
    [stored] = [update for update in keyring.updates if update['secret'] is not None]
    assert set(stored['secret']) == {'user.grant'}
    assert set(json.loads(keyring.sealed)) == {'user.grant'}


@pytest.mark.asyncio
async def test_a_user_mode_grant_the_provider_refuses_is_marked_signed_out_under_its_path(broker, ended, monkeypatch):
    _serve_types(monkeypatch, GOOGLE_MODES)
    broker.answer = {'error': 'invalid_grant'}
    keyring = _Keyring(_grant(expires_in=-60), fields={'credentialMode': 'user'}, path='user.grant')
    with _backend(keyring):
        ok, text = await _fetch()

    assert not ok and text == 'credential.get: sign_in_needed: the connection needs signing in again'
    [update] = keyring.updates
    assert update['status'] == 'auth_required'
    assert set(update['secret']) == {'user.grant'} and json.loads(update['secret']['user.grant'])['signedOut'] is True
    assert ended == [('row-g', True)]


@pytest.mark.asyncio
async def test_a_service_account_of_a_sign_in_type_is_served_its_key_and_no_broker_is_asked(broker, monkeypatch):
    """The same type in its other mode is no sign-in: nothing refreshed, nothing written, its key served as held."""
    _serve_types(monkeypatch, GOOGLE_MODES)
    key = '{"type": "service_account", "private_key": "pk-1"}'
    keyring = _Keyring(None, fields={'credentialMode': 'serviceAccount'})
    keyring.sealed = json.dumps({'serviceAccount.serviceAccountKey': key})
    with _backend(keyring):
        ok, body = await _fetch()

    assert ok, body
    assert body['fields'] == {'credentialMode': 'serviceAccount', 'serviceAccountKey': key}
    assert (broker.requests, keyring.updates) == ([], [])


@pytest.mark.asyncio
async def test_a_row_of_a_moded_type_stating_no_mode_never_hands_its_grant_unrefreshed(broker, monkeypatch):
    """
    A Google row saved before its type had modes: its grant at ``grant``, no ``credentialMode``.

    It is no sign-in by its mode, so its grant is never refreshed and served as its access part; the node must
    then never be handed the stored grant itself, its refresh token and broker in it.
    """
    _serve_types(monkeypatch, GOOGLE_MODES)
    with _backend(_Keyring(_grant(expires_in=3600))):
        ok, body = await _fetch()

    assert 'refresh-1' not in json.dumps(body) and 'oauth2.rocketride.ai' not in json.dumps(body), body
    # Refused before its secret is used: no refresh asked for, nothing written
    assert not ok and body == (
        'credential.get: unavailable: the connection states no credential mode: save it again with one'
    )
    assert broker.requests == []


def test_a_refresh_of_a_mode_grant_is_stored_at_its_path_in_the_file_keyring(broker, tmp_path, monkeypatch):
    _serve_types(monkeypatch, GOOGLE_MODES)
    stale = _grant(expires_in=-60)
    backend, row_id = _file_keyring(tmp_path, {'user.grant': json.dumps(stale)}, {'credentialMode': 'user'})
    with _backend(backend):
        served = signin.serve_grant(
            row_id, ORG, {'credentialMode': 'user', 'user.grant': json.dumps(stale)}, 'user.grant'
        )

    assert set(served) == {'credentialMode', 'user.grant'}
    assert json.loads(served['user.grant'])['access_token'] == 'fresh-token'
    status, held = _held_after(backend, row_id)
    assert (status, set(held)) == ('active', {'user.grant'})
    assert json.loads(held['user.grant'])['refresh_token'] == 'refresh-1'


# ==== A fetch that read the row before its owner moved it to another mode ========================


def _serve_mode_grant(row_id, stale):
    """``serve_grant`` for a fetch that read a ``user``-mode row holding ``stale``, answered as :func:`_serve` is."""
    try:
        fields = {'credentialMode': 'user', 'user.grant': json.dumps(stale)}
        return 'served', json.loads(signin.serve_grant(row_id, ORG, fields, 'user.grant')['user.grant'])
    except (signin.SignInNeeded, signin.SignInUnavailable) as refused:
        return type(refused).__name__, None


def test_a_fetch_of_a_sign_in_moved_to_a_service_account_since_is_refused_for_now_and_marks_nothing(
    broker, tmp_path, monkeypatch
):
    """
    The fetch read the row in its ``user`` mode; its owner then moved it to a service account, whose key it holds.

    The row holds no grant because it needs none: it is never marked signed out, its key is kept, no broker asked.
    """
    _serve_types(monkeypatch, GOOGLE_MODES)
    key = '{"type": "service_account", "private_key": "pk-1"}'
    secret = {'serviceAccount.serviceAccountKey': key}
    backend, row_id = _file_keyring(tmp_path, secret, {'credentialMode': 'serviceAccount'})
    with _backend(backend):
        outcome, _served = _serve_mode_grant(row_id, _grant(expires_in=-60))

    assert outcome == 'SignInUnavailable'
    assert _held_after(backend, row_id) == ('active', secret)
    assert broker.requests == []


def test_a_user_mode_row_whose_grant_is_gone_still_needs_a_sign_in(broker, tmp_path, monkeypatch):
    """The fetch read a grant, then the person disconnected: the row, still in its ``user`` mode, is signed out."""
    _serve_types(monkeypatch, GOOGLE_MODES)
    backend, row_id = _file_keyring(tmp_path, {}, {'credentialMode': 'user'})
    with _backend(backend):
        outcome, _served = _serve_mode_grant(row_id, _grant(expires_in=-60))

    assert (broker.requests, _held_after(backend, row_id), outcome) == ([], ('auth_required', {}), 'SignInNeeded')


class _MovedAtTheMark(_Keyring):
    """
    A ``user``-mode row, revision 7, whose first marking write meets a write that landed before it.

    That write moved the row to a service account (revision 8), so the mark is refused as stale, as both keyrings
    refuse a write held to a revision the row no longer has; every read of the row is counted.
    """

    def __init__(self, grant):
        super().__init__(grant, fields={'credentialMode': 'user'}, path='user.grant')
        self.ref = dataclasses.replace(self.ref, revision='7')
        self.reads = 0
        self.held_to = []

    def get(self, row_id):
        self.reads += 1
        return super().get(row_id)

    def update(self, row_id, *, org_id, revision=None, **kwargs):
        self.held_to.append(revision)
        if len(self.held_to) == 1:
            # The owner's move lands between the read and the mark
            self.ref = dataclasses.replace(self.ref, fields={'credentialMode': 'serviceAccount'}, revision='8')
            raise RevisionStale('The account was written since this revision')
        return super().update(row_id, org_id=org_id, **kwargs)


def test_a_mark_refused_as_stale_reads_the_row_again_and_a_row_moved_meanwhile_is_left_unmarked(broker, monkeypatch):
    """The provider refuses the grant; the mark is held to the row just read, and a write since sends it back to read."""
    _serve_types(monkeypatch, GOOGLE_MODES)
    broker.answer = {'error': 'invalid_grant'}
    keyring = _MovedAtTheMark(_grant(expires_in=-60))
    held = keyring.sealed
    with _backend(keyring):
        outcome, _served = _serve_mode_grant('row-g', _grant(expires_in=-60))

    assert outcome == 'SignInUnavailable'
    # Held to the revision read; the row read again (the grant service's own read, then one per attempt)
    assert (keyring.held_to, keyring.reads) == (['7'], 3)
    assert (keyring.updates, keyring.sealed, keyring.ref.status) == ([], held, 'active')
    assert len(broker.requests) == 1
