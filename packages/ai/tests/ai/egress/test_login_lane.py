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

"""Unit tests for ai.egress.login.lane: the login's checks, the upstream it names, TLS and open sessions."""

from __future__ import annotations

import asyncio
import dataclasses
import ipaddress
import ssl
from types import SimpleNamespace

import pytest

from ai.egress.login.lane import ClientCert, LoginRefused, TlsPolicy, Upstream, host_order


# ==== The login =======================================================================


@pytest.mark.parametrize(
    'options, problem',
    [
        ('', None),
        ('-c search_path=app', None),
        ('-csearch_path=app,public', None),
        ('--statement_timeout=30s', None),
        (r'-c app.label=a\ b -c work_mem=64MB', None),
        # The database polices these, as with PGOPTIONS before
        ('-c role=reporter -c session_authorization=bob', None),
        # Not StartupMessage parameters once inside options: a GUC name, a custom one
        ('-c _pq_.x=1', None),
        ('-c', 'options ends with -c and no setting'),
        ('-c search_path', 'options holds a setting that is not name=value, its name letters, digits, _ and .'),
        ('-c 1st=a', 'options holds a setting that is not name=value, its name letters, digits, _ and .'),
        ('-c search-path=a', 'options holds a setting that is not name=value, its name letters, digits, _ and .'),
        ('-B 1024', 'options holds an item that is not -c name=value or --name=value'),
        ('search_path=app', 'options holds an item that is not -c name=value or --name=value'),
        ('-c a=b\t-c c=d', 'options holds a control character'),
        ('-c a=b\x7f', 'options holds a control character'),
        ('-c x=' + 'é' * 520, 'options is over 1024 bytes'),
        (7, 'options is text'),
    ],
)
def test_options_problem_takes_settings_only(options, problem):
    from ai.egress.login.lane import options_problem

    assert options_problem(options) == problem


# ==== TLS =============================================================================

PUBLIC = (ipaddress.ip_address('8.8.8.8'),)
PRIVATE = (ipaddress.ip_address('10.0.0.7'),)


@pytest.mark.parametrize(
    'addresses, sslmode, hosted, mode',
    [
        (PUBLIC, 'disable', True, 'verify-full'),  # hosted: a public host is verify-full, whatever it says
        (PUBLIC, None, True, 'verify-full'),
        (PRIVATE, 'disable', True, 'disable'),  # hosted: a private host takes the connection's sslmode
        (PRIVATE, None, True, 'prefer'),
        (PUBLIC, 'require', False, 'require'),  # OSS: the connection's sslmode for any host (D5)
        (PUBLIC, None, False, 'prefer'),
        (PRIVATE, 'verify-ca', False, 'verify-ca'),
    ],
)
def test_the_tls_policy_follows_hosted_public_and_the_connections_sslmode(addresses, sslmode, hosted, mode):
    policy = TlsPolicy.for_upstream('db.example.com', addresses, sslmode, hosted)
    assert policy.mode == mode


def test_each_mode_checks_what_its_name_says():
    full = TlsPolicy.for_upstream('db.example.com', PRIVATE, 'verify-full', False)
    assert full.context.check_hostname and full.context.verify_mode == ssl.CERT_REQUIRED
    assert full.server_hostname == 'db.example.com' and full.wants and full.needs

    ca = TlsPolicy.for_upstream('db.example.com', PRIVATE, 'verify-ca', False)
    assert not ca.context.check_hostname and ca.context.verify_mode == ssl.CERT_REQUIRED and ca.needs

    for mode in ('require', 'prefer', 'allow'):
        loose = TlsPolicy.for_upstream('db.example.com', PRIVATE, mode, False)
        assert loose.context.verify_mode == ssl.CERT_NONE and loose.wants
        assert loose.needs is (mode == 'require')

    off = TlsPolicy.for_upstream('db.example.com', PRIVATE, 'disable', False)
    assert off.context is None and not off.wants and not off.needs and off.server_hostname is None


# ==== Review fixes: revocation mid-login, login slots, NUL, root certificates =========


def _root(name):
    """A self-signed CA certificate named ``name``, as PEM text."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


def _trusts(policy, name):
    """Whether a policy's context holds the CA named ``name`` among the ones it was given."""
    return any(
        dict(part[0] for part in ca['subject']).get('commonName') == name for ca in policy.context.get_ca_certs()
    )


