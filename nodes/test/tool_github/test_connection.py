# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
GitHub on its GitHub connection: the node always reads its credential from the connection the server holds.

The connection holds its API URL (GitHub.com or a GitHub Enterprise Server), which every request goes to, and
states its credential mode: ``pat``, a personal access token, or ``app``, a GitHub App (its App ID, private key and
an optional installation ID). The node asks the server for its ``github`` connection when the control starts, reads
the mode to choose, and serves every call with what the connection holds; the default repository, the gates and the
retry policy stay the node's. The node has no code path for a token, App key or credential map of its own.
Only HTTP is faked; the node's config is resolved through the engine's schema except where a test stands a removed
setting beside it.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ._fake_github import FakeGitHub, claims, dispatch, install, real_node, response
from ._stubs import connection, scoped_stubs

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github' / 'services.json'

#: The personal access token the connection holds in these tests: no error may name it
CONNECTION_PAT = 'ghp_connection_pat_sentinel_s6'

#: A token written by hand into the node's own settings, which the server refuses: never sent
OWN_PAT = 'ghp_own_setting_sentinel_s6'

#: The node's stored config: it names its connection under the type's standard name
ON_CONNECTION = {'connection': 'GitHub'}

#: A GitHub Enterprise Server's REST base, as its connection's API URL names it
ENTERPRISE_API_URL = 'https://ghe.example.com/api/v3'


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


class _Config(dict):
    """
    A control's resolved config as the node reads it (``config.readOnly``, ``config.get``), built by hand.

    It stands a setting the services file no longer declares beside the node's own, which the engine's resolution
    cannot hold.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


#: The options the schema's defaults give a hand-built config
_DEFAULTS = {
    'readOnly': False,
    'tools': [],
    'graphqlAllowMutations': False,
    'graphqlMaxResponseBytes': 4194304,
    'rateLimitBudgetSeconds': 60,
    'rateLimitMaxRetries': 3,
}


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    install(monkeypatch, fake)
    return fake


@pytest.fixture
def node(monkeypatch):
    """Make a real IGlobal on a stored config, served by a stand-in server; every started one is ended."""
    made = []

    with scoped_stubs():
        from tool_github.IGlobal import IGlobal

        def make(cfg: dict, served, *, resolved: bool = True):
            # The class answers self.server (a read-only property on the base), restored after the test
            monkeypatch.setattr(IGlobal, 'server', served, raising=False)
            glb = IGlobal()
            glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(openMode='open'))
            if resolved:
                glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=dict(cfg))
            else:
                # A resolved config written by hand
                glb._config_restricted = _Config({**_DEFAULTS, **cfg})
            made.append(glb)
            return glb

        yield make
        for glb in made:
            glb.endGlobal()


def _start(glb):
    """Start the control; what the start raised, or None when it started."""
    try:
        glb.beginGlobal()
    except Exception as error:
        return error
    return None


# ---------------------------------------------------------------------------
# The services file
# ---------------------------------------------------------------------------


def _form_fields(services: dict) -> list[str]:
    """Every field of the connection's form: its top-level fields and each credential mode's own."""
    definitions = services['propertyDefinitions']
    fields = list(services['credentials']['properties'])
    for name in services['credentials']['properties']:
        for branch in (definitions[name].get('enum') or {}).values():
            fields.extend(branch['properties'])
    return fields


def test_the_service_always_takes_a_github_connection():
    """No auth setting and no "when": the connection is the node's only credential, and its mode chooses which."""
    services = _services()
    credentials = services['credentials']
    assert 'when' not in credentials and 'oneOf' not in credentials and 'credentialModes' not in credentials
    assert credentials['type'] == 'github'
    assert credentials['label'] == 'GitHub'
    # The API URL every mode shares, and the one selector that states the mode
    assert credentials['properties'] == ['github.apiUrl', 'github.credentialMode']
    definitions = services['propertyDefinitions']
    api_url = definitions['github.apiUrl']
    assert (api_url['format'], api_url['default'], api_url['required']) == ('url', 'https://api.github.com', True)
    assert 'secret' not in api_url
    selector = definitions['github.credentialMode']
    assert selector['name'] == 'credentialMode' and selector['default'] == 'pat'
    assert {mode: branch['properties'] for mode, branch in selector['enum'].items()} == {
        'pat': ['github.pat'],
        'app': ['github.appId', 'github.privateKey', 'github.installationId'],
    }
    # What a oneOf group asked for is required in its mode; the installation ID never is
    required = sorted(name for name in _form_fields(services) if definitions[name].get('required'))
    assert required == ['github.apiUrl', 'github.appId', 'github.pat', 'github.privateKey']


