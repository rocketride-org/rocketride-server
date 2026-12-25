# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for the rate limits tool_http_request counts in ``self.state``.

The limiter runs over a real binding's state door: the two-replica harness's
server (the real node-door handlers over an in-process state store), so the
counters move with the store's own atomic ``incr``. The clock the windows are
named from is a hand-driven stand-in.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from rocketlib.doors import NodeState

from test.framework.replicas import Owner, ReplicaServer

# Add the node source directory to sys.path so the module imports without the
# package (whose IGlobal imports the engine's rocketlib bases)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'tool_http_request'))

import rate_limiter  # noqa: E402
from rate_limiter import ANY_URL, RateLimitError, RateLimits, StateRateLimiter, limiter_id  # noqa: E402

ALICE = Owner(orgId='org-a', userId='alice')
BOB = Owner(orgId='org-a', userId='bob')

#: The limiter the tests count under: one whitelist's name.
LIMITER = limiter_id([r'^https://api\.example\.com/'])

#: The state key of the limiter's in-flight slots.
INFLIGHT = f'tool_http_request.{LIMITER}.inflight'


class _Clock:
    """A hand-driven stand-in for the ``time`` module the rate limiter reads."""

    def __init__(self):
        self.now = 1_000_020.0

    def time(self) -> float:
        """Return the current fake time in seconds."""
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the fake time forward."""
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    """Freeze the windows' clock so a window closes only when a test advances it."""
    fake = _Clock()
    monkeypatch.setattr(rate_limiter, 'time', fake)
    return fake


@pytest.fixture
def server():
    """The server whose state store every binding of a test reaches."""
    with ReplicaServer() as replica_server:
        yield replica_server


@contextmanager
def _binding(server, owner=ALICE, engine=None):
    """One binding's state door (its caller's own scope), admitted for the block (on ``engine``, else a new one)."""
    # The server admits the binding with the control's own user as its caller
    with server.binding(owner, engine=engine) as binding:
        yield NodeState(binding)


def _limiter(state, per_second=100, per_minute=1000, concurrent=10, limiter=LIMITER):
    """A limiter over ``state`` with the given limits, counting under ``limiter``."""
    return StateRateLimiter(state, RateLimits(per_second, per_minute, concurrent), limiter)


def test_requests_within_the_limits_are_admitted(server, clock):
    with _binding(server) as state:
        limiter = _limiter(state, per_second=3)
        for _ in range(3):
            limiter.release(limiter.acquire())


def test_the_per_second_window_refuses_until_it_closes(server, clock):
    with _binding(server) as state:
        limiter = _limiter(state, per_second=2)
        for _ in range(2):
            limiter.release(limiter.acquire())
        with pytest.raises(RateLimitError, match='per second'):
            limiter.acquire()
        clock.advance(1)
        limiter.release(limiter.acquire())


def test_the_per_minute_window_refuses_until_it_closes(server, clock):
    with _binding(server) as state:
        limiter = _limiter(state, per_minute=3)
        for _ in range(3):
            limiter.release(limiter.acquire())
            clock.advance(1)
        with pytest.raises(RateLimitError, match='per minute'):
            limiter.acquire()
        clock.advance(60)
        limiter.release(limiter.acquire())


def test_the_in_flight_count_caps_concurrent_requests(server, clock):
    with _binding(server) as state:
        limiter = _limiter(state, concurrent=1)
        slot = limiter.acquire()
        with pytest.raises(RateLimitError, match='concurrent'):
            limiter.acquire()
        limiter.release(slot)
        limiter.release(limiter.acquire())


def test_a_refused_request_gives_back_what_it_took(server, clock):
    """A request one limit refuses gives back the slot and the window it took from the others."""
    with _binding(server) as state:
        limiter = _limiter(state, per_second=5, per_minute=1, concurrent=1)
        limiter.release(limiter.acquire())
        # Refused by the minute: the second window and the in-flight slot are given back
        with pytest.raises(RateLimitError, match='per minute'):
            limiter.acquire()
        assert state.get(INFLIGHT) == {}
        assert state.get(f'tool_http_request.{LIMITER}.second:{int(clock.now)}') == 1
        clock.advance(60)
        limiter.release(limiter.acquire())


def test_refused_attempts_never_keep_an_abandoned_slot_alive(server, clock):
    # A replica died holding the only slot: attempts keep arriving and are
    # refused, and the slot still frees itself 330 s after it was taken
    with _binding(server) as state:
        limiter = _limiter(state, concurrent=1)
        limiter.acquire()  # never released
        for _ in range(3):
            clock.advance(100)
            with pytest.raises(RateLimitError, match='concurrent'):
                limiter.acquire()
        clock.advance(31)
        limiter.release(limiter.acquire())


