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
What the database doors' gate trusts beside its system roots, by a real TLS handshake.

The operator's CA certificates reach the gate through the one outbound setting,
RR_OUTBOUND_CA_FILE, read as every outbound client of the server reads it. The
names the gate read before (RR_EGRESS_CA_BUNDLE, and the libraries' SSL_CERT_FILE,
SSL_CERT_DIR, REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE, AWS_CA_BUNDLE and
GRPC_DEFAULT_SSL_ROOTS_FILE_PATH) add nothing.
"""

import asyncio
import datetime
import hashlib
import logging
import os
import ssl
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ai.common.utils.outbound import CA_FILE_VARIABLE
from ai.credentials.trust import OperatorBundleError, OperatorRoots, operator_roots, system_roots_pem, verified_context

#: The names the gate read before RR_OUTBOUND_CA_FILE: none of them adds to its trust now.
RETIRED = (
    'RR_EGRESS_CA_BUNDLE',
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE',
    'CURL_CA_BUNDLE',
    'AWS_CA_BUNDLE',
    'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
)


def _pki(folder: Path, label: str):
    """A private CA and a localhost certificate it signed: (the CA's PEM path, the leaf's PEM-with-key path)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f'{label} private CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_path = folder / f'{label}-ca.pem'
    leaf_path = folder / f'{label}-leaf.pem'
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    leaf_path.write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return ca_path, leaf_path


async def _handshake(client: ssl.SSLContext, leaf: Path) -> bool:
    """Whether a client context verifies a localhost server presenting ``leaf``."""
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_context.load_cert_chain(leaf)
    server_context.set_alpn_protocols(['h2', 'http/1.1'])

    async def answer(reader, writer):
        writer.close()

    server = await asyncio.start_server(answer, '127.0.0.1', 0, ssl=server_context)
    async with server:
        port = server.sockets[0].getsockname()[1]
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection('127.0.0.1', port, ssl=client, server_hostname='localhost'), 5
            )
        except ssl.SSLCertVerificationError:
            return False
        writer.close()
        return True


def _ders(context: ssl.SSLContext) -> set:
    """The CA certificates a context trusts, each by its DER bytes."""
    return {bytes(certificate) for certificate in context.get_ca_certs(binary_form=True)}


def _der(pem_path: Path) -> bytes:
    """A PEM certificate file's DER bytes."""
    return ssl.PEM_cert_to_DER_cert(pem_path.read_text())


def _verifies(client: ssl.SSLContext, leaf: Path) -> bool:
    client.set_alpn_protocols(['h2', 'http/1.1'])  # the stand-in server speaks no h2
    return asyncio.run(_handshake(client, leaf))


@pytest.fixture(scope='module')
def pki(tmp_path_factory):
    return _pki(tmp_path_factory.mktemp('trust'), 'operator')


# ==== Reading the operator's setting at the start =====================================


def test_the_gate_trusts_the_operators_outbound_ca_file(pki):
    ca, leaf = pki
    roots = operator_roots({CA_FILE_VARIABLE: str(ca)})
    assert roots.files == (str(ca),) and roots.pem.count('-----BEGIN CERTIFICATE-----') == 1
    assert _verifies(verified_context(roots), leaf)
    assert operator_roots({}) == OperatorRoots()


@pytest.mark.parametrize('name', RETIRED)
def test_a_retired_name_set_alone_changes_nothing(pki, name):
    # Each of the seven names the gate read before: its certificates now belong in RR_OUTBOUND_CA_FILE
    ca, leaf = pki
    assert operator_roots({name: str(ca)}) == OperatorRoots()
    assert not _verifies(verified_context(operator_roots({name: str(ca)})), leaf)


def test_a_file_the_setting_cannot_use_stops_the_start_in_its_own_words(pki, tmp_path):
    ca, leaf = pki
    junk = tmp_path / 'junk.pem'
    junk.write_text('not a certificate')
    keyed = tmp_path / 'keyed.pem'
    keyed.write_text(ca.read_text() + leaf.read_text())
    for path, words in (
        (tmp_path / 'nowhere.pem', 'names a file that cannot be read as PEM text'),
        (junk, 'names a file that holds no PEM certificate'),
        (keyed, 'names a file that holds a private key'),
    ):
        with pytest.raises(OperatorBundleError) as refused:
            operator_roots({CA_FILE_VARIABLE: str(path)})
        assert str(refused.value).startswith(f'{CA_FILE_VARIABLE} {words}')
        assert str(refused.value).endswith('the server does not start') and str(path) not in str(refused.value)


def test_each_certificate_is_trusted_once_however_often_the_file_holds_it(pki, tmp_path):
    ca, leaf = pki
    twice = tmp_path / 'twice.pem'
    twice.write_text(ca.read_text() + ca.read_text())
    roots = operator_roots({CA_FILE_VARIABLE: str(twice)})
    assert roots.pem.count('-----BEGIN CERTIFICATE-----') == 1
    assert _verifies(verified_context(roots), leaf)


