# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
``post_with_retry`` / ``get_with_retry`` with a ``client``: the egress proxy's httpx client.

A node that reaches its provider through the egress proxy passes the
``httpx.Client`` that ``ai.egress.client.http_client`` builds on its
connection. These tests send through such a client on an
``httpx.MockTransport`` (the stand-in upstream) and check the policy the
requests path has: four attempts, retrying 429, 5xx, timeouts and connection
errors, giving up after the fourth with the last error, never retrying
another 4xx; each attempt sent with the caller's timeout (httpx's
``extensions['timeout']``); and the request carrying the proxy's hooks. One
test pins that without a client the requests path sends exactly what it
always sent.
"""

from __future__ import annotations

import collections
import io
import json as jsonlib

import httpx
import pytest

import ai.common.utils.http_retry as hr
from ai.common.utils import get_with_retry, post_with_retry
from ai.egress.client import Credential, http_client, shared_ssl_context
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

#: The connection's URL at the proxy (the type's name, no clientBase).
_BASE = 'http://127.0.0.1:7480/h/tavily'

#: The label and the engine's token the client's hooks add. Neither is a secret.
_LABEL = '0123456789abcdef0123456789abcdef~tool_1~'
_TOKEN = 'engine-token-for-tests'

#: httpx's form of a 30-second timeout, as each attempt is sent with it.
_THIRTY = {'connect': 30, 'read': 30, 'write': 30, 'pool': 30}


class _Upstream:
    """The stand-in upstream: answers each request with the next of ``replies`` and records it."""

    def __init__(self, *replies):
        """
        Args:
            replies: Each attempt's answer: a status code (a JSON body is sent
                with it) or an exception to raise; the last repeats.
        """
        self.replies = list(replies)
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply, json={'attempt': len(self.requests)})

    @property
    def timeouts(self):
        """Each attempt's timeout, as httpx sent it."""
        return [request.extensions['timeout'] for request in self.requests]


def _client(upstream: _Upstream) -> httpx.Client:
    """The proxy's client for a connection, on the stand-in upstream."""
    credential = Credential(url=_BASE, key=_LABEL, verify=shared_ssl_context(), token=_TOKEN)
    return http_client(credential, transport=httpx.MockTransport(upstream))


def _post(upstream: _Upstream, **kwargs):
    """``post_with_retry`` to ``/search`` through the client, with no waits between attempts."""
    with _client(upstream) as client:
        return post_with_retry('/search', json={'query': 'q'}, base_delay=0, client=client, **kwargs)


# =============================================================================
# The four-attempt policy
# =============================================================================


@pytest.mark.parametrize(
    'transient',
    [
        429,
        500,
        503,
        httpx.ReadTimeout('read timed out'),
        httpx.ConnectTimeout('connect timed out'),
        httpx.ConnectError('connection refused'),
        httpx.RemoteProtocolError('server disconnected'),
    ],
    ids=['429', '500', '503', 'read-timeout', 'connect-timeout', 'connect-error', 'dropped'],
)
def test_a_transient_failure_is_retried_until_the_fourth_attempt_succeeds(transient):
    upstream = _Upstream(transient, transient, transient, 200)
    resp = _post(upstream)

    assert isinstance(resp, httpx.Response)
    assert resp.status_code == 200 and resp.json() == {'attempt': 4}
    assert upstream.timeouts == [_THIRTY] * 4


def test_a_status_that_stays_transient_gives_up_after_four_with_the_status_error():
    upstream = _Upstream(503)
    with pytest.raises(httpx.HTTPStatusError) as raised:
        _post(upstream)

    assert raised.value.response.status_code == 503
    assert len(upstream.requests) == 4


@pytest.mark.parametrize(
    'failure',
    [httpx.ReadTimeout('read timed out'), httpx.ConnectError('connection refused')],
    ids=['timeout', 'connect'],
)
def test_a_transport_failure_that_persists_gives_up_after_four_with_its_own_error(failure):
    upstream = _Upstream(failure)
    with pytest.raises(type(failure)):
        _post(upstream)

    assert len(upstream.requests) == 4


def test_max_attempts_bounds_the_attempts():
    upstream = _Upstream(500)
    with pytest.raises(httpx.HTTPStatusError):
        _post(upstream, max_attempts=2)

    assert len(upstream.requests) == 2