class _FailingWindow:
    """A state door whose increments of one window fail as the store would (a full store, a lost channel)."""

    def __init__(self, state, window: str):
        """Wrap ``state``; increments of the limiter's ``window`` counters fail."""
        self._state = state
        self._window = f'tool_http_request.{LIMITER}.{window}'

    def __getattr__(self, name):
        return getattr(self._state, name)

    def incr(self, key, amount=1, ttl=None):
        if key.startswith(self._window) and amount > 0:
            raise RuntimeError('state.incr: the store is full')
        return self._state.incr(key, amount, ttl=ttl)


@pytest.mark.parametrize('window', ['second:', 'minute:'])
def test_a_failing_window_gives_back_what_was_taken(server, clock, window):
    """A window the state store fails gives back the slot and the windows already counted."""
    with _binding(server) as state:
        with pytest.raises(RuntimeError, match='the store is full'):
            _limiter(_FailingWindow(state, window), concurrent=1).acquire()
        # The slot and the second window are given back: the next request is admitted
        assert state.get(INFLIGHT) == {}
        assert not state.get(f'tool_http_request.{LIMITER}.second:{int(clock.now)}')
        limiter = _limiter(state, per_second=1, concurrent=1)
        limiter.release(limiter.acquire())


class _FailingRelease:
    """A state door whose slots lock fails once the request has run (a lost channel)."""

    def __init__(self, state):
        self._state = state
        self.failing = False

    def __getattr__(self, name):
        return getattr(self._state, name)

    def lock(self, key, *args, **kwargs):
        if self.failing:
            raise RuntimeError('state.lock: the channel is gone')
        return self._state.lock(key, *args, **kwargs)


def test_a_failing_release_keeps_the_request_result(server, clock):
    with _binding(server) as state:
        door = _FailingRelease(state)
        limiter = _limiter(door, concurrent=1)
        slot = limiter.acquire()
        door.failing = True
        # The request completed: giving the slot back fails quietly
        limiter.release(slot)
        door.failing = False
        # The slot is still taken, and gone once its own expiry passes
        with pytest.raises(RateLimitError, match='concurrent'):
            limiter.acquire()
        clock.advance(331)
        limiter.release(limiter.acquire())


def test_every_binding_of_one_owner_counts_against_the_same_limits(server, clock):
    # Two bindings stand for two replicas serving one control: one count
    engine = server.engine()
    with _binding(server, engine=engine) as first, _binding(server, engine=engine) as second:
        _limiter(first, per_second=2).acquire()
        _limiter(second, per_second=2).acquire()
        # Two slots of ten are taken: the per-second window refuses the third
        with pytest.raises(RateLimitError, match='per second'):
            _limiter(first, per_second=2).acquire()


def test_another_owner_has_limits_of_its_own(server, clock):
    engine = server.engine()
    with _binding(server, ALICE, engine) as alice, _binding(server, BOB, engine) as bob:
        _limiter(alice, per_second=1).acquire()
        with pytest.raises(RateLimitError):
            _limiter(alice, per_second=1).acquire()
        _limiter(bob, per_second=1).acquire()


def test_a_limiter_is_named_by_the_whitelist_it_limits():
    """A limiter is named by its whitelist, whatever the order and repetition of its patterns."""
    # The order and repetition of the patterns do not matter; another pattern is another limiter
    one = limiter_id([r'^https://a\.example/', r'^https://b\.example/'])
    assert one == limiter_id([r'^https://b\.example/', r'^https://a\.example/', r'^https://a\.example/'])
    assert one != limiter_id([r'^https://a\.example/'])
    assert len(one) == 16
    assert limiter_id([]) == limiter_id(['']) == ANY_URL


def test_two_pipelines_reaching_one_whitelist_share_its_limits(server, clock):
    """Two pipelines of one caller reaching one whitelist count against one limiter."""
    # Two controls of one caller (two pipelines, two node ids): one whitelist is one limiter
    chat = Owner(orgId='org-a', userId='alice', address='acme.chat.webhook')
    support = Owner(orgId='org-a', userId='alice', address='acme.support.webhook')
    engine = server.engine()
    with _binding(server, chat, engine) as first, _binding(server, support, engine) as second:
        _limiter(first, per_second=2).acquire()
        _limiter(second, per_second=2).acquire()
        with pytest.raises(RateLimitError, match='per second'):
            _limiter(first, per_second=2).acquire()


def test_another_whitelist_counts_apart(server, clock):
    """A node with another whitelist counts against a limiter of its own."""
    # One caller, one binding, two limiters: the other API's budget is untouched
    with _binding(server) as state:
        _limiter(state, per_second=1).acquire()
        with pytest.raises(RateLimitError, match='per second'):
            _limiter(state, per_second=1).acquire()
        _limiter(state, per_second=1, limiter=limiter_id([r'^https://other\.example/'])).acquire()
