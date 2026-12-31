# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.


"""The shell's serving verdict cache has a hard expiry and never caches an outage.

A verdict used to be kept for as long as its caller kept asking, and an
``authenticate`` exception was turned into an anonymous verdict that was then
cached for the full window. On this branch one cache answers every served
artifact (``_version_dirs_for``); develop's second cache (``_authorize_app``)
does not exist here, so its cases run against this one. Fake account, fake clock.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import ai.account
import ai.account.app_deploy as app_deploy_mod
import ai.modules.shell.shell as shell_mod
from ai.account.store import Store


class _Clock:
    """Deterministic stand-in for the module's ``time`` import."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def time(self) -> float:
        return self.now


class _Account:
    """SaaS-shaped account: ``outages`` authenticate calls raise, then succeed."""

    capabilities = ('saas',)

    def __init__(self, outages: int = 0, error_tuples=()) -> None:
        self.outages = outages
        self.error_tuples = list(error_tuples)
        self.entitled = {'app.x'}
        self.authentications = 0

    async def authenticate(self, token):
        self.authentications += 1
        if self.error_tuples:
            return self.error_tuples.pop(0)
        if self.outages:
            self.outages -= 1
            raise RuntimeError('database unavailable')
        return SimpleNamespace(userId='u1', organization=None, sysPermissions=[])

    async def get_apps_for_user(self, user_id, organizations, sys_perms=None):
        # A registry version, so the entry probe reaches the serving checks instead of stopping at "unpublished"
        return [{'id': app_id, 'registryVersion': 1} for app_id in sorted(self.entitled)]

    async def get_public_apps(self):
        return []


def _setup(monkeypatch, account):
    clock = _Clock()
    monkeypatch.setattr(shell_mod, 'time', clock)
    monkeypatch.setattr(shell_mod, '_version_dir_cache', {})
    monkeypatch.setattr(ai.account, 'account', account)

    async def entitled_version_dirs(info, artifact_id, kind='app'):
        if info is not None and artifact_id in account.entitled:
            return {1: f'{artifact_id}/v1/dist'}
        return {}

    async def entitled_serving(info, artifact_id, kind='app'):
        # The route's own resolver: the same map, with the versions served
        # only to a subscriber (none unless a test names some)
        dirs = await entitled_version_dirs(info, artifact_id, kind)
        gated = frozenset(v for v in getattr(account, 'subscription_versions', ()) if v in dirs)
        previews = {v: frozenset(getattr(account, 'previews', ())) for v in gated} or None
        return app_deploy_mod.ServingGrant(dirs, gated, 'org-2', previews)

    async def org_subscribed(org_id, artifact_id):
        account.subscription_questions = getattr(account, 'subscription_questions', 0) + 1
        return bool(getattr(account, 'subscribed', False))

    monkeypatch.setattr(app_deploy_mod, 'entitled_version_dirs', entitled_version_dirs)
    monkeypatch.setattr(app_deploy_mod, 'entitled_serving', entitled_serving)
    monkeypatch.setattr(app_deploy_mod, 'org_subscribed', org_subscribed)
    monkeypatch.setattr(shell_mod, '_subscription_allowed', {})
    return clock


def _dirs():
    return asyncio.run(shell_mod._version_dirs_for('tok', 'app', 'app.x', want=1))


SERVED = {1: 'app.x/v1/dist'}


def test_version_dirs_auth_exception_is_not_cached(monkeypatch):
    """An authenticate outage answers anonymously once; the next call re-authenticates."""
    account = _Account(outages=1)
    _setup(monkeypatch, account)

    assert _dirs() == {}  # the anonymous map while auth is down
    assert _dirs() == SERVED  # not served the anonymous map from the cache
    assert account.authentications == 2


def test_hot_verdict_expires_hard(monkeypatch):
    """Hits every 60 s do not keep a verdict past 300 s."""
    account = _Account()
    clock = _setup(monkeypatch, account)

    assert _dirs() == SERVED
    account.entitled = set()  # revoked
    for _ in range(4):
        clock.now += 60
        assert _dirs() == SERVED  # still inside the hard window
    clock.now += 60  # 300 s after the first resolution
    assert _dirs() == {}


def test_version_dirs_unavailable_error_tuple_is_not_cached(monkeypatch):
    """A 503 error tuple is an outage: answered anonymously once, never cached."""
    account = _Account(error_tuples=[(503, 'unavailable')])
    _setup(monkeypatch, account)

    assert _dirs() == {}
    assert _dirs() == SERVED
    assert account.authentications == 2