# ==== What each relay trusts ==========================================================


def test_without_a_bundle_the_verified_context_trusts_no_private_ca(pki):
    _, leaf = pki
    assert not _verifies(verified_context(OperatorRoots()), leaf)


def test_the_operators_certificates_never_remove_a_root(pki):
    # Every root trusted without the setting is trusted with it: the operator's certificates are only added,
    # by each certificate's DER, never its subject: two CAs may share one, and a lost one would hide behind
    # the other
    ca, _ = pki
    roots = operator_roots({CA_FILE_VARIABLE: str(ca)})
    before = _ders(verified_context(OperatorRoots()))
    after = _ders(verified_context(roots))
    assert before <= after and after - before == {_der(ca)}


def _subject_hash(pem_path: Path) -> str:
    """
    OpenSSL's subject hash of a certificate (``openssl x509 -hash``): the name a ``capath`` directory files it under.

    SHA-1 of the canonical subject (each value in lower case, its spaces
    collapsed, as a UTF8String; the RDN sets without the outer SEQUENCE), its
    first four bytes read little-endian.
    """
    subject = x509.load_pem_x509_certificate(pem_path.read_bytes()).subject
    canonical = x509.Name([x509.NameAttribute(a.oid, ' '.join(str(a.value).lower().split())) for a in subject])
    der = canonical.public_bytes()
    body = der[2:] if der[1] < 0x80 else der[2 + (der[1] & 0x7F) :]
    return '%08x' % int.from_bytes(hashlib.sha1(body).digest()[:4], 'little')


def test_a_bundle_never_removes_a_system_root_held_only_in_a_capath(pki, tmp_path, monkeypatch):
    """
    A root in the system's CA directory is not listed until a handshake uses it.

    So the DER sets above cannot see one go missing. Here the system's
    ``capath`` holds a root under its subject hash alone, and a leaf it signed
    verifies by handshake, without a bundle and with the operator's.
    """
    ca, _ = pki
    system_ca, system_leaf = _pki(tmp_path, 'system')
    capath = tmp_path / 'system-capath'
    capath.mkdir()
    (capath / f'{_subject_hash(system_ca)}.0').write_bytes(system_ca.read_bytes())
    paths = ssl.get_default_verify_paths()
    monkeypatch.setattr(
        ssl, 'get_default_verify_paths', lambda: paths._replace(openssl_cafile='', openssl_capath=str(capath))
    )
    # the premise: a capath root is not listed before it is used
    assert _der(system_ca) not in _ders(verified_context(OperatorRoots()))
    roots = operator_roots({CA_FILE_VARIABLE: str(ca)})
    assert _verifies(verified_context(OperatorRoots()), system_leaf), 'no bundle'
    assert _verifies(verified_context(roots), system_leaf), 'the operator bundle beside it'


def test_the_system_contexts_verify_with_the_runtimes_default_flags(monkeypatch):
    """
    A context built from a bare SSLContext would miss the default's flags.

    Python 3.13's ssl.create_default_context sets VERIFY_X509_STRICT and
    VERIFY_X509_PARTIAL_CHAIN, which a bare context lacks. The verified
    context (the doors' and the login lane's) takes whatever flags the factory gives; a factory
    setting VERIFY_X509_STRICT here stands in for 3.13 on any version.
    """
    from ai.credentials import trust

    real = ssl.create_default_context

    def strict_factory(*args, **kwargs):
        context = real(*args, **kwargs)
        context.verify_flags |= ssl.VERIFY_X509_STRICT
        return context

    trust.default_verify_flags.cache_clear()
    monkeypatch.setattr(trust.ssl, 'create_default_context', strict_factory)
    try:
        assert verified_context(OperatorRoots()).verify_flags & ssl.VERIFY_X509_STRICT
    finally:
        trust.default_verify_flags.cache_clear()
    # and on the Python running this, exactly the default's flags
    monkeypatch.undo()
    assert verified_context(OperatorRoots()).verify_flags == ssl.create_default_context().verify_flags


def test_the_environment_never_replaces_the_system_roots(pki, monkeypatch):
    """
    SSL_CERT_FILE naming one CA leaves the gRPC relay's and the lane's system roots as they were.

    ssl.create_default_context reads OpenSSL's default paths, which
    SSL_CERT_FILE REPLACES on Linux and macOS (the public roots lost) and
    adds to on Windows; the base here reads neither, so the set is the same
    with the variable as without it on every platform. The variable's CA is
    not the operator's either: that is RR_OUTBOUND_CA_FILE alone. The Linux
    run shows the replacement this guards against.
    """
    ca, _ = pki
    for name in ('SSL_CERT_FILE', 'SSL_CERT_DIR', 'ssl_cert_file'):
        monkeypatch.delenv(name, raising=False)
    before = _ders(verified_context(OperatorRoots()))
    monkeypatch.setenv('SSL_CERT_FILE', str(ca))
    assert _ders(verified_context(OperatorRoots())) == before
    # nor is it read as the operator's: the gate's own roots are unchanged by it
    assert _ders(verified_context(operator_roots({'SSL_CERT_FILE': str(ca)}))) == before


