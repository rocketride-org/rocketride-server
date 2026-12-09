# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Google Sheets on a Google Sheets connection: a node in connection mode runs on the service account key the server holds.

A node whose authentication type is ``connection`` holds no credential of its own: it asks the server for its
``google_sheets`` connection when the control starts, keeps the connection's key on the IGlobal instance, and builds
each tier's service from it as that service account, taking no subject from the node. The service account and user
modes keep their own credential, ask for no connection and run exactly as before. The key signs a token request sent
to its ``token_uri``, which may be plain http:// only to this machine, on both paths. Nothing reaches a network: the
discovery service is a stand-in that records what it was built from.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from ..._real_utils import real_utils

SERVICES = Path(__file__).resolve().parents[3] / 'src' / 'nodes' / 'tool_google_workspace' / 'services.sheets.json'

#: The rule every node applies to an address a credential is sent to, the engine's own
cleartext = real_utils('cleartext')

#: A service account key as Google downloads it (no real key material)
KEY = {
    'type': 'service_account',
    'project_id': 'example-project',
    'private_key_id': 'example-key-id',
    'private_key': 'example-private-key-not-a-real-one',  # gitleaks:allow -- fake key
    'client_email': 'sheets-bot@example-project.iam.gserviceaccount.com',
    'token_uri': 'https://oauth2.googleapis.com/token',
}

#: The connection the server hands the node in these tests
CONNECTION = {'serviceAccountKey': json.dumps(KEY)}

#: The node's own service account key, another account's
OWN_KEY = {**KEY, 'client_email': 'own-bot@example-project.iam.gserviceaccount.com', 'private_key': 'own-fake-key'}


def _services() -> dict:
    """The service's services.sheets.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


@pytest.fixture
def node(monkeypatch):
    """
    The Sheets IGlobal module and the services it builds, over the real lifecycle with stand-in packages.

    The package install is a stand-in, ``ai.common.utils`` holds the engine's own clear-text rule, and
    ``build_service`` records ``(auth type, settings, scopes)`` and returns a service with a transport.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setitem(
        sys.modules, 'ai.common.utils', SimpleNamespace(refuse_key_in_clear=cleartext.refuse_key_in_clear)
    )
    lifecycle = importlib.import_module('nodes.tool_google_workspace.IGlobal')
    sheets = importlib.import_module('nodes.tool_google_workspace.sheets.IGlobal')
    built: list = []

    def build_service(service, auth_type, cfg, scopes):
        built.append((auth_type, dict(cfg), tuple(scopes)))
        return SimpleNamespace(_http=SimpleNamespace(), close=lambda: None)

    monkeypatch.setattr(lifecycle, 'build_service', build_service)
    return SimpleNamespace(module=sheets, built=built)


def _begin(node, config: dict, server: StandInServer):
    """One control's IGlobal over ``config``, its server ``server``, begun once."""

    class _Global(node.module.IGlobal):
        """The Sheets IGlobal with the control's config and server the engine would give it."""

    _Global.config = config
    _Global.server = server
    glb = _Global()
    glb.beginGlobal()
    return glb


def _serving(key: dict) -> StandInServer:
    """A server whose Google Sheets connection holds ``key``."""
    return StandInServer({'google_sheets': {'serviceAccountKey': json.dumps(key)}})


def _secrets_absent(message: str) -> None:
    """Nothing of either key, nor the connection's text, appears in ``message``."""
    for key in (KEY, OWN_KEY):
        assert key['private_key'] not in message and key['client_email'] not in message
    assert CONNECTION['serviceAccountKey'] not in message


# ==== The service file ================================================================


def test_the_service_declares_a_google_sheets_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'google_sheets' and block['label'] == 'Google Sheets' and block['description']
    assert block['when'] == {'authType': ['connection']}
    assert block['properties'] == ['google_sheets_connection.serviceAccountKey']
    field = services['propertyDefinitions']['google_sheets_connection.serviceAccountKey']
    assert field['secret'] is True and field['required'] is True and 'default' not in field
    # The own modes are the shared google.* fields, as before; the connection branch holds nothing
    branches = services['propertyDefinitions']['sheets.authType']['enum']
    assert branches['service']['properties'] == ['google.adminEmail', 'google.serviceKey']
    assert branches['user']['properties'] == ['google.userAuth']
    assert 'properties' not in branches['connection']
    assert services['propertyDefinitions']['sheets.authType']['default'] == 'service'
    assert services['properties'] == ['type', 'sheets.authType', 'access']
    # No setting reads the environment
    assert 'ROCKETRIDE_' not in SERVICES.read_text(encoding='utf-8')


# ==== The connection mode ===============================================================


