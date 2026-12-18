# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the shared Google Workspace credential/request machinery."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

# Self-sufficient bootstrap: importing the nodes package pulls engine runtime
# modules (depends/rocketlib); stub them if absent so this file never depends
# on a sibling test having run first, then drop what we added.
from unittest.mock import MagicMock

_added = []
for _name in ('depends', 'rocketlib', 'ai', 'ai.common', 'ai.common.utils', 'ai.common.config'):
    if _name not in sys.modules:
        _stub = MagicMock()
        if _name == 'depends':
            _stub.depends = lambda *a, **k: None
        if _name == 'rocketlib':
            _stub.IInstanceBase = object
            _stub.IGlobalBase = object
            _stub.tool_function = lambda **kw: lambda f: f
        sys.modules[_name] = _stub
        _added.append(_name)

_fresh_nodes = 'nodes' not in sys.modules
from nodes.tool_google_workspace import google_client

for _name in _added:
    sys.modules.pop(_name, None)
if _fresh_nodes:
    for _name in [k for k in list(sys.modules) if k == 'nodes' or k.startswith('nodes.')]:
        sys.modules.pop(_name, None)
# Keep a direct reference; tests only touch google_client's pure functions.


def _set_oauth_broker(monkeypatch, value):
    """Put ``--oauth-broker=<value>`` (the server's RR_OAUTH_BROKER_URL) on the command line; None takes it off."""
    argv = [a for a in sys.argv if not a.startswith('--oauth-broker=')]
    monkeypatch.setattr(sys, 'argv', argv + ([f'--oauth-broker={value}'] if value else []))


@pytest.fixture
def service() -> google_client.GoogleService:
    return google_client.GoogleService(
        product='Test',
        api='sheets',
        version='v4',
        superset_scopes=frozenset({'https://www.googleapis.com/auth/spreadsheets'}),
    )


def test_resolve_token_uri_accepts_google_endpoints_and_rejects_untrusted_values(service):
    assert google_client.resolve_token_uri(service, None) == 'https://oauth2.googleapis.com/token'
    assert google_client.resolve_token_uri(service, 'https://accounts.google.com/o/oauth2/token') == (
        'https://accounts.google.com/o/oauth2/token'
    )

    for value in ('http://oauth2.googleapis.com/token', 'https://attacker.example/token', 123):
        with pytest.raises(ValueError, match='Test token_uri'):
            google_client.resolve_token_uri(service, value)


def test_resolve_refresh_url_accepts_broker_hosts_and_rejects_untrusted_values(service):
    assert google_client.resolve_refresh_url(service, 'https://oauth2.rocketride.ai/refresh') == (
        'https://oauth2.rocketride.ai/refresh'
    )
    assert google_client.resolve_refresh_url(service, 'https://oauth.rocketride.ai/refresh') == (
        'https://oauth.rocketride.ai/refresh'
    )
    assert google_client.resolve_refresh_url(service, None) is None

    for value in (
        'http://oauth2.rocketride.ai/refresh',
        'https://attacker.example/refresh',
        'https://oauth2.rocketride.ai.evil.com/refresh',
        'ftp://oauth2.rocketride.ai/refresh',
        123,
    ):
        with pytest.raises(ValueError):
            google_client.resolve_refresh_url(service, value)


def test_resolve_refresh_url_accepts_schemeless_server_broker(monkeypatch, service):
    # The server hands its RR_OAUTH_BROKER_URL to the task as --oauth-broker
    _set_oauth_broker(monkeypatch, 'broker.example.com')
    url = 'https://broker.example.com/refresh'
    assert google_client.resolve_refresh_url(service, url) == url


def test_resolve_refresh_url_ignores_the_broker_variable_in_the_environment(monkeypatch, service):
    # The node reads the task's command line, never the environment
    _set_oauth_broker(monkeypatch, None)
    monkeypatch.setenv('RR_OAUTH_BROKER_URL', 'https://broker.example.com')
    with pytest.raises(ValueError, match='operator sets RR_OAUTH_BROKER_URL on the RocketRide server'):
        google_client.resolve_refresh_url(service, 'https://broker.example.com/refresh')


