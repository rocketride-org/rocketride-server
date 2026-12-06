# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_pipedrive with no API token reaches Pipedrive through its connection, holding no token.

Its service declares the ``pipedrive`` credential with ``when: {"apiToken": [null]}``,
so the server gives a node whose ``apiToken`` is empty a connection, and the egress
proxy sends each request to the connection's company host with its API token in
``x-api-token``. A node with its own token is asked for no connection and runs as
before. Here the node runs on a stand-in proxy (a local HTTP server) through the real
egress session (``ai.egress.sdk.sdk_requests_session``): ``beginGlobal`` builds its API
bases from the connection's URL, a tool's request arrives at the proxy with the label
and the engine's token and no credential of its own, its result is what it was before
the conversion, and a refusal by the proxy is named in the proxy's own words, never
read as Pipedrive's answer, never retried.
"""

from __future__ import annotations

import json
import sys
import threading
import types
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from test._egress import ENGINE_TOKEN, LABEL, egress_credential

# The node's modules, imported under the unit suite's engine stubs
from .test_pipedrive import DEFAULT_GROUPS, IInstance, PipedriveAPIError, clean_deal

from tool_pipedrive.pipedrive_client import (
    PROXY_BROKEN_OFF,
    PROXY_REFUSED,
    ConnectionRoute,
    base_url_for,
    base_url_v2_for,
)

#: The node's IGlobal module (the package re-exports nothing, so take it from sys.modules).
_IGLOBAL = sys.modules['tool_pipedrive.IGlobal']

#: The connection's path at the proxy: ``/h/<type>`` and the type's clientBase.
CONNECTION_PATH = '/h/pipedrive/api'

#: The proxy's refusal sentence: names the type and what was refused, never a value.
REFUSAL = 'The pipedrive credential does not allow this request'

#: A deal as Pipedrive answers it: wider than what the tool returns.
DEAL = {
    'id': 7,
    'title': 'Big deal',
    'value': 1000,
    'currency': 'USD',
    'status': 'open',
    'person_id': {'name': 'Ada', 'value': 3},
    'org_id': {'name': 'Acme', 'value': 4},
    'owner_name': 'Bea',
}


class _StandInProxy:
    """A local HTTP server standing in for the egress proxy: it records each request and answers from ``routes``.

    ``routes`` maps ``(method, path)`` (the path without its query) to ``(status, body, headers)``;
    an unrouted request is answered 404 by "Pipedrive" (no proxy header).
    """

    def __init__(self) -> None:
        self.routes: Dict[Tuple[str, str], Tuple[int, Any, Dict[str, str]]] = {}
        self.requests: List[Dict[str, Any]] = []
        self._httpd: Optional[ThreadingHTTPServer] = None

    def __enter__(self) -> '_StandInProxy':
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                split = urlsplit(self.path)
                proxy.requests.append(
                    {
                        'method': self.command,
                        'path': split.path,
                        'query': parse_qs(split.query),
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                status, body, headers = proxy.routes.get(
                    (self.command, split.path), (404, {'success': False, 'error': 'Not Found'}, {})
                )
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def connection_url(self) -> str:
        """The connection's URL at the stand-in, as ``self.server.credential()`` names it."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{CONNECTION_PATH}'


def _refused(code: str = 'request_not_allowed', sentence: str = REFUSAL) -> Tuple[int, Any, Dict[str, str]]:
    """The proxy's own refusal, as the relay answers one; it also looks like Pipedrive's rate limit."""
    return (
        403,
        {'error': code, 'message': sentence},
        {'x-rr-proxy': 'refused', 'Retry-After': '1', 'x-ratelimit-remaining': '0'},
    )


@pytest.fixture
def proxy() -> Iterator[_StandInProxy]:
    with _StandInProxy() as stand_in:
        yield stand_in


