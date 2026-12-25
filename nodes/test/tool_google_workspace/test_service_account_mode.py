# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Google Workspace services on a Google connection in its service account mode.

Gmail, Google Drive, Google Docs, Google Calendar and Google Sheets are one service each, whichever way their Google
connection signs in: the connection states its credential mode (``credentialMode``), and the node takes ``user`` (a
person's sign-in) or ``serviceAccount`` (a service account's key). On a service account connection the node holds no
sign-in and no key of its own: it asks the server for its ``google`` connection when the control starts, keeps the key
on the IGlobal instance, and builds each tier's service from it as that service account, acting for the Google
Workspace user the CONNECTION's Act as user names (domain-wide delegation), or as the service account itself when it
names none. Gmail always needs one: a service account has no mailbox. The node's access level is checked against the
connection in this mode too. Nothing reaches a network: Google's discovery client and transport are stand-ins, and the
service account's credentials record what they were built from.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from ..test_contracts import parse_service_json

NODES = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
WORKSPACE = NODES / 'tool_google_workspace'

#: Each service: its access setting, and whether a service account connection must name a user to act for
SERVICES = {
    'gmail': ('gmailAccess', True),
    'drive': ('driveAccess', False),
    'docs': ('docsAccess', False),
    'calendar': ('calendarAccess', False),
    'sheets': ('sheetsAccess', False),
}

#: A service account key as Google downloads it (no real key material)
KEY = {
    'type': 'service_account',
    'project_id': 'example-project',
    'private_key_id': 'example-key-id',
    'private_key': 'example-private-key-not-a-real-one',  # gitleaks:allow -- fake key
    'client_email': 'workspace-bot@example-project.iam.gserviceaccount.com',
    'token_uri': 'https://oauth2.googleapis.com/token',
}

#: The Google Workspace user the connection acts for
USER = 'ana@example.com'

#: What the Google connection allows in these tests: every level of every service
ALLOW_ALL = {'google': {setting: '*' for setting, _needs in SERVICES.values()}}


def _connection(**fields) -> dict:
    """A service account connection's fields as the server serves them: the mode, and that mode's fields."""
    return {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(KEY), **fields}


def _server(fields: dict, scopes: dict = ALLOW_ALL) -> StandInServer:
    """The control's server, serving one Google connection."""
    return StandInServer({'google': fields}, scopes=scopes)


def _read(path: Path) -> dict:
    """A services file as the product reads it (JSON with ``//`` comments); empty when there is none."""
    return parse_service_json(path) if path.exists() else {}


def _named(spec) -> str:
    """A property specifier's name: the name itself, or the base a ``{"base": ...}`` specifier overrides."""
    return spec if isinstance(spec, str) else spec.get('base') or spec.get('name')


class _Config(dict):
    """A control's resolved config: its settings by name, and the node's provider (``config.node``)."""

    def __init__(self, settings: dict, provider: str) -> None:
        super().__init__(settings)
        self.node = SimpleNamespace(provider=provider)


# ==== The services files ================================================================


@pytest.mark.parametrize('service', sorted(SERVICES))
def test_each_service_takes_one_google_connection_in_either_mode_and_no_app_twin_remains(service):
    signin = _read(WORKSPACE / f'services.{service}.json')
    block = signin['credentials']

    assert block['type'] == 'google' and block['label'] == 'Google'
    assert block['properties'] == ['google.credentialMode']
    assert block['credentialModes'] == ['user', 'serviceAccount']
    assert [scope['field'] for scope in block['scopes']] == [SERVICES[service][0]]
    # No acting user in the node's config: it is the connection's
    assert 'google.actAsUser' not in [_named(spec) for spec in signin['properties']]
    assert not (WORKSPACE / f'services.{service}_app.json').exists()


def test_the_google_form_holds_the_user_to_act_for_in_its_service_account_mode():
    common = _read(NODES / 'core' / 'services.common.google.json')['propertyDefinitions']
    modes = common['google.credentialMode']['enum']

    assert common['google.credentialMode']['name'] == 'credentialMode'
    assert list(modes) == ['user', 'serviceAccount', 'apiKey']
    assert modes['user']['properties'] == ['google.grant']
    assert modes['serviceAccount']['properties'] == [
        'google.serviceAccountKey',
        'google.projectId',
        'google.actAsUser',
        'google.storageEndpoint',
        'google.storageCaCertificate',
    ]
    user = common['google.actAsUser']
    assert user.get('type') == 'string' and not user.get('secret') and not user.get('required')
    assert common['google.serviceAccountKey'].get('secret') is True


