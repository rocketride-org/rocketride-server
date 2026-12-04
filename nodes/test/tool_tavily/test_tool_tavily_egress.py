# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Tavily search tool reaches Tavily through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``tavily`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``), and each
search goes through it with the shared ``post_with_retry`` (``client=``).
These tests run the tool's real client against a stand-in proxy on a local
port, or a stand-in upstream on an ``httpx.MockTransport``, and check: Tavily's
search path under the connection's URL, the label and the engine's token, no
key at all (the proxy writes the connection's into ``authorization``), the
30-second timeout on every attempt of the four, and each failure coming back
as ``success: false``.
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

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_tavily'

_LOGICAL_TYPE = 'tool_tavily'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/tavily'

#: What a stand-in answers a search with.
_REPLY = {'results': [{'title': 'Rockets', 'url': 'https://example.com/r', 'content': 'snippet', 'score': 0.9}]}

#: httpx's form of the 30-second timeout each attempt is sent with.
_THIRTY = {'connect': 30, 'read': 30, 'write': 30, 'pool': 30}


def _modules():
    """The node's IGlobal and IInstance modules."""
    return (
        importlib.import_module('nodes.tool_tavily.IGlobal'),
        importlib.import_module('nodes.tool_tavily.IInstance'),
    )


@pytest.fixture(autouse=True)
def public_urls(monkeypatch):
    """Result URLs pass the SSRF guard without a DNS lookup."""
    _, module = _modules()
    monkeypatch.setattr(module, 'validate_public_url', lambda url: url)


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


def _search(client, args):
    """One tool call on a control whose client is ``client``, with the node's default search settings."""
    _, module = _modules()
    glb = types.SimpleNamespace(config=control_config(_LOGICAL_TYPE, {}), client=client)
    return bind_call(module.IInstance(), glb).tavily(args)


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


def _failed(error):
    return {'success': False, 'query': 'q', 'num_results': 0, 'results': [], 'error': error}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_tavily_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'tavily'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'apikey': 'tvly-REAL-key'})


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    stored = {'maxResults': 7, 'apikey': '${ROCKETRIDE_TAVILY_KEY}'}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'T', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'maxResults': 7}
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_search_goes_to_the_connections_url_with_the_label_and_no_key(monkeypatch):
    with StandInProxy(_REPLY) as proxy:
        iglobal = _iglobal(monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        result = _search(iglobal.client, {'query': 'rocket engines', 'time_range': 'week'})
        iglobal.endGlobal()

    assert result['success'] is True
    assert result['results'] == [
        {'title': 'Rockets', 'url': 'https://example.com/r', 'content': 'snippet', 'score': 0.9, 'published_date': None}
    ]
    (request,) = proxy.requests
    headers = request['headers']
    assert request['path'] == f'{_BASE}/search'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into authorization
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)
    assert headers['accept'] == 'application/json'
    assert headers['content-type'] == 'application/json'
    assert request['body'] == {
        'query': 'rocket engines',
        'max_results': 5,
        'search_depth': 'advanced',
        'topic': 'general',
        'time_range': 'week',
    }


# =============================================================================
# Retries, timeouts and failures
# =============================================================================


@pytest.mark.parametrize(
    'transient',
    [429, 503, httpx.ReadTimeout('timed out'), httpx.ConnectError('refused')],
    ids=['429', '503', 'timeout', 'connect'],
)
def test_a_transient_failure_is_retried_with_the_30_second_timeout_on_every_attempt(transient, waits):
    client, seen = _upstream_client([transient, transient, transient, 200])
    with client:
        result = _search(client, {'query': 'q'})

    assert result['success'] is True
    assert [request.extensions['timeout'] for request in seen] == [_THIRTY] * 4
    assert waits == [2, 4, 8]


def test_four_attempts_at_most_then_the_failure_names_the_status(waits):
    client, seen = _upstream_client([503])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 4
    assert result == _failed('Tavily request failed (HTTP 503): HTTPError')


def test_a_transport_failure_on_every_attempt_names_the_failure(waits):
    client, seen = _upstream_client([httpx.ConnectError('refused')])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 4
    assert result == _failed('Tavily request failed: ConnectError')


def test_a_refused_key_is_not_retried(waits):
    client, seen = _upstream_client([401])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 1
    assert result == _failed('Tavily request failed (HTTP 401): HTTPError')


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason(waits):
    # R344 L2: it read "(HTTP 403): HTTPError", the proxy's reason dropped
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The tavily credential does not allow this request'},
    )
    client, seen = _upstream_client([refusal])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 1
    assert result == _failed(
        'Tavily request refused by the egress proxy: The tavily credential does not allow this request'
    )


def test_a_redirect_is_not_followed_and_fails_the_search(waits):
    client, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with client:
        result = _search(client, {'query': 'q'})

    assert len(seen) == 1
    assert result == _failed('Tavily request failed (HTTP 302): HTTPError')


def test_a_body_that_is_not_json_fails_the_search():
    client, _ = _upstream_client([httpx.Response(200, text='<html>not json</html>')])
    with client:
        result = _search(client, {'query': 'q'})

    assert result == _failed('Tavily returned a non-JSON response body')


def test_a_control_with_no_client_fails_the_search_without_raising():
    assert _search(None, {'query': 'q'}) == _failed('Tavily client is not initialized')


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
