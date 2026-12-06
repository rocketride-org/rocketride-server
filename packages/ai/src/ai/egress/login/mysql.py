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
The MySQL terminator of the login lane: the proxy is the server to the node and the client to the database.

A database node's driver (PyMySQL) connects to the ``mysql`` or ``mariadb``
listener on loopback and logs in as ``<type>/<label>``, with the engine's
per-launch token as its password. Toward the node the proxy is the server:

0. It takes connections from this machine only: one from any other address
   gets ERR 1045 / ``28000`` at accept, before any greeting and before the
   lane is asked anything. The lane is loopback-only until it speaks TLS
   toward the node and k8s is wired. Until the engine is proven, a
   connection holds a place among the lane's pending logins, for
   :data:`~.lane.PRE_PROOF_TIMEOUT` at most (when every place is held the
   oldest pending connection is cut, never a proven one). From the proof
   until the node's OK, the login holds one of its engine's places, waiting
   for one when the engine has :data:`~.lane.MAX_ENGINE_LOGINS` logins in
   progress; a session that relays holds none. A login whose timeout runs
   out while it waits for a place gets 1040 / ``08004`` (too many
   connections); nothing else is refused for being busy.
1. It greets (protocol 10) with a fixed version, ``8.0.40-rocketride-login``,
   or ``5.5.5-10.6.0-MariaDB-rocketride-login`` on the ``mariadb`` listener
   (the proxy greets before it knows the upstream, D3), a connection id, a
   fresh 20-byte nonce, the plugin ``caching_sha2_password`` and
   :data:`PROXY_CAPS`. Never ``CLIENT_SSL``: the hop is loopback.
2. It reads the HandshakeResponse41 (flags, user, scramble, database, plugin,
   connect attributes). A driver that answered for another plugin is switched
   to ``caching_sha2_password`` with the same nonce. The lane speaks UTF-8
   only: a handshake whose collation is not a utf8mb3 or utf8mb4 one, or
   whose user or database is not UTF-8, gets 1115 / ``42000``.
3. The scramble proves the engine. ``caching_sha2_password``'s fast path
   sends ``SHA256(p) XOR SHA256(SHA256(SHA256(p)) + nonce)``, and identity
   keeps ``SHA256(token)`` per engine, which is exactly the ``SHA256(p)``
   stage, so :func:`scramble_check` tests each engine's digest without the
   token. The proxy never asks for full authentication, never takes
   ``mysql_native_password`` and never a cleartext password.
4. :meth:`LoginLane.authorize` names the upstream: the connection's user (or
   its read-only user), host, database and TLS policy.

Toward the database the proxy is the client:

5. It opens the connection and registers both sockets on the lane, against
   the revocation epoch taken before the proof: an engine or control cut in
   between refuses the login. It reads the greeting, and asks for TLS when
   the policy wants it and the server offers it (an SSLRequest, then TLS on
   the same socket); bytes buffered at the upgrade refuse the login, since
   they would be read as if TLS had carried them. A policy that needs TLS
   refuses a server without it.
6. Its HandshakeResponse41 carries the driver's flags within
   :data:`PROXY_CAPS` and the server's. A driver flag within
   :data:`PROXY_CAPS` that shapes the wire format (:data:`WIRE_FLAGS`) which
   the server lacks refuses the login: the
   bytes are relayed raw after the login, so both hops must agree on them.
   The driver's connect attributes and database go along.
