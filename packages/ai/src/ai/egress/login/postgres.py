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
The Postgres terminator: the login lane's server toward a node, and its client toward the database.

A node's driver (psycopg2 over libpq) connects to the ``postgres`` listener
on loopback and logs in as ``<type>/<label>``, with its engine's per-launch
token as the password. The terminator plays the server to the node and the
client to the database, and once both logins are done it relays bytes.

The lane is loopback-only until it speaks TLS toward the node and the k8s
runtime is wired: the password is the engine's token, in clear text. A peer
that is not loopback (a wildcard bind) is refused ``28000`` (:data:`NOT_LOCAL`)
the moment it is accepted, before it takes a pending place and before
anything is read: no ``AuthenticationCleartextPassword`` ever reaches it, and
a cancel request from it is dropped unread.

Toward the node (the proxy as the server):

1. The startup packet. Until its engine is proven (step 2) a connection
   holds one of the lane's pending places (:data:`~.lane.MAX_PENDING_LOGINS`,
   across every listener) for :data:`~.lane.PRE_PROOF_TIMEOUT` at most. The
   lane never refuses one: past the cap it cuts the OLDEST pending connection
   (never a proven login) to admit the new one. One that has not proven its
   engine in time is cut ``08P01`` (:data:`PRE_PROOF_CUT`). An ``SSLRequest``
   or ``GSSENCRequest`` is answered ``N`` (the hop is loopback) and the
   startup is read again. A ``CancelRequest`` names a key this terminator
   issued; it is looked up in the terminator's cancel map (its own sessions
   only) and, once its pending place is released, forwarded with the
   database's own key to that session's database under the session's TLS
   policy (within :meth:`LoginLane.open`'s own timeout, not the pre-proof
   window). At most :data:`MAX_CANCEL_FORWARDS` cancels are forwarded at
   once, a budget no login holds, and at most
   :data:`MAX_ENGINE_CANCEL_FORWARDS` of them for one engine's sessions, so a
   database that never closes its cancel connections holds its own engine's
   share only (R298); one past either is dropped and its connection
   closed, as for a key the terminator never issued. The connection closes
   once the database has closed the cancel's
   connection, which is how Postgres says the cancel was processed, or when
   the login timeout runs out. Only protocol 3.0 is
   spoken: another version is refused ``08P01``, a ``replication`` parameter
   or a protocol extension (``_pq_.``) ``0A000``.
2. ``AuthenticationCleartextPassword``; the ``PasswordMessage`` is the
   engine's token, which :meth:`LoginLane.engine_by_token` checks. The
   lane's revocation epoch is taken before this proof.
3. From the proof until the database's login is done (``ReadyForQuery``
   passed to the node) the login holds one of its engine's places
   (:data:`~.lane.MAX_ENGINE_LOGINS`); never while its session relays. Past
   the cap a login WAITS for one of that engine's logins to finish, within
   its own login timeout; another engine's logins are never held up. A login
   whose timeout runs out while it waits is told ``53300``
   (:data:`BUSY_SQLSTATE`, too_many_connections, which drivers understand as
   "try again"); one that runs out at any other point is closed without a
   word. :meth:`LoginLane.authorize` turns the login user and the database
   into the upstream to log in to. A :class:`LoginRefused` reaches the node
   as SQLSTATE ``28000`` with the refusal's message.

Toward the database (the proxy as the client):

4. :meth:`LoginLane.open`, then TLS as the upstream's policy says: an
   ``SSLRequest``; ``S`` upgrades the stream, ``N`` is refused when the policy
   needs TLS. Any byte buffered after ``S`` and before the handshake
   (:func:`~.lane.buffered`) refuses the login: it would be read as if TLS had
   protected it.
5. The ``StartupMessage``: the node's parameters, the connection's user in
   place of the login user, the database the node named, never
   ``replication``.
