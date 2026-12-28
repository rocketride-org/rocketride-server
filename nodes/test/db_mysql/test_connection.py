# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
db_mysql (and its MariaDB entry) fetches its connection when the pipeline starts and opens its engine on that login.

The engine is a stand-in that records what it was given, so no MySQL driver
is needed. The stand-in server and the node are imported inside the tests,
so the module collects without the engine's library.
"""

import importlib
import importlib.util
import os
import ssl
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from .._operator_ca import no_operator_ca, operator_ca

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_mysql'
PACKAGE = '_db_mysql_connection'
PASSWORD = 'mysql-test-password'  # gitleaks:allow


@pytest.fixture
def module(monkeypatch):
    """The node's IGlobal module, loaded from source under a package of its own, with ``depends`` stood in."""
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(NODE)]
    monkeypatch.setitem(sys.modules, PACKAGE, package)
    monkeypatch.setitem(sys.modules, 'depends', MagicMock())
    monkeypatch.delitem(sys.modules, f'{PACKAGE}.IGlobal', raising=False)
    loaded = importlib.import_module(f'{PACKAGE}.IGlobal')
    monkeypatch.setitem(sys.modules, f'{PACKAGE}.IGlobal', loaded)
    # The stand-in engine takes no SQLAlchemy event, so the refusal hook records the CA it was given on it;
    # test_the_pinned_refusal_hook_says_the_sentence_on_a_real_engine runs the hook itself
    monkeypatch.setattr(loaded, 'real_say_pinned_refusal', loaded._say_pinned_refusal, raising=False)
    monkeypatch.setattr(loaded, '_say_pinned_refusal', lambda engine, ca: setattr(engine, 'pinned_ca', ca))
    return loaded


class _Engine:
    """Stand-in for the SQLAlchemy engine: its URL, its dispose, and a connect that fails when told to."""

    def __init__(self, url, failure=None):
        self.url = url
        self.failure = failure
        self.disposed = False
        self.pinned_ca = None

    def connect(self):
        raise self.failure

    def dispose(self):
        self.disposed = True


class _Config(dict):
    """The resolved node config: its keys, and the node's provider as ``config.node.provider``."""

    def __init__(self, provider, **values):
        super().__init__(values)
        self.node = types.SimpleNamespace(provider=provider)


def _node(module, server, logical_type='rocketride.db_mysql', failure=None):
    """The node's IGlobal for one entry, with the stand-in as its server and a stand-in engine."""

    class _Global(module.IGlobal):
        def _create_engine(self, url, **kwargs):
            self.recorded = kwargs
            self.created = _Engine(url, failure)
            return self.created

        @property
        def server(self):
            return server

        @property
        def config(self):
            return _Config(
                logical_type, database='sales', table='orders', max_attempts=3, db_description='', allow_execute=False
            )

    return _Global.__new__(_Global)