def test_is_rate_limit_403_prefers_structured_error_body():
    rate = types.SimpleNamespace(
        resp=types.SimpleNamespace(status=403),
        reason='Forbidden',
        content=b'{"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}',
    )
    permission = types.SimpleNamespace(
        resp=types.SimpleNamespace(status=403),
        reason='quotaExceeded appears only in fallback text',
        content=b'{"error": {"errors": [{"reason": "insufficientPermissions"}]}}',
    )

    assert google_client._is_rate_limit_403(rate) is True
    assert google_client._is_rate_limit_403(permission) is False


def test_is_rate_limit_403_falls_back_for_unstructured_bodies():
    rate = types.SimpleNamespace(
        resp=types.SimpleNamespace(status=403),
        reason='quotaExceeded',
        content=b'Forbidden',
    )
    permission = types.SimpleNamespace(
        resp=types.SimpleNamespace(status=403),
        reason='insufficientPermissions',
        content=b'Forbidden',
    )
    not_403 = types.SimpleNamespace(
        resp=types.SimpleNamespace(status=429),
        reason='quotaExceeded',
        content=b'',
    )

    assert google_client._is_rate_limit_403(rate) is True
    assert google_client._is_rate_limit_403(permission) is False
    assert google_client._is_rate_limit_403(not_403) is False


def test_is_rate_limit_403_matches_one_platform_screaming_snake_case():
    """One Platform ErrorInfo reasons are SCREAMING_SNAKE_CASE ('RATE_LIMIT_EXCEEDED'),
    not the legacy camelCase ('rateLimitExceeded') the reason set is written in.
    """
    rate = types.SimpleNamespace(
        resp=types.SimpleNamespace(status=403),
        reason='Forbidden',
        content=json.dumps(
            {
                'error': {
                    'status': 'RESOURCE_EXHAUSTED',
                    'details': [
                        {
                            '@type': 'type.googleapis.com/google.rpc.ErrorInfo',
                            'reason': 'RATE_LIMIT_EXCEEDED',
                        }
                    ],
                }
            }
        ).encode(),
    )
    assert google_client._is_rate_limit_403(rate) is True


def test_error_reason_code_parses_legacy_errors_array():
    exc = types.SimpleNamespace(content=b'{"error": {"errors": [{"reason": "accessNotConfigured"}]}}')
    assert google_client._error_reason_code(exc) == 'accessNotConfigured'


def test_error_reason_code_parses_one_platform_error_info_details():
    """Sheets/Docs (One Platform APIs) carry no errors[] array at all — the reason
    lives in a google.rpc.ErrorInfo entry inside error.details[] instead. This is
    the actual body Google returns for a disabled Sheets/Docs API (#1694).
    """
    body = {
        'error': {
            'code': 403,
            'message': 'Google Sheets API has not been used in project 123456789 before or it is disabled.',
            'status': 'PERMISSION_DENIED',
            'details': [
                {
                    '@type': 'type.googleapis.com/google.rpc.ErrorInfo',
                    'reason': 'SERVICE_DISABLED',
                    'domain': 'googleapis.com',
                }
            ],
        }
    }
    exc = types.SimpleNamespace(content=json.dumps(body).encode())
    assert google_client._error_reason_code(exc) == 'SERVICE_DISABLED'


def test_error_reason_code_ignores_non_error_info_details():
    """A details[] entry that isn't a google.rpc.ErrorInfo (e.g. a Help or LocalizedMessage
    detail with no 'reason' field) must not be mistaken for the reason-carrying entry.
    """
    body = {
        'error': {
            'status': 'PERMISSION_DENIED',
            'details': [{'@type': 'type.googleapis.com/google.rpc.Help', 'links': []}],
        }
    }
    exc = types.SimpleNamespace(content=json.dumps(body).encode())
    assert google_client._error_reason_code(exc) == 'PERMISSION_DENIED'  # falls back to error.status


def test_error_reason_code_falls_back_to_grpc_status_without_error_info():
    body = {'error': {'code': 403, 'message': 'Permission denied.', 'status': 'PERMISSION_DENIED'}}
    exc = types.SimpleNamespace(content=json.dumps(body).encode())
    assert google_client._error_reason_code(exc) == 'PERMISSION_DENIED'


def test_error_reason_code_returns_none_for_malformed_or_empty_bodies():
    assert google_client._error_reason_code(types.SimpleNamespace(content=b'')) is None
    assert google_client._error_reason_code(types.SimpleNamespace(content=b'not json')) is None
    assert google_client._error_reason_code(types.SimpleNamespace()) is None


