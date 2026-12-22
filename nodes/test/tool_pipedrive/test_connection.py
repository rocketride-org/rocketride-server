# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Pipedrive on its Pipedrive connection: the node holds no API token or company domain of its own.

The node asks the server for its ``pipedrive`` connection when the control starts, keeps the connection's token and
company domain on the IGlobal instance, and sends the token only to Pipedrive's API for that company. Nothing reaches
a network: ``requests.Session.request`` is recorded.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

from .test_pipedrive import BASE_URL, TEST_TOKEN, IGlobal, _config, _ok, _started, call

SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_pipedrive' / 'services.json'

#: The connection the server hands the node in these tests: a personal token for the company "acme"
CONNECTION = {'apiToken': 'pipedrive-connection-token-placeholder', 'companyDomain': 'acme'}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


def _server(monkeypatch, fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); returns the types it was asked."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False)
    return asked


# ==== The service file ================================================================


def test_the_service_always_takes_a_pipedrive_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'pipedrive' and block['label'] == 'Pipedrive' and block['description']
    assert 'when' not in block
    # The connection's own fields: its token required and secret, its company domain optional
    assert block['properties'] == ['pipedrive_connection.apiToken', 'pipedrive_connection.companyDomain']
    definitions = services['propertyDefinitions']
    assert definitions['pipedrive_connection.apiToken']['secret'] is True
    assert definitions['pipedrive_connection.apiToken']['required'] is True
    assert 'required' not in definitions['pipedrive_connection.companyDomain']
    # The token and the company are the connection's only: the node declares neither, and no secret
    for name in ('pipedrive.apiToken', 'pipedrive.companyDomain'):
        assert name not in definitions, name
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []
    assert services['properties'] == [
        'type',
        'pipedrive.readOnly',
        'pipedrive.toolGroups',
        'pipedrive.allowRawRequest',
    ]
    # The tile names no setting the node no longer has
    assert 'companyDomain' not in json.dumps(services['tile'])


# ==== The connection ======================================================================


def test_the_node_asks_once_and_holds_the_connection_on_the_instance(monkeypatch):
    asked = _server(monkeypatch)
    glb = _started(_config())
    assert asked == ['pipedrive']
    assert glb.__dict__['token'] == CONNECTION['apiToken']
    assert glb.__dict__['company_domain'] == 'acme'
    assert glb.base_url == 'https://acme.pipedrive.com/api/v1'
    # The class holds nothing of it, and the control's end lets it go
    assert IGlobal.token == '' and IGlobal.company_domain == ''
    glb.endGlobal()
    assert glb.token == '' and glb.company_domain == '' and glb.base_url == BASE_URL


@patch.object(requests.Session, 'request')
def test_a_call_reaches_the_connections_company_carrying_its_token(mock_request, monkeypatch):
    mock_request.return_value = _ok({'id': 7})
    _server(monkeypatch)
    glb = _started(_config())
    assert call(glb.token, 'GET', '/deals/7', session=glb.session, base_url=glb.base_url) == {'id': 7}
    (method, url), kwargs = mock_request.call_args
    assert (method, url) == ('GET', 'https://acme.pipedrive.com/api/v1/deals/7')
    assert kwargs['params']['api_token'] == CONNECTION['apiToken']
    glb.endGlobal()


def test_a_connection_with_no_company_goes_to_the_shared_api(monkeypatch):
    _server(monkeypatch, {'apiToken': CONNECTION['apiToken']})
    glb = _started(_config())
    assert glb.company_domain == '' and glb.base_url == BASE_URL
    glb.endGlobal()


# ==== No code path for a setting the node does not declare ===============================


@pytest.mark.parametrize(
    'stored',
    [
        {'apiToken': TEST_TOKEN, 'companyDomain': ''},
        {'apiToken': TEST_TOKEN, 'companyDomain': 'other'},
        {'apiToken': '', 'companyDomain': 'other'},
    ],
    ids=['token', 'token-and-company', 'company-only'],
)
def test_the_node_has_no_code_path_for_a_token_or_company_of_its_own(monkeypatch, stored):
    """Red on the code that used the node's own token, or refused its own company, and asked for no connection."""
    asked = _server(monkeypatch)
    try:
        glb = _started(_config(**stored))
    except Exception as refused:
        pytest.fail(f'the start failed: {refused}')
    assert asked == ['pipedrive']
    assert glb.token == CONNECTION['apiToken'] and glb.company_domain == 'acme'
    assert glb.base_url == 'https://acme.pipedrive.com/api/v1'
    glb.endGlobal()


# ==== Refusals ================================================================================


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    glb = IGlobal()
    glb.config = _config()
    with pytest.raises(Exception) as refused:
        glb.beginGlobal()
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message
    assert glb.session is None


def test_a_connection_with_an_empty_token_is_refused_without_quoting_anything(monkeypatch):
    _server(monkeypatch, {'apiToken': '', 'companyDomain': 'acme'})
    glb = IGlobal()
    glb.config = _config()
    with pytest.raises(Exception, match="connection's API token is empty"):
        glb.beginGlobal()
    assert glb.session is None
