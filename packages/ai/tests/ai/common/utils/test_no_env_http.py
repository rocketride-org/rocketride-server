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
    A local HTTP server that sets a cookie on every answer and notes the Cookie header it was sent.

    On 127.0.0.1, on a port the operating system picks, for the length of one test.
    """
    import http.server
    import threading

    sent = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the base class's name
            sent.append(self.headers.get('cookie'))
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

        def log_message(self, *_args):
            """Say nothing: a test's output is its assertions."""

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield types.SimpleNamespace(url=f'http://127.0.0.1:{server.server_port}', sent=sent)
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
    session = no_cookie_session()
    session.trust_env = False
    try:
        session.get(f'{cookie_server.url}/redirect')
    finally:
        session.close()

    # Two requests: the redirect and the hop after it, neither carrying a cookie
    assert cookie_server.sent == [None, None]
    assert len(session.cookies) == 0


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
