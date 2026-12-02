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

"""Hold DB connections open across calls so multi-statement transactions work."""

import re
import time
import uuid
import threading
from dataclasses import dataclass, field

from sqlalchemy.engine import Connection

from .sql_lexer import dollar_params


# MySQL's SERVER_STATUS_NO_BACKSLASH_ESCAPES (mysql_com.h): pymysql keeps it in server_status from every OK packet
_NO_BACKSLASH_ESCAPES = 512

# How each quoting mode is spelled to the person who runs the statement
_MODE_NAMES = {
    'standard_conforming_strings': 'standard_conforming_strings',
    'no_backslash_escapes': 'NO_BACKSLASH_ESCAPES',
    'ansi_quotes': 'ANSI_QUOTES',
}

# Quoted savepoint names (e.g. SAVEPOINT "Sp 1") don't match this pattern and
# fall through to execute as raw SQL, bypassing the begin_nested() recovery
# path in _handle_savepoint. Acceptable: Drizzle only ever emits simple spN
# identifiers for its savepoints.
_SAVEPOINT_STMT = re.compile(
    # Postgres accepts RELEASE and ROLLBACK TO without the SAVEPOINT keyword;
    # both forms must route through begin_nested() rather than falling through
    # to raw execution, which would desync held.savepoints from reality.
    r'^\s*(?:(?P<sp>savepoint)|(?P<rel>release)(?:\s+savepoint)?|(?P<rb>rollback)\s+to(?:\s+savepoint)?)'
    r'\s+(?P<name>[A-Za-z_][\w]*)\s*;?\s*$',
    re.IGNORECASE,
)


def _quoting_modes(conn: Connection) -> list[dict]:
    """Return the readings of the server's quoting modes under which the ``$n`` placeholders must agree.

    Read from the live connection, with no query: psycopg2 keeps PostgreSQL's ``standard_conforming_strings``
    (the server reports each change), and pymysql's ``server_status`` carries MySQL's ``NO_BACKSLASH_ESCAPES``.
    The protocol does not report MySQL's ``ANSI_QUOTES``, so both readings of it are returned; a driver that does
    not tell a mode also gets both.

    Args:
        conn: The connection the statement runs on.

    Returns:
        Keyword arguments for ``dollar_params``, one dict per reading.
    """
    dialect = conn.dialect.name
    if dialect == 'postgresql':
        status = getattr(getattr(conn.connection.dbapi_connection, 'info', None), 'parameter_status', None)
        value = status('standard_conforming_strings') if status else None
        readings = [value == 'on'] if value in ('on', 'off') else [True, False]
        return [{'standard_conforming_strings': reading} for reading in readings]
    if dialect in ('mysql', 'mariadb'):
        flags = getattr(conn.connection.dbapi_connection, 'server_status', None)
        backslash = [bool(flags & _NO_BACKSLASH_ESCAPES)] if isinstance(flags, int) else [False, True]
        server = {'server_version': conn.dialect.server_version_info, 'mariadb': bool(conn.dialect.is_mariadb)}
        return [{**server, 'no_backslash_escapes': b, 'ansi_quotes': a} for b in backslash for a in (False, True)]
    return [{}]


def _placeholders(conn: Connection, sql: str) -> list[tuple[int, int, int]]:
    """Return where the database reads each ``$n`` placeholder, the same under every reading of its modes.

    Args:
        conn: The connection the statement runs on.
        sql: The statement text.

    Returns:
        ``(start, end, number)`` for each placeholder, in order.

    Raises:
        ValueError: The readings disagree, so where a value goes depends on a mode the node cannot read.
    """
    readings = [(modes, dollar_params(sql, conn.dialect.name, **modes)) for modes in _quoting_modes(conn)]
    first = readings[0][1]
    base = readings[0][0]
    split = sorted(
        {
            _MODE_NAMES[name]
            for modes, found in readings
            if found != first
            for name in modes
            if modes[name] != base[name]
        }
    )
    if split:
        raise ValueError(
            f'Where the $n placeholders are depends on the server setting {" and ".join(split)}, which the node '
            'cannot read; write the strings so that they read the same either way'
        )
    return first


def _separators(dialect: str, before: str) -> tuple[str, str]:
    """Return what keeps a value apart from the text on each side, so that the server reads it as a token of its own.

    ``-$1`` with ``-3`` would be ``--3``, a comment on ClickHouse, and ``'a'$1`` one longer string. PostgreSQL goes on
    with a string after a line break (``E'a'``, LF, ``'b'`` is one string with backslash escapes); a comment stops that.
    A space starts a comment after MySQL's ``--`` (``5--$1`` is 5 minus minus the value) and ClickHouse's ``#``.

    Args:
        dialect: The SQLAlchemy dialect name.
        before: The last two characters of the text before the placeholder.

    Returns:
        The separators before and after the value.
    """
    if dialect == 'postgresql':
        return '/**/', '/**/'
    return '' if before.endswith(('--', '#')) else ' ', ' '


