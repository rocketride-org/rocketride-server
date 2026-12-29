# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_postgres logs in to the caller's own PostgreSQL, holding no address, user or password.

``beginGlobal`` is served the caller's ``postgres`` connection and takes the
login from it, on the database the node names. Each store opens its own
session with that login, as the node did before the proxy, and closes it when
the control ends.

The node's IGlobal is loaded with the store base, psycopg2 and pgvector stood
in, so these run without the engine and without a database: what is checked
is which values reach the login, not what PostgreSQL answers.
"""

import importlib.util
import os
import sys
import types

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_postgres'

#: The node's own TLS module, read from its file. The node reads a connection's TLS fields through it,
#: so the test uses the real thing; loading the file rather than importing the database package keeps
#: this test clear of the engine's database bases, which that package's __init__ brings in.
TLS_FILE = Path(__file__).parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'database' / 'tls.py'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_postgres_under_test'

#: A connection as the server serves it, by short field names. Not verify-full, which with no root
#: certificate writes the machine's roots to a file that a test without endGlobal would leave behind.
FIELDS = {
    'host': 'db.example',
    'port': 5432,
    'user': 'vectors',
    'password': 'the-password',
    'sslmode': 'require',
}


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_postgres/services.json does not parse'
    return service


def _real_tls():
    """The node's TLS module, loaded from :data:`TLS_FILE` under the name the node imports it by."""
    spec = importlib.util.spec_from_file_location('ai.common.database.tls', str(TLS_FILE))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _database_package():
    """A stand-in for the package that holds it: the node imports nothing else of the database bases."""
    package = types.ModuleType('ai.common.database')
    package.__path__ = [str(TLS_FILE.parent)]
    return package


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the connection, keeps the scoped values, builds one client."""

    CREDENTIAL_TYPE = ''
    SCOPED_SETTINGS = ()
    may_write = True
    began = ended = 0

    def beginGlobal(self):
        self.began += 1
        creds = self.server.credentials(self.CREDENTIAL_TYPE)
        self.scoped = {name: (self.config[name] or '').strip() for name in self.SCOPED_SETTINGS}
        self.client = self._build_client(creds)

    def endGlobal(self):
        self.ended += 1
        client, self.client = self.client, None
        # The real base closes the client where it has a close; a login has none
        close = getattr(client, 'close', None)
        if callable(close):
            close()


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
        # The node's TLS handling is the real one: the test stands in for psycopg2 and pgvector, never
        # for what turns a connection's fields into libpq's arguments. It is named here so the node's
        # import finds it whatever another test has left in sys.modules for ai.common.
        'ai.common.database': _database_package(),
        'ai.common.database.tls': _real_tls(),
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


def test_begin_global_takes_the_login_from_the_connection_and_opens_nothing_yet():
    """The connection is fetched once; the session is a store's, so nothing is dialled at the start."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch)

        assert iglobal.server.fetches == ['postgres']
        assert psycopg2.connect.call_count == 0
        assert iglobal.client is not None


def test_a_session_is_opened_with_the_connections_own_fields():
    """The host, port, user, password and TLS mode are the connection's; the database is the node's."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, register_vector, _driver = _begun(monkeypatch)

        session = iglobal.client.connect()

        sent = psycopg2.connect.call_args.kwargs
        # The host and the port go as the lists libpq takes, one entry each for this connection
        assert (sent['host'], sent['port']) == (FIELDS['host'], str(FIELDS['port']))
        assert (sent['user'], sent['password']) == (FIELDS['user'], FIELDS['password'])
        assert sent['sslmode'] == 'require'
        assert sent['dbname'] == 'sales'
        # Reads hold no transaction between calls, and the vector type is registered on the session
        assert session.autocommit is True
        register_vector.assert_called_once_with(session)


def test_a_connection_naming_several_hosts_opens_on_the_lists_libpq_takes():
    """The field allows up to eight hosts, each with its own port: libpq reads the ports from its own keyword."""
    fields = {**FIELDS, 'host': 'db1.example,db2.example:5433'}
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch, fields=fields)

        iglobal.client.connect()

        sent = psycopg2.connect.call_args.kwargs
        assert sent['host'] == 'db1.example,db2.example'
        assert sent['port'] == '5432,5433'


def test_a_connection_naming_no_tls_mode_prefers_tls():
    """A connection that says nothing about TLS keeps libpq's prefer, as the node always did."""
    fields = {key: value for key, value in FIELDS.items() if key != 'sslmode'}
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch, fields=fields)

        iglobal.client.connect()

        assert psycopg2.connect.call_args.kwargs['sslmode'] == 'prefer'


