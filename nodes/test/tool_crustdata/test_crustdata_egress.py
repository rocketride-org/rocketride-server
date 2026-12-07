# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Crustdata search tools reach Crustdata through their connection at the egress proxy, never with a key of their own.

The node's service declares a ``crustdata`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``), and each
search goes through it with the shared ``post_with_retry`` (``client=``).
These tests run the node on the engine's own base classes against a stand-in
proxy on a local port, or a stand-in upstream on an ``httpx.MockTransport``,
and check: each endpoint's path under the connection's URL, the label and the
engine's token, no key at all (the proxy writes the connection's into
``authorization``), the fixed ``x-api-version`` still sent, the 30-second
timeout on every attempt of the four, and each failure as ``success: false``.
"""

import importlib.util
import json
import sys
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

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_crustdata'

_LOGICAL_TYPE = 'tool_crustdata'

#: The package name the node is loaded under here (the unit tests load it as ``tool_crustdata`` on stubs).
_PACKAGE = '_tool_crustdata_egress_test'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/crustdata'

#: What a stand-in answers a search with.
_REPLY = {'companies': [{'name': 'Acme'}], 'total_count': 1}

#: One search condition.
_CONDITION = {'field': 'basic_info.primary_domain', 'type': '=', 'value': 'acme.com'}

#: httpx's form of the 30-second timeout each attempt is sent with.
_THIRTY = {'connect': 30, 'read': 30, 'write': 30, 'pool': 30}


@pytest.fixture(scope='module')
def node():
    """The node's IGlobal and IInstance modules, loaded as a package on the engine's own base classes."""
    for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
        sys.modules.pop(cached, None)
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, NODE / '__init__.py', submodule_search_locations=[str(NODE)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)
    try:
        yield types.SimpleNamespace(
            IGlobal=importlib.import_module(f'{_PACKAGE}.IGlobal'),
            IInstance=importlib.import_module(f'{_PACKAGE}.IInstance'),
        )
    finally:
        for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
            sys.modules.pop(cached, None)


@pytest.fixture
def waits(monkeypatch):
    """The retry policy's waits, recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


def _iglobal(node, monkeypatch, credential=None):
    """An IGlobal of the node; with a credential, ``self.server`` hands it that connection."""
    iglobal = node.IGlobal.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={})
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(node.IGlobal.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _search(node, client, method='company_search', args=None):
    """One tool call on a control whose client is ``client``, with the node's default page size."""
    glb = types.SimpleNamespace(config=control_config(_LOGICAL_TYPE, {}), client=client)
    instance = bind_call(node.IInstance.IInstance(), glb)
    return getattr(instance, method)(args or {'filters': [_CONDITION]})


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
    return {'success': False, 'filters': [_CONDITION], 'count': 0, 'results': [], 'error': error}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_crustdata_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'crustdata'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'apikey': 'REAL-crustdata-key'})


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    stored = {'defaultLimit': 25, 'apikey': '${ROCKETRIDE_CRUSTDATA_APIKEY}'}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'C', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'defaultLimit': 25}
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


@pytest.mark.parametrize(
    ('method', 'path'), [('company_search', '/company/search'), ('person_search', '/person/search')]
)
def test_a_search_goes_to_the_connections_url_with_the_label_the_api_version_and_no_key(
    node, monkeypatch, method, path
):
    with StandInProxy(_REPLY) as proxy:
        iglobal = _iglobal(node, monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        result = _search(node, iglobal.client, method)
        iglobal.endGlobal()

    assert result['success'] is True
    (request,) = proxy.requests
    headers = request['headers']
    assert request['path'] == f'{_BASE}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into authorization
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)
    # The fixed, non-secret version pin stays
    assert headers['x-api-version'] == '2025-11-01'
    assert request['body'] == {'filters': {'op': 'and', 'conditions': [_CONDITION]}, 'limit': 10}


# =============================================================================
# Retries, timeouts and failures
# =============================================================================


@pytest.mark.parametrize(
    'transient',
    [429, 503, httpx.ReadTimeout('timed out'), httpx.ConnectError('refused')],
    ids=['429', '503', 'timeout', 'connect'],
)
def test_a_transient_failure_is_retried_with_the_30_second_timeout_on_every_attempt(node, transient, waits):
    client, seen = _upstream_client([transient, transient, transient, 200])
    with client:
        result = _search(node, client)

    assert result['success'] is True
    assert [request.extensions['timeout'] for request in seen] == [_THIRTY] * 4
    assert waits == [2, 4, 8]


def test_four_attempts_at_most_then_the_failure_names_the_status(node, waits):
    client, seen = _upstream_client([503])
    with client:
        result = _search(node, client)

    assert len(seen) == 4
    assert result == _failed('Crustdata search request failed (HTTP 503): HTTPError')


def test_a_refused_key_is_not_retried(node, waits):
    client, seen = _upstream_client([401])
    with client:
        result = _search(node, client)

    assert len(seen) == 1
    assert result == _failed('Crustdata search request failed (HTTP 401): HTTPError')


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason(node, waits):
    # R344 L2: it read "(HTTP 403): HTTPError", the proxy's reason dropped
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The crustdata credential does not allow this request'},
    )
    client, seen = _upstream_client([refusal])
    with client:
        result = _search(node, client)

    assert len(seen) == 1
    assert result == _failed(
        'Crustdata search request refused by the egress proxy: The crustdata credential does not allow this request'
    )


def test_a_redirect_is_not_followed_and_fails_the_search(node, waits):
    client, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with client:
        result = _search(node, client)

    assert len(seen) == 1
    assert result == _failed('Crustdata search request failed (HTTP 302): HTTPError')


def test_a_body_that_is_not_json_fails_the_search(node):
    client, _ = _upstream_client([httpx.Response(200, text='<html>not json</html>')])
    with client:
        result = _search(node, client)

    assert result == _failed('Crustdata returned a non-JSON response body')


def test_a_control_with_no_client_fails_the_search_without_raising(node):
    assert _search(node, None) == _failed('Crustdata client is not initialized')


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(node, monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(node, monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_ending_the_control_closes_its_client(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