def _broker_credentials(monkeypatch, service, urlopen, *, token_extra=None):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')
    import googleapiclient.discovery

    monkeypatch.setattr(google_client, '_broker_opener', lambda: types.SimpleNamespace(open=urlopen))
    monkeypatch.setattr(googleapiclient.discovery, 'build', lambda *args, http, **kwargs: http.credentials)
    token = {
        'access_token': 'old-access',
        'refresh_token': 'refresh-token',
        'oauth_server_url': 'https://oauth.rocketride.ai/refresh',
    }
    token.update(token_extra or {})
    return google_client.build_service(
        service,
        'user',
        {'userAuth': json.dumps(token)},
        ['https://www.googleapis.com/auth/spreadsheets'],
    )


def test_broker_refresh_wraps_malformed_response(monkeypatch, service):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')
    from google.auth.exceptions import RefreshError

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'not-json'

    creds = _broker_credentials(monkeypatch, service, lambda *_args, **_kwargs: _Response())
    with pytest.raises(RefreshError, match='malformed response'):
        creds.refresh(None)


def test_broker_refresh_http_rejection_reports_status(monkeypatch, service):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')
    import urllib.error
    from google.auth.exceptions import RefreshError

    def _raise(*_args, **_kwargs):
        raise urllib.error.HTTPError('https://oauth.rocketride.ai/refresh', 401, 'Unauthorized', None, None)

    creds = _broker_credentials(monkeypatch, service, _raise)
    with pytest.raises(RefreshError, match=r'rejected by the broker \(HTTP 401\)'):
        creds.refresh(None)


def test_broker_refresh_missing_access_token_raises_refresh_error(monkeypatch, service):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')
    from google.auth.exceptions import RefreshError

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"expiry_date": 1900000000000}'

    creds = _broker_credentials(monkeypatch, service, lambda *_args, **_kwargs: _Response())
    with pytest.raises(RefreshError, match='no access token'):
        creds.refresh(None)
    assert creds.token == 'old-access'


def test_broker_refresh_without_expiry_clears_stale_expiry(monkeypatch, service):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"access_token": "fresh-token"}'

    creds = _broker_credentials(
        monkeypatch,
        service,
        lambda *_args, **_kwargs: _Response(),
        token_extra={'expiry_date': 1000},
    )
    assert creds.expiry is not None
    creds.refresh(None)
    assert creds.token == 'fresh-token'
    assert creds.expiry is None


def test_broker_refresh_read_timeout_raises_refresh_error(monkeypatch, service):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')
    import socket
    from google.auth.exceptions import RefreshError

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            raise socket.timeout('read timed out')

    creds = _broker_credentials(monkeypatch, service, lambda *_args, **_kwargs: _Response())
    with pytest.raises(RefreshError, match='connection error'):
        creds.refresh(None)


def test_broker_refresh_invalid_expiry_raises_and_keeps_credentials_unchanged(service, monkeypatch):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google.auth.exceptions')
    from google.auth.exceptions import RefreshError

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"access_token": "fresh", "expiry_date": "not-a-number"}'

    monkeypatch.setattr(
        google_client, '_broker_opener', lambda: types.SimpleNamespace(open=lambda *a, **k: _Response())
    )
    monkeypatch.setattr('googleapiclient.discovery.build', lambda *a, **kw: kw['http'].credentials)
    creds = google_client.build_service(
        service,
        'user',
        {
            'userAuth': json.dumps(
                {
                    'access_token': 'stale',
                    'refresh_token': 'refresh',
                    'oauth_server_url': 'https://oauth.rocketride.ai/token',
                }
            )
        },
        ['https://www.googleapis.com/auth/spreadsheets'],
    )
    with pytest.raises(RefreshError, match='invalid expiry_date'):
        creds.refresh(None)
    # the half-update is the bug: neither token nor expiry may have changed
    assert creds.token == 'stale'


def _scripted_request(method, outcomes):
    """Request double whose execute() pops scripted outcomes in order."""
    calls = {'count': 0, 'http_seen': []}

    def execute(http=None):
        calls['http_seen'].append(http)
        index = min(calls['count'], len(outcomes) - 1)
        calls['count'] += 1
        outcome = outcomes[index]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    request = types.SimpleNamespace(method=method, http=None, execute=execute)
    return request, calls