def test_the_system_roots_as_text_are_the_systems_whatever_the_environment_names(pki, tmp_path, monkeypatch):
    """What a database door hands libpq: this machine's own store, which OpenSSL reads whole."""
    ca, _ = pki
    for name in ('SSL_CERT_FILE', 'SSL_CERT_DIR'):
        monkeypatch.delenv(name, raising=False)
    before = system_roots_pem()
    (tmp_path / 'roots.pem').write_text(before, encoding='utf-8')
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cafile=tmp_path / 'roots.pem')
    assert _ders(client)
    monkeypatch.setenv('SSL_CERT_FILE', str(ca))
    assert system_roots_pem() == before


# ==== A CA variable the doors no longer read is named at the start ===================


def _start_warnings(monkeypatch, caplog, environ):
    """The server's start with ``environ`` its only CA and proxy setting: the warnings of an unread variable."""
    from ai.common.utils.outbound import PROXY_VARIABLE
    from ai.credentials.trust import operator_roots, warn_retired_ca_variables

    for name in (*RETIRED, CA_FILE_VARIABLE, PROXY_VARIABLE):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    caplog.clear()
    # What TaskServer.read_outbound_setting does of the trust, as the server starts
    with caplog.at_level(logging.WARNING):
        warn_retired_ca_variables()
        operator_roots()
    return [record.getMessage() for record in caplog.records if 'no longer add' in record.getMessage()]


@pytest.mark.parametrize('beside_the_ca_file', [False, True], ids=['alone', 'beside-RR_OUTBOUND_CA_FILE'])
@pytest.mark.parametrize('name', RETIRED)
def test_a_ca_variable_the_doors_no_longer_read_is_named_once_at_the_start(
    pki, monkeypatch, caplog, name, beside_the_ca_file
):
    # Failing first: the doors stopped adding these variables' certificates without a word, so a private CA that
    # reached a database through one gave a normal start and then a certificate failure at connect. Named whether or
    # not RR_OUTBOUND_CA_FILE is set, since the operator may expect the old variable to add to it. SSL_CERT_FILE and
    # SSL_CERT_DIR here name the private CA, not OpenSSL's default, so they are warned of too
    ca, _ = pki
    environ = {name: str(ca)}
    if beside_the_ca_file:
        environ[CA_FILE_VARIABLE] = str(ca)
    warned = _start_warnings(monkeypatch, caplog, environ)
    assert len(warned) == 1
    assert warned[0].startswith(f'{name} is set; the database doors no longer add its certificates to their trust.')
    assert f'needs that CA in the file {CA_FILE_VARIABLE} names' in warned[0]
    # It says the variable still counts for the clients that read it, so an install whose other clients need it keeps it
    assert warned[0].endswith(f'{name} still serves the clients that read it.')
    # The variable is named, never what it points at
    assert str(ca) not in warned[0]


def test_every_such_variable_set_is_named_in_one_line(pki, monkeypatch, caplog):
    # One line per start, however many are set, in RETIRED's order
    ca, _ = pki
    environ = {'AWS_CA_BUNDLE': str(ca), 'SSL_CERT_FILE': str(ca), 'REQUESTS_CA_BUNDLE': str(ca)}
    warned = _start_warnings(monkeypatch, caplog, environ)
    assert len(warned) == 1
    listed = 'SSL_CERT_FILE, REQUESTS_CA_BUNDLE and AWS_CA_BUNDLE'
    assert warned[0].startswith(
        f'{listed} are set; the database doors no longer add their certificates to their trust.'
    )
    assert warned[0].endswith(f'{listed} still serve the clients that read them.')
    assert str(ca) not in warned[0]


@pytest.mark.parametrize(
    'name, default', [('SSL_CERT_FILE', 'openssl_cafile'), ('SSL_CERT_DIR', 'openssl_capath')], ids=['file', 'dir']
)
def test_ssl_cert_file_or_dir_naming_the_openssl_default_is_warned_of_by_nothing(monkeypatch, caplog, name, default):
    # A container's common setting: OpenSSL's own default carries no private CA
    path = getattr(ssl.get_default_verify_paths(), default)
    assert _start_warnings(monkeypatch, caplog, {name: path}) == []


def test_ssl_cert_file_linked_to_the_openssl_default_is_warned_of_by_nothing(monkeypatch, caplog, tmp_path):
    # The default is compared once links are followed, so a link to it counts as it
    link = tmp_path / 'cert.pem'
    try:
        os.symlink(ssl.get_default_verify_paths().openssl_cafile, link)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f'this platform cannot make the link: {error}')
    assert _start_warnings(monkeypatch, caplog, {'SSL_CERT_FILE': str(link)}) == []
