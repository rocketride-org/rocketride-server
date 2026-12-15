# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Regression tests for persistent memory node.

Covers the CodeRabbit review follow-ups:
  - Atomic history appends under concurrent writes
  - TTL inheritance for turns added after session creation
  - Explicit Redis close() on teardown (no reliance on GC)
and two first calls of one session opening it at once
and the state store's ceilings: every write within seven days, and an index
of sessions that outlives every session record.
"""

from __future__ import annotations

import sys
import contextvars
import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from ai.constants import CONST_STATE_MAX_TTL_SECONDS, CONST_STATE_MAX_VALUE_BYTES
from test.mocks.redis_fake import FakeRedis
from nodes.memory_persistent.memory_store import (
    _INDEX_KEY,
    MAX_STATE_SESSIONS,
    StateBackend,
    PersistentMemoryStore,
    RedisBackend,
    _session_key,
)


# ---------------------------------------------------------------------------
# Atomic appends (state backend)
# ---------------------------------------------------------------------------


def _turn(n):
    """One turn of a conversation."""
    return {'role': 'user', 'content': f'turn {n}'}


def test_state_append_history_is_atomic_under_concurrent_writes(state):
    """Concurrent appends to one session each land: the state lock covers read, append and write."""
    backend = StateBackend(state)
    backend.create_session('session-atomic')

    num_threads = 4
    appends_per_thread = 25

    def worker():
        for n in range(appends_per_thread):
            backend.append_history('session-atomic', _turn(n), keep=1000)

    threads = [threading.Thread(target=contextvars.copy_context().run, args=(worker,)) for _ in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    entries = backend.get_history('session-atomic', limit=0)['entries']
    assert len(entries) == num_threads * appends_per_thread


def test_append_history_keeps_the_newest_turns(state):
    """The cap drops the oldest turns, on both backends alike."""
    for backend in (StateBackend(state), _make_redis_backend_with_fake()):
        backend.create_session('capped')
        for n in range(5):
            assert backend.append_history('capped', _turn(n), keep=2)['ok'] is True
        assert backend.get_history('capped', limit=0)['entries'] == [_turn(3), _turn(4)]


def _long_turn(n):
    """One assistant turn of about 20 KB, the length of a long agent answer."""
    return {'role': 'assistant', 'content': f'{n}:' + 'x' * 20_000}


def test_state_a_session_of_long_turns_keeps_the_newest_that_fit_in_one_state_value(state):
    """Past the state store's value cap the oldest turns go first, and every append still lands."""
    backend = StateBackend(state)
    backend.create_session('long')

    # Well past what one state value holds (26 turns of 20 KB), all under the count cap
    for n in range(40):
        assert backend.append_history('long', _long_turn(n), keep=100)['ok'] is True

    entries = backend.get_history('long', limit=0)['entries']
    assert entries[-1] == _long_turn(39)
    assert _long_turn(0) not in entries
    assert entries == [_long_turn(n) for n in range(40 - len(entries), 40)]
    assert len(json.dumps(state.get(_session_key('long')), separators=(',', ':'))) <= CONST_STATE_MAX_VALUE_BYTES


def test_state_a_turn_larger_than_one_state_value_fails_naming_the_limit_and_keeps_the_session(state):
    """A turn that cannot fit even alone is refused, never cut, and the session keeps its turns."""
    backend = StateBackend(state)
    backend.create_session('huge')
    assert backend.append_history('huge', _turn(0), keep=100)['ok'] is True

    with pytest.raises(ValueError, match=str(CONST_STATE_MAX_VALUE_BYTES)):
        backend.append_history('huge', {'role': 'assistant', 'content': 'x' * CONST_STATE_MAX_VALUE_BYTES}, keep=100)

    assert backend.get_history('huge', limit=0)['entries'] == [_turn(0)]


# ---------------------------------------------------------------------------
# Opening a session two first calls race for
# ---------------------------------------------------------------------------


class _RacingState:
    """The state door; the first read of a session's record lets another call create that session first."""

    def __init__(self, state, other_call):
        """Wrap ``state``; ``other_call`` runs once, right after the first record read."""
        self._state = state
        self._other_call = other_call

    def get(self, key):
        """Read, then let the other call in once."""
        value = self._state.get(key)
        if key == _session_key('s1') and self._other_call:
            other_call, self._other_call = self._other_call, None
            other_call()
        return value

    def __getattr__(self, name):
        """Every other operation is the door's own."""
        return getattr(self._state, name)


