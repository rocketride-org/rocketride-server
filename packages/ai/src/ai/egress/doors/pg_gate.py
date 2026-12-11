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
The doors' PostgreSQL wire gate: one bound on every byte a door's libpq reads.

libpq allocates a whole DataRow (up to 1 GiB) before the door sees its size,
and nothing inside libpq can stop that. So every door PostgreSQL connection
(database, vector, graph) goes through a gate in front of libpq:

1. **The listener.** :func:`open_gate` opens a listener on 127.0.0.1, on
   an ephemeral port, for one door connection, and returns once it is up.
   libpq connects to it with :meth:`Gate.libpq_params`: no TLS, no GSS,
   and a one-time token (``secrets.token_urlsafe(32)``) as its password,
   never the database's. Each accepted socket is its own task: the gate
   reads its startup (at most 10 KiB within 2 s), asks for a cleartext
   password and compares it with the token (``hmac.compare_digest``). A
   stranger gets a closed socket; a mismatch never burns the token. On the
   match the listener closes and the token is burned. Nothing is opened
   upstream before the match. At the connect deadline with no match the
   listener closes and the gate is dead.

   The listening socket is bound exclusively (``SO_EXCLUSIVEADDRUSE`` on
   Windows; elsewhere without ``SO_REUSEADDR``/``SO_REUSEPORT``), so no
   other socket of any user can bind the gate's own address (127.0.0.1 and
   its port) and answer the door's own libpq. Another process CAN bind the
   wildcard address on the same port (0.0.0.0:<port>),
   but a connection to 127.0.0.1 goes to the more specific bind, the gate's,
   so the wildcard listener is never the one libpq reaches. Measured on
   Windows 11 (build 10.0.26300): with another process listening on
   0.0.0.0 at the gate's port, 20 of 20 door logins reached the gate and none
   the wildcard listener (audit/test_gate_port_exclusive.py). That matters
   because libpq sends the token in clear to whoever answers on the port,
   and nothing authenticates the gate to libpq: with the exclusive bind of
   its address, only the gate can answer. At most
   :data:`MAX_LISTENER_STRANGERS` connections per listener, and
   :data:`MAX_STRANGERS` in the process, are read at once; past either, the
   oldest still being read is closed to make room, so a newly arrived
   connection (the door's own among them) is always read. A listener that
   answers ``R`` (cleartext) to a startup tells a port scan it is a gate;
   that fingerprint is accepted (it costs the scan nothing and gains it
   nothing without the token).
2. **The upstream login.** The gate logs in to the database itself with
   the login lane's pieces (:mod:`ai.egress.login.postgres`): its TLS
   policy (every sslmode, a client certificate), its SCRAM (with
   SCRAM-SHA-256-PLUS for channel_binding), MD5 and cleartext, its host
   list walk (``host_order``, ``try_next_host``, ``session_suits``). Every
   DSN parameter is honoured, passed through or refused in words at
   :func:`open_gate` (:data:`PARAMETERS`); no message or log names the DSN,
   the password, the token or a host.
3. **The relay.** Both directions on the gate thread's loop. The frontend
   (libpq) is framed by type only: its ``Q`` (and ``S``) starts a cycle,
   which takes the budget :meth:`Gate.arm` queued, or the cap when no arm
   reached it; a cycle ends at ``ReadyForQuery``. psycopg2's own bare
   ``BEGIN`` (no door is autocommit) opens a cycle with the default and
   leaves the arm queued for the statement after it (:func:`is_bare_begin`).
   What the connection holds in the byte pool is the door's to settle
   (:meth:`Gate.settle`, after each batch it consumed). Every backend
   message is framed before libpq reads a byte of it and bounded as
   :data:`LIMITS` and the cycle's budget say:

   - **DataRow** (``keep``): charged by its wire bytes against 1.5 x the
     reply bytes the door has left (the cap when unarmed), clamped so one
     operation stays under its parties' cap in the byte pool. Its column
     count is read with its header (at most :data:`MAX_COLUMNS`, else the
     session closes). The first row
     past the budget is forwarded as a row of as many NULLs as its column
     count (at most :data:`MAX_COLUMNS`, else the session closes), its body
     discarded as it streams, and the cycle is flagged ``over_cap`` before
     that row is forwarded; every later row of the cycle is discarded, never
     forwarded (sticky, :data:`MAX_NULL_ROWS`), so libpq counts fewer rows
     than the statement moved and the cycle's CommandComplete count is kept
     for the door (:meth:`Gate.flagged_count`). ``pass``: each row is
     rebuilt with every column over 1 KiB NULLed, no flag (a cycle's pass
     rows are as many as the door's FETCH asked for, each at most
     :data:`MAX_COLUMNS` x 1 KiB). Before a row's first byte is forwarded
     the gate reserves three times its length, and :data:`COLUMN_COST`
     bytes a column (libpq's own cost of one), from the byte pool
     (:mod:`.memory`); a wait past the pool's ceiling
     (``RR_DOORS_POOL_WAIT``, for every wait of the door's operation
     together: :meth:`Gate.begin_operation`) or the statement's deadline,
     the earlier, NULLs the row and flags the cycle ``memory`` (sticky too), with the
     rows forwarded whole before it counted (:meth:`Gate.flagged_rows`). A
     pass row's reservation is transient: given back at the cycle's
     ReadyForQuery. A kept row's stays until the door settles it to what it
     holds (:meth:`Gate.settle`), on a gate that ended by itself too (the
     database closed its side after the rows): the door hands it to its
     reply or gives it back, and its close gives back the rest.
   - **CopyData**: charged the same; past the budget, or a pool wait past
     its bound, the session closes.
   - **NoticeResponse**: each field kept to 8 KiB (and the whole notice to
     16 KiB); at most 64 notices and 1 MiB of them per cycle, the rest
     dropped. **ErrorResponse**: the same per-field cut, one per cycle.
     **ParameterStatus**: at most :data:`MAX_CYCLE_STATUSES` per cycle; one
     more closes the session, since a dropped report would leave libpq a
     stale setting (a quoting rule). Only a server before PostgreSQL 14 can
     reach it (it reports a setting each time it changes, so a DO block
     that sets one in a loop); from 14 a cycle carries each changed
     setting once.
   - **NotificationResponse**: dropped, every one. **BackendKeyData**:
     kept by the gate (any length) at login; libpq gets a fixed key of its
     own, unused, since a cancel goes through :meth:`Gate.cancel`.
   - **CopyBothResponse**, **FunctionCallResponse**, an authentication
     request after login, an unknown type, or a length under 4 or over
     1 GiB: the session closes.

   Runs of in-budget messages go on as one slice; headers are read with
   ``struct.unpack_from`` over a ``memoryview``.
4. **Cancel and close.** :meth:`Gate.cancel` sends a CancelRequest with the
   database's own key on a fresh connection under the same TLS policy and
   returns at once. When either side closes, the other is closed in the
   same step. :meth:`Gate.close` returns at once.

One daemon thread (``rr-doors-gate``) runs one asyncio loop for every gate
in the process, started with the first; nothing on it blocks (DNS, connect
and TLS are async, with deadlines; DNS and SCRAM's PBKDF2 run on the gate's
own daemon threads, never the loop's default executor, which the
interpreter joins at exit), and nothing ever joins it. A loop that dies
marks every gate dead and shuts its sockets: the listener's, every
connection still being read, and both sides of a session.
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import dataclasses
import functools
import hashlib
import hmac
import ipaddress
import itertools
import logging
import math
import queue
import re
import secrets
import socket
import ssl
import struct
import sys
import threading
import urllib.parse
import weakref
from typing import Any, Callable, Deque, Dict, FrozenSet, List, Optional, Set, Tuple

# The login lane's Postgres pieces, reused as they are: its TLS, its login as a client and its host walk
from ..login.lane import TARGET_SESSION_ATTRS, LoginRefused, TlsPolicy, Upstream, host_order
from ..login.postgres import (
    AUTH_CLEARTEXT,
    AUTH_OK,
    CANCEL_REQUEST,
    CHANNEL_BINDINGS,
    GSSENC_REQUEST,
    SSL_REQUEST,
    _authenticate,
    _error_response,
    _Fail,
    _hold,
    _message,
    _negotiate_tls,
    _parameters,
    _Refusal,
    _startup_message,
    _upstream_message,
    _upstream_refusal,
    session_suits,
    try_next_host,
)
from ..trust import OperatorBundleError, OperatorRoots, operator_roots, verified_context
from .backend import MAX_EXECUTE_TIMEOUT, MAX_RESULT_BYTES, DoorConnectFailure
from .charge import Charge
from .memory import LIMIT_POOL, MEMORY, DoorMemory, Holder, WaitBudget, short_of

_log = logging.getLogger(__name__)

# ==== Constants ==================================================================

#: The name of the one thread every gate's loop runs on.
GATE_THREAD = 'rr-doors-gate'

#: Bytes read from a socket per step.
CHUNK = 64 * 1024

#: A message length (its own four bytes included) under this, or over :data:`MAX_MESSAGE`, closes the session.
MIN_MESSAGE = 4

#: The longest message PostgreSQL sends (1 GiB); a longer length field closes the session.
MAX_MESSAGE = 1 << 30

#: The bound of each small backend message type: its body's bytes at most; one past it closes the session.
SMALL_MESSAGE = 64 * 1024

#: Backend message types and the most bytes of body each may have; past it the session closes. DataRow,
#: CopyData, NoticeResponse, ErrorResponse, NotificationResponse and BackendKeyData are bounded by their own
#: rules (see the module's docstring), and a type in none of these closes the session.
LIMITS: Dict[bytes, int] = {
    b'T': 1024 * 1024,  # RowDescription: 1,664 columns x a 64-byte name is about 140 KiB
    b't': 256 * 1024,  # ParameterDescription: 65,535 x 4
    b'S': SMALL_MESSAGE,  # ParameterStatus
    b'C': SMALL_MESSAGE,  # CommandComplete
    b'Z': SMALL_MESSAGE,  # ReadyForQuery
    b'I': SMALL_MESSAGE,  # EmptyQueryResponse
    b'n': SMALL_MESSAGE,  # NoData
    b'1': SMALL_MESSAGE,  # ParseComplete
    b'2': SMALL_MESSAGE,  # BindComplete
    b'3': SMALL_MESSAGE,  # CloseComplete
    b's': SMALL_MESSAGE,  # PortalSuspended
    b'v': SMALL_MESSAGE,  # NegotiateProtocolVersion
    b'H': SMALL_MESSAGE,  # CopyOutResponse
    b'G': SMALL_MESSAGE,  # CopyInResponse (psycopg2 then answers CopyFail itself)
    b'c': SMALL_MESSAGE,  # CopyDone
}

#: The types that close the session as soon as their header is seen: CopyBothResponse, FunctionCallResponse
#: (the door never sends a FunctionCall) and an authentication request after login.
CLOSING = frozenset({b'W', b'V', b'R'})

#: The most bytes of one NoticeResponse or ErrorResponse field forwarded; the rest is dropped and ``...`` added.
MAX_FIELD = 8 * 1024

#: The most bytes one rewritten NoticeResponse or ErrorResponse may come to: a field that would pass it is
#: dropped. 64 of them are 1 MiB, so psycopg2's 50 kept notices hold under 1 MiB between statements.
MAX_NOTICE = 16 * 1024

#: Notices forwarded per cycle at most; every later one of the cycle is dropped.
MAX_CYCLE_NOTICES = 64

#: Bytes of notices forwarded per cycle at most; every later one of the cycle is dropped.
MAX_CYCLE_NOTICE_BYTES = 1024 * 1024

#: ErrorResponses forwarded per cycle; a later one of the same cycle is dropped.
MAX_CYCLE_ERRORS = 1

#: ParameterStatus messages forwarded per cycle; every later one of the cycle is dropped (a server sends a
#: handful at login and one per changed setting).
MAX_CYCLE_STATUSES = 64

#: NULLed DataRows forwarded per cycle once it is flagged: one, which is all the door needs (it reads the flag
#: right after execute()). Every later DataRow of a flagged cycle is discarded, never forwarded: libpq counts
#: fewer rows (PQntuples), and the cycle's CommandComplete count is kept for the door (:meth:`Gate.flagged_count`).
MAX_NULL_ROWS = 1

#: The most columns a row has (PostgreSQL's MaxTupleAttributeNumber): a DataRow the gate rewrites that declares
#: more closes the session, so a 7-byte row declaring 65,535 columns never becomes a 256 KiB NULL row.
MAX_COLUMNS = 1664

#: A pass-mode column longer than this is forwarded NULL.
PASS_COLUMN = 1024

#: A DataRow's charge against its cycle: its wire bytes, against this many times the reply bytes armed.
WIRE_FACTOR = 1.5

#: What a forwarded DataRow or CopyData reserves from the byte pool: this many times its length.
RESERVE_FACTOR = 3

#: What a DataRow reserves besides, per column: libpq's own cost of one (its PGresAttValue), so a row of many NULL
#: columns (4 wire bytes each) is never under-charged: max(3 x wire, 3 x wire + 16 x columns).
COLUMN_COST = 16


def row_charge(wire: int, columns: int) -> int:
    """
    What one forwarded DataRow reserves in the byte pool: max(3 x wire, 3 x wire + 16 x columns).

    Args:
        wire: Its wire bytes (header included).
        columns: Its column count.

    Returns:
        Bytes.
    """
    base = RESERVE_FACTOR * max(0, int(wire))
    return max(base, base + COLUMN_COST * max(0, int(columns)))


#: The reply bytes of a cycle no arm reached: the cap, never unlimited.
DEFAULT_REPLY_BYTES = MAX_RESULT_BYTES

#: Seconds a pool wait may take in a cycle armed with no deadline (and in one no arm reached).
DEFAULT_POOL_WAIT = MAX_EXECUTE_TIMEOUT

#: Seconds a door thread waits for the gate's loop past its reservation's own bound (:meth:`Gate.reserve`):
#: a loop that stopped and was never closed runs nothing queued on it, so the answer that never comes is a refusal.
RESERVE_GRACE = 1.0

#: The longest Query body read whole before it is forwarded, to tell psycopg2's own bare BEGIN (which opens a
#: transaction before the door's first statement) from the door's statement: a BEGIN's cycle takes the default
#: and leaves the door's arm queued for the statement after it.
MAX_BARE_BEGIN = 128

#: A transaction mode a bare BEGIN may carry (psycopg2 writes ``BEGIN ISOLATION LEVEL ... READ ONLY ...``).
_TRANSACTION_MODE = (
    r'(?:ISOLATION\s+LEVEL\s+(?:SERIALIZABLE|REPEATABLE\s+READ|READ\s+COMMITTED|READ\s+UNCOMMITTED)'
    r'|READ\s+ONLY|READ\s+WRITE|(?:NOT\s+)?DEFERRABLE)'
)

#: A bare BEGIN: ``BEGIN`` (or ``BEGIN TRANSACTION``/``WORK``), its transaction modes, an optional semicolon.
_BARE_BEGIN = re.compile(
    rf'\s*BEGIN(?:\s+(?:TRANSACTION|WORK))?(?:\s+{_TRANSACTION_MODE}(?:\s*,?\s*{_TRANSACTION_MODE})*)?\s*;?\s*',
    re.IGNORECASE,
)

#: A CommandComplete tag's trailing row count (``FETCH 5``, ``INSERT 0 5``).
_TAG_COUNT = re.compile(rb'\s(\d+)$')


def is_bare_begin(body: bytes) -> bool:
    """
    Whether a Query's body (its text and NUL) is a bare BEGIN, at most :data:`MAX_BARE_BEGIN` bytes.

    Args:
        body: The Query message's body.

    Returns:
        True for ``BEGIN`` with only transaction modes after it; False for anything else.
    """
    if len(body) > MAX_BARE_BEGIN or not body.endswith(b'\x00'):
        return False
    try:
        text = body[:-1].decode('ascii')
    except UnicodeDecodeError:
        return False
    return _BARE_BEGIN.fullmatch(text) is not None


#: The modes :meth:`Gate.arm` takes: keep the rows (flag past the budget), or pass over them (NULL every
#: column over :data:`PASS_COLUMN`, no flag).
MODES = ('keep', 'pass')

#: The flags :meth:`Gate.flagged` answers besides None.
FLAG_OVER_CAP = 'over_cap'
FLAG_MEMORY = 'memory'

#: PgBouncer's ErrorResponse to a client whose wait for a server connection passed its query_wait_timeout, as the
#: gate forwards its fields (the message field ``M``): it then closes the client. libpq reports only the closed
#: connection, so the gate notes it (:meth:`Gate.pooler_wait_ended`) for the door to answer busy, not lost.
POOLER_WAIT_ENDED = b'\x00Mquery_wait_timeout\x00'

#: A stranger on a gate's listener costs at most this many bytes read ...
MAX_STRANGER_BYTES = 10 * 1024

#: ... and this many seconds, then its socket is closed.
STRANGER_SECONDS = 2.0

#: Connections read at once by one listener: past it, the oldest still being read is closed to make room, so
#: the newest (the door's own libpq among them) is always read.
MAX_LISTENER_STRANGERS = 64

#: Connections read at once by every listener of the process together, with the same rule.
MAX_STRANGERS = 1024

#: The gate's own daemon threads for DNS and SCRAM's PBKDF2 (never the loop's default executor, whose threads
#: the interpreter joins at exit).
GATE_WORKERS = 16

#: The seconds a door connect may take when neither the door nor the DSN names a connect_timeout: a gate never
#: waits for ever.
DEFAULT_CONNECT_TIMEOUT = 10.0

#: Encryption requests answered ``N`` before a startup, at most (one GSS, one SSL).
MAX_NEGOTIATIONS = 2

#: The listener's backlog: room for a burst of strangers, each accepted at once and closed after its bounded
#: read, while the door's own connect waits its turn in the queue.
LISTEN_BACKLOG = 512

#: Seconds :func:`open_gate` waits for the gate thread to put the listener up.
LISTEN_START_SECONDS = 10.0

#: libpq's own floor on connect_timeout (a smaller value is taken as 2).
MIN_CONNECT_TIMEOUT = 2.0

#: Seconds a closed side has to flush what it was sent before it is aborted.
CLOSE_GRACE = 1.0

#: Seconds a CancelRequest's own connection may take, from its connect to the database closing it.
CANCEL_SECONDS = 10.0

#: The BackendKeyData body libpq is given: a fixed key of the gate's own, never the database's (libpq's cancel
#: has nowhere to land: the listener is closed; a cancel goes through :meth:`Gate.cancel`).
GATE_KEY = struct.pack('!I', 1) + bytes(4)

#: What a vector or graph operation answers when the byte pool could not take its rows within its wait's bound, after
#: the words of the limit that held them (:func:`memory_words`), by whether rows of the operation had moved. Before
#: (``busy``): the operation is undone, nothing of it stays. After (``timeout``): it is rolled back, nothing of it
#: is saved; inside the vector handle's own transaction it answers ``aborted``, these words and the transaction's.
_MEMORY_TAILS = {
    False: ', so the rows could not be taken within RR_DOORS_POOL_WAIT seconds; nothing of the operation was kept or '
    'saved: try again',
    True: ' while the rows were arriving, so the rest could not be taken within RR_DOORS_POOL_WAIT seconds; nothing '
    'of the operation was saved: try again',
}


def memory_words(door: str, limit: Optional[str] = None, *, moved: bool = False) -> str:
    """
    A vector or graph operation's memory refusal: the limit that held its rows (:func:`.memory.short_of`), then the outcome.

    Args:
        door: ``vector`` or ``graph``.
        limit: The limit (:meth:`Gate.memory_limit`); None is the pool's.
        moved: Rows of the operation had moved before the wait ended (``timeout``); False: none had (``busy``).

    Returns:
        The sentence.
    """
    return short_of(limit, door, past=moved, capital=False) + _MEMORY_TAILS[moved]


#: What a vector or graph operation that waited for the byte pool answers when it then ran out of its time
#: (``memory`` rule 3): the words of the limit that held its rows, then the door's own words of the timeout, which
#: still say what became of its transaction.
_WAITED_TAIL = ', and the time its rows waited for it ran the operation out of its time: {stopped}'


def waited_words(door: str, limit: Optional[str], stopped: str) -> str:
    """
    A vector or graph operation's timeout after its rows waited for the byte pool: a memory refusal, never a bare timeout.

    Args:
        door: ``vector`` or ``graph``.
        limit: The limit that held the wait (:meth:`Gate.wait_limit`); None is the pool's.
        stopped: The door's own words of the timeout (what they say of its transaction kept).

    Returns:
        The sentence.
    """
    return short_of(limit, door, past=True, capital=False) + _WAITED_TAIL.format(stopped=stopped)


#: What :func:`open_gate` raises when the gate thread could not put a listener up.
GATE_NOT_STARTED = 'the database connection could not be prepared on this server'

#: What :func:`open_gate` raises for a DSN libpq cannot read (never its text).
DSN_UNREADABLE = "the door connection's settings cannot be read as a PostgreSQL connection string"


def _refused(name: str, why: str) -> str:
    """The sentence of a refused DSN parameter: its name and why, never its value or the DSN."""
    return f'the door connection parameter {name} is not supported: {why}'


def _libpq_lacks(name: str, version: int) -> str:
    """The sentence of an honoured parameter this server's libpq does not know (:data:`NEWER_LIBPQ`): never its value."""
    library = f'libpq {version // 10000}' if version else 'libpq of an unknown version'
    return f"this server's PostgreSQL client library ({library}) does not support {name}; remove it from the connection"


#: The DSN's parameters, as the gate takes them (spec §2 as implemented). ``honoured``: the gate's upstream
#: login does what libpq would do with it. ``passed``: sent on in the upstream StartupMessage (the libpq side's
#: own values win). ``moot``: accepted, and changes nothing the gate does (GSS is never spoken; a Unix socket
#: host is refused). Every other parameter is refused in words at :func:`open_gate`; some honoured ones refuse
#: a value (:data:`REFUSED_VALUES`).
PARAMETERS: Dict[str, str] = {
    'host': 'honoured',
    'hostaddr': 'honoured',
    'port': 'honoured',
    'dbname': 'honoured',
    'user': 'honoured',
    'password': 'honoured',
    # The door's own connect_timeout wins when it passes one, as a keyword beats the DSN's in libpq (every door
    # does); else the DSN's, per host, at least 2 s; none anywhere (or 0) is DEFAULT_CONNECT_TIMEOUT
    'connect_timeout': 'honoured',
    'sslmode': 'honoured',
    # verify-ca needs a certificate file here (libpq would look for ~/.postgresql/root.crt and fail without it)
    'sslrootcert': 'honoured',
    # As libpq: every certificate of the chain is checked against the lists (VERIFY_CRL_CHECK_CHAIN)
    'sslcrl': 'honoured',
    'sslcrldir': 'honoured',
    'sslsni': 'honoured',
    'sslcert': 'honoured',
    'sslkey': 'honoured',
    'sslpassword': 'honoured',
    'sslcertmode': 'honoured',
    # A maximum below the minimum (TLSv1.2 when none is named, as libpq's default) is refused in words
    'ssl_min_protocol_version': 'honoured',
    'ssl_max_protocol_version': 'honoured',
    'sslnegotiation': 'honoured',
    'channel_binding': 'honoured',
    'require_auth': 'honoured',
    'gssencmode': 'honoured',
    'target_session_attrs': 'honoured',
    'load_balance_hosts': 'honoured',
    # On the upstream socket and the cancel's, as libpq. Where the platform lacks the option it is skipped, as
    # libpq skips it: TCP_KEEPIDLE/TCP_KEEPINTVL/TCP_KEEPCNT need Linux, macOS or Windows 10 1709+ (TCP_KEEPCNT
    # 1703+); tcp_user_timeout (TCP_USER_TIMEOUT) is Linux only
    'keepalives': 'honoured',
    'keepalives_idle': 'honoured',
    'keepalives_interval': 'honoured',
    'keepalives_count': 'honoured',
    'tcp_user_timeout': 'honoured',
    'min_protocol_version': 'honoured',
    'max_protocol_version': 'honoured',
    # Replaced whole, never merged, by the options libpq's side sends (the database door's own
    # CONFORMING_STARTUP_OPTION): as the startup's own values win over the DSN's
    'options': 'passed',
    'application_name': 'passed',
    # Sent as application_name when the DSN names none, as libpq does; never as a parameter of its own
    'fallback_application_name': 'passed',
    'client_encoding': 'passed',
    'krbsrvname': 'moot',
    'gsslib': 'moot',
    'requirepeer': 'moot',
    'sslcompression': 'moot',
}

#: The parameters refused whatever their value, and why.
REFUSED: Dict[str, str] = {
    'service': "it looks up a service file on the server's disk",
    'servicefile': "it names a service file on the server's disk",
    'passfile': "it looks up a password file on the server's disk",
    'sslkeylogfile': "it writes TLS keys to a file on the server's disk",
    'replication': 'a door connection is never a replication connection',
    'oauth_issuer': 'OAuth logins are not spoken by the doors',
    'oauth_client_id': 'OAuth logins are not spoken by the doors',
    'oauth_client_secret': 'OAuth logins are not spoken by the doors',
    'oauth_scope': 'OAuth logins are not spoken by the doors',
    'scram_client_key': 'pre-derived SCRAM keys are not spoken by the doors',
    'scram_server_key': 'pre-derived SCRAM keys are not spoken by the doors',
}

#: The values of honoured parameters that are refused, and why.
REFUSED_VALUES: Dict[Tuple[str, str], str] = {
    ('sslnegotiation', 'direct'): 'the doors speak the SSLRequest negotiation only (sslnegotiation=postgres)',
    ('gssencmode', 'require'): 'the doors do not speak GSS encryption',
    ('load_balance_hosts', 'random'): 'the doors try a host list in order (load_balance_hosts=disable)',
    ('sslcertmode', 'require'): 'the doors cannot tell whether the server asked for the client certificate',
    ('min_protocol_version', '3.2'): 'the doors speak protocol 3.0 to the database',
    ('min_protocol_version', 'latest'): 'the doors speak protocol 3.0 to the database',
}

#: libpq's TLS version names, to Python's.
_TLS_VERSIONS = {
    'TLSv1': ssl.TLSVersion.TLSv1,
    'TLSv1.1': ssl.TLSVersion.TLSv1_1,
    'TLSv1.2': ssl.TLSVersion.TLSv1_2,
    'TLSv1.3': ssl.TLSVersion.TLSv1_3,
}

#: The authentication methods require_auth names.
_AUTH_METHODS = frozenset({'password', 'md5', 'gss', 'sspi', 'scram-sha-256', 'none', 'oauth'})

#: The startup parameters of libpq's side never sent on (the gate writes its own user and database).
_NOT_PASSED = frozenset({'user', 'database', 'replication'})

#: What libpq's leg to the gate pins, each to what the gate speaks, and the libpq version that first knows it
#: (0: every one). libpq reads a PG* environment variable for every parameter not given, so without these a
#: variable in the server's environment would change (or break) every door connect: PGHOSTADDR would dial
#: another address, PGSSLMODE/PGREQUIRESSL ask for TLS, PGGSSENCMODE for GSS, PGCHANNELBINDING=require fail
#: (no TLS on loopback), PGREQUIREAUTH refuse the gate's cleartext request, PGTARGETSESSIONATTRS ask the gate
#: for a primary or standby (the gate applies the DSN's own upstream), PGLOADBALANCEHOSTS shuffle one host,
#: PGSSLNEGOTIATION and PGMIN/MAXPROTOCOLVERSION change the startup. host, port, user, dbname, password and
#: connect_timeout are always given. Not pinned, as on develop's direct connections: PGOPTIONS, PGAPPNAME,
#: PGCLIENTENCODING, PGDATESTYLE, PGTZ and PGGEQO (session settings passed upstream as libpq would have sent
#: them), and PGSERVICE/PGSERVICEFILE (an empty service is libpq's error, so it cannot be pinned off).
LOOPBACK_PINS: Tuple[Tuple[str, str, int], ...] = (
    ('hostaddr', '127.0.0.1', 0),
    ('sslmode', 'disable', 0),
    ('gssencmode', 'disable', 0),
    ('target_session_attrs', 'any', 100000),
    ('channel_binding', 'disable', 130000),
    ('require_auth', 'password', 160000),
    ('load_balance_hosts', 'disable', 160000),
    ('sslnegotiation', 'postgres', 170000),
    ('min_protocol_version', '3.0', 180000),
    ('max_protocol_version', '3.0', 180000),
)

#: The honoured parameters only a newer libpq knows, each with the libpq version that first knows it. An older
#: libpq cannot read a DSN that names one (it refuses a parameter it does not know as unreadable text), so there
#: the gate refuses it by name (:func:`_libpq_lacks`), after its value is checked. Every other honoured parameter
#: is known to libpq 17: sslnegotiation since 17; require_auth, load_balance_hosts and sslcertmode since 16;
#: sslsni and sslcrldir since 14; channel_binding, sslpassword and ssl_min/max_protocol_version since 13;
#: gssencmode and tcp_user_timeout since 12; the rest older.
NEWER_LIBPQ: Dict[str, int] = {
    'min_protocol_version': 180000,
    'max_protocol_version': 180000,
}

#: The values some honoured parameters take; any other is refused in words (:func:`_check_value`).
_TAKEN_VALUES: Dict[str, Tuple[str, ...]] = {
    'gssencmode': ('disable', 'prefer'),
    'sslnegotiation': ('postgres',),
    'load_balance_hosts': ('disable',),
    'sslcertmode': ('disable', 'allow'),
    'min_protocol_version': ('3.0',),
    'max_protocol_version': ('3.0', '3.2', 'latest'),
    'sslsni': ('0', '1'),
}


# ==== Errors =====================================================================


class GateRefusal(DoorConnectFailure):
    """A door DSN the gate refuses at :func:`open_gate`: its words name the parameter, never its value or the DSN."""


class _Close(Exception):
    """The upstream broke a bound the gate keeps: the session closes (the reason is logged, never data)."""


# ==== The DSN ====================================================================


@dataclasses.dataclass(frozen=True)
class _Config:
    """
    What one gate logs in upstream with, read from the DSN at :func:`open_gate`.

    Attributes:
        upstream: The first host's upstream, the others in its ``alternates``;
            each ``host`` is a label (``door host <n>``), never the name.
        names: Per label, the name to resolve and the hostaddr (None to resolve the name).
        user: The DSN's user, given to libpq's side as its own.
        dbname: The DSN's database.
        passed: The parameters passed through in the upstream startup.
        channel_binding: One of ``CHANNEL_BINDINGS``.
        require_auth: The methods allowed, or refused (negated), or None for any.
        keepalives: The upstream socket's keepalive settings.
        host_seconds: Seconds one host's login may take (libpq's connect_timeout is per host).
        total_seconds: Seconds the whole connect may take (the listener's deadline).
        hosted: True on the hosted server: a host with a public address is
            reached over ``verify-full`` whatever the DSN's sslmode (R75,
            :meth:`Gate._hosted_tls`).
        tls_params: The DSN's parameters, for that stricter context (its
            certificate files are read when a host needs it, never otherwise).
    """

    upstream: Upstream = dataclasses.field(repr=False)
    names: Dict[str, Tuple[str, Optional[str]]] = dataclasses.field(repr=False)
    user: str = ''
    dbname: str = ''
    passed: Dict[str, str] = dataclasses.field(default_factory=dict)
    channel_binding: str = 'prefer'
    require_auth: Optional[Tuple[bool, FrozenSet[str]]] = None
    keepalives: Dict[str, int] = dataclasses.field(default_factory=dict)
    host_seconds: float = 10.0
    total_seconds: float = 10.0
    hosted: bool = False
    tls_params: Dict[str, str] = dataclasses.field(default_factory=dict, repr=False)


def _libpq_dsn(dsn: str) -> str:
    """A SQLAlchemy URL as libpq reads it: the driver dropped from the scheme (``postgresql+psycopg2``)."""
    scheme, sep, rest = dsn.partition('://')
    if sep and '+' in scheme:
        return scheme.split('+', 1)[0] + '://' + rest
    return dsn


def _read_dsn(dsn: str) -> Dict[str, str]:
    """
    A DSN's parameters as libpq reads them (``PQconninfoParse``, through psycopg2): a URI or key=value text.

    Raises:
        GateRefusal: libpq cannot read it (:data:`DSN_UNREADABLE`; never its text).
    """
    import psycopg2.extensions  # noqa: PLC0415 - only a PostgreSQL target needs the driver

    try:
        return dict(psycopg2.extensions.parse_dsn(_libpq_dsn(dsn)))
    except Exception:  # noqa: BLE001 - libpq's words quote the DSN: none of them reach anyone
        raise GateRefusal(DSN_UNREADABLE) from None


# ---- The pre-scan: the names as written, before libpq reads them -------------------------------------------------
#
# libpq refuses a DSN naming a parameter it does not know as unreadable text, so on an older libpq a parameter
# only a newer one knows (sslkeylogfile, the oauth_* and scram_* keys, min/max_protocol_version: libpq 18) would be
# refused as DSN_UNREADABLE, while a newer libpq lets read_config refuse it by name. The pre-scan reads the names
# and values with libpq's own grammar, so the gate's lists decide whatever libpq runs here. It may only ADD
# refusals:
#   (a) nothing the pre-scan reads is ever passed on, or used to build anything sent: it only names refusals;
#   (b) the authoritative check stays where it was: Step 1 over libpq's own parse (parse_dsn). A name the
#       pre-scan passes but libpq's parse holds is still refused there;
#   (c) text the pre-scan cannot read refuses nothing by itself: it goes to parse_dsn as before (DSN_UNREADABLE
#       stays the answer for text libpq cannot read either);
#   (d) it names only a parameter of the gate's own closed lists (REFUSED, NEWER_LIBPQ). Any other word in a
#       name's place may be a piece of a value (a password holding an unencoded '/' or '?', or a blank), unbounded
#       and, decoded from a URI, holding a newline: it is never echoed, and goes to libpq as before (unreadable
#       where libpq does not know it, Step 1's refusal by name where libpq knows it and the gate does not).

#: libpq's blanks (``isspace`` in the C locale): they end a key=value name and an unquoted value.
_BLANKS = frozenset(' \t\n\v\f\r')

#: The prefixes that make libpq read a DSN as a URI (``uri_prefix_length``), matched exactly as it does.
_URI_PREFIXES = ('postgresql://', 'postgres://')

#: A percent sign libpq's URI decoding refuses: not followed by two hex digits.
_BAD_PERCENT = re.compile(r'%(?![0-9A-Fa-f]{2})')


def _uri_decode(text: str) -> Optional[str]:
    """
    One URI piece as libpq decodes it (``conninfo_uri_decode``): ``%XX`` decoded, ``+`` left as it is.

    A literal space is left to libpq: libpq 18 drops one at either end and refuses one inside (``%20`` is kept as
    part of the text), and an older libpq may not, so the pre-scan does not guess.

    Returns:
        The decoded text, or None where libpq refuses it (a malformed escape, ``%00``, or bytes that are not UTF-8)
        or where the text holds a literal space.
    """
    if ' ' in text or _BAD_PERCENT.search(text) or '%00' in text:
        return None
    try:
        return urllib.parse.unquote(text, encoding='utf-8', errors='strict')
    except UnicodeDecodeError:
        return None


def _uri_query(rest: str) -> Optional[str]:
    """
    The query of a URI (after its ``postgresql://``), found as libpq walks it (``conninfo_uri_parse_options``).

    The user information runs to an ``@`` met before any ``/``; then each host of the comma-separated list is a
    bracketed IPv6 address or a name, with an optional port, up to ``/`` or ``?``; then the database name up to
    ``?``. A ``?`` inside the user information or a bracketed address is not the query's start.

    Returns:
        The query's text (empty when there is none), or None for an unclosed bracket.
    """
    for index, char in enumerate(rest):
        if char in '@/':
            if char == '@':
                rest = rest[index + 1 :]
            break
    at = 0
    while True:
        if rest.startswith('[', at):
            close = rest.find(']', at)
            if close < 0:
                return None
            at = close + 1
        while at < len(rest) and rest[at] not in ',/?':
            at += 1
        if at < len(rest) and rest[at] == ',':
            at += 1
            continue
        break
    if at < len(rest) and rest[at] == '/':
        mark = rest.find('?', at)
        return rest[mark + 1 :] if mark >= 0 else ''
    return rest[at + 1 :] if at < len(rest) else ''


def _scan_uri(text: str) -> Optional[Dict[str, str]]:
    """
    A URI's query parameters as libpq reads them (``conninfo_uri_parse_params``), decoded; the last of a repeat wins.

    Each ``&``-separated piece is one key, one ``=`` and a value (a trailing ``&`` is allowed); ``ssl=true`` is
    libpq's own alias of ``sslmode=require``. The host, port, user, password and database the URI carries before
    its query are parameters the gate always takes, so they are not scanned.

    Returns:
        The parameters, or None where libpq's grammar refuses the text.
    """
    prefix = next(prefix for prefix in _URI_PREFIXES if text.startswith(prefix))
    query = _uri_query(text[len(prefix) :])
    if query is None:
        return None
    params: Dict[str, str] = {}
    if not query:
        return params
    pieces = query.split('&')
    if len(pieces) > 1 and not pieces[-1]:
        pieces.pop()
    for piece in pieces:
        if piece.count('=') != 1:
            return None
        raw_name, raw_value = piece.split('=')
        name, value = _uri_decode(raw_name), _uri_decode(raw_value)
        if name is None or value is None:
            return None
        if name == 'ssl' and value == 'true':
            name, value = 'sslmode', 'require'
        params[name] = value
    return params


def _scan_keywords(text: str) -> Optional[Dict[str, str]]:
    """
    Key=value text as libpq reads it (``conninfo_parse``); the last of a repeat wins.

    Each parameter is a name, optional blanks, ``=``, optional blanks, then a value: one in single quotes (a
    backslash takes the next character as it is, the closing quote ends it, and the next name may follow at once),
    or an unquoted one that a blank ends (a backslash takes the next character as it is, a blank among them).

    Returns:
        The parameters, or None where libpq's grammar refuses the text (no ``=``, an empty name, an open quote).
    """
    params: Dict[str, str] = {}
    at, end = 0, len(text)
    while at < end:
        if text[at] in _BLANKS:
            at += 1
            continue
        start = at
        while at < end and text[at] != '=' and text[at] not in _BLANKS:
            at += 1
        name = text[start:at]
        while at < end and text[at] in _BLANKS:
            at += 1
        if not name or at >= end or text[at] != '=':
            return None
        at += 1
        while at < end and text[at] in _BLANKS:
            at += 1
        value: List[str] = []
        if at < end and text[at] == "'":
            at += 1
            while True:
                if at >= end:
                    return None
                char = text[at]
                if char == '\\':
                    if at + 1 < end:
                        value.append(text[at + 1])
                    at += 2
                    continue
                at += 1
                if char == "'":
                    break
                value.append(char)
        else:
            while at < end and text[at] not in _BLANKS:
                if text[at] == '\\':
                    if at + 1 < end:
                        value.append(text[at + 1])
                    at += 2
                else:
                    value.append(text[at])
                    at += 1
        params[name] = ''.join(value)
    return params


def _scan_dsn(dsn: str) -> Optional[Dict[str, str]]:
    """
    The pre-scan: a DSN's parameter names and values as libpq's grammar reads them, whatever libpq runs here.

    A URI (``postgresql://`` or ``postgres://``, a SQLAlchemy driver dropped) gives its query's parameters;
    any other text is read as key=value text. Only ever used to refuse (see the rules above).

    Returns:
        The parameters (the last of a repeat wins, as libpq), or None for text it cannot read (or no text at all:
        libpq's parse then answers DSN_UNREADABLE, as it always has).
    """
    if not isinstance(dsn, str):
        return None
    text = _libpq_dsn(dsn)
    if '\x00' in text:
        return None
    if text.startswith(_URI_PREFIXES):
        return _scan_uri(text)
    return _scan_keywords(text)


def _check_names(params: Dict[str, str]) -> None:
    """
    Step 1 of :func:`read_config`: every parameter is one the gate takes, with a value it takes.

    Raises:
        GateRefusal: The first parameter refused (:data:`REFUSED`), one the doors do not know
            (:data:`PARAMETERS`), or a refused value (:data:`REFUSED_VALUES`), named.
    """
    for name in params:
        if name in REFUSED:
            raise GateRefusal(_refused(name, REFUSED[name]))
        if name not in PARAMETERS:
            raise GateRefusal(_refused(name, 'it is not one the doors know'))
    for (name, value), why in REFUSED_VALUES.items():
        if params.get(name, '').strip().lower() == value:
            raise GateRefusal(_refused(name, why))


def _check_value(params: Dict[str, str], name: str) -> None:
    """
    A parameter of :data:`_TAKEN_VALUES`, when named, holds one of the values the gate takes.

    Raises:
        GateRefusal: Any other value, named by its parameter (never the value).
    """
    values = _TAKEN_VALUES[name]
    if params.get(name) and params[name] not in values:
        raise GateRefusal(_refused(name, f'it is not one of {", ".join(values)}'))


def _whole(params: Dict[str, str], name: str, low: int, high: int) -> Optional[int]:
    """A parameter as a whole number in a range, or None when absent; refused in words otherwise."""
    if name not in params:
        return None
    try:
        value = int(params[name].strip())
    except ValueError:
        raise GateRefusal(_refused(name, 'it is not a whole number')) from None
    if not low <= value <= high:
        raise GateRefusal(_refused(name, f'it is not between {low} and {high}'))
    return value


#: The operator's CA certificates (RR_OUTBOUND_CA_FILE), read once (``trust.operator_roots``): trusted beside the system's roots.
_ROOTS: Optional[OperatorRoots] = None


def _operator_roots() -> OperatorRoots:
    """The operator's CA certificates, read once; none when they do not load (the service checked them at its start)."""
    global _ROOTS
    if _ROOTS is None:
        try:
            _ROOTS = operator_roots()
        except (OperatorBundleError, OSError, ValueError):
            _ROOTS = OperatorRoots()
    return _ROOTS


#: Whether this process is the hosted server (:func:`set_hosted`): every gate opened then reaches a host with a
#: public address over verify-full, as the login lane does (R75). None, never said (a gate opened before the
#: egress service started, by a test seam, another start order, or a doors service started without it), FAILS
#: CLOSED: the gate takes the hosted rule (:func:`hosted_rule`). Only an explicit False is the lenient one.
_HOSTED: Optional[bool] = None


def set_hosted(hosted: Optional[bool]) -> None:
    """
    Say whether this process is the hosted server, for every gate opened from now on (the egress service, at its start).

    The single-tenant server says False explicitly; the egress service's
    stop says None again, so a gate opened after it takes the hosted rule.

    Args:
        hosted: True on the hosted (SaaS) server: a host with a public
            address is reached over ``verify-full`` whatever the DSN's sslmode
            (:meth:`~ai.egress.login.lane.TlsPolicy.mode_for`); False on a
            server of one's own; None: not said (the hosted rule).
    """
    global _HOSTED
    _HOSTED = None if hosted is None else bool(hosted)


def hosted_rule() -> bool:
    """Whether a gate opened now takes the hosted rule: unless this process said it is not hosted (fails closed)."""
    return _HOSTED is not False


def _tls_context(mode: str, params: Dict[str, str]) -> Tuple[Optional[ssl.SSLContext], bool]:
    """
    The TLS context of one gate's upstream, as libpq builds its own from the DSN (blocking: files are read).

    ``sslrootcert`` naming a file is the only trust where the certificate is
    checked, as libpq reads it; ``system`` (or none, under verify-full only:
    :func:`read_config` refuses verify-ca without a file) is the system's
    roots with the operator's beside them, as the login lane trusts.
    Revocation lists check the whole chain, as libpq's
    ``X509_V_FLAG_CRL_CHECK | X509_V_FLAG_CRL_CHECK_ALL``.

    Args:
        mode: The sslmode in effect.
        params: The DSN's parameters.

    Returns:
        The context (None for ``disable``) and whether it carries a client certificate.

    Raises:
        GateRefusal: A file that does not load, named by its parameter.
    """
    if mode == 'disable':
        return None, False
    rootcert = params.get('sslrootcert', '')
    verify = mode in ('verify-ca', 'verify-full')
    if verify and rootcert and rootcert != 'system':
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            context.load_verify_locations(cafile=rootcert)
        except (OSError, ssl.SSLError, ValueError):
            raise GateRefusal(_refused('sslrootcert', 'its file does not load as certificates')) from None
    else:
        context = verified_context(_operator_roots())
    context.check_hostname = mode == 'verify-full'
    if not verify:
        context.verify_mode = ssl.CERT_NONE

    # Revocation lists, where the certificate is checked
    for name, kind in (('sslcrl', 'cafile'), ('sslcrldir', 'capath')):
        path = params.get(name, '')
        if path and verify:
            try:
                context.load_verify_locations(**{kind: path})
            except (OSError, ssl.SSLError, ValueError):
                raise GateRefusal(_refused(name, 'it does not load as revocation lists')) from None
            context.verify_flags |= ssl.VERIFY_CRL_CHECK_CHAIN

    # The protocol versions (libpq's floor is TLS 1.2 unless the DSN names one), a maximum below the minimum refused
    names = list(_TLS_VERSIONS)
    for name in ('ssl_min_protocol_version', 'ssl_max_protocol_version'):
        value = params.get(name, '')
        if value and value not in _TLS_VERSIONS:
            raise GateRefusal(_refused(name, f'it is not one of {", ".join(_TLS_VERSIONS)}'))
    low = params.get('ssl_min_protocol_version', '') or 'TLSv1.2'
    high = params.get('ssl_max_protocol_version', '')
    if high and names.index(high) < names.index(low):
        raise GateRefusal(
            _refused('ssl_max_protocol_version', f'it is below the minimum ({low}; TLSv1.2 when none is named)')
        )
    context.minimum_version = _TLS_VERSIONS[low]
    if high:
        context.maximum_version = _TLS_VERSIONS[high]

    # A client certificate, unless sslcertmode=disable says never to send one
    cert, key = params.get('sslcert', ''), params.get('sslkey', '')
    if key and not cert:
        raise GateRefusal(_refused('sslkey', 'it needs sslcert beside it'))
    if not cert or params.get('sslcertmode') == 'disable':
        return context, False
    password = params.get('sslpassword', '')
    try:
        context.load_cert_chain(cert, key or None, password=lambda: password)
    except (OSError, ssl.SSLError, ValueError, TypeError):
        raise GateRefusal(
            _refused('sslcert', 'its certificate and key do not load (an encrypted key needs its sslpassword)')
        ) from None
    return context, True


def _require_auth(value: str) -> Tuple[bool, FrozenSet[str]]:
    """
    require_auth as libpq reads it: a list of methods, all negated (``!md5``) or none.

    Raises:
        GateRefusal: A method libpq does not name, or a list mixing the two forms.
    """
    words = [word.strip() for word in value.split(',') if word.strip()]
    negated = {word.startswith('!') for word in words}
    if not words or len(negated) != 1:
        raise GateRefusal(_refused('require_auth', 'it is empty, or mixes methods and negated methods'))
    methods = frozenset(word.lstrip('!') for word in words)
    if not methods <= _AUTH_METHODS:
        raise GateRefusal(
            _refused('require_auth', f'it names a method that is not one of {", ".join(sorted(_AUTH_METHODS))}')
        )
    return negated.pop(), methods


def _connect_seconds(params: Dict[str, str], connect_timeout: Optional[float]) -> float:
    """
    One host's connect bound, as libpq takes it: the door's keyword over the DSN's, per host, at least 2 s.

    Args:
        params: The DSN's parameters.
        connect_timeout: The door's own, or None to take the DSN's.

    Returns:
        Seconds; :data:`DEFAULT_CONNECT_TIMEOUT` when neither names one (or names 0 or less: libpq's no limit).

    Raises:
        GateRefusal: The DSN's connect_timeout, when it is the one taken, is not a whole number (libpq's refusal).
    """
    if connect_timeout is None:
        seconds = _whole(params, 'connect_timeout', -(2**31), 2**31 - 1)
        if seconds is None or seconds <= 0:
            return DEFAULT_CONNECT_TIMEOUT
        return max(MIN_CONNECT_TIMEOUT, float(seconds))
    if connect_timeout <= 0:
        return DEFAULT_CONNECT_TIMEOUT
    return max(MIN_CONNECT_TIMEOUT, float(connect_timeout))


def read_config(dsn: str, connect_timeout: Optional[float], *, hosted: bool = False) -> _Config:
    """
    Read a door DSN into what the gate logs in with, refusing in words what it does not take (spec §2).

    Blocking (certificate files are read): called on the door's thread, never the gate's loop.

    Args:
        dsn: The target's DSN (a SQLAlchemy URL or libpq text).
        connect_timeout: The door's connect timeout, per host as libpq applies it; None takes the DSN's
            (:func:`_connect_seconds`).
        hosted: True on the hosted server: a host with a public address is reached over ``verify-full``
            whatever the DSN's sslmode, as the login lane reaches it (R75). Its addresses are known only
            at the connect, so the rule is applied there (:meth:`Gate._hosted_tls`).

    Returns:
        The configuration.

    Raises:
        GateRefusal: A parameter or value the gate does not take, or an honoured parameter this server's libpq
            does not know (:data:`NEWER_LIBPQ`), named; never its value, the DSN or a host.
    """
    # Step 0: the pre-scan, before libpq reads the text. libpq refuses a whole DSN naming a parameter it does not
    # know, so without it a parameter only a newer libpq knows would be refused by name on that libpq and as
    # unreadable text on an older one. It only adds refusals, and names only a parameter of REFUSED or NEWER_LIBPQ
    # (the rules at _scan_dsn); libpq's own reading below is what Step 1 checks and what the gate uses
    scanned = _scan_dsn(dsn)
    if scanned is not None:
        for name in scanned:
            if name in REFUSED:
                raise GateRefusal(_refused(name, REFUSED[name]))
        newer = [name for name in NEWER_LIBPQ if name in scanned]
        version = _libpq_version() if newer else 0
        for name in newer:
            # Every value first: a bad one is refused for being bad, whatever libpq runs here
            value = scanned[name].strip().lower()
            for (refused, bad), why in REFUSED_VALUES.items():
                if refused == name and value == bad:
                    raise GateRefusal(_refused(name, why))
            _check_value(scanned, name)
        for name in newer:
            if version < NEWER_LIBPQ[name]:
                raise GateRefusal(_libpq_lacks(name, version))
    params = _read_dsn(dsn)

    # Step 1: every parameter libpq read is one the gate takes, with a value it takes (whatever the pre-scan read)
    _check_names(params)

    # Step 2: the hosts: names (no Unix socket), addresses and ports, as libpq pairs them
    names = [part.strip() for part in params.get('host', '').split(',')] if params.get('host') else []
    addrs = [part.strip() for part in params.get('hostaddr', '').split(',')] if params.get('hostaddr') else []
    if not names and not addrs:
        raise GateRefusal(_refused('host', 'the door connection names no host'))
    if names and addrs and len(names) != len(addrs):
        raise GateRefusal(_refused('hostaddr', 'it does not name one address per host'))
    count = max(len(names), len(addrs))
    names = names or [''] * count
    addrs = addrs or [''] * count
    for name, addr in zip(names, addrs):
        if name.startswith(('/', '@')) or (not name and not addr):
            raise GateRefusal(_refused('host', 'a Unix socket or an empty host cannot be reached through the doors'))
    for addr in addrs:
        if addr:
            try:
                ipaddress.ip_address(addr)
            except ValueError:
                raise GateRefusal(_refused('hostaddr', 'it is not a numeric address')) from None
    ports_text = [part.strip() for part in params.get('port', '').split(',')] if params.get('port') else ['5432']
    if len(ports_text) not in (1, count):
        raise GateRefusal(_refused('port', 'it does not name one port, or one per host'))
    try:
        ports = [int(text) if text else 5432 for text in ports_text]
    except ValueError:
        raise GateRefusal(_refused('port', 'it is not a number')) from None
    if any(not 1 <= port <= 65535 for port in ports):
        raise GateRefusal(_refused('port', 'it is not between 1 and 65535'))
    if len(ports) == 1:
        ports *= count

    # Step 3: the login: user, database, the attributes a host list's server must have
    user = params.get('user', '')
    if not user:
        raise GateRefusal(_refused('user', 'the door connection names no user'))
    dbname = params.get('dbname', '') or user
    attrs = params.get('target_session_attrs', 'any') or 'any'
    if attrs not in TARGET_SESSION_ATTRS:
        raise GateRefusal(_refused('target_session_attrs', f'it is not one of {", ".join(TARGET_SESSION_ATTRS)}'))
    binding = params.get('channel_binding', 'prefer') or 'prefer'
    if binding not in CHANNEL_BINDINGS:
        raise GateRefusal(_refused('channel_binding', f'it is not one of {", ".join(CHANNEL_BINDINGS)}'))
    require = _require_auth(params['require_auth']) if params.get('require_auth') else None
    for name in _TAKEN_VALUES:
        _check_value(params, name)

    # Step 4: TLS as libpq reads sslmode (require with a root certificate file checks the CA)
    mode = params.get('sslmode', 'prefer') or 'prefer'
    if mode not in ('disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full'):
        raise GateRefusal(
            _refused('sslmode', 'it is not one of disable, allow, prefer, require, verify-ca, verify-full')
        )
    if params.get('sslrootcert') == 'system' and mode != 'verify-full':
        # libpq's own rule: the system's roots are trusted only with the name checked
        raise GateRefusal(_refused('sslrootcert', 'sslrootcert=system needs sslmode verify-full'))
    if mode == 'verify-ca' and not params.get('sslrootcert'):
        # libpq would look for ~/.postgresql/root.crt and fail without it; the system's roots are not a CA check
        raise GateRefusal(_refused('sslrootcert', 'sslmode verify-ca needs sslrootcert naming a certificate file'))
    if mode == 'require' and params.get('sslrootcert'):
        mode = 'verify-ca'
    if params.get('sslcert') and params.get('sslcertmode') != 'disable' and mode in ('disable', 'allow'):
        raise GateRefusal(_refused('sslcert', f'a client certificate needs TLS: sslmode {mode} may not use it'))
    sni = params.get('sslsni', '1') != '0'
    if not sni and mode == 'verify-full':
        raise GateRefusal(_refused('sslsni', 'sslsni=0 cannot be checked under sslmode verify-full here'))
    context, client = _tls_context(mode, params)

    # Step 5: keepalives and the time bounds (libpq's per host, at least 2 s)
    keepalives: Dict[str, int] = {}
    for name, low, high in (
        ('keepalives', 0, 1),
        ('keepalives_idle', 1, 2**31 - 1),
        ('keepalives_interval', 1, 2**31 - 1),
        ('keepalives_count', 1, 2**31 - 1),
        ('tcp_user_timeout', 0, 2**31 - 1),
    ):
        value = _whole(params, name, low, high)
        if value is not None:
            keepalives[name] = value
    host_seconds = _connect_seconds(params, connect_timeout)
    passes = 2 if attrs == 'prefer-standby' else 1

    # Step 6: one upstream per host, each labelled (the label is what any log line names)
    upstreams = []
    labels: Dict[str, Tuple[str, Optional[str]]] = {}
    for index, (name, addr, port) in enumerate(zip(names, addrs, ports)):
        label = f'door host {index + 1}'
        labels[label] = (name or addr, addr or None)
        server_name = (name or addr) if sni or mode == 'verify-full' else None
        policy = TlsPolicy(mode, context, server_name if mode != 'disable' else None, client)
        upstreams.append(
            Upstream(
                protocol='postgres',
                host=label,
                port=port,
                addresses=(),
                user=user,
                password=params.get('password', ''),
                database=dbname,
                tls=policy,
                connect_timeout=host_seconds,
                target_session_attrs=attrs,
            )
        )
    upstream = dataclasses.replace(upstreams[0], alternates=tuple(upstreams[1:]))
    passed = {name: params[name] for name in PARAMETERS if PARAMETERS[name] == 'passed' and params.get(name)}
    # fallback_application_name is libpq's own: sent as application_name when none is named, never by its name
    # (PostgreSQL refuses an unknown startup parameter, so every login would fail)
    fallback = passed.pop('fallback_application_name', '')
    if fallback and 'application_name' not in passed:
        passed['application_name'] = fallback
    return _Config(
        upstream=upstream,
        names=labels,
        user=user,
        dbname=dbname,
        passed=passed,
        channel_binding=binding,
        require_auth=require,
        keepalives=keepalives,
        host_seconds=host_seconds,
        total_seconds=host_seconds * count * passes,
        hosted=hosted,
        # Kept only where the hosted rule may need its stricter context; dropped with the config at the login's end
        tls_params=dict(params) if hosted else {},
    )


# ==== The loop thread ============================================================


class _Runner:
    """The one daemon thread every gate's loop runs on; started with the first gate, never joined."""

    def __init__(self) -> None:
        """Start the thread and its loop."""
        self.loop = asyncio.new_event_loop()
        self.loop.set_exception_handler(_loop_exception)
        # Door threads add gates while the dying loop thread reads them: both under the lock, read as a snapshot
        self.lock = threading.Lock()
        self.gates: 'weakref.WeakSet[Gate]' = weakref.WeakSet()
        # Every connection being read by any listener, oldest first, and its gate (the loop's alone; MAX_STRANGERS)
        self.strangers: Dict[asyncio.StreamWriter, 'Gate'] = {}
        self.dead = False
        started = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(started,), name=GATE_THREAD, daemon=True)
        self.thread.start()
        started.wait(LISTEN_START_SECONDS)

    def _run(self, started: threading.Event) -> None:
        """Run the loop for ever; a loop that dies marks every gate dead and shuts its sockets."""
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(started.set)
        try:
            self.loop.run_forever()
        except BaseException as error:  # noqa: BLE001 - the thread's last word, then every gate is dead
            _log.error('The doors gate loop died: %s', type(error).__name__)
        finally:
            self.dead = True
            with self.lock:
                gates = list(self.gates)
            for gate in gates:
                # Each door may still hold its statement's rows: what each gate holds stays counted until its door's
                # release, settle, hand-over or close gives it back. A gate its door closed already (its
                # _let_go queued on this loop, never to run) gives everything back now
                gate._die(keep=not getattr(gate, '_closing', False))

    def add(self, gate: 'Gate') -> None:
        """Count a gate as this thread's (any thread)."""
        with self.lock:
            self.gates.add(gate)

    def discard(self, gate: 'Gate') -> None:
        """A gate that ended is no longer this thread's (any thread)."""
        with self.lock:
            self.gates.discard(gate)


def _loop_exception(loop: asyncio.AbstractEventLoop, context: Dict[str, Any]) -> None:
    """The gate loop's unhandled errors, logged by type: never a message, which could carry data."""
    error = context.get('exception')
    _log.warning('A doors gate task failed: %s', type(error).__name__ if error is not None else 'no exception')


_RUNNER: Optional[_Runner] = None
_RUNNER_LOCK = threading.Lock()


def _runner() -> _Runner:
    """The gate thread, started on first use, and again if the last one died."""
    global _RUNNER
    with _RUNNER_LOCK:
        if _RUNNER is None or _RUNNER.dead:
            _RUNNER = _Runner()
        return _RUNNER


def _libpq_version() -> int:
    """
    The libpq this process loaded (``psycopg2.extensions.libpq_version()``), 0 when it cannot be told.

    The library loaded, not the one psycopg2 was built against (``psycopg2.__libpq_version__``): a wheel built on
    one libpq can load another, and what the loaded one parses is what counts. Unknown (no such call, or it
    fails) is the conservative answer, 0: no parameter of :data:`NEWER_LIBPQ` is handed to it (each is refused by
    name) and only the version-independent :data:`LOOPBACK_PINS` are passed, so nothing it may not know reaches it.
    """
    try:
        import psycopg2.extensions  # noqa: PLC0415 - only a PostgreSQL target needs the driver

        return int(psycopg2.extensions.libpq_version() or 0)
    except Exception:  # noqa: BLE001 - any failure to tell is the same unknown version
        return 0


class _DaemonExecutor(concurrent.futures.Executor):
    """
    A few daemon threads for the gate's blocking calls (DNS, SCRAM's PBKDF2), started as needed, never joined.

    The loop's default executor is a ThreadPoolExecutor, whose threads the
    interpreter joins at exit: a DNS lookup stalled for minutes would hold
    the process's exit (R370's lesson). These threads are daemon threads.

    Args:
        workers: The most threads.
        name: Their name's stem.
    """

    def __init__(self, workers: int, name: str) -> None:
        """No thread yet."""
        self._workers = workers
        self._name = name
        self._queue: 'queue.SimpleQueue[Tuple[concurrent.futures.Future[Any], Callable[..., Any], Any, Any]]' = (
            queue.SimpleQueue()
        )
        self._lock = threading.Lock()
        self._started = 0
        self._idle = 0

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> 'concurrent.futures.Future[Any]':
        """Queue one call; a thread is started for it when none is idle and fewer than ``workers`` run."""
        future: 'concurrent.futures.Future[Any]' = concurrent.futures.Future()
        with self._lock:
            self._queue.put((future, fn, args, kwargs))
            if self._idle == 0 and self._started < self._workers:
                self._started += 1
                thread = threading.Thread(target=self._work, name=f'{self._name}-{self._started}', daemon=True)
                thread.start()
            else:
                self._idle = max(0, self._idle - 1)
        return future

    def _work(self) -> None:
        """Run queued calls for ever."""
        while True:
            future, fn, args, kwargs = self._queue.get()
            if future.set_running_or_notify_cancel():
                try:
                    result = fn(*args, **kwargs)
                except BaseException as error:  # noqa: BLE001 - the caller's future carries it
                    future.set_exception(error)
                else:
                    future.set_result(result)
            # Nothing of the call outlives it while the thread waits for the next
            del future, fn, args, kwargs
            with self._lock:
                self._idle += 1


#: The gate's daemon threads (:class:`_DaemonExecutor`).
_EXECUTOR = _DaemonExecutor(GATE_WORKERS, f'{GATE_THREAD}-worker')

#: Guards every gate's prepaid credit (``Gate.prepay``): set by the door's thread, taken on the gate's loop.
_CREDIT_LOCK = threading.Lock()

#: The numbers of gates given no party of their own (``gate/<n>``): each once in the process, never ``id()``,
#: which a later gate may reuse while bytes of an earlier one are still counted under it.
_GATE_NUMBERS = itertools.count(1)


def _listening_socket() -> socket.socket:
    """
    The listener's socket on 127.0.0.1 and an ephemeral port, bound so no other socket can share the port.

    Windows lets a socket of the same user bind a port already bound
    without ``SO_EXCLUSIVEADDRUSE`` (with ``SO_REUSEADDR``), and it would
    then receive the door's libpq and its token; ``SO_EXCLUSIVEADDRUSE``
    set before the bind refuses every such bind. Elsewhere a listening port
    is shared only when both sockets set ``SO_REUSEPORT``, which this one
    never does (nor ``SO_REUSEADDR``, which asyncio would set).

    Returns:
        The socket, listening, non-blocking.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == 'win32':
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(('127.0.0.1', 0))
        sock.listen(LISTEN_BACKLOG)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


def _shut(transport: Optional[asyncio.BaseTransport]) -> None:
    """Shut a transport's socket through a duplicate of its descriptor (a dead loop's transports cannot close)."""
    if transport is None:
        return
    try:
        sock = transport.get_extra_info('socket')
        if sock is None:
            return
        dup = socket.fromfd(sock.fileno(), socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, ValueError, AttributeError):
        return
    try:
        dup.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    finally:
        dup.close()


# ==== A cycle ====================================================================


class _Cycle:
    """
    One query cycle's bounds: from the frontend's Query (or Sync) to the backend's ReadyForQuery.

    Attributes:
        budget: The wire bytes its DataRows and CopyData may come to.
        mode: ``keep`` or ``pass``.
        deadline: When its pool waits end (the pool's clock).
        charged: The wire bytes charged so far.
        flag: Its flag once set (sticky): ``over_cap`` or ``memory``.
        notices: Notices forwarded.
        notice_bytes: Their bytes.
        errors: ErrorResponses forwarded.
        statuses: ParameterStatus messages forwarded.
        nulled: NULLed rows forwarded since its flag.
        passed: Bytes its pass rows reserved, given back at its ReadyForQuery (transient).
        forwarded: DataRows forwarded whole (kept or passed), so a flag can say whether any row moved first.
    """

    __slots__ = (
        'budget',
        'mode',
        'deadline',
        'charged',
        'flag',
        'notices',
        'notice_bytes',
        'errors',
        'statuses',
        'nulled',
        'passed',
        'forwarded',
    )

    def __init__(self, budget: int, mode: str, deadline: float) -> None:
        self.budget = budget
        self.mode = mode
        self.deadline = deadline
        self.charged = 0
        self.flag: Optional[str] = None
        self.notices = 0
        self.notice_bytes = 0
        self.errors = 0
        self.statuses = 0
        self.nulled = 0
        self.passed = 0
        self.forwarded = 0


# ==== One message's body, streamed ===============================================

#: What the gate does with a backend message's body (``_TAG``: a flagged cycle's CommandComplete, read whole
#: for its count, then forwarded as it is).
_FORWARD, _DISCARD, _NULLROW, _PASSROW, _NOTICE, _TAG = range(6)


class _Message:
    """
    A backend message being streamed: its action and its body bytes still to come.

    The rewriting actions keep only what they bound: the NULL row its column
    count, the pass row its columns of at most :data:`PASS_COLUMN`, the
    notice its fields of at most :data:`MAX_FIELD`.
    """

    __slots__ = (
        'kind',
        'action',
        'left',
        'body',
        'head',
        'ncols',
        'columns',
        'column_left',
        'column_keep',
        'column_buf',
        'out',
        'seen',
        'code',
        'value',
        'cut',
        'done',
        'reserved',
        'emitted',
    )

    def __init__(self, kind: bytes, action: int, body: int) -> None:
        self.kind = kind
        self.action = action
        self.left = body
        self.body = body
        self.head = bytearray()
        self.ncols = -1
        self.columns: List[bytes] = []
        self.column_left = -1
        self.column_keep = False
        self.column_buf = bytearray()
        self.out = bytearray()
        self.seen: Set[int] = set()
        self.code: Optional[int] = None
        self.value = bytearray()
        self.cut = False
        self.done = False
        self.reserved = False
        self.emitted = False


def _null_row(ncols: int) -> bytes:
    """A DataRow of ``ncols`` NULLs."""
    return b'D' + struct.pack('!IH', 4 + 2 + 4 * ncols, ncols) + b'\xff\xff\xff\xff' * ncols


def _utf8_cut(value: bytes) -> bytes:
    """A field's first bytes, cut back to a whole UTF-8 character, then ``...``."""
    end = len(value)
    back = 0
    while end > 0 and back < 4 and 0x80 <= value[end - 1] <= 0xBF:
        end -= 1
        back += 1
    if end > 0 and value[end - 1] >= 0xC0:
        end -= 1
    return bytes(value[:end]) + b'...'


# ==== The gate ===================================================================


class Gate:
    """
    One door PostgreSQL connection's gate: its listener, its upstream login, its relay and its bounds.

    Built by :func:`open_gate`; every method may be called from any thread
    and returns at once.

    Attributes:
        alive: False once the gate has closed or died (the door answers aborted).
    """

    def __init__(
        self, config: _Config, party: str, memory: DoorMemory, runner: _Runner, person: str = '', owner: str = ''
    ) -> None:
        """
        A gate not yet listening.

        Args:
            config: What it logs in upstream with.
            party: The org its reservations count under.
            memory: The byte pool.
            runner: The gate thread.
            person: The person its reservations also count under (a kinded id, ``user/<id>``).
            owner: The pipeline's owner they also count under (a kinded id, ``team/<tid>``).

        Each of the three empty is the gate's own (``gate/<n>``, a number never given twice), so it never
        merges with another's.
        """
        self.alive = True
        self._config: Optional[_Config] = config
        self._user = config.user
        self._dbname = config.dbname
        self._total = config.total_seconds
        self._keepalive_settings = dict(config.keepalives)
        self._memory = memory
        self._runner = runner
        self._loop = runner.loop
        self._token: Optional[bytes] = secrets.token_urlsafe(32).encode('ascii')
        own = f'gate/{next(_GATE_NUMBERS)}'
        self._holder = Holder(party or own, person=person or own, owner=owner or own)
        self._port = 0
        self._listen_sock: Optional[socket.socket] = None
        self._server: Optional[asyncio.AbstractServer] = None
        self._deadline_at = 0.0
        self._expiry: Optional[asyncio.TimerHandle] = None
        self._matched = False
        self._ended = False
        # The door closed it (close): a loop that dies before its _let_go runs gives everything back
        self._closing = False
        # The connections being read now, oldest first (MAX_LISTENER_STRANGERS), and the matched one's task
        self._strangers: Dict[asyncio.StreamWriter, None] = {}
        self._session_task: Optional['asyncio.Task[Any]'] = None
        # The two sides, once logged in
        self._down_reader: Optional[asyncio.StreamReader] = None
        self._down_writer: Optional[asyncio.StreamWriter] = None
        self._up_reader: Optional[asyncio.StreamReader] = None
        self._up_writer: Optional[asyncio.StreamWriter] = None
        self._pumps: List['asyncio.Task[None]'] = []
        # The database's own key and where it is (no password), for a cancel
        self._key: Optional[bytes] = None
        self._target: Optional[Upstream] = None
        self._cancelling = False
        self._side: Set['asyncio.Task[None]'] = set()
        # The cycles: queued arms, the cycles open, and the one between them
        self._arm_lock = threading.Lock()
        self._armed: Optional[Tuple[int, str, Optional[float]]] = None
        self._default: Tuple[int, str, Optional[float]] = (DEFAULT_REPLY_BYTES, 'keep', None)
        self._cycles: Deque[_Cycle] = collections.deque()
        self._idle: Optional[_Cycle] = None
        self._flag: Optional[str] = None
        self._flag_count: Optional[int] = None
        # Whether the pooler ended this client's wait for a server connection (POOLER_WAIT_ENDED); never reset
        self._pooler_wait_ended = False
        self._flag_rows = 0
        self._message: Optional[_Message] = None
        # The largest message libpq received through the gate since it opened, in wire bytes (largest_message):
        # libpq's input buffer grew to fit it and keeps that size while the connection lives
        self._largest = 0
        runner.add(self)

    def __repr__(self) -> str:
        """Its port and state: never the token, the DSN or a host."""
        return f'Gate(port={self._port}, alive={self.alive})'

    # ---- The door's side --------------------------------------------------------

    @property
    def connect_seconds(self) -> float:
        """The seconds the whole connect may take (every host's turn): a libpq connect_timeout that covers it."""
        return self._total

    def libpq_params(self) -> Dict[str, str]:
        """
        What libpq connects to the gate with: loopback, no TLS, no GSS, the DSN's user and database, the token.

        Returns:
            ``psycopg2.connect`` keywords: host, port, user, dbname and the
            token, and every parameter of :data:`LOOPBACK_PINS` the linked
            libpq knows, so no PG* variable of the server's environment
            changes the leg. The password is empty once the token is burned.
        """
        params = {
            'host': '127.0.0.1',
            'port': str(self._port),
            'user': self._user,
            'dbname': self._dbname,
            'password': (self._token or b'').decode('ascii'),
        }
        version = _libpq_version()
        for name, value, since in LOOPBACK_PINS:
            if version >= since:
                params[name] = value
        return params

    def arm(self, reply_bytes_left: int, *, mode: str = 'keep', deadline: Optional[float] = None) -> None:
        """
        Queue the next cycle's budget: taken at the frontend's next Query (or Sync), never at once.

        One arm is queued at a time: a later arm before that Query replaces it.
        psycopg2's own bare BEGIN never takes it (:func:`is_bare_begin`).

        Args:
            reply_bytes_left: The reply bytes the door has left; the cycle's
                DataRows and CopyData may come to 1.5 x this in wire bytes,
                at most what keeps the operation under its parties' cap.
            mode: ``keep`` (flag past the budget) or ``pass`` (NULL every column over 1 KiB, no flag).
            deadline: When its pool waits end (``time.monotonic()``); None: :data:`DEFAULT_POOL_WAIT` from its start.
                The pool's own ceiling (``RR_DOORS_POOL_WAIT``, for the door's whole operation:
                :meth:`begin_operation`) ends every wait sooner when it comes first.

        Raises:
            ValueError: A mode that is not one of :data:`MODES`.
        """
        if mode not in MODES:
            raise ValueError(f'mode must be one of {", ".join(MODES)}')
        with self._arm_lock:
            self._armed = (max(0, int(reply_bytes_left)), mode, deadline)

    def arm_default(self, reply_bytes_left: Optional[int] = None, *, deadline: Optional[float] = None) -> None:
        """
        Set what every cycle no :meth:`arm` reached takes, until set again (``keep`` mode).

        For a door that bounds a whole operation the same way (the vector
        and graph doors): its cap and its deadline, for every statement it
        sends. None restores the cap with no deadline of its own.

        Args:
            reply_bytes_left: The reply bytes, or None for the cap.
            deadline: When pool waits end (``time.monotonic()``), or None.
        """
        reply = DEFAULT_REPLY_BYTES if reply_bytes_left is None else max(0, int(reply_bytes_left))
        with self._arm_lock:
            self._default = (reply, 'keep', deadline)

    def flagged(self) -> Optional[str]:
        """
        The flag of the latest cycle: None, ``over_cap`` or ``memory``.

        Set before the cycle's first NULLed row is forwarded, and reset when
        the next cycle starts; read after execute() returns, it is that
        statement's.

        Returns:
            The flag.
        """
        return self._flag

    def pooler_wait_ended(self) -> bool:
        """
        Whether the pooler ended this connection while it waited for a server connection (:data:`POOLER_WAIT_ENDED`).

        PgBouncer gives a database at most its max_db_connections server
        connections; a client past them waits, and at query_wait_timeout is
        sent this error and closed. Nothing of its statement ran.

        Returns:
            True once that error came through this gate.
        """
        return self._pooler_wait_ended

    def flagged_count(self) -> Optional[int]:
        """
        The row count of the latest flagged cycle's CommandComplete tag, or None.

        A flagged cycle forwards at most :data:`MAX_NULL_ROWS` NULLed rows
        and discards the rest, so psycopg2's ``rowcount`` for a row-returning
        statement (PQntuples: the rows libpq received) is not what the
        statement moved; this is (``FETCH 5`` is 5).

        Returns:
            The count; None when the latest cycle was not flagged or its tag carried no count.
        """
        return self._flag_count

    def flagged_rows(self) -> int:
        """
        The DataRows the latest flagged cycle forwarded whole before its flag (0 when none moved first, or no flag).

        A door tells a statement no row of which moved (``busy``) from one
        whose rows had begun to move (its timeout or its transaction's
        words) by this.

        Returns:
            Rows, 0 or more.
        """
        return self._flag_rows

    def largest_message(self) -> int:
        """
        The largest backend message libpq has received through this gate since it opened, in wire bytes.

        Every message the gate writes to libpq is counted at its exact length
        as written: one forwarded whole by its header's length (read before
        libpq sees a byte of it), one the gate rewrote (a NULLed row, a pass
        row, a notice cut short) by what it became. libpq's input buffer
        doubles to fit the largest message and never shrinks while the
        connection lives, so this, not a door's estimate of the rows it read,
        is what decides whether a connection's buffer is dropped or counted
        (:func:`gate_largest`): rows past a cut, rows of a flagged batch, a
        plain cursor's rows nobody fetched and a COPY's data included, and a
        value of any type at its wire size. Written on the gate's thread,
        read by the door's after its statement returns; never goes down.

        Returns:
            Bytes, 0 before any message.
        """
        return self._largest

    def _sent(self, size: int) -> None:
        """Note a message of ``size`` wire bytes written to libpq (:meth:`largest_message`)."""
        if size > self._largest:
            self._largest = size

    def memory_limit(self) -> str:
        """
        The limit that held this connection's latest refused reservation in the byte pool (``memory`` rule 8).

        Read with a ``memory`` flag (:meth:`flagged`), or after
        :meth:`reserve` returned False, so the door's refusal names it
        (:func:`~.memory.short_of`): the pipeline's owner, the org, the
        person, or the pool.

        Returns:
            One of :data:`~.memory.LIMITS`; the pool's when none was refused.
        """
        return self._holder.limit or LIMIT_POOL

    def begin_operation(self, budget: Optional[WaitBudget] = None) -> None:
        """
        The door starts an operation on this connection: its pool waits from here share one budget (``memory`` rule 3).

        Every wait in the byte pool's line until the next call, the door's
        own (:meth:`reserve`) and the relay's for each row, every statement
        and FETCH of the operation, draws on ``RR_DOORS_POOL_WAIT`` seconds
        in all; what earlier operations waited is forgotten. The operation's
        own budget is shared by every gate it uses, one opened
        mid-operation too; None gives this gate a budget of its own. Returns
        at once (any thread).

        Args:
            budget: The door call's :class:`~.memory.WaitBudget`, or None.
        """
        self._memory.begin(self._holder, budget)

    def pool_waited(self) -> float:
        """
        The seconds the running operation has waited in the byte pool's line on this connection (``memory`` rule 3).

        Returns:
            Seconds, 0 when it never waited since :meth:`begin_operation`.
        """
        return self._holder.waited

    def wait_limit(self) -> str:
        """
        The limit that held the running operation's latest wait in the byte pool (``memory`` rule 8), granted or not.

        What a timeout of an operation that waited names (:meth:`pool_waited`
        above zero), in place of the statement's own timeout.

        Returns:
            One of :data:`~.memory.LIMITS`; the pool's when it never waited.
        """
        return self._holder.wait_limit or LIMIT_POOL

    def settle(self, held: int) -> None:
        """
        Set this connection's reservation down to what its operation actually holds; returns at once (any thread).

        The door calls it after each batch it consumed, with the bytes it
        holds now (the reply bytes it keeps, a chunked row's parts in
        progress, its cursor's page; 0 for rows passed over): what arrived
        beyond them (rows dropped, the PGresult's text) is given back. It
        never raises the reservation. A gate that ended by itself still
        holds what it held, so this settles it the same way.

        Args:
            held: The bytes the operation holds.
        """
        self._memory.settle(self._holder, max(0, int(held)))

    def release(self) -> None:
        """Give back this connection's reservation in the byte pool (the door, at its operation's end)."""
        self.prepay(0)
        self._memory.release(self._holder)

    def prepay(self, size: int) -> None:
        """
        Let the next DataRows draw up to ``size`` of what this connection already holds, instead of new pool bytes.

        The door reserves a large row whole at its first part
        (:meth:`reserve`); while its parts arrive, they cost the row's
        reservation, not the pool's room, so a row half read never waits in
        line for its own parts (which would hold its reservation while it
        waited: twelve such rows filled the pool and waited on each other).
        Set after each settle; 0 clears it. Never more than the connection holds.

        Args:
            size: Bytes.
        """
        with _CREDIT_LOCK:
            self._credit = max(0, min(int(size), self._holder.held))

    @property
    def held(self) -> int:
        """The bytes this connection holds in the byte pool now."""
        return self._holder.held

    def try_reserve(self, size: int) -> bool:
        """
        Reserve ``size`` more bytes for this connection only when the pool grants them at once; never waits (any thread).

        Args:
            size: Bytes.

        Returns:
            True when reserved; False when they do not fit now, or a waiter of its parties is ahead.
        """
        size = max(0, int(size))
        # No limit note on a refusal: no caller sees it (the old path's own ask follows), so a later refusal on this
        # connection never names the limit that held only this ask
        return size == 0 or self._memory.try_reserve(self._holder, size, note=False)

    def reserve(self, size: int, deadline: Optional[float] = None) -> bool:
        """
        Reserve ``size`` more bytes for this connection, waiting in the pool's line; blocks the caller.

        The door calls it from its worker thread when a chunked row's first
        part arrives, with the row's cost (:func:`~.charge.row_charge`),
        before a byte of the row is decoded. The wait runs on the gate's own
        loop and ends as every pool wait does: the earlier of ``deadline``
        and what is left of the operation's ``RR_DOORS_POOL_WAIT`` seconds,
        which the relay's waits for the row's parts draw on too
        (:meth:`begin_operation`).

        A loop that is gone answers nothing: one that died, or
        stopped and was never closed, runs no coroutine queued on it and
        raises nothing. So a loop not running is a refusal at once, and the
        door thread waits for the loop's answer no longer than the wait's own
        bound (the earlier of ``deadline`` and the pool's ceiling) and
        :data:`RESERVE_GRACE` more; then the wait is cancelled and refused.

        Args:
            size: Bytes.
            deadline: When the wait ends (``time.monotonic()``); None: :data:`DEFAULT_POOL_WAIT` from now.

        Returns:
            True when reserved; False when the wait ended first, or the gate's loop is gone or never answered.
        """
        size = max(0, int(size))
        if size == 0:
            return True
        if self._memory.try_reserve(self._holder, size):
            return True
        if self._loop_gone():
            return False
        now = self._memory.clock()
        until = deadline if deadline is not None else now + DEFAULT_POOL_WAIT
        bound = max(0.0, min(until - now, float(getattr(self._memory, 'pool_wait', DEFAULT_POOL_WAIT))))
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._memory.reserve(self._holder, size, until, executor=_EXECUTOR), self._loop
            )
        except RuntimeError:
            return False
        try:
            return bool(future.result(bound + RESERVE_GRACE))
        except concurrent.futures.TimeoutError:
            # The loop never answered: the wait is cancelled where it is queued (if the loop ever runs it), refused
            # here; one that was answered meanwhile keeps its answer. A grant that lands after the cancel stays on
            # the holder (counted, never lost), given back at the operation's end
            if future.cancel():
                return False
            try:
                return bool(future.result(0))
            except Exception:  # noqa: BLE001 - a wait that could not run reserved nothing
                return False
        except Exception:  # noqa: BLE001 - a wait that could not run reserved nothing
            return False

    def hand_over(self, size: int) -> Optional[Charge]:
        """
        Move up to ``size`` of this connection's bytes to a reply's charge; None when it holds none.

        The bytes stay counted under the same org, person and owner until the
        charge is released (the reply's frame written): a reply outlives the
        door's operation, and so does what it holds. A gate that ended by
        itself (the database or libpq closed its side) still holds what it
        held, so its rows' bytes go with the reply all the same.

        Args:
            size: Bytes.

        Returns:
            The charge, or None.
        """
        moved = self._memory.hand_over(self._holder, size)
        if moved <= 0:
            return None
        holder = self._holder
        return Charge(self._memory, holder.party, holder.person, holder.owner, moved)

    def cancel(self) -> None:
        """Send the database a CancelRequest with its own key, on a fresh connection; returns at once."""
        self._soon(self._start_cancel)

    def close(self) -> None:
        """
        Close both sides and give back everything it holds; returns at once.

        The door lets the gate go: what it holds is given back, the bytes its
        own end kept for the door (:meth:`_end`) included, on a gate that
        already ended too.

        A loop that cannot take the close gives everything back on the
        calling thread: one already gone, and one that stops right
        after the close is queued on it (it then never runs, and its dying
        thread finds the gate closing: :class:`_Runner`).
        """
        self._closing = True
        if self._loop_gone() or not self._soon(self._let_go):
            self._die()
            return
        if self._loop_gone():
            # Stopped between the check and the queue: the _let_go queued never runs
            self._die()

    def sever(self) -> None:
        """
        End the gate for a cancel past its grace: both sides closed, what it holds kept counted; returns at once.

        The cancel's last step (``graph.sever``) runs on the canceller's
        thread while the door's worker may still be shaping a row it read:
        the operation's reservation is what counts that row. So the gate ends
        as when the database closes its side (:meth:`_end`: its holder ended
        in the pool, nothing granted to it again, what it holds kept), and
        the worker gives the bytes back in its own ``finally``
        (:meth:`release`, then :meth:`close`), once it has let the row go.

        A loop that cannot take it ends the gate from here, the holder's
        bytes kept the same way.
        """
        if self._loop_gone() or not self._soon(lambda: self._end('severed by a cancel')):
            self._die(keep=True)
            return
        if self._loop_gone():
            # Stopped between the check and the queue: the _end queued never runs
            self._die(keep=True)

    def _loop_gone(self) -> bool:
        """Whether the gate thread's loop no longer runs (it died, or stopped unclosed): nothing queued on it runs."""
        return bool(self._runner.dead) or not self._loop.is_running()

    def _let_go(self) -> None:
        """The door's close, on the gate thread: the gate ended, then everything it holds given back (after its end)."""
        self._end('closed by the door')
        self._memory.release(self._holder)

    def _soon(self, fn: Callable[[], None]) -> bool:
        """
        Run on the gate thread.

        Returns:
            True when it is queued; False when the loop is gone (the gate is
            then dead, what it holds kept for its door, as at :meth:`_end`).
        """
        try:
            self._loop.call_soon_threadsafe(fn)
        except RuntimeError:
            self._die(keep=True)
            return False
        return True

    # ---- The listener -----------------------------------------------------------

    async def _listen(self) -> int:
        """
        Put the listener up on loopback, bound exclusively, its deadline the whole connect's; return its port.

        Raises:
            ConnectionAbortedError: The gate ended before its listener was up (its socket is closed).
        """
        # Step 1: the socket, kept raw so a dead loop can still close it (_die)
        if self._ended:
            raise ConnectionAbortedError('the gate ended before it listened')
        sock = _listening_socket()
        self._listen_sock = sock
        try:
            # With sock= and start_serving=False nothing here yields, so nothing can cancel it half made
            server = await asyncio.start_server(self._accepted, sock=sock, backlog=LISTEN_BACKLOG, start_serving=False)
        except BaseException:
            self._listen_sock = None
            sock.close()
            raise
        self._server = server
        self._port = sock.getsockname()[1]
        self._deadline_at = self._loop.time() + self._total
        self._expiry = self._loop.call_later(self._total, self._expired)

        # Step 2: serving; a gate that ended meanwhile (open_gate gave up on a stalled loop) closes it at once
        await server.start_serving()
        if self._ended:
            self._close_listener()
            raise ConnectionAbortedError('the gate ended before it listened')
        return self._port

    def _expired(self) -> None:
        """The connect deadline: no match yet, so the listener closes and the gate is dead."""
        self._expiry = None
        if not self._matched:
            _log.info('A doors gate closed its listener: no connection presented its token in time')
            self._end('the connect deadline passed')

    def _close_listener(self) -> None:
        """Stop accepting: the server closes its socket (or the raw socket, when no server was made of it)."""
        if self._server is not None:
            self._server.close()
            self._server = None
        elif self._listen_sock is not None:
            self._listen_sock.close()
        self._listen_sock = None

    async def _accepted(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        One accepted socket: the door's libpq if it presents the token, else a stranger, closed.

        Args:
            reader: Its stream, read side.
            writer: Its stream, write side.
        """
        if self._matched or self._ended:
            writer.transport.abort()
            return

        # Step 1: read it, room made at a cap by closing the oldest still being read (the newest is always read)
        self._admit(writer)
        try:
            params = await asyncio.wait_for(self._prove(reader, writer), STRANGER_SECONDS)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError, _Fail):
            params = None
        finally:
            self._strangers.pop(writer, None)
            self._runner.strangers.pop(writer, None)
        if params is None or self._matched or self._ended:
            peer = writer.get_extra_info('peername')
            _log.info('A doors gate closed a connection that presented no token (port %s)', peer[1] if peer else '?')
            # Closed after what it was answered (its N's) goes out, and aborted after CLOSE_GRACE whatever is left:
            # an abort at once discards writes not yet sent, which on Windows' proactor loop are the N's a drain
            # already let go of (the overlapped send still pending), so the stranger read fewer than it was sent
            transport = writer.transport
            transport.close()
            self._loop.call_later(CLOSE_GRACE, transport.abort)
            return

        # Step 2: the token is burned at its match, and the listener closes; the session is this task, which
        # _end cancels (a close during the upstream login leaves no session behind)
        self._matched = True
        self._token = None
        self._close_listener()
        self._session_task = asyncio.current_task()
        try:
            await self._session(reader, writer, params)
        except Exception as error:  # noqa: BLE001 - a session's end is logged by its type, never its data
            _log.warning('A doors gate session ended: %s', type(error).__name__)
            self._end('a failure in its session')

    def _admit(self, writer: asyncio.StreamWriter) -> None:
        """
        Count a connection being read; at :data:`MAX_LISTENER_STRANGERS` or :data:`MAX_STRANGERS`, close the oldest.

        Closing the oldest, never the newest, keeps the door's own libpq
        (which proves itself within one loopback round trip) from being
        turned away by connections that hold their read open.
        """
        runner = self._runner
        if len(self._strangers) >= MAX_LISTENER_STRANGERS:
            _evict(runner, next(iter(self._strangers)))
        elif len(runner.strangers) >= MAX_STRANGERS:
            _evict(runner, next(iter(runner.strangers)))
        self._strangers[writer] = None
        runner.strangers[writer] = self

    async def _prove(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Optional[Dict[str, str]]:
        """
        Read a connection's startup and password, at most :data:`MAX_STRANGER_BYTES` of them.

        Returns:
            Its startup parameters when its password is the token; None otherwise.
        """
        budget = MAX_STRANGER_BYTES
        body = b''
        for asked in range(MAX_NEGOTIATIONS + 1):
            length = struct.unpack('!I', await reader.readexactly(4))[0]
            if not 8 <= length <= budget:
                return None
            budget -= length
            body = await reader.readexactly(length - 4)
            code = struct.unpack_from('!I', body, 0)[0]
            if code in (SSL_REQUEST, GSSENC_REQUEST) and length == 8:
                if asked == MAX_NEGOTIATIONS:
                    # One more encryption request than a client makes (one GSS, one SSL): no third N
                    return None
                writer.write(b'N')
                await writer.drain()
                continue
            break
        else:
            return None
        code = struct.unpack_from('!I', body, 0)[0]
        if code == CANCEL_REQUEST or code >> 16 != 3:
            return None
        params = _parameters(body[4:])
        extensions = [name for name in params if name.startswith('_pq_.')]
        if code & 0xFFFF or extensions:
            # Protocol 3.0 is what the gate speaks: say so, as a server does, and go on
            listed = b''.join(name.encode('utf-8', 'surrogateescape') + b'\x00' for name in extensions)
            writer.write(_message(b'v', struct.pack('!ii', 0, len(extensions)) + listed))
        writer.write(_message(b'R', struct.pack('!i', AUTH_CLEARTEXT)))
        await writer.drain()
        head = await reader.readexactly(5)
        length = struct.unpack_from('!I', head, 1)[0]
        if head[:1] != b'p' or not 5 <= length <= budget:
            return None
        password = await reader.readexactly(length - 4)
        token = self._token
        if token is None or not password.endswith(b'\x00') or not hmac.compare_digest(password[:-1], token):
            return None
        return {name: value for name, value in params.items() if not name.startswith('_pq_.')}

    # ---- The upstream login -----------------------------------------------------

    async def _session(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, params: Dict[str, str]
    ) -> None:
        """
        The matched connection's session: the upstream login within the connect deadline, then the relay.

        Args:
            reader: libpq's stream, read side.
            writer: libpq's stream, write side.
            params: libpq's startup parameters.
        """
        self._down_reader, self._down_writer = reader, writer
        left = max(0.001, self._deadline_at - self._loop.time())
        try:
            messages = await asyncio.wait_for(self._login(params), left)
        except Exception as error:  # noqa: BLE001 - every failure is a fixed sentence to libpq
            sqlstate, words = _login_words(error)
            _log.info('A doors gate could not log in to its database (%s): %s', sqlstate, words)
            # Dead before libpq can read the refusal: the send lets another thread run, and a caller woken by the
            # error must find the gate gone, not still alive until _end below runs
            self.alive = False
            try:
                writer.write(_error_response(sqlstate, words))
            except (ConnectionError, OSError, RuntimeError):
                pass
            self._end('the upstream login failed')
            return
        finally:
            # No secret outlives the login: the config holds the password
            self._config = None
            if self._expiry is not None:
                self._expiry.cancel()
                self._expiry = None
        if self._ended:
            # Closed while it logged in (a cancel that lost the race to the login's end): its session goes too
            self._drop_upstream()
            return

        # libpq's login: AuthenticationOk, then the database's messages, its key replaced by the gate's
        writer.write(_message(b'R', struct.pack('!i', AUTH_OK)))
        for kind, body in messages:
            if kind == b'K':
                self._key = bytes(body)
                body = GATE_KEY
            writer.write(_message(kind, body))
        await writer.drain()

        # The relay, until either side ends; its end closes both in the same step
        self._pumps = [self._loop.create_task(self._pump_up()), self._loop.create_task(self._pump_down())]
        await asyncio.gather(*self._pumps, return_exceptions=True)

    async def _login(self, params: Dict[str, str]) -> List[Tuple[bytes, bytes]]:
        """
        Log in upstream, walking a host list as libpq does.

        Returns:
            The database's messages after its login, up to ReadyForQuery.

        Raises:
            LoginRefused, _Fail: As one host's login raises them, or none answered as asked.
        """
        config = self._config
        assert config is not None
        upstream = config.upstream
        single = not upstream.alternates
        sent = dict(config.passed)
        sent.update((name, value) for name, value in params.items() if name not in _NOT_PASSED)
        refused: Optional[_Refusal] = None
        skipped = False
        gone: Set[str] = set()
        for wanted, candidate in host_order(upstream):
            if candidate.host in gone:
                continue
            try:
                messages = await self._within_host(config, candidate, self._login_on(config, candidate, sent, wanted))
            except (LoginRefused, _Fail, OSError, asyncio.IncompleteReadError) as error:
                self._drop_upstream()
                if single or not try_next_host(error):
                    raise
                skipped = True
                if isinstance(error, _Refusal):
                    refused = error
                if isinstance(error, LoginRefused) and error.code in ('upstream_unreachable', 'upstream_timeout'):
                    gone.add(candidate.host)
                continue
            if messages is None:
                self._drop_upstream()
                continue
            return messages
        if refused is not None:
            raise refused
        if skipped and upstream.target_session_attrs == 'any':
            raise LoginRefused('upstream_unreachable', 'No host of the door connection answers')
        raise LoginRefused(
            'no_suitable_host',
            f'No host of the door connection is a {upstream.target_session_attrs} server that answers',
        )

    @staticmethod
    async def _within_host(config: _Config, candidate: Upstream, work: Any) -> Any:
        """One host's whole login (DNS, connect, TLS, authentication) within libpq's per-host bound."""
        try:
            return await asyncio.wait_for(work, config.host_seconds)
        except asyncio.TimeoutError:
            raise LoginRefused('upstream_timeout', f'{candidate.host} did not finish the login in time') from None

    async def _login_on(
        self, config: _Config, candidate: Upstream, sent: Dict[str, str], wanted: str
    ) -> Optional[List[Tuple[bytes, bytes]]]:
        """
        One host's login: open, TLS, startup, authentication, its messages to ReadyForQuery.

        Returns:
            The messages, or None when the server answered but is not the kind ``wanted`` asks for.
        """
        reader, writer, resolved = await self._open(config, candidate)
        self._up_reader, self._up_writer = reader, writer
        if self._ended:
            # Closed while it connected: _end closed the sides it saw, not this one
            self._drop_upstream()
            raise asyncio.CancelledError()
        # The hosted rule, on the addresses the host resolved to; the policy kept is the one a cancel goes under too
        candidate = await self._hosted_tls(config, candidate, resolved)
        await _negotiate_tls(reader, writer, candidate)
        writer.write(_startup_message(candidate, sent))
        await writer.drain()
        secret = [candidate.password]
        await _authenticate(
            reader,
            writer,
            candidate,
            secret,
            self._derive,
            channel_binding=config.channel_binding,
            allowed=_allowed(config.require_auth),
        )
        messages: List[Tuple[bytes, bytes]] = []
        held = 0
        while True:
            kind, body = await _upstream_message(reader)
            if kind == b'E':
                raise _upstream_refusal(candidate, body, secret)
            held = _hold(messages, held, kind, body)
            if kind == b'Z':
                break
        if wanted != 'any' and not await session_suits(reader, writer, messages, wanted, candidate, secret):
            return None
        peer = writer.get_extra_info('peername')
        try:
            addresses: Tuple[Any, ...] = (ipaddress.ip_address(peer[0]),)
        except (TypeError, IndexError, ValueError):
            addresses = ()
        self._target = dataclasses.replace(candidate, password='', addresses=addresses, alternates=())
        return messages

    async def _open(
        self, config: _Config, candidate: Upstream
    ) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter, List[str]]:
        """
        A TCP connection to the host's first address that answers (DNS async on the loop), its keepalives set.

        Returns:
            Its two streams, and every address the host resolved to (its hostaddr alone, when the DSN names one).

        Raises:
            LoginRefused: ``upstream_unreachable`` when no address answers.
        """
        name, addr = config.names[candidate.host]
        addresses: List[str] = []
        if addr:
            addresses = [addr]
        else:
            try:
                infos = await self._loop.run_in_executor(
                    _EXECUTOR, functools.partial(socket.getaddrinfo, name, candidate.port, type=socket.SOCK_STREAM)
                )
            except OSError:
                infos = []
            for info in infos:
                address = str(info[4][0])
                if address not in addresses:
                    addresses.append(address)
        for address in addresses:
            try:
                reader, writer = await asyncio.open_connection(address, candidate.port)
            except OSError:
                continue
            _keepalives(writer, config.keepalives)
            return reader, writer, addresses
        raise LoginRefused('upstream_unreachable', f'{candidate.host} does not answer')

    async def _hosted_tls(self, config: _Config, candidate: Upstream, addresses: List[str]) -> Upstream:
        """
        One host's TLS policy under the login lane's hosted rule (R75): :meth:`TlsPolicy.mode_for`.

        On the hosted server a host with any public address is reached over
        ``verify-full`` whatever the DSN's sslmode, its name checked against
        the certificate, as the login lane reaches it. A private or loopback
        host, and every host on a server of your own, keeps the DSN's policy.
        The stricter context is built on the gate's daemon threads (its
        certificate files are read), never on the loop.

        Args:
            config: The gate's configuration.
            candidate: The host's upstream, its policy the DSN's.
            addresses: The addresses the host resolved to.

        Returns:
            The upstream, its policy replaced when the rule makes it stricter.

        Raises:
            LoginRefused: ``tls_failed`` when the DSN's certificate files do not load for ``verify-full``.
        """
        checked = []
        for address in addresses:
            try:
                checked.append(ipaddress.ip_address(address))
            except ValueError:
                continue
        mode = TlsPolicy.mode_for(checked, candidate.tls.mode, config.hosted)
        if mode == candidate.tls.mode:
            return candidate
        try:
            context, client = await self._loop.run_in_executor(
                _EXECUTOR, functools.partial(_tls_context, mode, config.tls_params)
            )
        except GateRefusal as error:
            # Its words name the parameter, never its value or the DSN
            raise LoginRefused(
                'tls_failed', f'The hosted server reaches a public database over verify-full TLS only, and {error}'
            ) from None
        policy = TlsPolicy(mode, context, config.names[candidate.host][0], client)
        return dataclasses.replace(candidate, tls=policy)

    async def _derive(self, password: bytes, salt: bytes, iterations: int) -> bytes:
        """SCRAM's PBKDF2 on the gate's daemon threads, never on the loop (``_Scram`` bounds the rounds)."""
        return await self._loop.run_in_executor(
            _EXECUTOR, functools.partial(hashlib.pbkdf2_hmac, 'sha256', password, salt, iterations)
        )

    def _drop_upstream(self) -> None:
        """Close a host's connection given up on."""
        if self._up_writer is not None:
            self._up_writer.transport.abort()
        self._up_reader = self._up_writer = None

    # ---- The relay --------------------------------------------------------------

    def _start_cycle(self, take_arm: bool = True) -> None:
        """
        The frontend's Query or Sync: a cycle opens with the queued arm, else the default; the flag resets.

        Args:
            take_arm: False for psycopg2's own bare BEGIN: its cycle takes the
                default and leaves the arm queued for the door's statement.
        """
        with self._arm_lock:
            armed = self._armed if take_arm else None
            if take_arm:
                self._armed = None
            reply, mode, deadline = armed if armed is not None else self._default
        self._cycles.append(self._new_cycle(reply, mode, deadline))
        self._flag = None
        self._flag_count = None
        self._flag_rows = 0

    def _new_cycle(self, reply: int, mode: str, deadline: Optional[float]) -> _Cycle:
        """A cycle's bounds: 1.5 x the reply bytes, held under the parties' cap (``DoorMemory.arm_ceiling``)."""
        budget = min(int(WIRE_FACTOR * reply), self._memory.arm_ceiling(self._holder))
        until = deadline if deadline is not None else self._memory.clock() + DEFAULT_POOL_WAIT
        return _Cycle(budget, mode, until)

    def _cycle(self) -> _Cycle:
        """The cycle the backend's messages belong to: the oldest open, else the one between cycles."""
        if self._cycles:
            return self._cycles[0]
        if self._idle is None:
            with self._arm_lock:
                reply, mode, deadline = self._default
            self._idle = self._new_cycle(reply, mode, deadline)
        return self._idle

    def _end_cycle(self) -> None:
        """ReadyForQuery: the oldest cycle ends, its pass rows' reservation given back (transient)."""
        cycle = self._cycles.popleft() if self._cycles else self._idle
        self._idle = None
        if cycle is not None and cycle.passed:
            self._memory.release_some(self._holder, cycle.passed)
            cycle.passed = 0

    def _set_flag(self, cycle: _Cycle, flag: str) -> None:
        """Flag a cycle (sticky), before its first NULLed row is forwarded."""
        if cycle.flag is None:
            cycle.flag = flag
            self._flag_rows = cycle.forwarded
        self._flag = cycle.flag

    async def _pump_down(self) -> None:
        """The frontend (libpq) to the database: framed by type only, to open a cycle at each Query and Sync."""
        reader, writer = self._down_reader, self._up_writer
        assert reader is not None and writer is not None
        carry = b''
        left = 0
        try:
            while True:
                chunk = await reader.read(CHUNK)
                if not chunk:
                    return
                data = carry + chunk if carry else chunk
                carry = b''
                view = memoryview(data)
                pos, end = 0, len(data)
                while pos < end:
                    if left:
                        take = min(end - pos, left)
                        pos += take
                        left -= take
                        continue
                    if end - pos < 5:
                        carry = bytes(view[pos:])
                        break
                    kind = data[pos : pos + 1]
                    length = struct.unpack_from('!I', view, pos + 1)[0]
                    if length < MIN_MESSAGE:
                        raise _Close('libpq sent a message with a length under 4')
                    if kind == b'Q' and length - 4 <= MAX_BARE_BEGIN:
                        # A short Query is read whole first (carried across reads), so psycopg2's own BEGIN,
                        # sent before a transaction's first statement, never takes the door's arm for it
                        if end - pos < 1 + length:
                            carry = bytes(view[pos:])
                            break
                        self._start_cycle(take_arm=not is_bare_begin(bytes(view[pos + 5 : pos + 1 + length])))
                    elif kind in (b'Q', b'S'):
                        self._start_cycle()
                    left = 1 + length
                writer.write(data if not carry else bytes(view[: end - len(carry)]))
                await writer.drain()
        except _Close as close:
            _log.warning('A doors gate closed its session: %s', close)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._end('libpq closed its side')

    async def _pump_up(self) -> None:
        """The database to libpq: every message framed and bounded before libpq reads a byte of it."""
        reader, writer = self._up_reader, self._down_writer
        assert reader is not None and writer is not None
        carry = b''
        try:
            while True:
                chunk = await reader.read(CHUNK)
                if not chunk:
                    return
                carry = await self._from_upstream(carry + chunk if carry else chunk, writer)
                await writer.drain()
        except _Close as close:
            _log.warning('A doors gate closed its session: %s', close)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._end('the database closed its side')

    async def _from_upstream(self, data: bytes, writer: asyncio.StreamWriter) -> bytes:
        """
        Frame and bound one read's bytes; forward runs of in-budget messages as one slice each.

        Args:
            data: The bytes read (after any header carried from the last read).
            writer: libpq's stream.

        Returns:
            A header split by the read's end, carried to the next.

        Raises:
            _Close: A bound that closes the session.
        """
        view = memoryview(data)
        end = len(data)
        pos = 0
        # Where the run of bytes to forward as they are starts; None inside a message being rewritten (which
        # may have begun in an earlier read)
        current = self._message
        run: Optional[int] = 0 if current is None or current.action == _FORWARD else None

        def flush(upto: int) -> None:
            nonlocal run
            if run is not None:
                if upto > run:
                    writer.write(data if run == 0 and upto == end else bytes(view[run:upto]))
                run = upto

        while pos < end:
            message = self._message
            if message is not None:
                take = min(end - pos, message.left)
                if message.action != _FORWARD:
                    await self._feed(message, view[pos : pos + take], writer)
                pos += take
                message.left -= take
                if message.left == 0:
                    self._message = None
                    if message.action != _FORWARD:
                        await self._finish(message, writer)
                        run = pos
                continue
            if end - pos < 5:
                flush(pos)
                return bytes(view[pos:])
            kind = data[pos : pos + 1]
            length = struct.unpack_from('!I', view, pos + 1)[0]
            if length < MIN_MESSAGE or length > MAX_MESSAGE:
                raise _Close('the database sent a message length under 4 or over 1 GiB')
            # A DataRow is charged by its columns too: its count is read with its header, carried if split
            ncols = 0
            if kind == b'D' and length >= 6:
                if end - pos < 7:
                    flush(pos)
                    return bytes(view[pos:])
                ncols = struct.unpack_from('!H', view, pos + 5)[0]
            message = await self._decide(kind, length - 4, lambda: flush(pos), ncols)
            if message.action == _FORWARD:
                # Its type byte and its length (which counts itself): what libpq's buffer must hold of it
                self._sent(1 + length)
                if run is None:
                    run = pos
            else:
                flush(pos)
                run = None
            pos += 5
            if message.left:
                self._message = message
            elif message.action != _FORWARD:
                await self._finish(message, writer)
                run = pos
        flush(end)
        return b''

    async def _decide(self, kind: bytes, body: int, flush: Callable[[], None], ncols: int = 0) -> _Message:
        """
        What one backend message's header says to do with it (see the module's docstring).

        Args:
            kind: Its type.
            body: Its body's length.
            flush: Forwards the run before it, before a pool wait.
            ncols: A DataRow's column count (read with its header); 0 for any other message.

        Returns:
            The message to stream.

        Raises:
            _Close: A type or length that closes the session.
        """
        cycle = self._cycle()
        if kind == b'D':
            return await self._data_row(cycle, body, flush, ncols)
        if kind == b'd':
            return await self._copy_data(cycle, body, flush)
        if kind == b'N':
            if cycle.notices >= MAX_CYCLE_NOTICES or cycle.notice_bytes >= MAX_CYCLE_NOTICE_BYTES:
                return _Message(kind, _DISCARD, body)
            return _Message(kind, _NOTICE, body)
        if kind == b'E':
            if cycle.errors >= MAX_CYCLE_ERRORS:
                return _Message(kind, _DISCARD, body)
            return _Message(kind, _NOTICE, body)
        if kind in (b'A', b'K'):
            # Notifications are dropped, every one; a key after login is the gate's to ignore
            return _Message(kind, _DISCARD, body)
        if kind in CLOSING:
            raise _Close(f'the database sent a message of type {kind!r}, which the doors never ask for')
        limit = LIMITS.get(kind)
        if limit is None:
            raise _Close(f'the database sent a message of unknown type {kind!r}')
        if body > limit:
            raise _Close(f'the database sent a {kind!r} message over its bound of {limit} bytes')
        if kind == b'S':
            # Past the cap the session closes, never drops: a dropped report leaves libpq a stale value (a
            # quoting rule: standard_conforming_strings, client_encoding) the server has changed
            if cycle.statuses >= MAX_CYCLE_STATUSES:
                raise _Close(f'the database sent more than {MAX_CYCLE_STATUSES} parameter reports in one cycle')
            cycle.statuses += 1
        if kind == b'C' and cycle.flag is not None:
            # A flagged cycle's rows were cut short for libpq: the door counts by this tag (flagged_count)
            return _Message(kind, _TAG, body)
        if kind == b'Z':
            # The cycle ends before libpq reads its ReadyForQuery
            self._end_cycle()
        return _Message(kind, _FORWARD, body)

    def _nulled(self, cycle: _Cycle, body: int) -> _Message:
        """A row of a flagged cycle: the first :data:`MAX_NULL_ROWS` forwarded NULL, every later one discarded."""
        if cycle.nulled >= MAX_NULL_ROWS:
            return _Message(b'D', _DISCARD, body)
        cycle.nulled += 1
        return _Message(b'D', _NULLROW, body)

    async def _reserve(self, cycle: _Cycle, size: int, flush: Callable[[], None]) -> bool:
        """
        Reserve ``size`` bytes for this connection: at once, else after forwarding the run and waiting in line.

        The wait ends at the cycle's deadline or what is left of the pool's
        own ceiling (``RR_DOORS_POOL_WAIT``) for the door's operation, every
        wait of it together (:meth:`begin_operation`), the earlier; a short pool's sweep runs on
        the gate's own daemon threads (:data:`_EXECUTOR`), never the loop's
        default executor, and the wait never waits for it (those threads
        also resolve hosts and derive SCRAM keys).

        A row the door reserved whole at its first part pays for its
        parts from what it reserved (:meth:`prepay`): they never wait in the
        pool's line behind others while the row holds its own reservation.
        """
        if self._take_credit(size):
            return True
        if self._memory.try_reserve(self._holder, size):
            return True
        flush()
        return await self._memory.reserve(self._holder, size, cycle.deadline, executor=_EXECUTOR)

    def _take_credit(self, size: int) -> bool:
        """Take ``size`` from what the door prepaid for its row's parts, when that covers it."""
        with _CREDIT_LOCK:
            credit = getattr(self, '_credit', 0)
            if credit < size:
                return False
            self._credit = credit - size
            return True

    async def _data_row(self, cycle: _Cycle, body: int, flush: Callable[[], None], ncols: int = 0) -> _Message:
        """
        A DataRow: forwarded within the budget and the pool, NULLed past either, or rebuilt in pass mode.

        Its reservation is :func:`row_charge` of its wire bytes and its
        column count; a count over :data:`MAX_COLUMNS` closes the
        session (PostgreSQL never sends one).
        """
        size = 5 + body
        if ncols > MAX_COLUMNS:
            raise _Close(f'the database sent a row of more than {MAX_COLUMNS} columns')
        if cycle.flag is not None:
            # Sticky: once flagged, rows are NULLed (the first) or discarded, in either mode
            return self._nulled(cycle, body)
        charge = row_charge(size, ncols)
        if cycle.mode == 'pass':
            if body > PASS_COLUMN:
                # Rebuilt once its column count bounds what it forwards; reserved then (_reserve_pass)
                return _Message(b'D', _PASSROW, body)
            if not await self._reserve(cycle, charge, flush):
                self._set_flag(cycle, FLAG_MEMORY)
                return self._nulled(cycle, body)
            cycle.passed += charge
            cycle.forwarded += 1
            return _Message(b'D', _FORWARD, body)

        # keep: the discarded row is charged in full, so a smaller later row never fits after it (sticky)
        over = cycle.charged + size > cycle.budget
        cycle.charged += size
        if over:
            self._set_flag(cycle, FLAG_OVER_CAP)
            return self._nulled(cycle, body)
        if not await self._reserve(cycle, charge, flush):
            self._set_flag(cycle, FLAG_MEMORY)
            return self._nulled(cycle, body)
        cycle.forwarded += 1
        return _Message(b'D', _FORWARD, body)

    async def _copy_data(self, cycle: _Cycle, body: int, flush: Callable[[], None]) -> _Message:
        """CopyData: charged as a DataRow; a COPY stream cannot be padded, so past the budget the session closes."""
        size = 5 + body
        cycle.charged += size
        if cycle.charged > cycle.budget:
            raise _Close("a COPY reply passed the door's budget")
        if not await self._reserve(cycle, RESERVE_FACTOR * size, flush):
            raise _Close('a COPY reply waited for door memory past its deadline')
        return _Message(b'd', _FORWARD, body)

    async def _feed(self, message: _Message, part: memoryview, writer: asyncio.StreamWriter) -> None:
        """Stream part of a rewritten message's body: keep what its action bounds, drop the rest."""
        if message.action == _DISCARD:
            return
        if message.action == _NOTICE:
            self._feed_notice(message, bytes(part))
            return
        if message.action == _TAG:
            message.value += part
            return

        # A row: its column count first (the NULL row is forwarded as soon as it is known)
        index = 0
        if message.ncols < 0:
            need = 2 - len(message.head)
            message.head += part[:need]
            index = min(need, len(part))
            if len(message.head) < 2:
                return
            message.ncols = struct.unpack('!H', message.head)[0]
            if message.ncols > MAX_COLUMNS:
                raise _Close(f'the database sent a row of more than {MAX_COLUMNS} columns')
            if message.action == _PASSROW:
                message.action = await self._reserve_pass(message)
            if message.action == _NULLROW:
                stub = _null_row(message.ncols)
                writer.write(stub)
                self._sent(len(stub))
                message.emitted = True
        if message.action == _PASSROW:
            self._feed_pass(message, part[index:])

    async def _reserve_pass(self, message: _Message) -> int:
        """
        A pass row, once its column count bounds what it forwards: reserved by that, transiently (to its cycle's end).

        Returns:
            ``_PASSROW`` to rebuild it; ``_NULLROW`` or ``_DISCARD`` after a pool wait past its bound
            (flagged ``memory``), or in a cycle already flagged.
        """
        cycle = self._cycle()
        held = row_charge(5 + min(message.body, 2 + message.ncols * (4 + PASS_COLUMN)), message.ncols)
        if cycle.flag is not None:
            return self._nulled(cycle, message.body).action
        if not await self._reserve(cycle, held, lambda: None):
            self._set_flag(cycle, FLAG_MEMORY)
            return self._nulled(cycle, message.body).action
        cycle.passed += held
        cycle.forwarded += 1
        return _PASSROW

    @staticmethod
    def _feed_pass(message: _Message, part: memoryview) -> None:
        """A pass row's columns: those of at most :data:`PASS_COLUMN` kept, every other NULL, its bytes dropped."""
        index, size = 0, len(part)
        while index < size and len(message.columns) < message.ncols:
            if message.column_left < 0:
                # The column's length, 4 bytes, possibly split
                need = 4 - len(message.column_buf)
                message.column_buf += part[index : index + need]
                index += min(need, size - index)
                if len(message.column_buf) < 4:
                    return
                length = struct.unpack('!i', message.column_buf)[0]
                message.column_buf = bytearray()
                if length < 0:
                    message.columns.append(b'\xff\xff\xff\xff')
                    continue
                message.column_left = length
                message.column_keep = length <= PASS_COLUMN
                if message.column_left == 0:
                    message.columns.append(struct.pack('!i', 0))
                    message.column_left = -1
                continue
            take = min(size - index, message.column_left)
            if message.column_keep:
                message.value += part[index : index + take]
            index += take
            message.column_left -= take
            if message.column_left == 0:
                if message.column_keep:
                    message.columns.append(struct.pack('!i', len(message.value)) + bytes(message.value))
                else:
                    message.columns.append(b'\xff\xff\xff\xff')
                message.value = bytearray()
                message.column_left = -1

    @staticmethod
    def _feed_notice(message: _Message, part: bytes) -> None:
        """A notice's or error's fields: each kept once, to :data:`MAX_FIELD` bytes, within :data:`MAX_NOTICE`."""
        index, size = 0, len(part)
        while index < size and not message.done:
            if message.code is None:
                code = part[index]
                index += 1
                if code == 0:
                    message.done = True
                    break
                message.code = code
                message.value = bytearray()
                message.cut = False
                continue
            stop = part.find(b'\x00', index)
            upto = stop if stop >= 0 else size
            room = MAX_FIELD - len(message.value)
            if room > 0:
                message.value += part[index : index + min(room, upto - index)]
            if upto - index > max(room, 0):
                message.cut = True
            index = upto
            if stop < 0:
                return
            index += 1
            value = _utf8_cut(message.value) if message.cut else bytes(message.value)
            code, message.code = message.code, None
            if code in message.seen or len(message.out) + 2 + len(value) + 1 > MAX_NOTICE:
                continue
            message.seen.add(code)
            message.out += bytes((code,)) + value + b'\x00'

    async def _finish(self, message: _Message, writer: asyncio.StreamWriter) -> None:
        """A rewritten message whose body has all come: forward what it became, within its cycle's bounds."""
        cycle = self._cycle()
        if message.action == _TAG:
            tag = bytes(message.value)
            found = _TAG_COUNT.search(tag.rstrip(b'\x00'))
            self._flag_count = int(found.group(1)) if found else None
            writer.write(message.kind + struct.pack('!I', 4 + len(tag)) + tag)
            self._sent(5 + len(tag))
        elif message.action == _NULLROW and not message.emitted:
            # A row too short to carry its column count: a row of none
            writer.write(_null_row(0))
        elif message.action == _PASSROW:
            columns = message.columns + [b'\xff\xff\xff\xff'] * max(0, message.ncols - len(message.columns))
            row = struct.pack('!H', max(0, message.ncols)) + b''.join(columns)
            writer.write(b'D' + struct.pack('!I', 4 + len(row)) + row)
            self._sent(5 + len(row))
        elif message.action == _NOTICE:
            rewritten = message.kind + struct.pack('!I', 4 + len(message.out) + 1) + bytes(message.out) + b'\x00'
            if message.kind == b'E':
                cycle.errors += 1
                if POOLER_WAIT_ENDED in b'\x00' + bytes(message.out):
                    self._pooler_wait_ended = True
                writer.write(rewritten)
                self._sent(len(rewritten))
            elif cycle.notice_bytes + len(rewritten) <= MAX_CYCLE_NOTICE_BYTES:
                cycle.notices += 1
                cycle.notice_bytes += len(rewritten)
                writer.write(rewritten)
                self._sent(len(rewritten))
            else:
                cycle.notice_bytes = MAX_CYCLE_NOTICE_BYTES

    # ---- Cancel, end ------------------------------------------------------------

    def _start_cancel(self) -> None:
        """Start one cancel (on the loop); nothing when there is no session or one is on its way."""
        if self._key is None or self._target is None or self._cancelling or self._ended:
            return
        if not self._target.addresses:
            _log.info('A doors gate cancel was not sent: the session recorded no address to send it to')
            return
        self._cancelling = True
        task = self._loop.create_task(self._send_cancel(self._target, self._key))
        self._side.add(task)
        task.add_done_callback(self._side.discard)

    async def _send_cancel(self, target: Upstream, key: bytes) -> None:
        """A CancelRequest with the database's own key, on a connection of its own under the session's TLS policy."""
        writer: Optional[asyncio.StreamWriter] = None
        try:

            async def cancel() -> None:
                nonlocal writer
                reader, writer = await asyncio.open_connection(str(target.addresses[0]), target.port)
                # The cancel's socket keeps the session's keepalives, as libpq's own cancel does
                _keepalives(writer, self._keepalive_settings)
                await _negotiate_tls(reader, writer, target)
                forwarded = struct.pack('!I', CANCEL_REQUEST) + key
                writer.write(struct.pack('!I', len(forwarded) + 4) + forwarded)
                await writer.drain()
                # The database closes the connection once it has processed the cancel
                while await reader.read(CHUNK):
                    pass

            await asyncio.wait_for(cancel(), CANCEL_SECONDS)
        except Exception as error:  # noqa: BLE001 - a cancel that cannot land is logged by its type
            _log.info('A doors gate cancel could not reach its database (%s)', type(error).__name__)
        finally:
            self._cancelling = False
            if writer is not None:
                writer.transport.abort()

    def _end(self, why: str) -> None:
        """
        End the gate: both sides closed in this one step (aborted after :data:`CLOSE_GRACE`).

        The holder is ended in the pool first of all: its waiters leave
        the queue and nothing is granted to it again. What it holds stays
        counted: the door may still hold the statement's rows (the
        database closed its side after them), and gives the bytes back, or
        hands them to its reply, as it would on a live gate
        (:meth:`settle`, :meth:`release`, :meth:`hand_over`); its
        :meth:`close` gives back the rest. The session's task (an upstream
        login in progress) is cancelled with the pumps, and every connection
        still being read is closed.

        Args:
            why: Why, for the log.
        """
        if self._ended:
            return
        self._ended = True
        self.alive = False
        self._memory.end(self._holder, keep=True)
        self._token = None
        self._config = None
        self._close_listener()
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        for writer in (self._down_writer, self._up_writer):
            if writer is not None:
                transport = writer.transport
                transport.close()
                self._loop.call_later(CLOSE_GRACE, transport.abort)
        for stranger in list(self._strangers):
            self._runner.strangers.pop(stranger, None)
            stranger.transport.abort()
        self._strangers.clear()
        current = asyncio.current_task(self._loop) if self._loop.is_running() else None
        for task in [*self._pumps, self._session_task]:
            if task is not None and task is not current and not task.done():
                task.cancel()
        self._runner.discard(self)
        _log.debug('A doors gate ended: %s', why)

    def _die(self, keep: bool = False) -> None:
        """
        The gate thread's loop is gone: dead, its sockets shut from here, the pool given back.

        Shut through their descriptors (a dead loop's transports cannot
        close): both sides of a session, every connection still being read
        (a libpq inside :meth:`_prove` would otherwise wait out its
        connect_timeout), and the raw listening socket (a server's own
        sockets cannot be closed from outside its loop).

        Args:
            keep: True when the loop died under the gate: what it holds stays
                counted for its door, as at :meth:`_end`. False when the door
                lets it go (its close, a call that found the loop gone).
        """
        self._ended = True
        self.alive = False
        self._memory.end(self._holder, keep=keep)
        self._token = None
        self._config = None
        for writer in (self._down_writer, self._up_writer, *self._strangers):
            if writer is not None:
                _shut(writer.transport)
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass


