# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Google Workspace keeps its per-thread transports on the caller's IGlobal, and endGlobal closes them.

The IGlobal builds one discovery service per access tier and adopts it into
its own per-thread transports: every request a thread sends on it reuses that
thread's one transport, which reads no proxy or trust roots from the
environment. endGlobal closes the service and every transport. Nothing of a
caller's is kept at module scope.

The service's own transport and the broker refresh read nothing from the
environment either: with HTTPS_PROXY set, the service is built on a transport
with no proxy, and the refresh token goes to the broker, not the proxy.

The Google transports and the network are stand-ins, so nothing reaches
Google or the broker. Nothing from the engine is imported at module scope.
"""

from __future__ import annotations

import importlib
import json
import sys
import threading
from types import SimpleNamespace

import pytest

#: A proxy the engine's environment names; nothing the node sends may go through it.
_PROXY = 'http://proxy.example:3128'

#: The broker host a token's refresh URL names.
_BROKER = 'oauth.rocketride.ai'


@pytest.fixture
def proxied(monkeypatch):
    """The environment names a proxy for every scheme and exempts no host."""
    for name in ('HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy'):
        monkeypatch.setenv(name, _PROXY)
    for name in ('NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)


class _Recorder:
    """What the stand-ins built and closed."""

    def __init__(self):
        self.services = []
        self.transports = []
        self.closed = []


def _stand_ins(monkeypatch, rec: _Recorder) -> None:
    """The transport libraries as stand-ins that record what they build and close."""

    class Http:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def close(self):
            rec.closed.append(self)

    class AuthorizedHttp:
        def __init__(self, credentials, http=None):
            self.credentials = credentials
            self.http = http
            rec.transports.append(self)

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args, **_kwargs: None))
    monkeypatch.setitem(sys.modules, 'httplib2', SimpleNamespace(Http=Http))
    monkeypatch.setitem(sys.modules, 'google_auth_httplib2', SimpleNamespace(AuthorizedHttp=AuthorizedHttp))


def _service(rec: _Recorder, cfg, scopes):
    """A discovery service as build_service returns one: its own transport, and close()."""

    class Service:
        def __init__(self):
            self._http = SimpleNamespace(credentials=object(), http=SimpleNamespace(timeout=60))
            self.closed = False

        def close(self):
            self.closed = True

    service = Service()
    rec.services.append(service)
    return service


def test_transports_are_the_callers_and_end_global_closes_them(monkeypatch):
    rec = _Recorder()
    _stand_ins(monkeypatch, rec)
    lifecycle = importlib.import_module('nodes.tool_google_workspace.IGlobal')
    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')
    sheets = importlib.import_module('nodes.tool_google_workspace.sheets.IGlobal')
    monkeypatch.setattr(lifecycle, 'build_service', lambda svc, auth, cfg, scopes: _service(rec, cfg, scopes))

    class _Global(sheets.IGlobal):
        """The Sheets IGlobal with the control's config the engine would give it."""

        config = {'authType': 'service'}

    glb = _Global()
    glb.beginGlobal()

    # One service per tier, built once however many calls ask for it
    service = glb.service_for('write')
    assert glb.service_for('write') is service and len(rec.services) == 1

    def send(seen):
        request = SimpleNamespace(method='GET', http=service._http, execute=lambda http=None: seen.append(http) or {})
        google_client.execute(sheets.IGlobal.SERVICE, request)

    # Two calls on this thread reuse its one transport; another thread gets its own
    here, there = [], []
    send(here)
    send(here)
    worker = threading.Thread(target=lambda: (send(there), send(there)))
    worker.start()
    worker.join()
    assert here[0] is here[1] and there[0] is there[1] and here[0] is not there[0]
    assert rec.transports == [here[0], there[0]]

    # They read nothing from the environment: no proxy, and their own trust roots
    for transport in rec.transports:
        assert transport.http.kwargs['proxy_info'] is None
        assert transport.http.kwargs['ca_certs']
        assert transport.http.kwargs['timeout'] == 60

    # Nothing of the caller's at module scope
    assert not hasattr(google_client, '_thread_transport')
    assert rec.closed == [] and not service.closed

    glb.endGlobal()
    assert service.closed
    assert sorted(map(id, rec.closed)) == sorted(id(transport.http) for transport in rec.transports)


def _user_service(monkeypatch, google_client):
    """Build a user-OAuth service whose token refreshes through the broker; return what build() was given."""
    import googleapiclient.discovery

    given = {}
    monkeypatch.setattr(googleapiclient.discovery, 'build', lambda *args, **kwargs: given.update(kwargs) or given)
    token = {'access_token': 'old', 'refresh_token': 'refresh', 'oauth_server_url': f'https://{_BROKER}/refresh'}
    service = google_client.GoogleService(product='Google Sheets', api='sheets', version='v4')
    google_client.build_service(
        service, 'user', {'userAuth': json.dumps(token)}, ['https://www.googleapis.com/auth/spreadsheets']
    )
    return given