7. It logs in with the connection's password: ``caching_sha2_password``
   (fast; full authentication over TLS as the password, without TLS
   RSA-encrypted under the server's public key), ``mysql_native_password``,
   and a switch between them. An ERR (in place of the greeting, to the
   handshake response, or during the auth exchange) reaches the node with the
   server's own error number and SQLSTATE, so a driver's retry logic still
   sees ``1040`` (D6), but with a fixed message: the server's text, which
   names the real user, goes only to the server log, the connection's
   password blanked in it. An ERR without a
   well-formed SQLSTATE (a server sends none before it knows the client
   speaks 4.1) keeps its number with ``HY000``; one with no number reaches
   the node as 1045 / ``28000``.
8. On the server's OK the node gets the fast-auth success and an OK with the
   server's status flags, and the proxy relays both ways until either side
   closes: the database's bytes raw, the node's packet by packet (their
   framing read, their bytes unchanged). Both sockets are tracked on the
   lane, so revoking the engine's token or ending the control's hold cuts
   the session.

After the login:

- ``COM_CHANGE_USER`` is not supported on the lane: it closes the session
  at once, is logged, and never reaches the database (the node's commands
  are told apart by their framing, which is why compression is never
  offered or asked).
- The database check holds at login only (D1): a later ``USE`` or
  ``COM_INIT_DB`` reaches the database unchecked; the database user's own
  grants are the boundary.
- The connection id the node sees is the proxy's, not the server's (the proxy
  greets before it connects), so a ``KILL`` must name ``CONNECTION_ID()``.
- No compression, no ``LOAD DATA LOCAL`` (``CLIENT_LOCAL_FILES`` is not
  offered), no session tracking, no TLS toward the node.

Nothing here logs or raises the token, its digest, a scramble or the
connection's password.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import ssl
import struct
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

from ..credential_types import LOGIN_BUDGETS
from ..identity import EngineRef
from .lane import PRE_PROOF_TIMEOUT, LoginLane, LoginRefused, Upstream, buffered, is_loopback, login_budget

_log = logging.getLogger(__name__)

# =============================================================================
# CONSTANTS
# =============================================================================

# Capability flags (the protocol's CLIENT_* bits)
CLIENT_LONG_PASSWORD = 0x00000001
CLIENT_FOUND_ROWS = 0x00000002
CLIENT_LONG_FLAG = 0x00000004
CLIENT_CONNECT_WITH_DB = 0x00000008
CLIENT_COMPRESS = 0x00000020
CLIENT_LOCAL_FILES = 0x00000080
CLIENT_PROTOCOL_41 = 0x00000200
CLIENT_SSL = 0x00000800
CLIENT_TRANSACTIONS = 0x00002000
CLIENT_SECURE_CONNECTION = 0x00008000
CLIENT_MULTI_STATEMENTS = 0x00010000
CLIENT_MULTI_RESULTS = 0x00020000
CLIENT_PS_MULTI_RESULTS = 0x00040000
CLIENT_PLUGIN_AUTH = 0x00080000
CLIENT_CONNECT_ATTRS = 0x00100000
CLIENT_PLUGIN_AUTH_LENENC_CLIENT_DATA = 0x00200000
CLIENT_SESSION_TRACK = 0x00800000
CLIENT_DEPRECATE_EOF = 0x01000000
CLIENT_ZSTD_COMPRESSION_ALGORITHM = 0x04000000

#: Compression, never offered or asked: the relay reads the node's packet
#: framing, which only holds uncompressed
_COMPRESSION = CLIENT_COMPRESS | CLIENT_ZSTD_COMPRESSION_ALGORITHM

#: What the proxy offers the node, and the most it passes on to the database
PROXY_CAPS = (
    CLIENT_LONG_PASSWORD
    | CLIENT_FOUND_ROWS
    | CLIENT_LONG_FLAG
    | CLIENT_CONNECT_WITH_DB
    | CLIENT_PROTOCOL_41
    | CLIENT_TRANSACTIONS
    | CLIENT_SECURE_CONNECTION
    | CLIENT_MULTI_STATEMENTS
    | CLIENT_MULTI_RESULTS
    | CLIENT_PS_MULTI_RESULTS
    | CLIENT_PLUGIN_AUTH
    | CLIENT_CONNECT_ATTRS
    | CLIENT_PLUGIN_AUTH_LENENC_CLIENT_DATA
    | CLIENT_DEPRECATE_EOF
) & ~_COMPRESSION

#: Flags that change the bytes after the login: one the node negotiated (within
#: PROXY_CAPS) that the database lacks refuses the login, since the relay cannot
#: translate. CLIENT_SESSION_TRACK is outside PROXY_CAPS, so it is off on both
#: sides and never refuses one
WIRE_FLAGS: Tuple[Tuple[str, int], ...] = (
    ('CLIENT_DEPRECATE_EOF', CLIENT_DEPRECATE_EOF),
    ('CLIENT_MULTI_RESULTS', CLIENT_MULTI_RESULTS),
    ('CLIENT_PS_MULTI_RESULTS', CLIENT_PS_MULTI_RESULTS),
    ('CLIENT_SESSION_TRACK', CLIENT_SESSION_TRACK),
)

#: What a node's handshake must carry: the 4.1 protocol, its scramble format and plugin names
_NODE_NEEDS: Tuple[Tuple[str, int], ...] = (
    ('CLIENT_PROTOCOL_41', CLIENT_PROTOCOL_41),
    ('CLIENT_SECURE_CONNECTION', CLIENT_SECURE_CONNECTION),
    ('CLIENT_PLUGIN_AUTH', CLIENT_PLUGIN_AUTH),
)

#: What a database's greeting must carry for the proxy's HandshakeResponse41
_SERVER_NEEDS: Tuple[Tuple[str, int], ...] = (
    ('CLIENT_PROTOCOL_41', CLIENT_PROTOCOL_41),
    ('CLIENT_SECURE_CONNECTION', CLIENT_SECURE_CONNECTION),
)

#: The version each listener greets with (D3): fixed, since the greeting
#: comes before the login names the upstream
SERVER_VERSIONS = {
    'mysql': '8.0.40-rocketride-login',
    'mariadb': '5.5.5-10.6.0-MariaDB-rocketride-login',
}

#: The collation each flavor's greeting names: each server's own default
#: (utf8mb4_0900_ai_ci, utf8mb4_general_ci). Drivers send their own
_GREETING_COLLATIONS = {'mysql': 255, 'mariadb': 45}

#: The utf8mb3 and utf8mb4 collation ids a handshake's one byte can name (as
#: MySQL 9.1 lists them; MariaDB's below 256 are among them). The lane reads
#: the login names as UTF-8 and passes the driver's collation on to the
#: database, so both hops agree only when that collation is a UTF-8 one
_UTF8_COLLATIONS = frozenset((33, 45, 46, 76, 83, *range(192, 216), *range(223, 248), 255))

#: The auth plugins
CACHING_SHA2 = 'caching_sha2_password'
NATIVE_PASSWORD = 'mysql_native_password'
_CLIENT_PLUGINS = (CACHING_SHA2, NATIVE_PASSWORD)

#: SERVER_STATUS_AUTOCOMMIT, the greeting's status (a fresh session's)
SERVER_STATUS_AUTOCOMMIT = 0x0002

#: The nonce's length, and a caching_sha2_password scramble's
SCRAMBLE_LENGTH = 20
_SHA2_SCRAMBLE_LENGTH = 32

#: The longest login packet read from either side, in bytes (connect
#: attributes are capped at 64 KiB by the servers)
MAX_LOGIN_PACKET = 128 * 1024

#: Seconds from the greeting to the node's OK, both hops included
LOGIN_TIMEOUT = LOGIN_BUDGETS['mysql']

#: The node's errors: a login refused, a handshake the lane does not speak,
#: and a login that timed out waiting for one of its engine's places ("too
#: many connections": the engine's other logins held them all)
ER_ACCESS_DENIED = (1045, '28000')
ER_HANDSHAKE_ERROR = (1043, '08S01')
ER_CON_COUNT = (1040, '08004')

#: A handshake in a character set other than UTF-8, or with login names
#: that are not UTF-8 (ER_UNKNOWN_CHARACTER_SET)
ER_UNKNOWN_CHARACTER_SET = (1115, '42000')

#: What such a node is told
UTF8_ONLY = 'The login lane speaks UTF-8 only: connect with charset utf8mb4'

#: What a connection from another machine is told, at accept
NOT_LOCAL = 'The login lane takes MySQL logins from this machine only'

#: The command byte of COM_CHANGE_USER, which closes a session on the lane
_COM_CHANGE_USER = b'\x11'

#: A well-formed SQLSTATE: five digits or capitals
_SQLSTATE = re.compile(r'[0-9A-Z]{5}')

#: The SQLSTATE for an error that carries no usable one (MySQL's own general error state)
_GENERAL_SQLSTATE = 'HY000'

#: What the node is told when the database refuses the login (D6), under the
#: database's own error number and SQLSTATE
UPSTREAM_REFUSED = "the database refused the connection's login"

#: What the node is told when the database asks for an auth plugin the lane
#: does not speak; the plugin's name goes to the server log only
UNSUPPORTED_PLUGIN = 'The database asks for an authentication method the lane does not support'

#: AuthMoreData: caching_sha2_password's fast-auth success
_FAST_AUTH_OK = b'\x01\x03'

#: AuthMoreData answers from a caching_sha2_password server
_SHA2_FAST_OK = 3
_SHA2_FULL_AUTH = 4
_SHA2_REQUEST_KEY = b'\x02'

#: The most server packets one upstream login reads before giving up
_MAX_AUTH_ROUNDS = 8

#: A packet's longest payload; a longer one continues in the next
_MAX_PAYLOAD = 0xFFFFFF

#: Bytes read per step while relaying
_CHUNK = 64 * 1024

#: Seconds to wait for a closed socket to finish closing
_CLOSE_TIMEOUT = 5.0

# =============================================================================
# THE FAST-AUTH CHECK
# =============================================================================


def scramble_check(scramble: bytes, nonce: bytes) -> Callable[[bytes], bool]:
    """
    The test of one login's scramble against an engine's stored digest, for :meth:`LoginLane.engine_by_check`.

    The driver sent ``SHA256(p) XOR SHA256(SHA256(SHA256(p)) + nonce)``; the
    stored digest is ``SHA256(token)``, its ``SHA256(p)``. So for a digest
    ``d`` the scramble XOR ``SHA256(SHA256(d) + nonce)`` is ``d`` exactly when
    the driver's password was that engine's token.

    Args:
        scramble: The 32 bytes the driver sent.
        nonce: The 20-byte nonce the proxy greeted with.

    Returns:
        ``check(digest) -> bool``, comparing in constant time.
    """

    def check(digest: bytes) -> bool:
        if len(digest) != len(scramble):
            return False
        mask = hashlib.sha256(hashlib.sha256(digest).digest() + nonce).digest()
        return hmac.compare_digest(_xor(scramble, mask), digest)

    return check


# =============================================================================
# THE TERMINATOR
# =============================================================================


class MySqlTerminator:
    """
    The ``mysql`` and ``mariadb`` listeners' connection handler, for ``ProxyCore.add_tcp_listener``.

    ``COM_CHANGE_USER`` is not supported on the lane: it closes the session,
    and never reaches the database.

    Args:
        lane: The checks, login slots and session table the terminators share.
        flavor: ``mysql`` or ``mariadb``: the greeting's version and the
            protocol the lane checks the login type against.
        login_timeout: Seconds from the greeting to the node's OK.
        pre_proof_timeout: Seconds from the greeting to the engine's proof.

    Attributes:
        lane: The lane.
        protocol: The listener's protocol (the flavor).
        server_version: The version the greeting names.
        collation: The collation id the greeting names.
        login_timeout: Seconds from the greeting to the node's OK.
        pre_proof_timeout: Seconds from the greeting to the engine's proof.
    """

    def __init__(
        self,
        lane: LoginLane,
        *,
        flavor: str = 'mysql',
        login_timeout: float = LOGIN_TIMEOUT,
        pre_proof_timeout: float = PRE_PROOF_TIMEOUT,
    ) -> None:
        """
        Build the handler; it holds no socket of its own.

        Raises:
            ValueError: A flavor other than ``mysql`` or ``mariadb``.
        """
        if flavor not in SERVER_VERSIONS:
            raise ValueError(f'A MySQL terminator flavor is mysql or mariadb, not {flavor!r}')
        self.lane = lane
        self.protocol = flavor
        self.server_version = SERVER_VERSIONS[flavor]
        self.collation = _GREETING_COLLATIONS[flavor]
        self.login_timeout = login_timeout
        self.pre_proof_timeout = pre_proof_timeout

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Serve one node connection: the login on both hops, then the relay.

        Args:
            reader: The node's stream.
            writer: The node's stream.
        """
        await _Session(self, reader, writer).run()


# =============================================================================
# ONE SESSION
# =============================================================================


class _BadHandshake(Exception):
    """
    A node handshake the lane does not speak: the node gets its error, ER_HANDSHAKE_ERROR unless named.

    Attributes:
        message: What the node is told.
        error: The error number and SQLSTATE the node gets.
    """

    def __init__(self, message: str, error: Tuple[int, str] = ER_HANDSHAKE_ERROR) -> None:
        super().__init__(message)
        self.message = message
        self.error = error


class _PacketTooLarge(Exception):
    """
    A login packet longer than :data:`MAX_LOGIN_PACKET`, from either side.

    Attributes:
        seq: The sequence id in the header that announced it.
    """

    def __init__(self, seq: int) -> None:
        super().__init__('a login packet is too large')
        self.seq = seq


class _UpstreamError(Exception):
    """
    The database answered the login with an ERR; its text is for the server log only.

    Attributes:
        errno: Its error number, or None when the packet is too short to carry one.
        sqlstate: Its SQLSTATE, or None when it has no ``#`` marker.
        text: Its message, which may name the real user.
    """

    def __init__(self, errno: Optional[int], sqlstate: Optional[str], text: str) -> None:
        super().__init__(errno)
        self.errno = errno
        self.sqlstate = sqlstate
        self.text = text

    def for_node(self) -> Tuple[int, str]:
        """
        The error number and SQLSTATE the node gets (D6).

        Returns:
            The database's number (1-65535) and its SQLSTATE when that is
            well-formed (five of ``0-9 A-Z``), else ``HY000``; 1045 /
            ``28000`` when the number is missing or 0.
        """
        if not self.errno:
            return ER_ACCESS_DENIED
        if self.sqlstate is not None and _SQLSTATE.fullmatch(self.sqlstate):
            return self.errno, self.sqlstate
        return self.errno, _GENERAL_SQLSTATE


class _UpstreamRefused(LoginRefused):
    """
    The database's own refusal: the node gets its error number and SQLSTATE, with the fixed message.

    Attributes:
        error: The error number and SQLSTATE the node gets.
    """

    def __init__(self, error: Tuple[int, str]) -> None:
        super().__init__('upstream_refused', UPSTREAM_REFUSED)
        self.error = error


@dataclass(frozen=True)
class _NodeLogin:
    """
    What a node's HandshakeResponse41 carries.

    Attributes:
        flags: Its capability flags.
        max_packet: Its largest packet.
        collation: Its character set and collation id.
        user: The login user, ``<type>/<label>``.
        auth: Its auth response. Never printed.
        database: The database it names, or ''.
        plugin: The plugin it answered for.
        attrs: Its connect attributes, as sent (the encoded key-value pairs).
    """

    flags: int
    max_packet: int
    collation: int
    user: str
    auth: bytes = field(repr=False)
    database: str
    plugin: str
    attrs: bytes


@dataclass(frozen=True)
class _ServerGreeting:
    """
    What a database's greeting carries.

    Attributes:
        version: Its version string.
        caps: Its capability flags.
        nonce: Its 20-byte nonce.
        plugin: Its default auth plugin, or ''.
    """

    version: str
    caps: int
    nonce: bytes
    plugin: str


class _Channel:
    """
    One hop's packets during the login, with its sequence ids.

    Args:
        reader: The hop's stream.
        writer: The hop's stream.
    """

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Start before the first packet: the first one sent or read is sequence 0."""
        self.reader = reader
        self.writer = writer
        self._seq = -1

    async def read(self) -> bytes:
        """
        The next packet's payload; the next one written follows its sequence id.

        Raises:
            _PacketTooLarge: A packet longer than :data:`MAX_LOGIN_PACKET`;
                the next one written follows the sequence id of its header.
            asyncio.IncompleteReadError: The stream ended.
        """
        try:
            self._seq, payload = await _read_packet(self.reader)
        except _PacketTooLarge as error:
            # the refusal answers the oversized packet, whose body stays unread
            self._seq = error.seq
            raise
        return payload

    def write(self, payload: bytes) -> None:
        """Queue a packet with the next sequence id."""
        self._seq = (self._seq + 1) & 0xFF
        self.writer.write(_frame(self._seq, payload))

    async def send(self, payload: bytes) -> None:
        """Write a packet and wait until it is sent."""
        self.write(payload)
        await self.writer.drain()


class _Session:
    """
    One node connection: its login on both hops, then the relay.

    Args:
        terminator: The listener's handler.
        reader: The node's stream.
        writer: The node's stream.
    """

    def __init__(self, terminator: MySqlTerminator, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Hold the node's streams; the upstream opens during the login."""
        self._terminator = terminator
        self._lane = terminator.lane
        self._node = _Channel(reader, writer)
        self._upstream: Optional[_Channel] = None
        self._untrack: Optional[Callable[[], None]] = None
        self._waiting_for_place = False
        peer = writer.get_extra_info('peername')
        self._peer: Optional[str] = peer[0] if peer else None

    async def run(self) -> None:
        """The login, bounded in time; on success the relay; the sockets closed and untracked at the end."""
        protocol = self._terminator.protocol
        try:
            # Step 1: this machine only, refused at accept: no greeting, no
            # pending place, nothing asked of the lane
            if not is_loopback(self._peer):
                _log.info('A %s connection from %s was refused: not from this machine', protocol, self._peer)
                await self._refuse(ER_ACCESS_DENIED, NOT_LOCAL)
                return

            # Step 2: the login, bounded in time
            try:
                with login_budget(self._terminator.login_timeout):
                    await asyncio.wait_for(self._login(), self._terminator.login_timeout)
            except LoginRefused as refusal:
                _log.info('A %s login was refused (%s): %s', protocol, refusal.code, refusal.message)
                await self._refuse(_node_error(refusal), refusal.message)
                return
            except _BadHandshake as bad:
                _log.info('A %s login was refused (bad_handshake): %s', protocol, bad.message)
                await self._refuse(bad.error, bad.message)
                return
            except asyncio.TimeoutError:
                if self._waiting_for_place:
                    # the engine's other logins held every place until this one's time ran out
                    _log.info('A %s login was refused (login_timeout, waiting for a place)', protocol)
                    await self._refuse(ER_CON_COUNT, 'Too many logins of this engine are in progress; try again')
                else:
                    _log.info('A %s login was refused (login_timeout)', protocol)
                    await self._refuse(ER_ACCESS_DENIED, 'The login did not finish in time')
                return
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                # The node went away during the login: nobody to tell
                return
            except Exception:
                # A fault of the lane's own: the node still gets an answer
                _log.exception('The %s login lane failed', protocol)
                await self._refuse(ER_ACCESS_DENIED, 'The login lane failed; the server log has the cause')
                return
            # Step 3: the relay, holding no login place
            if self._upstream is not None:
                await self._relay(self._upstream)
        finally:
            if self._untrack is not None:
                self._untrack()
            await _close(self._upstream.writer if self._upstream is not None else None, self._node.writer)

    # -------------------------------------------------------------------------
    # The login, toward the node
    # -------------------------------------------------------------------------

    async def _login(self) -> None:
        """
        Both hops' logins: the node's proof, the lane's grant, the database's login.

        Raises:
            LoginRefused: Any refusal; its message is what the node is told
                (``proof_timeout``, ``revoked`` when the engine or its control
                was cut during the login).
            _BadHandshake: The node's handshake is not one the lane speaks.
            ConnectionError: The lane cut the connection while it proved its
                engine (the oldest pending one, to make room).
        """
        terminator = self._terminator

        # Step 1: the engine's proof, holding a place among the lane's pending
        # logins and within the pre-proof timeout, so a stranger holds neither
        # for long. When the places are full the lane cuts the oldest pending
        # connection: one cut while its proof was in flight goes no further
        with self._lane.pending_login(self._node.writer):
            try:
                login, engine, since = await asyncio.wait_for(self._prove(), terminator.pre_proof_timeout)
            except asyncio.TimeoutError:
                raise LoginRefused('proof_timeout', 'The login did not prove its engine in time') from None
        if self._node.writer.is_closing():
            raise ConnectionError('the lane cut the connection before its proof was done')

        # Step 2: the rest of the login, holding one of its engine's places
        # (waiting for one when the engine has its fill of logins in
        # progress), released once the node has its OK: the relay holds none
        self._waiting_for_place = True
        async with self._lane.engine_login(engine.engine_id):
            self._waiting_for_place = False

            # the grant names the upstream: its user, host, database and TLS
            _grant, upstream = await self._lane.authorize(terminator.protocol, login.user, login.database, engine)

            # the database's login
            status = await self._upstream_login(upstream, login, since)

            # the node's login succeeds: fast-auth success, then an OK
            # carrying the database's status flags
            self._node.write(_FAST_AUTH_OK)
            self._node.write(_ok(status))
            await self._node.writer.drain()

    async def _prove(self) -> Tuple[_NodeLogin, EngineRef, int]:
        """
        The pre-proof phase: greeting, handshake response, auth switch, the engine's proof.

        Returns:
            ``(the node's handshake, its engine, the revocation epoch taken before the proof)``.

        Raises:
            LoginRefused: No password, a scramble of the wrong length, or no engine's.
            _BadHandshake: The node's handshake is not one the lane speaks.
        """
        terminator = self._terminator

        # Step 1: the greeting, with a fresh nonce
        nonce = _nonce()
        await self._node.send(_greeting(terminator.server_version, _connection_id(), nonce, terminator.collation))

        # Step 2: the handshake response; TLS and pre-4.1 handshakes are refused
        try:
            login = _parse_handshake_response(await self._node.read())
        except _PacketTooLarge:
            raise _BadHandshake('The login packet is too large') from None

        # Step 3: caching_sha2_password's fast path only: a driver that
        # answered for another plugin is switched, with the same nonce
        scramble = login.auth
        if login.plugin != CACHING_SHA2:
            await self._node.send(_auth_switch(CACHING_SHA2, nonce))
            try:
                scramble = await self._node.read()
            except _PacketTooLarge:
                raise _BadHandshake('The login packet is too large') from None
        if not scramble:
            raise LoginRefused('no_password', "The login carries no password: the engine's token is its password")
        if len(scramble) != _SHA2_SCRAMBLE_LENGTH:
            raise LoginRefused('bad_scramble', 'The login is not a caching_sha2_password scramble')

        # Step 4: the engine, proven by its stored digest; the revocation
        # epoch is taken first, so a cut from here on refuses the login
        since = self._lane.epoch()
        engine = await self._lane.engine_by_check(self._peer, scramble_check(scramble, nonce))
        return login, engine, since

    async def _refuse(self, error: Tuple[int, str], message: str) -> None:
        """
        Tell the node its login failed; a node already gone is not an error.

        Args:
            error: The error number and SQLSTATE.
            message: What the node is told.
        """
        try:
            await self._node.send(_err(error[0], error[1], message))
        except (ConnectionError, OSError):
            pass

    # -------------------------------------------------------------------------
    # The login, toward the database
    # -------------------------------------------------------------------------

    async def _upstream_login(self, upstream: Upstream, login: _NodeLogin, since: int) -> int:
        """
        Open the database's connection, register the session, and log in.

        Args:
            upstream: What the lane named.
            login: The node's handshake.
            since: The revocation epoch taken before the engine's proof.

        Returns:
            The status flags of the database's OK.

        Raises:
            LoginRefused: The lane's (``upstream_unreachable``, ``revoked``),
                or the database lacked a capability or TLS, sent data before
                TLS began, or broke off.
            _UpstreamRefused: The database sent an ERR: its number and
                SQLSTATE for the node, its text logged here.
        """
        # Step 1: connect, and register both sockets before the database's
        # login, so a revocation from here on cuts it. The database's socket
        # goes first, against the epoch the login began at: a cut since the
        # proof refuses the login (``revoked``) and aborts that socket, while
        # the node's stays open to hear why. The node's joins in the same step
        # (no await between), so no cut can fall in between
        reader, writer = await self._lane.open(upstream)
        channel = self._upstream = _Channel(reader, writer)
        untrack_upstream = self._lane.track(
            upstream.engine_id, upstream.control_id, writer, since=since, row_id=upstream.row_id
        )
        untrack_node = self._lane.track(
            upstream.engine_id, upstream.control_id, self._node.writer, row_id=upstream.row_id
        )

        def untrack() -> None:
            untrack_upstream()
            untrack_node()

        self._untrack = untrack

        # Step 2: the login; the database's own words go to the log only, with
        # the connection's password blanked should a server or gateway echo it
        where = f'{upstream.host}:{upstream.port}'
        try:
            return await self._upstream_auth(channel, upstream, login)
        except _UpstreamError as error:
            # the SQLSTATE logged is the validated one the node gets, never
            # the raw five bytes, which may carry control characters
            node_error = error.for_node()
            _log.warning(
                'The %s database at %s refused the login (%s, SQLSTATE %s): %s',
                upstream.protocol,
                where,
                error.errno,
                node_error[1],
                _scrub(error.text, upstream.password),
            )
            raise _UpstreamRefused(node_error) from None
        except _PacketTooLarge:
            raise LoginRefused('upstream_protocol', 'The database sent a login packet that is too large') from None
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as error:
            _log.warning('The %s database at %s ended the login: %s', upstream.protocol, where, type(error).__name__)
            raise LoginRefused('upstream_lost', 'The database closed the connection during the login') from None

    async def _upstream_auth(self, channel: _Channel, upstream: Upstream, login: _NodeLogin) -> int:
        """The client's half of the database's login (:func:`_client_login`), for the node's handshake."""
        return await _client_login(channel, upstream, login)

    # -------------------------------------------------------------------------
    # The relay
    # -------------------------------------------------------------------------

    async def _relay(self, upstream: _Channel) -> None:
        """
        Relay both ways until either side closes, the node sends COM_CHANGE_USER, or the lane cuts the session.

        Args:
            upstream: The database's connection, logged in.
        """
        tasks = [
            asyncio.ensure_future(self._pump_commands(self._node.reader, upstream.writer)),
            asyncio.ensure_future(_pump(upstream.reader, self._node.writer)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _pump_commands(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Copy the node's packets to the database unchanged, ending the session at a COM_CHANGE_USER.

        The node's direction is read packet by packet (3-byte length, 1-byte
        sequence id) and forwarded byte for byte. A command is a packet with
        sequence id 0 that does not continue a full one (``0xffffff`` bytes,
        whose continuations follow as 1, 2 ...), as the server reads it; its
        first payload byte names it. COM_CHANGE_USER would log in again
        through the lane's session as another user: it is logged and the
        session ends, before any of it is sent. Other packets (a split
        packet's continuations, a command's later packets) pass unread.

        Args:
            reader: The node's stream.
            writer: The database's stream.
        """
        continuing = False
        try:
            while True:
                header = await reader.readexactly(4)
                length = int.from_bytes(header[:3], 'little')
                head, remaining = header, length

                # Step 1: a command's first byte, checked before anything of it is sent
                if header[3] == 0 and not continuing and length:
                    command = await reader.readexactly(1)
                    if command == _COM_CHANGE_USER:
                        _log.warning(
                            'A %s session sent COM_CHANGE_USER, which the login lane does not allow: closed',
                            self._terminator.protocol,
                        )
                        return
                    head, remaining = header + command, length - 1

                # Step 2: the packet, unchanged; a long one streamed in chunks
                if remaining <= _CHUNK:
                    writer.write(head + await reader.readexactly(remaining))
                else:
                    writer.write(head)
                    while remaining:
                        chunk = await reader.read(min(remaining, _CHUNK))
                        if not chunk:
                            return
                        writer.write(chunk)
                        remaining -= len(chunk)
                        await writer.drain()
                await writer.drain()
                continuing = length == _MAX_PAYLOAD
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            return


# =============================================================================
# THE PACKETS THE PROXY WRITES
# =============================================================================


async def _client_login(channel: _Channel, upstream: Upstream, login: _NodeLogin) -> int:
    """
    The client's half of the database's login: greeting, TLS, response, auth exchange.

    Args:
        channel: The database's connection.
        upstream: What the lane named.
        login: The node's handshake.

    Returns:
        The status flags of the database's OK.

    Raises:
        LoginRefused: A missing capability, TLS the policy needs and the
            server lacks, a failed TLS handshake, an auth plugin the lane
            does not speak, or a packet out of place.
        _UpstreamError: The database sent an ERR.
    """
    # Step 1: the greeting, and the flags both hops will agree on
    greeting = _parse_greeting(await channel.read())
    flags = _upstream_flags(login, greeting.caps)

    # Step 2: TLS per policy: asked for when wanted and offered, refused
    # when needed and not offered
    tls = upstream.tls
    secure = False
    if tls.wants and tls.context is not None and greeting.caps & CLIENT_SSL:
        flags |= CLIENT_SSL
        await channel.send(_ssl_request(flags, login.max_packet, login.collation))

        # Nothing may be buffered across the upgrade: asyncio keeps the
        # reader's buffer, so plaintext appended to the greeting would be
        # read after it as if TLS had carried it (an injected OK). Checked
        # before, and after for bytes that arrived during the SSLRequest's
        # drain: a server sends nothing between the TLS handshake and the
        # handshake response
        _refuse_injected(channel.reader, upstream)
        try:
            await channel.writer.start_tls(tls.context, server_hostname=tls.server_hostname)
        except (ssl.SSLError, ssl.CertificateError, ConnectionError, OSError) as error:
            _log.warning(
                'TLS to the %s database at %s:%d failed: %s', upstream.protocol, upstream.host, upstream.port, error
            )
            raise LoginRefused('tls_failed', 'The TLS handshake with the database failed') from None
        _refuse_injected(channel.reader, upstream)
        secure = True
    elif tls.needs:
        # Its sslmode, or a client certificate (prefer included): never a plaintext login without the certificate
        raise LoginRefused('tls_unavailable', tls.missing_tls)

    # Step 3: the handshake response, proven for the server's plugin (a
    # plugin the lane does not speak gets a native proof, and the server
    # switches it if it must)
    password = upstream.password.encode('utf-8')
    plugin = greeting.plugin if greeting.plugin in _CLIENT_PLUGINS else NATIVE_PASSWORD
    if not flags & CLIENT_PLUGIN_AUTH:
        plugin = NATIVE_PASSWORD
    nonce = greeting.nonce
    await channel.send(
        _handshake_response(flags, login, upstream.user.encode('utf-8'), _proof(plugin, password, nonce), plugin)
    )

    # Step 4: the server's answers, until its OK or ERR
    awaiting_key = False
    for _ in range(_MAX_AUTH_ROUNDS):
        packet = await channel.read()
        kind = packet[:1]
        if kind == b'\x00':
            return _ok_status(packet)
        if kind == b'\xff':
            raise _error_of(packet)
        if kind == b'\xfe':
            # AuthSwitchRequest: a new plugin and nonce
            plugin, nonce = _parse_auth_switch(packet)
            awaiting_key = False
            await channel.send(_proof(plugin, password, nonce))
            continue
        if kind == b'\x01' and plugin == CACHING_SHA2:
            # AuthMoreData: the public key asked for, fast success, or full auth
            if awaiting_key:
                awaiting_key = False
                await channel.send(_rsa_encrypt(password, nonce, packet[1:]))
                continue
            if packet[1:2] == bytes([_SHA2_FAST_OK]):
                continue
            if packet[1:2] == bytes([_SHA2_FULL_AUTH]):
                if secure:
                    await channel.send(password + b'\0')
                else:
                    awaiting_key = True
                    await channel.send(_SHA2_REQUEST_KEY)
                continue
        raise LoginRefused('upstream_protocol', 'The database answered the login with a packet the lane does not know')
    raise LoginRefused('upstream_protocol', 'The database did not finish the login')


def _greeting(version: str, connection_id: int, nonce: bytes, collation: int) -> bytes:
    """
    The proxy's HandshakeV10.

    Args:
        version: The version string.
        connection_id: The connection id.
        nonce: The 20-byte nonce.
        collation: The collation id it names.

    Returns:
        The payload.
    """
    return b''.join(
        (
            b'\x0a',
            version.encode('ascii') + b'\0',
            struct.pack('<I', connection_id),
            nonce[:8],
            b'\0',
            struct.pack('<HBHH', PROXY_CAPS & 0xFFFF, collation, SERVER_STATUS_AUTOCOMMIT, PROXY_CAPS >> 16),
            bytes([len(nonce) + 1]),
            bytes(10),
            nonce[8:] + b'\0',
            CACHING_SHA2.encode('ascii') + b'\0',
        )
    )


def _auth_switch(plugin: str, nonce: bytes) -> bytes:
    """An AuthSwitchRequest to a plugin, carrying a nonce and its NUL."""
    return b'\xfe' + plugin.encode('ascii') + b'\0' + nonce + b'\0'


def _ok(status: int) -> bytes:
    """An OK with no rows affected, no insert id, the status flags and no warnings."""
    return b'\x00\x00\x00' + struct.pack('<HH', status, 0)


def _err(errno: int, sqlstate: str, message: str) -> bytes:
    """An ERR packet (4.1 form, with its SQLSTATE)."""
    return b'\xff' + struct.pack('<H', errno) + b'#' + sqlstate.encode('ascii') + message.encode('utf-8')


def _ssl_request(flags: int, max_packet: int, collation: int) -> bytes:
    """The SSLRequest: a handshake response's first 32 bytes, with CLIENT_SSL."""
    return struct.pack('<IIB', flags | CLIENT_SSL, max_packet, collation) + bytes(23)


def _handshake_response(flags: int, login: _NodeLogin, user: bytes, proof: bytes, plugin: str) -> bytes:
    """
    The proxy's HandshakeResponse41 to the database.

    Args:
        flags: The flags agreed (with CLIENT_SSL when TLS is on).
        login: The node's handshake: its packet size, collation, database and attributes.
        user: The database user.
        proof: The auth response for the plugin.
        plugin: The plugin the proof is for.

    Returns:
        The payload.
    """
    out = [struct.pack('<IIB', flags, login.max_packet, login.collation), bytes(23), user + b'\0']
    if flags & CLIENT_PLUGIN_AUTH_LENENC_CLIENT_DATA:
        out.append(_lenenc(len(proof)) + proof)
    else:
        out.append(bytes([len(proof)]) + proof)
    if flags & CLIENT_CONNECT_WITH_DB:
        out.append(login.database.encode('utf-8') + b'\0')
    if flags & CLIENT_PLUGIN_AUTH:
        out.append(plugin.encode('ascii') + b'\0')
    if flags & CLIENT_CONNECT_ATTRS:
        out.append(_lenenc(len(login.attrs)) + login.attrs)
    return b''.join(out)


def _proof(plugin: str, password: bytes, nonce: bytes) -> bytes:
    """
    The auth response a plugin expects first.

    Args:
        plugin: ``caching_sha2_password`` or ``mysql_native_password``.
        password: The connection's password.
        nonce: The server's nonce.

    Returns:
        The scramble (empty for an empty password).

    Raises:
        LoginRefused: ``unsupported_plugin`` for any other plugin.
    """
    if not password:
        return b''
    if plugin == CACHING_SHA2:
        stage1 = hashlib.sha256(password).digest()
        return _xor(stage1, hashlib.sha256(hashlib.sha256(stage1).digest() + nonce).digest())
    if plugin == NATIVE_PASSWORD:
        stage1 = hashlib.sha1(password).digest()
        return _xor(stage1, hashlib.sha1(nonce + hashlib.sha1(stage1).digest()).digest())
    _log.warning('The database asks for the %r authentication, which the lane does not speak', plugin)
    raise LoginRefused('unsupported_plugin', UNSUPPORTED_PLUGIN)


def _rsa_encrypt(password: bytes, nonce: bytes, pem: bytes) -> bytes:
    """
    caching_sha2_password's full authentication without TLS: the password under the server's RSA key.

    Args:
        password: The connection's password.
        nonce: The server's nonce, which the password and its NUL are XORed with.
        pem: The server's public key, as it sent it.

    Returns:
        The OAEP (SHA-1) ciphertext.

    Raises:
        LoginRefused: ``no_rsa`` without the ``cryptography`` package,
            ``bad_public_key`` for a key that is not RSA, ``rsa_failed`` when
            the password does not fit the key.
    """
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError:
        raise LoginRefused(
            'no_rsa', "The proxy cannot encrypt the password for the database without TLS; set the connection's sslmode"
        ) from None
    try:
        key = serialization.load_pem_public_key(pem)
    except ValueError:
        raise LoginRefused('bad_public_key', "The database's public key is not one") from None
    if not isinstance(key, rsa.RSAPublicKey):
        raise LoginRefused('bad_public_key', "The database's public key is not an RSA key")
    message = bytes(byte ^ nonce[index % len(nonce)] for index, byte in enumerate(password + b'\0'))
    try:
        return key.encrypt(message, padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None))
    except ValueError:
        raise LoginRefused('rsa_failed', "The password does not fit the database's public key; use TLS") from None


# =============================================================================
# THE PACKETS THE PROXY READS
# =============================================================================


def _parse_handshake_response(payload: bytes) -> _NodeLogin:
    """
    A node's HandshakeResponse41.

    Args:
        payload: The packet's payload.

    Returns:
        What it carries.

    Raises:
        _BadHandshake: An SSLRequest (TLS is not offered on loopback), a
            handshake without the 4.1 protocol, its scramble format or plugin
            names, or a malformed one; ER_UNKNOWN_CHARACTER_SET for a
            collation that is not UTF-8, or a user or database name that is
            not UTF-8.
    """
    # Step 1: the fixed part, and what the lane needs of it
    if len(payload) < 32:
        raise _BadHandshake('The handshake response is too short')
    flags, max_packet, collation = struct.unpack_from('<IIB', payload, 0)
    if flags & CLIENT_SSL and len(payload) == 32:
        raise _BadHandshake('TLS is not offered on the loopback listener')
    for name, flag in _NODE_NEEDS:
        if not flags & flag:
            raise _BadHandshake(f'The driver does not speak {name}')

    # Step 2: UTF-8 only: the names are read as UTF-8 and the collation goes
    # on to the database, which reads the names it is sent by that collation
    if collation not in _UTF8_COLLATIONS:
        raise _BadHandshake(UTF8_ONLY, ER_UNKNOWN_CHARACTER_SET)

    # Step 3: the variable part: user, auth response, database, plugin, attributes
    try:
        raw_user, pos = _nul_string(payload, 32)
        if flags & CLIENT_PLUGIN_AUTH_LENENC_CLIENT_DATA:
            length, pos = _read_lenenc(payload, pos)
        else:
            length, pos = payload[pos], pos + 1
        auth = _take(payload, pos, length)
        pos += length
        raw_database = b''
        if flags & CLIENT_CONNECT_WITH_DB and pos < len(payload):
            raw_database, pos = _nul_string(payload, pos)
        raw_plugin = b''
        if pos < len(payload):
            raw_plugin, pos = _nul_string(payload, pos, lenient=True)
        attrs = b''
        if flags & CLIENT_CONNECT_ATTRS and pos < len(payload):
            length, pos = _read_lenenc(payload, pos)
            attrs = _take(payload, pos, length)
        plugin = raw_plugin.decode('ascii')
    except (ValueError, IndexError):
        raise _BadHandshake('The handshake response is malformed') from None
    try:
        user, database = raw_user.decode('utf-8'), raw_database.decode('utf-8')
    except UnicodeDecodeError:
        raise _BadHandshake(UTF8_ONLY, ER_UNKNOWN_CHARACTER_SET) from None
    return _NodeLogin(
        flags=flags,
        max_packet=max_packet,
        collation=collation,
        user=user,
        auth=auth,
        database=database,
        plugin=plugin,
        attrs=attrs,
    )


def _parse_greeting(payload: bytes) -> _ServerGreeting:
    """
    A database's HandshakeV10.

    Args:
        payload: The packet's payload.

    Returns:
        What it carries.

    Raises:
        _UpstreamError: The server greeted with an ERR (too many connections, a blocked host ...).
        LoginRefused: ``upstream_protocol`` for anything but protocol 10.
    """
    if payload[:1] == b'\xff':
        raise _error_of(payload)
    if payload[:1] != b'\x0a':
        raise LoginRefused('upstream_protocol', 'The database does not greet with the MySQL protocol 10')
    try:
        # Step 1: version, connection id, the nonce's first part, the low flags
        raw_version, pos = _nul_string(payload, 1)
        pos += 4
        nonce = _take(payload, pos, 8)
        pos += 9
        caps = struct.unpack_from('<H', payload, pos)[0]
        pos += 2

        # Step 2: the extended part: high flags, the nonce's length and its
        # second part (NUL included), then the plugin, its NUL optional
        plugin = b''
        if pos < len(payload):
            _collation, _status, high, data_length = struct.unpack_from('<BHHB', payload, pos)
            caps |= high << 16
            pos += 6 + 10
            if caps & CLIENT_SECURE_CONNECTION:
                count = max(13, data_length - 8)
                nonce += _take(payload, pos, count)
                pos += count
            if caps & CLIENT_PLUGIN_AUTH and pos < len(payload):
                plugin, pos = _nul_string(payload, pos, lenient=True)
    except (ValueError, IndexError, struct.error):
        raise LoginRefused('upstream_protocol', "The database's greeting is malformed") from None
    if nonce.endswith(b'\0'):
        nonce = nonce[:-1]
    return _ServerGreeting(
        version=raw_version.decode('latin-1'), caps=caps, nonce=nonce, plugin=plugin.decode('ascii', 'replace')
    )


def _parse_auth_switch(packet: bytes) -> Tuple[str, bytes]:
    """
    A database's AuthSwitchRequest.

    Args:
        packet: The payload (``0xfe``, the plugin and its NUL, the plugin's data).

    Returns:
        ``(plugin, nonce)``.

    Raises:
        LoginRefused: ``unsupported_plugin`` for the pre-4.1 switch or a
            plugin the lane does not speak; ``upstream_protocol`` for a nonce
            too short.
    """
    if len(packet) == 1:
        raise LoginRefused(
            'unsupported_plugin', 'The database asks for the pre-4.1 password, which the lane does not speak'
        )
    try:
        raw_plugin, pos = _nul_string(packet, 1, lenient=True)
    except ValueError:
        raise LoginRefused('upstream_protocol', "The database's auth switch is malformed") from None
    plugin = raw_plugin.decode('ascii', 'replace')
    if plugin not in _CLIENT_PLUGINS:
        # the plugin's name is the database's own word: the server log has it,
        # the node gets the fixed message
        _log.warning('The database asks for the %r authentication, which the lane does not speak', plugin)
        raise LoginRefused('unsupported_plugin', UNSUPPORTED_PLUGIN)
    data = packet[pos:]
    if len(data) < SCRAMBLE_LENGTH:
        raise LoginRefused('upstream_protocol', "The database's auth switch carries no nonce")
    return plugin, data[:SCRAMBLE_LENGTH]


def _error_of(packet: bytes) -> _UpstreamError:
    """
    The error a database's ERR packet carries (its SQLSTATE marker optional).

    Args:
        packet: The payload, ``0xff`` first.

    Returns:
        The error: its number and SQLSTATE for the node, its text for the server log.
    """
    errno = struct.unpack_from('<H', packet, 1)[0] if len(packet) >= 3 else None
    text = packet[3:]
    sqlstate = None
    if text[:1] == b'#':
        sqlstate = text[1:6].decode('ascii', 'replace')
        text = text[6:]
    return _UpstreamError(errno, sqlstate, text.decode('utf-8', 'replace'))


def _ok_status(packet: bytes) -> int:
    """
    The status flags of a database's OK (after its affected rows and insert id).

    Args:
        packet: The payload, ``0x00`` first.

    Returns:
        The flags; autocommit alone when the OK is too short to carry them.
    """
    try:
        _, pos = _read_lenenc(packet, 1)
        _, pos = _read_lenenc(packet, pos)
        return struct.unpack_from('<H', packet, pos)[0]
    except (ValueError, IndexError, struct.error):
        return SERVER_STATUS_AUTOCOMMIT


def _upstream_flags(login: _NodeLogin, server_caps: int) -> int:
    """
    The flags the proxy sends the database: the node's, within PROXY_CAPS and the server's.

    Args:
        login: The node's handshake.
        server_caps: The server's greeting flags.

    Returns:
        The flags (CLIENT_SSL is added by the caller when TLS is on).

    Raises:
        LoginRefused: ``missing_capability`` when the server lacks the 4.1
            handshake, a wire-format flag the node negotiated, or the database
            the node named cannot be passed on.
    """
    # Only the wire-format flags the node negotiated are needed: its own
    # within PROXY_CAPS. One the proxy never offered (CLIENT_SESSION_TRACK)
    # is masked out of the database's login anyway
    negotiated = login.flags & PROXY_CAPS
    needed = list(_SERVER_NEEDS)
    needed.extend((name, flag) for name, flag in WIRE_FLAGS if negotiated & flag)
    if login.database:
        needed.append(('CLIENT_CONNECT_WITH_DB', CLIENT_CONNECT_WITH_DB))
    for name, flag in needed:
        if not server_caps & flag:
            raise LoginRefused('missing_capability', f'the database server lacks {name}')
    return login.flags & PROXY_CAPS & server_caps & ~_COMPRESSION


# =============================================================================
# FRAMING
# =============================================================================


async def _read_packet(reader: asyncio.StreamReader) -> Tuple[int, bytes]:
    """
    One logical packet: its sequence id and payload, continuations joined.

    Args:
        reader: The stream.

    Returns:
        ``(sequence id of its last part, payload)``.

    Raises:
        _PacketTooLarge: The payload passes :data:`MAX_LOGIN_PACKET`; it
            carries the sequence id of the header that announced it.
        asyncio.IncompleteReadError: The stream ended.
    """
    payload = b''
    while True:
        header = await reader.readexactly(4)
        length = int.from_bytes(header[:3], 'little')
        if len(payload) + length > MAX_LOGIN_PACKET:
            raise _PacketTooLarge(header[3])
        payload += await reader.readexactly(length)
        if length < _MAX_PAYLOAD:
            return header[3], payload


def _frame(seq: int, payload: bytes) -> bytes:
    """A packet: the payload's 3-byte length, the sequence id, the payload (login packets never fill one)."""
    return len(payload).to_bytes(3, 'little') + bytes([seq]) + payload


def _lenenc(value: int) -> bytes:
    """A length-encoded integer."""
    if value < 0xFB:
        return bytes([value])
    if value < 1 << 16:
        return b'\xfc' + value.to_bytes(2, 'little')
    if value < 1 << 24:
        return b'\xfd' + value.to_bytes(3, 'little')
    return b'\xfe' + value.to_bytes(8, 'little')


def _read_lenenc(data: bytes, pos: int) -> Tuple[int, int]:
    """
    A length-encoded integer at a position.

    Returns:
        ``(value, position after it)``.

    Raises:
        ValueError: Not an integer (``0xfb``, ``0xff``), or cut short.
    """
    first = data[pos]
    if first < 0xFB:
        return first, pos + 1
    width = {0xFC: 2, 0xFD: 3, 0xFE: 8}.get(first)
    if width is None:
        raise ValueError('not a length-encoded integer')
    return int.from_bytes(_take(data, pos + 1, width), 'little'), pos + 1 + width


def _nul_string(data: bytes, pos: int, *, lenient: bool = False) -> Tuple[bytes, int]:
    """
    A NUL-terminated string at a position.

    Args:
        data: The payload.
        pos: Where the string starts.
        lenient: Take the rest of the payload when the NUL is missing (a
            plugin name, last in its packet).

    Returns:
        ``(string, position after its NUL)``.

    Raises:
        ValueError: No NUL, unless lenient.
    """
    end = data.find(b'\0', pos)
    if end < 0:
        if not lenient:
            raise ValueError('a string without its NUL')
        return data[pos:], len(data)
    return data[pos:end], end + 1


def _take(data: bytes, pos: int, count: int) -> bytes:
    """
    Exactly ``count`` bytes at a position.

    Raises:
        ValueError: Fewer are left.
    """
    if count < 0 or pos + count > len(data):
        raise ValueError('a field runs past its packet')
    return data[pos : pos + count]


# =============================================================================
# HELPERS
# =============================================================================


def _node_error(refusal: LoginRefused) -> Tuple[int, str]:
    """
    The error number and SQLSTATE a refusal reaches the node with.

    Args:
        refusal: The refusal.

    Returns:
        The database's own for its refusal (D6); else 1045 / ``28000``.
    """
    if isinstance(refusal, _UpstreamRefused):
        return refusal.error
    # An engine whose logins already fill its places and its queue: too many connections, try again
    if refusal.code == 'busy':
        return ER_CON_COUNT
    return ER_ACCESS_DENIED


def _refuse_injected(reader: asyncio.StreamReader, upstream: Upstream) -> None:
    """
    Refuse a login whose database stream holds bytes at the STARTTLS upgrade.

    Args:
        reader: The database's stream.
        upstream: What the lane named, for the log.

    Raises:
        LoginRefused: ``tls_injected`` when any byte is buffered.
    """
    count = buffered(reader)
    if count:
        _log.warning(
            'The %s database at %s:%d sent %d bytes before TLS began; the login is refused',
            upstream.protocol,
            upstream.host,
            upstream.port,
            count,
        )
        raise LoginRefused('tls_injected', 'The database sent data before TLS began; the login is refused')


def _scrub(text: str, secret: str) -> str:
    """
    A message with a secret blanked wherever it appears: the last guard before a log line.

    Args:
        text: The message.
        secret: The secret (the connection's password); an empty one blanks nothing.

    Returns:
        The message.
    """
    return text.replace(secret, '[redacted]') if secret else text


def _xor(left: bytes, right: bytes) -> bytes:
    """Two byte strings XORed, to the shorter one's length."""
    return bytes(a ^ b for a, b in zip(left, right))


def _nonce() -> bytes:
    """
    A fresh 20-byte nonce, shaped as a MySQL server shapes its own.

    The bytes are 7-bit, never NUL and never ``$``: some drivers read the
    greeting's second nonce part as a C string.
    """
    raw = bytearray(secrets.token_bytes(SCRAMBLE_LENGTH))
    for index, byte in enumerate(raw):
        byte &= 0x7F
        if byte in (0x00, 0x24):
            byte += 1
        raw[index] = byte
    return bytes(raw)


def _connection_id() -> int:
    """
    The greeting's connection id: random, in the upper half, so a ``KILL``
    that names it is unlikely to hit a real thread of the database.
    """
    return 0x80000000 + secrets.randbelow(0x7FFFFFFF)


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """
    Copy one direction until its stream ends or fails.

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


async def _close(*writers: Optional[asyncio.StreamWriter]) -> None:
    """
    Close streams and wait, briefly, until they have closed.

    Args:
        writers: The streams; None is skipped.
    """
    held: List[asyncio.StreamWriter] = [writer for writer in writers if writer is not None]
    for writer in held:
        writer.close()
    for writer in held:
        try:
            await asyncio.wait_for(writer.wait_closed(), _CLOSE_TIMEOUT)
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass


__all__: List[str] = [
    'CACHING_SHA2',
    'LOGIN_TIMEOUT',
    'MAX_LOGIN_PACKET',
    'NATIVE_PASSWORD',
    'PROXY_CAPS',
    'SERVER_VERSIONS',
    'UNSUPPORTED_PLUGIN',
    'UPSTREAM_REFUSED',
    'WIRE_FLAGS',
    'MySqlTerminator',
    'scramble_check',
]


# =============================================================================
# A CONNECTION'S TEST (db_mysql's save-time probe, at develop)
# =============================================================================

#: The capabilities a Test's own login asks for: a 4.1 client with plugins (the session's come from its node).
_PROBE_FLAGS = (
    CLIENT_LONG_PASSWORD
    | CLIENT_LONG_FLAG
    | CLIENT_PROTOCOL_41
    | CLIENT_TRANSACTIONS
    | CLIENT_SECURE_CONNECTION
    | CLIENT_MULTI_RESULTS
    | CLIENT_PLUGIN_AUTH
    | CLIENT_PLUGIN_AUTH_LENENC_CLIENT_DATA
)

#: utf8mb4_general_ci.
_PROBE_COLLATION = 45

#: An OK's or EOF's status flag: another result of the same statement follows.
_SERVER_MORE_RESULTS_EXISTS = 0x0008


async def probe(
    lane: LoginLane,
    upstream: Upstream,
    statements: Sequence[bytes],
    *,
    tried: Optional[List[Tuple[str, Optional[str]]]] = None,
) -> List[Optional[str]]:
    """
    Log in to a database exactly as a run does, run each statement, and quit (a connection's Test).

    The lane's own steps: :meth:`LoginLane.open`, then :func:`_client_login`
    (the greeting, the TLS policy, the auth exchange) as a 4.1 client naming
    the database. Each statement is one COM_QUERY whose whole answer is read
    (:func:`_probe_answer`): it ran when every result ends, an ERR anywhere fails it.

    Args:
        lane: The login lane (its ``open``).
        upstream: Where and as whom (``LoginLane.upstream_for``).
        statements: The statements to run.
        tried: As postgres's probe takes it; a MySQL connection names one
            host, so nothing is skipped and it is left as given.

    Returns:
        Per statement, None when it ran, else the SQLSTATE it failed with;
        never the database's message.

    Raises:
        LoginRefused: The lane's own codes, ``login_refused`` with the error
            number and SQLSTATE when the database refused the login,
            ``upstream_lost`` when it broke off.
    """
    reader, writer = await lane.open(upstream)
    channel = _Channel(reader, writer)
    flags = _PROBE_FLAGS | (CLIENT_CONNECT_WITH_DB if upstream.database else 0)
    login = _NodeLogin(flags, 1 << 24, _PROBE_COLLATION, '', b'', upstream.database, CACHING_SHA2, b'')
    try:
        try:
            await _client_login(channel, upstream, login)
        except _UpstreamError as error:
            errno, sqlstate = error.for_node()[0], error.for_node()[1]
            raise LoginRefused(
                'login_refused', f'The database refused the login ({errno}, SQLSTATE {sqlstate})'
            ) from None
        states: List[Optional[str]] = []
        for statement in statements:
            # a command starts its own sequence at 0
            channel = _Channel(reader, writer)
            await channel.send(b'\x03' + statement)
            states.append(await _probe_answer(channel))
        channel = _Channel(reader, writer)
        await channel.send(b'\x01')
        return states
    except (asyncio.IncompleteReadError, ConnectionError, OSError, _PacketTooLarge):
        raise LoginRefused('upstream_lost', 'The database closed the connection during the test') from None
    finally:
        writer.close()


async def _probe_answer(channel: _Channel) -> Optional[str]:
    """
    Read one COM_QUERY's whole answer, to its last packet: None when it ran, else the SQLSTATE it failed with.

    Each result is an OK, an ERR, or a result set: its column count, the
    column definitions and an EOF, then the rows and an EOF, or an ERR in
    their place (the probe asks for no CLIENT_DEPRECATE_EOF). A result whose
    OK or closing EOF says more follow is followed by the next. Nothing is
    left unread for the next statement to take for its own answer.

    Args:
        channel: The database's channel, the statement just sent.

    Returns:
        None when every result ended; the ERR's SQLSTATE when one came.

    Raises:
        asyncio.IncompleteReadError: The database broke off before the answer ended.
    """
    while True:
        packet = await channel.read()
        if packet[:1] == b'\xff':
            return _error_of(packet).for_node()[1]
        if packet[:1] == b'\x00':
            status = _ok_status(packet)
        else:
            # A result set: the column definitions to their EOF, then the rows to theirs
            for _ in range(2):
                while True:
                    packet = await channel.read()
                    if packet[:1] == b'\xff':
                        return _error_of(packet).for_node()[1]
                    if packet[:1] == b'\xfe' and len(packet) < 9:
                        break
            status = struct.unpack_from('<H', packet, 3)[0] if len(packet) >= 5 else 0
        if not status & _SERVER_MORE_RESULTS_EXISTS:
            return None