def test_a_connections_root_certificate_is_trusted_by_its_own_context_only():
    """Beside the system roots, for verify-ca and verify-full; never in another connection's context."""
    root = _root('Provider Root CA')
    mine = TlsPolicy.for_upstream('db.provider.example', PUBLIC, 'verify-full', True, root)
    theirs = TlsPolicy.for_upstream('db.other.example', PUBLIC, 'verify-full', True, None)
    assert mine.mode == theirs.mode == 'verify-full'
    assert _trusts(mine, 'Provider Root CA') and not _trusts(theirs, 'Provider Root CA')
    assert mine.context is not theirs.context and mine.context.check_hostname

    ca = TlsPolicy.for_upstream('10.0.0.7', PRIVATE, 'verify-ca', False, root)
    assert _trusts(ca, 'Provider Root CA')
    # require with a root certificate checks the CA, as libpq reads it; prefer still checks nothing
    required = TlsPolicy.for_upstream('10.0.0.7', PRIVATE, 'require', False, root)
    assert required.mode == 'verify-ca' and _trusts(required, 'Provider Root CA')
    loose = TlsPolicy.for_upstream('10.0.0.7', PRIVATE, 'prefer', False, root)
    assert loose.context.verify_mode == ssl.CERT_NONE

    # A login with no root certificate of its own shares its mode's one context, which holds no custom root
    again = TlsPolicy.for_upstream('db.other.example', PUBLIC, 'verify-full', True, None)
    assert again.context is theirs.context and not _trusts(again, 'Provider Root CA')


def test_two_snapshots_of_one_bundle_path_holding_different_cas_never_share_a_context(tmp_path):
    """The shared context is the snapshot's: a bundle read again holding another CA is trusted as it now reads."""
    from ai.egress.trust import OperatorRoots

    path = str(tmp_path / 'corp.pem')
    before = OperatorRoots(files=(path,), pem=_root('Old Corp CA'))
    after = OperatorRoots(files=(path,), pem=_root('New Corp CA'))
    # The premise: the two compare equal, since the snapshot's certificates are no part of that
    assert before == after

    old = TlsPolicy.for_upstream('db.corp.example', PUBLIC, 'verify-full', True, None, None, before)
    new = TlsPolicy.for_upstream('db.corp.example', PUBLIC, 'verify-full', True, None, None, after)
    assert new.context is not old.context
    assert _trusts(new, 'New Corp CA') and not _trusts(new, 'Old Corp CA')
    assert _trusts(old, 'Old Corp CA') and not _trusts(old, 'New Corp CA')

    # Logins on one snapshot still share its one context
    again = TlsPolicy.for_upstream('db.corp.example', PUBLIC, 'verify-full', True, None, None, after)
    assert again.context is new.context


@pytest.mark.parametrize(
    'rootcert, problem',
    [
        ('not pem', 'not the PEM text'),
        ('café', 'not the PEM text'),
        ('x' * (64 * 1024 + 1), 'over 64 KB'),
        (None, None),
    ],
    ids=['not pem', 'not ascii', 'too large', 'none'],
)
def test_a_root_certificate_that_would_not_load_is_a_refusal(rootcert, problem):
    from ai.egress.login.lane import rootcert_problem

    if rootcert is None:
        assert rootcert_problem(_root('Fine CA')) is None
        return
    assert problem in rootcert_problem(rootcert)
    with pytest.raises(LoginRefused) as info:
        TlsPolicy.for_upstream('db.example.com', PUBLIC, 'verify-full', True, rootcert)
    assert info.value.code == 'bad_sslrootcert'


async def test_buffered_counts_what_a_stream_has_read_and_not_handed_out():
    from ai.egress.login.lane import buffered

    reader = asyncio.StreamReader()
    assert buffered(reader) == 0
    reader.feed_data(b'\x07\x00\x00\x02\x00\x00\x00')
    assert buffered(reader) == 7
    await reader.readexactly(4)
    assert buffered(reader) == 3


# ==== A client certificate (R121 store_postgres item 6: libpq's sslcert, sslkey, sslpassword) ====


