# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_gcs fetches its Google connection's service account key when the pipeline starts and builds the client from it.

On the stand-in server: one fetch in beginGlobal, the key in the credentials
the client is built with and the key's project the client's, a refused fetch
fails beginGlobal, endGlobal closes the client, a bucket the connection does not list is refused before anything
is sent, and the node imports nothing of ``ai.credentials``. The client sends on a
session of the node's own, which takes no ``.netrc`` login, proxy or CA bundle
from the environment, nor does the token refresh under it; both are closed at
the end and on a failed start.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import requests
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_gcs'

#: The service account key of the node's connection, as the stand-in server serves it
KEY = {'type': 'service_account', 'project_id': 'acme', 'client_email': 'reader@acme.example'}  # gitleaks:allow

#: A key that names no project
NO_PROJECT_KEY = {'type': 'service_account', 'client_email': 'reader@acme.example'}  # gitleaks:allow

#: The buckets the connection lists: one by name, the rest by pattern
BUCKETS = ('docs', 'team-*')


class _Client:
    """Stand-in for google.cloud.storage.Client: records what it was built with and its close."""

    built: list = []

    #: What the constructor raises, or None
    failure = None

    def __init__(self, project=None, credentials=None, client_options=None, _http=None):
        if _Client.failure is not None:
            raise _Client.failure
        self.project = project
        self.credentials = credentials
        self.client_options = client_options
        # google-cloud-core keeps the session it is given and sends every request on it
        self._http = _http
        self.closed = False
        _Client.built.append(self)

    def bucket(self, name):
        raise AssertionError(f'bucket {name!r} reached the client')

    def close(self):
        self.closed = True


@pytest.fixture
def gcs(monkeypatch):
    """The node's IGlobal and IInstance modules; ``depends`` a no-op; the storage client and the key parse recorded."""
    from google.oauth2 import service_account

    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    for name in [name for name in sys.modules if name.startswith('nodes.tool_gcs')]:
        monkeypatch.delitem(sys.modules, name)
    node = SimpleNamespace(
        IGlobal=importlib.import_module('nodes.tool_gcs.IGlobal'),
        IInstance=importlib.import_module('nodes.tool_gcs.IInstance'),
        keys=[],
    )
    _Client.built = []
    monkeypatch.setattr(_Client, 'failure', None)
    monkeypatch.setattr(node.IGlobal.storage, 'Client', _Client)

    def parse(info, scopes=None):
        node.keys.append((info, scopes))
        return 'service-account-credentials'

    monkeypatch.setattr(service_account.Credentials, 'from_service_account_info', staticmethod(parse))
    return node


def _iglobal(gcs, monkeypatch, server):
    """An IGlobal whose ``self.server`` is ``server`` (the engine's property, shadowed on the class)."""
    monkeypatch.setattr(gcs.IGlobal.IGlobal, 'server', server)
    monkeypatch.setattr(gcs.IGlobal.IGlobal, 'config', {}, raising=False)
    return gcs.IGlobal.IGlobal()


def _server():
    return StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(KEY)}},
        scopes={'google': {'bucketName': list(BUCKETS)}},
    )


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(gcs, monkeypatch):
    server = _server()
    iglobal = _iglobal(gcs, monkeypatch, server)

    iglobal.beginGlobal()
    assert server.fetches == ['google'], 'one fetch, in beginGlobal'
    # KEY names no token_uri: Google's token endpoint is the one it signs in at
    assert gcs.keys == [
        (
            {**KEY, 'token_uri': 'https://oauth2.googleapis.com/token'},
            ['https://www.googleapis.com/auth/devstorage.read_only'],
        )
    ]
    [client] = _Client.built
    # The project is the one the connection's key names
    assert (client.project, client.credentials) == ('acme', 'service-account-credentials')
    assert client.client_options.api_endpoint == 'https://storage.googleapis.com'

    iglobal.endGlobal()
    assert client.closed and iglobal.client is None


