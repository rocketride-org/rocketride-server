# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Apify tool node reaches Apify through its connection at the egress proxy, never with a token of its own.

The node's service declares an ``apify`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` builds the ApifyClient with
``ApifyClient.with_custom_http_client``: a placeholder token, the connection's
proxy URL (which ends with the type's clientBase, ``/v2``) and the node's
``EgressHttpClient``, which sends each of the SDK's requests through the httpx
client ``ai.egress.sdk.sdk_http_client`` builds. These tests run the real
apify-client against a stand-in upstream on a local port and check what
reached it: each of ``call()``'s requests (start, run and Actor reads, the
wait, the log) and the dataset read under the connection's URL, the label and
the engine's token, the placeholder token only, and the SDK's own timeout on
each request: none for the start, the wait and the log stream, its 360 s tier
for reads. The log stream passes through chunk by chunk.
"""

from __future__ import annotations

import contextvars
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List

import pytest

pytest.importorskip('apify_client')

import rocketlib  # noqa: E402
from rocketlib import GatewayError  # noqa: E402
from rocketlib.config import ConfigError, resolveConfig  # noqa: E402

from ai.egress.client import PLACEHOLDER_KEY, set_binding_source  # noqa: E402
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402

from test._egress import ENGINE_TOKEN, LABEL, egress_credential  # noqa: E402
from test.framework.controls import bind_call, control_config  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_apify'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/apify/v2'

_TIME = '2026-01-01T00:00:00.000Z'

#: An Actor run that has already succeeded, as the API reports it.
_RUN = {
    'id': 'run-1',
    'actId': 'act-1',
    'userId': 'u-1',
    'startedAt': _TIME,
    'status': 'SUCCEEDED',
    'meta': {'origin': 'API'},
    'stats': {'restartCount': 0, 'resurrectCount': 0, 'computeUnits': 0},
    'options': {'build': 'latest', 'timeoutSecs': 120, 'memoryMbytes': 1024, 'diskMbytes': 2048},
    'buildId': 'b-1',
    'defaultKeyValueStoreId': 'kv-1',
    'defaultDatasetId': 'ds-1',
    'defaultRequestQueueId': 'rq-1',
}

#: The Actor the run belongs to.
_ACTOR = {
    'id': 'act-1',
    'name': 'a',
    'userId': 'u-1',
    'username': 'apify',
    'isPublic': True,
    'createdAt': _TIME,
    'modifiedAt': _TIME,
    'stats': {},
    'versions': [],
    'defaultRunOptions': {'build': 'latest', 'timeoutSecs': 120, 'memoryMbytes': 1024},
}

#: The run's dataset items.
_ITEMS = [{'n': 0}, {'n': 1}]

#: The run's log, sent in chunks.
_LOG_CHUNKS = [f'2026-01-01T00:00:0{index}.000Z line {index}\n'.encode() for index in range(3)]


class _Apify:
    """A local HTTP server standing in for the proxy in front of Apify: records each request, answers by path."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        #: Where a request for dataset ds-moved's items is redirected (another host)
        self.redirect_to = ''

    def __enter__(self) -> '_Apify':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, body: bytes, content_type: str = 'application/json', headers=None) -> None:
                self.send_response(200)
                self.send_header('content-type', content_type)
                self.send_header('content-length', str(len(body)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def _log(self) -> None:
                self.send_response(200)
                self.send_header('content-type', 'text/plain')
                self.send_header('transfer-encoding', 'chunked')
                self.end_headers()
                try:
                    for chunk in _LOG_CHUNKS:
                        self.wfile.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')
                        self.wfile.flush()
                    self.wfile.write(b'0\r\n\r\n')
                except ConnectionError:
                    # The SDK's StreamedLog closes the stream once the run has ended
                    self.close_connection = True

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                path = self.path.split('?', 1)[0]
                upstream.requests.append(
                    {
                        'method': self.command,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': raw,
                    }
                )
                if path == f'{_BASE}/actors/apify~a/runs' or path == f'{_BASE}/actor-runs/run-1':
                    self._send(json.dumps({'data': _RUN}).encode())
                elif path == f'{_BASE}/actors/act-1':
                    self._send(json.dumps({'data': _ACTOR}).encode())
                elif path == f'{_BASE}/actor-runs/run-1/log':
                    self._log()
                elif path == f'{_BASE}/datasets/ds-moved/items':
                    self.send_response(302)
                    self.send_header('location', upstream.redirect_to)
                    self.send_header('content-length', '0')
                    self.end_headers()
                elif path == f'{_BASE}/datasets/ds-1/items':
                    pages = {'total': '2', 'offset': '0', 'count': '2', 'limit': '100', 'desc': 'false'}
                    self._send(
                        json.dumps(_ITEMS).encode(),
                        headers={f'x-apify-pagination-{name}': value for name, value in pages.items()},
                    )
                else:
                    self.send_response(404)
                    self.send_header('content-length', '0')
                    self.end_headers()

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


@pytest.fixture(scope='module')
def node():
    """The node's IGlobal and IInstance modules, on the real SDK, with ``depends`` a no-op (the SDK is installed)."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    names = ('depends', 'nodes.tool_apify.egress_http', 'nodes.tool_apify.IGlobal', 'nodes.tool_apify.IInstance')
    absent = object()
    saved = {name: sys.modules.get(name, absent) for name in names}
    sys.modules['depends'] = depends
    for name in names[1:]:
        sys.modules.pop(name, None)
    try:
        modules = SimpleNamespace(
            IGlobal=importlib.import_module('nodes.tool_apify.IGlobal'),
            IInstance=importlib.import_module('nodes.tool_apify.IInstance'),
        )
    finally:
        # ``depends`` is only read at import: put everything back before any test runs
        for name, previous in saved.items():
            if previous is absent:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return modules


def _iglobal(node, monkeypatch, credential=None):
    """A control's IGlobal; with a credential, ``self.server`` hands it that connection."""
    iglobal = node.IGlobal.IGlobal()
    iglobal._config_restricted = control_config('tool_apify')
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(node.IGlobal.IGlobal, 'server', SimpleNamespace(credential=lambda: credential))
    return iglobal


def _started(node, monkeypatch, upstream: _Apify):
    """An IGlobal past ``beginGlobal`` on the stand-in's connection, recording each request's path and timeout."""
    iglobal = _iglobal(node, monkeypatch, egress_credential(upstream.url(_BASE)))
    iglobal.beginGlobal()
    iglobal.sent = []
    iglobal.client.http_client._client.event_hooks['request'].append(
        lambda request: iglobal.sent.append((request.method, request.url.path, request.extensions['timeout']))
    )
    return iglobal


def _through_the_proxy(request: Dict[str, Any]) -> None:
    """One request reached the connection's URL with the label, the engine's token and the placeholder token only."""
    headers = request['headers']
    assert request['path'].startswith(f'{_BASE}/')
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


_NONE = {'connect': None, 'read': None, 'write': None, 'pool': None}
_TIER_LONG = {'connect': 360, 'read': 360, 'write': 360, 'pool': 360}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_apify_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'apify'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('tool_apify')
    assert schema is not None, 'tool_apify is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'REAL-apify-token'})


# =============================================================================
# The SDK, through a stand-in proxy
# =============================================================================


def test_an_actor_run_goes_to_the_connections_url_with_the_sdks_own_timeouts(node, monkeypatch):
    with _Apify() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        instance = bind_call(node.IInstance.IInstance(), iglobal)
        result = instance.run_actor({'actor_id': 'apify/a', 'run_input': {'q': 1}, 'limit': 5})
        iglobal.endGlobal()

    assert result == {'success': True, 'dataset_id': 'ds-1', 'count': 2, 'items': _ITEMS}
    for request in upstream.requests:
        _through_the_proxy(request)

    start = next(request for request in upstream.requests if request['method'] == 'POST')
    assert start['path'].startswith(f'{_BASE}/actors/apify~a/runs?')
    assert json.loads(start['body']) == {'q': 1}

    timeouts = {}
    for method, path, timeout in iglobal.sent:
        timeouts.setdefault((method, path.removeprefix(_BASE)), []).append(timeout)
    # Starting the run and waiting for it carry no timeout (call()'s no_timeout; the wait is bounded by
    # wait_duration, the node's run timeout), as before the proxy, not httpx's 5 s default
    assert timeouts[('POST', '/actors/apify~a/runs')] == [_NONE]
    assert _NONE in timeouts[('GET', '/actor-runs/run-1')]
    # The Actor and the dataset are read with the SDK's long tier, 360 s
    assert all(timeout == _TIER_LONG for timeout in timeouts[('GET', '/actors/act-1')])
    assert timeouts[('GET', '/datasets/ds-1/items')] == [_TIER_LONG]
    # The run's log was read through the proxy too (streamed, or whole if the run ended first)
    assert ('GET', '/actor-runs/run-1/log') in timeouts


def test_the_runs_log_streams_through_the_proxy_chunk_by_chunk(node, monkeypatch):
    with _Apify() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        log = iglobal.client.run('run-1').log()
        # As the SDK's StreamedLog opens it: raw, with no timeout, held open for the whole run
        with log.stream(raw=True, timeout='no_timeout') as response:
            chunks = list(response.iter_bytes())
        iglobal.endGlobal()

    assert b''.join(chunks) == b''.join(_LOG_CHUNKS)
    (request,) = upstream.requests
    _through_the_proxy(request)
    assert request['path'].startswith(f'{_BASE}/actor-runs/run-1/log?')
    assert 'stream=true' in request['path'] and 'raw=true' in request['path']
    assert iglobal.sent == [('GET', f'{_BASE}/actor-runs/run-1/log', _NONE)]


# =============================================================================
# The binding (R396): the SDK's own threads name the request the call was made in
# =============================================================================


@pytest.fixture
def bound():
    """A binding source read from a context variable, as the engine's is (a request tree current in the context)."""
    current = contextvars.ContextVar('binding', default='')
    set_binding_source(current.get)
    token = current.set('c' * 32)
    try:
        yield current.get()
    finally:
        current.reset(token)
        set_binding_source(None)


def test_every_request_of_a_run_names_the_calls_binding_the_log_streams_included(node, monkeypatch, bound):
    # Failing first: call() streams the log and watches the status on raw threads of the SDK's own, which start
    # in an empty context, so those requests named the explicit none instead of the call's binding
    with _Apify() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        instance = bind_call(node.IInstance.IInstance(), iglobal)
        instance.run_actor({'actor_id': 'apify/a', 'run_input': {}, 'limit': 5})
        iglobal.endGlobal()

    assert any(request['path'].startswith(f'{_BASE}/actor-runs/run-1/log') for request in upstream.requests)
    assert {request['headers'].get('x-rr-binding') for request in upstream.requests} == {bound}


def test_a_raw_thread_starts_with_no_request_and_a_context_thread_with_its_starters(bound):
    # the apify-client shape: a library's raw thread names the explicit none; the same work on a ContextThread
    # (what the SDK's modules are given) names the starter's binding
    from ai.egress.client import sent_binding
    from ai.egress.label import NO_BINDING

    egress_http = importlib.import_module('nodes.tool_apify.egress_http')
    seen = []
    for kind in (threading.Thread, egress_http.ContextThread):
        thread = kind(target=lambda: seen.append(sent_binding()), daemon=True)
        thread.start()
        thread.join(5)
    assert seen == [NO_BINDING, bound]


def test_the_sdks_modules_are_given_the_context_thread_once(monkeypatch):
    egress_http = importlib.import_module('nodes.tool_apify.egress_http')
    by_module = ModuleType('apify_client._test_by_module')
    by_module.threading = threading
    by_name = ModuleType('apify_client._test_by_name')
    by_name.Thread = threading.Thread
    elsewhere = ModuleType('not_apify._test')
    elsewhere.threading = threading
    for module in (by_module, by_name, elsewhere):
        monkeypatch.setitem(sys.modules, module.__name__, module)

    assert egress_http.carry_context_into_sdk_threads() >= 2
    assert by_module.threading.Thread is egress_http.ContextThread
    assert by_module.threading.Event is threading.Event  # everything else as it is
    assert by_name.Thread is egress_http.ContextThread
    assert elsewhere.threading is threading  # another package's threads are left alone
    # a second call finds nothing left to replace among these
    egress_http.carry_context_into_sdk_threads()
    assert by_module.threading.Thread is egress_http.ContextThread and by_name.Thread is egress_http.ContextThread


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(node, monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(node, monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_a_redirect_to_another_host_is_not_followed_and_surfaces_as_an_error(node, monkeypatch):
    """An off-origin redirect would connect straight out from the engine: the transport never follows one."""
    from apify_client.errors import ApifyApiError

    with _Apify() as upstream, _Apify() as elsewhere:
        upstream.redirect_to = elsewhere.url('/storage/items.json')
        iglobal = _started(node, monkeypatch, upstream)
        with pytest.raises(ApifyApiError) as raised:
            iglobal.client.dataset('ds-moved').list_items(limit=5)
        iglobal.endGlobal()

    assert raised.value.status_code == 302
    # Asked once (a 3xx is not retried), and the other host never reached
    (request,) = upstream.requests
    _through_the_proxy(request)
    assert elsewhere.requests == []


def test_ending_the_control_closes_the_client_the_sdk_sends_through(node, monkeypatch):
    with _Apify() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        transport = iglobal.client.http_client._client
        iglobal.endGlobal()

    assert transport.is_closed and iglobal.client is None
