# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Tests for the persistent memory pipeline node.

Covers session CRUD, session isolation, backend dispatch, history retrieval,
TTL enforcement, thread safety, the store's bounds and the IGlobal lifecycle.
What the node does on its lanes is in test_conversation.py.
"""

from __future__ import annotations

import contextlib
import math
import sys
import contextvars
import threading
import time
import types
from unittest.mock import MagicMock, patch

import pytest

from nodes.memory_persistent.IGlobal import IGlobal
from nodes.memory_persistent.IInstance import REDIS_NAMESPACE_PATH, IInstance
from nodes.memory_persistent.memory_store import (
    MAX_STATE_SESSIONS,
    StateBackend,
    PersistentMemoryStore,
    RedisBackend,
    _session_key,
    _validate_session_id,
)

from test.mocks.redis_fake import FakeRedis

from ..framework.controls import control_config
from ..framework.replicas import Owner, ReplicaServer


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def backend(state) -> StateBackend:
    """Fresh in-memory backend for each test."""
    return StateBackend(state)


@pytest.fixture
def store(state) -> PersistentMemoryStore:
    """Fresh PersistentMemoryStore with in-memory backend."""
    return PersistentMemoryStore(StateBackend(state))


def _turn(n) -> dict:
    """One turn of a conversation."""
    return {'role': 'user', 'content': f'turn {n}'}


# =============================================================================
# 1. Validation Tests
# =============================================================================


class TestValidation:
    """Tests for session_id and key validation."""

    def test_valid_session_id(self):
        _validate_session_id('my-session_123')

    def test_session_id_rejects_empty(self):
        with pytest.raises(ValueError, match='Invalid session_id'):
            _validate_session_id('')

    def test_session_id_rejects_path_traversal(self):
        with pytest.raises(ValueError, match='Invalid session_id'):
            _validate_session_id('../etc/passwd')

    def test_session_id_rejects_colons(self):
        with pytest.raises(ValueError, match='Invalid session_id'):
            _validate_session_id('session:inject')

    def test_session_id_rejects_spaces(self):
        with pytest.raises(ValueError, match='Invalid session_id'):
            _validate_session_id('has space')

    def test_session_id_rejects_too_long(self):
        with pytest.raises(ValueError, match='Invalid session_id'):
            _validate_session_id('a' * 129)

    def test_session_id_max_length_ok(self):
        _validate_session_id('a' * 128)


# =============================================================================
# 2. Session CRUD Tests
# =============================================================================


class TestSessionCRUD:
    """Tests for session create, resume, list, and delete."""

    def test_create_session(self, backend: StateBackend):
        result = backend.create_session('sess-1')
        assert result['ok'] is True
        assert result['session_id'] == 'sess-1'

    def test_create_duplicate_session(self, backend: StateBackend):
        backend.create_session('sess-1')
        result = backend.create_session('sess-1')
        assert result['ok'] is False
        assert 'already exists' in result['error']

    def test_resume_existing_session(self, backend: StateBackend):
        backend.create_session('sess-1')
        result = backend.resume_session('sess-1')
        assert result == {'ok': True, 'session_id': 'sess-1'}

    def test_resume_nonexistent_session(self, backend: StateBackend):
        result = backend.resume_session('no-such-session')
        assert result['ok'] is False
        assert 'not found' in result['error']

    def test_list_sessions_empty(self, backend: StateBackend):
        assert backend.list_sessions() == []

    def test_list_sessions_multiple(self, backend: StateBackend):
        backend.create_session('b-sess')
        backend.create_session('a-sess')
        assert backend.list_sessions() == ['a-sess', 'b-sess']

    def test_delete_session(self, backend: StateBackend):
        backend.create_session('sess-1')
        backend.append_history('sess-1', _turn(0), keep=10)
        result = backend.delete_session('sess-1')
        assert result == {'ok': True, 'session_id': 'sess-1'}
        # The session and its turns are gone
        assert backend.resume_session('sess-1')['ok'] is False
        assert backend.get_history('sess-1')['ok'] is False

    def test_delete_nonexistent_session(self, backend: StateBackend):
        result = backend.delete_session('ghost')
        assert result['ok'] is False


# =============================================================================
# 3. Session Isolation Tests
# =============================================================================


class TestSessionIsolation:
    """Verify that sessions cannot see each other's turns."""

    def test_session_a_cannot_see_session_b(self, backend: StateBackend):
        backend.create_session('a')
        backend.create_session('b')
        backend.append_history('a', _turn('alpha'), keep=10)
        backend.append_history('b', _turn('beta'), keep=10)

        assert backend.get_history('a')['entries'] == [_turn('alpha')]
        assert backend.get_history('b')['entries'] == [_turn('beta')]

    def test_trimming_one_session_leaves_other(self, backend: StateBackend):
        backend.create_session('a')
        backend.create_session('b')
        for n in range(3):
            backend.append_history('a', _turn(n), keep=1)
            backend.append_history('b', _turn(n), keep=10)
        assert backend.get_history('a')['entries'] == [_turn(2)]
        assert backend.get_history('b')['entries'] == [_turn(0), _turn(1), _turn(2)]

    def test_deleting_one_session_leaves_other(self, backend: StateBackend):
        backend.create_session('a')
        backend.create_session('b')
        backend.append_history('b', _turn(0), keep=10)
        backend.delete_session('a')
        assert backend.resume_session('b')['ok'] is True
        assert backend.get_history('b')['entries'] == [_turn(0)]