def _evict(runner: _Runner, writer: asyncio.StreamWriter) -> None:
    """Close a connection still being read, to make room (its read then fails and its task ends)."""
    gate = runner.strangers.pop(writer, None)
    if gate is not None:
        gate._strangers.pop(writer, None)
    _log.debug('A doors gate closed the oldest connection it was reading, to read a newer one')
    writer.transport.abort()


def _keepalives(writer: asyncio.StreamWriter, settings: Dict[str, int]) -> None:
    """
    Set the upstream socket's keepalives as libpq does (on by default); never raises.

    An option the platform lacks or refuses is skipped, whatever it raises
    (Windows may refuse a TCP_KEEP* value an older stack does not take, as
    ``OSError`` or otherwise): a keepalive is a nicety, and its failure must
    never stop the login or the cancel it was set for.
    """
    try:
        sock = writer.get_extra_info('socket')
    except Exception:  # noqa: BLE001 - no socket to set: nothing to do
        return
    if sock is None:
        return
    options = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1 if settings.get('keepalives', 1) else 0)]
    if settings.get('keepalives', 1):
        for name, option in (
            ('keepalives_idle', 'TCP_KEEPIDLE'),
            ('keepalives_interval', 'TCP_KEEPINTVL'),
            ('keepalives_count', 'TCP_KEEPCNT'),
        ):
            if name in settings and hasattr(socket, option):
                options.append((socket.IPPROTO_TCP, getattr(socket, option), settings[name]))
    if 'tcp_user_timeout' in settings and hasattr(socket, 'TCP_USER_TIMEOUT'):
        options.append((socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, settings['tcp_user_timeout']))
    for level, option, value in options:
        try:
            sock.setsockopt(level, option, value)
        except Exception as error:  # noqa: BLE001 - a keepalive the platform refuses never stops the connection
            _log.debug('A doors gate keepalive option was not set (%s)', type(error).__name__)
            continue


