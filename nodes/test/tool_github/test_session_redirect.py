# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""What tool_github's requests carry, read with the real library against a loopback server.

Every request this node sends used to go through ``requests.request``, which builds a session for
that one call -- reading the engine's proxy and ``.netrc``, keeping a cookie through a redirect --
and throws it away, so there was nowhere to set either of the two rules a node's client follows.
The control holds one session now, and these read it where the difference shows: a redirect.
"""

from __future__ import annotations

import io

import pytest
import requests

from .._redirect import redirect_server
from ._stubs import scoped_stubs


def test_the_sessionless_calls_are_gone_from_the_client():
    """No request in this node's client is sent without a session, which the lint also refuses."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github' / 'github_client.py').read_text(
        encoding='utf-8'
    )
    for verb in ('requests.request(', 'requests.get(', 'requests.post(', 'requests.put('):
        assert verb not in source, f'{verb} sends without a session'


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to():
    """A 302's cookie reaches neither the host the redirect names nor a later call.

    The session ``requests`` builds for one call takes the default cookie policy, so a 302's
    ``Set-Cookie`` was extracted into it and sent on to whatever host the redirect named -- on a
    request carrying a bearer token. Both paths are read here: the control's own session, and the
    one the shared helper builds where there is no control, which holds the same two rules.
    """
    with scoped_stubs():
        from tool_github import github_client

        with redirect_server() as (base, seen):
            api = github_client.Api.of(base)

            session = github_client.no_cookie_session()
            try:
                github_client._send('ghs_token_for_this_test', 'GET', '/login', session, api=api, timeout=5)
            finally:
                session.close()
            assert seen == [('/login', None), ('/home', None)], "the control's session"

            seen.clear()
            github_client._send('ghs_token_for_this_test', 'GET', '/login', None, api=api, timeout=5)
            assert seen == [('/login', None), ('/home', None)], 'the session built for one call'


class _Answers(requests.adapters.BaseAdapter):
    """A transport that records every request it is handed and answers each from a list: ``(status, Location)``."""

    def __init__(self, answers):
        super().__init__()
        self.answers = list(answers)
        self.sent = []

    def send(self, request, **kwargs):
        """Record the request, then answer with the next status and Location, or a bare 200."""
        self.sent.append((request.method, request.url, request.body))
        status, location = self.answers.pop(0) if self.answers else (200, None)
        response = requests.Response()
        response.status_code = status
        response.reason = 'stand-in'
        if location is not None:
            response.headers['Location'] = location
        response.url = request.url
        response.request = request
        response.raw = io.BytesIO(b'{}')
        return response

    def close(self):
        """Nothing to close."""


def _session_answering(https_answers):
    """A plain session whose https transport answers from ``https_answers`` and whose http one records only."""
    session = requests.Session()
    secure, plain = _Answers(https_answers), _Answers([])
    session.mount('https://', secure)
    session.mount('http://', plain)
    return session, secure, plain


@pytest.mark.parametrize('status', [301, 302, 307, 308])
@pytest.mark.parametrize(
    'location',
    [
        'http://ghe.example.com/api/v3/repos/acme/app/contents/a.txt?token=redirect-secret',
        'http://elsewhere.example/upload?sig=redirect-secret',
        # requests requotes a Location before it follows it, which makes this scheme http: read the same way
        '%68ttp://elsewhere.example/upload?sig=redirect-secret',
        # requests drops a control character or a space that leads a Location before it reads the scheme, so these
        # are http URLs to it; requoted first they would read as a path on the same https server
        '\x01http://elsewhere.example/upload?sig=redirect-secret',
        ' http://elsewhere.example/upload?sig=redirect-secret',
    ],
)
@pytest.mark.parametrize('own_session', [False, True])
def test_a_redirect_off_https_is_refused_before_it_is_followed(monkeypatch, status, location, own_session):
    """A 307 or 308 to http would resend the method and body in plain text: refused before anything goes there.

    Both request paths are read: the caller's own session, and the one ``_send`` builds where there is none.
    The refusal names neither the URL nor its query.
    """
    with scoped_stubs():
        from tool_github import github_client

        session, secure, plain = _session_answering([(status, location)])
        if own_session:
            monkeypatch.setattr(github_client, 'no_cookie_session', lambda: session)
        api = github_client.Api.of('https://ghe.example.com/api/v3')
        with pytest.raises(github_client.RedirectRefused) as refused:
            github_client._send(
                'ghs_token_for_this_test',
                'PUT',
                '/repos/acme/app/contents/a.txt',
                None if own_session else session,
                api=api,
                json={'content': 'file-content'},
                timeout=5,
            )

    assert plain.sent == [], 'the request was sent to the http target'
    assert [method for method, _url, _body in secure.sent] == ['PUT']
    message = str(refused.value)
    assert 'redirect-secret' not in message and 'http://' not in message and 'ghs_token' not in message
    assert isinstance(refused.value, requests.RequestException), 'callers report it as the transport failure'


def test_a_redirect_from_https_to_https_is_still_followed():
    """A relative, a scheme-relative and an absolute https Location are all https: followed as before."""
    with scoped_stubs():
        from tool_github import github_client

        session, secure, plain = _session_answering(
            [(307, '/api/v3/moved'), (308, '//ghe.example.com/api/v3/again'), (307, 'https://ghe.example.com/api/v3/x')]
        )
        api = github_client.Api.of('https://ghe.example.com/api/v3')
        response = github_client._send('ghs_token', 'POST', '/repos/acme/app/issues', session, api=api, json={'a': 1})

    assert response.status_code == 200
    assert [url for _method, url, _body in secure.sent] == [
        'https://ghe.example.com/api/v3/repos/acme/app/issues',
        'https://ghe.example.com/api/v3/moved',
        'https://ghe.example.com/api/v3/again',
        'https://ghe.example.com/api/v3/x',
    ]
    assert plain.sent == []


