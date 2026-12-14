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


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to(monkeypatch):
    """A 302's cookie reaches neither the host the redirect names nor a later call.

    The session ``requests`` builds for one call takes the default cookie policy, so a 302's
    ``Set-Cookie`` was extracted into it and sent on to whatever host the redirect named -- on a
    request carrying a bearer token. Both paths are read here: the control's own session, and the
    one the shared helper builds where there is no control, which holds the same two rules.
    """
    with scoped_stubs():
        from tool_github import github_client

        with redirect_server() as (base, seen):
            monkeypatch.setattr(github_client, 'BASE_URL', base)

            session = github_client.no_cookie_session()
            try:
                github_client._send('ghs_token_for_this_test', 'GET', '/login', session, timeout=5)
            finally:
                session.close()
            assert seen == [('/login', None), ('/home', None)], "the control's session"

            seen.clear()
            github_client._send('ghs_token_for_this_test', 'GET', '/login', None, timeout=5)
            assert seen == [('/login', None), ('/home', None)], 'the session built for one call'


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