def to_driver_sql(conn: Connection, sql: str, params: list | None) -> tuple[str, dict | tuple]:
    """Bind the ``$1..$n`` placeholders that the database itself reads as one, for ``conn.exec_driver_sql``.

    A ``$1`` inside a string, a quoted name, a comment or a longer name stays text (``sql_lexer.dollar_params``).
    Each placeholder becomes the driver's own marker: ``%(bN)s`` for ``pyformat`` (psycopg2, pymysql,
    clickhouse-driver), ``%s`` for ``format``, ``?`` for ``qmark`` (sqlite3), and the driver fills the value in.
    The value is kept apart from the text on both sides (``_separators``). A ``pyformat`` or ``format`` driver runs
    Python's ``%`` over the whole text even with no values, so every other ``%`` is doubled. No ``text()``: a ``:name``
    stays text.

    Args:
        conn: The connection the statement runs on; its dialect and live quoting modes decide the reading.
        sql: The statement text.
        params: The values of ``$1``, ``$2``, ...; with none, the text runs as it is (``$1`` too).

    Returns:
        The text for the driver and the values in its paramstyle's shape.

    Raises:
        ValueError: A placeholder is ``$0`` or past the end of ``params``, the reading depends on a server mode the
            node cannot read, or the driver's paramstyle is none of the three.
    """
    style = conn.dialect.paramstyle
    if style not in ('pyformat', 'format', 'qmark'):
        raise ValueError(f'Cannot bind $n placeholders for the {style} paramstyle')
    percent = style != 'qmark'
    named: dict = {}
    ordered: list = []
    out: list[str] = []
    pos = 0
    for start, end, number in _placeholders(conn, sql) if params else []:
        if not 1 <= number <= len(params):
            raise ValueError(f'placeholder ${number} out of range for {len(params)} param(s)')
        out.append(sql[pos:start].replace('%', '%%') if percent else sql[pos:start])
        left, right = _separators(conn.dialect.name, sql[max(0, start - 2) : start])
        if style == 'pyformat':
            out.append(f'{left}%(b{number})s{right}')
            named[f'b{number}'] = params[number - 1]
        else:
            out.append(f'{left}{"%s" if style == "format" else "?"}{right}')
            ordered.append(params[number - 1])
        pos = end
    out.append(sql[pos:].replace('%', '%%') if percent else sql[pos:])
    return ''.join(out), named if style == 'pyformat' else tuple(ordered)


def shape_execute_result(result, max_rows: int, row_mode: str = 'object') -> dict | None:
    """Shape a SQLAlchemy result into ``{'rows', 'affected_rows'}`` (or None).

    ``row_mode='array'`` returns each row as a positional list (column order =
    ``result.keys()``) instead of a dict — required by ORM clients (Drizzle)
    whose result mappers key columns by position, where dict rows would
    silently collapse duplicate column names in joins.
    """
    if result.returns_rows:
        rows = result.fetchmany(max_rows + 1)
        if len(rows) > max_rows:
            return None
        if row_mode == 'array':
            return {'rows': [list(row) for row in rows], 'affected_rows': 0}
        cols = result.keys()
        return {'rows': [dict(zip(cols, row)) for row in rows], 'affected_rows': 0}
    rc = result.rowcount
    return {'rows': [], 'affected_rows': rc if isinstance(rc, int) and rc >= 0 else 0}


class TransactionAbortedError(RuntimeError):
    """Commit refused: a failed statement left the transaction unrecoverable."""


# psycopg2/psycopg3 report an aborted transaction block as status 3 (INERROR).
_TRANSACTION_STATUS_INERROR = 3

# How long close_all() waits for an in-flight sweep to finish its rollbacks.
_SWEEPER_JOIN_TIMEOUT = 10.0


def _transaction_aborted(conn) -> bool:
    """True when the backend reports the open transaction as unrecoverable.

    Postgres aborts the whole transaction on any failed statement: a later
    COMMIT silently degrades to ROLLBACK and the driver raises nothing, so the
    caller would be told the write succeeded when it was discarded. Drivers that
    don't expose a transaction status (MySQL, SQLite — where a failed statement
    leaves the transaction usable and committing the rest is legitimate) report
    False and commit normally.
    """
    try:
        info = conn.connection.dbapi_connection.info
    except Exception:
        return False
    return getattr(info, 'transaction_status', None) == _TRANSACTION_STATUS_INERROR


