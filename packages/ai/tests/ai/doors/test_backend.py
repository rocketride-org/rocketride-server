# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The TLS arguments a door adds to its PostgreSQL connection (``ai.doors.backend.pg_connect_args``)."""

import os

import pytest

from ai.credentials import trust
from ai.doors import backend

PUBLIC = '8.8.8.8'
A_ROOT = '-----BEGIN CERTIFICATE-----\nMIIBsystemRoot\n-----END CERTIFICATE-----\n'


@pytest.fixture(autouse=True)
def _roots(monkeypatch, tmp_path):
    """The hosted server on a machine whose store holds A_ROOT, with no roots file written yet."""
    monkeypatch.setattr(backend, '_HOSTED', True)
    monkeypatch.setattr(backend, '_roots_file', '')
    monkeypatch.setattr(trust, 'system_roots_pem', lambda: A_ROOT)
    monkeypatch.setattr('tempfile.tempdir', str(tmp_path))
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)


def _read(path):
    with open(path, encoding='utf-8') as written:
        return written.read()


def test_a_public_database_is_checked_against_a_file_of_the_systems_roots():
    args = backend.pg_connect_args(PUBLIC)

    # A file, never libpq's word 'system'
    assert args == {'sslmode': 'verify-full', 'sslrootcert': backend._roots_file}
    assert _read(args['sslrootcert']) == A_ROOT
    assert backend.pg_connect_args(PUBLIC) == args


def test_a_roots_file_removed_or_changed_is_not_used_again():
    first = backend.pg_connect_args(PUBLIC)['sslrootcert']
    os.remove(first)
    second = backend.pg_connect_args(PUBLIC)['sslrootcert']
    assert _read(second) == A_ROOT

    with open(second, 'a', encoding='utf-8') as changed:
        changed.write(A_ROOT.replace('system', 'another'))
    third = backend.pg_connect_args(PUBLIC)['sslrootcert']
    assert third != second and _read(third) == A_ROOT


@pytest.mark.parametrize('host', ['', '/var/run/postgresql', '127.0.0.1', '10.0.0.5'])
def test_a_private_address_connects_as_its_url_says(host):
    assert backend.pg_connect_args(host) == {}
    assert backend._roots_file == ''


def test_a_server_of_ones_own_connects_as_its_url_says(monkeypatch):
    monkeypatch.setattr(backend, '_HOSTED', False)

    assert backend.pg_connect_args(PUBLIC) == {}
