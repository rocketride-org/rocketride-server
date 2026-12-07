# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The libpq settings a PostgreSQL connection's TLS fields ask for.

Every node that logs in on a ``postgres`` connection reads those fields
through this one place, so what it answers is pinned here: the connection's
own TLS mode, the two libpq fallbacks that would otherwise be the engine's
identity, and a certificate or key written to a file because libpq reads
those from files.
"""

import os
import stat

import pytest

from ai.common.database import tls
from ai.common.database.tls import libpq_connect_args, libpq_hosts, pem_file

#: A certificate as a connection holds it: PEM text, not a path.
A_PEM = '-----BEGIN CERTIFICATE-----\nMIIBmTCCAUOgAwIBAgIUP\n-----END CERTIFICATE-----\n'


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


# =============================================================================
# What a connection's certificates become
# =============================================================================


def test_a_certificate_is_written_to_a_file_libpq_can_read():
    """A root certificate is read from a file by libpq, so the connection's PEM text becomes one."""
    args, files = _written({'sslmode': 'verify-ca', 'sslrootcert': A_PEM})
    try:
        assert args['sslrootcert'] == files[0]
        with open(files[0], encoding='utf-8') as written:
            assert written.read() == A_PEM
    finally:
        _remove(files)


def test_a_verifying_mode_with_no_root_certificate_trusts_the_system_roots_where_libpq_can(monkeypatch):
    """From libpq 16, 'system' reads the system's roots; an older libpq is left to its own default."""
    monkeypatch.setattr(tls, '_libpq_reads_system_roots', lambda: True)
    for mode in ('verify-ca', 'verify-full'):
        args, files = _written({'sslmode': mode})
        _remove(files)
        assert args['sslrootcert'] == 'system', mode

    args, files = _written({'sslmode': 'require'})
    _remove(files)
    assert 'sslrootcert' not in args

    args, files = _written({'sslmode': 'verify-full', 'sslrootcert': A_PEM})
    _remove(files)
    assert args['sslrootcert'] == files[0]

    monkeypatch.setattr(tls, '_libpq_reads_system_roots', lambda: False)
    args, files = _written({'sslmode': 'verify-full'})
    _remove(files)
    assert 'sslrootcert' not in args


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
    args, files = _written({'sslmode': 'require'})

    assert files == []
    assert 'sslrootcert' not in args and 'sslcert' not in args and 'sslkey' not in args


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


def test_an_empty_field_is_not_sent_at_all():
    """A connection that holds a field empty asks for nothing: libpq's default is not overridden with ''."""
    args, files = _written({'sslrootcert': '', 'sslpassword': '', 'options': '', 'targetSessionAttrs': ''})
    _remove(files)

    assert files == []
    for name in ('sslrootcert', 'sslpassword', 'options', 'target_session_attrs'):
        assert name not in args