6. Authentication as a client: trust, cleartext, MD5 and SASL
   ``SCRAM-SHA-256`` (gs2 header ``n,,``, no channel binding; the server's
   signature is verified, and an ``AuthenticationOk`` before it is refused;
   once SCRAM has started, any request but its continuation and final is
   refused ``28000`` with nothing written). A connection with no password
   logs in where the database asks for none (trust); asked for one, it is
   refused ``28000`` (:data:`NO_PASSWORD`) with nothing sent, as libpq's
   "no password supplied".
   SCRAM's PBKDF2 runs on the shared worker pool, at most
   :data:`MAX_DERIVATIONS` at once per lane (a Test's login too), each holding its slot
   until its worker is done; a database asking for more than
   :data:`MAX_SCRAM_ITERATIONS` rounds is refused ``28000`` with nothing
   derived. A database's ErrorResponse reaches the node with the database's own
   SQLSTATE and severity (``28P01`` when it sent no usable SQLSTATE) and a
   fixed message for that SQLSTATE (:func:`login_failed_text`: the cause the
   code names, else :data:`LOGIN_FAILED`); every other field is dropped,
   and its text, which names the real user, goes only to the server log (D6).
7. On ``AuthenticationOk`` the node gets its own ``AuthenticationOk``, then
   the database's messages one by one up to ``ReadyForQuery``. Its
   ``BackendKeyData`` is replaced by a key the terminator issues (random from
   :mod:`secrets`, unique among its live sessions, with protocol 3.0's 4-byte
   secret), and the cancel map ties that key to the database's own key and
   address, so two databases that issue the same key never share a cancel
   route (an ErrorResponse there is a failed login as in step 6). From there both directions are relayed as raw
   bytes until either side closes, so COPY, LISTEN/NOTIFY, pipelining and the
   extended protocol pass untouched.

The session's two sockets are tracked with the lane from the moment the
database answers, with the epoch taken before the engine's proof: a login
whose engine or control was cut in between is refused there (``revoked``,
``28000``; the lane has already cut both sockets, so the node sees its
connection close). Once tracked, a revoked engine or an ended hold cuts the
session, mid-login or mid-relay; its close untracks the sockets and drops its
cancel entry.

Neither the token nor the connection's password is ever logged or put in an
error: what the node is told is the lane's safe message or fixed text, and
every message and log line is scrubbed of both as a last guard. Neither
outlives the login: when it ends (``ReadyForQuery`` or a refusal) the session
drops both, and the cancel map keeps a session's database key, address and
TLS policy, never its password.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import functools
import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import stringprep
import struct
import unicodedata
from dataclasses import dataclass, field
from typing import (
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
    Union,
)

from ..credential_types import LOGIN_BUDGETS
from ..identity import EngineRef
from .lane import (
    MAX_DERIVATIONS,
    PRE_PROOF_TIMEOUT,
    LoginLane,
    LoginRefused,
    Upstream,
    buffered,
    host_order,
    is_loopback,
    login_budget,
)

_log = logging.getLogger(__name__)

#: What one host's bounded login returns (:func:`_within_host`)
_T = TypeVar('_T')

# =============================================================================
# CONSTANTS
# =============================================================================

#: The protocol this terminator serves, as the lane names it
PROTOCOL = 'postgres'

#: The version code of protocol 3.0, the only one the lane speaks
PROTOCOL_3_0 = 3 << 16

#: The codes a startup packet carries in place of a protocol version
SSL_REQUEST = 80877103
GSSENC_REQUEST = 80877104
CANCEL_REQUEST = 80877102

#: The longest startup packet accepted (Postgres's own limit)
MAX_STARTUP = 10000

#: The longest password message accepted from a node, in bytes
MAX_PASSWORD = 4096

#: The longest message the database may send before ReadyForQuery, in bytes
MAX_LOGIN_MESSAGE = 1 << 20

#: The most the database's messages after its login and before ReadyForQuery may come to together, in
#: bytes, each counted with its 5-byte header: held back from the node until a host list's server is chosen
MAX_LOGIN_HELD = 1 << 20

#: Seconds from the node's connection to ReadyForQuery: its whole-login budget (LOGIN_BUDGETS), two
#: of its type's 60 s addresses, since libpq and psycopg set no whole-login limit at all
LOGIN_TIMEOUT = LOGIN_BUDGETS['postgres']

#: What the node is told when the database refuses the login (D6); the database's own text names the real user
LOGIN_FAILED = "the database refused the connection's login"

#: What the node is told (28000, ``no_password``) when the connection has no password and the database asks for
#: one: refused by the lane with nothing sent, as libpq's "no password supplied", never a 28P01 for a password unset
NO_PASSWORD = 'The connection has no password and the database asked for one'

#: What the node is told for the login refusals whose SQLSTATE says why (R121 A3): each a fixed
#: text that names the cause and nothing the database said (never the real user, the database's
#: name or its objects, D6). Any other SQLSTATE is told :data:`LOGIN_FAILED`.
LOGIN_FAILED_BY_SQLSTATE = {
    '28P01': "the database refused the connection's password for its user",
    '28000': (
        "the database does not let the connection's user log in "
        '(no such role, a role that may not log in, or no pg_hba.conf entry for it)'
    ),
    '3D000': 'the database the node names does not exist on the server',
    '42501': "the connection's user may not connect to the database the node names",
    '53300': 'the database has no connection slot free (too many connections)',
    '57P03': 'the database is starting up, shutting down or in recovery; try again',
}


def login_failed_text(sqlstate: str) -> str:
    """
    What the node is told of a database's login refusal with this SQLSTATE: its fixed cause, else :data:`LOGIN_FAILED`.

    Args:
        sqlstate: The refusal's SQLSTATE, as the node gets it.

    Returns:
        A fixed text; never anything the database sent.
    """
    return LOGIN_FAILED_BY_SQLSTATE.get(sqlstate, LOGIN_FAILED)


#: Why a connection from another machine is refused at accept (28000): the
#: password is the engine's token, sent in clear text, which only a loopback
#: connection may carry until the lane speaks TLS toward the node and k8s is wired
NOT_LOCAL = 'the login lane takes Postgres logins from this machine only'

#: The SQLSTATE the node gets when the database's refusal carries no usable one
LOGIN_FAILED_SQLSTATE = '28P01'

#: The SQLSTATE of a login whose timeout ran out while it waited for one of its
#: engine's places: too_many_connections, which drivers understand as "try again"
BUSY_SQLSTATE = '53300'

#: What that login is told
BUSY = 'this engine had too many logins in progress for the whole login timeout; try again'

#: What a connection that has not proven its engine within PRE_PROOF_TIMEOUT is told (08P01)
PRE_PROOF_CUT = 'the connection did not prove its engine in time'

#: The most PBKDF2 rounds a database may ask SCRAM for: past this the login is refused, nothing derived
MAX_SCRAM_ITERATIONS = 1_000_000

#: What the node is told when the database asks for more (28000)
SCRAM_TOO_COSTLY = (
    f'the database asks for more than {MAX_SCRAM_ITERATIONS:,} SCRAM iterations, the most the login lane derives'
)

#: Cancel requests one terminator forwards at once, a budget apart from the
#: login places so a busy engine can still cancel; one past it is dropped
MAX_CANCEL_FORWARDS = 32

#: Cancel requests for ONE engine's sessions forwarded at once, inside that
#: budget (R298): a database that takes cancel connections and never closes
#: them holds at most this many places, its own engine's, and the other
#: engines keep the rest of the budget; one past it is dropped
MAX_ENGINE_CANCEL_FORWARDS = 8

#: An ErrorResponse's severities (its non-localized ``V`` field), the only ones passed on from a database
_SEVERITIES = ('ERROR', 'FATAL', 'PANIC')

#: A SQLSTATE: five digits or capital letters
_SQLSTATE = re.compile(r'[0-9A-Z]{5}')

#: Authentication request codes (the ``R`` message)
AUTH_OK = 0
AUTH_CLEARTEXT = 3
AUTH_MD5 = 5
AUTH_SASL = 10
AUTH_SASL_CONTINUE = 11
AUTH_SASL_FINAL = 12

#: The one SASL mechanism the lane speaks
SCRAM_SHA_256 = 'SCRAM-SHA-256'

#: The same with channel binding (RFC 5802 §6), type tls-server-end-point (RFC 5929 §4): spoken only when a
#: caller asks for channel binding (:func:`_authenticate`'s ``channel_binding``); the lane's own logins never do
SCRAM_SHA_256_PLUS = 'SCRAM-SHA-256-PLUS'

#: libpq's channel_binding values: ``disable`` (the gs2 header ``n,,``), ``prefer`` (PLUS when the server offers
#: it over TLS, else ``y,,`` over TLS and ``n,,`` without), ``require`` (PLUS or the login is refused)
CHANNEL_BINDINGS = ('disable', 'prefer', 'require')

#: What a login with channel_binding=require is told when the server offers no SCRAM-SHA-256-PLUS over TLS, or
#: authenticates without it (libpq's "channel binding required, but server authenticated client without channel
#: binding")
CHANNEL_BINDING_REQUIRED = 'channel binding is required, but the server did not authenticate with it'

#: What a login is told when the server's certificate is signed with an algorithm tls-server-end-point names no
#: hash for (Ed25519, Ed448): libpq refuses the same ("could not find digest for NID")
CHANNEL_BINDING_NO_HASH = "the server's certificate is signed with an algorithm channel binding has no hash for"

#: The server-error values RFC 5802 defines for SCRAM's ``e=`` attribute, the only ones logged as sent
_SCRAM_ERRORS = frozenset(
    (
        'invalid-encoding',
        'extensions-not-supported',
        'invalid-proof',
        'channel-bindings-dont-match',
        'server-does-support-channel-binding',
        'channel-binding-not-supported',
        'unsupported-channel-binding-type',
        'unknown-user',
        'invalid-username-encoding',
        'no-resources',
        'other-error',
    )
)

#: The largest process id a proxy-issued cancel key carries (a positive int32, as a real one is)
_MAX_CANCEL_PID = 0x7FFFFFFF

#: The secret's length in a proxy-issued cancel key: protocol 3.0's, the only version the node speaks
_CANCEL_SECRET_BYTES = 4

#: Encryption requests a node may make before its startup (one GSS, one SSL)
_MAX_NEGOTIATIONS = 2

#: SCRAM's key derivation, by a module name so a test can watch or slow it
_pbkdf2 = hashlib.pbkdf2_hmac

#: Bytes read per step while relaying
_CHUNK = 64 * 1024

#: The parameters never sent on: the proxy writes its own user and database, and replication is refused
_NOT_FORWARDED = ('user', 'database', 'replication')

#: Base64 of the gs2 header ``n,,``: no channel binding
_GS2_NO_BINDING = base64.b64encode(b'n,,').decode('ascii')

# =============================================================================
# FAILURES
# =============================================================================


class _Fail(Exception):
    """
    A login the terminator ends with an ErrorResponse to the node.

    Attributes:
        sqlstate: The SQLSTATE the node is given.
        message: What the node is told; never a password or a token.
        severity: The ErrorResponse's severity (one of :data:`_SEVERITIES`).
    """

    def __init__(self, sqlstate: str, message: str, severity: str = 'FATAL') -> None:
        """
        Build a failure.

        Args:
            sqlstate: The SQLSTATE the node is given.
            message: What the node is told.
            severity: The ErrorResponse's severity.
        """
        super().__init__(f'{sqlstate}: {message}')
        self.sqlstate = sqlstate
        self.message = message
        self.severity = severity


class _Refusal(_Fail):
    """The database's own ErrorResponse during login (:func:`_upstream_refusal`): a host that answered and refused."""


# =============================================================================
# THE TERMINATOR
# =============================================================================


@dataclass
class _Session:
    """
    One node connection, as far as its login has got: what its close has to undo.

    Attributes:
        reader: The node's stream, read side.
        writer: The node's stream, write side.
        peer: The address the node connects from.
        upstream: The upstream the lane named, once authorized.
        upstream_reader: The database's stream, read side, once open.
        upstream_writer: The database's stream, write side, once open.
        untrack: The lane's untrack for the session's sockets, once tracked.
        cancel_key: The proxy-issued ``(pid, secret)`` this session holds in the cancel map.
        cancel_route: The entry that key names: the database's own key and its pinned upstream.
        secrets: The token and the upstream password, scrubbed from every message
            and log line while the login lasts, and dropped when it ends.
        waiting: True while the login waits for one of its engine's places.
    """

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    peer: Optional[str] = None
    upstream: Optional[Upstream] = None
    upstream_reader: Optional[asyncio.StreamReader] = None
    upstream_writer: Optional[asyncio.StreamWriter] = None
    untrack: Optional[Callable[[], None]] = None
    cancel_key: Optional[Tuple[int, bytes]] = None
    cancel_route: Optional[_CancelRoute] = None
    secrets: List[str] = field(default_factory=list, repr=False)
    waiting: bool = False


class _CancelRoute(NamedTuple):
    """
    Where a proxy-issued cancel key leads: the database's own key, and the upstream to send it to.

    Attributes:
        backend_key: The database's BackendKeyData body (its process id and
            secret, the secret as long as the database sent it).
        target: The upstream pinned to the session's address, without its password.
        engine_id: The engine the session logged in for: its cancels share
            that engine's places (:data:`MAX_ENGINE_CANCEL_FORWARDS`).
    """

    backend_key: bytes
    target: Upstream
    engine_id: str = ''


class _Proof(NamedTuple):
    """
    A login's first half, done: the engine it proved and what its startup asked for.

    Attributes:
        engine: The engine the token proved.
        user: The login user (``<type>/<label>``).
        database: The database the node named.
        params: The node's startup parameters.
    """

    engine: EngineRef
    user: str
    database: str
    params: Dict[str, str]


class PostgresTerminator:
    """
    The ``postgres`` listener's connection handler: logs a node in through the lane, then relays.

    One terminator serves one listener; its cancel map holds the sessions it
    logged in, so a ``CancelRequest`` reaches only a session of this proxy.

    Args:
        lane: The login lane: the engine, the grant, the upstream connection,
            the session table and the login slots.
        login_timeout: Seconds from the node's connection to ReadyForQuery.
        pre_proof_timeout: Seconds from the node's connection to its engine's proof.
    """

    def __init__(
        self,
        lane: LoginLane,
        *,
        login_timeout: float = LOGIN_TIMEOUT,
        pre_proof_timeout: float = PRE_PROOF_TIMEOUT,
    ) -> None:
        """Build the terminator; it holds no session until a node connects."""
        self._lane = lane
        self._login_timeout = login_timeout
        self._pre_proof_timeout = pre_proof_timeout
        self._cancels: Dict[Tuple[int, bytes], _CancelRoute] = {}
        self._cancel_forwards = 0
        # Forwards in flight per engine, inside the budget above (R298)
        self._engine_cancel_forwards: Dict[str, int] = {}

    def open_cancels(self) -> int:
        """The number of sessions a CancelRequest can reach, for tests and the status."""
        return len(self._cancels)

    # -------------------------------------------------------------------------
    # One connection
    # -------------------------------------------------------------------------

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Serve one node connection: its login, then the relay until either side closes.

        The shape ``asyncio.start_server`` (and ``ProxyCore.add_tcp_listener``)
        calls. It raises nothing: a refused login is an ErrorResponse to the
        node, a vanished peer a closed connection.

        Args:
            reader: The node's stream, read side.
            writer: The node's stream, write side.
        """
        peer = writer.get_extra_info('peername')
        session = _Session(reader, writer, peer=peer[0] if peer else None)

        # Step 1: loopback only, decided at accept: a remote peer takes no
        # pending place, has nothing read, and is never asked for its token
        # (a cancel request from it is dropped unread)
        if not is_loopback(session.peer):
            self._refuse(session, '28000', NOT_LOCAL, 'not_local')
            self._close(session)
            return
        try:
            # Step 2: the login, bounded in time as a whole
            try:
                with login_budget(self._login_timeout):
                    ready = await asyncio.wait_for(self._login(session), self._login_timeout)
            except LoginRefused as refusal:
                # An engine whose logins already fill its places and its queue: try again later
                sqlstate = BUSY_SQLSTATE if refusal.code == 'busy' else '28000'
                self._refuse(session, sqlstate, refusal.message, refusal.code)
                return
            except _Fail as fail:
                self._refuse(session, fail.sqlstate, fail.message, fail.sqlstate, fail.severity)
                return
            except asyncio.TimeoutError:
                # Out of time waiting for one of its engine's places: try again
                # later; out of time anywhere else: closed without a word
                if session.waiting:
                    self._refuse(session, BUSY_SQLSTATE, BUSY, 'busy')
                else:
                    _log.info('A postgres login from %s ran out of time', session.peer)
                return
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                # The node went away during its login
                return

            # Step 3: the login is over, and no secret outlives it; a logged-in
            # session relays (holding no engine place), a cancel request is done
            _forget_secrets(session)
            if ready:
                await self._relay(session)
        except Exception as error:
            # The last guard: a dropped session is logged without a secret, never raised
            _log.error(
                'The postgres login lane dropped a session from %s: %s',
                session.peer,
                _scrub(f'{type(error).__name__}: {error}', session.secrets),
            )
        finally:
            _forget_secrets(session)
            self._close(session)

    async def _login(self, session: _Session) -> bool:
        """
        Log a node in: its engine proven in a pending place, then the rest in one of the engine's places.

        Args:
            session: The connection, from loopback.

        Returns:
            True when the session is ready to relay; False for a cancel request, already forwarded.

        Raises:
            LoginRefused: The lane refused the engine or the login
                (``revoked`` when the engine or the control was cut during
                it), or the database could not be reached as the policy says.
            _Fail: A protocol error, no proof in time, or the database refused the login.
        """
        # Step 1: the revocation epoch, BEFORE the engine is proven: a cut
        # from here on refuses the login when its sockets are tracked
        since = self._lane.epoch()

        # Step 2: a pending place while the connection proves its engine, for
        # the pre-proof window at most (past the lane's cap, the oldest
        # pending connection is cut to admit this one)
        with self._lane.pending_login(session.writer):
            try:
                proof = await asyncio.wait_for(self._prove(session), self._pre_proof_timeout)
            except asyncio.TimeoutError:
                raise _Fail('08P01', PRE_PROOF_CUT) from None

        # Step 3: a cancel request, forwarded now that its pending place is
        # released, under the lane's own connect timeout
        if isinstance(proof, bytes):
            await self._cancel(proof)
            return False

        # A connection the pending pool cut while its proof was in flight goes
        # no further: no grant is read and no database is logged in to for it
        transport = session.writer.transport
        if transport is None or transport.is_closing():
            raise ConnectionError('the connection was cut while it proved its engine')

        # Step 4: the rest of the login in one of its engine's places, waiting
        # for one past the cap; the place is given back at ReadyForQuery,
        # before the session relays
        session.waiting = True
        async with self._lane.engine_login(proof.engine.engine_id):
            session.waiting = False
            await self._connect(session, proof, since)
        return True

    async def _prove(self, session: _Session) -> Union[_Proof, bytes]:
        """
        The login's first half: its startup packet and its engine's proof.

        Args:
            session: The connection, from loopback.

        Returns:
            The proof, or a cancel request's packet (after its length) to forward.

        Raises:
            LoginRefused: A token the lane does not know.
            _Fail: A protocol error.
        """
        reader, writer = session.reader, session.writer

        # Step 1: the startup packet, past any encryption request; a cancel
        # request goes back to be forwarded outside the pending place
        body = await _read_startup(reader, writer)
        code = _int32(body, 0)
        if code == CANCEL_REQUEST:
            return bytes(body)
        if code != PROTOCOL_3_0:
            raise _Fail(
                '08P01', f'unsupported frontend protocol {code >> 16}.{code & 0xFFFF}: the login lane speaks 3.0'
            )
        params = _parameters(body[4:])
        if 'replication' in params:
            raise _Fail('0A000', 'replication connections are not supported on the login lane')
        if any(name.startswith('_pq_.') for name in params):
            raise _Fail('0A000', 'protocol extensions are not supported on the login lane')
        user = params.get('user', '')
        database = params.get('database') or user

        # Step 2: the password is the engine's token, asked for in clear text
        # (the peer is loopback: handle() refused any other at accept)
        writer.write(_message(b'R', struct.pack('!i', AUTH_CLEARTEXT)))
        await writer.drain()
        kind, body = await _read_message(reader, MAX_PASSWORD, 'the password message is too long')
        if kind != b'p':
            raise _Fail('08P01', 'expected a password message')
        token = _password(body)
        session.secrets.append(token)
        engine = await self._lane.engine_by_token(token, session.peer)
        return _Proof(engine, user, database, params)

    async def _connect(self, session: _Session, proof: _Proof, since: int) -> None:
        """
        The login's second half: the grant, the database's own login, and its messages up to ReadyForQuery.

        Args:
            session: The connection, its engine proven.
            proof: The engine and what the startup asked for.
            since: The revocation epoch taken before the engine was proven.

        Raises:
            LoginRefused: The lane refused the login (``revoked`` among its
                codes), or the database could not be reached as the policy says.
            _Fail: A protocol error, or the database refused the login.
        """
        writer, params = session.writer, proof.params

        # Step 1: the grant names the upstream (a host list's first, its others
        # in order) and the user to log in as
        _grant, upstream = await self._lane.authorize(PROTOCOL, proof.user, proof.database, proof.engine)
        session.secrets.append(upstream.password)

        # Step 2: each host in order, as libpq tries a host list: one that does
        # not answer, or breaks off before the login, is skipped; a login the
        # database refuses (class 28) ends the try, as libpq's does; a server
        # that is not what targetSessionAttrs asks for is closed and the next
        # tried. prefer-standby tries for a standby first, then for any (host_order);
        # a host found gone in the first pass (no answer, or a login that
        # stalled past its bound) is not waited on again in the second, so the
        # login's budget is left for the hosts that answer. One host's failure is
        # its own answer, after its last try (_ends_walk)
        single = not upstream.alternates
        skipped: Optional[Exception] = None
        refused: Optional[_Refusal] = None
        gone: Set[Tuple[str, int]] = set()
        # One host taking any server: the node hears AuthenticationOk as soon as
        # the database's login is done, as before host lists; otherwise only
        # once a server is chosen, so nothing reaches the node from one given up on
        announce = single and upstream.target_session_attrs == 'any'
        tries = list(host_order(upstream))
        for index, (wanted, candidate) in enumerate(tries):
            if (candidate.host, candidate.port) in gone:
                continue
            try:
                messages = await self._login_on(session, candidate, params, since, wanted, announce)
            except (LoginRefused, _Fail, OSError, asyncio.IncompleteReadError) as error:
                if _ends_walk(single, index == len(tries) - 1, error):
                    raise
                skipped = error
                if isinstance(error, _Refusal):
                    refused = error
                if _host_gone(error):
                    gone.add((candidate.host, candidate.port))
                self._drop_upstream(session)
                continue
            if messages is None:
                # It answered, but is not the server asked for
                self._drop_upstream(session)
                continue
            # Step 3: the node is in; the database's messages up to ReadyForQuery
            if not announce:
                writer.write(_message(b'R', struct.pack('!i', AUTH_OK)))
            await self._deliver(session, messages)
            return
        if refused is not None:
            # A host answered and refused the session (no such database there, too many
            # connections): its SQLSTATE and fixed words say more than that none answers
            raise refused
        if skipped is not None and upstream.target_session_attrs == 'any':
            raise LoginRefused('upstream_unreachable', 'No host of the connection answers')
        raise LoginRefused(
            'no_suitable_host', f'No host of the connection is a {upstream.target_session_attrs} server that answers'
        )

    async def _login_on(
        self,
        session: _Session,
        upstream: Upstream,
        params: Dict[str, str],
        since: int,
        wanted: str,
        announce: bool = False,
    ) -> Optional[List[Tuple[bytes, bytes]]]:
        """
        Log in on one host of the connection: open, TLS, startup, the database's login, its messages to ReadyForQuery.

        Everything after the TCP connect is bounded per host
        (:meth:`LoginLane.host_bound`): a host that accepts and then stalls is
        refused ``upstream_timeout``, and a host list goes on to its next host.

        Args:
            session: The connection; its upstream becomes this host's.
            upstream: The host to log in on.
            params: The node's startup parameters.
            since: The revocation epoch taken before the engine was proven.
            wanted: libpq's target_session_attrs for this pass.
            announce: Tell the node AuthenticationOk as soon as the database's
                login is done (one host taking any server, as before host lists).

        Returns:
            The database's messages up to and including ReadyForQuery, its
            BackendKeyData not yet replaced; None when the server answered
            but is not one ``wanted`` asks for.

        Raises:
            LoginRefused, _Fail, OSError, asyncio.IncompleteReadError: as one host's login raises them.
        """
        # This host alone, never a host list's others: their records carry the password,
        # which the session and its cancel route must not keep once the login is over
        session.upstream = dataclasses.replace(upstream, alternates=()) if upstream.alternates else upstream
        # The database, tracked at once so a revocation cuts the login too;
        # one that came after the epoch refuses it here
        up_reader, up_writer = await self._lane.open(upstream)
        session.upstream_reader, session.upstream_writer = up_reader, up_writer
        session.untrack = self._lane.track(
            upstream.engine_id, upstream.control_id, session.writer, up_writer, since=since, row_id=upstream.row_id
        )
        after = self._login_after_connect(session, up_reader, up_writer, upstream, params, wanted, announce)
        return await _within_host(self._lane.host_bound(upstream), upstream, after)

    async def _login_after_connect(
        self,
        session: _Session,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
        upstream: Upstream,
        params: Dict[str, str],
        wanted: str,
        announce: bool,
    ) -> Optional[List[Tuple[bytes, bytes]]]:
        """
        One host's login once its TCP connection is up and tracked: TLS, startup, authentication, the kind of server.

        Args:
            session: The connection; its upstream streams are this host's.
            up_reader: The host's stream, read side.
            up_writer: The host's stream, write side.
            upstream: The host.
            params: The node's startup parameters.
            wanted: libpq's target_session_attrs for this pass.
            announce: Tell the node AuthenticationOk as soon as the database's login is done.

        Returns:
            As :meth:`_login_on`.
        """
        # TLS as the policy says, then the startup as the connection's user, then its login as its client
        await _negotiate_tls(up_reader, up_writer, upstream)
        up_writer.write(_startup_message(upstream, params))
        await up_writer.drain()
        await _authenticate(up_reader, up_writer, upstream, session.secrets, self._derive)
        if announce:
            session.writer.write(_message(b'R', struct.pack('!i', AUTH_OK)))

        messages = await self._startup_messages(session)
        if wanted == 'any' or await session_suits(up_reader, up_writer, messages, wanted, upstream, session.secrets):
            return messages
        return None

    def _drop_upstream(self, session: _Session) -> None:
        """
        Close one host's connection that did not become the session's: untracked, closed.

        Args:
            session: The connection, its upstream the host given up on.
        """
        if session.untrack is not None:
            session.untrack()
            session.untrack = None
        if session.upstream_writer is not None:
            session.upstream_writer.close()
        session.upstream_reader = session.upstream_writer = None

    async def _derive(self, password: bytes, salt: bytes, iterations: int) -> bytes:
        """
        SCRAM's salted password, on the worker pool, through the lane's :meth:`LoginLane.derive`.

        Args:
            password: The SASLprep'd password.
            salt: The database's salt.
            iterations: The rounds, at most :data:`MAX_SCRAM_ITERATIONS`.

        Returns:
            PBKDF2-HMAC-SHA-256 of the password.
        """
        # _pbkdf2 read now, so a test's stand-in for it is the one run
        return await self._lane.derive(functools.partial(_pbkdf2, 'sha256', password, salt, iterations))

    async def _startup_messages(self, session: _Session) -> List[Tuple[bytes, bytes]]:
        """
        The database's messages after its login, up to and including ReadyForQuery, held back from the node.

        Held so a host list's server can be judged (targetSessionAttrs)
        before the node sees any of them; a short run of ParameterStatus,
        BackendKeyData and ReadyForQuery.

        Args:
            session: The connection, logged in upstream.

        Returns:
            The messages, ``(kind, body)``, in order.

        Raises:
            _Fail: The database refused the session (an ErrorResponse: its
                SQLSTATE and severity, the fixed message) or broke the protocol.
        """
        assert session.upstream is not None and session.upstream_reader is not None
        messages: List[Tuple[bytes, bytes]] = []
        held = 0
        while True:
            kind, body = await _upstream_message(session.upstream_reader)
            if kind == b'E':
                raise _upstream_refusal(session.upstream, body, session.secrets)
            held = _hold(messages, held, kind, body)
            if kind == b'Z':
                return messages

    async def _deliver(self, session: _Session, messages: List[Tuple[bytes, bytes]]) -> None:
        """
        Pass the database's startup messages to the node, its cancel key replaced by the proxy's.

        Args:
            session: The connection, its upstream the host it logged in on.
            messages: What :meth:`_startup_messages` held.
        """
        for kind, body in messages:
            if kind == b'K':
                # The node gets the proxy's key, never the database's own
                body = self._remember_cancel(session, body)
            session.writer.write(_message(kind, body))
        await session.writer.drain()

    async def _relay(self, session: _Session) -> None:
        """
        Relay raw bytes both ways until either side closes.

        Args:
            session: The connection, past ReadyForQuery.
        """
        assert session.upstream_reader is not None and session.upstream_writer is not None
        pumps = [
            asyncio.ensure_future(_pump(session.reader, session.upstream_writer)),
            asyncio.ensure_future(_pump(session.upstream_reader, session.writer)),
        ]
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pump in pumps:
                pump.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)

    def _refuse(self, session: _Session, sqlstate: str, message: str, code: str, severity: str = 'FATAL') -> None:
        """
        Tell the node its login is refused; the connection closes after.

        Args:
            session: The connection.
            sqlstate: The SQLSTATE.
            message: What the node is told (scrubbed again here).
            code: The refusal's code, for the log.
            severity: The ErrorResponse's severity.
        """
        text = _scrub(message, session.secrets)
        _log.info('The postgres login lane refused a login from %s (%s): %s', session.peer, code, text)
        try:
            session.writer.write(_error_response(sqlstate, text, severity))
        except (ConnectionError, OSError, RuntimeError):
            pass

    def _close(self, session: _Session) -> None:
        """
        End a connection: its cancel entry dropped, its sockets untracked and closed.

        Args:
            session: The connection.
        """
        self._forget_cancel(session)
        if session.untrack is not None:
            session.untrack()
            session.untrack = None
        for stream in (session.upstream_writer, session.writer):
            if stream is not None:
                stream.close()

    # -------------------------------------------------------------------------
    # Cancels
    # -------------------------------------------------------------------------

    def _remember_cancel(self, session: _Session, body: bytes) -> bytes:
        """
        Issue a session its own cancel key, tied to the database's BackendKeyData, so a CancelRequest naming it reaches its database.

        Two databases may issue the same key, so the node never sees the
        database's: it gets a key drawn here, unique among this terminator's
        live sessions and unguessable, with protocol 3.0's 4-byte secret (the
        only version the node speaks). The entry holds the database's own key,
        whatever its secret's length, and the address the session is connected
        to, so the cancel reaches the same server even when the host has
        several addresses, with its TLS policy; it holds no password (a cancel
        sends none).

        Args:
            session: The connection.
            body: The database's BackendKeyData body: the process id and the secret key.

        Returns:
            The BackendKeyData body the node is given: the proxy's process id and secret.

        Raises:
            _Fail: The message is too short to be one.
        """
        assert session.upstream is not None
        if len(body) < 8:
            raise _Fail('08P01', 'the database sent an invalid BackendKeyData')
        self._forget_cancel(session)

        # Step 1: a fresh key no live session holds
        key = _draw_cancel_key()
        while key in self._cancels:
            key = _draw_cancel_key()

        # Step 2: the entry, the database's own key kept for the forward
        route = _CancelRoute(
            bytes(body), _pinned(session.upstream, session.upstream_writer), session.upstream.engine_id
        )
        self._cancels[key] = route
        session.cancel_key, session.cancel_route = key, route
        return struct.pack('!I', key[0]) + key[1]

    def _forget_cancel(self, session: _Session) -> None:
        """
        Drop a session's cancel entry, and never another session's.

        Args:
            session: The connection.
        """
        key = session.cancel_key
        if key is not None and self._cancels.get(key) is session.cancel_route:
            del self._cancels[key]
        session.cancel_key, session.cancel_route = None, None

    async def _cancel(self, body: bytes) -> None:
        """
        Forward a CancelRequest to the database of the session it names; say nothing back, as Postgres does.

        Called once the request's pending place is released (a cancel proves
        no engine, and it comes from loopback only): the hop is bounded by
        :meth:`LoginLane.open`'s connect timeout and the login timeout, not the
        pre-proof window. It returns once the database has closed the cancel's
        connection: libpq takes the node's connection closing as "the cancel
        was processed", so closing it sooner would let the node's next query
        meet a cancel still on its way.

        Args:
            body: The startup packet after its length: the code, and the proxy-issued process id and secret key.
        """
        # Step 1: only a session of this proxy can be cancelled, by the key it was issued
        if len(body) < 12:
            return
        route = self._cancels.get((_int32(body, 4), bytes(body[8:])))
        if route is None:
            _log.debug('A postgres cancel request named no session of this proxy')
            return
        target = route.target

        # Step 2: a place among the cancel forwards, which no login holds: past
        # the budget the request is dropped, its connection closed as for an
        # unknown key, so the upstream sockets cancels hold stay bounded. Its
        # engine's own share of the budget first (R298): a database holding
        # its cancel connections open uses up its own engine's places only
        engine = route.engine_id
        if self._engine_cancel_forwards.get(engine, 0) >= MAX_ENGINE_CANCEL_FORWARDS:
            _log.info(
                "A postgres cancel request was dropped: %s of its engine's cancels are already forwarding",
                MAX_ENGINE_CANCEL_FORWARDS,
            )
            return
        if self._cancel_forwards >= MAX_CANCEL_FORWARDS:
            _log.info('A postgres cancel request was dropped: %s cancels are already forwarding', MAX_CANCEL_FORWARDS)
            return

        # Step 3: a connection of its own to the session's database, under the
        # session's TLS policy, carrying the database's own key
        forwarded = struct.pack('!I', CANCEL_REQUEST) + route.backend_key
        up_writer: Optional[asyncio.StreamWriter] = None
        self._cancel_forwards += 1
        self._engine_cancel_forwards[engine] = self._engine_cancel_forwards.get(engine, 0) + 1
        try:
            up_reader, up_writer = await self._lane.open(target)
            await _negotiate_tls(up_reader, up_writer, target)
            up_writer.write(struct.pack('!I', len(forwarded) + 4) + forwarded)
            await up_writer.drain()

            # Step 4: the database closes the connection once it has processed
            # the cancel; whatever it sends before that is read and dropped
            while await up_reader.read(_CHUNK):
                pass
        except (LoginRefused, _Fail, asyncio.IncompleteReadError, OSError) as error:
            _log.info(
                'A postgres cancel request could not reach %s:%s (%s)', target.host, target.port, type(error).__name__
            )
        finally:
            self._cancel_forwards -= 1
            left = self._engine_cancel_forwards.get(engine, 1) - 1
            if left > 0:
                self._engine_cancel_forwards[engine] = left
            else:
                self._engine_cancel_forwards.pop(engine, None)
            if up_writer is not None:
                up_writer.close()


# =============================================================================
# THE DATABASE SIDE
# =============================================================================


async def _negotiate_tls(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, upstream: Upstream) -> None:
    """
    Protect the hop to the database as the upstream's TLS policy says.

    Args:
        reader: The database's stream, read side.
        writer: The database's stream, write side; upgraded in place on ``S``.
        upstream: The upstream, whose policy holds.

    Raises:
        LoginRefused: ``tls_required`` when the database offers no TLS and the
            policy needs it (its sslmode, or a client certificate, which is
            never dropped for a plaintext login); ``tls_failed`` when the
            handshake or the certificate check fails.
        _Fail: The database answered the SSLRequest with neither ``S`` nor ``N``.
    """
    # Step 1: nothing to ask for under 'disable'
    tls = upstream.tls
    if not tls.wants:
        return

    # Step 2: ask, and take no for an answer only when the policy allows it
    # (prefer with a client certificate does not: the password would go in plaintext, the certificate unsent)
    writer.write(struct.pack('!II', 8, SSL_REQUEST))
    await writer.drain()
    answer = await _upstream_read(reader, 1)
    if answer == b'N':
        if tls.needs:
            raise LoginRefused('tls_required', tls.missing_tls)
        return
    if answer != b'S':
        raise _Fail('08P01', 'the database answered the TLS request with neither S nor N')

    # Step 3: not one byte may arrive between 'S' and the handshake: asyncio
    # keeps the buffer across start_tls, so it would be read as if TLS had
    # protected it
    if buffered(reader):
        _log.warning('The database at %s:%s sent bytes before its TLS handshake', upstream.host, upstream.port)
        raise LoginRefused('tls_failed', 'The database sent data before its TLS handshake')
    if tls.context is None:
        raise LoginRefused('tls_failed', 'The TLS to the database could not be set up')

    # Step 4: the handshake, the certificate checked as the policy says
    try:
        await writer.start_tls(tls.context, server_hostname=tls.server_hostname)
    except (OSError, ValueError) as error:
        _log.warning('TLS to the database at %s:%s failed: %s', upstream.host, upstream.port, error)
        raise LoginRefused('tls_failed', 'The TLS to the database failed or its certificate was not accepted') from None


async def _authenticate(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    upstream: Upstream,
    scrubbed: List[str],
    derive: Callable[[bytes, bytes, int], Awaitable[bytes]],
    *,
    channel_binding: str = 'disable',
    allowed: Optional[Callable[[str], None]] = None,
) -> None:
    """
    Log in to the database as its client, with the connection's user and password.

    The lane's own logins pass neither keyword: no channel binding (gs2
    header ``n,,``) and every method it speaks. The doors' PostgreSQL gate
    (``ai.egress.doors.pg_gate``) passes the DSN's ``channel_binding`` and
    ``require_auth``, read as libpq reads them.

    Args:
        reader: The database's stream, read side.
        writer: The database's stream, write side.
        upstream: The upstream: its user and password.
        scrubbed: The secrets to keep out of the log.
        derive: SCRAM's PBKDF2 (``(password, salt, rounds) -> salted``), bounded by the terminator.
        channel_binding: One of :data:`CHANNEL_BINDINGS`. ``prefer`` and
            ``require`` speak :data:`SCRAM_SHA_256_PLUS` with
            tls-server-end-point when the server offers it over TLS;
            ``require`` refuses (:data:`CHANNEL_BINDING_REQUIRED`) a server
            that offers none, or that asks for a password or MD5, or ends the
            login with no SCRAM-SHA-256-PLUS exchange, nothing sent.
        allowed: Called with the method the database asks for (``password``,
            ``md5`` or ``scram-sha-256``) before anything is answered, and with
            ``none`` at an ``AuthenticationOk`` that came with no method
            answered; it raises to refuse that method (libpq's require_auth).

    Raises:
        LoginRefused: ``no_password`` (:data:`NO_PASSWORD`) when the
            connection has no password and the database asks for one
            (cleartext, MD5 or SASL), nothing sent.
        _Fail: The database's own SQLSTATE (``28P01`` when it sent none
            usable) and the fixed message when it refused the login, its text
            logged only; ``28000`` for a method the lane does not speak, a
            switch to another method once SCRAM has started, or a
            database that failed SCRAM's proof; ``08P01``/``08006`` when it
            broke the protocol or closed; ``28000`` for channel binding
            required and not done, or a method ``allowed`` refuses.
    """
    scram: Optional[_Scram] = None
    # Whether a password or its MD5 answer went out: then an AuthenticationOk is that method's, never "none"
    answered = False
    while True:
        # Step 1: the database's next authentication request
        kind, body = await _upstream_message(reader)
        if kind == b'E':
            raise _upstream_refusal(upstream, body, scrubbed)
        if kind == b'N':
            continue
        if kind != b'R' or len(body) < 4:
            raise _Fail('08P01', 'the database sent an unexpected message during login')
        code, data = _int32(body, 0), body[4:]

        # Step 2: answer it
        if code == AUTH_OK:
            if scram is not None and not scram.verified:
                raise _Fail('28000', 'the database ended SCRAM before proving it holds the password')
            if channel_binding == 'require' and (scram is None or not scram.bound):
                raise _Fail('28000', CHANNEL_BINDING_REQUIRED)
            if allowed is not None and scram is None and not answered:
                allowed('none')
            return
        if allowed is not None and scram is None:
            method = {AUTH_CLEARTEXT: 'password', AUTH_MD5: 'md5', AUTH_SASL: 'scram-sha-256'}.get(code)
            if method is not None:
                allowed(method)
        if channel_binding == 'require' and code in (AUTH_CLEARTEXT, AUTH_MD5):
            # A password or its hash never leaves where the binding was required: refused with nothing sent
            raise _Fail('28000', CHANNEL_BINDING_REQUIRED)
        if scram is not None and code not in (AUTH_SASL_CONTINUE, AUTH_SASL_FINAL):
            # Once SCRAM has started, only its own continuation and final are
            # answered: a switch to another method gets nothing written, so no
            # password or MD5 response leaves outside the exchange
            _log.warning(
                'The database at %s:%s asked for authentication method %s during SCRAM',
                upstream.host,
                upstream.port,
                code,
            )
            raise _Fail('28000', 'the database changed its authentication method during SCRAM')
        if code in (AUTH_CLEARTEXT, AUTH_MD5, AUTH_SASL) and not upstream.password:
            # A connection with no password logs in where the database asks for none (trust); asked for
            # one, it is refused here with nothing sent, as libpq's "no password supplied", never told
            # the database refused a password the connection does not have
            raise LoginRefused('no_password', NO_PASSWORD)
        if code == AUTH_CLEARTEXT:
            writer.write(_message(b'p', upstream.password.encode('utf-8') + b'\x00'))
            answered = True
        elif code == AUTH_MD5 and len(data) == 4:
            writer.write(_message(b'p', _md5_response(upstream.user, upstream.password, data)))
            answered = True
        elif code == AUTH_SASL and scram is None:
            scram = _choose_scram(writer, upstream, data.split(b'\x00'), channel_binding)
            writer.write(_message(b'p', scram.initial_response()))
        elif code == AUTH_SASL_CONTINUE and scram is not None:
            writer.write(_message(b'p', await scram.final_response(data, derive)))
        elif code == AUTH_SASL_FINAL and scram is not None:
            scram.verify(data, upstream)
            continue
        else:
            _log.warning(
                'The database at %s:%s asked for authentication method %s, which the login lane does not speak',
                upstream.host,
                upstream.port,
                code,
            )
            raise _Fail('28000', 'the database asks for an authentication method the login lane does not speak')
        await writer.drain()


def _choose_scram(
    writer: asyncio.StreamWriter, upstream: Upstream, mechanisms: List[bytes], channel_binding: str
) -> '_Scram':
    """
    The SCRAM exchange to start for the database's mechanisms, as libpq chooses it (pg_SASL_init).

    Args:
        writer: The database's stream (its TLS object, when it has one, gives the certificate bound to).
        upstream: The upstream: its password; its host for the log.
        mechanisms: The mechanisms the AuthenticationSASL request names.
        channel_binding: One of :data:`CHANNEL_BINDINGS`.

    Returns:
        The exchange: SCRAM-SHA-256-PLUS when binding is asked for (``prefer``
        or ``require``), the hop is TLS and the server offers it; else
        SCRAM-SHA-256, with ``y,,`` over TLS when binding was asked for and
        ``n,,`` otherwise.

    Raises:
        _Fail: ``28000`` when no mechanism the client may use is offered
            (:data:`CHANNEL_BINDING_REQUIRED` under ``require``), or the
            certificate's signature names no hash (:data:`CHANNEL_BINDING_NO_HASH`).
    """
    tls = writer.get_extra_info('ssl_object')
    wants = channel_binding != 'disable' and tls is not None
    if wants and SCRAM_SHA_256_PLUS.encode('ascii') in mechanisms:
        return _Scram(upstream.password, binding=tls_server_end_point(tls.getpeercert(binary_form=True) or b''))
    if channel_binding == 'require':
        raise _Fail('28000', CHANNEL_BINDING_REQUIRED)
    if SCRAM_SHA_256.encode('ascii') not in mechanisms:
        raise _Fail('28000', 'the database offers no SASL mechanism the login lane speaks')
    return _Scram(upstream.password, supported=wants)


def tls_server_end_point(certificate: bytes) -> bytes:
    """
    The tls-server-end-point channel binding data of a server certificate (RFC 5929 §4.1).

    The hash of the certificate's DER with its signature's own hash
    function, SHA-256 where that is MD5 or SHA-1, as libpq and the server
    compute it. The signature's hash is ``cryptography``'s reading of the
    certificate (RSA-PSS's from its parameters); Ed25519 and Ed448 name none.

    Args:
        certificate: The server certificate's DER (``getpeercert(binary_form=True)``).

    Returns:
        The hash.

    Raises:
        _Fail: ``28000`` (:data:`CHANNEL_BINDING_NO_HASH`) when the signature
            algorithm names no hash, or the certificate does not load.
    """
    from cryptography import x509  # noqa: PLC0415 - only channel binding needs it, as mysql.py loads its RSA
    from cryptography.exceptions import UnsupportedAlgorithm  # noqa: PLC0415

    try:
        algorithm = x509.load_der_x509_certificate(certificate).signature_hash_algorithm
    except (ValueError, TypeError, UnsupportedAlgorithm):
        algorithm = None
    if algorithm is None:
        raise _Fail('28000', CHANNEL_BINDING_NO_HASH)
    name = 'sha256' if algorithm.name in ('md5', 'sha1') else algorithm.name
    try:
        return hashlib.new(name, certificate).digest()
    except ValueError:
        raise _Fail('28000', CHANNEL_BINDING_NO_HASH) from None


#: The lane's refusals of one host that send a host list on to its next host
_NEXT_HOST_REFUSALS = frozenset({'upstream_unreachable', 'upstream_timeout', 'tls_required', 'tls_failed'})

#: The refusals that say a host is not there to log in on (no TCP answer, or a login that stalled past
#: its bound): a host list's walk does not spend its time on that host again in a later pass
_HOST_GONE_REFUSALS = frozenset({'upstream_unreachable', 'upstream_timeout'})


def _host_gone(error: BaseException) -> bool:
    """True when one host's failure says it is not there now (:data:`_HOST_GONE_REFUSALS`): a later pass skips it."""
    return isinstance(error, LoginRefused) and error.code in _HOST_GONE_REFUSALS


async def _within_host(bound: Optional[float], upstream: Upstream, work: Awaitable[_T]) -> _T:
    """
    One host's login after its TCP connect (TLS, startup, authentication ...), within the host's own bound.

    libpq's connect_timeout is per host: a host that accepts and then stalls
    is given up on, never left to hold the whole login (:meth:`LoginLane.host_bound`).

    Args:
        bound: The seconds the host has; None when the login's own budget is the nearer bound.
        upstream: The host, named in the refusal.
        work: The rest of the host's login.

    Returns:
        What ``work`` returns.

    Raises:
        LoginRefused: ``upstream_timeout`` when the host did not finish in time
            (a host list goes on to its next host); else what ``work`` raises.
    """
    try:
        return await asyncio.wait_for(work, bound)
    except asyncio.TimeoutError:
        # wait_for's own (on 3.11+ an OSError too): named here, never taken for a host that broke off
        raise LoginRefused(
            'upstream_timeout', f'The database at {upstream.host}:{upstream.port} did not finish the login in time'
        ) from None


def try_next_host(error: BaseException) -> bool:
    """
    Whether a failure on one host of a host list sends the login on to the next, as libpq's does.

    A host that does not answer, closes or breaks off before the login,
    stalls past its own bound after it accepts (``upstream_timeout``), or
    fails its TLS, is skipped; so is a database error that is no refusal of
    the login (starting up, too many connections, no such database there).
    A login the database refuses (SQLSTATE class 28) ends the try, as
    libpq's does, and so does any other refusal of the lane's own (revoked,
    busy).

    Args:
        error: What one host's login raised.

    Returns:
        True to try the next host.
    """
    if isinstance(error, LoginRefused):
        return error.code in _NEXT_HOST_REFUSALS
    if isinstance(error, _Fail):
        return not error.sqlstate.startswith('28')
    return isinstance(error, (OSError, asyncio.IncompleteReadError))


def _ends_walk(single: bool, last: bool, error: BaseException) -> bool:
    """
    Whether one try's failure ends a walk of :func:`host_order` there, raised as that host's own.

    A failure :func:`try_next_host` does not pass over ends it, whatever is
    left. One host (one resolved, or one written) is its own answer, never
    "no host answers": at its last try, or when it is gone (a later pass
    skips a gone host, so nothing is left). Before that, prefer-standby's
    second pass still tries it for any server, as libpq starts its walk over
    after a first pass that found no standby: a host starting up (57P03) on
    the standby pass may be ready by then.

    Args:
        single: The walk has one host.
        last: This is the walk's last try.
        error: What the try raised.

    Returns:
        True to raise it.
    """
    if not try_next_host(error):
        return True
    return single and (last or _host_gone(error))


#: For each target_session_attrs, the query that answers it on a server that reports
#: neither in_hot_standby nor default_transaction_read_only (before PostgreSQL 14), and the
#: answer that suits it
_SUITS_QUERY = {
    'read-write': ('SHOW transaction_read_only', 'off'),
    'read-only': ('SHOW transaction_read_only', 'on'),
    'primary': ('SELECT pg_catalog.pg_is_in_recovery()', 'f'),
    'standby': ('SELECT pg_catalog.pg_is_in_recovery()', 't'),
}


async def session_suits(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    messages: List[Tuple[bytes, bytes]],
    wanted: str,
    upstream: Upstream,
    secrets: Iterable[str],
) -> bool:
    """
    Whether a server that answered is the one targetSessionAttrs asks for, judged as libpq judges it.

    From the ParameterStatus a server of PostgreSQL 14 or later reports at
    startup (``in_hot_standby``, ``default_transaction_read_only``); else
    with one query on the upstream before the node's session starts (the
    node never sees it): ``SHOW transaction_read_only`` for read-write and
    read-only, ``pg_is_in_recovery()`` for primary and standby.

    Args:
        reader: The database's stream, read side, past ReadyForQuery.
        writer: The database's stream, write side.
        messages: The database's startup messages.
        wanted: One of read-write, read-only, primary, standby.
        upstream: The host, for a refusal.
        secrets: The secrets to keep out of a log line.

    Returns:
        True when it suits.

    Raises:
        _Fail: The query broke the protocol, or the server refused it (a
            :class:`_Refusal` with its SQLSTATE: a host list tries its next
            host, and reports this when no host suits).
    """
    reported: Dict[str, str] = {}
    for kind, body in messages:
        if kind == b'S':
            name, _, rest = body.partition(b'\x00')
            value = rest.split(b'\x00', 1)[0]
            reported[name.decode('utf-8', 'replace')] = value.decode('utf-8', 'replace')
    hot, read_only = reported.get('in_hot_standby'), reported.get('default_transaction_read_only')
    if hot is not None and read_only is not None:
        writable = hot == 'off' and read_only == 'off'
        return {
            'read-write': writable,
            'read-only': not writable,
            'primary': hot == 'off',
            'standby': hot == 'on',
        }[wanted]
    if hot is not None and wanted in ('primary', 'standby'):
        return (hot == 'on') == (wanted == 'standby')

    # An older server: ask, on the session before the node's starts
    query, suits = _SUITS_QUERY[wanted]
    writer.write(_message(b'Q', query.encode('ascii') + b'\x00'))
    await writer.drain()
    answer: Optional[str] = None
    while True:
        kind, body = await _upstream_message(reader)
        if kind == b'D' and answer is None and len(body) >= 6 and struct.unpack('!h', body[:2])[0] >= 1:
            length = struct.unpack('!i', body[2:6])[0]
            if length >= 0:
                answer = body[6 : 6 + length].decode('utf-8', 'replace')
        elif kind == b'E':
            # Asked of a server that refuses to say: its refusal, as libpq's "failed" goes on to the next
            # host and is reported if none suits (a SHOW answered with the wrong value is only no match)
            raise _upstream_refusal(upstream, body, secrets)
        if kind == b'Z':
            return answer == suits


def _startup_message(upstream: Upstream, params: Dict[str, str]) -> bytes:
    """
    The StartupMessage to the database: the node's parameters as the connection's user.

    The connection's options (``Upstream.options``, libpq's PGOPTIONS), when
    it has any, are sent as the ``options`` parameter in place of the node's
    (which pins its own empty): they are the connection owner's settings.

    Args:
        upstream: The upstream: its user, database and options.
        params: The node's startup parameters.

    Returns:
        The packet.
    """
    sent = {'user': upstream.user, 'database': upstream.database}
    sent.update((name, value) for name, value in params.items() if name not in _NOT_FORWARDED)
    if upstream.options:
        sent['options'] = upstream.options
    body = struct.pack('!I', PROTOCOL_3_0)
    body += b''.join(_wire(name) + b'\x00' + _wire(value) + b'\x00' for name, value in sent.items()) + b'\x00'
    return struct.pack('!I', len(body) + 4) + body


def _md5_response(user: str, password: str, salt: bytes) -> bytes:
    """
    The PasswordMessage body for ``AuthenticationMD5Password``.

    Args:
        user: The database user.
        password: Its password.
        salt: The four bytes the database sent.

    Returns:
        ``md5`` + hex(md5(hex(md5(password + user)) + salt)), NUL-terminated.
    """
    inner = hashlib.md5(password.encode('utf-8') + user.encode('utf-8'), usedforsecurity=False).hexdigest()
    outer = hashlib.md5(inner.encode('ascii') + salt, usedforsecurity=False).hexdigest()
    return b'md5' + outer.encode('ascii') + b'\x00'


def _upstream_refusal(upstream: Upstream, body: bytes, scrubbed: Iterable[str]) -> _Refusal:
    """
    What the node is told of a database's ErrorResponse during login (D6), its text logged only.

    The node gets the database's SQLSTATE and severity and the fixed text
    for that SQLSTATE (:func:`login_failed_text`: its cause where the code
    says one, else :data:`LOGIN_FAILED`). Every other field (the message, detail, hint,
    where, schema/table/column, file/line/routine) is dropped, because it may
    name the real user or the database's objects; the message and detail go to
    the server log.

    Args:
        upstream: The upstream that refused.
        body: The ErrorResponse's body.
        scrubbed: The secrets to keep out of the log line.

    Returns:
        The failure to raise (a :class:`_Refusal`): the SQLSTATE when it is five digits or capital
        letters, else ``28P01``; the non-localized severity when it is one of
        :data:`_SEVERITIES`, else the localized one if it is, else ``FATAL``.
    """
    # Step 1: the code, checked before anything is logged: a malformed one
    # may carry text that is not scrubbed, so only a valid SQLSTATE is kept
    fields = _error_fields(body)
    code = fields.get('C', '')
    sqlstate = code if _SQLSTATE.fullmatch(code) else LOGIN_FAILED_SQLSTATE

    # Step 2: the whole refusal, to the server log only
    _log.warning(
        'The database at %s:%s refused a login lane login (%s): %s',
        upstream.host,
        upstream.port,
        sqlstate,
        _scrub(' '.join(fields[letter] for letter in 'MD' if fields.get(letter)), scrubbed),
    )

    # Step 3: what the node may see: the code and the severity, checked, and the
    # cause the database's own code names (a code it did not send names none)
    severity = next((value for value in (fields.get('V'), fields.get('S')) if value in _SEVERITIES), 'FATAL')
    return _Refusal(sqlstate, login_failed_text(code) if sqlstate == code else LOGIN_FAILED, severity)


# =============================================================================
# SCRAM-SHA-256 (RFC 5802, RFC 7677), THE CLIENT SIDE
# =============================================================================


class _Scram:
    """
    One SCRAM-SHA-256 exchange as the client: with no channel binding (gs2 header ``n,,``) unless asked.

    The lane's logins use the gs2 header ``n,,``. A caller that asks for
    channel binding gets SCRAM-SHA-256-PLUS with tls-server-end-point
    (``p=tls-server-end-point,,`` and the certificate's hash in the
    ``c=`` attribute), or ``y,,`` (the client binds, the server offered no
    PLUS), as libpq writes them.

    Attributes:
        verified: True once the database has proven it holds the password (its server signature checked).
        bound: True for SCRAM-SHA-256-PLUS (the exchange carries the channel binding).
        mechanism: The SASL mechanism the exchange names.
    """

    def __init__(self, password: str, *, binding: Optional[bytes] = None, supported: bool = False) -> None:
        """
        Start an exchange.

        Args:
            password: The connection's password, SASLprep'd as libpq does.
            binding: The tls-server-end-point data (:func:`tls_server_end_point`) for
                SCRAM-SHA-256-PLUS; None for SCRAM-SHA-256.
            supported: Without ``binding``: True writes the gs2 header ``y,,``
                (the client would bind; the server offered no PLUS), False ``n,,``.
        """
        self._password = _saslprep(password).encode('utf-8')
        self._nonce = base64.b64encode(secrets.token_bytes(18)).decode('ascii')
        self._first_bare = f'n=,r={self._nonce}'
        self._server_signature: Optional[bytes] = None
        self.verified = False
        self.bound = binding is not None
        self.mechanism = SCRAM_SHA_256_PLUS if self.bound else SCRAM_SHA_256
        if binding is not None:
            self._gs2 = 'p=tls-server-end-point,,'
        else:
            self._gs2 = 'y,,' if supported else 'n,,'
        # The c= attribute's input: the gs2 header, then the binding data (RFC 5802 §7, cbind-input)
        self._cbind = base64.b64encode(self._gs2.encode('ascii') + (binding or b'')).decode('ascii')

    def __repr__(self) -> str:
        """Nothing of the exchange: its keys derive from the password."""
        return '<_Scram>'

    def initial_response(self) -> bytes:
        """
        The SASLInitialResponse body: the mechanism, then the client-first-message.

        Postgres takes the user from the startup packet, so the message's own
        user name is empty, as libpq sends it.

        Returns:
            The body.
        """
        first = f'{self._gs2}{self._first_bare}'.encode('ascii')
        return self.mechanism.encode('ascii') + b'\x00' + struct.pack('!i', len(first)) + first

    async def final_response(
        self, server_first: bytes, derive: Callable[[bytes, bytes, int], Awaitable[bytes]]
    ) -> bytes:
        """
        The client-final-message, with the proof, for the database's server-first-message.

        Args:
            server_first: The AuthenticationSASLContinue data.
            derive: PBKDF2 (``(password, salt, rounds) -> salted``), run as the terminator bounds it.

        Returns:
            The SASLResponse body.

        Raises:
            _Fail: ``08P01`` when the challenge is malformed or its nonce is
                not ours extended; ``28000`` (:data:`SCRAM_TOO_COSTLY`) when it
                asks for more rounds than :data:`MAX_SCRAM_ITERATIONS`, before
                anything is derived.
        """
        # Step 1: the challenge: our nonce extended, a salt, a round count
        if self._server_signature is not None:
            raise _Fail('08P01', 'the database sent a second SCRAM challenge')
        try:
            text = server_first.decode('utf-8')
            attributes = _scram_attributes(text)
            nonce = attributes['r']
            salt = base64.b64decode(attributes['s'], validate=True)
            iterations = int(attributes['i'])
        except (UnicodeDecodeError, KeyError, ValueError, binascii.Error):
            raise _Fail('08P01', 'the database sent a malformed SCRAM challenge') from None
        if (
            'm' in attributes
            or not nonce.startswith(self._nonce)
            or len(nonce) <= len(self._nonce)
            or not salt
            or iterations < 1
        ):
            raise _Fail('08P01', 'the database sent an invalid SCRAM challenge')
        if iterations > MAX_SCRAM_ITERATIONS:
            _log.warning(
                'A database asked for %s SCRAM iterations; the login lane derives at most %s',
                iterations,
                MAX_SCRAM_ITERATIONS,
            )
            raise _Fail('28000', SCRAM_TOO_COSTLY)

        # Step 2: the salted password, on the worker pool (deliberately slow), as the terminator bounds it
        salted = await derive(self._password, salt, iterations)

        # Step 3: the proof, and the signature the database must send back
        client_key = _hmac(salted, b'Client Key')
        without_proof = f'c={self._cbind},r={nonce}'
        auth_message = f'{self._first_bare},{text},{without_proof}'.encode('utf-8')
        signature = _hmac(hashlib.sha256(client_key).digest(), auth_message)
        proof = bytes(a ^ b for a, b in zip(client_key, signature))
        self._server_signature = _hmac(_hmac(salted, b'Server Key'), auth_message)
        return f'{without_proof},p={base64.b64encode(proof).decode("ascii")}'.encode('ascii')

    def verify(self, server_final: bytes, upstream: Upstream) -> None:
        """
        Check the database's server-final-message: it must prove it holds the password too.

        Args:
            server_final: The AuthenticationSASLFinal data.
            upstream: The upstream, for the log.

        Raises:
            _Fail: ``28P01`` for a SCRAM error (``e=``); ``28000`` for a wrong
                signature; ``08P01`` when it is out of order or malformed.
        """
        if self._server_signature is None or self.verified:
            raise _Fail('08P01', 'the database ended SCRAM out of order')
        try:
            attributes = _scram_attributes(server_final.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise _Fail('08P01', 'the database sent a malformed SCRAM result') from None
        if 'e' in attributes:
            # Only an error RFC 5802 names is logged as sent: any other text
            # could carry the password, and the log never sees it
            error = attributes['e'] if attributes['e'] in _SCRAM_ERRORS else 'an unrecognised error'
            _log.warning('The database at %s:%s ended SCRAM with an error: %s', upstream.host, upstream.port, error)
            raise _Fail(LOGIN_FAILED_SQLSTATE, LOGIN_FAILED)
        try:
            signature = base64.b64decode(attributes['v'], validate=True)
        except (KeyError, ValueError, binascii.Error):
            raise _Fail('08P01', 'the database sent a malformed SCRAM result') from None
        if not hmac.compare_digest(signature, self._server_signature):
            _log.warning('The database at %s:%s sent a wrong SCRAM server signature', upstream.host, upstream.port)
            raise _Fail('28000', "the database could not prove it holds the connection's password")
        self.verified = True


def _scram_attributes(text: str) -> Dict[str, str]:
    """
    A SCRAM message's attributes (``a=value``, comma-separated).

    Args:
        text: The message.

    Returns:
        The attributes by their one-letter name.

    Raises:
        ValueError: A part is not ``a=value``.
    """
    attributes: Dict[str, str] = {}
    for part in text.split(','):
        name, equals, value = part.partition('=')
        if not equals or len(name) != 1:
            raise ValueError('not a SCRAM attribute')
        attributes[name] = value
    return attributes


def _hmac(key: bytes, message: bytes) -> bytes:
    """HMAC-SHA-256 of a message."""
    return hmac.new(key, message, hashlib.sha256).digest()


def _saslprep(text: str) -> str:
    """
    SASLprep (RFC 4013) a password as libpq and the Postgres server do, falling back to the text as given.

    An ASCII password is used as it is; one that SASLprep prohibits (or
    leaves empty) is used as given, which is what the server did when the
    password was set.

    Args:
        text: The password.

    Returns:
        The prepared password.
    """
    # Step 1: ASCII needs nothing
    if text.isascii():
        return text

    # Step 2: map (non-ASCII spaces to a space, the "mapped to nothing" set away), then NFKC
    mapped = ''.join(
        ' ' if stringprep.in_table_c12(char) else char for char in text if not stringprep.in_table_b1(char)
    )
    prepared = unicodedata.normalize('NFKC', mapped)
    if not prepared:
        return text

    # Step 3: the prohibited and unassigned characters
    prohibited = (
        stringprep.in_table_a1,
        stringprep.in_table_c12,
        stringprep.in_table_c21_c22,
        stringprep.in_table_c3,
        stringprep.in_table_c4,
        stringprep.in_table_c5,
        stringprep.in_table_c6,
        stringprep.in_table_c7,
        stringprep.in_table_c8,
        stringprep.in_table_c9,
    )
    if any(check(char) for char in prepared for check in prohibited):
        return text

    # Step 4: bidirectional text: right-to-left throughout, or none of it
    if any(stringprep.in_table_d1(char) for char in prepared):
        if any(stringprep.in_table_d2(char) for char in prepared):
            return text
        if not (stringprep.in_table_d1(prepared[0]) and stringprep.in_table_d1(prepared[-1])):
            return text
    return prepared


# =============================================================================
# WIRE FORMAT
# =============================================================================


def _int32(data: bytes, offset: int) -> int:
    """An unsigned big-endian 32-bit integer at an offset."""
    return struct.unpack_from('!I', data, offset)[0]


def _message(kind: bytes, body: bytes) -> bytes:
    """A protocol message: its type byte, its length (itself included), its body."""
    return kind + struct.pack('!I', len(body) + 4) + body


def _wire(text: str) -> bytes:
    """A startup parameter's text as it arrived, byte for byte."""
    return text.encode('utf-8', 'surrogateescape')


def _error_response(sqlstate: str, message: str, severity: str = 'FATAL') -> bytes:
    """
    An ErrorResponse with four fields: the severity (localized and not), the SQLSTATE and the message.

    Args:
        sqlstate: The SQLSTATE.
        message: The message.
        severity: The severity, ``FATAL`` unless a database's refusal said otherwise.

    Returns:
        The message's bytes.
    """
    fields = ((b'S', severity), (b'V', severity), (b'C', sqlstate), (b'M', message.replace('\x00', '')))
    return _message(b'E', b''.join(code + text.encode('utf-8') + b'\x00' for code, text in fields) + b'\x00')


def _error_fields(body: bytes) -> Dict[str, str]:
    """
    An ErrorResponse's fields by their one-letter code.

    Args:
        body: The message's body.

    Returns:
        The fields that parse; a malformed tail is dropped.
    """
    fields: Dict[str, str] = {}
    for part in body.split(b'\x00'):
        if part:
            fields[chr(part[0])] = part[1:].decode('utf-8', 'replace')
    return fields


async def _read_startup(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes:
    """
    The node's startup packet, past any SSLRequest or GSSENCRequest (each answered ``N``).

    Args:
        reader: The node's stream, read side.
        writer: The node's stream, write side.

    Returns:
        The packet after its length: the version or request code, then the rest.

    Raises:
        _Fail: A length out of range, or more encryption requests than :data:`_MAX_NEGOTIATIONS`.
        asyncio.IncompleteReadError: The node went away.
    """
    for negotiations in range(_MAX_NEGOTIATIONS + 1):
        length = _int32(await reader.readexactly(4), 0)
        if not 8 <= length <= MAX_STARTUP:
            raise _Fail('08P01', 'invalid length of startup packet')
        body = await reader.readexactly(length - 4)
        if _int32(body, 0) not in (SSL_REQUEST, GSSENC_REQUEST) or length != 8:
            return body
        if negotiations == _MAX_NEGOTIATIONS:
            break
        writer.write(b'N')
        await writer.drain()
    raise _Fail('08P01', 'too many encryption requests before the startup packet')


def _parameters(data: bytes) -> Dict[str, str]:
    """
    A StartupMessage's parameters.

    Args:
        data: The packet after its version: ``name\\0value\\0`` pairs, then a NUL.

    Returns:
        The parameters, in order; text that is not UTF-8 kept byte for byte.

    Raises:
        _Fail: The layout is not pairs ending in a NUL, or a name is empty.
    """
    parts = data[:-1].split(b'\x00') if data.endswith(b'\x00') else [b'?']
    if parts[-1] != b'' or len(parts) % 2 != 1:
        raise _Fail('08P01', 'invalid startup packet layout')
    params: Dict[str, str] = {}
    for index in range(0, len(parts) - 1, 2):
        if not parts[index]:
            raise _Fail('08P01', 'invalid startup packet layout: a parameter without a name')
        params[parts[index].decode('utf-8', 'surrogateescape')] = parts[index + 1].decode('utf-8', 'surrogateescape')
    return params


def _password(body: bytes) -> str:
    """
    The token a PasswordMessage carries.

    Args:
        body: The message's body: the password, NUL-terminated.

    Returns:
        The token.

    Raises:
        LoginRefused: ``bad_password`` when it is not NUL-terminated UTF-8 text (the bytes are never shown).
    """
    if not body.endswith(b'\x00'):
        raise LoginRefused('bad_password', 'The password message is not a NUL-terminated string')
    try:
        return body[:-1].decode('utf-8')
    except UnicodeDecodeError:
        raise LoginRefused('bad_password', 'The password is not UTF-8 text') from None


async def _read_message(reader: asyncio.StreamReader, limit: int, too_long: str) -> Tuple[bytes, bytes]:
    """
    One protocol message: its type byte and its body.

    Args:
        reader: The stream.
        limit: The longest body accepted.
        too_long: The failure's message for a length out of range.

    Returns:
        ``(type, body)``.

    Raises:
        _Fail: The length is out of range.
        asyncio.IncompleteReadError: The stream ended.
    """
    head = await reader.readexactly(5)
    length = _int32(head, 1)
    if length < 4 or length - 4 > limit:
        raise _Fail('08P01', too_long)
    return head[:1], await reader.readexactly(length - 4)


async def _upstream_message(reader: asyncio.StreamReader) -> Tuple[bytes, bytes]:
    """
    One of the database's messages during login; its going away is the node's error, not a silent close.

    Args:
        reader: The database's stream, read side.

    Returns:
        ``(type, body)``.

    Raises:
        _Fail: ``08006`` when the database closed; ``08P01`` for a message too long.
    """
    try:
        return await _read_message(reader, MAX_LOGIN_MESSAGE, 'the database sent a message too long during login')
    except (asyncio.IncompleteReadError, ConnectionError):
        raise _Fail('08006', 'the database closed the connection during login') from None


async def _upstream_read(reader: asyncio.StreamReader, count: int) -> bytes:
    """
    Bytes the database must send during login.

    Args:
        reader: The database's stream, read side.
        count: How many.

    Returns:
        The bytes.

    Raises:
        _Fail: ``08006`` when the database closed.
    """
    try:
        return await reader.readexactly(count)
    except (asyncio.IncompleteReadError, ConnectionError):
        raise _Fail('08006', 'the database closed the connection during login') from None


# =============================================================================
# HELPERS
# =============================================================================


def _pinned(upstream: Upstream, writer: Optional[asyncio.StreamWriter]) -> Upstream:
    """
    The upstream for a session's cancels: narrowed to the address it is connected to, without its password.

    Args:
        upstream: The session's upstream.
        writer: The database's stream.

    Returns:
        The upstream with that one address (all of them when it is not
        known), its TLS policy, and an empty password.
    """
    peer = writer.get_extra_info('peername') if writer is not None else None
    try:
        addresses = (ipaddress.ip_address(peer[0]),)
    except (TypeError, IndexError, ValueError):
        addresses = upstream.addresses
    return dataclasses.replace(upstream, addresses=addresses, password='')


def _hold(messages: List[Tuple[bytes, bytes]], held: int, kind: bytes, body: bytes) -> int:
    """
    Keep one of the database's messages before ReadyForQuery, within :data:`MAX_LOGIN_HELD` for them all.

    Args:
        messages: The messages held so far; this one is added.
        held: Their bytes so far, each with its header.
        kind: The message's type.
        body: Its body.

    Returns:
        The bytes held, this message's included.

    Raises:
        _Fail: ``08P01`` when the messages come to more than :data:`MAX_LOGIN_HELD`.
    """
    held += 5 + len(body)
    if held > MAX_LOGIN_HELD:
        raise _Fail('08P01', 'the database sent too much before ReadyForQuery')
    messages.append((kind, body))
    return held


def _draw_cancel_key() -> Tuple[int, bytes]:
    """
    A random cancel key for a node, from :mod:`secrets`; by a module name so a test can script it.

    Returns:
        ``(pid, secret)``: a positive int32 process id and a secret of
        :data:`_CANCEL_SECRET_BYTES` bytes, protocol 3.0's length.
    """
    return secrets.randbelow(_MAX_CANCEL_PID) + 1, secrets.token_bytes(_CANCEL_SECRET_BYTES)


def _forget_secrets(session: _Session) -> None:
    """
    Drop a session's token and upstream password: its login is over.

    Args:
        session: The connection.
    """
    session.secrets.clear()
    if session.upstream is not None and session.upstream.password:
        session.upstream = dataclasses.replace(session.upstream, password='')


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """
    Copy one direction of a session as raw bytes until it ends or fails.

    Args:
        reader: Where bytes come from.
        writer: Where they go.
    """
    try:
        while True:
            chunk = await reader.read(_CHUNK)
            if not chunk:
                return
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError):
        return


def _scrub(text: str, scrubbed: Iterable[str]) -> str:
    """
    A message with every secret in it blanked: the last guard before a log line or an error.

    Args:
        text: The message.
        scrubbed: The secrets (the token, the upstream password).

    Returns:
        The message.
    """
    for secret in scrubbed:
        if secret:
            text = text.replace(secret, '[redacted]')
    return text


__all__: List[str] = [
    'AUTH_CLEARTEXT',
    'AUTH_MD5',
    'AUTH_OK',
    'AUTH_SASL',
    'AUTH_SASL_CONTINUE',
    'AUTH_SASL_FINAL',
    'BUSY',
    'BUSY_SQLSTATE',
    'CANCEL_REQUEST',
    'CHANNEL_BINDINGS',
    'CHANNEL_BINDING_NO_HASH',
    'CHANNEL_BINDING_REQUIRED',
    'GSSENC_REQUEST',
    'LOGIN_FAILED',
    'LOGIN_FAILED_BY_SQLSTATE',
    'LOGIN_FAILED_SQLSTATE',
    'LOGIN_TIMEOUT',
    'MAX_CANCEL_FORWARDS',
    'MAX_DERIVATIONS',
    'MAX_SCRAM_ITERATIONS',
    'NO_PASSWORD',
    'PRE_PROOF_CUT',
    'PROTOCOL',
    'PROTOCOL_3_0',
    'SCRAM_SHA_256_PLUS',
    'SCRAM_TOO_COSTLY',
    'SSL_REQUEST',
    'PostgresTerminator',
    'login_failed_text',
    'session_suits',
    'tls_server_end_point',
    'try_next_host',
]


# =============================================================================
# A CONNECTION'S TEST (postgres item 14)
# =============================================================================

#: The application name a connection's Test logs in with, so a database's own log can tell it apart.
PROBE_APPLICATION = 'rocketride-connection-test'


async def probe(
    lane: LoginLane,
    upstream: Upstream,
    statements: Sequence[bytes],
    *,
    tried: Optional[List[Tuple[str, Optional[str]]]] = None,
    ran: Optional[List[Optional[str]]] = None,
) -> List[Optional[str]]:
    """
    Log in to a database exactly as a run does, run each statement, and log out (a connection's Test).

    The lane's own steps: :meth:`LoginLane.open` (the checked addresses, the
    type's connect timeout), the TLS policy, the startup as the connection's
    user, the database's own login (SCRAM, MD5 or cleartext, as for a run,
    deriving through :meth:`LoginLane.derive`), then each statement as a
    simple query, then Terminate.

    A host list is walked as the terminator walks it: :func:`host_order`
    (prefer-standby's two passes), :func:`try_next_host` to skip a host and
    :func:`session_suits` for a server that is not the kind asked for, so a
    Test passes exactly where a run's login would: each host's login after
    its TCP connect within :meth:`LoginLane.host_bound` (``upstream_timeout``
    past it), and a host found gone in a first pass not tried in the second.
    The statements run on the host that answered.

    Args:
        lane: The login lane (its ``open``, ``host_bound`` and ``derive``).
        upstream: Where and as whom (``LoginLane.upstream_for``), a host
            list's other hosts in its ``alternates``.
        statements: The statements to run, each one simple query.
        tried: Filled as the walk goes, so a Test cut off by its time still
            says what it reached: ``(host:port, why it was skipped)`` per host
            tried, why None for the one that answered.
        ran: Filled as each statement finishes, so a Test cut off by its
            time still has the answers of the statements that finished.

    Returns:
        Per statement, None when it ran, else the SQLSTATE it failed with;
        never the database's message.

    Raises:
        LoginRefused: The lane's own codes (``upstream_unreachable``,
            ``upstream_timeout``, ``tls_required``, ``tls_failed``,
            ``no_password``), ``login_refused`` with the
            database's SQLSTATE and the lane's fixed words when it refused the
            login, ``upstream_lost`` when it broke off; for a host list,
            ``login_refused`` with the SQLSTATE of the last host that answered
            and refused (no such database there), ``upstream_unreachable`` when no host answered and
            ``no_suitable_host`` when none was the server asked for, as the
            terminator says them.
    """
    tried = [] if tried is None else tried
    single = not upstream.alternates
    skipped = False
    refused: Optional[_Refusal] = None
    # A host found gone in prefer-standby's first pass is not waited on again in its second (as a run's walk)
    gone: Set[Tuple[str, int]] = set()
    tries = list(host_order(upstream))
    for index, (wanted, candidate) in enumerate(tries):
        if (candidate.host, candidate.port) in gone:
            continue
        where = _host_words(candidate)
        writer: Optional[asyncio.StreamWriter] = None
        # Once the TCP connect is up, the socket is closed however the host's turn ends: a skip, a refusal, the
        # statements' end, or the Test's own time cancelling the probe mid-login (which still propagates)
        try:
            try:
                reader, writer = await lane.open(candidate)
                # Everything after the TCP connect within the host's own bound, as a run's login
                suits = await _within_host(
                    lane.host_bound(candidate), candidate, _probe_host(lane, reader, writer, candidate, wanted)
                )
            except (LoginRefused, _Fail, OSError, asyncio.IncompleteReadError) as error:
                if _ends_walk(single, index == len(tries) - 1, error):
                    raise _probe_refusal(error) from None
                tried.append((where, _probe_refusal(error).message))
                skipped = True
                if isinstance(error, _Refusal):
                    refused = error
                if _host_gone(error):
                    gone.add((candidate.host, candidate.port))
                continue
            if not suits:
                # It answered, but is not the server asked for
                tried.append((where, f'is not a {wanted} server'))
                continue
            tried.append((where, None))
            try:
                return await _probe_statements(reader, writer, statements, [] if ran is None else ran)
            except (asyncio.IncompleteReadError, ConnectionError, OSError, _Fail):
                raise LoginRefused('upstream_lost', 'The database closed the connection during the test') from None
        finally:
            if writer is not None:
                writer.close()
    if refused is not None:
        # As the terminator says it: a host that answered and refused, its SQLSTATE
        raise _probe_refusal(refused)
    if skipped and upstream.target_session_attrs == 'any':
        raise LoginRefused('upstream_unreachable', 'No host of the connection answers')
    raise LoginRefused(
        'no_suitable_host', f'No host of the connection is a {upstream.target_session_attrs} server that answers'
    )


async def _probe_host(
    lane: LoginLane, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, upstream: Upstream, wanted: str
) -> bool:
    """
    One host's login for a Test once its TCP connection is up, and whether it is the server ``wanted`` asks for.

    Raises:
        LoginRefused, _Fail, OSError, asyncio.IncompleteReadError: as a run's login on one host raises them.
    """
    messages = await _probe_login(lane, reader, writer, upstream)
    return wanted == 'any' or await session_suits(reader, writer, messages, wanted, upstream, [upstream.password])


def _host_words(upstream: Upstream) -> str:
    """One host as a Test names it to the connection's owner: ``host:port``, an IPv6 address bracketed."""
    host = f'[{upstream.host}]' if ':' in upstream.host else upstream.host
    return f'{host}:{upstream.port}'


def _probe_refusal(error: BaseException) -> LoginRefused:
    """What one host's failed login is, in the lane's words: its own refusal, the database's, or a break."""
    if isinstance(error, LoginRefused):
        return error
    if isinstance(error, _Fail):
        return LoginRefused('login_refused', f'{error.message} (SQLSTATE {error.sqlstate})')
    return LoginRefused('upstream_lost', 'The database closed the connection during the test')


async def _probe_login(
    lane: LoginLane, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, upstream: Upstream
) -> List[Tuple[bytes, bytes]]:
    """
    One host's login for a Test: TLS, the startup, the database's login, its messages up to ReadyForQuery.

    Raises:
        LoginRefused, _Fail, OSError, asyncio.IncompleteReadError: as a run's login on one host raises them.
    """

    async def derive(password: bytes, salt: bytes, iterations: int) -> bytes:
        # the lane's one derivation slot pool, a run's logins' too (_pbkdf2 read now, for a test's stand-in)
        return await lane.derive(functools.partial(_pbkdf2, 'sha256', password, salt, iterations))

    await _negotiate_tls(reader, writer, upstream)
    writer.write(_startup_message(upstream, {'application_name': PROBE_APPLICATION}))
    await writer.drain()
    await _authenticate(reader, writer, upstream, [upstream.password], derive)
    # the database's messages up to ReadyForQuery; a refusal here is the login's too
    messages: List[Tuple[bytes, bytes]] = []
    held = 0
    while True:
        kind, body = await _upstream_message(reader)
        if kind == b'E':
            raise _upstream_refusal(upstream, body, [upstream.password])
        held = _hold(messages, held, kind, body)
        if kind == b'Z':
            return messages


async def _probe_statements(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    statements: Sequence[bytes],
    states: List[Optional[str]],
) -> List[Optional[str]]:
    """Each statement as one simple query, its SQLSTATE or None added to ``states`` as it finishes, then Terminate."""
    for statement in statements:
        writer.write(_message(b'Q', statement + b'\x00'))
        await writer.drain()
        state: Optional[str] = None
        while True:
            kind, body = await _upstream_message(reader)
            if kind == b'E' and state is None:
                sent = _error_fields(body).get('C', '')
                state = sent if _SQLSTATE.fullmatch(sent) else 'XX000'
            if kind == b'Z':
                break
        states.append(state)
    writer.write(_message(b'X', b''))
    await writer.drain()
    return states