@pytest.mark.parametrize('status', [400, 401, 403, 404, 422])
def test_another_4xx_is_raised_at_once(status):
    upstream = _Upstream(status)
    with pytest.raises(httpx.HTTPStatusError) as raised:
        _post(upstream)

    assert raised.value.response.status_code == status
    assert len(upstream.requests) == 1


def test_a_redirect_without_a_location_is_not_followed_and_is_raised_at_once():
    upstream = _Upstream(302)
    with pytest.raises(httpx.HTTPStatusError):
        _post(upstream)

    assert len(upstream.requests) == 1


def _redirecting(location: str, status: int = 302):
    """An upstream that redirects ``/search`` to ``location`` and answers 200 anywhere else, recording each request."""
    seen = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == '/h/tavily/search':
            return httpx.Response(status, headers={'location': location})
        return httpx.Response(200, json={'at': request.url.path})

    return upstream, seen


def _send(upstream, send: str = 'post', follow: bool = False):
    """``/search`` through the proxy's client on ``upstream``: a JSON POST or a GET with a query."""
    credential = Credential(url=_BASE, key=_LABEL, verify=shared_ssl_context(), token=_TOKEN)
    with http_client(credential, transport=httpx.MockTransport(upstream)) as client:
        client.follow_redirects = follow
        if send == 'post':
            return post_with_retry(
                '/search',
                headers={'content-type': 'application/json'},
                json={'query': 'q'},
                base_delay=0,
                client=client,
            )
        return get_with_retry('/search', params={'q': '1'}, base_delay=0, client=client)


@pytest.mark.parametrize(
    'location',
    [
        # The proxy's rewrite of a redirect on the connection's origin (an absolute URL on it)
        f'{_BASE}/search/',
        # Its rewrite of a path on the upstream's root
        '/h/tavily/search/',
        # A path relative to the request, which already resolves under the type's prefix
        'search/',
    ],
    ids=['absolute', 'proxy-path', 'relative'],
)
@pytest.mark.parametrize('send', ['post', 'get'])
def test_a_redirect_on_the_connections_own_path_is_followed_through_the_proxy(location, send):
    upstream, seen = _redirecting(location)
    resp = _send(upstream, send)

    assert resp.status_code == 200 and resp.json() == {'at': '/h/tavily/search/'}
    assert [str(request.url) for request in seen][1] == f'{_BASE}/search/'
    # The hop is the proxy's: it carries the proxy's hooks and the caller's timeout
    assert seen[1].headers[CREDENTIAL_HEADER] == _LABEL and seen[1].headers[ENGINE_HEADER] == _TOKEN
    assert seen[1].extensions['timeout'] == _THIRTY


@pytest.mark.parametrize(
    'location',
    [
        # Another origin: following it would leave the proxy
        'https://elsewhere.example/search',
        'http://127.0.0.1:7481/h/tavily/search/',
        'https://127.0.0.1:7480/h/tavily/search/',
        '//elsewhere.example/h/tavily/search',
        # The proxy's origin with userinfo: another origin
        'http://user@127.0.0.1:7480/h/tavily/search/',
        # The proxy, but another connection's path, or none
        '/h/exa/search',
        'http://127.0.0.1:7480/search',
        '../exa/search',
        '/h/tavily/../exa/search',
        '/h/tavily/%2e%2e/exa/search',
    ],
)
@pytest.mark.parametrize('follow', [False, True], ids=['client-default', 'client-built-to-follow'])
def test_a_redirect_anywhere_else_is_never_followed_and_is_raised_at_once(location, follow):
    upstream, seen = _redirecting(location)
    with pytest.raises(httpx.HTTPStatusError) as raised:
        _send(upstream, 'post', follow=follow)

    assert raised.value.response.status_code == 302
    assert [request.url.path for request in seen] == ['/h/tavily/search']


@pytest.mark.parametrize(
    'status, method, body',
    [
        # requests' rebuild_method: a 303, and a 302 to anything but a HEAD, becomes a GET; a 301 to a POST too
        (301, 'GET', b''),
        (302, 'GET', b''),
        (303, 'GET', b''),
        # A 307 and a 308 keep the method and the body
        (307, 'POST', b'{"query":"q"}'),
        (308, 'POST', b'{"query":"q"}'),
    ],
)
def test_a_followed_redirect_takes_requests_method_and_body(status, method, body):
    upstream, seen = _redirecting('/h/tavily/next', status)
    _send(upstream, 'post')

    hop = seen[1]
    assert hop.method == method
    assert hop.content.replace(b' ', b'') == body
    if body:
        assert hop.headers['content-type'] == 'application/json'
    else:
        # A body dropped takes the headers that described it along
        assert 'content-type' not in hop.headers and hop.headers.get('content-length') in (None, '0')


