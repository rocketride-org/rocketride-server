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
The PostgreSQL protocol's client half: logging in to a customer's database.

The database doors' PostgreSQL gate (``ai.egress.doors.pg_gate``) logs in
with these pieces:

- TLS as the upstream's policy says (:func:`_negotiate_tls`): an
  ``SSLRequest``; ``S`` upgrades the stream, ``N`` is refused when the
  policy needs TLS. Any byte buffered after ``S`` and before the handshake
  (:func:`~.lane.buffered`) refuses the login: it would be read as if
  TLS had protected it.
- The ``StartupMessage`` (:func:`_startup_message`), never ``replication``.
- Authentication as a client (:func:`_authenticate`): trust, cleartext, MD5
  and SASL ``SCRAM-SHA-256`` (the server's signature is verified, and an
  ``AuthenticationOk`` before it is refused). A database asking for more
  than :data:`MAX_SCRAM_ITERATIONS` rounds is refused ``28000`` with
  nothing derived. A database's ErrorResponse is answered with the
  database's own SQLSTATE and a fixed message for it
  (:func:`login_failed_text`); its text, which names the real user, goes
  only to the server log.

Neither the password nor anything derived from it is ever logged or put in
an error.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import re
import secrets
import stringprep
import struct
import unicodedata
from typing import (
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Tuple,
)

from .lane import (
    LoginRefused,
    Upstream,
    buffered,
)

_log = logging.getLogger(__name__)

#: The version code of protocol 3.0, the only one the lane speaks
PROTOCOL_3_0 = 3 << 16

#: The codes a startup packet carries in place of a protocol version
SSL_REQUEST = 80877103
GSSENC_REQUEST = 80877104
CANCEL_REQUEST = 80877102

#: The longest message the database may send before ReadyForQuery, in bytes
MAX_LOGIN_MESSAGE = 1 << 20

#: The most the database's messages after its login and before ReadyForQuery may come to together, in
#: bytes, each counted with its 5-byte header: held back from the node until a host list's server is chosen
MAX_LOGIN_HELD = 1 << 20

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


#: The SQLSTATE the node gets when the database's refusal carries no usable one
LOGIN_FAILED_SQLSTATE = '28P01'

#: The most PBKDF2 rounds a database may ask SCRAM for: past this the login is refused, nothing derived
MAX_SCRAM_ITERATIONS = 1_000_000

#: What the node is told when the database asks for more (28000)
SCRAM_TOO_COSTLY = (
    f'the database asks for more than {MAX_SCRAM_ITERATIONS:,} SCRAM iterations, the most the login lane derives'
)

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
    'CANCEL_REQUEST',
    'CHANNEL_BINDINGS',
    'CHANNEL_BINDING_NO_HASH',
    'CHANNEL_BINDING_REQUIRED',
    'GSSENC_REQUEST',
    'LOGIN_FAILED',
    'LOGIN_FAILED_BY_SQLSTATE',
    'LOGIN_FAILED_SQLSTATE',
    'MAX_SCRAM_ITERATIONS',
    'NO_PASSWORD',
    'PROTOCOL_3_0',
    'SCRAM_SHA_256_PLUS',
    'SCRAM_TOO_COSTLY',
    'SSL_REQUEST',
    'login_failed_text',
    'session_suits',
    'tls_server_end_point',
    'try_next_host',
]
