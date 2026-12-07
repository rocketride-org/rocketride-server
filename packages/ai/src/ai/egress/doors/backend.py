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

"""
What the doors listener and its three backends share (R7, plan Appendix K §7.2).

The listener (:mod:`ai.egress.doors.service`) owns the wire, the handles and
the order of one handle's operations; a backend (:mod:`.database`,
:mod:`.vector`, :mod:`.graph`) owns one handle's connection to one target and
runs its operations. A backend is built and called on the listener's worker
pool, never on its event loop, and never sees two operations of one handle at
once (the listener runs them in order).

A target (:class:`Target`) is a physical database the server picked for a
resolved scope (§7.3): its DSN, as a SQLAlchemy URL, never leaves the server
process and is never logged.

A refusal or a database failure is raised as :class:`DoorRefusal` or
:class:`DoorQueryFailure`; the listener answers it as the error reply of the
interface (``C:\\tmp\\r7-doors-interface.md`` §2), whose ``class`` and ``kind``
the node's rocketlib maps to its own exceptions. Neither ever carries a
statement, a DSN, a password, or the server's address, port, role or database
name (a connect failure is a fixed sentence). The database's own message can
quote a value the node itself bound (Postgres words a type error that way):
that value is the node's own, and the door promises no more (review A16).
"""

from __future__ import annotations

import inspect
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Set, Tuple

# ==== The three doors ========================================================

#: The doors a handle opens, as ``gw.open`` names them.
DOORS = ('database', 'vector', 'graph')

#: The two dialects a target speaks.
DIALECTS = ('postgresql', 'sqlite')

# ==== The kinds of a database failure (interface §1.1) ========================

#: A statement the database refused; the message as ``format_db_error`` writes it.
KIND_QUERY = 'query'
#: A failed statement left the open transaction unrecoverable (R10 ``TransactionAbortedError``).
KIND_ABORTED = 'aborted'
#: A commit of an aborted transaction: rolled back instead (R10 ``AbortedCommitError``).
KIND_ABORTED_COMMIT = 'aborted_commit'
#: The transaction is gone and nothing of it was committed (R10 ``TransactionNotCommittedError``).
KIND_NOT_COMMITTED = 'not_committed'
#: The transaction ended without its commit; some of it may be committed (R10 ``TransactionLostError``).
KIND_LOST = 'lost'
#: A commit or rollback with no transaction open (R10 ``NoTransactionOpenError``).
KIND_NO_TRANSACTION = 'no_transaction'
#: A commit or rollback with no transaction open, while work of the handle's last one may be in the database
#: (R10 ``PipeConnection.finish``'s plain ``ValueError``; nothing can be said to be uncommitted).
KIND_NO_TRANSACTION_WORK = 'no_transaction_work'
#: A generated query while the transaction is open (R10 ``GeneratedQueryInTransactionError``).
KIND_GENERATED_IN_TRANSACTION = 'generated_in_transaction'
#: A result over its row cap or 64 MiB; its unit rolled back.
KIND_OVERFLOW = 'overflow'
#: A statement over its timeout; its unit rolled back.
KIND_TIMEOUT = 'timeout'
#: A database cursor that is no more: never opened on this handle, closed, read to its end, past
#: ``MAX_CURSOR_SECONDS``, closed with its handle, or failed while reading. The words say which.
KIND_CURSOR_GONE = 'cursor_gone'

#: Every kind a failure may carry.
#: A request that waited its whole timeout for one of the doors' workers and never ran (its engine at
#: MAX_ENGINE_OPERATIONS; a commit, at MAX_ENGINE_COMMITS of the commit pool): nothing it asked for happened, and
#: NOTHING about the handle's transaction changed, so a commit answered busy did not commit. The node's door must
#: not read it as ending a transaction (review N1, N4). Rollbacks and closes never wait.
KIND_BUSY = 'busy'

KINDS = (
    KIND_QUERY,
    KIND_ABORTED,
    KIND_ABORTED_COMMIT,
    KIND_NOT_COMMITTED,
    KIND_LOST,
    KIND_NO_TRANSACTION,
    KIND_NO_TRANSACTION_WORK,
    KIND_GENERATED_IN_TRANSACTION,
    KIND_OVERFLOW,
    KIND_TIMEOUT,
    KIND_CURSOR_GONE,
    KIND_BUSY,
)

