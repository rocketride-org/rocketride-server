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

"""WHICH session each request rides: the control's own, and not one built for the call.

Every other test of this says only that no request goes without a session, and a session built
for one call satisfies that -- so a revert to the old shape would pass them, and the node would
quietly be reading the environment again. These read the object the library was handed and compare
it with the one the control opened, which is the only form of the claim that a revert fails.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
import requests

from ._fake_github import CONNECTION_TOKEN, FakeGitHub, app, app_config, dispatch, real_node, response
from ._stubs import scoped_stubs


@pytest.fixture
def sessions(monkeypatch):
    """Record the session object every request is sent on, and answer each from the fake."""
    seen: list = []
    fake = FakeGitHub()

    def record(self, method, url, **kwargs):
        seen.append(self)
        return fake(method, url, **kwargs)

    monkeypatch.setattr(requests.Session, 'request', record)
    monkeypatch.setattr('time.sleep', lambda *a, **k: None)
    return SimpleNamespace(seen=seen, fake=fake)


def test_a_tool_call_rides_the_session_the_control_opened(sessions):
    """The session the library is handed is the one ``beginGlobal`` built, not a per-call stand-in."""
    with real_node({'authType': 'pat'}) as inst:
        sessions.fake.routes[('GET', '/repos/owner/repo')] = response({'full_name': 'owner/repo'})
        dispatch(inst, 'repo_get', {'repo': 'owner/repo'})

    assert sessions.seen, 'no request was sent at all'
    assert all(s is inst.IGlobal.session for s in sessions.seen), (
        'a request went on a session this control does not own'
    )
    assert sessions.fake.calls[-1].bearer == CONNECTION_TOKEN


def test_an_app_token_mint_rides_the_same_session(sessions, rsa_private_key_pem):
    """The App JWT is a credential too, so the mint goes on the control's session as well."""
    with real_node(app_config(rsa_private_key_pem, installationId='77')) as inst:
        sessions.fake.routes[('GET', '/repos/owner/repo')] = response({'full_name': 'owner/repo'})
        dispatch(inst, 'repo_get', {'repo': 'owner/repo'})

        # The mint and the tool call both went somewhere; every one of them on this control's own
        assert len(sessions.seen) >= 2, 'expected a token mint and a tool call'
        assert all(s is inst.IGlobal.session for s in sessions.seen)
        assert any(call.path.endswith('/access_tokens') for call in sessions.fake.calls)


def test_a_credential_map_row_rides_the_controls_session(sessions, rsa_private_key_pem):
    """A map's App row was built before any control existed, and still sends on the control's own.

    Those rows are built while the node's configuration is read, where there is no session to give
    them, so the control hands its own over at start. Without that, their mints and installation
    lookups would go on a session built for the call.
    """
    with real_node({'credentialMap': {'acme/*': app(rsa_private_key_pem, installation_id='88')}}) as inst:
        sessions.fake.routes[('GET', '/repos/acme/app')] = response({'full_name': 'acme/app'})
        dispatch(inst, 'repo_get', {'repo': 'acme/app'})

    assert sessions.seen, 'no request was sent at all'
    assert all(s is inst.IGlobal.session for s in sessions.seen), (
        "a map row's request went on a session this control does not own"
    )
    assert any(call.path.endswith('/access_tokens') for call in sessions.fake.calls), 'no token was minted'


def test_a_retried_request_rides_the_same_session(sessions):
    """A rate limit is retried on the session the control holds, not on a fresh one each attempt."""
    attempts: list = []

    def answer(_call):
        """A rate limit first, then the real answer -- each a fresh response, since a body reads once."""
        attempts.append(_call)
        if len(attempts) == 1:
            return response(
                {'message': 'rate limited'},
                403,
                {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': str(int(time.time()) + 1)},
            )
        return response({'full_name': 'owner/repo'})

    with real_node({'authType': 'pat'}) as inst:
        sessions.fake.routes[('GET', '/repos/owner/repo')] = answer
        dispatch(inst, 'repo_get', {'repo': 'owner/repo'})

    assert len(attempts) >= 2, 'the rate limit was not retried'

    assert len(sessions.seen) >= 2, 'the rate limit was not retried'
    assert all(s is inst.IGlobal.session for s in sessions.seen)


def test_the_session_is_let_go_when_the_control_ends():
    """``endGlobal`` closes the session and drops it, as it does the pattern store.

    Closing is read by recording the call, not by looking at the session afterwards: ``close()``
    closes each adapter and leaves the mapping in place, so a session that was closed looks
    exactly like one that was not.
    """
    with real_node({'authType': 'pat'}) as inst:
        session = inst.IGlobal.session
        assert session is not None
        closed: list = []
        original = session.close
        session.close = lambda: (closed.append(True), original())[1]

        inst.IGlobal.endGlobal()

        assert inst.IGlobal.session is None, 'the session was left on the IGlobal'
        assert closed == [True], 'the session was dropped without being closed'


def test_a_failed_start_does_not_leave_the_session_open():
    """A start that raises after opening the session closes it on the way out.

    ``endGlobal`` never runs for a control whose start raised, so the session opened before the
    credential call would be left holding its connections until the interpreter collected it.
    """
    with scoped_stubs({'authType': 'pat'}):
        from tool_github.IGlobal import IGlobal

        opened: list = []
        glb = IGlobal()
        glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode='open'))
        glb.glb = SimpleNamespace(logicalType='tool_github', connConfig={})

        def refuse(*args, **kwargs):
            raise RuntimeError('the server refused the credential')

        import tool_github.IGlobal as module

        real_helper = module.no_cookie_session
        closed: list = []

        def remember():
            """The real helper's session, with its close recorded: a closed one looks unchanged."""
            session = real_helper()
            original = session.close
            session.close = lambda: (closed.append(True), original())[1]
            opened.append(session)
            return session

        with (
            pytest.MonkeyPatch.context() as patch,
            pytest.raises(RuntimeError, match='refused the credential'),
        ):
            patch.setattr(module, 'no_cookie_session', remember)
            patch.setattr(IGlobal, 'server', SimpleNamespace(credentials=refuse), raising=False)
            glb.beginGlobal()

    assert opened, 'the start did not get as far as opening a session'
    assert glb.session is None, 'the session was left on the IGlobal'
    assert closed == [True], 'the session was left open by a start that raised'