# =============================================================================
# 4. Redis Backend Tests (mocked)
# =============================================================================


class TestRedisBackendMocked:
    """Test Redis backend with a mocked redis.Redis client."""

    @pytest.fixture(autouse=True)
    def _mock_redis(self, monkeypatch):
        """Inject a mock redis module for each test, restored automatically by monkeypatch."""
        self._mock_client = MagicMock()
        mock_redis_module = MagicMock()
        mock_redis_module.Redis.return_value = self._mock_client
        monkeypatch.setitem(sys.modules, 'redis', mock_redis_module)

    def _make_backend(self) -> RedisBackend:
        backend = RedisBackend(host='localhost', port=6379)
        backend._client = self._mock_client
        return backend

    def test_create_session_calls_redis(self):
        backend = self._make_backend()
        backend._client.sismember.return_value = False
        pipe_mock = MagicMock()
        backend._client.pipeline.return_value = pipe_mock

        result = backend.create_session('test-session')
        assert result['ok'] is True
        backend._client.pipeline.assert_called()
        pipe_mock.execute.assert_called()

    def test_create_duplicate_session_redis(self):
        backend = self._make_backend()
        backend._client.sismember.return_value = True

        result = backend.create_session('dup-session')
        assert result['ok'] is False
        assert 'already exists' in result['error']

    def test_resume_session_redis(self):
        backend = self._make_backend()
        backend._client.sismember.return_value = True
        backend._client.exists.return_value = True

        result = backend.resume_session('my-sess')
        assert result == {'ok': True, 'session_id': 'my-sess'}

    def test_resume_expired_session_redis(self):
        backend = self._make_backend()
        backend._client.sismember.return_value = True
        backend._client.exists.return_value = False  # meta key expired

        result = backend.resume_session('expired-sess')
        assert result['ok'] is False
        assert 'expired' in result['error']

    def test_list_sessions_redis(self):
        backend = self._make_backend()
        backend._client.smembers.return_value = {'sess-a', 'sess-b'}
        backend._client.exists.return_value = True

        sessions = backend.list_sessions()
        assert 'sess-a' in sessions
        assert 'sess-b' in sessions

    def test_delete_session_redis(self):
        backend = self._make_backend()
        backend._client.sismember.return_value = True
        backend._client.smembers.return_value = {'k1', 'k2'}
        pipe_mock = MagicMock()
        backend._client.pipeline.return_value = pipe_mock

        result = backend.delete_session('sess')
        assert result['ok'] is True
        pipe_mock.execute.assert_called()

    def test_close_redis_calls_client_close(self):
        backend = self._make_backend()
        backend.close()
        backend._client.close.assert_called_once()