@dataclass
class _Held:
    conn: object
    trans: object
    last_used: float
    # Serialises calls on THIS session only; other sessions run concurrently.
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Stack of (name, NestedTransaction) for open SAVEPOINTs, oldest first.
    savepoints: list = field(default_factory=list)


class TransactionRegistry:
    """Owns connections checked out of the pool and held across tool calls."""

    def __init__(
        self,
        engine,
        *,
        max_sessions: int = 20,
        idle_timeout: float = 300.0,
        max_rows: int,
        clock=time.monotonic,
    ) -> None:
        self._engine = engine
        self._max_sessions = max_sessions
        self._idle_timeout = idle_timeout
        self._max_rows = max_rows
        self._clock = clock
        self._sessions: dict[str, _Held] = {}
        self._registry_lock = threading.Lock()  # guards the _sessions dict only
        self._stop = threading.Event()  # set by close_all() to retire the sweeper
        self._sweeper: threading.Thread | None = None
        self._sweeper_lock = threading.Lock()

    def begin(self) -> str:
        """Checkout a connection, open a transaction, return a new session_id."""
        self._ensure_sweeper()
        self.reap_idle()
        with self._registry_lock:
            if len(self._sessions) >= self._max_sessions:
                raise RuntimeError('too many open DB transactions; try again later')
            conn = self._engine.connect()
            try:
                trans = conn.begin()
                sid = uuid.uuid4().hex
                self._sessions[sid] = _Held(conn, trans, self._clock())
            except Exception:
                conn.close()
                raise
            return sid

    def execute(self, session_id: str, sql: str, params: list | None = None, row_mode: str = 'object') -> dict:
        """Run SQL on the held connection; refresh last_used; return shaped result.

        Note: on a max_rows RuntimeError the session remains open; the caller
        should roll back the transaction before discarding the session_id.

        Args:
            session_id: The session whose connection runs the statement.
            sql: The statement.
            params: The values of ``$1``, ``$2``, ..., bound by ``to_driver_sql``.
            row_mode: ``'object'`` for dict rows, ``'array'`` for lists.

        Returns:
            The shaped result, ``{'rows': [...], 'affected_rows': N}``.
        """
        held = self._require(session_id)
        # Hold only THIS session's lock across the live conn.execute(): other
        # sessions on the node run concurrently, and the idle reaper (which uses
        # a non-blocking acquire) skips a session while it is in-flight.
        with held.lock:
            with self._registry_lock:
                if self._sessions.get(session_id) is not held:
                    raise KeyError(session_id)  # finalised/reaped while we waited
            # last_used refreshes whether the statement succeeds or fails: a
            # failed statement leaves the session in a recoverable state (the
            # caller can roll back or retry), so it shouldn't age toward reap.
            try:
                m = _SAVEPOINT_STMT.match(sql)
                if m:
                    self._handle_savepoint(held, m)
                    return {'rows': [], 'affected_rows': 0}
                statement, binds = to_driver_sql(held.conn, sql, params)
                result = held.conn.exec_driver_sql(statement, binds)
                shaped = shape_execute_result(result, self._max_rows, row_mode)
                if shaped is None:
                    raise RuntimeError(f'query exceeded max_rows={self._max_rows}')
                return shaped
            finally:
                held.last_used = self._clock()

    def commit(self, session_id: str) -> None:
        """Commit the transaction and release the connection."""
        self._finalize(session_id, commit=True)

    def rollback(self, session_id: str) -> None:
        """Rollback the transaction and release the connection."""
        self._finalize(session_id, commit=False)

    def reap_idle(self) -> int:
        """Rollback+close sessions idle past idle_timeout; return count reaped.

        Sessions that are in-flight (their per-session lock is currently held by
        an execute/commit/rollback) are skipped, not blocked on.
        """
        now = self._clock()
        with self._registry_lock:
            candidates = [(sid, h) for sid, h in self._sessions.items() if now - h.last_used > self._idle_timeout]
        reaped = 0
        for sid, held in candidates:
            if not held.lock.acquire(blocking=False):
                continue  # in-flight; leave it for a later sweep
            try:
                if self._drop(sid, held, commit=False):
                    reaped += 1
            finally:
                held.lock.release()
        return reaped

    def _ensure_sweeper(self) -> None:
        """Start the background idle sweeper once, on the first begin().

        reap_idle() otherwise runs only from begin(), so a node that goes quiet
        never sweeps: a client that starts a transaction and then disappears
        leaves its pooled connection — and every row lock it holds — checked out
        indefinitely, which blocks other clients of that database, not just this
        node. Started lazily because a registry with no sessions has nothing to
        sweep, and retired by close_all().
        """
        with self._sweeper_lock:
            if self._sweeper is not None:
                return
            self._sweeper = threading.Thread(
                target=self._sweep_loop,
                name='tx-registry-reaper',
                daemon=True,
            )
            self._sweeper.start()

    def _sweep_loop(self) -> None:
        """Reap idle sessions until close_all() sets the stop event."""
        interval = max(1.0, self._idle_timeout / 4)
        while not self._stop.wait(interval):
            try:
                self.reap_idle()
            except Exception:
                # A failed sweep must never retire the thread; the next tick
                # retries, and close_all() remains the hard backstop.
                pass

    def close_all(self) -> None:
        """Rollback+close every session, and retire the sweeper (for endGlobal)."""
        self._stop.set()
        # Retire the sweeper before the loop below. A session it is reaping stays
        # registered until closed (see _drop), so the loop would wait for it on
        # held.lock anyway; the join also keeps it from starting another sweep.
        # Read under the lock _ensure_sweeper() starts it under: an assigned but
        # not-yet-started thread would make join() raise RuntimeError.
        with self._sweeper_lock:
            sweeper = self._sweeper
        if sweeper is not None and sweeper is not threading.current_thread():
            sweeper.join(timeout=_SWEEPER_JOIN_TIMEOUT)
        with self._registry_lock:
            items = list(self._sessions.items())
        for sid, held in items:
            with held.lock:
                self._drop(sid, held, commit=False)

    @staticmethod
    def _handle_savepoint(held: _Held, m: re.Match) -> None:
        """Map savepoint statements onto SQLAlchemy nested transactions.

        Raw SAVEPOINT SQL cannot recover a connection after a DBAPI error
        (SQLAlchemy raises PendingRollbackError); ``begin_nested()`` is the
        supported path. Matches Postgres semantics: RELEASE destroys the target
        and every later savepoint; ROLLBACK TO destroys later savepoints but
        KEEPS the target re-rollbackable (the rolled-back SQLAlchemy object is
        inactive, so the target is re-minted via a fresh ``begin_nested()``).
        """
        name = m.group('name').lower()
        if m.group('sp'):
            held.savepoints.append((name, held.conn.begin_nested()))
            return
        for i in range(len(held.savepoints) - 1, -1, -1):
            if held.savepoints[i][0] == name:
                is_release = bool(m.group('rel'))
                # Resolve BEFORE deleting: if a commit/rollback raises mid-unwind,
                # unresolved entries stay on the stack for _drop() to clean up.
                for j in range(len(held.savepoints) - 1, i - 1, -1):
                    sp = held.savepoints[j][1]
                    if sp.is_active:
                        sp.commit() if is_release else sp.rollback()
                    del held.savepoints[j]
                if not is_release:
                    held.savepoints.append((name, held.conn.begin_nested()))
                return
        raise ValueError(f'unknown savepoint: {name}')

    def _require(self, session_id: str) -> _Held:
        with self._registry_lock:
            held = self._sessions.get(session_id)
            if held is None:
                raise KeyError(session_id)
            return held

    def _finalize(self, session_id: str, *, commit: bool) -> None:
        held = self._require(session_id)
        with held.lock:
            if not self._drop(session_id, held, commit=commit):
                raise KeyError(session_id)

    def _drop(self, session_id: str, held: _Held, *, commit: bool) -> bool:
        """Finalise the session's transaction, then remove it from the registry.

        Caller MUST hold ``held.lock``. Returns False if the session was already
        removed by a concurrent finalise/reap.

        The session stays registered until its connection is closed, so anyone
        who finds it there (close_all, a waiting execute) blocks on ``held.lock``
        until the finalise is over, on whichever thread it runs. Removing it
        first made an in-flight commit/rollback invisible to close_all().
        """
        with self._registry_lock:
            if self._sessions.get(session_id) is not held:
                return False
        aborted = commit and _transaction_aborted(held.conn)
        if aborted:
            commit = False  # unwind as a rollback, then tell the caller
        try:
            for _, sp in reversed(held.savepoints):
                if sp.is_active:
                    sp.commit() if commit else sp.rollback()
            held.savepoints.clear()
            held.trans.commit() if commit else held.trans.rollback()
            if aborted:
                raise TransactionAbortedError(
                    'commit refused: an earlier statement failed and aborted this transaction. '
                    'It has been rolled back and the session is closed; no changes were committed.'
                )
        finally:
            try:
                held.conn.close()
            finally:
                with self._registry_lock:
                    if self._sessions.get(session_id) is held:
                        del self._sessions[session_id]
        return True
