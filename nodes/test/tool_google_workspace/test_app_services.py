# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Google Workspace (app) services: each runs on the service account key its Google Cloud connection holds.

Gmail, Google Drive, Google Docs, Google Calendar and Google Sheets each have an (app) service beside the sign-in
service, in the same package (``tool_gmail_app`` ...). It holds no sign-in and no key of its own: it asks the server
for its ``google_cloud`` connection when the control starts, keeps the key on the IGlobal instance, and builds each
tier's service from it as that service account, acting for the Google Workspace user its Act as user setting names
(domain-wide delegation), or as the service account itself when it names none. Gmail always names one: a service
account has no mailbox. Nothing reaches a network: Google's discovery client and transport are stand-ins, and the
service account's credentials record what they were built from.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

NODES = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
WORKSPACE = NODES / 'tool_google_workspace'

#: Each (app) service: its sign-in service's package, its title, and whether it needs a user to act for
APPS = {
    'gmail': ('Gmail (app)', True),
    'drive': ('Google Drive (app)', False),
    'docs': ('Google Docs (app)', False),
    'calendar': ('Google Calendar (app)', False),
    'sheets': ('Google Sheets (app)', False),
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

#: The connection the server hands the node in these tests
CONNECTION = {'serviceAccountKey': json.dumps(KEY)}

#: The Google Workspace user the node acts for
USER = 'ana@example.com'


def _read(path: Path) -> dict:
    """A services file as the product reads it (JSON with ``//`` comment lines); empty when there is none."""
    if not path.exists():
        return {}
    lines = [line for line in path.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _named(spec) -> str:
    """A property specifier's name: the name itself, or the base a ``{"base": ...}`` specifier overrides."""
    return spec if isinstance(spec, str) else spec.get('base') or spec.get('name')


class _Config(dict):
    """A control's resolved config: its settings by name, and the node's provider (``config.node``)."""

    def __init__(self, settings: dict, provider: str) -> None:
        super().__init__(settings)
        self.node = SimpleNamespace(provider=provider)


# ==== The services files ================================================================


@pytest.mark.parametrize('service', sorted(APPS))
def test_each_app_service_is_its_sign_in_services_twin_on_a_google_cloud_connection(service):
    title, needs_user = APPS[service]
    app = _read(WORKSPACE / f'services.{service}_app.json')
    signin = _read(WORKSPACE / f'services.{service}.json')
    firestore = _read(NODES / 'db_firestore' / 'services.json')

    assert app.get('title') == title
    assert app.get('protocol') == f'rocketride.tool_{service}_app://'
    # The same package as the sign-in service, the same settings, and the user to act for after the type
    assert app.get('path') == signin['path'] and app.get('icon') == signin['icon']
    assert app.get('propertyDefinitions') == signin['propertyDefinitions']
    assert [_named(spec) for spec in app.get('properties', [])] == [
        'type',
        'google.actAsUser',
        *signin['properties'][1:],
    ]
    user = next(spec for spec in app['properties'] if _named(spec) == 'google.actAsUser')
    assert (isinstance(user, dict) and user.get('required') is True) == needs_user

    # The Google Cloud connection, declared as every node of the type declares it (Firestore's, here)
    block = app['credentials']
    assert block == {key: firestore['credentials'][key] for key in ('type', 'label', 'description', 'properties')}
    assert block['type'] == 'google_cloud'


def test_the_user_to_act_for_is_a_plain_setting_and_no_app_service_holds_a_secret():
    common = _read(NODES / 'core' / 'services.common.google.json')
    user = common.get('propertyDefinitions', {}).get('google.actAsUser', {})
    assert user.get('type') == 'string' and user.get('title') == 'Act as user'
    assert not user.get('secret') and not user.get('param') and 'default' not in user
    for service in APPS:
        definitions = _read(WORKSPACE / f'services.{service}_app.json').get('propertyDefinitions', {})
        assert definitions and not [name for name, field in definitions.items() if field.get('secret')]


def test_the_sheets_service_account_service_is_gone():
    assert not (WORKSPACE / 'services.sheets_service.json').exists()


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
    """One (app) control's IGlobal over ``settings``, its server ``server``, begun once."""
    module = importlib.import_module(f'nodes.tool_google_workspace.{service}.IGlobal')

    class _Global(module.IGlobal):
        """The service's IGlobal with the control's config and server the engine would give it."""

    _Global.config = _Config(settings, f'tool_{service}_app')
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


@pytest.mark.parametrize('service', sorted(APPS))
def test_each_app_service_asks_once_and_signs_in_with_the_key_acting_for_the_named_user(stand_ins, service):
    server = StandInServer({'google_cloud': CONNECTION})
    glb, built = None, []
    with contextlib.suppress(Exception):
        glb = _begin(service, {'actAsUser': f'  {USER} '}, server)
        built = _subjects(glb)
    # Fetched once, when the control starts, of the Google Cloud type
    assert server.fetches == ['google_cloud']
    assert built and all(info == KEY and subject == USER for info, _scopes, subject in built)
    assert [scopes for _info, scopes, _subject in built] == [tuple(glb.spec.scopes[tier]) for tier in glb.spec.scopes]
    # Held on the instance, and let go when the control ends
    glb.endGlobal()
    assert glb.credential is None


@pytest.mark.parametrize('service', sorted(name for name, (_title, needs) in APPS.items() if not needs))
def test_an_app_service_naming_no_user_acts_as_the_service_account_itself(stand_ins, service):
    built = []
    with contextlib.suppress(Exception):
        built = _subjects(_begin(service, {}, StandInServer({'google_cloud': CONNECTION})))
    assert built and all(info == KEY and subject is None for info, _scopes, subject in built)


def test_gmail_app_names_the_user_to_act_for_or_does_not_start(stand_ins):
    server = StandInServer({'google_cloud': CONNECTION})
    with pytest.raises(ValueError, match='Act as user') as refused:
        _begin('gmail', {'actAsUser': '  '}, server)
    assert KEY['private_key'] not in str(refused.value)


def test_a_drive_app_services_own_domain_is_its_users(stand_ins):
    domain = 'unread'
    with contextlib.suppress(Exception):
        domain = _begin('drive', {'actAsUser': USER}, StandInServer({'google_cloud': CONNECTION})).account_domain
    assert domain == 'example.com'
    with contextlib.suppress(Exception):
        domain = _begin('drive', {}, StandInServer({'google_cloud': CONNECTION})).account_domain
    assert domain is None


def test_a_key_with_no_token_uri_signs_in_at_googles_endpoint(stand_ins):
    key = {name: value for name, value in KEY.items() if name != 'token_uri'}
    built = []
    with contextlib.suppress(Exception):
        built = _subjects(_begin('docs', {}, StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(key)}})))
    assert built and built[0][0]['token_uri'] == 'https://oauth2.googleapis.com/token'


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_nothing(stand_ins):
    server = StandInServer()
    server.refuse('google_cloud', 'unavailable', 'this node has no connection called Google Cloud')
    with pytest.raises(ValueError) as refused:
        _begin('calendar', {}, server)
    message = str(refused.value)
    assert 'this node has no connection called Google Cloud' in message and 'Google Cloud connection' in message
    assert server.fetches == ['google_cloud']
    assert stand_ins.built == []


@pytest.mark.parametrize(
    'fields, words',
    [
        ({'serviceAccountKey': '   '}, 'is empty'),
        ({}, 'is empty'),
        ({'serviceAccountKey': CONNECTION['serviceAccountKey'][:-1]}, 'is not a JSON key file'),
        ({'serviceAccountKey': '["not", "a", "key"]'}, 'is not a JSON key file'),
    ],
)
def test_a_connection_whose_key_does_not_read_is_refused_without_quoting_it(stand_ins, fields, words):
    with pytest.raises(ValueError, match=words) as refused:
        _begin('sheets', {}, StandInServer({'google_cloud': fields}))
    message = str(refused.value)
    assert KEY['private_key'] not in message and KEY['client_email'] not in message
    assert stand_ins.built == []


def test_a_sign_in_service_still_takes_its_google_sign_in(stand_ins):
    server = StandInServer()
    with contextlib.suppress(Exception):
        module = importlib.import_module('nodes.tool_google_workspace.docs.IGlobal')

        class _Global(module.IGlobal):
            """The sign-in service's IGlobal."""

        _Global.config = _Config({}, 'tool_docs')
        _Global.server = server
        _Global().beginGlobal()
    assert server.fetches == ['google']
