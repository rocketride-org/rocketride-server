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
What the doors service and its three backends share.

The service (:mod:`ai.doors.service`) owns the wire, the handles and
the order of one handle's operations; a backend (:mod:`.database`,
:mod:`.vector`, :mod:`.graph`) owns one handle's connection to one target and
runs its operations. A backend is built and called on the service's worker
pool, never on its event loop, and never sees two operations of one handle at
once (the service runs them in order).

A target (:class:`Target`) is a physical database the server picked for a
resolved scope (§7.3): its DSN, as a SQLAlchemy URL, never leaves the server
process and is never logged.

A refusal or a database failure is raised as :class:`DoorRefusal` or
:class:`DoorQueryFailure`; the service answers it as the error reply of the
interface (§2), whose ``class`` and ``kind``
the node's rocketlib maps to its own exceptions. Neither ever carries a
statement, a DSN, a password, or the server's address, port, role or database
name (a connect failure is a fixed sentence). The database's own message can
quote a value the node itself bound (Postgres words a type error that way):
that value is the node's own, and the door promises no more.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Protocol, Tuple

# ==== The three doors ========================================================

#: The doors a handle opens, as ``door.open`` names them.
DOORS = ('database', 'vector', 'graph')

#: Each door's command prefix on the data channel, and its operations (its backend's own table): a node's
#: ``self.database.read`` is the channel command ``db.read``, as ``self.state.get`` is ``state.get``.
COMMAND_PREFIX = {'database': 'db', 'vector': 'vec', 'graph': 'graph'}
OPERATIONS = {
    'database': ('begin', 'commit', 'execute', 'explain', 'read', 'rollback', 'schema'),
    'vector': (
        'begin',
        'commit',
        'delete',
        'drop',
        'ensure',
        'get',
        'hybrid',
        'info',
        'keyword',
        'list',
        'paths',
        'render',
        'rollback',
        'search',
        'set_deleted',
        'upsert',
    ),
    'graph': ('ensure', 'explain', 'graphs', 'info', 'query', 'schema'),
}
#: Opening and closing a handle of any of the three.
COMMAND_OPEN = 'door.open'
COMMAND_CLOSE = 'door.close'


def door_commands() -> Tuple[str, ...]:
    """Every channel command of the database, vector and graph doors."""
    names = [COMMAND_OPEN, COMMAND_CLOSE]
    for door in DOORS:
        names += [f'{COMMAND_PREFIX[door]}.{op}' for op in OPERATIONS[door]]
    return tuple(names)


#: The two dialects a target speaks.
DIALECTS = ('postgresql', 'sqlite')

# ==== The kinds of a database failure (interface §1.1) ========================

#: A statement the database refused; the message as ``format_db_error`` writes it.
KIND_QUERY = 'query'
#: A failed statement left the open transaction unrecoverable, or a failure ended the transaction and the handle
#: takes no statement until a rollback, a commit or a begin acknowledges it (``db_connection.TransactionAbortedError``).
KIND_ABORTED = 'aborted'
#: A commit of an aborted transaction, or of one a failure ended: rolled back instead
#: (``db_connection.AbortedCommitError``).
KIND_ABORTED_COMMIT = 'aborted_commit'
#: The transaction is gone and nothing of it was committed (``db_connection.TransactionNotCommittedError``).
KIND_NOT_COMMITTED = 'not_committed'
#: The transaction ended without its commit; some of it may be committed (``db_connection.TransactionLostError``).
KIND_LOST = 'lost'
#: A commit or rollback with no transaction open (``db_connection.NoTransactionOpenError``).
KIND_NO_TRANSACTION = 'no_transaction'
#: A commit or rollback with no transaction open, while work of the handle's last one may be in the database
#: (``db_connection.PipeConnection.finish``'s plain ``ValueError``; nothing can be said to be uncommitted).
KIND_NO_TRANSACTION_WORK = 'no_transaction_work'
#: A generated query while the transaction is open (``db_connection.GeneratedQueryInTransactionError``).
KIND_GENERATED_IN_TRANSACTION = 'generated_in_transaction'
#: A result over its row cap or MAX_REPLY_BYTES (16 MiB); its unit rolled back.
KIND_OVERFLOW = 'overflow'
#: A statement over its timeout; its unit rolled back.
KIND_TIMEOUT = 'timeout'

#: Every kind a failure may carry.
#: No longer sent: the kind of a request that waited out its turn for a worker and never ran, before the
#: doors moved onto the task's connection. Kept because rocketlib and the database nodes still name it.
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
    KIND_BUSY,
)

# ==== Limits (§7.2) ==========================================================
#
# Each limit is one constant here, and each overflow is refused in words that
# name the limit and its value, never cut silently. Several sit below what a
# node accepted before the doors; each is a change to one line here. There is no
# cap on open transactions of its own: a transaction lives on a handle, and
# handles are capped (service.MAX_BINDING_HANDLES, MAX_INSTANCE_HANDLES). The
# graph door's timeout ceiling is graph.MAX_GRAPH_TIMEOUT, the same 30 seconds.