def test_the_connections_certificates_become_files_the_login_names():
    """A certificate is read from a file by libpq, so a verify-full connection's own root reaches it as one."""
    pem = '-----BEGIN CERTIFICATE-----\nMIIBmTCCAUOgAwIBAgIUP\n-----END CERTIFICATE-----\n'
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(
            monkeypatch, fields={**FIELDS, 'sslmode': 'verify-full', 'sslrootcert': pem}
        )
        iglobal.client.connect()

        sent = psycopg2.connect.call_args.kwargs
        written = sent['sslrootcert']
        with open(written, encoding='utf-8') as written_pem:
            assert written_pem.read() == pem
        # libpq would otherwise fall back to the engine's own password file and Kerberos identity
        assert sent['passfile'] == os.devnull
        assert sent['gssencmode'] == 'disable'

        iglobal.endGlobal()

        assert not os.path.exists(written)


#: A connection without May write, as the server serves it: the read-only login alone.
READ_ONLY = {key: value for key, value in FIELDS.items() if key not in ('user', 'password')} | {
    'readUser': 'reader',
    'readPassword': 'the-read-password',
}


def test_a_connection_that_may_not_write_logs_in_as_its_read_only_user_and_writes_nothing():
    """No write login is handed: the session is the read-only user's, and the node writes nothing."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch, fields=READ_ONLY)

        iglobal.client.connect()

        sent = psycopg2.connect.call_args.kwargs
        assert (sent['user'], sent['password']) == ('reader', 'the-read-password')
        assert iglobal.may_write is False


def test_a_connection_that_may_write_logs_in_as_its_user_and_writes():
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(
            monkeypatch, fields={**FIELDS, **READ_ONLY, 'user': 'vectors', 'mayWrite': True}
        )

        iglobal.client.connect()

        assert psycopg2.connect.call_args.kwargs['user'] == 'vectors'
        assert iglobal.may_write is True


def test_a_connection_handing_no_login_fails_the_start():
    """It may not write and holds no read-only user: the start is refused, naming the connection."""
    from rocketlib.testing.credentials import CredentialRefused

    fields = {key: value for key, value in READ_ONLY.items() if key not in ('readUser', 'readPassword')}
    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, fields=fields)

    assert refusal.value.code == 'not_allowed' and 'no login' in str(refusal.value)


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure, and its code is kept."""
    from rocketlib.testing.credentials import CredentialRefused

    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No PostgreSQL connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


# =============================================================================
# The stores on it, and the end
# =============================================================================


def test_every_store_is_handed_the_same_login_and_opens_its_own_session():
    """Two collections, two sessions, as the node had before the proxy: each store's statements stay on its own."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, driver = _begun(monkeypatch)

        iglobal._open_store('postgres', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)
        iglobal._open_store('postgres', {'collection': 'notes', 'score': 0.5}, {}, iglobal.client)

        logins = [call.args[3] for call in driver.Store.call_args_list]
        assert logins == [iglobal.client, iglobal.client]
        # Each store opens its own session from that login; two calls of connect, two sessions
        iglobal.client.connect()
        iglobal.client.connect()
        assert psycopg2.connect.call_count == 2


def test_a_store_closes_its_own_session():
    """The store's session is the store's to close, and the base closes every store when the control ends."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, psycopg2, _register, _driver = _begun(monkeypatch)
        session = iglobal.client.connect()

        session.close()

        assert psycopg2.connect.return_value.close.called
