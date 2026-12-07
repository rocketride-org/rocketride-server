# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Bland AI tool node reaches Bland AI through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``bland`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``): its base URL
is the Bland AI API base at the proxy (the type's clientBase is ``/v1``), and
its hook adds the label and the engine's token to each request. These tests
run the node's real client against a stand-in upstream on a local port and
check what reached it: Bland AI's path under the connection's URL, the label
and the engine's token, no ``authorization`` header at all (the proxy writes
the connection's raw key there), the call's body, and each request's own
timeout (30 s to place or analyze a call, 15 s to read one), as before the
proxy.
"""

from __future__ import annotations

import importlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.controls import control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_bland_ai'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/bland/v1'

_global_mod = importlib.import_module('nodes.tool_bland_ai.IGlobal')
_client_mod = importlib.import_module('nodes.tool_bland_ai.bland_client')


class _Upstream:
    """A local HTTP server standing in for the proxy: records each request, answers ``{"call_id": "c1"}``."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        # An answer in place of the call: (status, headers, JSON body)
        self.answer: Any = None

    def __enter__(self) -> '_Upstream':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                upstream.requests.append(
                    {
                        'method': self.command,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                status, extra, body = upstream.answer or (200, {}, {'call_id': 'c1', 'completed': True})
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _answer
            do_POST = _answer

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


def _iglobal(monkeypatch, credential=None):
    """A control's IGlobal; with a credential, ``self.server`` hands it that connection."""
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config('tool_bland_ai')
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(_global_mod.IGlobal, 'server', SimpleNamespace(credential=lambda: credential))
    return iglobal


def _started(monkeypatch, upstream: _Upstream):
    """An IGlobal past ``beginGlobal``, on a connection whose proxy URL is the stand-in's, recording timeouts."""
    iglobal = _iglobal(monkeypatch, egress_credential(upstream.url(_BASE)))
    iglobal.beginGlobal()
    iglobal.timeouts = []
    iglobal.client.event_hooks['request'].append(lambda request: iglobal.timeouts.append(request.extensions['timeout']))
    return iglobal


def _through_the_proxy(request: Dict[str, Any], method: str, path: str) -> None:
    """One request reached the connection's URL with the label and the engine's token, and no key."""
    headers = request['headers']
    assert (request['method'], request['path']) == (method, f'{_BASE}{path}')
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's raw key in "authorization"
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)


def _seconds(value: int) -> Dict[str, float]:
    return {'connect': value, 'read': value, 'write': value, 'pool': value}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_bland_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'bland'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('tool_bland_ai')
    assert schema is not None, 'tool_bland_ai is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'REAL-bland-key'})


# =============================================================================
# The calls, through a stand-in proxy
# =============================================================================


def test_a_call_is_placed_at_the_connections_url_with_the_label_and_no_key(monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(monkeypatch, upstream)
        result = _client_mod.make_call(
            iglobal.client, phone_number='+15550001', task='say hi', webhook='https://example.com/hook'
        )

    assert result['call_id'] == 'c1'
    (request,) = upstream.requests
    _through_the_proxy(request, 'POST', '/calls')
    # The body as before; the webhook is Bland AI's own outbound and stays
    assert request['body'] == {
        'phone_number': '+15550001',
        'task': 'say hi',
        'voice': 'June',
        'model': 'base',
        'language': 'en',
        'max_duration': 5,
        'record': True,
        'wait_for_greeting': True,
        'temperature': 0.7,
        'webhook': 'https://example.com/hook',
    }
    assert iglobal.timeouts == [_seconds(30)]


def test_a_call_is_read_with_its_id_as_one_path_segment_and_15_seconds(monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(monkeypatch, upstream)
        _client_mod.get_call(iglobal.client, 'c1')
        # An id carrying a slash stays one segment: it cannot address another endpoint
        _client_mod.get_call(iglobal.client, 'a/../b')

    plain, escaped = upstream.requests
    _through_the_proxy(plain, 'GET', '/calls/c1')
    _through_the_proxy(escaped, 'GET', '/calls/a%2F..%2Fb')
    assert iglobal.timeouts == [_seconds(15), _seconds(15)]


def test_a_call_is_analyzed_with_its_questions_and_30_seconds(monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(monkeypatch, upstream)
        _client_mod.analyze_call(iglobal.client, 'c1', goal='g', questions=[['q?', 'string']])

    (request,) = upstream.requests
    _through_the_proxy(request, 'POST', '/calls/c1/analyze')
    assert request['body'] == {'goal': 'g', 'questions': [['q?', 'string']]}
    assert iglobal.timeouts == [_seconds(30)]


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason_and_never_its_address(monkeypatch):
    # R344 L2: httpx's own text named the proxy's internal URL and left out its reason
    with _Upstream() as upstream:
        upstream.answer = (
            403,
            {'x-rr-proxy': 'refused'},
            {'error': 'request_not_allowed', 'message': 'The bland credential does not allow this request'},
        )
        iglobal = _started(monkeypatch, upstream)
        with pytest.raises(RuntimeError) as raised:
            _client_mod.get_call(iglobal.client, 'c1')

    assert str(raised.value) == (
        'Bland AI request refused by the egress proxy: The bland credential does not allow this request'
    )
    assert '127.0.0.1' not in str(raised.value)


def test_a_failure_by_bland_names_its_status_and_message(monkeypatch):
    with _Upstream() as upstream:
        upstream.answer = (400, {}, {'status': 'error', 'message': 'Invalid phone number'})
        iglobal = _started(monkeypatch, upstream)
        with pytest.raises(RuntimeError, match=r'^Bland AI request failed \(HTTP 400\): Invalid phone number$'):
            _client_mod.make_call(iglobal.client, phone_number='+1555', task='t')


def test_a_transport_failure_names_its_kind_and_never_the_proxys_address(monkeypatch):
    # The review of #244: httpx's own exception named the proxy's internal URL
    with _Upstream() as upstream:
        iglobal = _started(monkeypatch, upstream)
    # The stand-in is gone: the connection is refused
    for call in (
        lambda: _client_mod.get_call(iglobal.client, 'c1'),
        lambda: _client_mod.make_call(iglobal.client, phone_number='+1555', task='t'),
        lambda: _client_mod.analyze_call(iglobal.client, 'c1', goal='g'),
    ):
        with pytest.raises(RuntimeError, match=r'^Bland AI request failed: \w+Error$') as raised:
            call()
        assert '127.0.0.1' not in str(raised.value)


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
    with _Upstream() as upstream:
        iglobal = _started(monkeypatch, upstream)
        client = iglobal.client
        iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