def test_a_failed_start_takes_the_session_off_the_maps_rows_before_closing_it():
    """With a credentialMap, a start that raises says ``send_on(None)`` and only then closes.

    The test above covers the session; this covers the map. They are different claims: a node with
    no credentialMap never reaches that line, so the case was uncovered until now -- four lines
    correct by reading, which is the kind of claim that should not stand on reading alone.

    The order is the whole point, so it is recorded rather than inferred. A map's App rows are
    handed the control's session at start; if the start then raises and the session is closed
    without telling them, the rows are left holding a closed session -- and a closed requests
    session is indistinguishable from an open one, so the next use of one would fail somewhere far
    from here.
    """
    config = {
        'authType': 'pat',
        'token': 'ghp_node_token',
        'credentialMap': [{'credentialRepository': 'acme/*', 'credentialValue': 'ghp_row_token'}],
    }
    with scoped_stubs(config):
        from tool_github.IGlobal import IGlobal

        import tool_github.IGlobal as module

        events: list = []
        opened: list = []
        real_helper = module.no_cookie_session
        real_send_on = module.credentials.CredentialMap.send_on

        def remember():
            """The real helper's session, with its close recorded in order with the send_on calls."""
            session = real_helper()
            original = session.close
            session.close = lambda: (events.append('close'), original())[1]
            opened.append(session)
            return session

        def recording_send_on(self, session):
            events.append('send_on(None)' if session is None else 'send_on(session)')
            return real_send_on(self, session)

        def refuse(*args, **kwargs):
            raise RuntimeError('the credential could not be built')

        glb = IGlobal()
        glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode='open'))
        glb.glb = SimpleNamespace(logicalType='tool_github', connConfig={})

        with (
            pytest.MonkeyPatch.context() as patch,
            pytest.raises(RuntimeError, match='could not be built'),
        ):
            patch.setattr(module, 'no_cookie_session', remember)
            patch.setattr(module.credentials.CredentialMap, 'send_on', recording_send_on)
            patch.setattr(module.credentials, 'PatCredential', refuse)
            glb.beginGlobal()

    assert opened, 'the start did not get as far as opening a session'
    # Handed over at start, taken back BEFORE the close, and only then closed
    assert events == ['send_on(session)', 'send_on(None)', 'close'], events
    assert glb.session is None, 'the session was left on the IGlobal'


def test_a_redirect_to_another_host_carries_neither_cookie_nor_credential(monkeypatch, tmp_path):
    """Across hosts, with a proxy and a netrc entry set that both have to be ignored.

    127.0.0.1 and localhost are the same machine and different hosts, which is what a redirect
    has to be read across: a cookie set by the first is not the second's, and ``Authorization``
    is not either. The environment is set to the things a session reads when it is left alone --
    a proxy that would take the request somewhere else, and a netrc entry that would replace the
    bearer -- so that the test fails if ``trust_env`` is ever lost.
    """
    netrc = tmp_path / 'netrc'
    netrc.write_text('machine localhost login someone password netrc-secret\n', encoding='utf-8')
    # NO_PROXY first: a developer's own entry for localhost would exempt the hop and the proxy
    # variables below would prove nothing
    for name in ('NO_PROXY', 'ALL_PROXY'):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.invalid:3128')
    monkeypatch.setenv('NETRC', str(netrc))

    from .._redirect import redirect_server

    with scoped_stubs():
        from tool_github import github_client

        with redirect_server(target_host='localhost', with_auth=True) as (base, seen):
            monkeypatch.setattr(github_client, 'BASE_URL', base)
            session = github_client.no_cookie_session()
            try:
                github_client._send('ghs_token_for_this_test', 'GET', '/login', session, timeout=5)
            finally:
                session.close()

    assert [path for path, _cookie, _auth in seen] == ['/login', '/home'], 'the redirect was not followed'
    assert [cookie for _path, cookie, _auth in seen] == [None, None], 'a cookie crossed to the other host'
    # The bearer is the node's on the first request, and requests drops Authorization off-origin
    first, second = seen
    assert first[2] == 'Bearer ghs_token_for_this_test'
    assert second[2] is None, 'the credential crossed to the other host'