def test_every_google_form_is_the_same_form():
    forms = {}
    for path in sorted(NODES.glob('*/services*.json')):
        block = _read(path).get('credentials') or {}
        if block.get('type') == 'google':
            forms[path.relative_to(NODES).as_posix()] = (block['label'], block['description'], *block['properties'])
    assert len(forms) > 5 and len(set(forms.values())) == 1, forms


# ==== The connection, and the credentials built from it ==================================


@pytest.fixture
def stand_ins(monkeypatch):
    """
    The real lifecycle over stand-in packages: the install, Google's discovery client and transport, the key's parse.

    Returns:
        ``built``: every discovery service built, as ``(api, version)``. Each service's transport carries the
        service account credentials it was built on, which record the key, the scopes and the user acted for.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)

    built: list = []
    discovery = ModuleType('googleapiclient.discovery')

    def build(api, version, http=None, cache_discovery=False):
        built.append((api, version))
        return SimpleNamespace(_http=http, close=lambda: None)

    discovery.build = build
    googleapiclient = ModuleType('googleapiclient')
    googleapiclient.discovery = discovery
    monkeypatch.setitem(sys.modules, 'googleapiclient', googleapiclient)
    monkeypatch.setitem(sys.modules, 'googleapiclient.discovery', discovery)
    httplib2 = ModuleType('google_auth_httplib2')
    httplib2.AuthorizedHttp = lambda credentials, http=None: SimpleNamespace(credentials=credentials, http=http)
    monkeypatch.setitem(sys.modules, 'google_auth_httplib2', httplib2)

    client = importlib.import_module('nodes.tool_google_workspace.google_client')
    monkeypatch.setattr(client, '_new_http', lambda timeout: SimpleNamespace(redirect_codes=set()))

    from google.oauth2 import service_account

    class _Signed:
        """A service account's credentials as google-auth builds them, recording the user they act for."""

        def __init__(self, info: dict, scopes: list, subject=None) -> None:
            self.info, self.scopes, self.subject = info, scopes, subject

        def with_subject(self, subject: str) -> '_Signed':
            return _Signed(self.info, self.scopes, subject)

    def from_info(info, scopes=None, **kwargs):
        return _Signed(info, scopes, kwargs.get('subject'))

    monkeypatch.setattr(service_account.Credentials, 'from_service_account_info', staticmethod(from_info))
    return SimpleNamespace(built=built)


def _begin(service: str, settings: dict, server: StandInServer):
    """One control's IGlobal over ``settings``, its server ``server``, begun once."""
    module = importlib.import_module(f'nodes.tool_google_workspace.{service}.IGlobal')

    class _Global(module.IGlobal):
        """The service's IGlobal with the control's config and server the engine would give it."""

    _Global.config = _Config(settings, f'tool_{service}')
    _Global.server = server
    glb = _Global()
    glb.beginGlobal()
    return glb


def _subjects(glb) -> list:
    """Build every tier's service and return what each service account credential was built from."""
    out = []
    for tier in glb.spec.scopes:
        http = glb.service_for(tier)._http
        out.append((http.credentials.info, tuple(http.credentials.scopes), http.credentials.subject))
    return out


@pytest.mark.parametrize('service', sorted(SERVICES))
def test_each_service_asks_once_and_signs_in_with_the_key_acting_for_the_connections_user(stand_ins, service):
    server = _server(_connection(actAsUser=f'  {USER} '))
    glb, built = None, []
    with contextlib.suppress(Exception):
        glb = _begin(service, {}, server)
        built = _subjects(glb)
    # Fetched once, when the control starts, of the one Google type
    assert server.fetches == ['google']
    assert built and all(info == KEY and subject == USER for info, _scopes, subject in built)
    assert [scopes for _info, scopes, _subject in built] == [tuple(glb.spec.scopes[tier]) for tier in glb.spec.scopes]
    # Held on the instance, and let go when the control ends
    glb.endGlobal()
    assert glb.credential is None and glb.connection is None


@pytest.mark.parametrize('service', sorted(name for name, (_setting, needs) in SERVICES.items() if not needs))
def test_a_connection_naming_no_user_acts_as_the_service_account_itself(stand_ins, service):
    built = []
    with contextlib.suppress(Exception):
        built = _subjects(_begin(service, {}, _server(_connection())))
    assert built and all(info == KEY and subject is None for info, _scopes, subject in built)