def _allowed(require: Optional[Tuple[bool, FrozenSet[str]]]) -> Optional[Callable[[str], None]]:
    """
    The DSN's require_auth as ``_authenticate``'s ``allowed``: a method outside the list refused, nothing sent.

    Args:
        require: ``(negated, methods)``, or None for any method.

    Returns:
        The check, or None.
    """
    if require is None:
        return None
    negated, methods = require

    def check(method: str) -> None:
        if (method in methods) == negated:
            raise _Fail('28000', f'the database asked for authentication method {method}, which require_auth refuses')

    return check


def _login_words(error: BaseException) -> Tuple[str, str]:
    """
    What libpq's side is told of a failed upstream login: a SQLSTATE and the gate's own words, never the token.

    Args:
        error: What the login raised.

    Returns:
        ``(sqlstate, sentence)``.
    """
    if isinstance(error, _Fail):
        return error.sqlstate, error.message
    if isinstance(error, LoginRefused):
        return ('08001' if error.code != 'no_password' else '28000'), error.message
    if isinstance(error, asyncio.TimeoutError):
        return '08001', "the database did not finish the door connection's login in time"
    return '08006', "the door connection's login to the database broke off"


# ==== Opening a gate =============================================================


def open_gate(
    dsn: str,
    *,
    connect_timeout: Optional[float],
    party: str,
    person: str = '',
    owner: str = '',
    memory: Optional[DoorMemory] = None,
) -> Gate:
    """
    Open a gate for one door connection and return once its listener is up; libpq connects with :meth:`Gate.libpq_params`.

    Callable from any thread but the gate's own (it waits for the listener).
    The DSN is read and checked here (certificate files too), so a refused
    parameter fails before anything listens. On the hosted server
    (:func:`set_hosted`) a host with a public address is reached over
    ``verify-full`` whatever the DSN's sslmode, as the login lane reaches it.

    Args:
        dsn: The target's DSN (a SQLAlchemy URL or libpq text). Never logged.
        connect_timeout: The door's connect timeout, per host as libpq applies it (at least 2 s); None takes
            the DSN's (:data:`PARAMETERS`).
        party: The org the connection's reservations in the byte pool count under (the Target's org).
        person: The person they also count under (the Target's kinded id).
        owner: The pipeline's owner they also count under (the Target's kinded id). Each of the three empty is
            the gate's own (``gate/<n>``), so nothing merges.
        memory: The byte pool (:data:`~.memory.MEMORY`); a test's own.

    Returns:
        The gate.

    Raises:
        GateRefusal: A DSN parameter the gate does not take, in words naming it.
        DoorConnectFailure: The listener could not be put up (:data:`GATE_NOT_STARTED`).
    """
    config = read_config(dsn, connect_timeout, hosted=hosted_rule())
    runner = _runner()
    gate = Gate(config, party, memory if memory is not None else MEMORY, runner, person, owner)
    future = asyncio.run_coroutine_threadsafe(gate._listen(), runner.loop)
    try:
        future.result(LISTEN_START_SECONDS)
    except Exception as error:  # noqa: BLE001 - any failure to listen is the same fixed sentence
        _log.warning('A doors gate could not put its listener up: %s', type(error).__name__)
        # A loop stalled past the wait would still run _listen later: cancelled here (before it starts, it never
        # runs), and the gate's end closes any listener it made (_listen checks the end after it serves)
        future.cancel()
        gate.close()
        raise DoorConnectFailure(GATE_NOT_STARTED) from None
    return gate


