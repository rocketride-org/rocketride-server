# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The httpx clients a driver builds for itself are held to the node, not to the engine's environment.

A driver that builds its own clients and takes none from its caller is given
an ``httpx`` whose clients carry ``trust_env=False``. What is checked here is
that every client the module builds afterwards carries it, that nothing else
about httpx changes, and that a module which builds no client of its own is
refused rather than quietly left alone.
"""

import ssl
import types

import httpx
import pytest

from ai.common.utils import clients_ignore_the_environment, cookies_refused, no_cookie_session, no_cookies


def _driver():
    """A driver's module as one looks from the outside: it builds its clients from an httpx of its own."""
    module = types.ModuleType('a_driver.transport')
    module.httpx = httpx
    return module


@pytest.fixture
def cookie_server():
    """
    A local HTTP server that sets a cookie on every answer and notes what it was sent.

    It records the Cookie header and the Authorization header of every request. Both matter: the
    cookie says whether a jar carried one between calls or across a redirect, and the
    Authorization says whether anything read the ``netrc`` entry for this host and put a login on
    the request. Recording only the cookie let a test claim ``trust_env`` was off while asserting
    nothing that would notice if it were on.

    ``/flaky`` answers 500 once and 200 afterwards, so a retry sequence can be watched.

    On 127.0.0.1, on a port the operating system picks, for the length of one test.
    """
    import http.server
    import threading

    sent = []
    auth = []
    served = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the base class's name
            sent.append(self.headers.get('cookie'))
            auth.append(self.headers.get('authorization'))
            served.append(self.path)
            # /flaky fails the first time it is asked and succeeds after, so one retry sequence
            # makes more than one request and the session serving them can be counted
            if self.path == '/flaky' and served.count('/flaky') == 1:
                self.send_response(500)
                self.send_header('content-length', '0')
                self.end_headers()
                return
            # /redirect answers 302 to /landed, setting a cookie on the way, for the redirect case
            if self.path == '/redirect':
                self.send_response(302)
                self.send_header('set-cookie', 'session=abc; Path=/')
                self.send_header('location', '/landed')
                self.send_header('content-length', '0')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('set-cookie', 'session=abc; Path=/')
            self.send_header('content-length', '2')
            self.end_headers()
            self.wfile.write(b'ok')

        def do_POST(self):  # noqa: N802 - the base class's name
            """The retry helpers POST as well as GET: read the body, then answer as a GET.

            Closed with the body unread, the connection is reset, and on Windows the reset can take
            the answer with it before the client reads it (WinError 10053, #4566).
            """
            self.rfile.read(int(self.headers.get('content-length') or 0))
            self.do_GET()

        def log_message(self, *_args):
            """Say nothing: a test's output is its assertions."""

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield types.SimpleNamespace(url=f'http://127.0.0.1:{server.server_port}', sent=sent, auth=auth, served=served)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_a_client_the_driver_builds_follows_no_proxy_the_environment_names(monkeypatch):
    """The client is the driver's own in every other way: its verify, its limits, its timeout."""
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.example:3128')
    module = _driver()

    clients_ignore_the_environment(module)
    client = module.httpx.Client(timeout=None, limits=httpx.Limits(max_connections=4))

    try:
        assert client.trust_env is False
        # httpx mounts the environment's proxies when the client is built; none was mounted
        assert client._mounts == {}
        assert client.timeout == httpx.Timeout(None)
    finally:
        client.close()


def test_the_async_client_is_held_to_the_same_rule():
    """Whether or not the node sends on one, the driver's async client reads the environment no more."""
    module = _driver()

    clients_ignore_the_environment(module)
    client = module.httpx.AsyncClient()

    assert client.trust_env is False


def test_everything_else_about_httpx_stays_httpx_s_own():
    """Only the two client classes are the node's business: the rest of the module answers as httpx does."""
    module = _driver()

    clients_ignore_the_environment(module)

    assert module.httpx.URL is httpx.URL
    assert module.httpx.Limits is httpx.Limits
    assert isinstance(module.httpx.Timeout(5.0), httpx.Timeout)