# =============================================================================
# 5. History Retrieval Tests
# =============================================================================


class TestHistoryRetrieval:
    """Tests for get_history with limits."""

    def test_history_limit(self, backend: StateBackend):
        backend.create_session('s1')
        for i in range(20):
            backend.append_history('s1', _turn(i), keep=100)
        history = backend.get_history('s1', limit=5)
        assert len(history['entries']) == 5

    def test_history_returns_most_recent(self, backend: StateBackend):
        backend.create_session('s1')
        for i in range(10):
            backend.append_history('s1', _turn(i), keep=100)
        history = backend.get_history('s1', limit=3)
        # The newest three, oldest first
        assert history['entries'] == [_turn(7), _turn(8), _turn(9)]

    def test_history_nonexistent_session(self, backend: StateBackend):
        result = backend.get_history('nope')
        assert result['ok'] is False


# =============================================================================
# 6. TTL Enforcement Tests
# =============================================================================


class TestTTLEnforcement:
    """Tests for session TTL expiry."""

    def test_expired_session_is_inaccessible(self, backend: StateBackend):
        now = [time.time()]
        with patch('nodes.memory_persistent.memory_store.time') as fake_time:
            fake_time.time = lambda: now[0]
            backend.create_session('s1', ttl_seconds=1)
            backend.append_history('s1', _turn(0), keep=10)
            # Fast-forward past the session's expiry
            now[0] += 2
            result = backend.resume_session('s1')
            history = backend.get_history('s1')
        assert result['ok'] is False
        assert 'expired' in result['error']
        assert history['ok'] is False

    def test_expired_session_pruned_from_list(self, backend: StateBackend):
        now = [time.time()]
        with patch('nodes.memory_persistent.memory_store.time') as fake_time:
            fake_time.time = lambda: now[0]
            backend.create_session('keep', ttl_seconds=None)
            backend.create_session('expire', ttl_seconds=1)
            now[0] += 2
            sessions = backend.list_sessions()
        assert 'expire' not in sessions
        assert 'keep' in sessions

    def test_non_expiring_session_persists(self, backend: StateBackend):
        backend.create_session('forever')
        backend.append_history('forever', _turn(0), keep=10)
        assert backend.resume_session('forever')['ok'] is True
        assert backend.get_history('forever')['entries'] == [_turn(0)]

    def test_ttl_from_store_config_preserves_fractional_seconds(self, state):
        now = [1000.0]
        with patch('nodes.memory_persistent.memory_store.time') as fake_time:
            fake_time.time = lambda: now[0]
            store = PersistentMemoryStore(StateBackend(state), session_ttl_hours=0.0001)  # ~0.36 seconds
            assert math.isclose(store._ttl_seconds, 0.36)
            store.create_session('s1')
            store.append_history('s1', _turn(0), keep=10)
            # Should be accessible immediately
            assert store.resume_session('s1')['ok'] is True
            now[0] += 0.45
            result = store.resume_session('s1')
            assert result['ok'] is False
            assert 'expired' in result['error']


# =============================================================================
# 7. Thread Safety Tests
# =============================================================================


class TestThreadSafety:
    """Tests that concurrent operations don't corrupt state."""

    def test_concurrent_session_creation(self, backend: StateBackend):
        results = []
        lock = threading.Lock()

        def create(name: str):
            r = backend.create_session(name)
            with lock:
                results.append(r)

        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(create, f'sess-{i}')) for i in range(20)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        ok_count = sum(1 for r in results if r['ok'])
        assert ok_count == MAX_STATE_SESSIONS
        refused = [r for r in results if not r['ok']]
        assert all('Maximum sessions' in r['error'] for r in refused)
        assert sorted(backend.list_sessions()) == sorted(r['session_id'] for r in results if r['ok'])


# =============================================================================
# 8. PersistentMemoryStore Facade Tests
# =============================================================================


