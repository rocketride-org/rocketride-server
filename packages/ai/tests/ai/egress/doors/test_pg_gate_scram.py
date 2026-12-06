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
Tests for SCRAM-SHA-256-PLUS and channel_binding (login/postgres.py, as the doors' gate uses it; 327 §2).

The exchange is checked against RFC 7677's vector and against a vector
computed here from RFC 5802's definitions; the gate logs in to a scripted
TLS server (``test_pg_gate.Script``) that checks the binding itself. The
lane's own logins keep the gs2 header ``n,,`` (their default is unchanged).
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import hmac
import ipaddress
import ssl
from typing import Any, Tuple

import pytest

from ai.egress.doors.memory import DoorMemory
from ai.egress.doors.pg_gate import libpq_timeout, open_gate
from ai.egress.login.lane import Upstream
from ai.egress.login.postgres import (
    CHANNEL_BINDING_NO_HASH,
    CHANNEL_BINDING_REQUIRED,
    SCRAM_SHA_256,
    SCRAM_SHA_256_PLUS,
    _Fail,
    _Scram,
    tls_server_end_point,
)

from .test_pg_gate import Script

psycopg2 = pytest.importorskip('psycopg2')
x509 = pytest.importorskip('cryptography.x509')

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

UPSTREAM = Upstream(protocol='postgres', host='door host 1', port=5432, addresses=(), user='user', password='pencil')


async def _pbkdf2(password: bytes, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac('sha256', password, salt, iterations)


# ==== The exchange's vectors =====================================================


def test_scram_sha_256_matches_rfc_7677():
    scram = _Scram('pencil')
    # RFC 7677 §3 names its user and nonce; PostgreSQL's own messages leave the user empty
    scram._nonce = 'rOprNGfwEbeRWgbNEkqO'
    scram._first_bare = 'n=user,r=rOprNGfwEbeRWgbNEkqO'
    assert scram.initial_response().endswith(b'n,,n=user,r=rOprNGfwEbeRWgbNEkqO')
    assert scram.initial_response().startswith(SCRAM_SHA_256.encode() + b'\x00')
    server_first = b'r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096'
    final = asyncio.run(scram.final_response(server_first, _pbkdf2))
    assert final == (
        b'c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ='
    )
    scram.verify(b'v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=', UPSTREAM)
    assert scram.verified and not scram.bound


def _expected(password: str, gs2: bytes, binding: bytes, first_bare: str, server_first: str) -> Tuple[bytes, bytes]:
    """The client-final-message and the server signature, from RFC 5802's definitions alone."""
    attributes = dict(part.split('=', 1) for part in server_first.split(','))
    salted = hashlib.pbkdf2_hmac('sha256', password.encode(), base64.b64decode(attributes['s']), int(attributes['i']))
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    without = f'c={base64.b64encode(gs2 + binding).decode()},r={attributes["r"]}'
    auth = f'{first_bare},{server_first},{without}'.encode()
    signature = hmac.new(hashlib.sha256(client_key).digest(), auth, hashlib.sha256).digest()
    proof = base64.b64encode(bytes(a ^ b for a, b in zip(client_key, signature))).decode()
    server = hmac.new(hmac.new(salted, b'Server Key', hashlib.sha256).digest(), auth, hashlib.sha256).digest()
    return f'{without},p={proof}'.encode(), base64.b64encode(server)


def test_scram_sha_256_plus_binds_the_certificate_hash_into_the_proof():
    binding = hashlib.sha256(b'a server certificate').digest()
    scram = _Scram('pencil', binding=binding)
    scram._nonce = 'clientnonce'
    scram._first_bare = 'n=,r=clientnonce'
    initial = scram.initial_response()
    assert initial.startswith(SCRAM_SHA_256_PLUS.encode() + b'\x00')
    assert initial.endswith(b'p=tls-server-end-point,,n=,r=clientnonce')
    server_first = f'r=clientnonceSERVER,s={base64.b64encode(b"salt-of-it").decode()},i=4096'
    final = asyncio.run(scram.final_response(server_first.encode(), _pbkdf2))
    expected, server = _expected('pencil', b'p=tls-server-end-point,,', binding, scram._first_bare, server_first)
    assert final == expected
    scram.verify(b'v=' + server, UPSTREAM)
    assert scram.verified and scram.bound


def test_without_binding_the_header_is_n_or_y_and_the_c_attribute_says_which():
    for supported, header in ((False, b'n,,'), (True, b'y,,')):
        scram = _Scram('pencil', supported=supported)
        assert scram.initial_response().split(b'\x00', 1)[0] == SCRAM_SHA_256.encode()
        first = scram.initial_response()[len(SCRAM_SHA_256) + 1 + 4 :]
        assert first.startswith(header)
        server_first = f'r={scram._nonce}X,s={base64.b64encode(b"s").decode()},i=4096'
        final = asyncio.run(scram.final_response(server_first.encode(), _pbkdf2))
        assert final.startswith(b'c=' + base64.b64encode(header) + b',')


# ==== tls-server-end-point =======================================================


def _certificate(kind: str) -> Tuple[Any, Any]:
    """A self-signed certificate for 127.0.0.1 signed as ``kind`` says, and its key."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.datetime.now(datetime.timezone.utc)
    if kind == 'ed25519':
        key: Any = ed25519.Ed25519PrivateKey.generate()
    elif kind.startswith('ec'):
        key = ec.generate_private_key(ec.SECP256R1())
    else:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName('localhost'), x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),
            critical=False,
        )
    )
    if kind == 'ed25519':
        certificate = builder.sign(key, None)
    elif kind == 'rsa-pss-sha384':
        pss = padding.PSS(mgf=padding.MGF1(hashes.SHA384()), salt_length=padding.PSS.DIGEST_LENGTH)
        certificate = builder.sign(key, hashes.SHA384(), rsa_padding=pss)
    elif kind == 'rsa-sha1':
        # The cryptography this runs on may refuse to SIGN with SHA-1 ("not supported for signatures"), though it
        # reads such a certificate: one is signed with SHA-256 and its two signature-algorithm OIDs (the same
        # length) named sha1WithRSAEncryption instead. The binding reads the algorithm, never checks the signature
        signed = builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)
        assert signed.count(_SHA256_WITH_RSA) == 2
        certificate = x509.load_der_x509_certificate(signed.replace(_SHA256_WITH_RSA, _SHA1_WITH_RSA))
        assert isinstance(certificate.signature_hash_algorithm, hashes.SHA1)
    else:
        algorithm = {
            'rsa-sha256': hashes.SHA256(),
            'rsa-sha512': hashes.SHA512(),
            'ec-sha384': hashes.SHA384(),
        }[kind]
        certificate = builder.sign(key, algorithm)
    return certificate, key


#: The DER of the OIDs sha256WithRSAEncryption (1.2.840.113549.1.1.11) and sha1WithRSAEncryption (...1.1.5).
_SHA256_WITH_RSA = bytes.fromhex('06092a864886f70d01010b')
_SHA1_WITH_RSA = bytes.fromhex('06092a864886f70d010105')


@pytest.mark.parametrize(
    'kind, digest',
    [
        ('rsa-sha256', 'sha256'),
        ('rsa-sha512', 'sha512'),
        ('ec-sha384', 'sha384'),
        ('rsa-pss-sha384', 'sha384'),
        # RFC 5929 §4.1: MD5 and SHA-1 signatures bind with SHA-256
        ('rsa-sha1', 'sha256'),
    ],
)
def test_the_binding_is_the_certificate_hashed_with_its_signatures_hash(kind, digest):
    certificate, _ = _certificate(kind)
    der = certificate.public_bytes(serialization.Encoding.DER)
    assert tls_server_end_point(der) == hashlib.new(digest, der).digest()


def test_a_certificate_whose_signature_names_no_hash_is_refused_as_libpq_refuses_it():
    certificate, _ = _certificate('ed25519')
    with pytest.raises(_Fail) as info:
        tls_server_end_point(certificate.public_bytes(serialization.Encoding.DER))
    assert info.value.message == CHANNEL_BINDING_NO_HASH
    with pytest.raises(_Fail):
        tls_server_end_point(b'not a certificate')


# ==== The gate against a scripted TLS server =====================================


@pytest.fixture
def tls_server(tmp_path):
    """A server context with an RSA-SHA256 certificate, and the binding a PLUS client must send for it."""
    certificate, key = _certificate('rsa-sha256')
    cert_path, key_path = tmp_path / 'server.crt', tmp_path / 'server.key'
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    der = certificate.public_bytes(serialization.Encoding.DER)
    return context, hashlib.sha256(der).digest()


def _login(script: Script, extra: str):
    """A gate on the script with the DSN's extra parameters, and psycopg2 logging in through it."""
    gate = open_gate(script.dsn(extra, 'require'), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        conn.close()
    finally:
        gate.close()


def test_channel_binding_require_logs_in_with_plus_when_the_server_offers_it(tls_server):
    context, binding = tls_server
    script = Script(auth='scram', tls=context, mechanisms=(SCRAM_SHA_256_PLUS, SCRAM_SHA_256), binding=binding)
    try:
        _login(script, '&channel_binding=require')
        [session] = script.sessions
        assert session.mechanism == SCRAM_SHA_256_PLUS and session.gs2 == 'p=tls-server-end-point,,'
        assert session.bound
    finally:
        script.close()


def test_channel_binding_require_is_refused_when_the_server_offers_no_plus(tls_server):
    # The mutation pair of the above: no PLUS on offer, so the login is refused with nothing sent
    context, binding = tls_server
    script = Script(auth='scram', tls=context, mechanisms=(SCRAM_SHA_256,), binding=binding)
    try:
        with pytest.raises(psycopg2.OperationalError) as info:
            _login(script, '&channel_binding=require')
        assert CHANNEL_BINDING_REQUIRED in str(info.value)
        assert script.sessions[0].mechanism == ''
    finally:
        script.close()


def test_channel_binding_require_never_sends_a_password_for_cleartext(tls_server):
    context, _ = tls_server
    script = Script(auth='cleartext', tls=context)
    try:
        with pytest.raises(psycopg2.OperationalError) as info:
            _login(script, '&channel_binding=require')
        assert CHANNEL_BINDING_REQUIRED in str(info.value)
        assert script.sessions[0].password is None
    finally:
        script.close()


def test_channel_binding_prefer_binds_when_offered_and_says_y_when_not(tls_server):
    context, binding = tls_server
    offered = Script(auth='scram', tls=context, mechanisms=(SCRAM_SHA_256_PLUS, SCRAM_SHA_256), binding=binding)
    plain = Script(auth='scram', tls=context, mechanisms=(SCRAM_SHA_256,), binding=binding)
    try:
        _login(offered, '')
        assert offered.sessions[0].bound
        _login(plain, '&channel_binding=prefer')
        assert plain.sessions[0].gs2 == 'y,,' and not plain.sessions[0].bound
    finally:
        offered.close()
        plain.close()


def test_channel_binding_disable_never_binds(tls_server):
    context, binding = tls_server
    script = Script(auth='scram', tls=context, mechanisms=(SCRAM_SHA_256_PLUS, SCRAM_SHA_256), binding=binding)
    try:
        _login(script, '&channel_binding=disable')
        assert script.sessions[0].mechanism == SCRAM_SHA_256 and script.sessions[0].gs2 == 'n,,'
    finally:
        script.close()


def test_a_wrong_binding_is_refused_by_the_server(tls_server):
    # The server checks the binding against its own certificate: one that does not match ends the login
    context, binding = tls_server
    script = Script(
        auth='scram', tls=context, mechanisms=(SCRAM_SHA_256_PLUS,), binding=hashlib.sha256(b'another').digest()
    )
    try:
        with pytest.raises(psycopg2.OperationalError):
            _login(script, '&channel_binding=require')
        assert not script.sessions[0].bound
    finally:
        script.close()


# ==== require_auth ===============================================================


@pytest.mark.parametrize(
    'auth, require, allowed',
    [
        ('md5', 'scram-sha-256', False),
        # Review part 1, L1: a positive list without none refused every login at its AuthenticationOk, as if
        # no method had been answered
        ('md5', 'md5', True),
        ('cleartext', 'password', True),
        ('cleartext', 'password,md5', True),
        ('scram', 'scram-sha-256', True),
        ('md5', '!md5', False),
        ('cleartext', '!md5', True),
        ('cleartext', '!none', True),
        ('trust', 'scram-sha-256', False),
        ('trust', 'password', False),
        ('trust', 'none', True),
    ],
)
def test_require_auth_refuses_a_method_outside_its_list_before_answering_it(auth, require, allowed):
    script = Script(auth=auth)
    try:
        gate = open_gate(script.dsn(f'&require_auth={require}'), connect_timeout=5, party='org-a', memory=DoorMemory())
        try:
            if allowed:
                psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params()).close()
            else:
                with pytest.raises(psycopg2.OperationalError) as info:
                    psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
                assert 'require_auth' in str(info.value)
                # Refused before anything was answered: no password left
                assert script.sessions[0].password is None
        finally:
            gate.close()
    finally:
        script.close()
