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
The operator's CA bundle (R365): what both relays trust beside their usual roots, by a real TLS handshake.

Before the conversion, an operator behind a private CA set one variable on the
engine and every node's library trusted it: requests' REQUESTS_CA_BUNDLE,
httpx's SSL_CERT_FILE, botocore's AWS_CA_BUNDLE, grpcio's
GRPC_DEFAULT_SSL_ROOTS_FILE_PATH. Both relays now read RR_EGRESS_CA_BUNDLE and
every one of those names, and add them beside their own roots.
"""

import asyncio
import datetime
import hashlib
import logging
import os
import re
import ssl
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ai.egress.trust import (
    LEGACY_BUNDLES,
    OPERATOR_BUNDLE,
    OperatorBundleError,
    OperatorRoots,
    grpc_context,
    http_context,
    operator_roots,
    verified_context,
)

#: The names an operator may have set, as documented (trust's module text), pinned here on their own and not
#: read from the loader's constants: a name dropped from the loader fails the cases below, never leaves them
#: with it (CodeRabbit #3741 round 2, 4808983897)
DOCUMENTED_LEGACY = (
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE',
    'CURL_CA_BUNDLE',
    'AWS_CA_BUNDLE',
    'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
)
EVERY_NAME = ('RR_EGRESS_CA_BUNDLE', *DOCUMENTED_LEGACY)


def test_the_loader_reads_every_documented_name():
    assert OPERATOR_BUNDLE == 'RR_EGRESS_CA_BUNDLE'
    assert set(DOCUMENTED_LEGACY) <= set(LEGACY_BUNDLES)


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


# ==== Reading the bundles at the start ================================================


def test_the_operators_bundle_that_does_not_load_stops_the_start_naming_it(tmp_path):
    missing = tmp_path / 'nowhere.pem'
    # the path as a literal (a Windows path's backslashes are no regex)
    with pytest.raises(
        OperatorBundleError, match=re.escape(f'RR_EGRESS_CA_BUNDLE names {missing}, which does not exist')
    ):
        operator_roots({OPERATOR_BUNDLE: str(missing)})
    junk = tmp_path / 'junk.pem'
    junk.write_text('not a certificate')
    with pytest.raises(OperatorBundleError, match='holds no certificate the proxy can load'):
        operator_roots({OPERATOR_BUNDLE: str(junk)})


@pytest.mark.parametrize('name', DOCUMENTED_LEGACY)
def test_a_stale_legacy_bundle_is_a_loud_error_and_the_service_starts_without_it(tmp_path, caplog, name):
    # a stale AWS_CA_BUNDLE on a deployment that never used S3 did nothing before: it must not stop the engine
    missing = tmp_path / 'stale.pem'
    with caplog.at_level(logging.ERROR, logger='ai.egress.trust'):
        roots = operator_roots({name: str(missing)})
    assert roots == OperatorRoots()
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert name in record.getMessage() and str(missing) in record.getMessage()


def test_every_name_set_is_read_once_and_a_directory_is_a_directory(pki, tmp_path):
    ca, _ = pki
    folder = tmp_path / 'certs'
    folder.mkdir()
    (folder / 'corp.pem').write_bytes(ca.read_bytes())
    roots = operator_roots({OPERATOR_BUNDLE: str(ca), 'AWS_CA_BUNDLE': str(ca), 'SSL_CERT_DIR': str(folder)})
    assert roots == OperatorRoots((str(ca),), (str(folder),))
    assert operator_roots({}) == OperatorRoots()


def test_ssl_cert_dir_lists_directories_as_openssl_reads_it_and_each_is_trusted(pki, tmp_path, caplog):
    ca, leaf = pki
    public, company = tmp_path / 'public-cas', tmp_path / 'company-cas'
    public.mkdir()
    company.mkdir()
    (company / 'corp.pem').write_bytes(ca.read_bytes())
    (tmp_path / 'other').mkdir()
    other_ca, other_leaf = _pki(tmp_path / 'other', 'other')
    (public / 'other.pem').write_bytes(other_ca.read_bytes())
    missing = tmp_path / 'gone'
    value = os.pathsep.join([str(public), str(company), str(missing)])
    with caplog.at_level(logging.ERROR, logger='ai.egress.trust'):
        roots = operator_roots({'SSL_CERT_DIR': value})
    # each directory on its own: both CAs trusted, the missing one alone left out, named
    # (a leaf from each directory: CodeRabbit #3741 round 3, 4812701719)
    assert roots.directories == (str(public), str(company))
    assert _verifies(verified_context(roots), leaf), 'the company directory'
    assert _verifies(verified_context(roots), other_leaf), 'the public directory'
    assert any(str(missing) in record.getMessage() for record in caplog.records)
    # any other name is one path, never split
    assert operator_roots({'SSL_CERT_FILE': value}) == OperatorRoots()


def test_a_bundle_rotated_or_removed_after_the_start_changes_nothing(pki, tmp_path):
    """Review item 9: read once at the start; a context built after the file is gone still trusts its CA, no error."""
    ca, leaf = pki
    copy = tmp_path / 'rotated.pem'
    copy.write_bytes(ca.read_bytes())
    folder = tmp_path / 'dir'
    folder.mkdir()
    (folder / 'a.pem').write_bytes(ca.read_bytes())
    for roots in (operator_roots({OPERATOR_BUNDLE: str(copy)}), operator_roots({OPERATOR_BUNDLE: str(folder)})):
        copy.unlink(missing_ok=True)
        (folder / 'a.pem').unlink(missing_ok=True)
        assert _verifies(http_context(roots), leaf), 'HTTP relay'
        assert _verifies(grpc_context(roots), leaf), 'gRPC relay'
        assert _verifies(verified_context(roots), leaf), 'login lane'


def test_the_bundle_checked_at_the_start_is_the_bundle_trusted(pki, monkeypatch):
    """
    CodeRabbit #3741 round 2 (4808979207): the bundle was checked on one read and trusted from a second.

    A file replaced between the two (by one holding no certificate) passed the
    check and left the roots empty. One read now: the text checked is the text kept.
    """
    from ai.egress import trust

    ca, leaf = pki
    real = trust._certificates
    reads = []

    def replaced_after_the_first_read(path):
        reads.append(path)
        return real(path) if len(reads) == 1 else ''

    monkeypatch.setattr(trust, '_certificates', replaced_after_the_first_read)
    roots = operator_roots({OPERATOR_BUNDLE: str(ca)})
    assert reads == [str(ca)]
    assert roots.pem.count('-----BEGIN CERTIFICATE-----') == 1
    assert _verifies(verified_context(roots), leaf)


def test_each_certificate_is_loaded_once_however_many_names_hold_it(pki, tmp_path):
    """Egres's note on item 9: a hashed directory holds each certificate twice (its name, its hash); every context loads them."""
    ca, leaf = pki
    folder = tmp_path / 'hashed'
    folder.mkdir()
    (folder / 'corp.pem').write_bytes(ca.read_bytes())
    (folder / 'abcd1234.0').write_bytes(ca.read_bytes())
    roots = operator_roots({OPERATOR_BUNDLE: str(ca), 'SSL_CERT_DIR': str(folder)})
    assert roots.pem.count('-----BEGIN CERTIFICATE-----') == 1
    assert _verifies(verified_context(roots), leaf)