def _http_session(answers):
    """A plain session on an http connection: its http transport answers from ``answers``, its https one records only."""
    session = requests.Session()
    plain, secure = _Answers(answers), _Answers([])
    session.mount('https://', secure)
    session.mount('http://', plain)
    return session, plain, secure


@pytest.mark.parametrize(
    'location',
    [
        # Another server over http: what an http answer, changed on the way, could name inside the engine's network
        'http://internal.example:8080/admin?token=redirect-secret',
        # The same host on another port is another server
        'http://ghe.example.com:9200/_search',
        # https elsewhere, and https on the same host: an http connection stays on the server it names
        'https://elsewhere.example/upload',
        'https://ghe.example.com/api/v3/moved',
        # A control character or a space in the Location: requests drops a leading one (and a tab or a line break
        # anywhere) before it reads the host, so each of these names another server to it, while requoted first
        # it reads as a path on the connection's own. A URL holds none of them, so the redirect is refused
        '\x01http://internal.example:8080/admin?token=redirect-secret',
        '\x00http://internal.example:8080/admin?token=redirect-secret',
        '\x1fhttp://internal.example:8080/admin?token=redirect-secret',
        ' http://internal.example:8080/admin?token=redirect-secret',
        'ht\ttp://internal.example:8080/admin?token=redirect-secret',
        '/\t/internal.example:8080/admin?token=redirect-secret',
    ],
    ids=[
        'another-host',
        'another-port',
        'https-elsewhere',
        'https-same-host',
        'leading-control-01',
        'leading-nul',
        'leading-control-1f',
        'leading-space',
        'tab-in-the-scheme',
        'tab-between-the-slashes',
    ],
)
@pytest.mark.parametrize(
    ('method', 'path', 'body'),
    [
        ('GET', '/repos/acme/app/languages', None),
        ('PUT', '/repos/acme/app/contents/a.txt', {'content': 'file-content'}),
    ],
    ids=['read', 'write-with-a-body'],
)
def test_an_http_request_is_redirected_only_to_the_server_that_answered(location, method, path, body):
    """Red while an http redirect was followed anywhere: the read returned the other server's answer, the write sent it the body.

    An http answer can be changed by anyone on the network path, so it may not choose the next server. The
    first request is the only one sent, to the connection's server; nothing reaches the redirect's target.
    """
    with scoped_stubs():
        from tool_github import github_client

        session, plain, secure = _http_session([(307, location)])
        api = github_client.Api.of('http://ghe.example.com/api/v3')
        with pytest.raises(github_client.RedirectRefused) as refused:
            github_client._send('ghs_token_for_this_test', method, path, session, api=api, json=body, timeout=5)

    assert [(sent_method, url) for sent_method, url, _body in plain.sent] == [
        (method, f'http://ghe.example.com/api/v3{path}')
    ]
    assert secure.sent == [], 'the request was sent to the https target'
    message = str(refused.value)
    assert 'redirect-secret' not in message and 'http' not in message and 'ghs_token' not in message


def test_an_http_request_is_still_redirected_on_its_own_server():
    """A relative Location and an absolute one naming the same scheme, host and port stay on the connection's server."""
    with scoped_stubs():
        from tool_github import github_client

        session, plain, secure = _http_session(
            [(307, '/api/v3/moved'), (308, 'http://GHE.example.com:80/api/v3/again')]
        )
        api = github_client.Api.of('http://ghe.example.com/api/v3')
        response = github_client._send('ghs_token', 'POST', '/repos/acme/app/issues', session, api=api, json={'a': 1})

    assert response.status_code == 200
    assert [url for _method, url, _body in plain.sent] == [
        'http://ghe.example.com/api/v3/repos/acme/app/issues',
        'http://ghe.example.com/api/v3/moved',
        'http://GHE.example.com:80/api/v3/again',
    ]
    assert secure.sent == []


def test_a_refused_redirect_is_the_fixed_transport_failure_of_a_write():
    """Through ``call``, the refusal is the write's fixed message: the outcome is unknown, and no URL is quoted."""
    with scoped_stubs():
        from tool_github import github_client

        session, _secure, plain = _session_answering([(307, 'http://ghe.example.com/api/v3/x?token=redirect-secret')])
        api = github_client.Api.of('https://ghe.example.com/api/v3')
        with pytest.raises(ValueError) as failed:
            github_client.call(
                'ghs_token', 'PUT', '/repos/acme/app/contents/a.txt', body={'a': 1}, session=session, api=api
            )

        assert str(failed.value) == github_client._WRITE_TRANSPORT_FAILURE
    assert plain.sent == []


def test_the_control_session_is_the_one_every_request_rides():
    """The session the start opens is handed to the client through the provider, and closed at the end."""
    with scoped_stubs():
        from tool_github import github_client

        session = github_client.no_cookie_session()
        try:
            assert session.trust_env is False, 'the helper sets it, so no node has to'
            assert session.cookies.get_policy().allowed_domains() == ()
            handed = github_client.Handed('ghs_token', None, session)
            assert handed.session is session
        finally:
            session.close()
