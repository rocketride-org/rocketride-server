# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The accounts the web server keeps for the credentials of its HTTP requests, and what drops them.

Three things are shown: the cache by itself (what it keeps, what ends an entry, what it never keeps); the
middleware's authentication reading it, so a repeat caller is authenticated once and a caller whose account
changed is authenticated again; and the task server's two account pushes dropping the entries, which is
what makes a revoked key fail on its next request. Time is a clock the test moves, never a wait.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock

from fastapi import Request

from ai.account.models import AccountInfo
from ai.modules.task.task_server import TaskServer
from ai.web.auth_cache import AuthCache
from ai.web.server import WebServer


def _account(user: str = 'alice', org: str = 'org-1', auth: str = 'rr_alice') -> AccountInfo:
    return AccountInfo(userId=user, auth=auth, organization={'id': org, 'name': '', 'permissions': [], 'teams': []})


class _Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ---------------------------------------------------------------------------
# The cache by itself
# ---------------------------------------------------------------------------


def test_an_authenticated_credentials_account_is_read_back_and_counted():
    cache = AuthCache()
    alice = _account()

    assert cache.get('rr_alice') is None
    assert cache.put('rr_alice', alice, cache.mark()) is True

    assert cache.get('rr_alice') is alice
    assert cache.get('rr_other') is None
    assert (cache.hits, cache.misses, len(cache)) == (1, 2, 1)


def test_the_credential_itself_is_not_held():
    cache = AuthCache()
    cache.put('rr_alices_secret_key', _account(), cache.mark())

    held = repr(vars(cache))
    assert 'rr_alices_secret_key' not in held


def test_a_users_change_drops_every_credential_of_that_user_and_no_one_elses():
    cache = AuthCache()
    cache.put('rr_alice_1', _account('alice'), cache.mark())
    cache.put('rr_alice_2', _account('alice'), cache.mark())
    cache.put('rr_bob', _account('bob'), cache.mark())

    assert cache.drop_user('alice') == 2

    assert cache.get('rr_alice_1') is None and cache.get('rr_alice_2') is None
    assert cache.get('rr_bob') is not None


def test_an_organizations_change_drops_every_credential_of_its_members_and_no_other_organizations():
    cache = AuthCache()
    cache.put('rr_alice', _account('alice', 'org-1'), cache.mark())
    cache.put('rr_bob', _account('bob', 'org-1'), cache.mark())
    cache.put('rr_carol', _account('carol', 'org-2'), cache.mark())

    assert cache.drop_org('org-1') == 2

    assert cache.get('rr_alice') is None and cache.get('rr_bob') is None
    assert cache.get('rr_carol') is not None


def test_an_account_that_changed_while_it_was_looked_up_is_not_kept():
    """The lookup began, the account changed (a drop), the lookup returned the account as it was before."""
    cache = AuthCache()
    mark = cache.mark()

    # The change lands while the credential is being authenticated; nothing was kept yet to drop
    assert cache.drop_user('alice') == 0

    assert cache.put('rr_alice', _account('alice'), mark) is False
    assert cache.get('rr_alice') is None

    # A lookup begun after the change is kept
    assert cache.put('rr_alice', _account('alice'), cache.mark()) is True


def test_an_entry_ends_by_itself_when_nothing_dropped_it():
    clock = _Clock()
    cache = AuthCache(seconds=60, clock=clock)
    cache.put('rr_alice', _account(), cache.mark())

    clock.now += 59
    assert cache.get('rr_alice') is not None

    clock.now += 1
    assert cache.get('rr_alice') is None
    assert len(cache) == 0


def test_a_hit_does_not_extend_an_entry():
    """Read every second, an entry still ends when its time is up: what no event announces is bounded."""
    clock = _Clock()
    cache = AuthCache(seconds=60, clock=clock)
    cache.put('rr_alice', _account(), cache.mark())

    for _ in range(59):
        clock.now += 1
        assert cache.get('rr_alice') is not None
    clock.now += 1
    assert cache.get('rr_alice') is None


def test_the_least_recently_used_goes_first_when_the_cache_is_full():
    cache = AuthCache(max_entries=2)
    cache.put('rr_1', _account('u1'), cache.mark())
    cache.put('rr_2', _account('u2'), cache.mark())
    assert cache.get('rr_1') is not None

    cache.put('rr_3', _account('u3'), cache.mark())

    assert len(cache) == 2
    assert cache.get('rr_2') is None
    assert cache.get('rr_1') is not None and cache.get('rr_3') is not None
    # Its place in the user index went with it: nothing is left behind to grow
    assert cache.drop_user('u2') == 0