def _client_pair(password: str = ''):
    """A self-signed client certificate and its key, as PEM text; the key encrypted with ``password`` when given."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'app')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    encryption = serialization.BestAvailableEncryption(password.encode()) if password else serialization.NoEncryption()
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption).decode()
    return cert.public_bytes(serialization.Encoding.PEM).decode(), key_pem


@pytest.fixture
def cert_dirs(monkeypatch):
    """Every directory the lane makes for a client certificate, and what each file held when it was loaded."""
    from ai.egress.login import lane as lane_module

    made, seen = [], []
    real_mkdtemp = lane_module.tempfile.mkdtemp

    def mkdtemp(*args, **kwargs):
        made.append(real_mkdtemp(*args, **kwargs))
        return made[-1]

    real_load = ssl.SSLContext.load_cert_chain

    def load(context, certfile, keyfile=None, password=None):
        import os
        import stat

        for path in (certfile, keyfile):
            mode = stat.S_IMODE(os.stat(path).st_mode)
            with open(path, 'rb') as held:
                seen.append((path, mode, held.read()))
        return real_load(context, certfile, keyfile, password)

    monkeypatch.setattr(lane_module.tempfile, 'mkdtemp', mkdtemp)
    monkeypatch.setattr(ssl.SSLContext, 'load_cert_chain', load)
    return SimpleNamespace(made=made, seen=seen)


def _own_context():
    """A context of its own, built as the save-time check builds the one it loads a client certificate into."""
    from ai.egress.login import lane as lane_module
    from ai.egress.trust import OperatorRoots

    return lane_module._build_context('verify-full', OperatorRoots())


def _refused(problem, cert, key):
    """Whether a client certificate's problem is a sentence naming its fields, never what they hold."""
    return (
        isinstance(problem, str)
        and 'sslcert' in problem
        and 'sslkey' in problem
        and 'PRIVATE KEY' not in problem
        and key not in problem
        and cert not in problem
    )


def test_a_client_certificate_is_loaded_into_the_context_it_is_given_and_its_files_removed(cert_dirs):
    import os

    from ai.egress.login.lane import load_client_cert

    cert, key = _client_pair()
    assert load_client_cert(_own_context(), ClientCert(cert, key)) is None

    # Written exactly as given, owner-only where the platform has modes, then removed with its directory
    ((cert_path, _, cert_held), (key_path, key_mode, key_held)) = cert_dirs.seen
    assert (cert_held, key_held) == (cert.encode(), key.encode())
    if os.name == 'posix':
        assert key_mode == 0o600
    (directory,) = cert_dirs.made
    assert not os.path.exists(directory) and os.path.dirname(key_path) == directory


def test_an_encrypted_key_stays_encrypted_on_disk_and_loads_with_its_password(cert_dirs):
    import os

    from ai.egress.login.lane import load_client_cert

    cert, key = _client_pair(password='pass word')
    assert load_client_cert(_own_context(), ClientCert(cert, key, 'pass word')) is None
    # The file held the encrypted key as given, never a decrypted copy
    (_, (_, _, key_held)) = cert_dirs.seen
    assert key_held == key.encode() and b'ENCRYPTED' in key_held
    assert not any(os.path.exists(directory) for directory in cert_dirs.made)


@pytest.mark.parametrize('password', ['', 'wrong'], ids=['no password', 'wrong password'])
def test_an_encrypted_key_without_its_password_is_refused_and_its_files_are_removed(cert_dirs, password):
    import os

    from ai.egress.login.lane import client_cert_problem

    cert, key = _client_pair(password='right')
    problem = client_cert_problem(cert, key, password)
    # Never a console prompt (the password goes in as a callable), never the key's text
    assert _refused(problem, cert, key) and 'needs its sslpassword' in problem
    assert cert_dirs.made and not any(os.path.exists(directory) for directory in cert_dirs.made)


