# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
What store_postgres's login takes from the node: its database name, trimmed as the store reads it.

The IGlobal is loaded as ``test_connection`` loads it: psycopg2 and pgvector
stood in, the shared TLS module real, nothing sent to a database.
"""

import pytest

from .test_connection import _begun


def test_the_database_name_is_trimmed_as_the_store_reads_it():
    """A name saved with spaces opens the database the connection was checked for, not one with spaces."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch, database='  sales  ')

        iglobal.client.connect()

        assert psycopg2.connect.call_args.kwargs['dbname'] == 'sales'