def test_open_session_resumes_the_session_another_first_call_just_created(state):
    """A create that loses the race to another call's create resumes that session instead of failing."""
    other = PersistentMemoryStore(StateBackend(state))
    store = PersistentMemoryStore(StateBackend(_RacingState(state, lambda: other.open_session('s1'))))

    assert store.open_session('s1')['ok'] is True
    assert store.append_history('s1', _turn(0), keep=10)['ok'] is True
    assert other.get_history('s1', limit=0)['entries'] == [_turn(0)]


def test_open_session_refuses_a_session_the_store_cannot_create(state):
    """A session neither there nor creatable is refused with the store's reason."""
    store = PersistentMemoryStore(StateBackend(state))
    for n in range(MAX_STATE_SESSIONS):
        assert store.open_session(f's{n}')['ok'] is True
    refused = store.open_session('one-too-many')
    assert refused['ok'] is False
    assert 'Maximum sessions' in refused['error']


# ---------------------------------------------------------------------------
# TTL inheritance — in-memory backend
# ---------------------------------------------------------------------------


def test_state_turns_added_after_session_start_inherit_remaining_ttl(state):
    """A turn added after session creation must expire with the session, not outlive it."""
    now = [1000.0]
    with patch('nodes.memory_persistent.memory_store.time') as fake_time:
        fake_time.time = lambda: now[0]
        backend = StateBackend(state)
        backend.create_session('session-ttl', ttl_seconds=0.5)

        # Add a turn well after creation (but still within TTL)
        now[0] += 0.2
        assert backend.append_history('session-ttl', _turn(0), keep=10)['ok'] is True

        # Still within TTL window: the turn must be there
        assert backend.get_history('session-ttl', limit=0)['entries'] == [_turn(0)]

        # Move past the original session TTL: the turn expires with the session, not outlasting it
        now[0] += 0.5
        assert backend.get_history('session-ttl', limit=0)['ok'] is False


def test_state_create_prunes_expired_session_before_duplicate_check(state):
    """An expired session ID can be recreated without waiting for list_sessions."""
    now = [time.time()]
    with patch('nodes.memory_persistent.memory_store.time') as fake_time:
        fake_time.time = lambda: now[0]
        backend = StateBackend(state)
        backend.create_session('reusable', ttl_seconds=1)
        now[0] += 2

        result = backend.create_session('reusable')

        assert result['ok'] is True
        assert backend.resume_session('reusable')['ok'] is True


# ---------------------------------------------------------------------------
# The state store's ceilings (every value within seven days; the index last)
# ---------------------------------------------------------------------------


class _RecordingState:
    """The state door, recording the time, key and ttl of every ``put``."""

    def __init__(self, state, clock):
        """Wrap ``state``; ``clock`` names the time each put is recorded at."""
        self._state = state
        self._clock = clock
        self.puts = []

    def put(self, key, value, ttl=None):
        """Record the write, then make it."""
        self.puts.append((self._clock(), key, ttl))
        self._state.put(key, value, ttl=ttl)

    def __getattr__(self, name):
        """Every other operation is the door's own."""
        return getattr(self._state, name)


def test_state_every_write_names_a_ttl_within_the_ceiling(state):
    """A session longer than the state store allows, or with none, is still written within seven days."""
    recording = _RecordingState(state, time.time)
    backend = StateBackend(recording)
    assert backend.create_session('month', ttl_seconds=30 * 24 * 3600)['ok'] is True
    assert backend.create_session('open')['ok'] is True
    assert backend.append_history('month', _turn(1), keep=10)['ok'] is True
    assert backend.append_history('open', _turn(2), keep=10)['ok'] is True
    assert backend.get_history('month', limit=0)['entries'] == [_turn(1)]
    ttls = [ttl for _, _, ttl in recording.puts]
    assert ttls and all(ttl is not None and 0 < ttl <= CONST_STATE_MAX_TTL_SECONDS for ttl in ttls)


def test_state_the_index_outlives_every_session_record(state):
    """A session in use for hours keeps the index alive, without rewriting it on every write."""
    now = [time.time()]
    with patch('nodes.memory_persistent.memory_store.time') as fake_time:
        fake_time.time = lambda: now[0]
        recording = _RecordingState(state, lambda: now[0])
        backend = StateBackend(recording)
        backend.create_session('open')
        for _ in range(10):
            # Half an hour between writes, five hours in all
            now[0] += 1800
            assert backend.append_history('open', _turn(now[0]), keep=10)['ok'] is True

    # No record is written to expire after the index last written before it
    index_until = 0.0
    for at, key, ttl in recording.puts:
        if key == _INDEX_KEY:
            index_until = at + ttl
        else:
            assert at + ttl <= index_until, f'the record written at {at} outlives the index'

    # The index: written at creation, then again only when a record would pass
    # it (here every hour and a half of use), not on each of the ten writes
    assert sum(1 for _, key, _ in recording.puts if key == _INDEX_KEY) == 4