def test_execute_retries_transport_faults_for_get(monkeypatch, service):
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)
    fault = OSError('[SSL] record layer failure (_ssl.c:2580)')
    request, calls = _scripted_request('GET', [fault, fault, {'ok': True}])

    assert google_client.execute(service, request) == {'ok': True}
    assert calls['count'] == 3


def test_execute_gives_up_on_get_after_four_transport_attempts(monkeypatch, service):
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)
    fault = OSError('connection reset by peer')
    request, calls = _scripted_request('GET', [fault])

    with pytest.raises(ValueError, match='request failed'):
        google_client.execute(service, request)
    assert calls['count'] == 4


def test_execute_does_not_retry_transport_faults_for_mutations(monkeypatch, service):
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)
    request, calls = _scripted_request('POST', [OSError('connection reset by peer')])

    with pytest.raises(ValueError, match='request failed'):
        google_client.execute(service, request)
    assert calls['count'] == 1


def test_execute_uses_a_distinct_transport_per_thread(monkeypatch, service):
    import threading

    class FakeAuthorizedHttp:
        def __init__(self, credentials, http=None):
            self.credentials = credentials
            self.http = http

    fake_google_auth = types.SimpleNamespace(AuthorizedHttp=FakeAuthorizedHttp)
    fake_httplib2 = types.SimpleNamespace(Http=lambda **kwargs: object())
    monkeypatch.setitem(sys.modules, 'google_auth_httplib2', fake_google_auth)
    monkeypatch.setitem(sys.modules, 'httplib2', fake_httplib2)

    credentials = object()
    shared = (
        google_client.ThreadTransports()
        .adopt(types.SimpleNamespace(_http=types.SimpleNamespace(credentials=credentials)))
        ._http
    )
    per_thread = {}

    def run(name):
        seen = []
        for _ in range(2):
            request = types.SimpleNamespace(
                method='GET',
                http=shared,
                execute=lambda http=None: seen.append(http) or {},
            )
            google_client.execute(service, request)
        per_thread[name] = seen

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    first, second = per_thread[0], per_thread[1]
    assert first[0] is first[1], 'a thread must reuse its own transport'
    assert second[0] is second[1], 'a thread must reuse its own transport'
    assert first[0] is not second[0], 'threads must not share a transport'
    assert isinstance(first[0], FakeAuthorizedHttp)


def test_execute_retries_a_long_get_rewritten_to_post(monkeypatch, service):
    """A GET past MAX_URI_LENGTH is rewritten to POST in place, yet stays a read."""
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)
    fault = OSError('[SSL] record layer failure (_ssl.c:2580)')
    request, calls = _scripted_request('GET', [fault, fault, {'ok': True}])
    scripted = request.execute

    def execute(http=None):
        request.method = 'POST'  # the in-place rewrite, before the network call
        return scripted(http=http)

    request.execute = execute

    assert google_client.execute(service, request) == {'ok': True}
    assert calls['count'] == 3


def test_execute_treats_a_method_override_header_as_a_read(monkeypatch, service):
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)
    request, calls = _scripted_request('POST', [OSError('connection reset by peer'), {'ok': True}])
    request.headers = {'X-HTTP-Method-Override': 'GET'}

    assert google_client.execute(service, request) == {'ok': True}
    assert calls['count'] == 2


def test_execute_does_not_retry_status_less_programming_errors(monkeypatch, service):
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)
    request, calls = _scripted_request('GET', [ValueError('bad field name')])

    with pytest.raises(ValueError, match='request failed'):
        google_client.execute(service, request)
    assert calls['count'] == 1, 'only transport faults earn a retry'