class _Server:
    """``self.server`` for the tests: the connection at the stand-in proxy, and how often it was asked for."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.asked = 0

    def credential(self) -> Any:
        self.asked += 1
        return egress_credential(self.url)


@contextmanager
def _begun(server: _Server, api_token: str = '', company_domain: str = '') -> Iterator[Any]:
    """An IGlobal begun on ``apiToken``/``companyDomain`` (the resolved config) with ``server`` as its engine seam."""
    glob = _IGLOBAL.IGlobal.__new__(_IGLOBAL.IGlobal)
    config = types.SimpleNamespace(apiToken=api_token, companyDomain=company_domain)
    # ``server`` and ``config`` are properties of the engine's base class: the node's own class shadows them
    with patch.object(_IGLOBAL.IGlobal, 'server', server, create=True):
        with patch.object(_IGLOBAL.IGlobal, 'config', config, create=True):
            glob.beginGlobal()
            try:
                yield glob
            finally:
                glob.endGlobal()


@pytest.fixture
def node(proxy: _StandInProxy) -> Iterator[Any]:
    """A node with no API token, begun on its connection at the stand-in proxy, every default group published."""
    with _begun(_Server(proxy.connection_url)) as glob:
        inst = IInstance.__new__(IInstance)
        inst.IGlobal = glob
        inst._call_options = types.SimpleNamespace(read_only=False, tool_groups=DEFAULT_GROUPS, allow_raw_request=True)
        yield inst


def _carries_no_credential(request: Dict[str, Any]) -> None:
    """A request at the proxy: the label and the engine's token, and no credential of the node's own."""
    headers = request['headers']
    assert headers['x-rr-credential'] == LABEL
    assert headers['x-rr-engine'] == ENGINE_TOKEN
    assert 'authorization' not in headers
    assert 'x-api-token' not in headers
    assert 'api_token' not in request['query']


# ---------------------------------------------------------------------------
# The node holds no token, and every request goes to the proxy
# ---------------------------------------------------------------------------


def test_an_empty_api_token_begins_on_the_connection_holding_no_key(proxy):
    from ai.egress.client import EgressRequestsAuth

    server = _Server(proxy.connection_url)
    # A company domain the node still stores is not read: the connection names the company
    with _begun(server, company_domain='other') as glob:
        assert server.asked == 1
        assert glob.base_url == f'{proxy.connection_url}/v1'
        assert glob.base_url_v2 == f'{proxy.connection_url}/v2'
        assert isinstance(glob.token, ConnectionRoute) and str(glob.token) == ''
        assert glob.token.session is glob.session
        assert isinstance(glob.session.auth, EgressRequestsAuth)
        assert glob.session.trust_env is False
    assert glob.session is None and glob.token == ''


def test_an_api_token_runs_as_before_and_asks_for_no_connection(proxy):
    """With apiToken set, the old path runs unchanged: no connection is asked for, no session is built."""
    server = _Server(proxy.connection_url)
    with _begun(server, api_token=' own-token-placeholder ', company_domain='acme') as glob:
        assert server.asked == 0
        assert glob.session is None
        assert glob.token == 'own-token-placeholder' and not isinstance(glob.token, ConnectionRoute)
        assert glob.base_url == base_url_for('acme') == 'https://acme.pipedrive.com/api/v1'
        assert glob.base_url_v2 == base_url_v2_for('acme')


def test_a_tool_reaches_the_proxy_with_no_token_and_returns_as_before(node, proxy):
    proxy.routes[('GET', f'{CONNECTION_PATH}/v1/deals/7')] = (200, {'success': True, 'data': DEAL}, {})

    result = node.deal_get({'deal_id': 7})

    assert result == clean_deal(DEAL)
    [request] = proxy.requests
    assert (request['method'], request['path']) == ('GET', f'{CONNECTION_PATH}/v1/deals/7')
    _carries_no_credential(request)


def test_a_search_tool_reaches_the_v2_api_of_the_same_connection(node, proxy):
    answer = {'success': True, 'data': {'items': []}, 'additional_data': {'next_cursor': None}}
    proxy.routes[('GET', f'{CONNECTION_PATH}/v2/deals/search')] = (200, answer, {})

    result = node.deal_search({'term': 'acme'})

    assert result['items'] == [] and result['more_items_in_collection'] is False
    [request] = proxy.requests
    assert request['path'] == f'{CONNECTION_PATH}/v2/deals/search'
    assert request['query']['term'] == ['acme']
    _carries_no_credential(request)


def test_a_write_sends_its_body_and_no_token(node, proxy):
    proxy.routes[('POST', f'{CONNECTION_PATH}/v1/deals')] = (201, {'success': True, 'data': DEAL}, {})

    result = node.deal_create({'title': 'Big deal'})

    assert result == clean_deal(DEAL)
    [request] = proxy.requests
    assert request['method'] == 'POST' and request['body'] == {'title': 'Big deal'}
    _carries_no_credential(request)


def test_pipedrives_own_error_is_still_pipedrives(node, proxy):
    """An answer without the proxy's header is Pipedrive's, read as before."""
    with pytest.raises(PipedriveAPIError) as exc:
        node.deal_get({'deal_id': 999})
    assert exc.value.status_code == 404
    assert len(proxy.requests) == 1


# ---------------------------------------------------------------------------
# A refusal by the proxy: named in its words, never a rate limit, never retried
# ---------------------------------------------------------------------------


def test_a_refusal_is_named_in_the_proxys_words_and_not_retried(node, proxy):
    proxy.routes[('GET', f'{CONNECTION_PATH}/v1/goals')] = _refused()

    with pytest.raises(ValueError) as exc:
        node.request({'method': 'GET', 'path': '/goals'})

    assert str(exc.value) == f'{PROXY_REFUSED}: {REFUSAL}'
    assert not isinstance(exc.value, PipedriveAPIError)
    assert len(proxy.requests) == 1


def test_a_write_broken_off_after_it_went_out_is_not_called_refused(node, proxy):
    """Pipedrive may have applied a write whose answer the proxy lost: the message says so."""
    sentence = 'Pipedrive did not answer in time'
    proxy.routes[('POST', f'{CONNECTION_PATH}/v1/deals')] = _refused('upstream_slow', sentence)

    with pytest.raises(ValueError) as exc:
        node.deal_create({'title': 'Big deal'})

    assert str(exc.value) == f'{PROXY_BROKEN_OFF}: {sentence}'
    assert len(proxy.requests) == 1
