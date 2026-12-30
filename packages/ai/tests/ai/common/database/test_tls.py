# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The libpq settings a PostgreSQL connection's TLS fields ask for.

Every node that logs in on a ``postgres`` connection reads those fields
through this one place, so what it answers is pinned here: the connection's
own TLS mode, a certificate or key written to a file because libpq reads
those from files, and the rule the rest of it follows -- the engine's
environment supplies nothing to a caller's connection, so every keyword
libpq would otherwise take from a ``PG*`` variable, or from the engine user's
own ``~/.postgresql`` files, is passed.
"""

import importlib.util
import os
import stat
import tempfile
from pathlib import Path

import pytest

from ai.common.database import tls
from ai.common.utils import outbound
from ai.common.database.tls import libpq_connect_args, libpq_hosts, pem_file

# The shared TLS helper module sits among the ai.common.utils tests: loaded by its path, as test_outbound.py does
_TLS_HELPER = Path(__file__).parent.parent / 'utils' / 'tls_test_server.py'
_spec = importlib.util.spec_from_file_location('database_tls_test_server', _TLS_HELPER)
tls_test_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tls_test_server)

#: A certificate as a connection holds it: PEM text, not a path.
A_PEM = '-----BEGIN CERTIFICATE-----\nMIIBmTCCAUOgAwIBAgIUP\n-----END CERTIFICATE-----\n'


#: A second certificate, as the server's outbound CA (RR_OUTBOUND_CA_FILE) carries one.
OPERATOR_PEM = '-----BEGIN CERTIFICATE-----\nMIIBoperatorCA\n-----END CERTIFICATE-----\n'


@pytest.fixture(autouse=True)
def _no_server_ca(monkeypatch):
    """No outbound CA on the server unless a test sets one (with ``_server_ca``)."""
    monkeypatch.setattr(outbound, '_current', None)


def _server_ca(monkeypatch):
    """The server names OPERATOR_PEM as its outbound CA, for this test."""
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=OPERATOR_PEM))


def _usual():
    """The usual roots (certifi's), as libpq's root file opens with them."""
    import certifi

    with open(certifi.where(), encoding='ascii') as roots:
        return roots.read().strip()


def _written(fields):
    """The arguments for ``fields``, and the files written for them."""
    files = []

    def write(pem):
        path = pem_file(pem, prefix='rr-test-')
        files.append(path)
        return path

    return libpq_connect_args(fields, write), files


def _remove(files):
    for path in files:
        try:
            os.remove(path)
        except OSError:
            pass


# =============================================================================
# What every login carries
# =============================================================================


def test_a_connection_naming_no_tls_mode_keeps_libpqs_prefer():
    """The connection decides; with nothing said, libpq's own default stands."""
    args, files = _written({})
    _remove(files)

    assert args['sslmode'] == 'prefer'


def test_the_connections_own_tls_mode_is_what_is_sent():
    args, files = _written({'sslmode': 'verify-full'})
    _remove(files)

    assert args['sslmode'] == 'verify-full'


def test_libpq_reads_no_password_file_and_no_kerberos_from_the_engines_environment():
    """A login gives libpq everything; left to itself it would fall back to the engine's own identity."""
    args, files = _written({'sslmode': 'require'})
    _remove(files)

    assert args['passfile'] == os.devnull
    assert args['gssencmode'] == 'disable'


def test_the_engines_environment_and_home_directory_supply_nothing(monkeypatch, tmp_path):
    """Every PG* variable set, and the engine user's own ~/.postgresql files in place: the login names none of them."""
    home = tmp_path / 'engine-home'
    (home / '.postgresql').mkdir(parents=True)
    for name in ('postgresql.crt', 'postgresql.key', 'root.crt', 'root.crl'):
        (home / '.postgresql' / name).write_text(A_PEM, encoding='utf-8')
    for variable in ('HOME', 'USERPROFILE'):
        monkeypatch.setenv(variable, str(home))
    outside = {
        'PGSSLROOTCERT': str(home / '.postgresql' / 'root.crt'),
        'PGSSLCERT': str(home / '.postgresql' / 'postgresql.crt'),
        'PGSSLKEY': str(home / '.postgresql' / 'postgresql.key'),
        'PGSSLCRL': str(home / '.postgresql' / 'root.crl'),
        'PGOPTIONS': '-c search_path=from_outside_the_node',
        'PGPASSFILE': str(home / '.pgpass'),
        'PGSSLMODE': 'disable',
    }
    for variable, value in outside.items():
        monkeypatch.setenv(variable, value)

    args, files = _written({'sslmode': 'require'})
    _remove(files)

    # Each keyword is passed, so libpq reads neither the variable nor the file in that home directory
    assert args['sslrootcert'] == tls.NO_FILE
    assert args['sslcert'] == tls.NO_FILE
    assert args['sslkey'] == tls.NO_FILE
    assert args['sslcrl'] == tls.NO_FILE
    assert args['options'] == ''
    assert args['passfile'] == os.devnull
    assert args['sslmode'] == 'require'
    assert str(home) not in repr(args)


def test_a_connection_with_no_client_certificate_says_so_outright_where_libpq_takes_that(monkeypatch):
    """From libpq 16 the login says to send none; an older one is left with the file that is never there."""
    monkeypatch.setattr(tls, '_libpq_takes_sslcertmode', lambda: True)
    args, files = _written({'sslmode': 'require'})
    _remove(files)
    assert args['sslcertmode'] == 'disable'

    monkeypatch.setattr(tls, '_libpq_takes_sslcertmode', lambda: False)
    args, files = _written({'sslmode': 'require'})
    _remove(files)
    assert 'sslcertmode' not in args
    assert args['sslcert'] == tls.NO_FILE


def test_a_connection_that_holds_a_client_certificate_sends_it():
    """``sslcertmode`` is not set where the connection has a certificate: it is there to be sent."""
    args, files = _written({'sslmode': 'require', 'sslcert': A_PEM, 'sslkey': A_PEM})
    _remove(files)

    assert args['sslcert'] == files[0]
    assert 'sslcertmode' not in args


def test_the_file_that_is_never_there_is_not_a_world_writable_place():
    """Anything on the host could put a certificate in the temporary directory; this name is the engine's own."""
    assert os.path.basename(tls.NO_FILE) == tls._NO_FILE_NAME
    assert not os.path.exists(tls.NO_FILE)
    assert os.path.dirname(tls.NO_FILE) != tempfile.gettempdir()


# =============================================================================
# What a connection's certificates become
# =============================================================================


def test_a_certificate_is_written_to_a_file_libpq_can_read():
    """A root certificate is read from a file by libpq, so the connection's PEM text becomes one."""
    args, files = _written({'sslmode': 'verify-ca', 'sslrootcert': A_PEM})
    try:
        assert args['sslrootcert'] == files[0]
        # libpq trusts the file INSTEAD of other roots: a connection naming one stays pinned, no public root
        with open(files[0], encoding='utf-8') as written:
            assert written.read() == A_PEM
    finally:
        _remove(files)


@pytest.mark.parametrize('mode', ['require', 'verify-ca', 'verify-full'])
def test_a_pinned_connection_trusts_its_own_root_and_the_servers_outbound_ca_and_no_public_root(monkeypatch, mode):
    _server_ca(monkeypatch)
    args, files = _written({'sslmode': mode, 'sslrootcert': A_PEM})
    try:
        with open(args['sslrootcert'], encoding='utf-8') as written:
            assert written.read() == OPERATOR_PEM.strip() + '\n' + A_PEM
    finally:
        _remove(files)


@pytest.mark.parametrize('mode', ['verify-ca', 'verify-full'])
def test_the_servers_outbound_ca_alone_is_trusted_by_a_verifying_mode(monkeypatch, mode):
    # A database behind the server's CA is verified with no root certificate on its connection (and
    # verify-ca, which libpq refuses without a file, now has one)
    _server_ca(monkeypatch)
    args, files = _written({'sslmode': mode})
    try:
        assert args['sslrootcert'] == files[0]
        with open(files[0], encoding='utf-8') as written:
            assert written.read() == _usual() + '\n' + OPERATOR_PEM
    finally:
        _remove(files)


@pytest.mark.parametrize('mode', ['disable', 'allow', 'prefer', 'require'])
def test_the_servers_outbound_ca_never_makes_a_mode_that_checks_nothing_check(monkeypatch, mode):
    # libpq reads a root file under require as a request to check the certificate: a server CA must not
    # turn a require connection to a self-signed database into one that refuses it
    _server_ca(monkeypatch)
    args, files = _written({'sslmode': mode})
    _remove(files)
    assert files == [] and args['sslrootcert'] == tls.NO_FILE


def test_verify_full_with_no_root_certificate_is_given_the_systems_roots_as_a_file(monkeypatch):
    """The file holds the machine's store and nothing else; no other mode is given it."""
    monkeypatch.setattr(outbound, '_system_roots_pem', lambda: A_PEM)
    args, files = _written({'sslmode': 'verify-full'})
    try:
        assert files == [args['sslrootcert']]
        with open(files[0], encoding='utf-8') as written:
            assert written.read() == A_PEM
    finally:
        _remove(files)

    # A verify-ca connection with no root certificate is told by libpq to name one
    for mode in ('verify-ca', 'require', 'prefer'):
        args, files = _written({'sslmode': mode})
        _remove(files)
        assert files == [] and args['sslrootcert'] == tls.NO_FILE

    # A machine whose store cannot be read: libpq refuses the connection, naming the file that is not there
    monkeypatch.setattr(outbound, '_system_roots_pem', lambda: '')
    args, files = _written({'sslmode': 'verify-full'})
    _remove(files)
    assert files == [] and args['sslrootcert'] == tls.NO_FILE


@pytest.mark.parametrize('trusted', [True, False])
def test_libpq_checks_a_server_against_the_systems_roots(monkeypatch, tmp_path, trusted):
    """
    The driver's own handshake: a server whose root the machine trusts is accepted, another is refused.

    ``sslrootcert=system`` would refuse both (see ``tls._root_certificates``).
    """
    import psycopg2

    for name in ('server', 'other'):
        (tmp_path / name).mkdir()
    cert, key = tls_test_server.make_cert(tmp_path / 'server', 'The server')
    other, _ = tls_test_server.make_cert(tmp_path / 'other', 'Another root')
    with open(cert if trusted else other, encoding='ascii') as root:
        store = root.read()
    monkeypatch.setattr(outbound, '_system_roots_pem', lambda: store)

    args, files = _written({'sslmode': 'verify-full'})
    try:
        with tls_test_server.PostgresTlsServer(cert, key) as server:
            with pytest.raises(psycopg2.OperationalError) as refusal:
                psycopg2.connect(host='127.0.0.1', port=server.port, user='u', dbname='d', connect_timeout=30, **args)
    finally:
        _remove(files)
    # The stand-in speaks no more than TLS, so the login fails either way: the handshake is what tells the two apart
    assert server.handshakes == [trusted]
    assert ('certificate verify failed' in str(refusal.value)) is not trusted


@pytest.mark.skipif(os.name != 'posix', reason='Windows has no POSIX group or other bits: a file carries an ACL')
def test_a_certificate_file_is_the_engine_users_alone():
    """Nothing else on the host reads a connection's key: mkstemp creates the file for this user alone."""
    args, files = _written({'sslcert': A_PEM, 'sslkey': A_PEM})
    try:
        for path in files:
            assert (
                stat.S_IMODE(os.stat(path).st_mode) & (stat.S_IRGRP | stat.S_IROTH | stat.S_IWGRP | stat.S_IWOTH) == 0
            )
    finally:
        _remove(files)
    assert args['sslcert'] != args['sslkey']


def test_a_certificate_and_its_key_each_go_to_their_own_file():
    """Two fields, two files: libpq is given a path for each, whatever the host's permission model."""
    args, files = _written({'sslcert': A_PEM, 'sslkey': A_PEM})
    _remove(files)

    assert args['sslcert'] != args['sslkey']
    assert len(set(files)) == 2


def test_a_connection_with_no_certificates_writes_no_files():
    """Nothing is written, and each keyword names the file that is never there rather than being left out."""
    args, files = _written({'sslmode': 'require'})

    assert files == []
    assert args['sslrootcert'] == args['sslcert'] == args['sslkey'] == tls.NO_FILE


def test_the_session_fields_are_passed_as_libpq_names_them():
    """An encrypted key's password, libpq options and the session attributes the connection asks for."""
    args, files = _written(
        {'sslpassword': 'the-key-password', 'options': '-c statement_timeout=5s', 'targetSessionAttrs': 'read-write'}
    )
    _remove(files)

    assert args['sslpassword'] == 'the-key-password'
    assert args['options'] == '-c statement_timeout=5s'
    assert args['target_session_attrs'] == 'read-write'


# =============================================================================
# Where a connection's hosts go
# =============================================================================


def test_one_host_takes_the_connections_port():
    assert libpq_hosts('db.example.com', 5432) == {'host': 'db.example.com', 'port': '5432'}


def test_a_host_carrying_its_own_port_keeps_it():
    """A port is read only from libpq's own keyword: a host written with one would be looked up whole."""
    assert libpq_hosts('db2.example.com:5433', 5432) == {'host': 'db2.example.com', 'port': '5433'}


def test_a_list_of_hosts_becomes_two_lists_of_the_same_length():
    """They are tried in order, each paired with the port at the same position."""
    assert libpq_hosts('db1.example.com,db2.example.com:5433,db3.example.com', 5432) == {
        'host': 'db1.example.com,db2.example.com,db3.example.com',
        'port': '5432,5433,5432',
    }


def test_a_bracketed_ipv6_address_keeps_its_own_colons():
    """The brackets are what tell a port from the address's own colons; libpq takes the address without them."""
    assert libpq_hosts('[2001:db8::1]:5433,[::1]', 5432) == {'host': '2001:db8::1,::1', 'port': '5433,5432'}


def test_spaces_and_empty_entries_in_the_list_are_dropped():
    assert libpq_hosts(' db1.example.com , , db2.example.com ', 5432) == {
        'host': 'db1.example.com,db2.example.com',
        'port': '5432,5432',
    }


def test_an_empty_field_is_the_same_as_none_of_it():
    """A connection holding a field empty asks for nothing, and nothing is what libpq is left to read."""
    args, files = _written({'sslrootcert': '', 'sslpassword': '', 'options': '', 'targetSessionAttrs': ''})
    _remove(files)

    assert files == []
    # libpq refuses an empty value for these two, so they are left out rather than pinned
    for name in ('sslpassword', 'target_session_attrs'):
        assert name not in args
    assert args['sslrootcert'] == tls.NO_FILE
    assert args['options'] == ''