def test_request_http_evicts_and_closes_beyond_the_cache_bound(monkeypatch):
    closed = []

    class FakeHttp:
        def __init__(self, timeout=None, **kwargs):
            self.timeout = timeout

        def close(self):
            closed.append(self)

    class FakeAuthorizedHttp:
        def __init__(self, credentials, http=None):
            self.credentials = credentials
            self.http = http

    monkeypatch.setitem(sys.modules, 'google_auth_httplib2', types.SimpleNamespace(AuthorizedHttp=FakeAuthorizedHttp))
    monkeypatch.setitem(sys.modules, 'httplib2', types.SimpleNamespace(Http=FakeHttp))
    transports = google_client.ThreadTransports()

    def transport_for(creds):
        shared = transports.adopt(types.SimpleNamespace(_http=types.SimpleNamespace(credentials=creds)))._http
        return google_client._request_http(types.SimpleNamespace(http=shared))

    bound = google_client._TRANSPORT_CACHE_MAX
    credentials = [object() for _ in range(bound)]  # held, so ids stay distinct
    for creds in credentials:
        transport_for(creds)
    assert len(transports._local.by_creds) == bound
    assert closed == []

    # Touch the oldest so recency, not insertion order, decides what goes: a
    # plain FIFO cache would evict credentials[0] here and pass a weaker test.
    reused = transport_for(credentials[0])
    overflow = object()
    transport_for(overflow)

    cache = transports._local.by_creds
    assert len(cache) == bound, 'the per-thread cache must stay bounded'
    assert len(closed) == 1, 'the evicted transport must have its sockets closed'
    assert id(credentials[1]) not in cache, 'the least recently used entry goes first'
    assert cache[id(credentials[0])] is reused, 'a re-touched entry must survive'
    assert id(overflow) in cache


def test_transport_error_types_picks_up_optional_dependencies_lazily(monkeypatch, service):
    """Resolved on first failure, so a late-imported httplib2 still counts."""
    monkeypatch.setattr(google_client._time, 'sleep', lambda seconds: None)

    class FakeHttpLib2Error(Exception):
        """Neither an OSError nor an HTTPException, exactly like the real one."""

    monkeypatch.setitem(sys.modules, 'httplib2', types.SimpleNamespace(HttpLib2Error=FakeHttpLib2Error))
    google_client._transport_error_types.cache_clear()
    try:
        assert FakeHttpLib2Error in google_client._transport_error_types()
        request, calls = _scripted_request('GET', [FakeHttpLib2Error('connection lost'), {'ok': True}])
        assert google_client.execute(service, request) == {'ok': True}
        assert calls['count'] == 2, 'an httplib2 transport fault earns a retry'
    finally:
        google_client._transport_error_types.cache_clear()


def test_request_http_preserves_the_service_transport_timeout(monkeypatch):
    """A rebuilt transport must not fall back to httplib2's indefinite default."""

    class FakeHttp:
        def __init__(self, timeout=None, **kwargs):
            self.timeout = timeout

    class FakeAuthorizedHttp:
        def __init__(self, credentials, http=None):
            self.credentials = credentials
            self.http = http

    monkeypatch.setitem(sys.modules, 'google_auth_httplib2', types.SimpleNamespace(AuthorizedHttp=FakeAuthorizedHttp))
    monkeypatch.setitem(sys.modules, 'httplib2', types.SimpleNamespace(Http=FakeHttp))
    transports = google_client.ThreadTransports()

    def rebuilt(inner_timeout):
        shared = types.SimpleNamespace(credentials=object(), http=FakeHttp(timeout=inner_timeout))
        transports.adopt(types.SimpleNamespace(_http=shared))
        return google_client._request_http(types.SimpleNamespace(http=shared))

    # googleapiclient's build_http() sets 60s by default; a global socket timeout
    # overrides it. Either way the rebuilt transport must carry it over.
    assert rebuilt(60).http.timeout == 60
    assert rebuilt(12.5).http.timeout == 12.5
    # No inner transport to read from: fall back rather than block forever.
    assert rebuilt(None).http.timeout == google_client._DEFAULT_HTTP_TIMEOUT_SEC


def _outbound_setting(monkeypatch, **setting):
    """The server's outbound setting for this test, where google_client's deferred imports find it."""
    from .._real_utils import real_utils

    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(**setting) if setting else None)
    return outbound


def test_the_broker_opener_follows_the_operators_proxy_and_no_other(monkeypatch):
    import urllib.request

    def proxies(opener):
        return [h.proxies for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]

    # No setting: no proxy handler at all (the empty one only keeps urllib's default, which reads the
    # environment, out), whatever the environment names
    monkeypatch.setenv('HTTPS_PROXY', 'http://env-proxy.example:3128')
    _outbound_setting(monkeypatch)
    assert proxies(google_client._broker_opener()) == []
    _outbound_setting(monkeypatch, proxy='http://proxy.corp.example:3128')
    assert {'http': 'http://proxy.corp.example:3128', 'https': 'http://proxy.corp.example:3128'} in proxies(
        google_client._broker_opener()
    )