# ==== Limits (§7.2) ==========================================================
#
# Each limit is one constant here, and each overflow is refused in words that
# name the limit and its value, never cut silently. Several sit below what a
# node accepted before the doors (Status put them to Rod as one question,
# 2026-12-04); each answer is a change to one line here. The open-transaction
# cap (C13) is database.MAX_OPEN_TRANSACTIONS; the graph door's own timeout
# ceiling is graph.MAX_GRAPH_TIMEOUT (600, rocketride_graph's maximum).

#: Rows a result may hold at most (``DEFAULT_MAX_EXECUTE_ROWS``, C15); a larger ``maxRows`` is an overflow.
MAX_ROWS = 25000

#: Bytes one result may hold (C15); past it the result fails as an overflow and its unit is rolled back.
MAX_RESULT_BYTES = 64 * 1024 * 1024

#: A row this large or larger, received whole on a connection, has it dropped once its operation ends
#: (Doors Audit, H2 on 327). libpq's input buffer doubles to hold the largest single message a connection
#: receives and never shrinks while the connection lives: a 35 MB agtype value left a 64 MiB buffer behind on
#: an idle handle, which the byte pool never counted. The graph and vector doors receive a row whole (the
#: database door's chunk guard never lets one message pass a part's size), so a connection that received a
#: row past this is closed and the next operation reconnects. Below it a connection keeps at most twice
#: this, 2 MiB, which needs no reconnect.
DROP_CONNECTION_AFTER_ROW_BYTES = 1024 * 1024

#: libpq's input buffer at its start (``PQ_BUFFER_SIZE`` in libpq-int.h, 16 KiB); it doubles from there.
LIBPQ_BUFFER_START = 16 * 1024


def forget_frames(error: BaseException) -> None:
    """
    Clear the finished frames a failure's traceback keeps, once the door is done with the failure.

    A traceback keeps every frame the failure passed through, with their
    locals, which can be rows the door read. The door calls this when it has
    answered a failure (the listener's answer, the probe) and wherever it
    handles a driver's or the database layer's failure and carries on (a
    rollback, a close, a retry), so those frames and what they hold are freed
    at once, whatever else still refers to the failure. The frames of plain
    functions in the failure and in its causes are cleared. A frame still
    running refuses to clear and is left; so is a coroutine's or a
    generator's, since clearing one that is only suspended would close it.

    Args:
        error: The failure the door is done with.
    """
    suspendable = (
        inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR | inspect.CO_ITERABLE_COROUTINE
    )
    seen: Set[int] = set()
    pending: List[Optional[BaseException]] = [error]
    while pending:
        failure = pending.pop()
        if failure is None or id(failure) in seen:
            continue
        seen.add(id(failure))
        tb: Optional[types.TracebackType] = failure.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            if not frame.f_code.co_flags & suspendable:
                try:
                    frame.clear()
                except RuntimeError:
                    # Still running (the answer's own frame, a worker thread's loop)
                    pass
            tb = tb.tb_next
        pending.extend((failure.__cause__, failure.__context__))


def wire_length(values: Any) -> int:
    """
    At least the bytes a row's values took as one protocol message, read without copying any value.

    A text value counts its characters, or four bytes a character when it holds one past ASCII (UTF-8's
    widest, so never less than the wire); bytes count themselves; anything else (a number, a boolean, a NULL)
    a few bytes.

    Args:
        values: The row's values, as the driver gave them.

    Returns:
        The bytes, an upper bound.
    """
    total = 0
    for value in values:
        if value.__class__ is str:
            total += len(value) if value.isascii() else 4 * len(value)
        elif isinstance(value, (bytes, bytearray, memoryview)):
            total += len(value)
        else:
            total += 16
    return total


def retained_buffer(largest: int) -> int:
    """
    The bytes libpq's input buffer keeps after receiving a message of ``largest`` bytes.

    It starts at :data:`LIBPQ_BUFFER_START` and doubles until the message and its header fit: the next power
    of two at or above it.

    Args:
        largest: The largest message's bytes (:func:`wire_length` of its row).

    Returns:
        The buffer's bytes.
    """
    size = LIBPQ_BUFFER_START
    while size < largest + 1024:
        size *= 2
    return size


