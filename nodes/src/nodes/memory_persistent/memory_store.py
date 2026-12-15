# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Persistent cross-session conversation store with pluggable backends.

A session is one conversation: its history, a list of turns
(``{'role', 'content'}``, oldest first). Two backends: the binding's
``self.state`` (the default: small JSON values the server keeps in the
caller's scope, so any replica serves the next call) and a Redis the control
points at, inside the caller's own namespace. The facade carries one call's
session time to live. Every operation returns copies, never live values.
"""

from __future__ import annotations

import copy
import json
import math
import re
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from ai.constants import CONST_STATE_MAX_TTL_SECONDS, CONST_STATE_MAX_VALUE_BYTES
from rocketlib import warning


# ---------------------------------------------------------------------------
# Session ID validation
# ---------------------------------------------------------------------------

_SESSION_ID_RE = re.compile(r'^[a-zA-Z0-9_\-]{1,128}$')


def _validate_session_id(session_id: str) -> None:
    """Validate session_id to prevent path traversal or injection in Redis keys."""
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        raise ValueError(
            f'Invalid session_id: {session_id!r}. Must be 1-128 alphanumeric characters, hyphens, or underscores.'
        )


# ---------------------------------------------------------------------------
# Backend interface
# ---------------------------------------------------------------------------


class MemoryBackend(ABC):
    """Abstract backend for persistent memory storage."""

    @abstractmethod
    def create_session(self, session_id: str, ttl_seconds: Optional[float] = None) -> Dict[str, Any]:
        """Create a new session. Returns metadata about the session."""

    @abstractmethod
    def resume_session(self, session_id: str) -> Dict[str, Any]:
        """Resume an existing session. Raises if not found."""

    @abstractmethod
    def list_sessions(self) -> List[str]:
        """Return all active session IDs."""

    @abstractmethod
    def delete_session(self, session_id: str) -> Dict[str, Any]:
        """Delete a session and all its data."""

    @abstractmethod
    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        """Return a session's newest ``limit`` turns (all of them for 0), oldest first, as ``{'ok', 'entries'}``."""

    @abstractmethod
    def append_history(self, session_id: str, entry: Dict[str, str], keep: int) -> Dict[str, Any]:
        """
        Add one turn to a session's history, keeping its newest ``keep`` turns.

        A backend that caps a session's size keeps the newest of those that fit
        and refuses (``ValueError``) a turn that cannot fit alone.
        """

    @abstractmethod
    def close(self) -> None:
        """Release any resources held by the backend. No-op by default."""


# ---------------------------------------------------------------------------
# State backend (the binding's self.state)
# ---------------------------------------------------------------------------

#: The most sessions the state backend keeps in one scope. One scope holds at
#: most 64 state keys, shared by every node of every pipeline that reaches it,
#: and this node takes a quarter of them at most: one per session and the index.
MAX_STATE_SESSIONS = 15

#: The state key of the session index: ``{session_id: expires_at or None}``.
_INDEX_KEY = 'memory_persistent.sessions'

#: Seconds the index lives after its last write: the state store's ceiling.
_INDEX_TTL = float(CONST_STATE_MAX_TTL_SECONDS)

#: How much sooner than the index a session record may expire at the latest.
#: A record outliving the index would be a session nobody counts, so a record
#: lives at most ``_INDEX_TTL - _INDEX_MARGIN`` after its last write, and a
#: write that would carry it past the index rewrites the index first: at most
#: once per margin per session in use.
_INDEX_MARGIN = 3600.0

#: Seconds a session record lives after its last write at most.
_RECORD_MAX_TTL = _INDEX_TTL - _INDEX_MARGIN


def _json_bytes(value: Any) -> int:
    """The size of ``value`` as the state store measures it against its cap: compact JSON, in bytes."""
    return len(json.dumps(value, separators=(',', ':')).encode('utf-8'))


def _fit_in_one_value(record: Dict[str, Any]) -> None:
    """
    Drop a session record's oldest turns until it fits in one state value (``CONST_STATE_MAX_VALUE_BYTES``).

    Raises:
        ValueError: The newest turn alone does not fit; the caller writes nothing, so the session keeps its turns.
    """
    history = record['history']
    size = _json_bytes(record)
    # Dropping the first of two or more turns takes its JSON and the comma after it out of the record
    while size > CONST_STATE_MAX_VALUE_BYTES and len(history) > 1:
        size -= _json_bytes(history.pop(0)) + 1
    if size > CONST_STATE_MAX_VALUE_BYTES:
        raise ValueError(
            f"a turn of {_json_bytes(history[-1])} bytes, with the session's own fields, does not fit in one session "
            f'of the memory backend, '
            f'which holds at most {CONST_STATE_MAX_VALUE_BYTES} bytes as JSON; use the Redis backend for longer turns'
        )


def _session_key(session_id: str) -> str:
    """The state key of one session's record (its data, history and expiry), named by the provider."""
    return f'memory_persistent.session:{session_id}'


class StateBackend(MemoryBackend):
    """
    Sessions in ``self.state``: one record per session plus one index, in the scope the binding resolves to.

    The server keys every value by the scope it resolves (by default the
    caller's own) and the key as the node names it, so another caller's
    sessions are out of reach by construction. Every memory node of every
    pipeline reaching the scope shares the one index and its sessions: a
    session id names one conversation of the caller wherever it is used.
    A record is ``{'history': [turn, ...], 'created_at', 'ttl_seconds',
    'expires_at', 'index_until'}``. Every value is written with
    an explicit time to live within the state store's seven-day ceiling: a
    record with the session's remaining time (a session with none, or more
    than the ceiling allows, lives a little under seven days after its last
    write), the index with the ceiling. ``index_until`` is the earliest the
    index can expire as this record last saw it; a record is never written to
    outlive it, so every live record is listed and counted. Values are JSON.
    """

    def __init__(self, state: Any) -> None:
        """
        Bind the backend to one binding's state door.

        Args:
            state: The instance's ``self.state`` (``get``/``put``/``delete``/``lock``).
        """
        self._state = state

    # -- records ------------------------------------------------------------

    def _index(self) -> Dict[str, Optional[float]]:
        """The session index with every expired entry left out."""
        now = time.time()
        index = self._state.get(_INDEX_KEY) or {}
        return {sid: expires for sid, expires in index.items() if not expires or expires > now}

    def _record(self, session_id: str) -> Optional[Dict[str, Any]]:
        """A live session's record, or None when it is absent or past its expiry."""
        record = self._state.get(_session_key(session_id))
        if record is None:
            return None
        expires = record.get('expires_at')
        if expires and time.time() > expires:
            return None
        return record

    def _put_index(self, index: Dict[str, Optional[float]]) -> float:
        """
        Write the index with the longest time to live; the caller holds the index lock.

        Returns:
            The earliest the written index expires.
        """
        until = time.time() + _INDEX_TTL
        self._state.put(_INDEX_KEY, index, ttl=_INDEX_TTL)
        return until

    def _save(self, session_id: str, record: Dict[str, Any]) -> None:
        """
        Write a record with the session's remaining time to live, never past the index.

        The caller holds the session's lock, never the index's: a write that
        would carry the record past ``index_until`` rewrites the index first,
        under the index lock, listing the session again.

        Raises:
            ValueError: The record's newest turn alone is larger than one state value; nothing is written.
        """
        # 1. The record's time to live: the session's remaining time, within the ceiling
        now = time.time()
        expires = record.get('expires_at')
        ttl = min(_RECORD_MAX_TTL, max(1.0, expires - now)) if expires else _RECORD_MAX_TTL

        # 2. Keep the index alive at least as long as the record
        if now + ttl > record.get('index_until', 0):
            with self._state.lock(_INDEX_KEY):
                index = self._state.get(_INDEX_KEY) or {}
                index.setdefault(session_id, expires)
                record['index_until'] = self._put_index(index)

        # 3. The record is one state value: past the store's cap its oldest turns go first
        _fit_in_one_value(record)
        self._state.put(_session_key(session_id), record, ttl=ttl)

    def _missing(self, session_id: str) -> Dict[str, Any]:
        """The answer for a session that is not there."""
        return {'ok': False, 'error': f'Session {session_id!r} not found'}

    def _update(self, session_id: str, change) -> Dict[str, Any]:
        """
        Read-modify-write one live session under its lock.

        Args:
            session_id: The session.
            change: ``(record) -> result``; mutates the record, which is then saved.

        Returns:
            The change's result, or the not-found answer.
        """
        with self._state.lock(_session_key(session_id)):
            record = self._record(session_id)
            if record is None:
                return self._missing(session_id)
            result = change(record)
            self._save(session_id, record)
            return result

    # -- sessions -----------------------------------------------------------

    def create_session(self, session_id: str, ttl_seconds: Optional[float] = None) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._state.lock(_INDEX_KEY):
            # Entries whose record is gone (its time to live ran out) free their place
            index = {sid: expires for sid, expires in self._index().items() if self._record(sid) is not None}
            if session_id in index:
                return {'ok': False, 'error': f'Session {session_id!r} already exists'}
            if len(index) >= MAX_STATE_SESSIONS:
                return {'ok': False, 'error': f'Maximum sessions ({MAX_STATE_SESSIONS}) reached'}
            now = time.time()
            expires = (now + ttl_seconds) if ttl_seconds else None
            # The index first: a record is never live unlisted (a listed
            # session whose record never landed is pruned above), and the
            # record then needs no rewrite of the index this block holds
            index[session_id] = expires
            index_until = self._put_index(index)
            self._save(
                session_id,
                {
                    'history': [],
                    'created_at': now,
                    'ttl_seconds': ttl_seconds,
                    'expires_at': expires,
                    'index_until': index_until,
                },
            )
            return {'ok': True, 'session_id': session_id}

    def resume_session(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        record = self._record(session_id)
        if record is not None:
            return {'ok': True, 'session_id': session_id}
        listed = self._state.get(_INDEX_KEY) or {}
        if session_id in listed:
            return {'ok': False, 'error': f'Session {session_id!r} has expired'}
        return self._missing(session_id)

    def list_sessions(self) -> List[str]:
        # A session with no expiry is listed with None and its record lives a
        # little less than the index: a listed id whose record is gone is no
        # session, as create_session and resume_session already treat it
        return sorted(sid for sid in self._index() if self._record(sid) is not None)

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        # The session's lock first, then the index's (the order every write
        # takes them in), so a write in flight cannot save the record again
        with self._state.lock(_session_key(session_id)), self._state.lock(_INDEX_KEY):
            record = self._record(session_id)
            index = self._state.get(_INDEX_KEY) or {}
            if record is None and session_id not in index:
                return self._missing(session_id)
            self._state.delete(_session_key(session_id))
            index.pop(session_id, None)
            self._put_index(index)
            return {'ok': True, 'session_id': session_id}

    # -- history --------------------------------------------------------------

    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        _validate_session_id(session_id)
        record = self._record(session_id)
        if record is None:
            return self._missing(session_id)
        history = record['history']
        entries = history[-limit:] if limit > 0 else history
        return {'ok': True, 'session_id': session_id, 'entries': entries}

    def append_history(self, session_id: str, entry: Dict[str, str], keep: int) -> Dict[str, Any]:
        _validate_session_id(session_id)

        def change(record):
            history = record['history']
            history.append(dict(entry))
            del history[:-keep]
            return {'ok': True, 'session_id': session_id}

        return self._update(session_id, change)

    def close(self) -> None:
        """Nothing to release: the state door belongs to the binding."""


# ---------------------------------------------------------------------------
# Redis backend
# ---------------------------------------------------------------------------

#: The prefix of every key the Redis backend writes.
_REDIS_PREFIX = 'rr:memory'


class RedisBackend(MemoryBackend):
    """Redis-backed persistent memory store.

    The control holds one connection pool; each call reaches it through
    ``for_namespace``, a view whose every key lies in the caller's namespace,
    so two callers whose calls reach one Redis and name one session id never
    read or overwrite each other's session (plan 12 B). The namespace is an
    opaque id the instance keeps in the caller's ``.node-storage``, never a
    caller identity.

    Key layout, ``{ns}`` being ``rr:memory:@{namespace}`` for a namespace's
    view (the namespace percent-escaped) and ``rr:memory`` for the pool itself
    (a session id never starts with ``@``, so the two never meet):
        {ns}:{session_id}:__history__  — list of the session's turns (JSON-serialized)
        {ns}:{session_id}:__meta__     — hash with session metadata
        {ns}:__sessions__              — set of the namespace's session IDs
    """

    def __init__(
        self, host: str = 'localhost', port: int = 6379, password: Optional[str] = None, **kwargs: Any
    ) -> None:
        """Connect to Redis with the given host, port, and optional password."""
        import redis as redis_lib

        self._client = redis_lib.Redis(
            host=host,
            port=port,
            password=password,
            decode_responses=True,
            **kwargs,
        )
        self._lock = threading.Lock()
        self._prefix = _REDIS_PREFIX

    def for_namespace(self, namespace: str) -> RedisBackend:
        """
        This pool's view of one caller's sessions.

        Args:
            namespace: The caller's namespace id (non-empty).

        Returns:
            A backend sharing this connection pool and its lock whose every key
            lies in the namespace. It is never closed: the pool is the control's.

        Raises:
            ValueError: ``namespace`` is empty.
        """
        # A view without a namespace would reach every caller's sessions
        if not namespace:
            raise ValueError('memory_persistent: a Redis namespace is required')

        # The pool shared, every key under the namespace (escaped, so it cannot spell another's)
        view = copy.copy(self)
        view._prefix = f'{_REDIS_PREFIX}:@{quote(namespace, safe="")}'
        return view

    @property
    def _sessions_key(self) -> str:
        return f'{self._prefix}:__sessions__'

    def _history_key(self, session_id: str) -> str:
        return f'{self._prefix}:{session_id}:__history__'

    def _meta_key(self, session_id: str) -> str:
        return f'{self._prefix}:{session_id}:__meta__'

    def _require_live_session(self, session_id: str) -> tuple[Optional[Dict[str, Any]], Optional[int]]:
        """Return an error and TTL for a missing or expired session."""
        if not self._client.sismember(self._sessions_key, session_id):
            return {'ok': False, 'error': f'Session {session_id!r} not found'}, None
        remaining_ms = self._client.pttl(self._meta_key(session_id))
        if remaining_ms == -2:
            self._client.srem(self._sessions_key, session_id)
            return {'ok': False, 'error': f'Session {session_id!r} has expired'}, None
        return None, remaining_ms

    def _set_ttl(self, session_id: str, ttl_seconds: Optional[float]) -> None:
        """Apply TTL to all keys belonging to a session."""
        if ttl_seconds is None or ttl_seconds <= 0:
            return
        ttl_ms = max(1, math.ceil(ttl_seconds * 1000))
        for k in (self._history_key(session_id), self._meta_key(session_id)):
            self._client.pexpire(k, ttl_ms)

    def _get_ttl_seconds(self, session_id: str) -> Optional[float]:
        """Retrieve the TTL for a session from metadata."""
        raw = self._client.hget(self._meta_key(session_id), 'ttl_seconds')
        if raw and raw != 'None':
            return float(raw)
        return None

    def create_session(self, session_id: str, ttl_seconds: Optional[float] = None) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            if self._client.sismember(self._sessions_key, session_id):
                remaining_ms = self._client.pttl(self._meta_key(session_id))
                if remaining_ms == -2:
                    self._client.srem(self._sessions_key, session_id)
                else:
                    return {'ok': False, 'error': f'Session {session_id!r} already exists'}
            now = time.time()
            pipe = self._client.pipeline()
            pipe.sadd(self._sessions_key, session_id)
            pipe.hset(
                self._meta_key(session_id),
                mapping={
                    'created_at': str(now),
                    'ttl_seconds': str(ttl_seconds) if ttl_seconds else 'None',
                },
            )
            pipe.execute()
            if ttl_seconds:
                self._set_ttl(session_id, ttl_seconds)
            return {'ok': True, 'session_id': session_id}

    def resume_session(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            if not self._client.sismember(self._sessions_key, session_id):
                return {'ok': False, 'error': f'Session {session_id!r} not found'}
            # Check if meta key still exists (TTL may have expired it)
            if not self._client.exists(self._meta_key(session_id)):
                # Clean up stale session reference
                self._client.srem(self._sessions_key, session_id)
                return {'ok': False, 'error': f'Session {session_id!r} has expired'}
            return {'ok': True, 'session_id': session_id}

    def list_sessions(self) -> List[str]:
        with self._lock:
            members = self._client.smembers(self._sessions_key)
            # Prune sessions whose metadata has expired. Use list
            # comprehensions (bulk growth) instead of per-iteration appends.
            liveness = [(sid, bool(self._client.exists(self._meta_key(sid)))) for sid in members]
            active = [sid for sid, alive in liveness if alive]
            stale = [sid for sid, alive in liveness if not alive]
            if stale:
                self._client.srem(self._sessions_key, *stale)
            return sorted(active)

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            if not self._client.sismember(self._sessions_key, session_id):
                return {'ok': False, 'error': f'Session {session_id!r} not found'}
            pipe = self._client.pipeline()
            pipe.delete(self._history_key(session_id), self._meta_key(session_id))
            pipe.srem(self._sessions_key, session_id)
            pipe.execute()
            return {'ok': True, 'session_id': session_id}

    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            err, _ = self._require_live_session(session_id)
            if err is not None:
                return err
            # Get the last N entries
            raw_entries = (
                self._client.lrange(self._history_key(session_id), -limit, -1)
                if limit > 0
                else self._client.lrange(self._history_key(session_id), 0, -1)
            )
            entries = [json.loads(e) for e in raw_entries]
            return {'ok': True, 'session_id': session_id, 'entries': entries}

    def append_history(self, session_id: str, entry: Dict[str, str], keep: int) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            err, remaining_ms = self._require_live_session(session_id)
            if err is not None:
                return err
            # One transaction on the server: concurrent appends from any replica each land, newest kept
            history_key = self._history_key(session_id)
            pipe = self._client.pipeline()
            pipe.rpush(history_key, json.dumps(entry))
            pipe.ltrim(history_key, -keep, -1)
            # Aligned with the session's remaining time, so the list cannot outlive its metadata
            if remaining_ms and remaining_ms > 0:
                pipe.pexpire(history_key, remaining_ms)
            pipe.execute()
            return {'ok': True, 'session_id': session_id}

    def close(self) -> None:
        """Close the Redis connection explicitly."""
        try:
            self._client.close()
        except Exception as exc:  # noqa: BLE001 - teardown must not fail if Redis close raises.
            warning(f'memory_persistent: RedisBackend.close failed: {exc}')


# ---------------------------------------------------------------------------
# PersistentMemoryStore — facade
# ---------------------------------------------------------------------------


class PersistentMemoryStore:
    """
    One call's view of a session backend, with its session time to live.

    Args:
        backend: The backend: a ``StateBackend`` over the binding's state, or the control's ``RedisBackend``.
        session_ttl_hours: Time to live in hours for sessions this call creates (0 = none).
    """

    def __init__(self, backend: MemoryBackend, session_ttl_hours: float = 0) -> None:
        """Wrap ``backend`` with one call's settings."""
        self.session_ttl_hours = session_ttl_hours
        self._ttl_seconds: Optional[float] = session_ttl_hours * 3600 if session_ttl_hours > 0 else None
        self._backend = backend

    @property
    def backend(self) -> MemoryBackend:
        """The backend this call reads and writes."""
        return self._backend

    # -- Session management -------------------------------------------------

    def create_session(self, session_id: str) -> Dict[str, Any]:
        return self._backend.create_session(session_id, ttl_seconds=self._ttl_seconds)

    def resume_session(self, session_id: str) -> Dict[str, Any]:
        return self._backend.resume_session(session_id)

    def open_session(self, session_id: str) -> Dict[str, Any]:
        """
        Resume a session, creating it when it is not there.

        Two first calls of one session can both find it missing; the one whose
        create comes second finds it there, so it resumes the session the other
        created. Only a session that is neither there nor creatable is refused.

        Returns:
            The resume's (or the create's) answer: ``{'ok': True, ...}``, or the
            create's refusal (``{'ok': False, 'error'}``), such as the store's limit.

        Raises:
            ValueError: ``session_id`` breaks the store's rule; the message names it.
        """
        resumed = self.resume_session(session_id)
        if resumed.get('ok'):
            return resumed
        created = self.create_session(session_id)
        if created.get('ok'):
            return created
        resumed = self.resume_session(session_id)
        return resumed if resumed.get('ok') else created

    def list_sessions(self) -> List[str]:
        return self._backend.list_sessions()

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        return self._backend.delete_session(session_id)

    # -- History ------------------------------------------------------------

    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        return self._backend.get_history(session_id, limit)

    def append_history(self, session_id: str, entry: Dict[str, str], keep: int) -> Dict[str, Any]:
        return self._backend.append_history(session_id, entry, keep)