def test_a_module_already_held_is_left_as_it_is():
    """It is called once per process, and a node that calls it again changes nothing."""
    module = _driver()

    clients_ignore_the_environment(module)
    held = module.httpx
    clients_ignore_the_environment(module)

    assert module.httpx is held


def test_a_module_that_builds_no_client_of_its_own_is_refused():
    """The driver changed, or the node named the wrong module: that is said, not passed over."""
    module = types.ModuleType('a_driver.somewhere_else')

    with pytest.raises(AttributeError) as problem:
        clients_ignore_the_environment(module)

    assert 'a_driver.somewhere_else' in str(problem.value)


# =============================================================================
# The cookies a shared client would otherwise keep
# =============================================================================


def test_a_cookie_the_provider_sets_is_neither_kept_nor_sent_back():
    """A client one caller shares sends every request on one session; a cookie would ride on all of them."""
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get('cookie'))
        return httpx.Response(200, headers={'set-cookie': 'session=abc; Path=/'})

    client = httpx.Client(cookies=no_cookies(), transport=httpx.MockTransport(answer))
    try:
        client.get('https://provider.example/one')
        client.get('https://provider.example/two')
    finally:
        client.close()

    assert sent == [None, None]
    assert len(client.cookies.jar) == 0


def test_a_requests_session_given_the_policy_keeps_none_either(cookie_server):
    """``requests`` holds its own store, so the policy is what refuses; against a server that sets one."""
    import requests

    session = requests.Session()
    session.cookies.set_policy(cookies_refused())
    try:
        session.get(f'{cookie_server.url}/one')
        session.get(f'{cookie_server.url}/two')
    finally:
        session.close()

    assert cookie_server.sent == [None, None]
    assert len(session.cookies) == 0


def test_the_session_the_helper_builds_carries_no_cookie_through_a_redirect(cookie_server):
    """The hole the policy alone leaves: ``requests`` prepares each request with a store of its own.

    A redirect's Set-Cookie is extracted into THAT store, with the default policy, and sent to the
    redirect's target -- the session's own store stays empty, so nothing is kept for a later call,
    but the hop would carry it. The session this helper builds holds every store it makes to the
    same policy, so no hop does.
    """
    session = no_cookie_session()  # which sets trust_env itself, so no caller has to
    try:
        session.get(f'{cookie_server.url}/redirect')
    finally:
        session.close()

    # Two requests: the redirect and the hop after it, neither carrying a cookie
    assert cookie_server.sent == [None, None]
    assert len(session.cookies) == 0


def test_the_session_the_helper_builds_reads_no_proxy_or_ca_bundle_from_the_environment(monkeypatch):
    """Where a credential goes, and what checks the certificate, come from the node and not the host.

    Both halves are this module's subject, so the helper sets ``trust_env`` as well as the cookie
    policy: a helper that enforced one of the two rules and left the other to each caller is how
    seven sessions came to cover the environment by hand and none of them the redirect.

    Read through the library's own mechanism rather than through the flag: ``requests`` resolves
    proxies and the CA bundle from the environment inside ``merge_environment_settings``, and that
    is where a ``trust_env`` of False is honoured.
    """
    _own_the_environment(monkeypatch)
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('REQUESTS_CA_BUNDLE', '/nonexistent/ca-bundle.pem')

    session = no_cookie_session()
    try:
        assert session.trust_env is False
        settings = session.merge_environment_settings('https://api.example/v1', {}, None, True, None)
        assert settings['proxies'] == {}, 'the host names no proxy for this session'
        assert settings['verify'] is True, 'the CA bundle the host names is not loaded'
    finally:
        session.close()


#: Everything ``requests`` reads for proxies and trust roots, in both spellings it accepts. A test
#: about the environment has to OWN the environment: a developer's own HTTP_PROXY would add an
#: entry this control does not expect, and a NO_PROXY matching the test's host would remove them
#: all, so the assertion would turn on whose machine it ran.
_PROXY_VARIABLES = (
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'ALL_PROXY',
    'NO_PROXY',
    'REQUESTS_CA_BUNDLE',
    'CURL_CA_BUNDLE',
)


