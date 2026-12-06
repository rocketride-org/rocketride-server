# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Notion tool reaches Notion through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``notion`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``), whose base
URL is Notion's API (/v1) at the proxy, and every call goes through it. These
tests run the tool's real client against a stand-in proxy on a local port, or
a stand-in upstream on an ``httpx.MockTransport``, and check: Notion's paths
under the connection's URL, the label and the engine's token, no key at all
(the proxy writes the connection's secret into ``Authorization``), the
``Notion-Version`` the node still sends, and each failure coming back as
``success: false`` with one sentence that names what is wrong and where to fix
it, never a key, a host or Notion's own words for a refused key.
"""

import importlib
import json
import types
from pathlib import Path

import httpx
import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.client import http_client
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_notion'

_LOGICAL_TYPE = 'tool_notion'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/notion/v1'

#: What a stand-in answers a search with.
_REPLY = {'results': [{'id': 'p1', 'object': 'page'}], 'has_more': False, 'next_cursor': None}

#: Where every converted node's sentence sends a person: the connection, never a field of the node's.
_FIX = 'check the connection chosen for this node in Agent Connections'

#: The sentence for a key Notion refuses.
_KEY_REFUSED = f'Notion: Notion refused the key: {_FIX}'


def _modules():
    """The node's IGlobal and IInstance modules."""
    return (
        importlib.import_module('nodes.tool_notion.IGlobal'),
        importlib.import_module('nodes.tool_notion.IInstance'),
    )


@pytest.fixture
def waits(monkeypatch):
    """The retry policy's waits, recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


def _iglobal(monkeypatch, credential=None):
    """An IGlobal of the node; with a credential, ``self.server`` hands it that connection."""
    module, _ = _modules()
    iglobal = module.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={})
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(module.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _instance(client):
    """An instance on a control whose client is ``client``."""
    _, module = _modules()
    inst = module.IInstance.__new__(module.IInstance)
    inst.IGlobal = types.SimpleNamespace(client=client)
    return inst


def _upstream_client(replies):
    """The proxy's client on a stand-in upstream answering each attempt with the next reply (the last repeats)."""
    seen = []

    def upstream(request):
        seen.append(request)
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(reply, json=_REPLY)

    client = http_client(egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream))
    return client, seen


# =============================================================================
# The declaration and the conversion
# =============================================================================


def test_the_service_declares_a_notion_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'notion'}
    assert service['properties'] == ['type']
    assert 'apikey' not in json.dumps(service.get('propertyDefinitions') or {})
    # No environment variable feeds the node any more
    assert 'ROCKETRIDE_NOTION_APIKEY' not in json.dumps(service)
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())
    # The smoke case's connection carries a placeholder secret, never a real one
    assert set(service['test']['connection']['secretFields']) == {'apikey'}


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'apikey': 'secret_REAL-key'})


#: The notice a pipe that stored a secret gets, naming none of it (legacy.warn, "secret": true).
_SECRET_NOTICE = (
    'tool_notion no longer holds a Notion integration secret: the secret this pipe stored, its own or a '
    "variable's, is not read. Create a Notion connection with that secret and choose it for this node "
    '(Settings > Agent Connections)'
)


def _converted(stored):
    pipeline = {
        'name': 'N',
        'project_id': 'n',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'N', 'config': stored}],
    }
    return convert_pipeline(pipeline)


def test_a_pipe_saved_with_a_key_converts_with_the_removal_and_the_connection_notice():
    result = _converted({'apikey': '${ROCKETRIDE_NOTION_APIKEY}'})

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {}
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written',
        _SECRET_NOTICE,
    ]


def test_an_old_profile_pipe_that_stored_a_key_is_told_too():
    """An old profile's dropped keys go without the removal warning: the secret notice still reaches it."""
    result = _converted({'profile': 'default', 'default': {'apikey': 'secret_REAL-key'}})

    assert not result.errors
    messages = [w['message'] for w in result.warnings]
    assert _SECRET_NOTICE in messages
    assert not any('secret_REAL-key' in message for message in messages)


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_search_goes_to_the_connections_url_with_the_label_and_no_key(monkeypatch):
    with StandInProxy(_REPLY) as proxy:
        iglobal = _iglobal(monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        result = _instance(iglobal.client).notion_search({'query': 'roadmap', 'page_size': 5})
        iglobal.endGlobal()

    assert result == {'success': True, **_REPLY}
    (request,) = proxy.requests
    headers = request['headers']
    assert request['method'] == 'POST'
    assert request['path'] == f'{_BASE}/search'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into authorization
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)
    # The API version is the node's contract, sent by the node itself
    assert headers['notion-version'] == importlib.import_module('nodes.tool_notion.notion_client').NOTION_VERSION
    assert request['body'] == {'query': 'roadmap', 'page_size': 5}