@pytest.mark.parametrize(
    ('key', 'project'),
    [
        ({**KEY, 'project_id': '  globex  '}, 'globex'),
        ({'type': 'service_account', 'client_email': 'reader@acme.example'}, None),  # gitleaks:allow
        ({**KEY, 'project_id': ' '}, None),
    ],
    ids=['trimmed', 'no project_id', 'a blank project_id'],
)
def test_the_client_is_built_on_the_project_the_key_names_or_on_none(gcs, monkeypatch, key, project):
    """A key that names no project still starts the node: none of its calls needs one."""
    server = StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(key)}},
        scopes={'google': {'bucketName': list(BUCKETS)}},
    )
    iglobal = _iglobal(gcs, monkeypatch, server)
    iglobal.beginGlobal()
    try:
        [client] = _Client.built
        assert client.project == project
    finally:
        iglobal.endGlobal()


def _project_server(key=KEY, **fields):
    """The connection in its service account mode, ``fields`` (its Project ID) beside its key."""
    return StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(key), **fields}},
        scopes={'google': {'bucketName': list(BUCKETS)}},
    )


@pytest.mark.parametrize(
    ('key', 'project_id', 'project'),
    [
        (KEY, ' globex-data ', 'globex-data'),
        (NO_PROJECT_KEY, 'globex-data', 'globex-data'),
        (KEY, '', 'acme'),
        (KEY, '  ', 'acme'),
        (KEY, None, 'acme'),
    ],
    ids=['the connections over the keys', 'the connections when the key names none', 'empty', 'blank', 'null'],
)
def test_the_client_is_built_on_the_connections_project_id_else_the_keys(gcs, monkeypatch, key, project_id, project):
    """A key of project A on a connection whose Project ID is B builds the client on B; empty, on A."""
    iglobal = _iglobal(gcs, monkeypatch, _project_server(key, projectId=project_id))
    iglobal.beginGlobal()
    try:
        [client] = _Client.built
        assert client.project == project
    finally:
        iglobal.endGlobal()


@pytest.mark.parametrize('value', ['..', 'globex/data', 'projects/globex-data', 'Globex', '9globex', 'globex-'])
def test_a_project_id_that_is_not_a_google_project_id_is_refused_before_any_session(gcs, monkeypatch, value):
    iglobal = _iglobal(gcs, monkeypatch, _project_server(projectId=value))
    sessions = []
    monkeypatch.setattr(gcs.IGlobal, 'own_session', lambda *args: sessions.append(args))

    with pytest.raises(ValueError) as refused:
        iglobal.beginGlobal()

    assert str(refused.value) == (
        "Google Cloud Storage: the Google connection's Project ID (projectId) is not a Google Cloud project ID: give "
        '6 to 30 lowercase letters, digits and hyphens, starting with a letter and not ending with a hyphen, or leave '
        'it empty to use the project of the key'
    )
    assert (sessions, _Client.built) == ([], []), 'no session and no client is built'


class _Recorder(requests.adapters.BaseAdapter):
    """A transport that records what would be sent, and how, and answers 200: nothing leaves the test."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self.closed = False

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{}'
        response.request = request
        response.url = request.url
        return response

    def close(self):
        self.closed = True


class _Credentials:
    """The service account's credentials as the session uses them: a bearer token, and the refresh request given."""

    def __init__(self):
        self.refreshers = []

    def before_request(self, request, method, url, headers):
        self.refreshers.append(request)
        headers['authorization'] = 'Bearer node-token'


def _with_credentials(monkeypatch, credentials):
    """The key parses to ``credentials``."""
    from google.oauth2 import service_account

    monkeypatch.setattr(
        service_account.Credentials, 'from_service_account_info', staticmethod(lambda info, scopes=None: credentials)
    )


def _environment(monkeypatch, tmp_path):
    """What the engine's environment offers a session that trusts it: a .netrc login, proxies and CA bundles."""
    monkeypatch.setattr(requests.sessions, 'get_netrc_auth', lambda url, raise_errors=False: ('netrc-user', 'netrc-pw'))
    for name in ('HTTPS_PROXY', 'HTTP_PROXY'):
        # An address nothing answers on: a request through it fails
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('REQUESTS_CA_BUNDLE', 'SSL_CERT_FILE'):
        monkeypatch.setenv(name, str(tmp_path / 'no-such-bundle.pem'))