#: The longest statement timeout a ``read`` (and an ``explain``) may ask for, in seconds.
MAX_TIMEOUT = 300.0

#: The longest statement timeout an ``execute`` may ask for, in seconds: the execute ceiling, while
#: :data:`WRITE_DEADLINE` names one; the commit's own bound (``database.COMMIT_TIMEOUT``) and the longest an
#: operation waits for a worker.
MAX_EXECUTE_TIMEOUT = 300.0

#: The door's own deadline on a WRITE: every database ``execute`` (the execute path, as against the read-only path
#: of read, explain, cursor and schema; the door does not read a statement's text to judge whether it writes, as
#: R10 does not: a SELECT can call a function that writes), but an execute of a bare COMMIT, END, ROLLBACK or ABORT,
#: which is the door's commit or rollback and keeps its own. None (Rod's decisions item 4 (c), 2026-12-05): no
#: deadline of the door's own, no watchdog, and the node's own ``timeout`` sent as its statement timeout, held to
#: nothing of the door's (300 s when the node names none, as before). A write lives as long as its request: its
#: binding's end, its engine's end, ``gw.close`` and the request's own end cancel it (``Backend.cancel``). A
#: number gives a write what every other operation has: its timeout held to it, one deadline across its statements,
#: and the watchdog.
WRITE_DEADLINE: Optional[float] = None

#: The whole life of a database cursor from its open, in seconds: the pooler's ``idle_transaction_timeout``
#: (Rod's decisions item 7 (a)). Past it the cursor is closed, and its next fetch answers ``cursor_gone`` naming
#: this bound; no fetch runs past it, and on PostgreSQL its transaction may sit idle only until it
#: (``idle_in_transaction_session_timeout``), so it ends on the server even if no fetch or close ever comes.
MAX_CURSOR_SECONDS = 600.0

#: Database cursors one handle may hold open at once; a second open is refused.
MAX_OPEN_CURSORS_PER_HANDLE = 1

#: Seconds :meth:`Backend.cancel` waits, after the driver's own cancel, for the running operation to return before it
#: closes the operation's socket under it (the gateway's watchdog and closes, review HIGH 1).
CANCEL_GRACE_SECONDS = 2.0


# ==== Errors =================================================================


class DoorRefusal(Exception):
    """
    A refusal for the user: a scope, an authorization, a limit, a door this server does not serve.

    The message is a sentence the node shows as it is (rocketlib ``DoorRefused``).
    """


class DoorConnectFailure(DoorRefusal):
    """
    The target could not be reached or logged in to (a connect or login failure, review A6).

    Its message is a fixed sentence: never the driver's text, which names the
    host, its address, the port, the role and the database. The listener
    drops the target's cached DSN on it, so a rotated password or a moved
    database is resolved again on the next open, never retried stale.

    Attributes:
        handle_intact: True when the failed connect was not the handle's own
            (a database cursor's connection of its own): the listener then
            drops the DSN but keeps the handle and any transaction on it
            (review A6's follow-up). False: the handle's connection failed.
    """

    def __init__(self, message: str, *, handle_intact: bool = False) -> None:
        """
        Name the failure.

        Args:
            message: The fixed sentence.
            handle_intact: Whether the handle's own connection is untouched.
        """
        super().__init__(message)
        self.handle_intact = handle_intact


class DoorTargetMissing(DoorConnectFailure):
    """
    A probe's SQLite file is not there (review E15/P5): never created, or removed after the probe looked.

    A probe opens a SQLite file only if it is there (:func:`sqlite_probe_uri`),
    so this is what its open answers instead of creating the file. Never
    raised for a run's target, whose first open creates its file.
    """

    def __init__(self) -> None:
        """Name the failure in fixed words: never the file's path."""
        super().__init__('the database file is not there: the first run that uses this door creates it')