def test_a_node_in_connection_mode_asks_once_and_builds_every_tier_from_the_connections_key(node):
    server = StandInServer({'google_sheets': CONNECTION})
    glb = _begin(node, {'authType': 'connection', 'access': 'write'}, server)
    # Fetched once, when the control starts, before any call
    assert server.fetches == [('google_sheets', ())]
    assert node.built == []

    glb.service_for('write')
    glb.service_for('readonly')
    glb.service_for('write')
    assert server.fetches == [('google_sheets', ())], 'one fetch for the control, whatever its calls ask for'
    assert [auth_type for auth_type, _cfg, _scopes in node.built] == ['service', 'service']
    for _auth_type, cfg, _scopes in node.built:
        # The connection's key alone, as a service account acting as itself: no subject from the node
        assert set(cfg) == {'serviceKey'}
        assert json.loads(cfg['serviceKey']) == KEY

    # Held on the instance, never the class, and let go when the control ends
    assert glb.__dict__['connection_key'] and node.module.IGlobal.connection_key == ''
    glb.endGlobal()
    assert glb.connection_key == ''


def test_a_connections_key_with_no_token_uri_signs_in_at_googles_endpoint(node):
    key = {name: value for name, value in KEY.items() if name != 'token_uri'}
    glb = _begin(node, {'authType': 'connection'}, _serving(key))
    glb.service_for('write')
    assert json.loads(node.built[0][1]['serviceKey'])['token_uri'] == 'https://oauth2.googleapis.com/token'
    glb.endGlobal()


# ==== Every stored configuration with its own credential runs as before =====================


def test_a_service_account_node_with_its_own_key_asks_for_no_connection(node):
    server = StandInServer()
    server.refuse('google_sheets', 'internal', 'no connection may be asked for')
    own = {'authType': 'service', 'serviceKey': json.dumps(OWN_KEY), 'adminEmail': 'admin@example.com'}
    glb = _begin(node, own, server)
    glb.service_for('write')
    assert server.fetches == []
    assert node.built[0][0] == 'service' and node.built[0][1] == own
    glb.endGlobal()


def test_a_user_node_with_its_own_sign_in_asks_for_no_connection(node):
    server = StandInServer()
    own = {'authType': 'user', 'userAuth': json.dumps({'access_token': 'own-access-token'})}
    glb = _begin(node, own, server)
    glb.service_for('readonly')
    assert server.fetches == []
    assert node.built[0][0] == 'user' and node.built[0][1] == own
    glb.endGlobal()


def test_a_service_account_node_with_an_empty_key_asks_for_no_connection(node):
    # The connection is the connection mode's: an empty own key is today's missing-key failure, at the call
    server = StandInServer({'google_sheets': CONNECTION})
    glb = _begin(node, {'authType': 'service', 'serviceKey': ''}, server)
    assert server.fetches == []
    glb.endGlobal()


# ==== A refused fetch ===================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_nothing(node):
    server = StandInServer()
    server.refuse('google_sheets', 'unavailable', 'this node has no connection chosen')
    with pytest.raises(ValueError) as refused:
        _begin(node, {'authType': 'connection'}, server)
    message = str(refused.value)
    assert 'this node has no connection chosen' in message and 'Settings > Agent Connections' in message
    assert server.fetches == [('google_sheets', ())]
    assert node.built == []


@pytest.mark.parametrize(
    'fields, words',
    [
        ({'serviceAccountKey': '   '}, 'is empty'),
        ({}, 'is empty'),
        ({'serviceAccountKey': CONNECTION['serviceAccountKey'][:-1]}, 'is not a JSON key file'),
        ({'serviceAccountKey': '["not", "a", "key"]'}, 'is not a JSON key file'),
    ],
)
def test_a_connection_whose_key_does_not_read_is_refused_without_quoting_it(node, fields, words):
    with pytest.raises(ValueError, match=words) as refused:
        _begin(node, {'authType': 'connection'}, StandInServer({'google_sheets': fields}))
    _secrets_absent(str(refused.value))
    assert node.built == []


# ==== The http rule =====================================================================


@pytest.mark.parametrize('token_uri', ['http://tokens.example.com/token', 'http://10.0.0.5/token'])
def test_a_connections_key_whose_token_uri_is_http_to_another_machine_is_refused(node, token_uri):
    key = {**KEY, 'token_uri': token_uri}
    server = _serving(key)
    with pytest.raises(cleartext.CleartextCredentialError, match='in clear text') as refused:
        _begin(node, {'authType': 'connection'}, server)
    message = str(refused.value)
    assert 'This Google Sheets connection' in message and "service account key's token_uri" in message
    assert token_uri not in message
    _secrets_absent(message)
    assert node.built == []


@pytest.mark.parametrize('token_uri', ['http://localhost:8080/token', 'http://127.0.0.1:8080/token'])
def test_a_connections_key_whose_token_uri_is_on_this_machine_is_allowed(node, token_uri):
    key = {**KEY, 'token_uri': token_uri}
    glb = _begin(node, {'authType': 'connection'}, _serving(key))
    glb.service_for('write')
    assert json.loads(node.built[0][1]['serviceKey'])['token_uri'] == token_uri
    glb.endGlobal()


def test_the_nodes_own_key_whose_token_uri_is_http_to_another_machine_is_refused(node):
    own = {**OWN_KEY, 'token_uri': 'http://tokens.example.com/token'}
    with pytest.raises(cleartext.CleartextCredentialError, match='in clear text') as refused:
        _begin(node, {'authType': 'service', 'serviceKey': json.dumps(own)}, StandInServer())
    assert 'The Google Sheets node' in str(refused.value)
    _secrets_absent(str(refused.value))
    assert node.built == []
