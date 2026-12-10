# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Pipedrive on a Pipedrive connection: a node with no API token of its own runs on the token the server holds.

A node whose token is absent, or empty once resolved, asks the server for its ``pipedrive`` connection when the
control starts, keeps the connection's token and company domain on the IGlobal instance, and sends the token only to
Pipedrive's API for that company. Every stored configuration with a token of its own asks for no connection and runs
exactly as before. Nothing reaches a network: ``requests.Session.request`` is recorded.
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


def test_the_service_declares_a_pipedrive_connection_for_a_node_with_no_token_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'pipedrive' and block['label'] and block['description']
    assert block['when'] == {'apiToken': [None]}
    # The connection's own fields: its token required and secret, its company domain optional
    assert block['properties'] == ['pipedrive_connection.apiToken', 'pipedrive_connection.companyDomain']
    definitions = services['propertyDefinitions']
    assert definitions['pipedrive_connection.apiToken']['secret'] is True
    assert definitions['pipedrive_connection.apiToken']['required'] is True
    assert 'required' not in definitions['pipedrive_connection.companyDomain']
    # The node keeps its own token, secret, with its environment name; it is optional now, so it can be left empty
    own = definitions['pipedrive.apiToken']
    assert own['secret'] is True and own['env'] == 'ROCKETRIDE_PIPEDRIVE_TOKEN'
    assert own.get('optional') is True and 'required' not in own
    assert 'pipedrive.apiToken' in services['properties'] and 'pipedrive.companyDomain' in services['properties']


# ==== Every stored configuration with a token runs as before ==============================


@pytest.mark.parametrize('domain', ['', 'acme'])
def test_a_node_with_its_own_token_asks_for_no_connection_and_starts_as_before(monkeypatch, domain):
    asked = _server(monkeypatch, refusal=AssertionError('no connection may be asked for'))
    glb = _started(_config(companyDomain=domain))
    assert asked == []
    assert glb.token == TEST_TOKEN and glb.company_domain == domain
    assert glb.base_url == (f'https://{domain}.pipedrive.com/api/v1' if domain else BASE_URL)


# ==== The connection mode ===============================================================


@pytest.mark.parametrize('empty', ['', '   ', None])
def test_a_node_with_no_token_asks_once_and_holds_the_connection_on_the_instance(monkeypatch, empty):
    asked = _server(monkeypatch)
    glb = _started(_config(apiToken=empty))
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
    glb = _started(_config(apiToken=''))
    assert call(glb.token, 'GET', '/deals/7', session=glb.session, base_url=glb.base_url) == {'id': 7}
    (method, url), kwargs = mock_request.call_args
    assert (method, url) == ('GET', 'https://acme.pipedrive.com/api/v1/deals/7')
    assert kwargs['params']['api_token'] == CONNECTION['apiToken']
    glb.endGlobal()


def test_a_connection_with_no_company_goes_to_the_shared_api(monkeypatch):
    _server(monkeypatch, {'apiToken': CONNECTION['apiToken']})
    glb = _started(_config(apiToken=''))
    assert glb.company_domain == '' and glb.base_url == BASE_URL
    glb.endGlobal()


def test_the_nodes_own_company_must_be_the_connections(monkeypatch):
    _server(monkeypatch)
    # The same company, in any case or spelling the node accepts, is the connection's
    for same in ('ACME', 'acme.pipedrive.com', 'https://Acme.pipedrive.com/'):
        glb = _started(_config(apiToken='', companyDomain=same))
        assert glb.company_domain == 'acme' and glb.base_url == 'https://acme.pipedrive.com/api/v1'
        glb.endGlobal()
    # Another is refused: neither silently decides where the token goes
    with pytest.raises(Exception, match='company comes from the connection') as refused:
        _started(_config(apiToken='', companyDomain='other'))
    assert CONNECTION['apiToken'] not in str(refused.value)


def test_no_connection_is_refused_naming_the_remedy(monkeypatch):
    _server(monkeypatch, refusal=RuntimeError('this node has no connection chosen'))
    with pytest.raises(Exception) as refused:
        _started(_config(apiToken=''))
    message = str(refused.value)
    assert 'no connection chosen' in message and 'Settings > Agent Connections' in message


def test_a_connection_with_an_empty_token_is_refused_without_quoting_anything(monkeypatch):
    _server(monkeypatch, {'apiToken': '', 'companyDomain': 'acme'})
    with pytest.raises(Exception, match="connection's API token is empty"):
        _started(_config(apiToken=''))