def test_the_client_sends_on_a_session_of_the_nodes_own_that_trusts_nothing_from_the_environment(gcs, monkeypatch):
    """
    Given no session, google-cloud-core builds one that reads the environment, and a refresh session under it;
    the node hands the client a session of its own that reads nothing from it.
    """
    from google.auth.transport.requests import AuthorizedSession

    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()
    try:
        [client] = _Client.built
        session = client._http
        assert isinstance(session, AuthorizedSession), 'the client was given a session of the node'
        assert session is iglobal.session
        refresh = session._auth_request.session
        for each in (session, refresh):
            assert each.trust_env is False
            assert each.cookies._policy.allowed_domains() == (), 'no cookie is kept'
    finally:
        iglobal.endGlobal()


def test_a_netrc_login_a_proxy_and_a_ca_bundle_from_the_environment_never_reach_a_request(gcs, monkeypatch, tmp_path):
    """
    The bearer token goes as it is, to Google directly, verified against the usual roots; the refresh too.

    requests reads ``.netrc`` (``get_netrc_auth``), ``HTTPS_PROXY``/``HTTP_PROXY`` and
    ``REQUESTS_CA_BUNDLE`` only for a session that trusts the environment, and a ``.netrc`` login is sent
    as a Basic header in place of the bearer. ``SSL_CERT_FILE`` is set too. Only the node's two sessions
    send anything.
    """
    credentials = _Credentials()
    _with_credentials(monkeypatch, credentials)
    _environment(monkeypatch, tmp_path)
    # Every requests session that sends, whichever it is
    senders = []
    real_send = requests.Session.send

    def send(self, request, **kwargs):
        senders.append(self)
        return real_send(self, request, **kwargs)

    monkeypatch.setattr(requests.Session, 'send', send)
    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()
    try:
        [client] = _Client.built
        api, token = _Recorder(), _Recorder()
        client._http.mount('https://', api)

        client._http.request('GET', 'https://storage.googleapis.com/storage/v1/b/docs/o')

        [(request, sent)] = api.sent
        assert request.headers['authorization'] == 'Bearer node-token'
        assert not sent['proxies'], 'no proxy from the environment'
        assert sent['verify'] is True, 'no CA bundle from the environment'

        # The refresh request the credentials were handed sends on the node's refresh session
        [refresher] = credentials.refreshers
        # google-auth hands the request on with the call's timeout bound (functools.partial), the timeout
        # defaulting to a value (google/auth/transport/requests.py:687, :730-734)
        refresh_request = getattr(refresher, 'func', refresher)
        refresh_request.session.mount('https://', token)
        refresher(url='https://oauth2.googleapis.com/token', method='POST', body=b'assertion=signed')

        [(request, sent)] = token.sent
        assert 'authorization' not in {name.lower() for name in request.headers}, 'no .netrc login'
        assert not sent['proxies'] and sent['verify'] is True

        assert senders == [client._http, refresh_request.session], 'only the node sessions sent'
    finally:
        iglobal.endGlobal()


def _watched_sessions(gcs, monkeypatch):
    """The node's sessions as it builds them, each with a transport that records its close."""
    built = []
    real = gcs.IGlobal.own_session

    def own_session(credentials, *args):
        session = real(credentials, *args)
        watched = (_Recorder(), _Recorder())
        session.mount('https://', watched[0])
        session._auth_request.session.mount('https://', watched[1])
        built.append(watched)
        return session

    monkeypatch.setattr(gcs.IGlobal, 'own_session', own_session)
    return built


def test_the_bucket_calls_and_the_token_refresh_both_take_the_operators_proxy_and_ca(gcs, monkeypatch, tmp_path):
    """With an operator proxy and CA set at the server, both sessions send by that proxy and verify with that CA."""
    from ai.common.utils.outbound import Outbound, set_current

    _with_credentials(monkeypatch, _Credentials())
    set_current(Outbound(proxy='http://proxy.corp.example:3128', ca_pem='-----BEGIN CERTIFICATE-----\n'))
    try:
        iglobal = _iglobal(gcs, monkeypatch, _server())
        iglobal.beginGlobal()
        try:
            [client] = _Client.built
            data = client._http
            refresh = data._auth_request.session
            for session in (data, refresh):
                assert session.proxies == {
                    'http': 'http://proxy.corp.example:3128',
                    'https': 'http://proxy.corp.example:3128',
                }
                assert isinstance(session.verify, str) and Path(session.verify).is_file()
                assert session.trust_env is False
        finally:
            iglobal.endGlobal()
    finally:
        set_current(None)