def test_a_directory_with_no_certificate_is_refused_as_a_file_is(tmp_path, caplog):
    """Review item 9: a directory is checked for a usable certificate under the same fatal-or-loud rule."""
    empty = tmp_path / 'empty'
    empty.mkdir()
    (empty / 'README').write_text('no certificate here')
    with pytest.raises(OperatorBundleError, match='holds no certificate the proxy can load'):
        operator_roots({OPERATOR_BUNDLE: str(empty)})
    with caplog.at_level(logging.ERROR, logger='ai.egress.trust'):
        assert operator_roots({'SSL_CERT_DIR': str(empty)}) == OperatorRoots()
    assert any('SSL_CERT_DIR' in record.getMessage() for record in caplog.records)


# ==== What each relay trusts ==========================================================


@pytest.mark.parametrize('name', EVERY_NAME)
def test_each_name_is_trusted_by_both_relays_beside_their_roots(pki, name):
    ca, leaf = pki
    roots = operator_roots({name: str(ca)})
    assert _verifies(http_context(roots), leaf), 'HTTP relay'
    assert _verifies(grpc_context(roots), leaf), 'gRPC relay'
    assert _verifies(verified_context(roots), leaf), 'login lane'


def test_without_a_bundle_neither_relay_trusts_a_private_ca(pki):
    _, leaf = pki
    assert not _verifies(http_context(OperatorRoots()), leaf)
    assert not _verifies(grpc_context(OperatorRoots()), leaf)
    assert not _verifies(verified_context(OperatorRoots()), leaf)