def test_an_acting_user_in_the_nodes_settings_is_not_read(stand_ins):
    # The acting user is the connection's: one stored in the node's config acts for no one
    built = []
    with contextlib.suppress(Exception):
        built = _subjects(_begin('docs', {'actAsUser': USER}, _server(_connection())))
    assert built and all(subject is None for _info, _scopes, subject in built)


@pytest.mark.parametrize('user', [None, '', '  '])
def test_gmail_on_a_service_account_naming_no_user_does_not_start(stand_ins, user):
    fields = _connection() if user is None else _connection(actAsUser=user)
    with pytest.raises(ValueError, match='names no user to act for') as refused:
        _begin('gmail', {'actAsUser': USER}, _server(fields))
    message = str(refused.value)
    assert 'no mailbox' in message and "connection's Act as user" in message
    assert KEY['private_key'] not in message
    assert stand_ins.built == []


@pytest.mark.parametrize('service', sorted(SERVICES))
def test_a_level_the_connection_does_not_allow_refuses_a_service_account_start_naming_it(stand_ins, service):
    from rocketlib.credentials import CredentialRefused

    setting, _needs = SERVICES[service]
    server = _server(_connection(actAsUser=USER), scopes={'google': {setting: ['readonly']}})
    with pytest.raises(CredentialRefused) as refused:
        _begin(service, {setting: 'write' if service != 'gmail' else 'modify'}, server)
    assert refused.value.code == 'not_allowed'
    assert stand_ins.built == []


def test_a_drive_services_own_domain_is_its_connections_user(stand_ins):
    domain = 'unread'
    with contextlib.suppress(Exception):
        domain = _begin('drive', {}, _server(_connection(actAsUser=USER))).account_domain
    assert domain == 'example.com'
    with contextlib.suppress(Exception):
        domain = _begin('drive', {}, _server(_connection())).account_domain
    assert domain is None


def test_a_key_with_no_token_uri_signs_in_at_googles_endpoint(stand_ins):
    key = {name: value for name, value in KEY.items() if name != 'token_uri'}
    built = []
    with contextlib.suppress(Exception):
        built = _subjects(_begin('docs', {}, _server(_connection(serviceAccountKey=json.dumps(key)))))
    assert built and built[0][0]['token_uri'] == 'https://oauth2.googleapis.com/token'


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_nothing(stand_ins):
    server = StandInServer()
    server.refuse('google', 'unavailable', 'this node has no connection called Google')
    with pytest.raises(ValueError) as refused:
        _begin('calendar', {}, server)
    message = str(refused.value)
    assert 'this node has no connection called Google' in message and 'takes a Google connection' in message
    assert server.fetches == ['google']
    assert stand_ins.built == []


@pytest.mark.parametrize(
    'fields, words',
    [
        ({'serviceAccountKey': '   '}, 'is empty'),
        ({'serviceAccountKey': None}, 'is empty'),
        ({'serviceAccountKey': json.dumps(KEY)[:-1]}, 'is not a JSON key file'),
        ({'serviceAccountKey': '["not", "a", "key"]'}, 'is not a JSON key file'),
    ],
)
def test_a_connection_whose_key_does_not_read_is_refused_without_quoting_it(stand_ins, fields, words):
    with pytest.raises(ValueError, match=words) as refused:
        _begin('sheets', {}, _server(_connection(**fields)))
    message = str(refused.value)
    assert KEY['private_key'] not in message and KEY['client_email'] not in message
    assert stand_ins.built == []


@pytest.mark.parametrize('mode', [None, 'apiKey', 'unknown'])
def test_a_connection_in_neither_mode_is_refused(stand_ins, mode):
    fields = {'serviceAccountKey': json.dumps(KEY)} if mode is None else {'credentialMode': mode, 'apikey': 'k'}
    with pytest.raises(ValueError, match="neither a person's sign-in nor a service account"):
        _begin('docs', {}, _server(fields))
    assert stand_ins.built == []


def test_a_user_connection_still_takes_its_google_sign_in(stand_ins):
    grant = {
        'access_token': 'signed-in-token',
        'expiry_date': int((time.time() + 3600) * 1000),
        'scope': 'https://www.googleapis.com/auth/documents',
        'token_type': 'Bearer',
    }
    server = _server({'credentialMode': 'user', 'grant': json.dumps(grant)})
    glb = _begin('docs', {}, server)
    assert server.fetches == ['google']
    # The start succeeded on the sign-in: the node holds its token, and no service account credential was built
    assert glb.credential.token() == 'signed-in-token'
    assert stand_ins.built == []