def _own_the_environment(monkeypatch):
    """Clear every proxy and trust-root variable, in both cases, before a test sets its own."""
    for name in _PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


def test_a_plain_session_takes_the_proxy_and_the_bundle_from_the_environment(monkeypatch):
    """The control: a session left alone reads both from the host, which is what the helper avoids."""
    import requests

    _own_the_environment(monkeypatch)
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('REQUESTS_CA_BUNDLE', '/nonexistent/ca-bundle.pem')

    session = requests.Session()
    try:
        settings = session.merge_environment_settings('https://api.example/v1', {}, None, True, None)
        assert settings['proxies'] == {'https': 'http://proxy.invalid:3128'}
        assert settings['verify'] == '/nonexistent/ca-bundle.pem'
    finally:
        session.close()


def test_the_retry_helpers_send_on_a_session_that_reads_nothing(cookie_server, monkeypatch, tmp_path):
    """``post_with_retry`` / ``get_with_retry`` with no ``client`` send on a session, not bare.

    Those two used to go through ``requests.post`` and ``requests.get``, which build a session for
    the one call: the engine's proxy and ``.netrc`` read, the default cookie policy, thrown away.
    Nothing a caller holds could set either rule on it. Read here through the real helpers, with
    the environment set to the things such a session would have picked up:

    * a proxy that would send the request somewhere else entirely;
    * a ``netrc`` entry for this host, which would put its own Authorization on the request;
    * a server that sets a cookie and redirects, so the hop is read too.
    """
    from ai.common.utils import get_with_retry, post_with_retry

    netrc = tmp_path / 'netrc'
    netrc.write_text('machine 127.0.0.1 login someone password netrc-secret\n', encoding='utf-8')
    _own_the_environment(monkeypatch)
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('NETRC', str(netrc))

    # Reaching the server at all says the proxy was not used: proxy.invalid does not resolve
    got = get_with_retry(f'{cookie_server.url}/redirect', base_delay=0)
    assert got.status_code == 200
    posted = post_with_retry(f'{cookie_server.url}/one', json={'a': 1}, base_delay=0)
    assert posted.status_code == 200

    # The redirect, its hop, and the POST: not one of them carried a cookie
    assert cookie_server.sent == [None, None, None], cookie_server.served
    # Nor a login read from the netrc entry above, which is what says trust_env is off rather than
    # the proxy simply having failed to resolve. Without this the netrc file proved nothing.
    assert cookie_server.auth == [None, None, None], cookie_server.served


def test_the_cookie_server_reads_a_post_body_that_comes_after_its_headers(cookie_server):
    """The server answers a POST only once its body is read, so closing the connection loses no answer.

    urllib3 2 sends a request's headers and its body in two writes. A server that answers on the
    headers alone closes with the body unread or still on its way; the connection is then reset,
    and on Windows the reset takes the client's unread answer with it (WinError 10053, #4566).
    Here nothing may come back until the body is sent, which reads the same on every system.
    """
    import http.client
    import select
    import urllib.parse

    body = b'{"a": 1}'
    # post_with_retry's own per-attempt timeout, so a busy runner gets as long here as in the retry test
    connection = http.client.HTTPConnection('127.0.0.1', urllib.parse.urlsplit(cookie_server.url).port, timeout=30)
    try:
        connection.putrequest('POST', '/one')
        connection.putheader('content-type', 'application/json')
        connection.putheader('content-length', str(len(body)))
        connection.endheaders()
        # A server that answers on the headers alone has answered by now; one that waits for the body has not
        readable, _, _ = select.select([connection.sock], [], [], 0.05)
        assert not readable, 'the server answered before the body was sent'
        connection.send(body)
        answer = connection.getresponse()
        assert (answer.status, answer.read()) == (200, b'ok')
    finally:
        connection.close()
    assert cookie_server.served == ['/one']