def test_without_an_operator_setting_both_sessions_go_direct_and_verify_with_the_usual_roots(gcs, monkeypatch):
    """No operator proxy or CA: no proxy on either session, and requests' own verification."""
    _with_credentials(monkeypatch, _Credentials())
    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()
    try:
        [client] = _Client.built
        for session in (client._http, client._http._auth_request.session):
            assert not session.proxies and session.verify is True
    finally:
        iglobal.endGlobal()


def test_a_custom_endpoints_ca_is_trusted_by_both_sessions_beside_the_usual_roots_and_its_file_removed_at_the_end(
    gcs, monkeypatch
):
    """With a Custom endpoint both sessions verify with certifi's roots and the connection's CA; without, as before."""
    import ssl

    from test._operator_ca import common_names, private_ca

    _with_credentials(monkeypatch, _Credentials())
    ca = private_ca('Cloud Storage connection test CA')
    fields = {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(KEY), 'storageCaCertificate': ca}

    iglobal = _iglobal(
        gcs, monkeypatch, StandInServer({'google': {**fields, 'storageEndpoint': 'https://gcs.corp.example'}})
    )
    iglobal.beginGlobal()
    [client] = _Client.built
    data, refresh = client._http, client._http._auth_request.session
    path = data.verify
    assert refresh.verify == path and Path(path).is_file()
    trusted = common_names(ssl.create_default_context(cafile=path))
    assert 'Cloud Storage connection test CA' in trusted and len(trusted) > 1
    iglobal.endGlobal()
    assert not Path(path).exists(), 'the CA file outlived the node'

    # Cloud Storage's own API: the CA is not used, and both sessions keep requests' own verification
    iglobal = _iglobal(gcs, monkeypatch, StandInServer({'google': fields}))
    iglobal.beginGlobal()
    try:
        session = _Client.built[-1]._http
        assert session.verify is True and session._auth_request.session.verify is True
    finally:
        iglobal.endGlobal()


def test_end_global_closes_the_session_and_its_refresh_session(gcs, monkeypatch):
    """The end (endGlobal) closes the node's session and the refresh session under it."""
    built = _watched_sessions(gcs, monkeypatch)
    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()

    iglobal.endGlobal()

    [(session, refresh)] = built
    assert session.closed and refresh.closed
    assert iglobal.session is None


def test_a_start_that_fails_building_the_client_closes_the_session(gcs, monkeypatch):
    """A start that fails building the client closes both sessions: the engine calls no endGlobal after it."""
    built = _watched_sessions(gcs, monkeypatch)
    monkeypatch.setattr(_Client, 'failure', ValueError('the universe domain does not match'))
    iglobal = _iglobal(gcs, monkeypatch, _server())

    with pytest.raises(ValueError):
        iglobal.beginGlobal()

    [(session, refresh)] = built
    assert session.closed and refresh.closed
    assert iglobal.client is None and iglobal.session is None


def test_a_key_saved_without_token_uri_signs_in_at_googles_token_endpoint(gcs, monkeypatch):
    """The real key parse requires token_uri; a key that names its own keeps it."""
    from google.oauth2 import service_account

    def parse(info, scopes=None):
        # As google-auth's own parse: a key without token_uri is refused
        if not info.get('token_uri'):
            raise ValueError('Service account info was not in the expected format, missing fields token_uri.')
        gcs.keys.append(info)
        return 'service-account-credentials'

    monkeypatch.setattr(service_account.Credentials, 'from_service_account_info', staticmethod(parse))
    for key, expected in (
        (KEY, 'https://oauth2.googleapis.com/token'),
        ({**KEY, 'token_uri': 'https://oauth2.example/token'}, 'https://oauth2.example/token'),
    ):
        server = StandInServer(
            {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(key)}},
            scopes={'google': {'bucketName': list(BUCKETS)}},
        )
        iglobal = _iglobal(gcs, monkeypatch, server)
        iglobal.beginGlobal()
        try:
            assert gcs.keys[-1]['token_uri'] == expected
        finally:
            iglobal.endGlobal()