def test_clear_drops_everything():
    cache = AuthCache()
    cache.put('rr_alice', _account('alice'), cache.mark())
    cache.put('rr_bob', _account('bob', 'org-2'), cache.mark())

    assert cache.clear() == 2
    assert len(cache) == 0


# ---------------------------------------------------------------------------
# The middleware's authentication
# ---------------------------------------------------------------------------


def _web(answers: List[Any]) -> WebServer:
    """A web server whose account service answers each authentication with the next of ``answers``."""
    web = WebServer.__new__(WebServer)
    web._authenticators = []
    web.auth_cache = AuthCache()
    web.account = MagicMock()
    web.account.authenticate = AsyncMock(side_effect=answers)
    web.account.authenticate_headless = web.account.authenticate
    return web


def _request(credential: str = 'rr_alice') -> Request:
    return Request(
        {
            'type': 'http',
            'method': 'POST',
            'path': '/webhook/acme.docs.webhook_1',
            'headers': [(b'authorization', f'Bearer {credential}'.encode()), (b'content-type', b'text/plain')],
        }
    )


async def test_a_repeat_caller_is_authenticated_once():
    alice = _account()
    web = _web([alice])

    first, second = _request(), _request()
    assert await web.authenticate_request(first) is None
    assert await web.authenticate_request(second) is None

    assert web.account.authenticate.await_count == 1
    assert first.state.account is alice and second.state.account is alice


async def test_a_callers_next_request_after_their_account_changed_is_authenticated_again_and_refused():
    """The key is revoked: the change drops the entry, and the next request meets the refusal."""
    web = _web([_account(), (401, 'Invalid API key')])
    assert await web.authenticate_request(_request()) is None

    web.auth_cache.drop_user('alice')
    refused = await web.authenticate_request(_request())

    assert refused is not None and refused.status_code == 401
    assert web.account.authenticate.await_count == 2


async def test_a_refusal_is_never_kept():
    """A key that did not work, then does (just created, just fixed): it works on its next request."""
    alice = _account()
    web = _web([(401, 'Invalid API key'), alice])

    refused = await web.authenticate_request(_request())
    assert refused is not None and refused.status_code == 401
    assert len(web.auth_cache) == 0

    request = _request()
    assert await web.authenticate_request(request) is None
    assert request.state.account is alice


async def test_each_credential_is_authenticated_for_itself():
    alice, bob = _account('alice'), _account('bob', auth='rr_bob')
    web = _web([alice, bob])

    one, two = _request('rr_alice'), _request('rr_bob')
    await web.authenticate_request(one)
    await web.authenticate_request(two)

    assert one.state.account is alice and two.state.account is bob


async def test_a_login_over_a_websocket_does_not_read_the_kept_accounts():
    """Only an HTTP request's authentication does: a DAP login authenticates its credential every time."""
    web = _web([_account(), _account()])
    await web.authenticate_request(_request())

    await web.authenticate_credential('rr_alice')

    assert web.account.authenticate.await_count == 2


# ---------------------------------------------------------------------------
# The task server's account pushes
# ---------------------------------------------------------------------------


def _task_server(cache: AuthCache) -> TaskServer:
    """A task server with no open connection, in front of a web server that keeps ``cache``."""
    server = TaskServer.__new__(TaskServer)
    server._connections = {}
    server._server = SimpleNamespace(auth_cache=cache)
    return server


async def test_the_push_after_a_users_change_drops_that_users_kept_accounts():
    cache = AuthCache()
    cache.put('rr_alice', _account('alice'), cache.mark())
    cache.put('rr_bob', _account('bob'), cache.mark())

    await _task_server(cache).push_account_update('alice')

    assert cache.get('rr_alice') is None
    assert cache.get('rr_bob') is not None


async def test_the_push_after_an_organizations_change_drops_its_members_kept_accounts():
    cache = AuthCache()
    cache.put('rr_alice', _account('alice', 'org-1'), cache.mark())
    cache.put('rr_carol', _account('carol', 'org-2'), cache.mark())

    await _task_server(cache).push_org_update('org-1')

    assert cache.get('rr_alice') is None
    assert cache.get('rr_carol') is not None


async def test_a_task_server_with_no_web_server_pushes_as_before():
    server = TaskServer.__new__(TaskServer)
    server._connections = {}

    await server.push_account_update('alice')
    await server.push_org_update('org-1')