class DoorQueryFailure(Exception):
    """
    The database refused an operation, or the operation's own bound refused it.

    Attributes:
        kind: One of :data:`KINDS`.
        error_class: The ``class`` of the listener's error reply (interface §2): ``query``.
    """

    error_class = 'query'

    def __init__(self, kind: str, message: str) -> None:
        """
        Name the failure.

        Args:
            kind: One of :data:`KINDS`.
            message: The database's own message, with no statement, value, DSN or password.
        """
        super().__init__(message)
        self.kind = kind

    def reworded(self, message: str, kind: Optional[str] = None) -> 'DoorQueryFailure':
        """
        The same failure in other words: its class (a memory refusal stays one) and its kind, unless ``kind`` names another.

        Args:
            message: The new words.
            kind: Another kind; None keeps this one's.

        Returns:
            A new failure of this one's class.
        """
        return type(self)(self.kind if kind is None else kind, message)


class DoorMemoryFailure(DoorQueryFailure):
    """
    A refusal the doors' byte pool caused (327, :mod:`.memory`): temporary, so the node may ask again.

    Answered with ``class`` ``memory`` (rocketlib ``DoorMemoryError``, a
    ``DoorQueryError``), its kind exactly what it says of where the node
    stands (``busy``, ``timeout``, ``aborted``, ``cursor_gone``); parked
    pages the pool could not hold carry none (``service.PARKED_MEMORY_REFUSAL``).
    Its words name the limit that held it (:func:`.memory.short_of`).
    """

    error_class = 'memory'

    def __init__(self, kind: Optional[str], message: str) -> None:
        """
        Name the refusal.

        Args:
            kind: One of :data:`KINDS`; None for parked pages, whose operation ran (no kind fits).
            message: The words, naming the limit that held it.
        """
        super().__init__(kind, message)  # type: ignore[arg-type]


# ==== The target =============================================================


@dataclass(frozen=True)
class Target:
    """
    The physical database one handle reaches (§7.3).

    Attributes:
        key: The target's identity, kind-qualified and org-qualified
            (``user:<oid>:<uid>``, ``team:<tid>``, ``<oid>``; on OSS the
            file's path): what the caches and the DSN cache key on.
        kind: ``user``, ``team`` or ``org``.
        owner_id: The user, team or org id.
        org_id: The org the target is in; the byte pool's org party (327,
            Round 4). The listener sets ``control/<control id>`` in its place
            when the scope names no org, so the party is never empty.
        person: Who the binding acts for, beside :attr:`org_id`, as a kinded
            id: ``user/<id>`` (the caller, a scoped key or delegated token
            being its own user; or a person's callerless run's owner),
            ``team/<tid>`` or ``org/<oid>`` (a team's or an org's
            deployment, which has no person), else ``control/<id>``
            (``service.door_person``). The byte pool caps each person (327,
            Round 4), so one person acting in many orgs gets one cap. ''
            only for a target built with none (a probe, a test); the gate
            then names its own.
        owner: The pipeline's owner, as a kinded id: the control's owner,
            ``user/<id>``, ``team/<tid>`` or ``org/<oid>`` by its owner type,
            else ``control/<id>`` (``service.door_owner``). The byte pool caps
            each owner too (327, Round 4, M2), so one pipeline called from
            many orgs is bounded as one. '' only for a target built with
            none; the gate then names its own.
        dialect: ``postgresql`` or ``sqlite``.
        url: The SQLAlchemy URL the backend connects with; never logged,
            never sent, hidden from ``repr``.
        holder: The binding a handle's backend is built for, ``<engine>:<correlationId>``
            (the listener sets it on the target it builds a backend with), '' for none:
            what the open-transaction slots count by (:attr:`slot_key`, reviews HIGH 2, 14).
        probe: True for the on-demand probe's target (review E15/P5), which
            creates and changes nothing: a SQLite file is opened only if it
            is there (:func:`sqlite_probe_uri`) and its journal mode is
            left as it is. A PostgreSQL target is opened as for a run: its
            connect never creates a database.
    """

    key: str
    kind: str
    owner_id: str
    org_id: str
    dialect: str
    url: str = field(repr=False)
    holder: str = ''
    probe: bool = False
    person: str = ''
    owner: str = ''

    @property
    def slot_key(self) -> str:
        """
        What the open-transaction slots (C13, ``database.MAX_OPEN_TRANSACTIONS``) are counted by.

        The binding (:attr:`holder`), so one pipe's transactions are bounded
        and no other pipe of the org shares that bound (reviews HIGH 2, 14);
        the target's key only for a backend built with no binding (a probe).
        """
        return f'binding:{self.holder}' if self.holder else self.key