def test_the_service_is_built_on_a_transport_that_follows_no_environment_proxy(monkeypatch, proxied):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google_auth_httplib2')
    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')

    given = _user_service(monkeypatch, google_client)

    # build() gets the node's own transport, so it builds none that reads the environment
    assert 'credentials' not in given
    http = given['http'].http
    assert http.proxy_info is None and http.ca_certs
    # As googleapiclient's build_http(): its timeout, and 308 is not followed
    assert http.timeout == 60 and 308 not in http.redirect_codes


def test_the_broker_refresh_goes_to_the_broker_not_an_environment_proxy(monkeypatch, proxied):
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google_auth_httplib2')
    import urllib.request

    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')

    class _Answer:
        """The broker's answer, as an HTTPS connection would hand it back."""

        code, msg = 200, 'OK'

        def info(self):
            return {}

        def read(self):
            return b'{"access_token": "fresh"}'

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    # Where each HTTPS request would connect: its host, and the host it tunnels to through a proxy
    connected = []

    def https_open(_handler, request):
        connected.append((request.host, request._tunnel_host))
        return _Answer()

    monkeypatch.setattr(urllib.request.HTTPSHandler, 'https_open', https_open)

    creds = _user_service(monkeypatch, google_client)['http'].credentials
    creds.refresh(None)

    assert creds.token == 'fresh'
    assert connected == [(_BROKER, None)], 'the refresh token went somewhere other than the broker'

    # The check can see a proxy: urllib's default opener, in the same environment, connects to it
    connected.clear()
    urllib.request.build_opener().open(f'https://{_BROKER}/refresh', timeout=1)
    assert connected == [('proxy.example:3128', _BROKER)]


def test_the_broker_refresh_trusts_the_system_store(monkeypatch):
    """The broker can be an installation's own, behind a CA only the system trusts: no certifi-only context."""
    import ssl
    import urllib.request

    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')
    made = []
    real = ssl.create_default_context

    def create_default_context(*args, **kwargs):
        made.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(ssl, 'create_default_context', create_default_context)

    opener = google_client._broker_opener()

    # The system store, as urlopen used: no cafile, capath or cadata of the node's own
    assert made == [((), {})]
    https = [handler for handler in opener.handlers if isinstance(handler, urllib.request.HTTPSHandler)]
    assert len(https) == 1 and isinstance(https[0]._context, ssl.SSLContext)
    # And no proxy: the empty proxy handler takes the default one's place, and with
    # no scheme to proxy it handles nothing, so no proxy handler is installed at all
    assert not [handler for handler in opener.handlers if isinstance(handler, urllib.request.ProxyHandler)]


def test_a_real_discovery_service_sends_on_the_threads_own_transport(monkeypatch):
    """adopt() on a real googleapiclient Resource: every request goes out on its thread's transport, never the shared one."""
    pytest.importorskip('googleapiclient.discovery')
    pytest.importorskip('google.oauth2.credentials')
    pytest.importorskip('google_auth_httplib2')
    import httplib2

    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')

    # The real libraries throughout; only the socket is replaced: each httplib2.Http records itself and answers 200
    sent_on = []

    def answer(self, uri, method='GET', body=None, headers=None, *args, **kwargs):
        sent_on.append(self)
        return httplib2.Response({'status': '200', 'content-type': 'application/json'}), b'{}'

    monkeypatch.setattr(httplib2.Http, 'request', answer)

    # build() with static discovery: the discovery document ships with the library, so nothing is fetched
    token = {'access_token': 'valid', 'refresh_token': 'refresh', 'oauth_server_url': f'https://{_BROKER}/refresh'}
    sheets = google_client.GoogleService(product='Google Sheets', api='sheets', version='v4')
    service = google_client.build_service(
        sheets, 'user', {'userAuth': json.dumps(token)}, ['https://www.googleapis.com/auth/spreadsheets']
    )
    transports = google_client.ThreadTransports()
    assert transports.adopt(service) is service

    def send():
        google_client.execute(sheets, service.spreadsheets().get(spreadsheetId='sheet-1'))

    send()
    send()
    worker = threading.Thread(target=send)
    worker.start()
    worker.join()

    # Never the service's shared transport; one per thread, reused within the thread
    shared = service._http.http
    assert len(sent_on) == 3 and shared not in sent_on
    assert sent_on[0] is sent_on[1] and sent_on[2] is not sent_on[0]

    transports.close()
    service.close()


def test_a_service_without_a_transport_is_refused_not_skipped():
    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')

    with pytest.raises(TypeError, match='per-thread transports'):
        google_client.ThreadTransports().adopt(SimpleNamespace())