def test_version_dirs_no_answer_is_not_cached(monkeypatch):
    """A token was presented and authenticate answered nothing: neither an identity nor a denial, so no verdict."""
    account = _Account(error_tuples=[None])
    _setup(monkeypatch, account)

    assert _dirs() == {}
    assert _dirs() == SERVED
    assert account.authentications == 2


def test_version_dirs_denial_error_tuple_is_cached(monkeypatch):
    """A 401 error tuple is a definite denial: the anonymous answer is cached."""
    account = _Account(error_tuples=[(401, 'invalid')])
    _setup(monkeypatch, account)

    assert _dirs() == {}
    assert _dirs() == {}
    assert account.authentications == 1


def test_app_entry_info_auth_exception_answers_anonymously(monkeypatch):
    """The resolution probe answers as anonymous when authentication raises."""
    account = _Account(outages=2)
    _setup(monkeypatch, account)

    assert asyncio.run(shell_mod._app_entry_info('tok', 'app.x')) is None


def test_real_deny_is_still_cached(monkeypatch):
    """Control: an error tuple from authenticate (a real deny) is cached as before."""
    account = _Account()
    _setup(monkeypatch, account)

    async def deny(token):
        account.authentications += 1
        return (401, 'invalid token')

    account.authenticate = deny
    assert _dirs() == {}
    assert _dirs() == {}
    assert account.authentications == 1


def test_an_outage_leaves_nothing_in_the_cache(monkeypatch):
    """The anonymous answer of an outage is not stored at all: the map stays empty."""
    account = _Account(outages=1)
    _setup(monkeypatch, account)

    assert _dirs() == {}
    assert shell_mod._version_dir_cache == {}


# =============================================================================
# THE SUBSCRIPTION OF A SUBSCRIPTION APP — asked at serving, never part of the verdict
# =============================================================================


def test_a_subscription_app_is_not_served_without_the_subscription(monkeypatch):
    """The binding entitles the version; without the subscription its bytes are withheld, as for any unentitled caller."""
    account = _Account()
    account.subscription_versions = (1,)
    _setup(monkeypatch, account)

    assert _dirs() == {}
    assert asyncio.run(shell_mod._app_entry_info('tok', 'app.x')) is None
    account.subscribed = True
    entry = asyncio.run(shell_mod._app_entry_info('tok', 'app.x'))
    assert entry is not None and entry['entry'] == '/apps/app.x/v1/remoteEntry.js', (
        'the probe answers once the subscription is active'
    )


def test_a_refusal_is_never_remembered_so_a_new_subscription_serves_at_once(monkeypatch):
    """The verdict is cached; the subscription is asked again on every refused request, with no clock moved."""
    account = _Account()
    account.subscription_versions = (1,)
    _setup(monkeypatch, account)

    assert _dirs() == {} and _dirs() == {}
    assert account.subscription_questions == 2 and account.authentications == 1
    account.subscribed = True
    assert _dirs() == SERVED
    assert account.authentications == 1, 'the binding walk was not repeated: only the subscription was asked'


def test_a_confirmed_subscription_answers_for_seconds_only(monkeypatch):
    """An allow is remembered for the short window; a cancellation stops the serving once it lapses, inside the verdict's life."""
    account = _Account()
    account.subscription_versions = (1,)
    account.subscribed = True
    clock = _setup(monkeypatch, account)

    assert _dirs() == SERVED and _dirs() == SERVED
    assert account.subscription_questions == 1
    account.subscribed = False
    clock.now += shell_mod._SUBSCRIPTION_ALLOW_SECONDS - 0.1
    assert _dirs() == SERVED, 'inside the window the confirmation stands'
    clock.now += 0.2
    assert _dirs() == {}
    assert clock.now - 1_000_000.0 < shell_mod._APP_AUTH_TTL and account.authentications == 1


def test_a_subscription_apps_icon_and_readme_serve_without_the_subscription(monkeypatch):
    """The store, the landing and checkout show the icon and readme to people deciding whether to subscribe; the rest stays withheld."""
    account = _Account()
    account.subscription_versions = (1,)
    account.previews = ('icon.svg', 'docs/README.md')
    _setup(monkeypatch, account)

    def ask(path):
        return asyncio.run(shell_mod._version_dirs_for('tok', 'app', 'app.x', want=1, path=path))

    assert ask('icon.svg') == SERVED
    assert ask('docs/README.md') == SERVED
    assert ask('remoteEntry.js') == {}
    assert ask(None) == {}
    assert _dirs() == {}, 'without a path nothing of the version is served'