def sqlite_probe_uri(path: str) -> str:
    """
    The URI a probe opens a SQLite file by: ``mode=rw``, which never creates the file (review E15/P5).

    Not ``mode=ro``: a read-only connection to a WAL database cannot remove
    the ``-wal`` and ``-shm`` files it opens, so it would leave two files
    behind; a read-write one removes them when it closes, as a run's does.
    The probe only reads, and sets no journal mode.

    Args:
        path: The file's path.

    Returns:
        A ``file:`` URI, opened with ``uri=True``.
    """
    return Path(path).absolute().as_uri() + '?mode=rw'


# ==== A backend ==============================================================


class Backend(Protocol):
    """
    One handle's connection to one target, for one door.

    Built with ``Backend(target)`` on the worker pool (it may connect at once
    or on its first operation), called only on the worker pool, one
    operation at a time.
    """

    #: The target's dialect, answered to ``gw.open``.
    dialect: str

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction is open on the handle (the database door's; always False on the others)."""
        ...

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one operation.

        Args:
            op: The operation, as the command names it after ``gw.<door>.``
                (``execute``, ``search``, ``query`` ...).
            args: The request's arguments, camelCase as on the wire, the
                handle and correlationId removed.
            data: The request's binary payload, if any.

        Returns:
            The reply body and its binary payload. A body holding ``rows``
            is paged by the listener; the backend returns the whole result,
            already within :data:`MAX_ROWS` and :data:`MAX_RESULT_BYTES`.

        Raises:
            DoorRefusal: A refusal for the user.
            DoorQueryFailure: The database's failure, by kind.
            ValueError: Arguments not of the operation's shape (answered as a refusal naming the argument).
        """
        ...

    def close(self) -> None:
        """Roll back an open transaction and close the connection; idempotent, never raises."""
        ...

    def cancel(self) -> None:
        """
        Interrupt the operation running on the handle, from any thread (review HIGH 1).

        Thread-safe, callable while :meth:`call` runs on a worker, idempotent,
        never raises; a backend with nothing running does nothing. The
        driver's own cancel first (psycopg2's ``connection.cancel()``, the
        graph and vector drivers' equivalent); then, if the operation has not
        returned within :data:`CANCEL_GRACE_SECONDS`, the operation's socket is
        closed under it, so its blocked call returns. The connection it ran on
        is unusable after that: the gateway closes the backend (rolling back)
        and the handle's next operation opens a new one, or the handle ends.

        The gateway calls it on a thread of its own (it may block for the
        grace), when an operation passes its deadline (the watchdog) and when
        a handle closes under a running operation (``gw.close``, the
        binding's end, the engine's end, the listener's stop).
        """
        ...


__all__ = [
    'CANCEL_GRACE_SECONDS',
    'DIALECTS',
    'DOORS',
    'KINDS',
    'KIND_ABORTED',
    'KIND_BUSY',
    'KIND_ABORTED_COMMIT',
    'KIND_CURSOR_GONE',
    'KIND_GENERATED_IN_TRANSACTION',
    'KIND_LOST',
    'KIND_NOT_COMMITTED',
    'KIND_NO_TRANSACTION',
    'KIND_NO_TRANSACTION_WORK',
    'KIND_OVERFLOW',
    'KIND_QUERY',
    'KIND_TIMEOUT',
    'MAX_CURSOR_SECONDS',
    'MAX_EXECUTE_TIMEOUT',
    'MAX_OPEN_CURSORS_PER_HANDLE',
    'MAX_RESULT_BYTES',
    'MAX_ROWS',
    'MAX_TIMEOUT',
    'WRITE_DEADLINE',
    'Backend',
    'DoorConnectFailure',
    'DoorMemoryFailure',
    'DoorQueryFailure',
    'DoorRefusal',
    'DoorTargetMissing',
    'Target',
    'sqlite_probe_uri',
]