def libpq_timeout(gate: Gate) -> int:
    """A libpq connect_timeout that covers the gate's whole connect (every host's turn), in whole seconds."""
    return int(math.ceil(gate.connect_seconds)) + 1


def gate_largest(gate: Any) -> int:
    """
    The largest message libpq received through a connection's gate (:meth:`Gate.largest_message`), in wire bytes.

    Args:
        gate: The gate; None, or a connection's stand-in with no such method, received nothing it counted.

    Returns:
        Bytes, 0 or more.
    """
    read = getattr(gate, 'largest_message', None)
    try:
        largest = read() if callable(read) else 0
    except Exception:  # noqa: BLE001 - a count the gate cannot give leaves the door's own
        largest = 0
    return largest if isinstance(largest, int) and not isinstance(largest, bool) and largest > 0 else 0


__all__ = [
    'CANCEL_SECONDS',
    'CHUNK',
    'CLOSING',
    'COLUMN_COST',
    'DEFAULT_CONNECT_TIMEOUT',
    'DEFAULT_POOL_WAIT',
    'DEFAULT_REPLY_BYTES',
    'DSN_UNREADABLE',
    'FLAG_MEMORY',
    'FLAG_OVER_CAP',
    'GATE_KEY',
    'GATE_NOT_STARTED',
    'GATE_THREAD',
    'GATE_WORKERS',
    'LIMITS',
    'LOOPBACK_PINS',
    'MAX_BARE_BEGIN',
    'MAX_COLUMNS',
    'MAX_CYCLE_ERRORS',
    'MAX_CYCLE_NOTICES',
    'MAX_CYCLE_NOTICE_BYTES',
    'MAX_CYCLE_STATUSES',
    'MAX_FIELD',
    'MAX_LISTENER_STRANGERS',
    'MAX_MESSAGE',
    'MAX_NOTICE',
    'MAX_NULL_ROWS',
    'MAX_STRANGERS',
    'MAX_STRANGER_BYTES',
    'MODES',
    'NEWER_LIBPQ',
    'PARAMETERS',
    'PASS_COLUMN',
    'REFUSED',
    'REFUSED_VALUES',
    'RESERVE_FACTOR',
    'STRANGER_SECONDS',
    'WIRE_FACTOR',
    'Gate',
    'GateRefusal',
    'gate_largest',
    'is_bare_begin',
    'libpq_timeout',
    'memory_words',
    'open_gate',
    'read_config',
    'row_charge',
    'set_hosted',
    'waited_words',
]