@pytest.mark.parametrize(
    ('tool', 'args', 'method', 'path'),
    [
        ('notion_get_database', {'database_id': 'db-1'}, 'GET', '/databases/db-1'),
        ('notion_query_database', {'database_id': 'db', 'data_source_id': 'ds-1'}, 'POST', '/data_sources/ds-1/query'),
        ('notion_get_page', {'page_id': 'p1'}, 'GET', '/pages/p1'),
        ('notion_get_page_content', {'page_id': 'p1'}, 'GET', '/blocks/p1/children'),
        ('notion_create_page', {'parent_id': 'p0', 'parent_type': 'page', 'title': 'T'}, 'POST', '/pages'),
        ('notion_update_page', {'page_id': 'p1', 'in_trash': True}, 'PATCH', '/pages/p1'),
        ('notion_append_content', {'block_id': 'b1', 'text': 'x'}, 'PATCH', '/blocks/b1/children'),
    ],
)
def test_each_tool_calls_its_path_under_the_connections_url(tool, args, method, path):
    """Every call the type's allow list names, and no other, under /h/notion/v1."""
    client, seen = _upstream_client([200])
    with client:
        result = getattr(_instance(client), tool)(args)

    assert result['success'] is True
    assert [(request.method, request.url.path) for request in seen] == [(method, f'{_BASE}{path}')]
    assert 'authorization' not in seen[0].headers


# =============================================================================
# Failures
# =============================================================================


def test_a_refused_key_names_the_connection(waits):
    refused = httpx.Response(401, json={'code': 'unauthorized', 'message': 'API token is invalid.'})
    client, seen = _upstream_client([refused])
    with client:
        result = _instance(client).notion_search({'query': 'q'})

    assert len(seen) == 1
    assert result == {'success': False, 'error': _KEY_REFUSED}


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason(waits):
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The notion credential does not allow this request'},
    )
    client, seen = _upstream_client([refusal])
    with client:
        result = _instance(client).notion_get_page({'page_id': 'p1'})

    assert len(seen) == 1
    assert result == {
        'success': False,
        'error': 'Notion request refused by the egress proxy: The notion credential does not allow this request',
    }


def test_a_transport_failure_on_every_attempt_names_no_address(waits):
    client, seen = _upstream_client([httpx.ConnectError('connection refused by 127.0.0.1:7480')])
    with client:
        result = _instance(client).notion_search({'query': 'q'})

    assert len(seen) == 4
    assert waits == [2.0, 4.0, 8.0]
    assert result == {
        'success': False,
        'error': f'Notion: could not reach Notion (unreachable): {_FIX}',
    }
    assert '127.0.0.1' not in result['error']


def test_notions_own_error_keeps_its_code_and_message(waits):
    client, _ = _upstream_client(
        [httpx.Response(404, json={'code': 'object_not_found', 'message': 'Could not find page with ID: p1.'})]
    )
    with client:
        result = _instance(client).notion_get_page({'page_id': 'p1'})

    assert result == {'success': False, 'error': 'Notion API 404 (object_not_found): Could not find page with ID: p1.'}


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_the_node_reads_no_environment_variable(monkeypatch):
    monkeypatch.setenv('NOTION_API_KEY', 'secret_from-env')
    monkeypatch.setenv('ROCKETRIDE_NOTION_APIKEY', 'secret_from-env')
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    try:
        assert 'authorization' not in {name.lower() for name in iglobal.client.headers}
        assert str(iglobal.client.base_url) == f'http://127.0.0.1:7480{_BASE}/'
    finally:
        iglobal.endGlobal()


def test_ending_the_control_closes_its_client(monkeypatch):
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