def _certificate(name, issuer_key=None, ca=True):
    """A certificate and its key, PEM: self-signed unless ``issuer_key`` signs it."""
    import datetime

    x509 = pytest.importorskip('cryptography.x509')
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .sign(issuer_key or key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode('ascii')
    return certificate.public_bytes(serialization.Encoding.PEM).decode('ascii'), key_pem


@pytest.fixture(scope='module')
def root_ca():
    """A private CA's certificate, PEM, that no usual trusted root list holds."""
    return _certificate('MySQL test private CA')[0]


def _served(grants, allowed=('sales',)):
    """A stand-in server serving ``grants``, each connection allowing the databases ``allowed``."""
    from rocketlib.testing.credentials import StandInServer

    return StandInServer(grants, scopes={kind: {'database': list(allowed)} for kind in grants})


def _fields(root_ca, **overrides):
    """A connection's fields: verify-full against the private CA unless overridden."""
    return {
        'host': 'db.example.com',
        'port': '3307',
        'user': 'writer',
        'password': PASSWORD,
        'sslmode': 'verify-full',
        'sslrootcert': root_ca,
        **overrides,
    }


def _context(node):
    """The TLS context the engine was given."""
    context = node.recorded['connect_args']['ssl']
    assert isinstance(context, ssl.SSLContext), 'a context of the node own, which PyMySQL requires TLS with'
    return context


def _names(context):
    """The common names of the CAs a context trusts."""
    return [dict(part[0] for part in cert['subject']).get('commonName') for cert in context.get_ca_certs()]


@pytest.mark.parametrize(
    ('logical_type', 'kind'), [('rocketride.db_mysql', 'mysql'), ('rocketride.db_mariadb', 'mariadb')]
)
def test_the_engine_opens_on_the_fetched_login_and_checks_the_host_against_its_ca(module, root_ca, logical_type, kind):
    server = _served({kind: _fields(root_ca)})
    node = _node(module, server, logical_type)

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    assert server.fetches == [kind], 'one fetch, of the entry own type, when the engine opens'
    url = node.engine.url
    assert url.drivername == f'{kind}+pymysql'
    assert (url.username, url.password, url.host, url.port, url.database) == (
        'writer',
        PASSWORD,
        'db.example.com',
        3307,
        'sales',
    )
    context = _context(node)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    assert 'MySQL test private CA' in _names(context), 'the connection CA is trusted'
    assert not {'ssl_ca', 'ssl_verify_cert', 'ssl_verify_identity'} & set(node.recorded['connect_args'])
    assert '_pem_files' not in node.__dict__, 'a CA alone writes no file'
    assert node.engine.pinned_ca == root_ca.strip(), 'a connect the CA does not sign says so, in words'

    node.endGlobal()
    assert node.engine is None


def test_verify_full_without_a_ca_still_checks_the_host_name_against_the_usual_roots(module, root_ca):
    node = _node(module, _served({'mysql': _fields(root_ca, sslrootcert='')}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    context = _context(node)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    assert 'MySQL test private CA' not in _names(context)
    node.endGlobal()


def test_a_connection_ca_is_the_only_authority_it_trusts(module, root_ca, monkeypatch):
    no_operator_ca(monkeypatch)
    node = _node(module, _served({'mysql': _fields(root_ca, sslmode='verify-ca')}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    context = _context(node)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is False
    assert _names(context) == ['MySQL test private CA'], 'pinned: no public root beside it'
    node.endGlobal()


def test_the_servers_outbound_ca_and_the_connections_own_are_the_only_authorities(module, root_ca, monkeypatch):
    # Pinned: the server's CA (its outbound setting) and the connection's root certificate, in that order, alone
    operator_ca(monkeypatch, 'MySQL test operator CA')
    node = _node(module, _served({'mysql': _fields(root_ca)}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    context = _context(node)
    assert _names(context) == ['MySQL test operator CA', 'MySQL test private CA']
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    node.endGlobal()


def test_the_servers_outbound_ca_is_trusted_for_a_connection_naming_no_root_certificate(module, root_ca, monkeypatch):
    # A database behind the operator's CA is verified with nothing on its connection
    operator_ca(monkeypatch, 'MySQL test operator CA')
    usual = _names(ssl.create_default_context())
    node = _node(module, _served({'mariadb': _fields(root_ca, sslrootcert='')}), 'rocketride.db_mariadb')

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    assert _names(_context(node)) == [*usual, 'MySQL test operator CA']
    node.endGlobal()


def test_require_with_a_ca_checks_the_certificate_as_verify_ca(module, root_ca):
    node = _node(module, _served({'mysql': _fields(root_ca, sslmode='require')}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    context = _context(node)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is False
    assert 'MySQL test private CA' in _names(context)
    node.endGlobal()


#: The shared outbound helper's local TLS servers and its OS trust store switch, loaded from its test folder by file
_TLS_HELPER = (
    Path(__file__).resolve().parents[3] / 'packages' / 'ai' / 'tests' / 'ai' / 'common' / 'utils' / 'tls_test_server.py'
)


def _tls_test_server():
    """The local TLS servers and the switch, loaded by path as the outbound tests load them."""
    spec = importlib.util.spec_from_file_location('db_mysql_tls_test_server', _TLS_HELPER)
    tls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tls)
    return tls


def _handshake(context, port):
    """Open TLS to 127.0.0.1:``port`` with ``context``; the protocol version agreed."""
    import socket

    with socket.create_connection(('127.0.0.1', port), timeout=5) as raw:
        with context.wrap_socket(raw, server_hostname='127.0.0.1') as wrapped:
            return wrapped.version()


def test_under_the_os_trust_store_the_root_certificate_is_the_only_authority_pymysql_is_given(
    module, monkeypatch, tmp_path
):
    # Each engine process switches to the OS trust store as it starts (ai.common.ssl.ensure). Failing first: the
    # context the node gave PyMySQL was then truststore's, which accepted a server the machine's store vouches for
    # although the connection names its own CA
    pymysql = pytest.importorskip(
        'pymysql',
        reason="PyMySQL is the db_mysql node's own requirement; without it there is no client to hand a context",
    )
    no_operator_ca(monkeypatch)
    tls = _tls_test_server()
    servers = {}
    # Every server started is stopped, whatever fails after it started (the second's start included)
    try:
        for name, subject in (('machine', 'MySQL test CA the machine trusts'), ('own', 'MySQL test connection CA')):
            (tmp_path / name).mkdir()
            cert, key = tls.make_cert(tmp_path / name, subject)
            servers[name] = (cert, *tls.serve_https(cert, key))
        with tls.os_trust_store(servers['machine'][0]):
            own = Path(servers['own'][0]).read_text(encoding='ascii')
            node = _node(module, _served({'mysql': _fields(own)}))
            node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})
            context = _context(node)
            # PyMySQL takes it as it is: it checks what it is given against ssl.SSLContext, truststore's class now
            assert (
                pymysql.connections.Connection(host='127.0.0.1', port=9, ssl=context, defer_connect=True).ctx is context
            )
            with pytest.raises(ssl.SSLCertVerificationError):
                _handshake(context, servers['machine'][2])
            assert _handshake(context, servers['own'][2]).startswith('TLS')
            node.endGlobal()
    finally:
        for _cert, server, _port in servers.values():
            server.shutdown()
            server.server_close()


def test_require_without_a_ca_requires_tls_and_checks_nothing(module, root_ca):
    node = _node(module, _served({'mysql': _fields(root_ca, sslmode='require', sslrootcert='')}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    # A context, never an empty dict: PyMySQL reads that as no TLS asked and falls back to plain text
    context = _context(node)
    assert context.verify_mode == ssl.CERT_NONE and context.check_hostname is False
    node.endGlobal()


def test_a_client_certificate_is_loaded_and_end_global_removes_its_files(module, root_ca):
    cert, key = _certificate('writer', ca=False)
    node = _node(module, _served({'mysql': _fields(root_ca, sslcert=cert, sslkey=key)}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    _context(node)
    files = list(node.__dict__['_pem_files'])
    assert [open(path, encoding='utf-8').read() for path in files] == [cert, key]

    node.endGlobal()
    assert not any(os.path.exists(path) for path in files)


def test_a_failed_start_disposes_of_its_engine_and_removes_its_files(module, root_ca):
    cert, key = _certificate('writer', ca=False)
    unreachable = ConnectionRefusedError('the database cannot be reached')
    node = _node(module, _served({'mysql': _fields(root_ca, sslcert=cert, sslkey=key)}), failure=unreachable)

    written = []
    pem_file = node._pem_file

    def recorded(pem):
        written.append(pem_file(pem))
        return written[-1]

    node._pem_file = recorded

    with pytest.raises(ConnectionRefusedError):
        node.beginGlobal()

    assert len(written) == 2 and not any(os.path.exists(path) for path in written), 'the key is not left on disk'
    assert node.engine is None and '_pem_files' not in node.__dict__


def test_a_probe_disposes_of_its_engine_and_removes_its_files(module, root_ca, monkeypatch):
    cert, key = _certificate('writer', ca=False)
    unreachable = ConnectionRefusedError('the database cannot be reached')
    node = _node(module, _served({'mysql': _fields(root_ca, sslcert=cert, sslkey=key)}), failure=unreachable)
    warned = []
    monkeypatch.setattr(importlib.import_module('ai.common.database.db_global_base'), 'warning', warned.append)
    written = []
    pem_file = node._pem_file

    def recorded(pem):
        written.append(pem_file(pem))
        return written[-1]

    node._pem_file = recorded

    node.validateConfig()

    assert warned, 'the failed probe is reported'
    assert node.created.disposed, 'the probe engine is disposed of'
    assert len(written) == 2 and not any(os.path.exists(path) for path in written), 'the key is not left on disk'
    assert not node.__dict__.get('_pem_files')


def test_a_connection_with_no_tls_mode_connects_without_tls(module, root_ca):
    node = _node(module, _served({'mysql': _fields(root_ca, sslmode='', sslrootcert='')}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    args = node.recorded['connect_args']
    assert not {'ssl', 'ssl_ca', 'ssl_verify_cert', 'ssl_disabled'} & set(args), 'TLS when the server offers it'
    node.endGlobal()


@pytest.mark.parametrize('mode', ['prefer', ''])
def test_prefer_with_a_client_certificate_requires_tls_and_sends_it(module, root_ca, mode):
    cert, key = _certificate('writer', ca=False)
    node = _node(module, _served({'mysql': _fields(root_ca, sslmode=mode, sslcert=cert, sslkey=key)}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    # A context, which PyMySQL requires TLS with: the certificate is never dropped for plain text
    context = _context(node)
    assert context.verify_mode == ssl.CERT_NONE and context.check_hostname is False
    files = list(node.__dict__['_pem_files'])
    assert [open(path, encoding='utf-8').read() for path in files] == [cert, key]
    node.endGlobal()


def test_disable_turns_tls_off(module, root_ca):
    node = _node(module, _served({'mysql': _fields(root_ca, sslmode='disable', sslrootcert='')}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    # PyMySQL tries TLS whenever the server offers it unless told not to
    assert node.recorded['connect_args'] == {'ssl_disabled': True}
    node.endGlobal()


def test_a_refused_fetch_fails_the_start_with_its_code(module, root_ca):
    from rocketlib.testing.credentials import CredentialRefused

    server = _served({'mysql': _fields(root_ca)})
    server.refuse('mysql', 'not_chosen', 'No connection is chosen for this node')

    with pytest.raises(CredentialRefused) as refused:
        _node(module, server)._open_engine({'database': 'sales', 'table': 'orders'})

    assert refused.value.code == 'not_chosen'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py'):
        assert 'ai.credentials' not in (NODE / name).read_text(encoding='utf-8'), name


@pytest.mark.parametrize(
    'code, says',
    [(19, True), (20, True), (18, True), (10, False), (62, False)],
    ids=['public chain', 'no issuer', 'self-signed server', 'expired', 'another host'],
)
def test_the_pinned_refusal_hook_says_the_sentence_on_a_real_engine(module, root_ca, code, says):
    """The hook on a real SQLAlchemy engine: a chain the CA does not sign is the sentence; any other error is its own."""
    sqlalchemy = pytest.importorskip('sqlalchemy')
    from ai.common.utils.outbound import PINNED_REFUSAL

    failure = ssl.SSLCertVerificationError(1, 'certificate verify failed')
    failure.verify_code = code

    def connect():
        # PyMySQL raises its OperationalError (a DBAPI error) inside the except, so the TLS failure is its context
        import sqlite3

        try:
            raise failure
        except ssl.SSLCertVerificationError as error:
            raise sqlite3.OperationalError(f"Can't connect to MySQL server on 'db.example.com' ({error})")

    engine = sqlalchemy.create_engine('sqlite://', creator=connect)
    module.real_say_pinned_refusal(engine, root_ca)
    try:
        with pytest.raises(Exception) as refused:
            engine.connect()
    finally:
        engine.dispose()
    if says:
        assert isinstance(refused.value, ConnectionError) and str(refused.value) == PINNED_REFUSAL
    else:
        assert not isinstance(refused.value, ConnectionError) and PINNED_REFUSAL not in str(refused.value)


# =============================================================================
# The database and the login the connection allows
# =============================================================================


@pytest.mark.parametrize(
    ('logical_type', 'kind'), [('rocketride.db_mysql', 'mysql'), ('rocketride.db_mariadb', 'mariadb')]
)
def test_a_node_naming_no_database_opens_the_one_its_connection_allows(module, root_ca, logical_type, kind):
    node = _node(module, _served({kind: _fields(root_ca)}), logical_type)

    node.engine = node._open_engine({'database': '', 'table': 'orders'})

    assert node.engine.url.database == 'sales'
    node.endGlobal()


def test_a_database_the_connection_does_not_allow_is_refused_before_an_engine_is_opened(module, root_ca):
    from rocketlib.testing.credentials import CredentialRefused

    node = _node(module, _served({'mysql': _fields(root_ca)}))

    with pytest.raises(CredentialRefused) as refused:
        node._open_engine({'database': 'hr', 'table': 'orders'})

    assert refused.value.code == 'not_allowed' and 'does not allow hr' in str(refused.value)
    assert not hasattr(node, 'recorded'), 'an engine was created for a database the connection does not allow'


def test_a_connection_that_may_not_write_logs_in_as_its_read_only_user(module, root_ca):
    fields = {key: value for key, value in _fields(root_ca).items() if key not in ('user', 'password')}
    node = _node(module, _served({'mysql': {**fields, 'readUser': 'reader', 'readPassword': 'read-password'}}))

    node.engine = node._open_engine({'database': 'sales', 'table': 'orders'})

    url = node.engine.url
    assert (url.username, url.password) == ('reader', 'read-password')
    assert node.may_write is False
    node.endGlobal()