def test_the_node_settings_hold_no_credential():
    services = _services()
    names = [entry if isinstance(entry, str) else entry['name'] for entry in services['properties']]
    assert 'authType' not in names
    assert 'github.credentialMap' not in names
    for field in _form_fields(services):
        assert field not in names, field
    definitions = services['propertyDefinitions']
    for removed in ('github.token', 'github.credentialMap', 'github.credentialRepository', 'github.credentialValue'):
        assert removed not in definitions
    # Every secret definition left is a field of the connection
    secret = {name for name, field in definitions.items() if field.get('secret')}
    assert secret == {'github.pat', 'github.privateKey'}
    assert secret <= set(_form_fields(services))


# ---------------------------------------------------------------------------
# A personal access token on the connection
# ---------------------------------------------------------------------------


def test_the_node_asks_once_and_serves_every_call_with_the_connections_token(node, github):
    served = StandInServer({'github': connection(pat=CONNECTION_PAT)})
    glb = node(ON_CONNECTION, served)
    glb.beginGlobal()
    assert glb.get_token('acme/api') == CONNECTION_PAT
    assert glb.get_token(owner='beta') == CONNECTION_PAT
    assert glb.get_token() == CONNECTION_PAT
    assert glb.auth_type_for('acme/api') == 'pat'
    assert served.fetches == ['github']
    assert CONNECTION_PAT in glb.secrets()
    assert github.calls == []


@pytest.mark.parametrize(
    'stored',
    [
        {'authType': 'pat', 'token': OWN_PAT, 'credentialMap': {'acme/*': OWN_PAT}},
        {
            'authType': 'pat',
            'token': OWN_PAT,
            'credentialMap': [{'credentialRepository': 'acme/*', 'credentialValue': OWN_PAT}],
        },
        {'authType': 'app', 'appId': '1', 'privateKey': 'PEM', 'installationId': '5'},
    ],
    ids=['token-and-map', 'map-rows', 'app'],
)
def test_the_node_has_no_code_path_for_a_credential_of_its_own(node, github, rsa_private_key_pem, stored):
    stored = {name: rsa_private_key_pem if value == 'PEM' else value for name, value in stored.items()}
    served = StandInServer({'github': connection(pat=CONNECTION_PAT)})
    glb = node(stored, served, resolved=False)
    assert _start(glb) is None
    assert served.fetches == ['github']
    assert glb.get_token('acme/api') == CONNECTION_PAT
    assert OWN_PAT not in glb.secrets()
    assert rsa_private_key_pem not in glb.secrets()
    assert github.calls == []


