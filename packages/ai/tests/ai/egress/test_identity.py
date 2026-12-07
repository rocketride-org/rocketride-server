# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""Unit tests for ai.egress.identity: the cache in front of the proxy's two questions."""

from __future__ import annotations

import asyncio

import pytest

from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError, ticket
from ai.egress.label import Label

CONTROL = '0123456789abcdef0123456789abcdef'
LABEL = Label(CONTROL, 'work')
ENGINE = EngineRef('e1')
GRANT = Grant(f'=control/{CONTROL}', 'work', 'openai', 'https://api.openai.com', {'apikey': 'sk-real'})


class _Inner:
    """Counts the real answers; refuses what it is told to."""

    def __init__(self) -> None:
        self.engine_calls = 0
        self.grant_calls = 0
        self.refuse = False
        self.gate: asyncio.Event | None = None

    async def engine_for(self, token, peer):
        self.engine_calls += 1
        if token != 'tok':
            raise IdentityError(401, 'unknown_engine', 'not an engine of this server')
        return ENGINE

    async def grant(self, engine, label, provider):
        self.grant_calls += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.refuse:
            raise IdentityError(403, 'not_granted', 'no such account')
        return GRANT

    async def admits(self, engine, label):
        # The cache asks it before every grant (R396); this stand-in admits all
        return None


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_a_grant_is_asked_once_and_then_served_from_the_cache():
    inner = _Inner()
    cached = CachedIdentity(inner)
    first = await cached.grant(ENGINE, LABEL, 'openai')
    assert first == GRANT
    assert await cached.grant(ENGINE, LABEL, 'openai') is first
    assert inner.grant_calls == 1