def test_state_keys_are_named_by_the_provider():
    """Every key the state backend writes starts with its provider: the scope's pool is shared by every node."""
    assert _INDEX_KEY == 'memory_persistent.sessions'
    assert _session_key('s1') == 'memory_persistent.session:s1'


# ---------------------------------------------------------------------------
# TTL inheritance — Redis backend (via fake redis client)
# ---------------------------------------------------------------------------


def _make_redis_backend_with_fake() -> RedisBackend:
    """Construct a RedisBackend whose client is a ``FakeRedis`` instance."""
    fake_redis_module = MagicMock()
    fake_redis_module.Redis.return_value = FakeRedis()
    with patch.dict(sys.modules, {'redis': fake_redis_module}):
        backend = RedisBackend(host='fake', port=0)
    return backend


def test_redis_turns_added_after_session_start_inherit_remaining_ttl():
    """A turn added after creation aligns the history's TTL to the session's remaining PTTL, not a fresh or no TTL."""
    backend = _make_redis_backend_with_fake()
    client = backend._client  # type: ignore[attr-defined]

    # Create a session with a 10 second TTL, then let 7 seconds pass
    backend.create_session('sess', ttl_seconds=10.0)
    client._ttl_ms[backend._meta_key('sess')] = 3000

    backend.append_history('sess', _turn(0), keep=10)

    assert client.pttl(backend._history_key('sess')) == 3000


def test_redis_turns_of_a_session_with_no_ttl_have_none():
    """A session with no TTL (PTTL == -1) keeps its turns with no TTL."""
    backend = _make_redis_backend_with_fake()
    client = backend._client  # type: ignore[attr-defined]

    backend.create_session('sess-no-ttl')
    backend.append_history('sess-no-ttl', _turn(0), keep=10)

    assert client.pttl(backend._history_key('sess-no-ttl')) == -1


def test_redis_history_paths_reject_when_session_meta_expired():
    """With the meta key evicted, neither a read nor an append reaches the session, and no orphan list is made."""
    backend = _make_redis_backend_with_fake()
    client = backend._client  # type: ignore[attr-defined]

    operations = {
        'stale-read': lambda sid: backend.get_history(sid),
        'stale-append': lambda sid: backend.append_history(sid, _turn(0), keep=10),
    }
    for session_id, operation in operations.items():
        backend.create_session(session_id, ttl_seconds=10.0)
        client.delete(backend._meta_key(session_id))
        result = operation(session_id)
        assert result['ok'] is False
        assert 'expired' in result.get('error', '')
        assert client.exists(backend._history_key(session_id)) == 0


# ---------------------------------------------------------------------------
# Redis cleanup — explicit close() on teardown
# ---------------------------------------------------------------------------


def test_redis_backend_close_calls_client_close():
    """Explicit close() must call underlying client.close(), not rely on GC."""
    backend = _make_redis_backend_with_fake()
    client = backend._client  # type: ignore[attr-defined]
    assert client.close_called is False
    backend.close()
    assert client.close_called is True, 'RedisBackend.close() must explicitly release the connection.'


def test_redis_backend_close_logs_errors():
    """close() should not propagate errors, but it should report them through rocketlib."""
    backend = _make_redis_backend_with_fake()
    backend._client.close = MagicMock(side_effect=RuntimeError('boom'))  # type: ignore[attr-defined]
    with patch('nodes.memory_persistent.memory_store.warning') as warned:
        backend.close()
    assert 'RedisBackend.close failed: boom' in warned.call_args.args[0]


def test_store_facade_exposes_backend_close(state):
    """The facade must expose close path so node teardown can release."""
    store = PersistentMemoryStore(StateBackend(state))
    # No-op for in-memory, but must be callable without error
    store.backend.close()


# NOTE: IGlobal lifecycle tests live in test_node.py — that file owns the
# IGlobal/IInstance surface. This module is scoped to the storage layer
# (memory_store.py), which has no rocketlib/ai dependencies.