def test_a_refused_fetch_fails_begin_global(gcs, monkeypatch):
    server = _server()
    server.refuse('google', 'not_chosen', 'No connection is chosen for this node')
    iglobal = _iglobal(gcs, monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert _Client.built == []


def test_the_list_is_read_by_the_one_rule_every_connections_list_is_read_by(gcs, monkeypatch):
    """
    The node admits a bucket exactly where the server would admit it, not by a grammar of its own.

    fnmatch's classes are not the shared grammar's: a cross-kind range and a POSIX-style negation
    are no pattern at all and name nothing, and ``*`` names a bucket rather than any text.
    """
    from rocketlib.testing.credentials import StandInServer

    listed = ['docs', 'logs-*', 'bucket[A-z]', 'bucket[^0-9]']
    server = StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(KEY)}},
        scopes={'google': {'bucketName': listed}},
    )
    iglobal = _iglobal(gcs, monkeypatch, server)
    iglobal.beginGlobal()
    try:
        assert iglobal.may_read('docs') is True
        assert iglobal.may_read('logs-2026') is True
        assert iglobal.may_read('bucketx') is False, 'a cross-kind range is not a pattern of this grammar'
        assert iglobal.may_read('bucket1') is False, 'a POSIX negation is not this grammar either'
        assert iglobal.may_read('') is False, 'no bucket is named by no name'
        assert iglobal.may_read('logs-*') is False, 'a pattern is a list entry, never a bucket a call names'
    finally:
        iglobal.endGlobal()


def test_a_name_that_is_not_a_bucket_name_is_refused_before_the_list_is_read(gcs, monkeypatch):
    """
    The SDK writes a bucket name into the request path as it is given, so the name must be one.

    A URL ends at its first "#": with a list holding "*-public", the name "secret#-public" would
    be admitted (it ends in "-public") and the request would read the bucket "secret", which the
    list does not cover. Nothing of the sort is a Cloud Storage name, so it is refused here.
    """
    from rocketlib.testing.credentials import StandInServer

    server = StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(KEY)}},
        scopes={'google': {'bucketName': ['*-public', '*']}},
    )
    iglobal = _iglobal(gcs, monkeypatch, server)
    iglobal.beginGlobal()
    try:
        assert iglobal.may_read('docs-public') is True
        for name in ('secret#-public', 'other/../docs-public', 'docs public', 'Docs-Public', 'a', ''):
            assert iglobal.may_read(name) is False, name

        # The lengths are Cloud Storage's own: 63 for a plain name, 222 for a domain-named bucket
        # (one holding dots), whose every dot-separated component is itself at most 63
        dotted = '.'.join(['a' * 24] * 4)  # 99 characters, four components
        assert len(dotted) == 99 and iglobal.may_read(dotted) is True
        assert iglobal.may_read('b' * 63) is True
        assert iglobal.may_read('b' * 64) is False
        assert iglobal.may_read('.'.join(['c' * 64] * 2)) is False, 'a component longer than 63'
        assert iglobal.may_read('.'.join(['d' * 36] * 7)) is False, '258 characters, past 222'
    finally:
        iglobal.endGlobal()


def test_a_bucket_the_connection_does_not_list_is_refused_before_anything_is_sent(gcs, monkeypatch):
    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()
    try:
        assert [iglobal.may_read(b) for b in ('docs', 'team-a', 'other', 'docsx')] == [True, True, False, False]

        instance = object.__new__(gcs.IInstance.IInstance)
        instance.IGlobal = iglobal
        monkeypatch.setattr(
            gcs.IInstance.IInstance,
            'settings',
            SimpleNamespace(bucketName='other', prefix='', maxDownloadBytes=100),
            raising=False,
        )
        # _Client.bucket raises: a refusal that reached the client would fail the test
        assert instance.list_files({}) == ["Error: Bucket 'other' is not one this connection may read."]
        assert instance.download_file({'file_name': 'a.txt'}) == {
            'error': "Bucket 'other' is not one this connection may read."
        }
    finally:
        iglobal.endGlobal()


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE.glob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


def test_a_call_naming_no_bucket_reads_the_one_the_connection_allows(gcs, monkeypatch):
    from rocketlib.testing.credentials import StandInServer

    one = StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(KEY)}},
        scopes={'google': {'bucketName': ['docs']}},
    )
    iglobal = _iglobal(gcs, monkeypatch, one)
    iglobal.beginGlobal()
    try:
        assert iglobal.only_bucket() == 'docs'
    finally:
        iglobal.endGlobal()

    # Several, or a pattern: no one bucket to take
    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()
    try:
        assert iglobal.only_bucket() is None
    finally:
        iglobal.endGlobal()