@pytest.mark.parametrize('name', EVERY_NAME)
def test_a_bundle_never_removes_a_root(pki, tmp_path, name):
    # Every root trusted without the variable is trusted with it: the bundle is only added
    # by each certificate's DER, never its subject: two CAs may share one, and a lost one would hide behind
    # the other (CodeRabbit #3741 round 2, 4808983905)
    ca, _ = pki
    roots = operator_roots({name: str(ca)})
    for build in (http_context, grpc_context, verified_context):
        before = _ders(build(OperatorRoots()))
        after = _ders(build(roots))
        assert before <= after and after - before == {_der(ca)}, build.__name__
    # ... and a server another CA signed, trusted through a connection's own CA, still verifies beside it
    other_ca, other_leaf = _pki(tmp_path, 'connection')
    assert _verifies(http_context(roots, ca_pem=other_ca.read_text()), other_leaf)
    assert _verifies(grpc_context(roots, ca_pem=other_ca.read_text()), other_leaf)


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
    CodeRabbit #3741 round 3 (4812701723): a root in the system's CA directory is not listed until a handshake uses it.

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
    roots = operator_roots({OPERATOR_BUNDLE: str(ca)})
    for build in (grpc_context, verified_context):
        assert _verifies(build(OperatorRoots()), system_leaf), f'{build.__name__}, no bundle'
        assert _verifies(build(roots), system_leaf), f'{build.__name__}, the operator bundle beside it'


def test_the_system_contexts_verify_with_the_runtimes_default_flags(monkeypatch):
    """
    CodeRabbit #3741 round 3 (4812701647): the base context was a bare SSLContext, without the default's flags.

    Python 3.13's ssl.create_default_context sets VERIFY_X509_STRICT and
    VERIFY_X509_PARTIAL_CHAIN, which the gRPC relay's and the login lane's
    contexts lost. They now take whatever flags the factory gives; a factory
    setting VERIFY_X509_STRICT here stands in for 3.13 on any version.
    """
    from ai.egress import trust

    real = ssl.create_default_context

    def strict_factory(*args, **kwargs):
        context = real(*args, **kwargs)
        context.verify_flags |= ssl.VERIFY_X509_STRICT
        return context

    trust.default_verify_flags.cache_clear()
    monkeypatch.setattr(trust.ssl, 'create_default_context', strict_factory)
    try:
        for build in (grpc_context, verified_context):
            assert build(OperatorRoots()).verify_flags & ssl.VERIFY_X509_STRICT, build.__name__
    finally:
        trust.default_verify_flags.cache_clear()
    # and on the Python running this, exactly the default's flags
    monkeypatch.undo()
    assert verified_context(OperatorRoots()).verify_flags == ssl.create_default_context().verify_flags


def test_the_environment_never_replaces_the_system_roots(pki, monkeypatch):
    """
    SSL_CERT_FILE naming one CA leaves the gRPC relay's and the lane's system roots as they were (review item 4).

    ssl.create_default_context reads OpenSSL's default paths, which
    SSL_CERT_FILE REPLACES on Linux and macOS (the public roots lost) and
    adds to on Windows; the base here reads neither, so the set is the same
    with the variable as without it on every platform, and the variable's
    CA comes in as the operator's bundle, beside it. The Linux run shows the
    replacement this guards against.
    """
    ca, _ = pki
    for name in ('SSL_CERT_FILE', 'SSL_CERT_DIR', 'ssl_cert_file'):
        monkeypatch.delenv(name, raising=False)
    before = _ders(verified_context(OperatorRoots()))
    monkeypatch.setenv('SSL_CERT_FILE', str(ca))
    assert _ders(verified_context(OperatorRoots())) == before
    # read as the operator's bundle (R365's legacy name), it is added beside them, and it alone
    added = _ders(verified_context(operator_roots({'SSL_CERT_FILE': str(ca)})))
    assert before < added and added - before == {_der(ca)}


def test_a_connection_with_the_check_off_trusts_nothing_and_checks_nothing(pki):
    _, leaf = pki
    context = http_context(OperatorRoots(), verify=False)
    assert context.verify_mode == ssl.CERT_NONE and _verifies(context, leaf)
