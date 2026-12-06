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
Tests for the doors' PostgreSQL gate's TLS to the database: every sslmode, the CA and name checks, CRLs, cancel.

The upstream is the scripted server of ``test_pg_gate`` (:class:`Script`)
with a server context made here: a test CA and a leaf it signed for the
names each test asks for. libpq's side is the real psycopg2 through the gate.
"""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import ssl
from pathlib import Path
from typing import Any, Dict, Sequence

import pytest

from ai.egress.doors import pg_gate
from ai.egress.doors.memory import DoorMemory
from ai.egress.doors.pg_gate import libpq_timeout, open_gate

from .test_pg_gate import DEFAULT_KEY, Script, raw_login

psycopg2 = pytest.importorskip('psycopg2')
x509 = pytest.importorskip('cryptography.x509')

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID  # noqa: E402

# ==== A test CA ==================================================================


def _key_usage(*, ca: bool) -> Any:
    """The key usage of a CA (signs certificates and CRLs) or of a server leaf (signs the handshake)."""
    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=ca,
        crl_sign=ca,
        encipher_only=False,
        decipher_only=False,
    )


def _pki(directory: Path, names: Sequence[str], *, revoke: bool = False) -> Dict[str, Any]:
    """
    A CA, a leaf it signed for ``names`` (DNS names or IP addresses), and the CA's CRL, written to ``directory``.

    Returns:
        ``ca`` (the CA's PEM path), ``crl`` (its CRL's), ``server`` (a server context with the leaf).
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Doors Test CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(_key_usage(ca=True), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    alternatives = []
    for name in names:
        try:
            alternatives.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alternatives.append(x509.DNSName(name))
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(alternatives), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(ca=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    crl = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(ca_name)
        .last_update(now - datetime.timedelta(hours=1))
        .next_update(now + datetime.timedelta(days=1))
    )
    if revoke:
        crl = crl.add_revoked_certificate(
            x509.RevokedCertificateBuilder().serial_number(leaf.serial_number).revocation_date(now).build()
        )
    paths = {name: directory / f'{name}.pem' for name in ('ca', 'crl', 'leaf', 'key')}
    paths['ca'].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths['crl'].write_bytes(crl.sign(ca_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    paths['leaf'].write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    paths['key'].write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(str(paths['leaf']), str(paths['key']))
    return {'ca': str(paths['ca']), 'crl': str(paths['crl']), 'server': server}


@pytest.fixture
def scripts():
    """Scripted servers, closed at the test's end."""
    made = []

    def build(*args: Any, **kwargs: Any) -> Script:
        script = Script(*args, **kwargs)
        made.append(script)
        return script

    yield build
    for script in made:
        script.close()


def _connect(script: Script, sslmode: str, extra: str = '') -> None:
    """A gate on the script and psycopg2 logging in through it, then both closed; raises as psycopg2 does."""
    gate = open_gate(script.dsn(extra, sslmode), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params()).close()
    finally:
        gate.close()


# ==== Every sslmode ==============================================================


@pytest.mark.parametrize('sslmode, tls', [('prefer', True), ('require', True), ('allow', True), ('disable', False)])
def test_each_sslmode_against_a_server_that_speaks_tls(scripts, tmp_path, sslmode, tls):
    script = scripts(tls=_pki(tmp_path, ['127.0.0.1'])['server'])
    _connect(script, sslmode)
    # allow asks for TLS first, as the login lane's policy does (libpq would try without it first): stricter
    assert script.sessions[0].tls is tls


def test_allow_meeting_a_server_without_tls_logs_in_without_it(scripts):
    plain = scripts()
    _connect(plain, 'allow')
    assert plain.sessions[0].tls is False


def test_require_meeting_a_server_without_tls_is_refused_and_prefer_goes_on_without(scripts):
    plain = scripts()
    with pytest.raises(psycopg2.OperationalError):
        _connect(plain, 'require')
    assert plain.sessions == []
    # The mutation pair: prefer takes the server's N and logs in without TLS
    _connect(plain, 'prefer')
    assert plain.sessions[0].tls is False


def test_verify_ca_checks_the_ca_and_not_the_name(scripts, tmp_path):
    pki = _pki(tmp_path, ['elsewhere.example'])
    script = scripts(tls=pki['server'])
    _connect(script, 'verify-ca', f'&sslrootcert={pki["ca"]}')
    assert script.sessions[0].tls
    # The mutation pair: another CA's root is refused
    (tmp_path / 'other').mkdir()
    other = _pki(tmp_path / 'other', ['127.0.0.1'])
    refused = scripts(tls=pki['server'])
    with pytest.raises(psycopg2.OperationalError):
        _connect(refused, 'verify-ca', f'&sslrootcert={other["ca"]}')
    assert refused.sessions == []


def test_verify_full_refuses_a_certificate_for_another_name(scripts, tmp_path):
    wrong = _pki(tmp_path, ['elsewhere.example'])
    script = scripts(tls=wrong['server'])
    with pytest.raises(psycopg2.OperationalError):
        _connect(script, 'verify-full', f'&sslrootcert={wrong["ca"]}')
    assert script.sessions == []
    # The mutation pair: the same CA's certificate for the host the DSN names
    (tmp_path / 'right').mkdir()
    right = _pki(tmp_path / 'right', ['127.0.0.1'])
    good = scripts(tls=right['server'])
    _connect(good, 'verify-full', f'&sslrootcert={right["ca"]}')
    assert good.sessions[0].tls


# ==== The hosted rule (R75; D5) ==================================================

#: A public address and a private one a DSN names (hostaddr); the gate's connection to either reaches loopback.
PUBLIC, PRIVATE = '8.8.8.8', '10.1.2.3'


@pytest.fixture
def hosted(monkeypatch):
    """The hosted server (``pg_gate.set_hosted``), its gates' connections to :data:`PUBLIC` and :data:`PRIVATE` sent to loopback."""
    real = asyncio.open_connection

    async def redirected(host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        return await real('127.0.0.1' if host in (PUBLIC, PRIVATE) else host, port, *args, **kwargs)

    monkeypatch.setattr(asyncio, 'open_connection', redirected)
    monkeypatch.setattr(pg_gate, '_HOSTED', True)


def _connect_at(script: Script, address: str, sslmode: str, extra: str = '') -> None:
    """:func:`_connect` to the host ``db.example.test`` at ``address`` (its hostaddr)."""
    dsn = (
        f'postgresql://u:{script.password}@db.example.test:{script.port}/db?hostaddr={address}&sslmode={sslmode}{extra}'
    )
    gate = open_gate(dsn, connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params()).close()
    finally:
        gate.close()


@pytest.mark.parametrize('sslmode', ['prefer', 'require'])
def test_a_hosted_server_verifies_a_public_database_whatever_the_dsns_sslmode(scripts, tmp_path, hosted, sslmode):
    # Egres on the gate's TLS: its policy came from the DSN alone, so the hosted server reached a public database
    # under prefer or require with no certificate check. The login lane's rule (TlsPolicy.mode_for) makes it
    # verify-full, and so does the gate now
    other = _pki(tmp_path, ['elsewhere.example'])
    unknown = scripts(tls=other['server'])
    # A certificate no root the server trusts signed: refused, nothing logged in
    with pytest.raises(psycopg2.OperationalError):
        _connect_at(unknown, PUBLIC, sslmode)
    assert unknown.sessions == []
    # Its CA named, the certificate another host's: refused, since verify-full checks the name
    named = scripts(tls=other['server'])
    with pytest.raises(psycopg2.OperationalError):
        _connect_at(named, PUBLIC, sslmode, f'&sslrootcert={other["ca"]}')
    assert named.sessions == []
    # The certificate for the host the DSN names, from the CA it names: logged in over TLS
    (tmp_path / 'right').mkdir()
    right = _pki(tmp_path / 'right', ['db.example.test'])
    good = scripts(tls=right['server'])
    _connect_at(good, PUBLIC, sslmode, f'&sslrootcert={right["ca"]}')
    assert good.sessions[0].tls


@pytest.mark.parametrize('address', [PRIVATE, '127.0.0.1'])
@pytest.mark.parametrize('sslmode', ['prefer', 'require'])
def test_the_mutation_pair_a_private_or_loopback_database_keeps_the_dsns_sslmode(
    scripts, tmp_path, hosted, address, sslmode
):
    # The rule is the public address's: a private or loopback one keeps the DSN's sslmode on the hosted server too
    script = scripts(tls=_pki(tmp_path, ['elsewhere.example'])['server'])
    _connect_at(script, address, sslmode)
    assert script.sessions[0].tls


def test_a_gate_opened_before_anything_said_hosted_takes_the_hosted_rule(scripts, tmp_path, hosted, monkeypatch):
    # Status: the process setting fails closed. Never said (a test seam, another start order, a doors service
    # started without the egress service): a public database is still reached over verify-full
    monkeypatch.setattr(pg_gate, '_HOSTED', None)
    unknown = scripts(tls=_pki(tmp_path, ['elsewhere.example'])['server'])
    with pytest.raises(psycopg2.OperationalError):
        _connect_at(unknown, PUBLIC, 'require')
    assert unknown.sessions == []


def test_the_mutation_pair_a_server_of_your_own_keeps_the_dsns_sslmode_for_a_public_database(
    scripts, tmp_path, hosted, monkeypatch
):
    monkeypatch.setattr(pg_gate, '_HOSTED', False)
    script = scripts(tls=_pki(tmp_path, ['elsewhere.example'])['server'])
    _connect_at(script, PUBLIC, 'require')
    assert script.sessions[0].tls


# ==== Revocation lists ===========================================================


def test_revocation_lists_check_the_whole_chain_as_libpq_does(tmp_path):
    # Review part 1, L12: libpq sets X509_V_FLAG_CRL_CHECK | X509_V_FLAG_CRL_CHECK_ALL; the gate checked the leaf only
    pki = _pki(tmp_path, ['127.0.0.1'])
    context, _ = pg_gate._tls_context('verify-ca', {'sslrootcert': pki['ca'], 'sslcrl': pki['crl']})
    assert context.verify_flags & ssl.VERIFY_CRL_CHECK_CHAIN == ssl.VERIFY_CRL_CHECK_CHAIN
    # The mutation pair: no list named, no revocation check
    context, _ = pg_gate._tls_context('verify-ca', {'sslrootcert': pki['ca']})
    assert not context.verify_flags & ssl.VERIFY_CRL_CHECK_LEAF


def test_a_login_under_a_crl_succeeds_and_a_revoked_certificate_is_refused(scripts, tmp_path):
    pki = _pki(tmp_path, ['127.0.0.1'])
    script = scripts(tls=pki['server'])
    _connect(script, 'verify-ca', f'&sslrootcert={pki["ca"]}&sslcrl={pki["crl"]}')
    assert script.sessions[0].tls
    (tmp_path / 'revoked').mkdir()
    revoked = _pki(tmp_path / 'revoked', ['127.0.0.1'], revoke=True)
    refused = scripts(tls=revoked['server'])
    with pytest.raises(psycopg2.OperationalError):
        _connect(refused, 'verify-ca', f'&sslrootcert={revoked["ca"]}&sslcrl={revoked["crl"]}')
    assert refused.sessions == []


# ==== Cancel =====================================================================


def test_a_cancel_goes_over_tls_with_the_databases_own_key(scripts, tmp_path):
    script = scripts(tls=_pki(tmp_path, ['127.0.0.1'])['server'])
    gate = open_gate(script.dsn('', 'require'), connect_timeout=5, party='org-a', memory=DoorMemory())
    try:
        # The login's socket is kept: dropped, it closes, the gate's session ends, and there is nothing to cancel
        wire, _ = raw_login(gate)
        gate.cancel()
        # The scripted server reads a CancelRequest only after its TLS handshake: the cancel went over TLS
        assert script.cancelled.wait(5)
        assert script.cancels == [DEFAULT_KEY]
    finally:
        gate.close()
