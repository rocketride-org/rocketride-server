# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_postgres logs in to the caller's own PostgreSQL, holding no address, user or password.

``beginGlobal`` is served the caller's ``postgres`` connection and opens ONE
session with it, on the database the node names. Every store that caller
opens works on that session and holds its one lock, so a search's
``SET LOCAL`` and its query never overlap another store's statement.
``endGlobal`` closes the session.

The node's IGlobal is loaded with the store base, psycopg2 and pgvector stood
in, so these run without the engine and without a database: what is checked
is which values reach the login, not what PostgreSQL answers.
"""

import importlib.util
import sys
import types

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from rocketlib.testing.credentials import CredentialRefused

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_postgres'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_postgres_under_test'

#: A connection as the server serves it, by short field names.
FIELDS = {
    'host': 'db.example',
    'port': 5432,
    'user': 'vectors',
    'password': 'the-password',
    'sslmode': 'verify-full',
}


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_postgres/services.json does not parse'
    return service


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the caller's connection and builds one client."""

    CREDENTIAL_TYPE = ''
    began = ended = 0

    def beginGlobal(self):
        self.began += 1
        self.client = self._build_client(self.server.credentials(self.CREDENTIAL_TYPE))

    def endGlobal(self):
        self.ended += 1
        client, self.client = self.client, None
        if client is not None:
            client.close()


def _load_iglobal(monkeypatch):
    """
    Load the node's IGlobal with the store base, psycopg2 and pgvector stood in.

    Returns:
        ``(IGlobal, psycopg2, register_vector, driver)``: the class and the recorders.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    psycopg2 = types.ModuleType('psycopg2')
    psycopg2.connect = MagicMock(name='connect')
    pgvector = types.ModuleType('pgvector')
    pgvector_psycopg2 = types.ModuleType('pgvector.psycopg2')
    pgvector_psycopg2.register_vector = MagicMock(name='register_vector')
    driver = types.ModuleType(f'{PACKAGE}.postgres')
    driver.Store = MagicMock(name='Store')
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    for name, module in {
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        'psycopg2': psycopg2,
        'pgvector': pgvector,
        'pgvector.psycopg2': pgvector_psycopg2,
        PACKAGE: package,
        f'{PACKAGE}.postgres': driver,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.IGlobal, psycopg2, pgvector_psycopg2.register_vector, driver


def _begun(monkeypatch, fields=None, refuse=None, database='sales'):
    """An IGlobal past ``beginGlobal`` on a connection the server served."""
    from rocketlib.testing.credentials import StandInServer

    IGlobal, psycopg2, register_vector, driver = _load_iglobal(monkeypatch)
    server = StandInServer({'postgres': dict(FIELDS if fields is None else fields)})
    if refuse is not None:
        server.refuse('postgres', *refuse)

    iglobal = object.__new__(IGlobal)
    # ``server`` and ``config`` are properties of the engine's base class; the stand-in base has neither
    iglobal.server = server
    iglobal.config = {'database': database}
    iglobal.beginGlobal()
    return iglobal, psycopg2, register_vector, driver


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_postgres_credential():
    """The node names the postgres type; its address, user and password are the connection's."""
    assert _service()['credentials']['type'] == 'postgres'


def test_the_database_is_the_nodes_own_field_not_a_per_call_parameter():
    """One session per caller is only possible because the database is configuration, not a call's choice."""
    database = _service()['propertyDefinitions']['postgres.database']

    assert database.get('param') is not True


# =============================================================================
# The session, from the connection the server served
# =============================================================================


def test_begin_global_logs_in_once_with_the_connections_own_fields():
    """The host, port, user, password and sslmode are the connection's; the database is the node's."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, register_vector, _driver = _begun(monkeypatch)

        assert iglobal.server.fetches == [('postgres', ())]
        assert psycopg2.connect.call_count == 1
        sent = psycopg2.connect.call_args.kwargs
        assert (sent['host'], sent['port'], sent['user'], sent['password']) == (
            FIELDS['host'],
            FIELDS['port'],
            FIELDS['user'],
            FIELDS['password'],
        )
        assert sent['sslmode'] == 'verify-full'
        assert sent['dbname'] == 'sales'
        # Reads hold no transaction between calls, and the vector type is registered on the session
        assert psycopg2.connect.return_value.autocommit is True
        register_vector.assert_called_once_with(psycopg2.connect.return_value)


def test_a_connection_naming_no_tls_mode_prefers_tls():
    """A connection that says nothing about TLS keeps libpq's prefer, as the node always did."""
    fields = {key: value for key, value in FIELDS.items() if key != 'sslmode'}
    with pytest.MonkeyPatch.context() as monkeypatch:
        _iglobal, psycopg2, _register, _driver = _begun(monkeypatch, fields=fields)

        assert psycopg2.connect.call_args.kwargs['sslmode'] == 'prefer'


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure, and its code is kept."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No PostgreSQL connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


# =============================================================================
# The stores on it, and the end
# =============================================================================


def test_every_store_of_the_caller_works_on_one_session_and_shares_its_lock():
    """Two collections, one session: the lock is the session's, so their statements cannot overlap."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, driver = _begun(monkeypatch)

        iglobal._open_store('postgres', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)
        iglobal._open_store('postgres', {'collection': 'notes', 'score': 0.5}, {}, iglobal.client)

        assert psycopg2.connect.call_count == 1
        sessions = [call.args[3] for call in driver.Store.call_args_list]
        assert sessions == [iglobal.client, iglobal.client]
        assert sessions[0].lock is sessions[1].lock


def test_end_global_closes_the_callers_session():
    """The session the caller's control opened is closed when it ends."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch)

        iglobal.endGlobal()

        assert psycopg2.connect.return_value.close.called
        assert iglobal.client is None