def test_an_app_served_without_a_subscription_asks_nothing(monkeypatch):
    """A free or paywall app, and the publisher's own org, name no gated version: no subscription question at all."""
    account = _Account()
    _setup(monkeypatch, account)

    assert _dirs() == SERVED
    assert getattr(account, 'subscription_questions', 0) == 0


def test_oss_serving_asks_no_subscription(monkeypatch):
    """OSS serving is open: every servable version, no binding walk, no subscription."""
    account = _Account()
    account.subscription_versions = (1,)
    _setup(monkeypatch, account)
    monkeypatch.setattr(shell_mod, '_is_saas', lambda: False)

    async def open_version_dirs(artifact_id, kind='app'):
        return {1: f'{artifact_id}/v1/dist'}

    monkeypatch.setattr(app_deploy_mod, 'open_version_dirs', open_version_dirs)
    assert _dirs() == SERVED
    assert getattr(account, 'subscription_questions', 0) == 0 and account.authentications == 0


def test_the_refusal_is_the_one_404_and_is_never_stored(monkeypatch):
    """No new shape: a caller without the subscription gets the route's own 404, marked no-store so a browser asks again."""
    account = _Account()
    account.subscription_versions = (1,)
    _setup(monkeypatch, account)
    request = SimpleNamespace(cookies={shell_mod._APP_COOKIE: 'tok'}, headers={})

    try:
        asyncio.run(shell_mod._serve_versioned(request, 'app', 'app.x', 1, ['remoteEntry.js']))
    except shell_mod.HTTPException as refused:
        assert refused.status_code == 404 and refused.detail == 'Not found'
        assert refused.headers == {'Cache-Control': 'no-store'}
    else:
        raise AssertionError('a subscription app was served without the subscription')


def _served_as(monkeypatch):
    """Serve files of app.x v1 through the route and its own verdict; returns name -> 'page' or 'download'."""

    async def read_bytes(path):
        return b'x'

    store = SimpleNamespace(_store=SimpleNamespace(read_bytes=read_bytes))
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    request = SimpleNamespace(cookies={shell_mod._APP_COOKIE: 'tok'}, headers={}, method='GET')

    def served_as(name):
        response = asyncio.run(shell_mod._serve_versioned(request, 'app', 'app.x', 1, [name]))
        sandboxed = response.headers.get('content-security-policy') == 'sandbox'
        assert sandboxed == ('content-disposition' in response.headers)
        return 'download' if sandboxed else 'page'

    return served_as


def test_a_withheld_apps_icon_is_never_a_page_and_its_other_files_are(monkeypatch):
    """A non-subscriber gets the icon as a sandboxed download and nothing else; a subscriber the app's pages as pages."""
    account = _Account()
    account.subscription_versions = (1,)
    account.previews = ('icon.svg',)
    _setup(monkeypatch, account)
    served_as = _served_as(monkeypatch)

    assert served_as('icon.svg') == 'download'
    with pytest.raises(shell_mod.HTTPException):
        served_as('page.html')

    account.subscribed = True
    assert served_as('icon.svg') == 'download'
    assert served_as('page.html') == 'page'


def test_an_icon_stays_a_download_when_a_deploy_replaces_the_verdict_during_the_lookup(monkeypatch):
    """The verdict that let the file out decides how it is served, not the one cached by the time the answer is built."""
    account = _Account()
    account.subscription_versions = (1,)
    account.previews = ('icon.svg',)
    _setup(monkeypatch, account)
    served_as = _served_as(monkeypatch)

    async def replaced_meanwhile(org_id, artifact_id):
        for key, entry in list(shell_mod._version_dir_cache.items()):
            shell_mod._version_dir_cache[key] = {**entry, 'dirs': {}, 'previews': {}}
        return False

    monkeypatch.setattr(app_deploy_mod, 'org_subscribed', replaced_meanwhile)

    assert served_as('icon.svg') == 'download'


def test_an_expired_verdict_opens_no_page_while_authentication_is_down(monkeypatch):
    """The expired verdict stays in the cache through an outage; it must not decide anything."""
    account = _Account()
    clock = _setup(monkeypatch, account)
    served_as = _served_as(monkeypatch)
    assert served_as('page.html') == 'page'

    async def public_only(info, artifact_id, kind='app'):
        return {1: f'{artifact_id}/v1/dist'}

    monkeypatch.setattr(app_deploy_mod, 'entitled_version_dirs', public_only)
    clock.now += 301
    account.outages = 1
    assert served_as('page.html') == 'download'