def test_the_api_transport_takes_the_operators_http_proxy_and_ca_and_says_an_https_proxy_goes_direct(monkeypatch):
    from .._operator_ca import private_ca

    _outbound_setting(monkeypatch)
    http = google_client._new_http(5)
    assert http.proxy_info is None and http.ca_certs == google_client._ca_certs()

    import types as _types

    import httplib2

    # httplib2 reaches a proxy through PySocks; its constant stands in where PySocks is not installed
    monkeypatch.setattr(httplib2, 'socks', _types.SimpleNamespace(PROXY_TYPE_HTTP=3), raising=False)
    pem = private_ca('Workspace test operator CA')
    _outbound_setting(monkeypatch, proxy='http://proxy.corp.example:3128', proxy_auth='ops:p%40ss', ca_pem=pem)
    http = google_client._new_http(5)
    assert (http.proxy_info.proxy_host, http.proxy_info.proxy_port) == ('proxy.corp.example', 3128)
    assert (http.proxy_info.proxy_user, http.proxy_info.proxy_pass) == (b'ops', b'p@ss') or (
        http.proxy_info.proxy_user,
        http.proxy_info.proxy_pass,
    ) == ('ops', 'p@ss')
    assert pem.strip() in Path(http.ca_certs).read_text(encoding='ascii')

    warned = []
    rocketlib = sys.modules.get('rocketlib') or types.ModuleType('rocketlib')
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib)
    monkeypatch.setattr(rocketlib, 'warning', warned.append, raising=False)
    google_client._warn_once.cache_clear()
    _outbound_setting(monkeypatch, proxy='https://proxy.corp.example:8443')
    assert google_client._new_http(5).proxy_info is None
    assert len(warned) == 1 and 'https://' in warned[-1]
    # Once per process: another transport (another thread, another credential) says nothing more
    assert google_client._new_http(5).proxy_info is None
    assert len(warned) == 1

    # Without PySocks, an http proxy cannot be applied either: no proxy, and it says so
    monkeypatch.setattr(httplib2, 'socks', None, raising=False)
    _outbound_setting(monkeypatch, proxy='http://proxy.corp.example:3128')
    assert google_client._new_http(5).proxy_info is None
    assert 'PySocks' in warned[-1]


def test_the_broker_refresh_keeps_the_operators_proxy_whatever_no_proxy_says(monkeypatch):
    import urllib.request

    # urllib's own handler would skip the proxy for a host NO_PROXY names; the node reads nothing from it
    monkeypatch.setenv('NO_PROXY', '*')
    monkeypatch.setenv('no_proxy', '*')
    _outbound_setting(monkeypatch, proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw')
    opener = google_client._broker_opener()
    [handler] = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    request = urllib.request.Request('https://oauth2.rocketride.ai/refresh')
    handler.proxy_open(request, 'http://ops:pw@proxy.corp.example:3128', 'https')
    assert request.host == 'proxy.corp.example:3128' or request._tunnel_host == 'oauth2.rocketride.ai'
    assert request.headers.get('Proxy-authorization', '').startswith('Basic ')


def test_the_broker_refresh_goes_through_an_https_proxy_over_tls_and_says_nothing(monkeypatch):
    # Failing first: with an https:// operator proxy the refresh went direct to the broker, and warned
    import urllib.error
    import urllib.request

    from .._operator_ca import dialed

    warned = []
    rocketlib = sys.modules.get('rocketlib') or types.ModuleType('rocketlib')
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib)
    monkeypatch.setattr(rocketlib, 'warning', warned.append, raising=False)
    google_client._warn_once.cache_clear()
    _outbound_setting(monkeypatch, proxy='https://proxy.corp.example:8443', proxy_auth='ops:pw')
    opener = google_client._broker_opener()
    [handler] = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert handler.proxies == {'http': 'https://ops:pw@proxy.corp.example:8443', 'https': handler.proxies['http']}
    sockets = dialed(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        opener.open(urllib.request.Request('https://oauth2.rocketride.ai/refresh', data=b'{}'), timeout=5)
    assert sockets == [('proxy.corp.example', 8443)]
    assert warned == []