async def test_concurrent_first_requests_share_one_real_answer():
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    tasks = [asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai')) for _ in range(5)]
    await asyncio.sleep(0)
    inner.gate.set()
    results = await asyncio.gather(*tasks)
    assert results[0] == GRANT
    assert all(r is results[0] for r in results)
    assert inner.grant_calls == 1


async def test_a_grant_carries_the_ticket_taken_before_its_lookup_asked():
    # R339: a token flow tells a grant read before a row's forget by this ticket
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    task = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    during = ticket()  # a forget while the lookup runs takes a later one
    inner.gate.set()
    granted = await task
    assert granted.read < during
    # the inner identity's own grant is left as it was
    assert GRANT.read != granted.read


def test_a_grant_made_directly_takes_its_ticket_as_it_is_made_and_equality_ignores_it():
    before = ticket()
    made = Grant(f'=control/{CONTROL}', 'work', 'openai', 'https://api.openai.com', {'apikey': 'sk-real'})
    assert made.read > before
    assert made == GRANT and made.read != GRANT.read


async def test_a_waiter_whose_shared_lookup_was_cancelled_is_served_by_a_fresh_lookup():
    # CodeRabbit on #3674 (shared code: every relay's grant lookups go through
    # this cache): the request that owned a lookup is cancelled (a gRPC stream
    # cut, an HTTP client gone); a second request waiting on that same lookup
    # is served by a fresh one, never handed the first request's cancellation
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    owner = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    assert inner.grant_calls == 1
    owner.cancel()
    await asyncio.sleep(0)
    inner.gate.set()
    assert await waiter == GRANT
    assert inner.grant_calls == 2
    with pytest.raises(asyncio.CancelledError):
        await owner


async def test_an_owner_and_a_waiter_cancelled_together_both_end_cancelled_with_no_second_lookup():
    # a control release cuts both streams in one tick (T7's path): the waiter
    # was asked to cancel too, so it does not swallow that for a fresh lookup
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    owner = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    owner.cancel()
    waiter.cancel()
    for task in (owner, waiter):
        with pytest.raises(asyncio.CancelledError):
            await task
    inner.gate.set()
    await asyncio.sleep(0)
    assert inner.grant_calls == 1


async def test_a_waiter_cancelled_itself_is_cancelled_and_the_lookup_serves_the_rest():
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    owner = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    waiter.cancel()
    inner.gate.set()
    assert await owner == GRANT
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert inner.grant_calls == 1


async def test_a_refusal_is_not_cached():
    inner = _Inner()
    inner.refuse = True
    cached = CachedIdentity(inner)
    with pytest.raises(IdentityError):
        await cached.grant(ENGINE, LABEL, 'openai')
    inner.refuse = False
    assert await cached.grant(ENGINE, LABEL, 'openai') == GRANT
    assert inner.grant_calls == 2


async def test_waiters_on_a_refused_first_request_are_refused_too():
    inner = _Inner()
    inner.refuse = True
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    tasks = [asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai')) for _ in range(3)]
    await asyncio.sleep(0)
    inner.gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(r, IdentityError) for r in results)
    assert inner.grant_calls == 1


async def test_a_grant_expires_after_its_ttl():
    inner, clock = _Inner(), _Clock()
    cached = CachedIdentity(inner, ttl=60, clock=clock)
    await cached.grant(ENGINE, LABEL, 'openai')
    clock.now += 59
    await cached.grant(ENGINE, LABEL, 'openai')
    clock.now += 2
    await cached.grant(ENGINE, LABEL, 'openai')
    assert inner.grant_calls == 2


async def test_forgetting_a_control_drops_its_grants():
    inner = _Inner()
    cached = CachedIdentity(inner)
    await cached.grant(ENGINE, LABEL, 'openai')
    cached.forget_control(GRANT.control_id)
    await cached.grant(ENGINE, LABEL, 'openai')
    assert inner.grant_calls == 2


class _RowInner:
    """Answers each label with a grant from the keyring row the label's account names."""

    def __init__(self) -> None:
        self.grant_calls = 0
        self.gate: asyncio.Event | None = None

    async def grant(self, engine, label, provider):
        self.grant_calls += 1
        if self.gate is not None:
            await self.gate.wait()
        row = {'a': 'row-A', 'b': 'row-B'}[label.account]
        return Grant(f'=control/{label.control_id}', label.account, provider, 'https://x', {'apikey': 'k'}, row_id=row)

    async def admits(self, engine, label):
        # The cache asks it before every grant (R396); this stand-in admits all
        return None


OTHER_CONTROL = 'fedcba9876543210fedcba9876543210'


async def test_forgetting_a_row_drops_only_the_grants_read_from_that_row_under_every_control():
    inner = _RowInner()
    cached = CachedIdentity(inner)
    labels = [Label(c, a) for c in (CONTROL, OTHER_CONTROL) for a in ('a', 'b')]
    for label in labels:
        await cached.grant(ENGINE, label, 'openai')
    assert inner.grant_calls == 4

    # Row A goes under both controls; row B's grants stay cached
    cached.forget_row('row-A')
    for label in labels:
        await cached.grant(ENGINE, label, 'openai')
    assert inner.grant_calls == 6


async def test_forgetting_an_empty_row_id_drops_nothing_and_leaves_lookups_in_flight_alone():
    inner = _RowInner()
    cached = CachedIdentity(inner)
    await cached.grant(ENGINE, Label(CONTROL, 'a'), 'openai')
    epoch = cached._epoch
    cached.forget_row('')
    await cached.grant(ENGINE, Label(CONTROL, 'a'), 'openai')
    assert inner.grant_calls == 1
    assert cached._epoch == epoch


async def test_a_grant_fetched_across_a_row_forget_serves_its_request_but_is_not_kept():
    inner = _RowInner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    label = Label(CONTROL, 'a')
    task = asyncio.create_task(cached.grant(ENGINE, label, 'openai'))
    await asyncio.sleep(0)
    # The row is deleted while the first lookup is still in flight
    cached.forget_row('row-A')
    inner.gate.set()
    assert (await task).row_id == 'row-A'
    await cached.grant(ENGINE, label, 'openai')
    assert inner.grant_calls == 2


def test_a_grant_from_no_row_carries_an_empty_row_id():
    assert GRANT.row_id == ''


async def test_forgetting_an_engine_drops_its_recognition_and_grants():
    inner = _Inner()
    cached = CachedIdentity(inner)
    assert await cached.engine_for('tok', '127.0.0.1') == ENGINE
    await cached.grant(ENGINE, LABEL, 'openai')
    cached.forget_engine('e1')
    await cached.engine_for('tok', '127.0.0.1')
    await cached.grant(ENGINE, LABEL, 'openai')
    assert (inner.engine_calls, inner.grant_calls) == (2, 2)


async def test_a_grant_fetched_across_a_forget_serves_its_request_but_is_not_kept():
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    task = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    # the revocation lands while the first lookup is still in flight
    cached.forget_control(GRANT.control_id)
    inner.gate.set()
    assert await task == GRANT
    await cached.grant(ENGINE, LABEL, 'openai')
    assert inner.grant_calls == 2


async def test_a_request_after_a_forget_does_not_join_a_lookup_from_before_it():
    inner = _Inner()
    inner.gate = asyncio.Event()
    cached = CachedIdentity(inner)
    before = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    cached.forget_control(GRANT.control_id)
    after = asyncio.create_task(cached.grant(ENGINE, LABEL, 'openai'))
    await asyncio.sleep(0)
    inner.gate.set()
    await asyncio.gather(before, after)
    assert inner.grant_calls == 2


async def test_a_sweep_drops_expired_entries_without_a_request_for_them():
    inner, clock = _Inner(), _Clock()
    cached = CachedIdentity(inner, ttl=60, clock=clock)
    await cached.engine_for('tok', '127.0.0.1')
    await cached.grant(ENGINE, LABEL, 'openai')
    clock.now += 30
    cached.sweep()
    assert cached._grants and cached._engines
    clock.now += 31
    cached.sweep()
    assert not cached._grants and not cached._engines


async def test_a_busy_cache_sweeps_on_its_own():
    inner, clock = _Inner(), _Clock()
    cached = CachedIdentity(inner, ttl=60, clock=clock)
    await cached.grant(ENGINE, Label(CONTROL, 'other'), 'openai')
    clock.now += 61
    # a request for a different key still clears the expired one
    await cached.grant(ENGINE, LABEL, 'openai')
    assert list(cached._grants) == [(ENGINE.engine_id, str(LABEL), 'openai')]


async def test_the_sweeper_drops_an_entry_at_its_expiry_not_a_sweep_later():
    cached = CachedIdentity(_Inner(), ttl=0.2)
    sweeper = asyncio.create_task(cached.sweep_forever())
    try:
        await asyncio.sleep(0.05)  # the sweeper is asleep on an empty cache
        await cached.grant(ENGINE, LABEL, 'openai')
        await asyncio.sleep(0.1)
        assert cached._grants  # not expired yet
        await asyncio.sleep(0.25)
        assert not cached._grants
    finally:
        sweeper.cancel()


async def test_clear_drops_everything():
    cached = CachedIdentity(_Inner())
    await cached.engine_for('tok', '127.0.0.1')
    await cached.grant(ENGINE, LABEL, 'openai')
    cached.clear()
    assert not cached._grants and not cached._engines and not cached._pending


async def test_admits_asks_the_inner_identity_every_time():
    class _Holds(_Inner):
        def __init__(self):
            super().__init__()
            self.admits_calls = 0

        async def admits(self, engine, label):
            self.admits_calls += 1
            if label.account != 'work':
                raise IdentityError(403, 'not_held', 'no')

    inner = _Holds()
    cached = CachedIdentity(inner)
    await cached.admits(ENGINE, LABEL)
    await cached.admits(ENGINE, LABEL)
    with pytest.raises(IdentityError):
        await cached.admits(ENGINE, Label(CONTROL, 'other'))
    assert inner.admits_calls == 3


async def test_the_engine_cache_never_holds_the_raw_token():
    cached = CachedIdentity(_Inner())
    await cached.engine_for('tok', '127.0.0.1')
    assert all('tok' not in key for key in cached._engines)


async def test_an_unknown_engine_is_refused_and_not_remembered():
    inner = _Inner()
    cached = CachedIdentity(inner)
    for _ in range(2):
        with pytest.raises(IdentityError) as info:
            await cached.engine_for('wrong', '127.0.0.1')
        assert info.value.status == 401
    assert inner.engine_calls == 2


def test_a_grant_never_prints_its_secret():
    assert 'sk-real' not in repr(GRANT)


def test_a_grants_fields_are_frozen_and_a_secret_field_wins_over_a_plain_one():
    secrets, fields = {'apikey': 'sk-real'}, {'apikey': 'plain', 'project': 'p7'}
    grant = Grant('=control/x', 'work', 'openai', 'https://api.openai.com', secrets, ('read',), fields, ('docs',))
    secrets['apikey'] = 'changed'
    assert (grant.value('apikey'), grant.value('project'), grant.value('nothing')) == ('sk-real', 'p7', None)
    with pytest.raises(TypeError):
        grant.secrets['apikey'] = 'x'
    assert grant.targets == ('docs',) and 'sk-real' not in repr(grant)


def test_a_grant_takes_its_secrets_as_fields_never_a_bare_key():
    with pytest.raises(ValueError):
        Grant('=control/x', 'work', 'openai', 'https://api.openai.com', 'sk-real')