def test_a_followed_get_takes_the_targets_query_not_the_first_requests_params_again():
    upstream, seen = _redirecting('/h/tavily/next?page=2')
    _send(upstream, 'get')

    assert [str(request.url) for request in seen] == [f'{_BASE}/search?q=1', f'{_BASE}/next?page=2']


def test_a_redirect_chain_past_the_cap_raises_too_many_redirects_and_is_not_retried():
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={'location': f'{_BASE}/hop{len(seen)}'})

    seen = []
    with pytest.raises(httpx.TooManyRedirects):
        _send(upstream, 'get')

    # The first request and MAX_REDIRECTS hops, in one attempt
    assert len(seen) == hr.MAX_REDIRECTS + 1


def test_a_post_answered_with_a_303_is_never_sent_again_when_its_get_is_retried():
    # The provider acted on the POST (created a record) and points at its result: a 503 on that
    # GET retries the GET, never the POST, which would create a second record
    answers = {'get': [503, 200]}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == 'POST':
            return httpx.Response(303, headers={'location': f'{_BASE}/result'})
        return httpx.Response(answers['get'].pop(0), json={'at': request.url.path})

    seen = []
    response = _send(upstream, 'post')

    assert response.status_code == 200
    assert seen == [('POST', '/h/tavily/search'), ('GET', '/h/tavily/result'), ('GET', '/h/tavily/result')]


def test_a_retried_redirect_get_keeps_its_hops_toward_the_cap():
    # POST -> 303 -> GET hops, one of which answers 503: the retry resumes at the GET the 303 made,
    # with the one hop taken before it, so the retried chain still stops at MAX_REDIRECTS hops
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if request.method == 'POST':
            return httpx.Response(303, headers={'location': f'{_BASE}/hop1'})
        if len(seen) == hr.MAX_REDIRECTS:
            # the last hop the cap allows answers 503 once, then keeps redirecting
            flaky.append(1)
            if len(flaky) == 1:
                return httpx.Response(503)
        return httpx.Response(302, headers={'location': f'{_BASE}/hop{len(seen)}'})

    seen, flaky = [], []
    with pytest.raises(httpx.TooManyRedirects):
        _send(upstream, 'post')

    assert seen.count('POST') == 1
    # The first attempt: the POST and its GETs up to the 503 (hops 1 to MAX_REDIRECTS - 1). The retry: the
    # 303's GET again at hop 1, then on to hop MAX_REDIRECTS, past which the next redirect is too many
    assert len(seen) == 1 + (hr.MAX_REDIRECTS - 1) + hr.MAX_REDIRECTS


def test_a_retried_get_after_a_303_starts_again_at_the_get_the_303_made_not_at_a_later_hop():
    # The GET the 303 made is where a retry starts: a worker a later 307 named that fails is asked
    # for again through the result, which may name a healthy worker this time; the POST is never sent again
    workers = iter(['worker-1', 'worker-2'])

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == 'POST':
            return httpx.Response(303, headers={'location': f'{_BASE}/result'})
        if request.url.path == '/h/tavily/result':
            return httpx.Response(307, headers={'location': f'{_BASE}/{next(workers)}'})
        return httpx.Response(503 if request.url.path.endswith('worker-1') else 200, json={})

    seen = []
    _send(upstream, 'post')

    assert seen == [
        ('POST', '/h/tavily/search'),
        ('GET', '/h/tavily/result'),
        ('GET', '/h/tavily/worker-1'),
        ('GET', '/h/tavily/result'),
        ('GET', '/h/tavily/worker-2'),
    ]


def test_a_retried_redirect_get_is_built_again_with_the_cookies_the_last_answer_set():
    # A 503 on the result that sets a cookie: the retried GET carries it, as a GET built again does
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get('cookie')))
        if request.method == 'POST':
            return httpx.Response(303, headers={'location': f'{_BASE}/result'})
        if request.headers.get('cookie') == 'ticket=1':
            return httpx.Response(200, json={})
        return httpx.Response(503, headers={'set-cookie': 'ticket=1; Path=/'})

    seen = []
    _send(upstream, 'post')

    assert seen == [
        ('POST', '/h/tavily/search', None),
        ('GET', '/h/tavily/result', None),
        ('GET', '/h/tavily/result', 'ticket=1'),
    ]


