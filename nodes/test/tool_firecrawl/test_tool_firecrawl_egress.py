# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Firecrawl tool node reaches Firecrawl through its connection at the egress proxy, never with a key of its own.

The node no longer uses firecrawl-py, whose client sends with module-level
``requests.post`` and cannot carry the proxy's hooks. It sends the SDK's two
requests itself (``firecrawl_api``) on the control's httpx client
(``ai.egress.client.http_client`` on ``self.server.credential()``). These tests
pin that against a stand-in upstream on a local port, from Firecrawl's v2
response shapes:

- each request goes to ``/v2/scrape`` or ``/v2/map`` under the connection's
  URL with the label and the engine's token, no key, firecrawl-py 4.60.0's
  body without its ``origin`` attribution (the URL alone), and a bounded
  timeout, 300 s to read and 10 s to connect, where the SDK sent none;
- the fields the node reads reach its outputs as they did through the SDK
  (the content, the metadata with snake_case names and no empty value, the
  links of either shape);
- the errors read as firecrawl-py worded them: a 402 is raised at once; a 429
  is tried five times at most, waiting its Retry-After (60 s at most) or 5 s,
  then raised; a 5xx is retried five times, but a 502 only by the SDK's own
  three attempts, three requests in all (R331); and a scrape whose document
  keeps processing is re-sent after the delay Firecrawl names.
"""

from __future__ import annotations

import importlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import httpx
import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.controls import bind_call, control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_firecrawl'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/firecrawl'

_global_mod = importlib.import_module('nodes.tool_firecrawl.IGlobal')
_instance_mod = importlib.import_module('nodes.tool_firecrawl.IInstance')
_api = importlib.import_module('nodes.tool_firecrawl.firecrawl_api')

#: A scrape's answer, as Firecrawl v2 sends it for a plain scrape (markdown only).
_SCRAPED = {
    'success': True,
    'data': {
        'markdown': '# Example Domain\n\nThis domain is for use in examples.',
        'metadata': {
            'title': 'Example Domain',
            'description': None,
            'language': 'en',
            'viewport': 'width=device-width, initial-scale=1',
            'ogTitle': 'Example',
            'ogLocaleAlternate': ['en_GB'],
            'favicon': 'https://example.com/favicon.ico',
            'sourceURL': 'https://example.com',
            'url': 'https://example.com/',
            'statusCode': 200,
            'scrapeId': 'scrape-1',
            'contentType': 'text/html',
            'proxyUsed': 'basic',
            'cacheState': 'miss',
            'creditsUsed': 1,
            'error': None,
        },
    },
}

#: The metadata the node reported for that answer through firecrawl-py
#: (DocumentMetadata.model_dump(exclude_none=True)): snake_case, no None.
_METADATA = {
    'title': 'Example Domain',
    'language': 'en',
    'viewport': 'width=device-width, initial-scale=1',
    'og_title': 'Example',
    'og_locale_alternate': ['en_GB'],
    'favicon': 'https://example.com/favicon.ico',
    'source_url': 'https://example.com',
    'url': 'https://example.com/',
    'status_code': 200,
    'scrape_id': 'scrape-1',
    'content_type': 'text/html',
    'proxy_used': 'basic',
    'cache_state': 'miss',
    'credits_used': 1,
}

#: A map's answer: the links at the top level, as objects or plain URLs.
_MAPPED = {
    'success': True,
    'links': [{'url': 'https://example.com/a', 'title': 'A', 'description': 'a'}, 'https://example.com/b'],
}

#: Each request's bounded timeout.
_BOUNDED = {'connect': 10.0, 'read': 300.0, 'write': 300.0, 'pool': 300.0}


class _Firecrawl:
    """A local HTTP server standing in for the proxy: answers each request with the next canned answer."""

    def __init__(self, *answers: Tuple[int, Any]) -> None:
        self.answers = list(answers)
        self.requests: List[Dict[str, Any]] = []

    def __enter__(self) -> '_Firecrawl':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                upstream.requests.append(
                    {
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw),
                    }
                )
                status, body, *headers = upstream.answers.pop(0) if len(upstream.answers) > 1 else upstream.answers[0]
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                for name, value in (headers[0] if headers else {}).items():
                    self.send_header(name, value)
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


@pytest.fixture
def sleeps(monkeypatch):
    """Every sleep the retries ask for, recorded instead of slept."""
    asked: List[float] = []
    monkeypatch.setattr(time, 'sleep', asked.append)
    return asked


def _iglobal(monkeypatch, credential=None):
    """A control's IGlobal; with a credential, ``self.server`` hands it that connection."""
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config('tool_firecrawl')
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(_global_mod.IGlobal, 'server', SimpleNamespace(credential=lambda: credential))
    return iglobal


