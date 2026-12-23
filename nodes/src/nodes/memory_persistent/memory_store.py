# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Persistent cross-session memory store with pluggable backends.

Two backends: the binding's ``self.state`` (the default: small JSON values the
server keeps in the caller's scope, so any replica serves the next call) and
a Redis the control points at, inside the caller's own namespace. The facade
carries one call's knobs (history cap, summarization, session time to live).
Every operation returns copies, never live values.
"""

from __future__ import annotations

import copy
import json
import math
import re
import threading
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from ai.constants import CONST_STATE_MAX_TTL_SECONDS
from rocketlib import warning


# ---------------------------------------------------------------------------
# Session ID validation
# ---------------------------------------------------------------------------

_SESSION_ID_RE = re.compile(r'^[a-zA-Z0-9_\-]{1,128}$')
_KEY_RE = re.compile(r'^[a-zA-Z0-9_\-\.]{1,256}$')


def _validate_session_id(session_id: str) -> None:
    """Validate session_id to prevent path traversal or injection in Redis keys."""
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        raise ValueError(
            f'Invalid session_id: {session_id!r}. Must be 1-128 alphanumeric characters, hyphens, or underscores.'
        )


def _validate_key(key: str) -> None:
    """Validate a memory key."""
    if not isinstance(key, str) or not _KEY_RE.match(key):
        raise ValueError(f'Invalid key: {key!r}. Must be 1-256 alphanumeric characters, hyphens, underscores, or dots.')


# ---------------------------------------------------------------------------
# Conversation limits
# ---------------------------------------------------------------------------

#: The most characters of one message a conversation keeps. A longer one is cut,
#: so one pasted file or long report cannot push out every other turn.
MAX_MESSAGE_CHARS = 16_000

#: The most characters of a whole conversation (about 10,000 tokens of English).
#: Every turn is sent to the model with each question, so a conversation without a
#: bound would outgrow the model's context and then fail every later question. It
#: also keeps a session's state value within the state store's 512 KiB, whatever
#: the text: JSON writes a character in at most 12 bytes.
MAX_CONVERSATION_CHARS = 40_000

#: What ends a message that was cut.
_CUT_MARK = '... [cut]'


def _cut(text: str) -> str:
    """A message within ``MAX_MESSAGE_CHARS``, marked where it was cut."""
    if len(text) <= MAX_MESSAGE_CHARS:
        return text
    return text[: MAX_MESSAGE_CHARS - len(_CUT_MARK)] + _CUT_MARK


def _newest_exchanges(exchanges: List[Dict[str, str]], max_exchanges: int) -> List[Dict[str, str]]:
    """The newest exchanges within both limits, oldest first; an exchange is kept whole or left out."""
    kept: List[Dict[str, str]] = []
    size = 0
    for exchange in reversed(exchanges[-max_exchanges:]):
        size += len(exchange['user']) + len(exchange['assistant'])
        if size > MAX_CONVERSATION_CHARS:
            break
        kept.append(exchange)
    return kept[::-1]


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
    def put(self, session_id: str, key: str, value: Any) -> Dict[str, Any]:
        """Store a value under a key in the given session."""

    @abstractmethod
    def get(self, session_id: str, key: str) -> Dict[str, Any]:
        """Retrieve a value by key from the given session."""

    @abstractmethod
    def list_keys(self, session_id: str) -> Dict[str, Any]:
        """List all keys in the given session."""

    @abstractmethod
    def clear(self, session_id: str, key: Optional[str] = None) -> Dict[str, Any]:
        """Clear a specific key or all keys in a session."""

    @abstractmethod
    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        """Return the most recent history entries for a session."""

    @abstractmethod
    def replace_history(self, session_id: str, entries: List[Dict[str, Any]]) -> None:
        """Replace all history entries for a session with the given list."""

    @abstractmethod
    def get_exchanges(self, session_id: str) -> List[Dict[str, str]]:
        """The session's conversation as ``{'user', 'assistant'}`` pairs, oldest first; empty for no session."""

    @abstractmethod
    def append_exchange(self, session_id: str, exchange: Dict[str, str], max_exchanges: int) -> Dict[str, Any]:
        """Add one exchange to a live session in one atomic write, dropping the oldest past the limit."""

    def replace_oldest(self, session_id: str, ttl_seconds: Optional[float] = None) -> None:
        """Create a session in the place of the one used longest ago, where the backend limits how many there are."""

    def increment(self, session_id: str, key: str, amount: int = 1) -> Dict[str, Any]:
        """Increment a numeric value using a default non-atomic get/put sequence.

        Backends that need concurrency safety must override this method with a
        lock-protected or native-atomic implementation.
        """
        result = self.get(session_id, key)
        current = result.get('value', 0) if result.get('ok') else 0
        new_value = current + amount
        return self.put(session_id, key, new_value)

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
    A record is ``{'data': {key: value}, 'history': [...], 'created_at',
    'ttl_seconds', 'expires_at', 'index_until'}``. Every value is written with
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
            self._add(session_id, ttl_seconds, index)
            return {'ok': True, 'session_id': session_id}

    def _add(self, session_id: str, ttl_seconds: Optional[float], index: Dict[str, Optional[float]]) -> None:
        """List and write a new session; the caller holds the index lock and read ``index`` under it."""
        now = time.time()
        expires = (now + ttl_seconds) if ttl_seconds else None
        # The index first: a record is never live unlisted (a listed
        # session whose record never landed is pruned by create_session), and
        # the record then needs no rewrite of the index the caller holds
        index[session_id] = expires
        index_until = self._put_index(index)
        self._save(
            session_id,
            {
                'data': {},
                'history': [],
                'created_at': now,
                'ttl_seconds': ttl_seconds,
                'expires_at': expires,
                'index_until': index_until,
            },
        )

    def resume_session(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        record = self._record(session_id)
        if record is not None:
            return {'ok': True, 'session_id': session_id, 'key_count': len(record['data'])}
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
            keys_cleared = sorted(record['data']) if record else []
            return {'ok': True, 'session_id': session_id, 'keys_cleared': keys_cleared}

    # -- memory operations ----------------------------------------------------

    def put(self, session_id: str, key: str, value: Any) -> Dict[str, Any]:
        _validate_session_id(session_id)
        _validate_key(key)

        def change(record):
            record['data'][key] = copy.deepcopy(value)
            record['history'].append({'op': 'put', 'key': key, 'timestamp': time.time()})
            return {'ok': True, 'session_id': session_id, 'key': key}

        return self._update(session_id, change)

    def get(self, session_id: str, key: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        _validate_key(key)
        record = self._record(session_id)
        if record is None:
            return self._missing(session_id)
        if key not in record['data']:
            return {'ok': False, 'session_id': session_id, 'key': key, 'value': None}
        return {'ok': True, 'session_id': session_id, 'key': key, 'value': record['data'][key]}

    def list_keys(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        record = self._record(session_id)
        if record is None:
            return self._missing(session_id)
        return {'ok': True, 'session_id': session_id, 'keys': sorted(record['data'])}

    def clear(self, session_id: str, key: Optional[str] = None) -> Dict[str, Any]:
        _validate_session_id(session_id)
        if key is not None:
            _validate_key(key)

        def change(record):
            data = record['data']
            if key:
                cleared = [key] if key in data else []
                data.pop(key, None)
            else:
                cleared = sorted(data)
                data.clear()
            record['history'].append({'op': 'clear', 'key': key, 'cleared': cleared, 'timestamp': time.time()})
            return {'ok': True, 'session_id': session_id, 'cleared': cleared}

        return self._update(session_id, change)

    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        _validate_session_id(session_id)
        record = self._record(session_id)
        if record is None:
            return self._missing(session_id)
        history = record['history']
        entries = history[-limit:] if limit > 0 else history
        return {'ok': True, 'session_id': session_id, 'entries': entries}

    def increment(self, session_id: str, key: str, amount: int = 1) -> Dict[str, Any]:
        _validate_session_id(session_id)
        _validate_key(key)

        def change(record):
            value = record['data'].get(key, 0) + amount
            record['data'][key] = value
            record['history'].append({'op': 'put', 'key': key, 'timestamp': time.time()})
            return {'ok': True, 'session_id': session_id, 'key': key, 'value': value}

        return self._update(session_id, change)

    def replace_history(self, session_id: str, entries: List[Dict[str, Any]]) -> None:
        _validate_session_id(session_id)

        def change(record):
            record['history'] = copy.deepcopy(entries)

        self._update(session_id, change)

    def get_exchanges(self, session_id: str) -> List[Dict[str, str]]:
        _validate_session_id(session_id)
        record = self._record(session_id)
        # A session saved before conversations were kept has no list
        return record.get('exchanges', []) if record else []

    def append_exchange(self, session_id: str, exchange: Dict[str, str], max_exchanges: int) -> Dict[str, Any]:
        _validate_session_id(session_id)

        def change(record):
            record['exchanges'] = _newest_exchanges([*record.get('exchanges', []), exchange], max_exchanges)
            record['used_at'] = time.time()
            return {'ok': True, 'session_id': session_id}

        return self._update(session_id, change)

    def replace_oldest(self, session_id: str, ttl_seconds: Optional[float] = None) -> None:
        _validate_session_id(session_id)

        def used_at(record):
            return record.get('used_at', record['created_at'])

        # Another call may use the chosen session before its lock is taken: choose again then
        for _ in range(5):
            records = {sid: record for sid in self._index() if (record := self._record(sid)) is not None}
            if session_id in records or not records:
                return
            oldest = min(records, key=lambda sid: used_at(records[sid]))

            # The session's lock first, then the index's, as delete_session takes them. The place
            # is freed and taken under both, so no other new session can take it in between
            with self._state.lock(_session_key(oldest)), self._state.lock(_INDEX_KEY):
                index = {sid: expires for sid, expires in self._index().items() if self._record(sid) is not None}
                if session_id in index:
                    return
                if len(index) >= MAX_STATE_SESSIONS:
                    record = self._record(oldest)
                    if record is None or used_at(record) != used_at(records[oldest]):
                        continue
                    self._state.delete(_session_key(oldest))
                    del index[oldest]
                self._add(session_id, ttl_seconds, index)
                return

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
        {ns}:{session_id}:{key}        — stored values (JSON-serialized)
        {ns}:{session_id}:__keys__     — set of keys in session
        {ns}:{session_id}:__history__  — list of history entries
        {ns}:{session_id}:__meta__     — hash with session metadata
        {ns}:{session_id}:__turns__:{id} — list of the conversation's exchanges, ``id`` being the
                                         metadata's ``turns``: new each time the session is created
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

    def _data_key(self, session_id: str, key: str) -> str:
        return f'{self._prefix}:{session_id}:{key}'

    def _keys_key(self, session_id: str) -> str:
        return f'{self._prefix}:{session_id}:__keys__'

    def _history_key(self, session_id: str) -> str:
        return f'{self._prefix}:{session_id}:__history__'

    def _meta_key(self, session_id: str) -> str:
        return f'{self._prefix}:{session_id}:__meta__'

    def _turns_key(self, session_id: str, turns_id: Optional[str]) -> str:
        # A session created before conversations were kept has no id
        return f'{self._prefix}:{session_id}:__turns__:{turns_id or ""}'

    def _turns_id(self, session_id: str) -> Optional[str]:
        """The id of the list this creation of the session keeps its exchanges in."""
        return self._client.hget(self._meta_key(session_id), 'turns')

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
        keys_to_expire = [
            self._keys_key(session_id),
            self._history_key(session_id),
            self._meta_key(session_id),
            self._turns_key(session_id, self._turns_id(session_id)),
        ]
        # Also expire all data keys
        members = self._client.smembers(self._keys_key(session_id))
        keys_to_expire.extend(self._data_key(session_id, member) for member in members)
        for k in keys_to_expire:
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
            # Two replicas may create the session at once: the first one's id stands, so both
            # append to one list. The lifetime is set with it, so no append finds it without one
            pipe.hsetnx(self._meta_key(session_id), 'turns', uuid.uuid4().hex)
            if ttl_seconds:
                pipe.pexpire(self._meta_key(session_id), max(1, math.ceil(ttl_seconds * 1000)))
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
            key_count = self._client.scard(self._keys_key(session_id))
            return {'ok': True, 'session_id': session_id, 'key_count': key_count}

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
            # Gather all data keys
            members = self._client.smembers(self._keys_key(session_id))
            keys_to_delete = [
                *[self._data_key(session_id, m) for m in members],
                self._keys_key(session_id),
                self._history_key(session_id),
                self._meta_key(session_id),
                self._turns_key(session_id, self._turns_id(session_id)),
            ]
            pipe = self._client.pipeline()
            for k in keys_to_delete:
                pipe.delete(k)
            pipe.srem(self._sessions_key, session_id)
            pipe.execute()
            return {'ok': True, 'session_id': session_id, 'keys_cleared': sorted(members)}

    def put(self, session_id: str, key: str, value: Any) -> Dict[str, Any]:
        _validate_session_id(session_id)
        _validate_key(key)
        with self._lock:
            if not self._client.sismember(self._sessions_key, session_id):
                return {'ok': False, 'error': f'Session {session_id!r} not found'}
            # Guard against reviving an expired session whose meta key has
            # already been evicted by Redis TTL but whose session ID is still
            # in the global sessions set.
            remaining_ms = self._client.pttl(self._meta_key(session_id))
            if remaining_ms == -2:
                self._client.srem(self._sessions_key, session_id)
                return {'ok': False, 'error': f'Session {session_id!r} has expired'}
            serialized = json.dumps(value)
            pipe = self._client.pipeline()
            pipe.set(self._data_key(session_id, key), serialized)
            pipe.sadd(self._keys_key(session_id), key)
            pipe.rpush(
                self._history_key(session_id),
                json.dumps(
                    {
                        'op': 'put',
                        'key': key,
                        'timestamp': time.time(),
                    }
                ),
            )
            # Keep the newly written key set aligned with the TTL observed
            # before the write, so it cannot outlive the session metadata.
            if remaining_ms and remaining_ms > 0:
                pipe.pexpire(self._data_key(session_id, key), remaining_ms)
                pipe.pexpire(self._keys_key(session_id), remaining_ms)
                pipe.pexpire(self._history_key(session_id), remaining_ms)
            pipe.execute()
            return {'ok': True, 'session_id': session_id, 'key': key}

    def get(self, session_id: str, key: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        _validate_key(key)
        with self._lock:
            err, _ = self._require_live_session(session_id)
            if err is not None:
                return err
            raw = self._client.get(self._data_key(session_id, key))
            if raw is None:
                return {'ok': False, 'session_id': session_id, 'key': key, 'value': None}
            return {'ok': True, 'session_id': session_id, 'key': key, 'value': json.loads(raw)}

    def list_keys(self, session_id: str) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            err, _ = self._require_live_session(session_id)
            if err is not None:
                return err
            members = self._client.smembers(self._keys_key(session_id))
            return {'ok': True, 'session_id': session_id, 'keys': sorted(members)}

    def clear(self, session_id: str, key: Optional[str] = None) -> Dict[str, Any]:
        _validate_session_id(session_id)
        if key is not None:
            _validate_key(key)
        with self._lock:
            err, remaining_ms = self._require_live_session(session_id)
            if err is not None:
                return err
            if key:
                existed = self._client.exists(self._data_key(session_id, key))
                pipe = self._client.pipeline()
                pipe.delete(self._data_key(session_id, key))
                pipe.srem(self._keys_key(session_id), key)
                pipe.rpush(
                    self._history_key(session_id),
                    json.dumps(
                        {
                            'op': 'clear',
                            'key': key,
                            'timestamp': time.time(),
                        }
                    ),
                )
                if remaining_ms and remaining_ms > 0:
                    pipe.pexpire(self._history_key(session_id), remaining_ms)
                pipe.execute()
                cleared = [key] if existed else []
            else:
                members = self._client.smembers(self._keys_key(session_id))
                cleared = sorted(members)
                pipe = self._client.pipeline()
                for m in members:
                    pipe.delete(self._data_key(session_id, m))
                pipe.delete(self._keys_key(session_id))
                pipe.rpush(
                    self._history_key(session_id),
                    json.dumps(
                        {
                            'op': 'clear',
                            'key': None,
                            'cleared': cleared,
                            'timestamp': time.time(),
                        }
                    ),
                )
                if remaining_ms and remaining_ms > 0:
                    pipe.pexpire(self._history_key(session_id), remaining_ms)
                pipe.execute()
            return {'ok': True, 'session_id': session_id, 'cleared': cleared}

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

    def increment(self, session_id: str, key: str, amount: int = 1) -> Dict[str, Any]:
        _validate_session_id(session_id)
        _validate_key(key)
        with self._lock:
            if not self._client.sismember(self._sessions_key, session_id):
                return {'ok': False, 'error': f'Session {session_id!r} not found'}
            remaining_ms = self._client.pttl(self._meta_key(session_id))
            if remaining_ms == -2:
                self._client.srem(self._sessions_key, session_id)
                return {'ok': False, 'error': f'Session {session_id!r} has expired'}
            # Use native Redis INCRBY for atomic increment
            data_key = self._data_key(session_id, key)
            new_value = self._client.incrby(data_key, amount)
            self._client.sadd(self._keys_key(session_id), key)
            self._client.rpush(
                self._history_key(session_id),
                json.dumps({'op': 'put', 'key': key, 'timestamp': time.time()}),
            )
            # Align TTL with session metadata
            if remaining_ms and remaining_ms > 0:
                self._client.pexpire(data_key, remaining_ms)
                self._client.pexpire(self._keys_key(session_id), remaining_ms)
                self._client.pexpire(self._history_key(session_id), remaining_ms)
            return {'ok': True, 'session_id': session_id, 'key': key, 'value': new_value}

    def replace_history(self, session_id: str, entries: List[Dict[str, Any]]) -> None:
        _validate_session_id(session_id)
        with self._lock:
            err, remaining_ms = self._require_live_session(session_id)
            if err is not None:
                return
            history_key = self._history_key(session_id)
            pipe = self._client.pipeline()
            pipe.delete(history_key)
            if entries:
                pipe.rpush(history_key, *[json.dumps(e) for e in entries])
            # Preserve TTL alignment with session metadata
            if remaining_ms and remaining_ms > 0:
                pipe.pexpire(history_key, remaining_ms)
            pipe.execute()

    # The conversation reads the metadata alone, never the set of sessions: another replica
    # that found the session expired may take it out of the set just after it was created again

    def get_exchanges(self, session_id: str) -> List[Dict[str, str]]:
        _validate_session_id(session_id)
        with self._lock:
            if not self._client.exists(self._meta_key(session_id)):
                return []
            turns_key = self._turns_key(session_id, self._turns_id(session_id))
            return [json.loads(entry) for entry in self._client.lrange(turns_key, 0, -1)]

    def append_exchange(self, session_id: str, exchange: Dict[str, str], max_exchanges: int) -> Dict[str, Any]:
        _validate_session_id(session_id)
        with self._lock:
            meta_key = self._meta_key(session_id)
            remaining_ms = self._client.pttl(meta_key)
            if remaining_ms == -2:
                return {'ok': False, 'error': f'Session {session_id!r} not found'}
            turns_id = self._turns_id(session_id)
            turns_key = self._turns_key(session_id, turns_id)

            # One transaction: two replicas appending at once both keep their exchange
            pipe = self._client.pipeline()
            pipe.rpush(turns_key, json.dumps(exchange))
            pipe.ltrim(turns_key, -max_exchanges, -1)
            if remaining_ms > 0:
                pipe.pexpire(turns_key, remaining_ms)
            pipe.exists(meta_key)
            pipe.hget(meta_key, 'turns')
            exists, current_id = pipe.execute()[-2:]

            # The session expired, and may have been created again, since it was read above: the
            # exchange went to the old list. That list is no other session's, so it can go
            if not exists or current_id != turns_id:
                self._client.delete(turns_key)
                return {'ok': False, 'error': f'Session {session_id!r} has expired'}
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
    One call's view of a session backend: its history cap, its summarization and its session time to live.

    Args:
        backend: The backend: a ``StateBackend`` over the binding's state, or the control's ``RedisBackend``.
        max_history: Maximum history entries before auto-summarization triggers.
        auto_summarize: Whether to auto-summarize when history exceeds ``max_history``.
        session_ttl_hours: Time to live in hours for sessions this call creates (0 = none).
        max_exchanges: The most question and answer pairs a conversation keeps.
    """

    def __init__(
        self,
        backend: MemoryBackend,
        max_history: int = 100,
        auto_summarize: bool = True,
        session_ttl_hours: float = 0,
        max_exchanges: int = 20,
    ) -> None:
        """Wrap ``backend`` with one call's settings."""
        self.max_history = max_history
        self.auto_summarize = auto_summarize
        self.session_ttl_hours = session_ttl_hours
        self.max_exchanges = max_exchanges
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

    def list_sessions(self) -> List[str]:
        return self._backend.list_sessions()

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        return self._backend.delete_session(session_id)

    # -- Memory operations --------------------------------------------------

    def put(self, session_id: str, key: str, value: Any) -> Dict[str, Any]:
        result = self._backend.put(session_id, key, value)
        if result.get('ok') and self.auto_summarize:
            self.summarize_if_needed(session_id, self.max_history)
        return result

    def get(self, session_id: str, key: str) -> Dict[str, Any]:
        return self._backend.get(session_id, key)

    def increment(self, session_id: str, key: str, amount: int = 1) -> Dict[str, Any]:
        result = self._backend.increment(session_id, key, amount)
        if result.get('ok') and self.auto_summarize:
            self.summarize_if_needed(session_id, self.max_history)
        return result

    def list_keys(self, session_id: str) -> Dict[str, Any]:
        return self._backend.list_keys(session_id)

    def clear(self, session_id: str, key: Optional[str] = None) -> Dict[str, Any]:
        return self._backend.clear(session_id, key)

    def get_history(self, session_id: str, limit: int = 50) -> Dict[str, Any]:
        return self._backend.get_history(session_id, limit)

    # -- Conversation -------------------------------------------------------

    def load_turns(self, session_id: str) -> List[Dict[str, str]]:
        """
        The conversation's newest turns within this call's limits.

        Args:
            session_id: The conversation. One that does not exist yet has no turns.

        Returns:
            ``{'role', 'content'}`` turns, oldest first.

        Raises:
            ValueError: ``session_id`` is malformed.
        """
        exchanges = _newest_exchanges(self._backend.get_exchanges(session_id), self.max_exchanges)
        return [{'role': role, 'content': exchange[role]} for exchange in exchanges for role in ('user', 'assistant')]

    def append_turns(self, session_id: str, user: str, assistant: str) -> None:
        """
        Add one question and its answer, creating the conversation on its first exchange.

        Args:
            session_id: The conversation.
            user: What the user asked.
            assistant: What was answered.

        Raises:
            ValueError: ``session_id`` is malformed.
            RuntimeError: The exchange could not be stored.
        """
        exchange = {'user': _cut(user), 'assistant': _cut(assistant)}
        result = self._backend.append_exchange(session_id, exchange, self.max_exchanges)

        # No such session: create it, and append again. Another call may create it
        # first or see it expire, hence more than one try
        for _ in range(3):
            if result.get('ok'):
                return
            if not self.create_session(session_id).get('ok'):
                self._backend.replace_oldest(session_id, self._ttl_seconds)
            result = self._backend.append_exchange(session_id, exchange, self.max_exchanges)
        if not result.get('ok'):
            raise RuntimeError(f'memory_persistent: the conversation was not saved: {result.get("error")}')

    # -- Auto-summarization -------------------------------------------------

    def summarize_if_needed(self, session_id: str, max_entries: int) -> bool:
        """Compress older history entries into a summary when history exceeds *max_entries*.

        Keeps the most recent ``max_entries // 2`` entries intact and replaces
        everything older with a single summary entry.

        Returns ``True`` if summarization occurred.
        """
        history_result = self._backend.get_history(session_id, limit=0)
        if not history_result.get('ok'):
            return False

        entries = history_result.get('entries', [])
        if len(entries) <= max_entries:
            return False

        # Keep the newest half
        keep_count = max_entries // 2
        old_entries = entries[:-keep_count] if keep_count > 0 else entries
        recent_entries = entries[-keep_count:] if keep_count > 0 else []

        # Build summary
        op_counts: Dict[str, int] = {}
        keys_touched: set = set()
        for entry in old_entries:
            op = entry.get('op', 'unknown')
            op_counts[op] = op_counts.get(op, 0) + 1
            if entry.get('key'):
                keys_touched.add(entry['key'])

        summary_entry = {
            'op': 'summary',
            'summarized_count': len(old_entries),
            'op_counts': op_counts,
            'keys_touched': sorted(keys_touched),
            'timestamp': time.time(),
        }

        # Replace history via backend's public API: summary + recent entries
        self._backend.replace_history(session_id, [summary_entry, *recent_entries])

        return True