def test_a_body_dropped_by_a_redirect_takes_the_clients_default_body_headers_along_through_a_later_307():
    # requests pops the body's headers from the prepared request, session defaults included: a GET the
    # 303 made never declares the POST's content type, nor does the 307 after it; the POST itself still does
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == '/h/tavily/search':
            return httpx.Response(303, headers={'location': f'{_BASE}/result'})
        if request.url.path == '/h/tavily/result':
            return httpx.Response(307, headers={'location': f'{_BASE}/worker'})
        return httpx.Response(200, json={})

    seen = []
    with _client(upstream) as client:
        client.headers['content-type'] = 'application/json'
        post_with_retry('/search', json={'query': 'q'}, base_delay=0, client=client)

    assert [request.method for request in seen] == ['POST', 'GET', 'GET']
    assert seen[0].headers['content-type'] == 'application/json'
    assert ['content-type' in request.headers for request in seen[1:]] == [False, False]


class _Stalled(httpx.SyncByteStream):
    """A body that never arrives: reading it times out."""

    def __iter__(self):
        raise httpx.ReadTimeout('the body stalled')


def test_a_303_whose_body_stalls_is_followed_from_its_headers_and_no_post_is_sent_again():
    # The second POST (after a 307) created the record and answered 303; its body never arrives. The
    # 303 is taken from its headers, so the result is read and neither POST is sent a second time
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == '/h/tavily/search':
            return httpx.Response(307, headers={'location': f'{_BASE}/second'})
        if request.url.path == '/h/tavily/second':
            return httpx.Response(303, headers={'location': f'{_BASE}/result'}, stream=_Stalled())
        return httpx.Response(200, json={'at': request.url.path})

    seen = []
    response = _send(upstream, 'post')

    assert response.json() == {'at': '/h/tavily/result'}
    assert seen == [('POST', '/h/tavily/search'), ('POST', '/h/tavily/second'), ('GET', '/h/tavily/result')]


def test_a_final_answer_whose_body_stalls_is_retried_as_a_timeout():
    answers = [httpx.Response(200, stream=_Stalled()), httpx.Response(200, json={'attempt': 2})]

    def upstream(request: httpx.Request) -> httpx.Response:
        return answers.pop(0)

    with _client(upstream) as client:
        response = post_with_retry('/search', json={'query': 'q'}, base_delay=0, client=client)

    assert response.json() == {'attempt': 2}


class _OneShot(io.RawIOBase):
    """A file part that can be read once and never rewound, as a pipe or a socket is."""

    def __init__(self, data: bytes):
        self._data = data

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def readinto(self, buffer) -> int:
        size = min(len(buffer), len(self._data))
        buffer[:size] = self._data[:size]
        self._data = self._data[size:]
        return size


@pytest.mark.parametrize('status', [307, 308])
def test_a_307_is_not_followed_when_it_would_send_a_file_part_again_that_cannot_be_rewound(status):
    # The first POST read the stream: following would send an empty part the provider could accept
    upstream, seen = _redirecting('/h/tavily/next', status)
    with _client(upstream) as client:
        with pytest.raises(httpx.HTTPStatusError) as raised:
            post_with_retry('/search', files={'file': ('a.bin', _OneShot(b'hello'))}, base_delay=0, client=client)

    assert raised.value.response.status_code == status
    assert [request.url.path for request in seen] == ['/h/tavily/search']


@pytest.mark.parametrize('status', [307, 308])
@pytest.mark.parametrize('part', [lambda: b'hello', lambda: io.BytesIO(b'hello')], ids=['bytes', 'seekable'])
@pytest.mark.parametrize('mapping', [dict, collections.UserDict], ids=['dict', 'UserDict'])
def test_a_307_sends_a_bytes_or_seekable_file_part_again_whole(status, part, mapping):
    # CodeRabbit #3741 round 4: any mapping of name to part replays, not only a dict
    upstream, seen = _redirecting('/h/tavily/next', status)
    with _client(upstream) as client:
        post_with_retry('/search', files=mapping({'file': ('a.bin', part())}), base_delay=0, client=client)

    assert [request.url.path for request in seen] == ['/h/tavily/search', '/h/tavily/next']
    assert b'hello' in seen[1].content