def _tools(monkeypatch, upstream: _Firecrawl):
    """One call's instance over a begun control on the stand-in's connection, recording each request's timeout."""
    iglobal = _iglobal(monkeypatch, egress_credential(upstream.url(_BASE)))
    iglobal.beginGlobal()
    iglobal.timeouts = []
    iglobal.client.event_hooks['request'].append(lambda request: iglobal.timeouts.append(request.extensions['timeout']))
    return bind_call(_instance_mod.IInstance(), iglobal)


def _through_the_proxy(request: Dict[str, Any], path: str, url: str) -> None:
    """One request reached the connection's URL with the label and the engine's token, no key and the SDK's body."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's "Bearer" key in
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)
    # firecrawl-py's body for a plain scrape or map, less its "origin" attribution
    assert request['body'] == {'url': url}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_firecrawl_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'firecrawl'}
    assert 'apikey' not in json.dumps([service['properties'], service.get('propertyDefinitions', {})])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('tool_firecrawl')
    assert schema is not None, 'tool_firecrawl is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'fc-REAL-key'})


def test_firecrawl_py_is_no_longer_a_requirement():
    lines = (NODE / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    assert [line for line in lines if line.strip() and not line.startswith('#')] == ['httpx']


# =============================================================================
# The calls, through a stand-in proxy
# =============================================================================


def test_a_scrape_reaches_the_connections_url_and_its_fields_reach_the_output(monkeypatch):
    with _Firecrawl((200, _SCRAPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        result = tools.scrape_url({'url': ' https://example.com '})
        # html was not asked of Firecrawl, so it falls back to the markdown, as before
        fallback = tools.scrape_url({'url': 'https://example.com', 'format': 'html'})

    assert result == {'success': True, 'content': _SCRAPED['data']['markdown'], 'metadata': _METADATA}
    assert fallback == result
    first, second = upstream.requests
    _through_the_proxy(first, '/v2/scrape', 'https://example.com')
    _through_the_proxy(second, '/v2/scrape', 'https://example.com')
    # Bounded, where firecrawl-py sent no timeout at all
    assert tools.IGlobal.timeouts == [_BOUNDED, _BOUNDED]


def test_a_map_returns_the_url_of_each_link_of_either_shape(monkeypatch):
    with _Firecrawl((200, _MAPPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        result = tools.map_url({'url': 'https://example.com'})

    assert result == {'success': True, 'links': ['https://example.com/a', 'https://example.com/b']}
    (request,) = upstream.requests
    _through_the_proxy(request, '/v2/map', 'https://example.com')
    assert tools.IGlobal.timeouts == [_BOUNDED]


# =============================================================================
# The errors and the retries
# =============================================================================


def test_a_refusal_by_the_egress_proxy_is_named_in_its_words_never_as_firecrawls(monkeypatch, sleeps):
    # R344 L2: it read "Website Not Supported: Failed to scrape. request_not_allowed ..."
    refusal = {'error': 'request_not_allowed', 'message': 'The firecrawl credential does not allow this request'}
    with _Firecrawl((403, refusal, {'x-rr-proxy': 'refused'})) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError) as raised:
            tools.scrape_url({'url': 'https://example.com'})

    assert raised.value.status_code == 403
    assert str(raised.value) == (
        'Firecrawl request refused by the egress proxy: The firecrawl credential does not allow this request'
    )
    assert len(upstream.requests) == 1 and sleeps == []


def test_a_bad_gateway_from_the_egress_proxy_is_still_retried(monkeypatch, sleeps):
    refusal = {'error': 'upstream_unreachable', 'message': 'firecrawl could not be reached'}
    with _Firecrawl((502, refusal, {'x-rr-proxy': 'refused'})) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError, match='refused by the egress proxy: firecrawl could not be reached'):
            tools.map_url({'url': 'https://example.com'})

    assert len(upstream.requests) > 1


def test_payment_required_is_raised_at_once_with_firecrawls_message(monkeypatch, sleeps):
    with _Firecrawl((402, {'success': False, 'error': 'Insufficient credits'})) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError) as raised:
            tools.scrape_url({'url': 'https://example.com'})

    assert raised.value.status_code == 402
    assert str(raised.value) == (
        'Payment Required: Failed to scrape. Insufficient credits - No additional error details provided.'
    )
    assert len(upstream.requests) == 1 and sleeps == []


def test_a_rate_limit_without_retry_after_is_retried_after_five_seconds(monkeypatch, sleeps):
    limited = (429, {'success': False, 'error': 'Rate limit exceeded', 'details': 'retry later'})
    with _Firecrawl(limited, limited, (200, _MAPPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        result = tools.map_url({'url': 'https://example.com'})

    assert result['links'] == ['https://example.com/a', 'https://example.com/b']
    assert len(upstream.requests) == 3 and sleeps == [5, 5]


def test_a_rate_limit_is_tried_five_times_then_raised(monkeypatch, sleeps):
    limited = (429, {'success': False, 'error': 'Rate limit exceeded', 'details': 'retry later'})
    with _Firecrawl(limited) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError) as raised:
            tools.map_url({'url': 'https://example.com'})

    # Firecrawl's own 429, as firecrawl-py worded it
    assert raised.value.status_code == 429
    assert str(raised.value) == 'Rate Limit Exceeded: Failed to map. Rate limit exceeded - retry later'
    assert len(upstream.requests) == 5 and sleeps == [5, 5, 5, 5]


def test_a_rate_limit_waits_what_its_retry_after_asks(monkeypatch, sleeps):
    limited = {'success': False, 'error': 'Rate limit exceeded'}
    answers = ((429, limited, {'Retry-After': '7'}), (429, limited, {'Retry-After': '12.5'}), (200, _MAPPED))
    with _Firecrawl(*answers) as upstream:
        tools = _tools(monkeypatch, upstream)
        result = tools.map_url({'url': 'https://example.com'})

    assert result['links'] == ['https://example.com/a', 'https://example.com/b']
    assert len(upstream.requests) == 3 and sleeps == [7.0, 12.5]


def test_a_retry_after_above_the_ceiling_is_clamped_to_60_seconds(monkeypatch, sleeps):
    limited = (429, {'success': False, 'error': 'Rate limit exceeded'}, {'Retry-After': '600'})
    with _Firecrawl(limited, (200, _MAPPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        tools.map_url({'url': 'https://example.com'})

    assert len(upstream.requests) == 2 and sleeps == [60.0]


def test_retry_after_reads_seconds_or_an_http_date_and_ignores_anything_else():
    assert _api._retry_after('7') == 7.0
    # A date already past asks for no wait at all
    assert _api._retry_after('Wed, 21 Oct 2015 07:28:00 GMT') == 0.0
    assert _api._retry_after('soon') is None
    assert _api._retry_after('') is None
    assert _api._retry_after('nan') is None


def test_a_server_error_is_retried_five_times_then_raised(monkeypatch, sleeps):
    with _Firecrawl((500, {'success': False, 'error': 'boom'})) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError, match=r'^Internal Server Error: Failed to scrape\. boom - '):
            tools.scrape_url({'url': 'https://example.com'})

    assert len(upstream.requests) == 6 and sleeps == [5] * 5


def test_a_bad_gateway_is_first_retried_as_firecrawl_py_did(monkeypatch, sleeps):
    with _Firecrawl((502, b''), (200, _MAPPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        result = tools.map_url({'url': 'https://example.com'})

    assert result['links'] == ['https://example.com/a', 'https://example.com/b']
    assert len(upstream.requests) == 2 and sleeps == [0.5]


def _counted(monkeypatch, *statuses: int) -> Tuple[Any, List[httpx.Request]]:
    """
    One call's instance whose client answers on a fake transport, and the list of requests it was sent.

    Each request is answered with the next status (the last repeating): a 200
    with the call's success body, anything else with an error body.
    """
    sent: List[httpx.Request] = []
    answers = list(statuses)

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        status = answers.pop(0) if len(answers) > 1 else answers[0]
        if status != 200:
            return httpx.Response(status, json={'success': False, 'error': 'Bad gateway'})
        return httpx.Response(200, json=_SCRAPED if request.url.path.endswith('/v2/scrape') else _MAPPED)

    iglobal = _iglobal(monkeypatch)
    iglobal.client = httpx.Client(base_url=f'http://firecrawl.test{_BASE}', transport=httpx.MockTransport(answer))
    return bind_call(_instance_mod.IInstance(), iglobal), sent


@pytest.mark.parametrize('action', ['scrape_url', 'map_url'])
def test_a_persistent_bad_gateway_makes_three_requests_in_all(monkeypatch, sleeps, action):
    # R331: one retry layer for a 502, the transport retry's three attempts;
    # the wrapper retrying it as well made 6 x 3 = 18 requests per call
    tools, sent = _counted(monkeypatch, 502)
    with pytest.raises(_api.FirecrawlError) as raised:
        getattr(tools, action)({'url': 'https://example.com'})

    assert raised.value.status_code == 502
    assert len(sent) == 3
    # The transport retry's own backoff, and no other wait
    assert sleeps == [0.5, 1.0]


@pytest.mark.parametrize('action', ['scrape_url', 'map_url'])
def test_a_success_after_one_bad_gateway_makes_two_requests(monkeypatch, sleeps, action):
    tools, sent = _counted(monkeypatch, 502, 200)
    result = getattr(tools, action)({'url': 'https://example.com'})

    assert result['success'] is True
    assert len(sent) == 2 and sleeps == [0.5]


def test_a_non_json_error_is_worded_as_firecrawl_py_worded_it(monkeypatch, sleeps):
    with _Firecrawl((418, b'teapot')) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError) as raised:
            tools.map_url({'url': 'https://example.com'})

    assert str(raised.value) == (
        'Unexpected error during map: Status code 418. Server returned non-JSON response: teapot - '
        'Full response status: 418'
    )


def test_an_answer_without_success_is_an_error(monkeypatch, sleeps):
    with _Firecrawl((200, {'success': False, 'error': 'no'})) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError, match=r'^Unexpected error during scrape: Status code 200\. no'):
            tools.scrape_url({'url': 'https://example.com'})


@pytest.mark.parametrize('status', [301, 302, 307, 308])
@pytest.mark.parametrize('action', ['scrape_url', 'map_url'])
def test_a_redirect_is_an_error_even_with_a_successful_body(monkeypatch, sleeps, status, action):
    # No redirect is followed: a 3xx fails the request whatever its body says, and is not retried
    answer = (status, {'success': True, **_SCRAPED, **_MAPPED}, {'location': 'https://elsewhere.example/'})
    with _Firecrawl(answer) as upstream:
        tools = _tools(monkeypatch, upstream)
        with pytest.raises(_api.FirecrawlError) as raised:
            getattr(tools, action)({'url': 'https://example.com'})

    assert raised.value.status_code == status
    assert len(upstream.requests) == 1 and sleeps == []


def test_a_scrape_whose_document_keeps_processing_is_resent_after_firecrawls_delay(monkeypatch, sleeps):
    processing = {
        'success': False,
        'error': 'Scrape timed out',
        'code': 'SCRAPE_TIMEOUT',
        'details': {'state': 'processing_continues', 'retryAfterSeconds': 7},
    }
    with _Firecrawl((408, processing), (200, _SCRAPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        result = tools.scrape_url({'url': 'https://example.com'})

    assert result['content'] == _SCRAPED['data']['markdown']
    assert len(upstream.requests) == 2 and sleeps == [7.0]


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
    with _Firecrawl((200, _MAPPED)) as upstream:
        tools = _tools(monkeypatch, upstream)
        client = tools.IGlobal.client
        tools.IGlobal.endGlobal()

    assert client.is_closed and tools.IGlobal.client is None