@pytest.mark.parametrize('fails', ['directory', 'key file'])
def test_temporary_storage_that_refuses_the_certificate_files_is_a_refusal_and_removes_what_was_written(
    cert_dirs, monkeypatch, fails
):
    import os

    from ai.egress.login import lane as lane_module

    if fails == 'directory':

        def mkdtemp(*args, **kwargs):
            raise OSError(28, 'No space left on device')

        monkeypatch.setattr(lane_module.tempfile, 'mkdtemp', mkdtemp)
    else:
        real_open = os.open

        def refusing_open(path, *args, **kwargs):
            # The certificate is written; the key's file is refused
            if str(path).endswith('client.key'):
                raise OSError(28, 'No space left on device')
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(lane_module.os, 'open', refusing_open)

    cert, key = _client_pair()
    problem = lane_module.client_cert_problem(cert, key)
    # A refusal naming the fields, never an OSError out of the check, never the key's text
    assert _refused(problem, cert, key) and 'temporary storage' in problem
    # The certificate's file, written before the key's was refused, is gone with its directory
    assert not any(os.path.exists(directory) for directory in cert_dirs.made)
    assert len(cert_dirs.made) == (0 if fails == 'directory' else 1)


def test_a_client_key_over_32_kb_or_a_chain_over_64_kb_is_refused_before_any_file_is_written(monkeypatch):
    """The key is a secret field, and the whole secret must fit every keyring (the hosted one keeps 49,120 bytes)."""
    from ai.egress.login import lane as lane_module

    def no_files(*args, **kwargs):
        raise AssertionError('no directory is made for a refused certificate')

    monkeypatch.setattr(lane_module.tempfile, 'mkdtemp', no_files)
    context = ssl.create_default_context()
    cert, key = _client_pair()
    big_key = lane_module.ClientCert(cert, key + 'x' * (32 * 1024))
    big_chain = lane_module.ClientCert(cert + 'x' * (64 * 1024), key)
    assert lane_module.load_client_cert(context, big_key) == 'sslkey is over 32 KB'
    assert lane_module.load_client_cert(context, big_chain) == 'sslcert is over 64 KB'


# ==== A host list (R121 store_postgres item 10: libpq's host list and target_session_attrs) ====


@pytest.mark.parametrize(
    'attrs, expected',
    [
        ('any', [('any', 'db1'), ('any', 'db2'), ('any', 'db3')]),
        ('read-write', [('read-write', 'db1'), ('read-write', 'db2'), ('read-write', 'db3')]),
        (
            'prefer-standby',
            [
                ('standby', 'db1'),
                ('standby', 'db2'),
                ('standby', 'db3'),
                ('any', 'db1'),
                ('any', 'db2'),
                ('any', 'db3'),
            ],
        ),
    ],
)
def test_host_order_walks_the_hosts_as_written_once_per_pass(attrs, expected):
    def host(name):
        return Upstream('postgres', name, 5432, (), 'u', 'p')

    first = dataclasses.replace(host('db1'), target_session_attrs=attrs, alternates=(host('db2'), host('db3')))
    assert [(wanted, upstream.host) for wanted, upstream in host_order(first)] == expected
    # One host is one try per pass
    assert [upstream.host for _, upstream in host_order(host('db1'))] == ['db1']


# ==== E11: the client certificate's files: removed one by one, written once per login, off the loop ====


def test_a_certificate_file_that_will_not_go_never_keeps_the_key_on_disk(tmp_path, monkeypatch, caplog):
    import logging

    from ai.egress.login import lane as lane_module

    directory = tmp_path / 'rr-login-cert-test'
    directory.mkdir()
    crt, key = directory / 'client.crt', directory / 'client.key'
    crt.write_text('CERT TEXT')
    key.write_text('PRIVATE KEY TEXT')
    real_remove = lane_module.os.remove

    def remove(path):
        if str(path).endswith('client.crt'):
            raise PermissionError('in use')
        real_remove(path)

    monkeypatch.setattr(lane_module.os, 'remove', remove)
    caplog.set_level(logging.ERROR, logger='ai.egress.login.lane')
    lane_module._remove_cert_directory(str(directory), [str(crt), str(key)])

    # The key went although the certificate would not; the directory, not empty, stays and is logged
    assert not key.exists() and crt.exists()
    logged = [record.getMessage() for record in caplog.records]
    assert any(str(crt) in line for line in logged)
    assert any('client certificate directory' in line and str(directory) in line for line in logged)
    assert not any('PRIVATE KEY' in line or 'CERT TEXT' in line for line in logged)