def test_a_malformed_request_is_never_retried():
    upstream = _Upstream(httpx.UnsupportedProtocol('no such scheme'))
    with pytest.raises(httpx.UnsupportedProtocol):
        _post(upstream)

    assert len(upstream.requests) == 1


# =============================================================================
# The request
# =============================================================================


def test_each_attempt_carries_the_callers_own_timeout():
    upstream = _Upstream(500, 200)
    _post(upstream, timeout=120)

    assert upstream.timeouts == [{'connect': 120, 'read': 120, 'write': 120, 'pool': 120}] * 2


def test_the_post_goes_under_the_connections_url_with_the_proxys_hooks_and_the_callers_headers():
    upstream = _Upstream(200)
    _post(upstream, headers={'x-api-version': '2025-11-01'})

    (request,) = upstream.requests
    assert request.method == 'POST'
    assert str(request.url) == f'{_BASE}/search'
    assert request.headers[CREDENTIAL_HEADER] == _LABEL
    assert request.headers[ENGINE_HEADER] == _TOKEN
    assert request.headers['x-api-version'] == '2025-11-01'
    assert jsonlib.loads(request.content) == {'query': 'q'}


def test_a_form_mapping_is_sent_as_a_form_and_raw_bytes_as_they_are():
    form, raw = _Upstream(200), _Upstream(200)
    with _client(form) as client:
        post_with_retry('/form', data={'a': '1'}, base_delay=0, client=client)
    with _client(raw) as client:
        post_with_retry('/raw', data=b'\x00raw', headers={'content-type': 'application/octet-stream'}, client=client)

    assert form.requests[0].headers['content-type'] == 'application/x-www-form-urlencoded'
    assert form.requests[0].content == b'a=1'
    assert raw.requests[0].content == b'\x00raw'


def test_files_are_sent_as_multipart():
    upstream = _Upstream(200)
    with _client(upstream) as client:
        post_with_retry('/upload', files={'file': ('a.txt', b'hello')}, base_delay=0, client=client)

    (request,) = upstream.requests
    assert request.headers['content-type'].startswith('multipart/form-data')
    assert b'hello' in request.content


def test_a_get_goes_through_the_client_with_its_query_under_the_same_policy():
    upstream = _Upstream(429, httpx.ConnectError('refused'), 200)
    with _client(upstream) as client:
        resp = get_with_retry(
            '/status', params={'id': 'x 1'}, headers={'accept': 'application/json'}, base_delay=0, client=client
        )

    assert resp.json() == {'attempt': 3}
    assert [request.method for request in upstream.requests] == ['GET'] * 3
    assert str(upstream.requests[0].url) == f'{_BASE}/status?id=x+1'
    assert upstream.requests[0].headers[CREDENTIAL_HEADER] == _LABEL
    assert upstream.timeouts == [_THIRTY] * 3


def test_a_get_gives_up_after_four():
    upstream = _Upstream(httpx.ReadTimeout('read timed out'))
    with _client(upstream) as client:
        with pytest.raises(httpx.ReadTimeout):
            get_with_retry('/status', base_delay=0, client=client)

    assert len(upstream.requests) == 4


# =============================================================================
# Without a client: requests, as always
# =============================================================================


def test_without_a_client_requests_is_sent_exactly_what_it_always_was(monkeypatch):
    sent = []

    class _Ok:
        status_code = 200

        def raise_for_status(self):
            pass

    def fake(url, **kwargs):
        sent.append((url, kwargs))
        return _Ok()

    monkeypatch.setattr(hr.requests, 'post', fake)
    monkeypatch.setattr(hr.requests, 'get', fake)
    post_with_retry('https://api.example.com/search', headers={'h': '1'}, json={'q': 1}, base_delay=0)
    get_with_retry('https://api.example.com/status', headers={'h': '1'}, params={'p': 2}, timeout=7, base_delay=0)

    assert sent == [
        (
            'https://api.example.com/search',
            {'headers': {'h': '1'}, 'json': {'q': 1}, 'data': None, 'files': None, 'timeout': 30},
        ),
        ('https://api.example.com/status', {'headers': {'h': '1'}, 'params': {'p': 2}, 'timeout': 7}),
    ]