#: Rows a result may hold at most (``DEFAULT_MAX_EXECUTE_ROWS``, C15); a larger ``maxRows`` is an overflow.
MAX_ROWS = 25000

#: Bytes one door reply holds at most: its body as JSON. A larger result is refused in words.
MAX_REPLY_BYTES = 16 * 1024 * 1024

#: Bytes one door request holds at most: its arguments as JSON (a binary payload is held to one channel chunk by the
#: channel itself). A larger request is refused in words and nothing of it runs. A write carries its data in the
#: request (a vector upsert's chunks with their embeddings, an INSERT's rows): at 1 MiB, the limit before this one, a
#: batch of about a hundred 1536-dimension chunks was refused whole. The door nodes read this constant and keep
#: every request they build under it (rocketride_vector's upsert slices, the insert lane's INSERTs).
MAX_REQUEST_BYTES = 16 * 1024 * 1024


def reply_bytes(body: Any) -> int:
    """
    The size of a reply's body, as it is held to :data:`MAX_REPLY_BYTES`: its compact JSON, in UTF-8.

    The one measure of a reply. The service measures every reply with it, and a backend measures a result with it
    before the result's unit commits, so the service never refuses a result whose write a backend has already
    committed. (They measured differently before: a backend its rows as UTF-8, the service the whole body with
    every non-ASCII character escaped, so a write returning non-ASCII text could commit and then be answered as an
    overflow.)

    Args:
        body: The reply's body, or a part of one.

    Returns:
        The bytes.
    """
    return len(json.dumps(body, separators=(',', ':'), ensure_ascii=False, default=str).encode('utf-8'))


#: Seconds a door operation may run: the database ends its statement there.
OPERATION_SECONDS = 30.0

# Whether this server is the hosted one, as the doors' start says (None: never said)
_HOSTED: Optional[bool] = None


def set_hosted(hosted: Optional[bool]) -> None:
    """Say whether this server is the hosted one; None unsays it, and the hosted rule applies (it fails closed)."""
    global _HOSTED
    _HOSTED = None if hosted is None else bool(hosted)


def hosted_rule() -> bool:
    """Whether the hosted server's TLS rule applies: unless the server said it is one's own."""
    return _HOSTED is not False


#: The file :func:`_system_roots_file` wrote, or '' before its first call
_roots_file = ''


def _system_roots_file() -> str:
    """
    A file of the system's roots for libpq, one per server process, written anew when it no longer holds them.

    A file, not ``sslrootcert=system``: see :func:`ai.common.database.tls._root_certificates`.
    """
    import atexit

    from ai.common.database.tls import pem_file
    from ai.common.utils.outbound import _remove_quietly
    from ai.credentials.trust import system_roots_pem

    global _roots_file
    roots = system_roots_pem()
    try:
        # Read back, not only looked for: the temp directory is anyone's to clean and to write in
        with open(_roots_file, encoding='utf-8') as written:
            if written.read() == roots:
                return _roots_file
    except (OSError, UnicodeDecodeError):
        pass
    _roots_file = pem_file(roots, prefix='rr-door-')
    atexit.register(_remove_quietly, _roots_file)
    return _roots_file


def pg_connect_args(host: str) -> Dict[str, str]:
    """
    The TLS arguments a door's PostgreSQL connection adds to its target's own.

    On the hosted server a database at a public address is reached over ``verify-full`` TLS only, whatever its
    URL's sslmode, its certificate checked against the operator's CA file (``RR_OUTBOUND_CA_FILE``) when there is
    one and the system's roots otherwise. A loopback or private address, and any address on a server of one's own,
    connects as its URL says.

    Args:
        host: The target's host name or address.

    Returns:
        ``{}``, or ``{'sslmode': 'verify-full', 'sslrootcert': ...}``.
    """
    import ipaddress
    import os
    import socket

    if not hosted_rule() or not host or host.startswith('/'):
        return {}
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        # A name that does not resolve is not known to be private: the rule applies
        addresses = {'8.8.8.8'}
    if not any(ipaddress.ip_address(address.split('%')[0]).is_global for address in addresses):
        return {}
    return {
        'sslmode': 'verify-full',
        'sslrootcert': os.environ.get('RR_OUTBOUND_CA_FILE', '').strip() or _system_roots_file(),
    }


#: Bytes one SQLite value may hold (``sqlite_guard``); a reply is held to :data:`MAX_REPLY_BYTES` besides.
MAX_RESULT_BYTES = 64 * 1024 * 1024


# ==== Errors =================================================================


class DoorRefusal(Exception):
    """
    A refusal for the user: a scope, an authorization, a limit, a door this server does not serve.

    The message is a sentence the node shows as it is (rocketlib ``DoorRefused``).
    """