def test_one_session_serves_every_attempt_of_a_retry_and_is_closed_after(cookie_server, monkeypatch):
    """A retry sequence builds ONE session, sends every attempt on it, and closes it at the end.

    ``requests.post`` built a session per call and threw it away; the fix would be only half made
    if the helper built one per ATTEMPT instead. The session object is read here rather than
    inferred: the helper's ``no_cookie_session`` is wrapped, so every session it builds is
    recorded, and each one's ``close`` is wrapped too. Reading ``session.adapters`` would not do --
    ``close()`` shuts the adapters down without clearing the mapping, so a closed session looks
    exactly like an open one.
    """
    from ai.common.utils import http_retry as hr

    built, closed = [], []
    real_session = hr.no_cookie_session

    def recording_session():
        session = real_session()
        built.append(session)
        close = session.close

        def closing_it():
            closed.append(session)
            close()

        session.close = closing_it
        return session

    monkeypatch.setattr(hr, 'no_cookie_session', recording_session)

    # /flaky answers 500 once and 200 after, so this is two attempts, not one
    answered = hr.get_with_retry(f'{cookie_server.url}/flaky', max_attempts=3, base_delay=0)

    assert answered.status_code == 200
    assert cookie_server.served.count('/flaky') == 2
    assert len(built) == 1, 'a session per attempt is the same bug one layer down'
    assert closed == built


def test_a_policy_on_the_session_alone_does_not_reach_a_redirect(cookie_server):
    """The control for the test above: this is why the session the helper builds exists."""
    import requests

    session = requests.Session()
    session.cookies.set_policy(cookies_refused())
    try:
        session.get(f'{cookie_server.url}/redirect')
    finally:
        session.close()

    assert cookie_server.sent == [None, 'session=abc']
    assert len(session.cookies) == 0


def test_a_session_left_alone_is_what_the_policy_is_for(cookie_server):
    """The control: a session with its own default store keeps the cookie and sends it back."""
    import requests

    session = requests.Session()
    try:
        session.get(f'{cookie_server.url}/one')
        session.get(f'{cookie_server.url}/two')
    finally:
        session.close()

    assert cookie_server.sent == [None, 'session=abc']


# ==== The operator's outbound proxy and CA bundle (ai.common.utils.outbound) ======================


@pytest.fixture
def operator_setting(tmp_path):
    """The operator's proxy and a CA bundle set for this process, and none after."""
    import importlib.util
    from pathlib import Path

    from ai.common.utils.outbound import Outbound, set_current

    spec = importlib.util.spec_from_file_location(
        'no_env_tls_test_server', Path(__file__).with_name('tls_test_server.py')
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    cert, _key = helper.make_cert(tmp_path)
    pem = Path(cert).read_text(encoding='ascii')
    set_current(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem))
    yield pem
    set_current(None)


def test_a_driver_client_takes_the_operators_proxy_and_roots_and_keeps_a_verify_it_chose(operator_setting):
    module = _driver()
    clients_ignore_the_environment(module)

    client = module.httpx.Client()
    try:
        # The operator's proxy is mounted for every scheme, though the environment names none
        assert client.trust_env is False and [mount.pattern for mount in client._mounts] == ['all://']
    finally:
        client.close()

    # What the held client is built with: the operator's proxy always; its roots only where the driver chose none
    from ai.common.utils import no_env_http

    held = no_env_http._held({})
    assert held['proxy'] == 'http://ops:pw@proxy.corp.example:3128' and isinstance(held['verify'], ssl.SSLContext)
    chose = no_env_http._held({'verify': False})
    assert chose['proxy'] == 'http://ops:pw@proxy.corp.example:3128' and chose['verify'] is False


def test_the_helpers_session_takes_the_operators_proxy_and_roots(operator_setting):
    session = no_cookie_session()
    try:
        assert session.trust_env is False
        assert session.proxies == {
            'http': 'http://ops:pw@proxy.corp.example:3128',
            'https': 'http://ops:pw@proxy.corp.example:3128',
        }
        with open(session.verify, encoding='ascii') as f:
            assert operator_setting.strip() in f.read()
    finally:
        session.close()
