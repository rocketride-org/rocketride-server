# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Exa search tool reaches Exa through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``exa`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``): its base URL
is Exa's API at the proxy and its hook adds the label and the engine's token
to each request. These tests run the tool's real client against a stand-in
proxy on a local port and check what reached it: Exa's search path under the
connection's URL, the label and the engine's token, no key at all (the proxy
writes the connection's into ``x-api-key``), and the node's own 30-second
timeout on every attempt of its retry loop.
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
from test.framework.controls import bind_call, control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_exa_search'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/exa'

#: What the stand-in answers a search with.
_REPLY = {
    'results': [
        {
            'title': 'Rockets',
            'url': 'https://example.com/r',
            'score': 0.9,
            'publishedDate': '2025-01-01',
            'text': 'body',
        }
    ]
}


def _modules():
    """The node's IGlobal and IInstance modules."""
    return (
        importlib.import_module('nodes.tool_exa_search.IGlobal'),
        importlib.import_module('nodes.tool_exa_search.IInstance'),
    )


def _iglobal(monkeypatch, credential=None):
    """An IGlobal of the node; with a credential, ``self.server`` hands it that connection."""
    module, _ = _modules()
    iglobal = module.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType='tool_exa_search', connConfig={})
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(module.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _search(client, args):
    """One tool call on a control whose client is ``client``, with the node's default search settings."""
    _, module = _modules()
    glb = types.SimpleNamespace(config=control_config('tool_exa_search', {}), client=client)
    return bind_call(module.IInstance(), glb).exa_search(args)


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_exa_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'exa'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    stored = {'numResults': 3, 'apikey': '${ROCKETRIDE_EXA_SEARCH_APIKEY}'}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': 'tool_exa_search', 'name': 'E', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'numResults': 3}
    assert [w['message'] for w in result.warnings] == [
        'removed apikey, which tool_exa_search no longer takes; the rest of its config is kept as written'
    ]


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('tool_exa_search')
    assert schema is not None, 'tool_exa_search is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'REAL-exa-key'})


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_search_goes_to_the_connections_url_with_the_label_and_no_key(monkeypatch):
    with StandInProxy(_REPLY) as proxy:
        iglobal = _iglobal(monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        result = _search(iglobal.client, {'query': 'rocket engines', 'include_domains': ['nasa.gov']})
        iglobal.endGlobal()

    assert result['success'] is True
    assert result['results'] == [
        {
            'title': 'Rockets',
            'url': 'https://example.com/r',
            'score': 0.9,
            'published_date': '2025-01-01',
            'author': None,
            'text': 'body',
        }
    ]
    (request,) = proxy.requests
    headers = request['headers']
    assert request['path'] == f'{_BASE}/search'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into x-api-key
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)
    assert headers['accept'] == 'application/json'
    assert headers['content-type'] == 'application/json'
    assert request['body'] == {
        'query': 'rocket engines',
        'numResults': 10,
        'useAutoprompt': True,
        'type': 'auto',
        'includeDomains': ['nasa.gov'],
        'contents': {'text': True},
    }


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


@pytest.fixture
def waits(monkeypatch):
    """The retry loop's waits, recorded instead of slept."""
    _, module = _modules()
    slept = []
    monkeypatch.setattr(module.time, 'sleep', slept.append)
    return slept


@pytest.mark.parametrize('transient', [429, 503, httpx.ReadTimeout('timed out')], ids=['429', '503', 'timeout'])
def test_a_transient_failure_is_retried_with_waits_of_2_4_and_8_seconds(transient, waits):
    client, seen = _upstream_client([transient, transient, transient, 200])
    with client:
        result = _search(client, {'query': 'q'})

    assert result['success'] is True
    assert len(seen) == 4
    assert waits == [2, 4, 8]


def test_a_status_that_stays_transient_is_tried_four_times_at_most(waits):
    client, seen = _upstream_client([503])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 4
    assert waits == [2, 4, 8]
    assert result['success'] is False
    assert result['error'] == 'Exa search request failed (HTTP 503): HTTPError'


def test_a_rate_limit_on_every_attempt_fails_the_search(waits):
    client, seen = _upstream_client([429])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 4
    assert result['error'] == 'Exa search request failed (HTTP 429): HTTPError'


def test_a_timeout_on_every_attempt_fails_the_search(waits):
    client, seen = _upstream_client([httpx.ReadTimeout('timed out')])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 4
    assert waits == [2, 4, 8]
    assert result['success'] is False
    assert result['error'] == 'Exa search: request timed out after all retries'


def test_a_connection_error_is_not_retried_and_names_the_failure(waits):
    """As with requests, whose ConnectionError went to the same handler: one attempt, then the failure."""
    client, seen = _upstream_client([httpx.ConnectError('refused')])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 1
    assert result['error'] == 'Exa search request failed: ConnectError'


def test_a_redirect_is_not_followed_and_fails_the_search(waits):
    client, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 1
    assert result['error'] == 'Exa search request failed (HTTP 302): HTTPError'


def test_a_control_with_no_client_fails_the_search_without_raising():
    assert _search(None, {'query': 'q'}) == {
        'success': False,
        'query': 'q',
        'num_results': 0,
        'results': [],
        'error': 'Exa search client is not initialized',
    }


def test_every_attempt_is_retried_with_the_nodes_own_30_second_timeout(monkeypatch):
    """A 5xx is retried as before (three retries), each attempt with the node's 30 s, not the client's default."""
    _, module = _modules()
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    timeouts = []

    def upstream(request):
        timeouts.append(request.extensions['timeout'])
        return httpx.Response(503 if len(timeouts) < 4 else 200, json=_REPLY)

    client = http_client(egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream))
    with client:
        result = _search(client, {'query': 'q'})

    assert result['success'] is True
    assert timeouts == [{'connect': 30, 'read': 30, 'write': 30, 'pool': 30}] * 4


def test_a_refused_search_is_a_failed_result_naming_the_status():
    def upstream(request):
        return httpx.Response(401, json={'error': 'invalid key'})

    with http_client(
        egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream)
    ) as client:
        result = _search(client, {'query': 'q'})

    assert result['success'] is False
    assert result['error'] == 'Exa search request failed (HTTP 401): HTTPError'


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason():
    # R344 L2: it read "(HTTP 403): HTTPError", the proxy's reason dropped
    def upstream(request):
        return httpx.Response(
            403,
            headers={'x-rr-proxy': 'refused'},
            json={'error': 'request_not_allowed', 'message': 'The exa credential does not allow this request'},
        )

    with http_client(
        egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream)
    ) as client:
        result = _search(client, {'query': 'q'})

    assert result['success'] is False
    assert result['error'] == (
        'Exa search request refused by the egress proxy: The exa credential does not allow this request'
    )


def test_a_reply_that_is_not_json_is_a_failed_result():
    def upstream(request):
        return httpx.Response(200, text='<html>not json</html>')

    with http_client(
        egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream)
    ) as client:
        result = _search(client, {'query': 'q'})

    assert result['success'] is False
    assert result['error'] == 'Exa search request failed: JSONDecodeError'


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_ending_the_control_closes_its_client(monkeypatch):
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
