# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
What store_postgres's login takes from the node, and what it leaves behind when it cannot be built.

The IGlobal is loaded as ``test_connection`` loads it: psycopg2 and pgvector
stood in, the shared TLS module real, nothing sent to a database.
"""

import os

import pytest

from rocketlib.testing.credentials import StandInServer

from .test_connection import FIELDS, _begun, _load_iglobal

#: A certificate as a connection holds it.
PEM = '-----BEGIN CERTIFICATE-----\nMIIBmTCCAUOgAwIBAgIUP\n-----END CERTIFICATE-----\n'


def test_the_database_name_is_trimmed_as_the_store_reads_it():
    """A name saved with spaces opens the database the connection was checked for, not one with spaces."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch, database='  sales  ')

        iglobal.client.connect()

        assert psycopg2.connect.call_args.kwargs['dbname'] == 'sales'


def test_a_start_that_fails_writing_a_certificate_leaves_none_behind():
    """A failed start never reaches endGlobal, so the root certificate already written is removed at once."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        IGlobal, _psycopg2, _register, _driver = _load_iglobal(monkeypatch)
        namespace = IGlobal._pem_file.__globals__
        real = namespace['pem_file']
        written = []

        def the_second_write_fails(pem, prefix):
            if written:
                raise OSError('no space left on device')
            written.append(real(pem, prefix=prefix))
            return written[-1]

        monkeypatch.setitem(namespace, 'pem_file', the_second_write_fails)
        iglobal = object.__new__(IGlobal)
        # ``server`` and ``config`` are properties of the engine's base class; the stand-in base has neither
        iglobal.server = StandInServer({'postgres': {**FIELDS, 'sslrootcert': PEM, 'sslcert': PEM}})
        iglobal.config = {'database': 'sales'}

        with pytest.raises(OSError):
            iglobal.beginGlobal()

        [path] = written
        assert not os.path.exists(path)