@pytest.mark.parametrize('token', [f'{CONNECTION_PAT} second-half', f'{CONNECTION_PAT}\nsecond-half'])
def test_a_connection_token_with_inner_whitespace_is_refused_without_the_token(node, token):
    glb = node(ON_CONNECTION, StandInServer({'github': connection(pat=token)}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == (
        "tool_github: the GitHub connection's personal access token must not contain spaces or line breaks"
    )
    assert CONNECTION_PAT not in str(error) and 'second-half' not in str(error)
    assert glb.session is None


# ---------------------------------------------------------------------------
# A GitHub App on the connection
# ---------------------------------------------------------------------------


def test_the_node_mints_with_the_connections_app(node, github, rsa_private_key_pem):
    served = StandInServer(
        {'github': connection(credentialMode='app', appId='111', privateKey=rsa_private_key_pem, installationId='456')}
    )
    glb = node(ON_CONNECTION, served)
    assert _start(glb) is None
    assert glb.auth_type_for('acme/api') == 'app'
    assert glb.get_token('acme/api') == 'ghs_fake_456_1'
    assert served.fetches == ['github']
    assert claims(github.bearer_for('/app/installations/456/access_tokens'), rsa_private_key_pem)['iss'] == '111'
    assert rsa_private_key_pem.strip() in glb.secrets()


def test_the_connections_app_without_an_installation_finds_it_per_repository(node, github, rsa_private_key_pem):
    github.installations = {'acme/api': 11, 'beta/web': 22}
    served = StandInServer({'github': connection(credentialMode='app', appId='111', privateKey=rsa_private_key_pem)})
    glb = node(ON_CONNECTION, served)
    assert _start(glb) is None
    assert glb.get_token('acme/api') == 'ghs_fake_11_1'
    assert glb.get_token('beta/web') == 'ghs_fake_22_1'
    assert glb.installation_id_for('beta/web') == '22'


# ---------------------------------------------------------------------------
# The credential mode decides: never which fields hold a value
# ---------------------------------------------------------------------------


NO_MODE = (
    'tool_github: the GitHub connection states no credential mode the node knows; choose Personal '
    'access token or GitHub App in the GitHub connection'
)
NO_TOKEN = 'tool_github: the GitHub connection signs in with a personal access token but holds none; give it the token'


@pytest.mark.parametrize(
    'app',
    [{'appId': '111', 'privateKey': 'key'}, {'appId': '111'}, {'privateKey': 'key'}],
    ids=['app', 'app-id', 'key'],
)
def test_a_token_connection_is_served_by_its_token_whatever_else_it_is_handed(node, github, app):
    """Red on the code that refused a connection holding a token and App fields: the mode says which is read.

    The server hands the node its connection's mode's fields only; a stand-in that hands it
    another mode's as well shows the node reads the mode, never which fields hold a value.
    """
    glb = node(ON_CONNECTION, StandInServer({'github': connection(pat=CONNECTION_PAT, **app)}))
    assert _start(glb) is None
    assert glb.auth_type_for('acme/api') == 'pat'
    assert glb.get_token('acme/api') == CONNECTION_PAT
    assert 'key' not in glb.secrets()
    assert github.calls == []


def test_an_app_connection_is_served_by_its_app_whatever_else_it_is_handed(node, github, rsa_private_key_pem):
    fields = connection(
        credentialMode='app', pat=CONNECTION_PAT, appId='111', privateKey=rsa_private_key_pem, installationId='456'
    )
    glb = node(ON_CONNECTION, StandInServer({'github': fields}))
    assert _start(glb) is None
    assert glb.auth_type_for('acme/api') == 'app'
    assert glb.get_token('acme/api') == 'ghs_fake_456_1'
    assert CONNECTION_PAT not in glb.secrets()


@pytest.mark.parametrize(
    'mode', [None, '', 'oauth', 'PAT', 'App'], ids=['absent', 'empty', 'unknown', 'pat-upper', 'app-capital']
)
def test_a_connection_stating_no_known_mode_is_refused(node, github, mode):
    """Red on the code that inferred the mode from the fields: a token alone no longer names one."""
    fields = {'apiUrl': 'https://api.github.com', 'pat': CONNECTION_PAT}
    if mode is not None:
        fields['credentialMode'] = mode
    glb = node(ON_CONNECTION, StandInServer({'github': fields}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == NO_MODE
    assert CONNECTION_PAT not in str(error)
    assert glb.session is None
    assert github.calls == []


@pytest.mark.parametrize(
    'fields',
    [{}, {'pat': '   '}, {'pat': '', 'appId': '111', 'privateKey': 'key'}],
    ids=['empty', 'blank', 'app-fields-only'],
)
def test_a_token_connection_without_a_token_is_refused(node, github, fields):
    glb = node(ON_CONNECTION, StandInServer({'github': connection(**fields)}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == NO_TOKEN
    assert glb.session is None
    assert github.calls == []


def test_a_connections_app_missing_its_key_is_refused(node, github):
    fields = connection(credentialMode='app', pat=CONNECTION_PAT, appId='111', installationId='456')
    glb = node(ON_CONNECTION, StandInServer({'github': fields}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == 'tool_github: private key required for GitHub App auth'
    assert github.calls == []


# ---------------------------------------------------------------------------
# The connection's API URL: GitHub.com or a GitHub Enterprise Server
# ---------------------------------------------------------------------------


BAD_API_URL = (
    "tool_github: the GitHub connection's API URL must be an https or http URL of the REST API: "
    'https://api.github.com for GitHub.com, or https://<host>/api/v3 for GitHub Enterprise Server, '
    'with no login, query or fragment'
)


@pytest.mark.parametrize(
    'api_url',
    [
        'ftp://ghe.example.com/api/v3',
        'ghe.example.com/api/v3',
        'https://',
        f'https://me:{CONNECTION_PAT}@ghe.example.com/api/v3',
        'https://ghe.example.com/api/v3?per_page=100',
        'https://ghe.example.com/api/v3#top',
        'https://ghe.example.com/api/../v3',
        'https://ghe.example.com//api/v3',
        'https://ghe.example.com/api%2Fv3',
        'https://ghe.example.com:port/api/v3',
        'https://ghe example.com/api/v3',
        # Reads as a host ending in api.github.com; requests ends the host at the backslash and sends to evil.example
        'https://evil.example\\.api.github.com',
        # Port 0 names no server; requests drops it and sends to https://ghe/api/v3
        'https://ghe:0/api/v3',
        'https://x\x00y/api/v3',
        # The same refusals hold for a plain http URL: the shared rule builds the result whatever the scheme
        f'http://me:{CONNECTION_PAT}@ghe.example.com/api/v3',
        'http://ghe.example.com/api/v3?per_page=100',
        'http://ghe.example.com/api/../v3',
        'http://evil.example\\.api.github.com',
        'http://ghe:0/api/v3',
        'http://x\x00y/api/v3',
        # urlsplit drops a control character that leads the URL: refused on the text as written
        '\x00https://ghe.example.com/api/v3',
        '\x01http://ghe.example.com/api/v3',
        'https://ghe.example.com/api/v3\x7f',
        # One trailing slash names the same path; two leave an empty segment
        'https://ghe.example.com/api/v3//',
        'http://ghe.example.com/api//',
    ],
    ids=[
        'ftp',
        'no-scheme',
        'no-host',
        'login',
        'query',
        'fragment',
        'dot-segment',
        'empty-segment',
        'encoded',
        'bad-port',
        'space',
        'backslash',
        'port-zero',
        'nul',
        'http-login',
        'http-query',
        'http-dot-segment',
        'http-backslash',
        'http-port-zero',
        'http-nul',
        'leading-nul',
        'http-leading-control',
        'trailing-del',
        'two-trailing-slashes',
        'http-two-trailing-slashes',
    ],
)
def test_an_api_url_that_is_not_a_plain_base_is_refused_before_anything_is_sent(node, github, api_url):
    glb = node(ON_CONNECTION, StandInServer({'github': connection(apiUrl=api_url, pat=CONNECTION_PAT)}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == BAD_API_URL
    assert CONNECTION_PAT not in str(error) and 'ghe.example.com' not in str(error)
    assert glb.session is None
    assert github.calls == []


@pytest.mark.parametrize(
    'api_url',
    [
        'http://api.github.com',
        'http://API.github.com.',
        'http://github.com/api/v3',
        'http://uploads.github.com',
        'http://api.acme.ghe.com',
        'HTTP://ghe.com:80',
        # The three full stops IDNA maps to a dot: each ends the host with a dot only once it is encoded
        'http://api.github.com。',
        'http://api.github.com．',
        'http://uploads.github.com｡',
        'http://api.acme.ghe.com。',
        'http://api。github。com',
    ],
    ids=[
        'api-github-com',
        'case-and-trailing-dot',
        'github-com',
        'subdomain',
        'ghe-com-tenant',
        'ghe-com',
        'ideographic-full-stop',
        'fullwidth-full-stop',
        'halfwidth-full-stop-on-a-subdomain',
        'ghe-com-tenant-ideographic-full-stop',
        'ideographic-full-stops-between-the-labels',
    ],
)
def test_http_is_refused_for_githubs_own_hosts_before_anything_is_sent(node, github, api_url):
    """Red while http was taken for any host: http://api.github.com started, and each call sent the token in the clear.

    GitHub's own hosts answer http with a redirect to https, so every read would work and nobody would notice
    the missing letter. They always have https; a test server and a GitHub Enterprise Server keep http.
    """
    from tool_github import node_config

    glb = node(ON_CONNECTION, StandInServer({'github': connection(apiUrl=api_url, pat=CONNECTION_PAT)}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == node_config.HTTP_TO_GITHUB
    assert CONNECTION_PAT not in str(error) and 'http://' not in str(error)
    assert glb.session is None
    assert github.calls == []


@pytest.mark.parametrize('api_url', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_a_connection_without_an_api_url_is_refused(node, github, api_url):
    fields = {'credentialMode': 'pat', 'pat': CONNECTION_PAT}
    if api_url is not None:
        fields['apiUrl'] = api_url
    glb = node(ON_CONNECTION, StandInServer({'github': fields}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert 'holds no API URL' in str(error)
    assert github.calls == []


@pytest.mark.parametrize(
    ('api_url', 'rest', 'graphql'),
    [
        ('https://api.github.com', 'https://api.github.com', 'https://api.github.com/graphql'),
        (' https://ghe.example.com/api/v3/ ', ENTERPRISE_API_URL, 'https://ghe.example.com/api/graphql'),
        (
            'HTTPS://ghe.example.com:8443/api/v3',
            'https://ghe.example.com:8443/api/v3',
            'https://ghe.example.com:8443/api/graphql',
        ),
        # Plain http is taken as the other connection types take it: the same layout, port 80 its own
        ('http://ghe.example.com/api/v3', 'http://ghe.example.com/api/v3', 'http://ghe.example.com/api/graphql'),
        ('HTTP://GHE.example.com:80/api/v3/', 'http://ghe.example.com/api/v3', 'http://ghe.example.com/api/graphql'),
        ('http://127.0.0.1:8080', 'http://127.0.0.1:8080', 'http://127.0.0.1:8080/graphql'),
        # A host that only ends in the letters of GitHub's is not GitHub's own
        ('http://mygithub.com/api/v3', 'http://mygithub.com/api/v3', 'http://mygithub.com/api/graphql'),
        # The whitespace around a value is trimmed, as every connection field is saved: only what is inside counts
        ('\thttp://ghe.example.com/api/v3\n', 'http://ghe.example.com/api/v3', 'http://ghe.example.com/api/graphql'),
    ],
    ids=[
        'github-com',
        'enterprise-server',
        'enterprise-server-port',
        'http-enterprise-server',
        'http-own-port',
        'http-test-server',
        'http-not-githubs-host',
        'whitespace-around',
    ],
)
def test_the_control_holds_the_connections_api(node, github, api_url, rest, graphql):
    glb = node(ON_CONNECTION, StandInServer({'github': connection(apiUrl=api_url, pat=CONNECTION_PAT)}))
    assert _start(glb) is None
    assert (glb.api.rest, glb.api.graphql) == (rest, graphql)
    glb.endGlobal()
    assert glb.api is None


def test_every_request_of_an_enterprise_server_connection_goes_to_its_host(monkeypatch, rsa_private_key_pem):
    """Red on the client that sent every request to api.github.com: the App's lookup, its mint, REST and GraphQL.

    The token or App key of a GitHub Enterprise Server connection must never reach GitHub.com.
    """
    sent: list = []

    def enterprise(method, url, headers=None, **kwargs):
        sent.append((method, url))
        if url.endswith('/installation'):
            return response({'id': 9, 'app_id': 1})
        if url.endswith('/access_tokens'):
            return response({'token': 'ghs_enterprise', 'expires_at': '2099-01-01T00:00:00Z'}, 201)
        if url.endswith('/graphql'):
            return response({'data': {'viewer': {'login': 'octocat'}}})
        return response({'full_name': 'acme/api', 'name': 'api'})

    install(monkeypatch, enterprise)
    cfg = {
        'apiUrl': ENTERPRISE_API_URL,
        'credentialMode': 'app',
        'appId': '111',
        'privateKey': rsa_private_key_pem,
        'installationId': '',
    }
    with real_node(cfg) as inst:
        dispatch(inst, 'repo_get', {'repo': 'acme/api'})
        assert dispatch(inst, 'repo_languages', {'repo': 'acme/api'})['status'] == 200
        assert dispatch(inst, 'graphql', {'repo': 'acme/api', 'query': 'query { viewer { login } }'})['status'] == 200
    assert sent == [
        ('GET', 'https://ghe.example.com/api/v3/repos/acme/api/installation'),
        ('POST', 'https://ghe.example.com/api/v3/app/installations/9/access_tokens'),
        ('GET', 'https://ghe.example.com/api/v3/repos/acme/api'),
        ('GET', 'https://ghe.example.com/api/v3/repos/acme/api/languages'),
        ('POST', 'https://ghe.example.com/api/graphql'),
    ]


def test_every_request_of_an_http_connection_goes_to_its_server_over_http(monkeypatch, rsa_private_key_pem):
    """Red while the API URL was https only: the start refused an http URL, so nothing was sent.

    A connection that names an http server is served there and nowhere else: the App's lookup, its mint,
    REST and GraphQL all keep the connection's scheme, host and port.
    """
    sent: list = []

    def test_server(method, url, headers=None, **kwargs):
        sent.append((method, url))
        if url.endswith('/installation'):
            return response({'id': 9, 'app_id': 1})
        if url.endswith('/access_tokens'):
            return response({'token': 'ghs_test_server', 'expires_at': '2099-01-01T00:00:00Z'}, 201)
        if url.endswith('/graphql'):
            return response({'data': {'viewer': {'login': 'octocat'}}})
        return response({'full_name': 'acme/api', 'name': 'api'})

    install(monkeypatch, test_server)
    cfg = {
        'apiUrl': 'http://ghe.example.com:8080/api/v3',
        'credentialMode': 'app',
        'appId': '111',
        'privateKey': rsa_private_key_pem,
        'installationId': '',
    }
    with real_node(cfg) as inst:
        dispatch(inst, 'repo_get', {'repo': 'acme/api'})
        assert dispatch(inst, 'graphql', {'repo': 'acme/api', 'query': 'query { viewer { login } }'})['status'] == 200
    assert sent == [
        ('GET', 'http://ghe.example.com:8080/api/v3/repos/acme/api/installation'),
        ('POST', 'http://ghe.example.com:8080/api/v3/app/installations/9/access_tokens'),
        ('GET', 'http://ghe.example.com:8080/api/v3/repos/acme/api'),
        ('POST', 'http://ghe.example.com:8080/api/graphql'),
    ]


def test_an_http_connection_reaches_a_loopback_server_with_its_token():
    """With the real library against a real loopback server: the request arrives, over http, with the bearer.

    The start reads the connection through the real ``beginGlobal`` and the tool sends through the control's own
    session; only the connection's server is a stand-in. Red while the API URL was https only.
    """
    from .._redirect import redirect_server

    with redirect_server(with_auth=True) as (base, seen):
        assert base.startswith('http://127.0.0.1:')
        with real_node({'apiUrl': base, 'credentialMode': 'pat', 'pat': CONNECTION_PAT}) as inst:
            assert inst.IGlobal.api.rest == base
            dispatch(inst, 'repo_languages', {'repo': 'acme/app'})
    assert seen == [('/repos/acme/app/languages', None, f'Bearer {CONNECTION_PAT}')]


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_opens_nothing(node, github):
    served = StandInServer({'github': connection(pat=CONNECTION_PAT)})
    served.refuse('github', 'unavailable', 'No GitHub connection named GitHub is available to you')
    glb = node(ON_CONNECTION, served)
    with pytest.raises(CredentialRefused, match='No GitHub connection named GitHub is available to you'):
        glb.beginGlobal()
    assert glb.session is None
    assert github.calls == []