class TestPersistentMemoryStoreFacade:
    """Tests for the PersistentMemoryStore facade layer."""

    def test_store_wraps_the_state_backend(self, store: PersistentMemoryStore):
        assert isinstance(store.backend, StateBackend)

    def test_store_session_lifecycle(self, store: PersistentMemoryStore):
        assert store.open_session('s1')['ok'] is True
        assert store.append_history('s1', _turn(0), keep=10)['ok'] is True
        assert store.open_session('s1')['ok'] is True
        assert store.get_history('s1')['entries'] == [_turn(0)]
        store.delete_session('s1')
        assert store.resume_session('s1')['ok'] is False

    def test_store_list_sessions(self, store: PersistentMemoryStore):
        store.create_session('a')
        store.create_session('b')
        assert store.list_sessions() == ['a', 'b']

    def test_store_get_history(self, store: PersistentMemoryStore):
        store.create_session('s1')
        for n in range(3):
            store.append_history('s1', _turn(n), keep=10)
        history = store.get_history('s1', limit=2)
        assert history['ok'] is True
        assert history['entries'] == [_turn(1), _turn(2)]

    def test_close_inmemory_is_noop(self, store: PersistentMemoryStore):
        """StateBackend.close() should be a safe no-op."""
        store.backend.close()
        # Store should still function after close (no-op for in-memory)
        store.create_session('after-close')
        assert store.resume_session('after-close')['ok'] is True


# =============================================================================
# 9. State Backend Bounds Tests
# =============================================================================


class TestStateBounds:
    """The state backend keeps to its share of the scope's 64-key pool: fifteen sessions and the index."""

    def test_max_sessions_enforced(self, state):
        backend = StateBackend(state)
        # Create up to the limit
        for i in range(MAX_STATE_SESSIONS):
            result = backend.create_session(f's{i}')
            assert result['ok'] is True, f'Failed at session {i}: {result}'
        # One more should fail
        result = backend.create_session('overflow')
        assert result['ok'] is False
        assert 'Maximum sessions' in result['error']

    def test_a_deleted_session_frees_its_place(self, state):
        backend = StateBackend(state)
        for i in range(MAX_STATE_SESSIONS):
            backend.create_session(f's{i}')
        assert backend.delete_session('s0')['ok'] is True
        assert backend.create_session('again')['ok'] is True

    def test_a_session_whose_record_expired_is_not_listed(self, state):
        # A session with no ttl is indexed with no expiry, and its record lives
        # a little less than the index: once the record's ttl runs out (the
        # state store drops it), the session is gone everywhere, the listing included
        backend = StateBackend(state)
        backend.create_session('kept')
        backend.create_session('lapsed')
        state.delete(_session_key('lapsed'))
        assert backend.resume_session('lapsed')['ok'] is False
        assert backend.list_sessions() == ['kept']


# =============================================================================
# 9b. Redis: one namespace per owner (plan 12 B)
# =============================================================================


