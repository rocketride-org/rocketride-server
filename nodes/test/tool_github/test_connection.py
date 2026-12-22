# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
GitHub on its GitHub connection: the node always reads its credential from the connection the server holds.

The connection holds a personal access token, or a GitHub App (its App ID, private key and an optional
installation ID), never both. The node asks the server for its ``github`` connection when the control starts and
serves every call with what the connection holds; the default repository, the gates and the retry policy stay the
node's. The node has no code path for a token, App key or credential map of its own.
Only HTTP is faked; the node's config is resolved through the engine's schema except where a test stands a removed
setting beside it.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ._fake_github import FakeGitHub, claims, install
from ._stubs import scoped_stubs

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github' / 'services.json'

#: The personal access token the connection holds in these tests: no error may name it
CONNECTION_PAT = 'ghp_connection_pat_sentinel_s6'

#: A token written by hand into the node's own settings, which the server refuses: never sent
OWN_PAT = 'ghp_own_setting_sentinel_s6'

#: The node's stored config: it names its connection under the type's standard name
ON_CONNECTION = {'connection': 'GitHub'}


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


def test_the_service_always_takes_a_github_connection():
    """No auth selector and no "when": the connection is the node's only credential."""
    credentials = _services()['credentials']
    assert 'when' not in credentials
    assert credentials['type'] == 'github'
    assert credentials['label'] == 'GitHub'
    assert credentials['properties'] == ['github.pat', 'github.appId', 'github.privateKey', 'github.installationId']
    # A connection holds the token or the App, never both and never neither
    assert credentials['oneOf'] == [['pat'], ['appId', 'privateKey']]


def test_the_node_settings_hold_no_credential():
    services = _services()
    names = [entry if isinstance(entry, str) else entry['name'] for entry in services['properties']]
    assert 'authType' not in names
    assert 'github.credentialMap' not in names
    definitions = services['propertyDefinitions']
    for removed in ('github.token', 'github.credentialMap', 'github.credentialRepository', 'github.credentialValue'):
        assert removed not in definitions
    # Every secret definition left is a field of the connection
    secret = {name for name, field in definitions.items() if field.get('secret')}
    assert secret <= set(services['credentials']['properties'])


# ---------------------------------------------------------------------------
# A personal access token on the connection
# ---------------------------------------------------------------------------


def test_the_node_asks_once_and_serves_every_call_with_the_connections_token(node, github):
    served = StandInServer({'github': {'pat': CONNECTION_PAT}})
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
    served = StandInServer({'github': {'pat': CONNECTION_PAT}})
    glb = node(stored, served, resolved=False)
    assert _start(glb) is None
    assert served.fetches == ['github']
    assert glb.get_token('acme/api') == CONNECTION_PAT
    assert OWN_PAT not in glb.secrets()
    assert rsa_private_key_pem not in glb.secrets()
    assert github.calls == []


@pytest.mark.parametrize('token', [f'{CONNECTION_PAT} second-half', f'{CONNECTION_PAT}\nsecond-half'])
def test_a_connection_token_with_inner_whitespace_is_refused_without_the_token(node, token):
    glb = node(ON_CONNECTION, StandInServer({'github': {'pat': token}}))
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
    served = StandInServer({'github': {'appId': '111', 'privateKey': rsa_private_key_pem, 'installationId': '456'}})
    glb = node(ON_CONNECTION, served)
    assert _start(glb) is None
    assert glb.auth_type_for('acme/api') == 'app'
    assert glb.get_token('acme/api') == 'ghs_fake_456_1'
    assert served.fetches == ['github']
    assert claims(github.bearer_for('/app/installations/456/access_tokens'), rsa_private_key_pem)['iss'] == '111'
    assert rsa_private_key_pem.strip() in glb.secrets()


def test_the_connections_app_without_an_installation_finds_it_per_repository(node, github, rsa_private_key_pem):
    github.installations = {'acme/api': 11, 'beta/web': 22}
    served = StandInServer({'github': {'appId': '111', 'privateKey': rsa_private_key_pem}})
    glb = node(ON_CONNECTION, served)
    assert _start(glb) is None
    assert glb.get_token('acme/api') == 'ghs_fake_11_1'
    assert glb.get_token('beta/web') == 'ghs_fake_22_1'
    assert glb.installation_id_for('beta/web') == '22'


# ---------------------------------------------------------------------------
# A connection holding both, or neither: refused in plain words, nothing sent
# ---------------------------------------------------------------------------


BOTH = (
    'tool_github: the GitHub connection holds both a personal access token and a GitHub App; '
    'keep one of them in the connection: the token, or the App ID and private key'
)
NEITHER = (
    'tool_github: the GitHub connection holds neither a personal access token nor a GitHub App; '
    'give it one of them: a personal access token, or an App ID and a private key'
)


@pytest.mark.parametrize(
    'app',
    [{'appId': '111', 'privateKey': 'key'}, {'appId': '111'}, {'privateKey': 'key'}],
    ids=['app', 'app-id', 'key'],
)
def test_a_connection_holding_a_token_and_an_app_is_refused(node, github, app):
    glb = node(ON_CONNECTION, StandInServer({'github': {'pat': CONNECTION_PAT, **app}}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == BOTH
    assert CONNECTION_PAT not in str(error)
    assert glb.session is None
    assert github.calls == []


@pytest.mark.parametrize(
    'fields',
    [{}, {'pat': '   '}, {'appId': '', 'privateKey': ''}, {'installationId': '456'}],
    ids=['empty', 'blank', 'blank-app', 'installation-only'],
)
def test_a_connection_holding_neither_is_refused(node, github, fields):
    glb = node(ON_CONNECTION, StandInServer({'github': fields}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == NEITHER
    assert glb.session is None
    assert github.calls == []


def test_a_connections_app_missing_its_key_is_refused(node, github):
    glb = node(ON_CONNECTION, StandInServer({'github': {'appId': '111', 'installationId': '456'}}))
    error = _start(glb)
    assert isinstance(error, ValueError)
    assert str(error) == 'tool_github: private key required for GitHub App auth'
    assert github.calls == []


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_opens_nothing(node, github):
    served = StandInServer({'github': {'pat': CONNECTION_PAT}})
    served.refuse('github', 'unavailable', 'No GitHub connection named GitHub is available to you')
    glb = node(ON_CONNECTION, served)
    with pytest.raises(CredentialRefused, match='No GitHub connection named GitHub is available to you'):
        glb.beginGlobal()
    assert glb.session is None
    assert github.calls == []