class DoorConnectFailure(DoorRefusal):
    """
    The target could not be reached or logged in to (a connect or login failure).

    Its message is a fixed sentence: never the driver's text, which names the
    host, its address, the port, the role and the database. The listener
    drops the target's cached DSN on it, so a rotated password or a moved
    database is resolved again on the next open, never retried stale.

    Attributes:
        handle_intact: True when the failed connect was not the handle's own
            (a database cursor's connection of its own): the listener then
            drops the DSN but keeps the handle and any transaction on it.
            False: the handle's connection failed.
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
    No longer raised: the refusal of the byte pool the doors had before they moved onto the task's connection.

    The pool and its module are gone; a result that does not fit a reply is a
    :class:`DoorQueryFailure` of kind ``overflow``. The class and its ``memory``
    error class stay because rocketlib still maps the class to ``DoorMemoryError``.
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
        org_id: The org the target is in; the byte pool's org party. The
            listener sets ``control/<control id>`` in its place
            when the scope names no org, so the party is never empty.
        person: Who the binding acts for, beside :attr:`org_id`, as a kinded
            id: ``user/<id>`` (the caller, a scoped key or delegated token
            being its own user; or a person's callerless run's owner),
            ``team/<tid>`` or ``org/<oid>`` (a team's or an org's
            deployment, which has no person), else ``control/<id>``
            (``service.door_person``). The byte pool caps each person, so one
            person acting in many orgs gets one cap. ''
            only for a target built with none (a test); the gate
            then names its own.
        owner: The pipeline's owner, as a kinded id: the control's owner,
            ``user/<id>``, ``team/<tid>`` or ``org/<oid>`` by its owner type,
            else ``control/<id>`` (``service.door_owner``). The byte pool caps
            each owner too, so one pipeline called from
            many orgs is bounded as one. '' only for a target built with
            none; the gate then names its own.
        dialect: ``postgresql`` or ``sqlite``.
        url: The SQLAlchemy URL the backend connects with; never logged,
            never sent, hidden from ``repr``.
        holder: The binding a handle's backend is built for, ``<engine>:<correlationId>``
            (the listener sets it on the target it builds a backend with), '' for none:
            what the handle caps count by (:attr:`slot_key`).
    """

    key: str
    kind: str
    owner_id: str
    org_id: str
    dialect: str
    url: str = field(repr=False)
    holder: str = ''
    person: str = ''
    owner: str = ''

    @property
    def slot_key(self) -> str:
        """
        What a binding's handles (``service.MAX_BINDING_HANDLES``) are counted by.

        The binding (:attr:`holder`), so one pipe's transactions are bounded
        and no other pipe of the org shares that bound;
        the target's key only for a backend built with no binding.
        """
        return f'binding:{self.holder}' if self.holder else self.key


# ==== A backend ==============================================================


class Backend(Protocol):
    """
    One handle's connection to one target, for one door.

    Built with ``Backend(target)`` on the worker pool (it may connect at once
    or on its first operation), called only on the worker pool, one
    operation at a time.
    """

    #: The target's dialect, answered to ``door.open``.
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
            fits one reply; the backend returns the whole result,
            already within :data:`MAX_ROWS` and :data:`MAX_REPLY_BYTES`.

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
        Interrupt the operation running on the handle, from any thread.

        Thread-safe, callable while :meth:`call` runs on a worker, idempotent,
        never raises; a backend with nothing running does nothing. The
        driver's own cancel first (psycopg2's ``connection.cancel()``, the
        graph and vector drivers' equivalent); then, if the operation has not
        returned soon after, the operation's socket is
        closed under it, so its blocked call returns. The connection it ran on
        is unusable after that: the gateway closes the backend (rolling back)
        and the handle's next operation opens a new one, or the handle ends.

        The gateway calls it on a thread of its own (it may block for the
        grace), when an operation passes its deadline (the watchdog) and when
        a handle closes under a running operation (``door.close``, the
        binding's end, the engine's end, the listener's stop).
        """
        ...


__all__ = [
    'DIALECTS',
    'DOORS',
    'KINDS',
    'KIND_ABORTED',
    'KIND_BUSY',
    'KIND_ABORTED_COMMIT',
    'KIND_GENERATED_IN_TRANSACTION',
    'KIND_LOST',
    'KIND_NOT_COMMITTED',
    'KIND_NO_TRANSACTION',
    'KIND_NO_TRANSACTION_WORK',
    'KIND_OVERFLOW',
    'KIND_QUERY',
    'KIND_TIMEOUT',
    'MAX_REPLY_BYTES',
    'MAX_REQUEST_BYTES',
    'MAX_RESULT_BYTES',
    'OPERATION_SECONDS',
    'MAX_ROWS',
    'Backend',
    'DoorConnectFailure',
    'DoorMemoryFailure',
    'DoorQueryFailure',
    'DoorRefusal',
    'Target',
    'hosted_rule',
    'pg_connect_args',
    'reply_bytes',
    'set_hosted',
]