class TestRedisNamespace:
    """One pool, one view per owner namespace: a namespace's keys never meet another's."""

    @staticmethod
    def _pool() -> RedisBackend:
        """One control's pool over a fake Redis client."""
        fake_redis_module = MagicMock()
        fake_redis_module.Redis.return_value = FakeRedis()
        with patch.dict(sys.modules, {'redis': fake_redis_module}):
            return RedisBackend(host='fake', port=0)

    def test_a_view_shares_the_pool_and_keys_inside_its_namespace(self):
        pool = self._pool()
        view = pool.for_namespace('ns:1@x')
        assert view._client is pool._client and view._lock is pool._lock
        view.create_session('s1')
        view.append_history('s1', _turn(0), keep=10)
        assert view._meta_key('s1') == 'rr:memory:@ns%3A1%40x:s1:__meta__'
        assert view.list_sessions() == ['s1']

        # Another namespace on the same pool sees none of it
        other = pool.for_namespace('ns-2')
        assert other.list_sessions() == []
        assert other.resume_session('s1')['ok'] is False
        assert other.create_session('s1')['ok'] is True
        assert other.get_history('s1')['entries'] == []
        assert view.get_history('s1')['entries'] == [_turn(0)]

    def test_a_view_needs_a_namespace(self):
        with pytest.raises(ValueError, match='namespace is required'):
            self._pool().for_namespace('')

    @staticmethod
    def _bound(owner: Owner, binding: str) -> IInstance:
        """An instance with its binding's caller bound, as the engine binds it: its files door names that binding."""
        # The engine's one write of the server-set caller context
        instance = IInstance()
        instance._caller = {
            'controlId': owner.control_id,
            'userId': owner.userId,
            'teamId': owner.teamId,
            'orgId': owner.orgId,
            'address': owner.address,
            'rung': owner.rung,
            'params': {},
            'env': {},
            'traceLevel': 'none',
            'correlationId': binding,
        }
        return instance

    def test_a_call_that_found_no_namespace_uses_the_one_another_pipeline_created(self, monkeypatch):
        """Racing first calls of two pipelines: the store creates one namespace, and the later call uses it."""
        # 1. The real server side (node-door handlers over a file store of their own): one caller's
        #    two bindings, through two pipelines' controls, both reaching the caller's own scope
        first_pipe = Owner(orgId='org-a', userId='alice', address='acme.chat.webhook')
        second_pipe = Owner(orgId='org-a', userId='alice', address='acme.support.webhook')
        with ReplicaServer() as server:
            engine = server.engine()
            with server.binding(first_pipe, engine=engine) as one, server.binding(second_pipe, engine=engine) as two:
                # 2. The first pipeline's call creates the caller's namespace
                created = self._bound(first_pipe, one)._redis_namespace()

                # 3. The second's stat ran before that create landed and saw no file: the store refuses
                #    its create, and it uses the namespace created
                second = self._bound(second_pipe, two)
                monkeypatch.setattr(second.files, 'stat', lambda path: {'exists': False})
                assert second._redis_namespace() == created
                assert second.files.get_json(REDIS_NAMESPACE_PATH) == {'namespace': created}

            # 4. The file is the provider's own, inside the caller's .node-storage
            assert (server.node_storage('user', 'alice') / REDIS_NAMESPACE_PATH).is_file()


# =============================================================================
# 10. IGlobal Lifecycle Tests
# =============================================================================


class TestIGlobalLifecycle:
    """Tests for IGlobal initialization and teardown."""

    def test_the_state_branch_holds_nothing_on_the_control(self):
        """The default backend keeps its sessions in each binding's state: the IGlobal builds nothing."""
        iglobal = IGlobal()
        iglobal._config_restricted = control_config('memory_persistent')
        iglobal.beginGlobal()
        assert iglobal.redis is None
        iglobal.endGlobal()
        assert iglobal.redis is None

    def test_the_redis_branch_connects_once_per_control(self, monkeypatch):
        """The redis branch builds the pool from the control's host, port and password."""
        monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *_: None))
        built = []
        monkeypatch.setattr(
            'nodes.memory_persistent.IGlobal.RedisBackend', lambda **kwargs: built.append(kwargs) or MagicMock()
        )
        iglobal = IGlobal()
        iglobal._config_restricted = control_config(
            'memory_persistent', {'backend': 'redis', 'redis': {'redis_host': 'cache', 'redis_port': 6380}}
        )
        iglobal.beginGlobal()
        assert built == [{'host': 'cache', 'port': 6380, 'password': None}]
        redis = iglobal.redis
        iglobal.endGlobal()
        redis.close.assert_called_once()
        assert iglobal.redis is None


# =============================================================================
# 11. IGlobal Resource Cleanup
# =============================================================================


class TestIGlobalResourceCleanup:
    """endGlobal must release the backend even on exception (try/finally)."""

    def test_endglobal_clears_state_even_if_close_raises(self):
        """The try/finally contract: store and config are nulled even when
        backend.close() raises (e.g. transient Redis disconnect).
        """
        g = IGlobal.__new__(IGlobal)
        mock_backend = MagicMock()
        mock_backend.close.side_effect = RuntimeError('disconnect failed')
        g.redis = mock_backend

        with contextlib.suppress(RuntimeError):
            g.endGlobal()

        assert g.redis is None, 'endGlobal must null the pool in finally block'
        mock_backend.close.assert_called_once()
