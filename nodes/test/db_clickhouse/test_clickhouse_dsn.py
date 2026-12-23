# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
db_clickhouse DSN tests: the connection and the resolved config -> connection params -> SQLAlchemy URL.

The config reaches ``_connection_params`` the way ``beginGlobal`` hands it over:
through the real resolver, against the engine's schema for the real
services.json. The host and login are the connection's, as ``beginGlobal``
holds them after the fetch. No ClickHouse server is needed.
"""

import contextlib
import importlib
import sys
import types
import urllib.parse
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.credentials import CredentialRefused
from rocketlib.testing.credentials import StandInServer

from .._operator_ca import private_ca

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_clickhouse'
_LOGICAL_TYPE = 'rocketride.db_clickhouse'


@contextlib.contextmanager
def _load_node():
    """Load db_clickhouse/IGlobal.py as a submodule of a synthetic package, then restore sys.modules exactly.

    Every ``db_clickhouse`` entry (or its absence) is recorded before anything loads. The registered ones
    are set aside through monkeypatch, so the load builds fresh modules from the node directory and the
    real objects come back when it ends; a ``db_clickhouse`` module the load added is removed again.
    Modules the load imports for the first time from outside the node (sqlalchemy, ``ai.common.database``)
    are real and stay, as after any import: removing them would make the next importer build a second copy.

    Yields:
        type: the IGlobal class.
    """
    package = types.ModuleType('db_clickhouse')
    package.__path__ = [str(NODE_DIR)]
    with pytest.MonkeyPatch.context() as mp:
        before = set(sys.modules)
        for name in [name for name in before if name == 'db_clickhouse' or name.startswith('db_clickhouse.')]:
            mp.delitem(sys.modules, name)
        mp.setitem(sys.modules, 'db_clickhouse', package)
        try:
            yield importlib.import_module('db_clickhouse.IGlobal').IGlobal
        finally:
            for name in [name for name in sys.modules if name.startswith('db_clickhouse.') and name not in before]:
                del sys.modules[name]


@pytest.fixture(scope='module')
def IGlobal():
    """Load db_clickhouse/IGlobal.py as a submodule of a synthetic package."""
    with _load_node() as IGlobal:
        yield IGlobal


@pytest.fixture
def g(IGlobal):
    """A bare IGlobal instance (no engine/lifecycle needed for these methods)."""
    return IGlobal.__new__(IGlobal)


def _resolve(conn_config):
    """Resolve a stored node config exactly as IGlobal.beginGlobal() would."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, conn_config)


# ---------------------------------------------------------------------------
# _connection_params
# ---------------------------------------------------------------------------


def _connection(allowed=('*',)):
    """The node's ClickHouse connection as the server hands it, allowing ``allowed`` for the database."""
    served = StandInServer(
        {'clickhouse': {}}, scopes={'clickhouse': {'database': list(allowed)}}, names={'clickhouse': 'CH'}
    )
    return served.credentials('clickhouse')


def _params(g, stored=None, allowed=('*',), **login):
    """The connection params of a node on ``stored`` (database ``default`` when not given), with a fetched login.

    The login is ``login`` over a default one; the connection allows ``allowed`` for the database.
    """
    g.login = {'host': 'h', 'user': 'default', 'password': '', 'tls': '', **login}
    g._database_scope = _connection(allowed)
    return g._connection_params(_resolve({'database': 'default'} if stored is None else stored))


def test_connection_params_are_the_connections_login_and_the_nodes_database(g):
    """The host and login are the fetched connection's; the database and table the node's, stripped."""
    p = _params(g, {'database': ' db ', 'table': ' t '}, host='ch.example.com', user='u', password='  pw  ', tls='true')
    assert p == {
        'host': 'ch.example.com',
        'user': 'u',
        'password': '  pw  ',
        'database': 'db',
        'table': 't',
        'tls': 'true',
    }


def test_the_database_has_no_default_of_its_own():
    """A default would pin one database for every caller: an unconfigured node names none."""
    assert not _resolve({}).get('database')


@pytest.mark.parametrize('stored', [{}, {'database': None, 'table': None}, {'database': '  '}])
def test_a_node_that_names_no_database_takes_the_one_its_connection_allows(g, stored):
    """An unconfigured node, or one with stored nulls, takes the connection's one database and the schema's table."""
    p = _params(g, stored, allowed=['analytics'])
    assert (p['database'], p['table']) == ('analytics', 'table')


@pytest.mark.parametrize('allowed', [['*'], ['a', 'b'], ['logs-*'], []])
def test_a_node_that_names_no_database_is_refused_without_one_allowed_database(g, allowed):
    """Several databases, a pattern or none: the refusal names the connection, and nothing is guessed."""
    with pytest.raises(CredentialRefused, match='^CH ') as refused:
        _params(g, {}, allowed=allowed)
    assert refused.value.code == 'not_allowed'


def test_the_nodes_database_must_be_one_the_connection_allows(g):
    """The node's own database is checked against the connection, as every scoped setting is."""
    assert _params(g, {'database': 'analytics'}, allowed=['analytics'])['database'] == 'analytics'
    with pytest.raises(CredentialRefused, match='^CH .*does not allow other'):
        _params(g, {'database': 'other'}, allowed=['analytics'])


def test_connection_params_with_no_fetched_connection_is_refused(g):
    """The params are never built from anything but the fetched connection."""
    g.login = None
    with pytest.raises(ValueError, match='none was fetched'):
        g._connection_params(_resolve({}))


@pytest.mark.parametrize('stored', [{'table': 42}, {'database': 7}, {'max_attempts': '7'}])
def test_connection_params_refuses_wrongly_typed_values(stored):
    """Type coercion is gone: a number where the schema says string (or a string for a number) is a hard error."""
    with pytest.raises(ConfigError):
        _resolve(stored)


# ---------------------------------------------------------------------------
# _build_connection_url
# ---------------------------------------------------------------------------


def test_build_url_plaintext_local(g):
    """Without tls: plain native DSN, no port forced, no secure param."""
    url = g._build_connection_url(_params(g, host='localhost', user='u', password='p'))
    assert url == 'clickhouse+native://u:p@localhost/default'


def test_build_url_tls_bare_host_defaults_to_9440(g):
    """With tls and no explicit port: assume the ClickHouse Cloud native TLS port 9440 and add ?secure=true."""
    url = g._build_connection_url(_params(g, host='cloud.example.com', password='pw', tls='true'))
    assert url == 'clickhouse+native://default:pw@cloud.example.com:9440/default?secure=true'


def test_build_url_tls_keeps_explicit_port(g):
    """An explicit port is respected even when tls is on."""
    url = g._build_connection_url(_params(g, host='cloud.example.com:9000', password='pw', tls='true'))
    assert url == 'clickhouse+native://default:pw@cloud.example.com:9000/default?secure=true'


def test_build_url_url_encodes_password(g):
    """Special characters in the password are URL-encoded so the DSN stays valid."""
    url = g._build_connection_url(_params(g, user='u', password='p@s/s#1'))
    assert 'p%40s%2Fs%231' in url
    assert url == 'clickhouse+native://u:p%40s%2Fs%231@h/default'


def test_build_url_url_encodes_user_and_database(g):
    """User and database with reserved characters are URL-encoded, not just the password."""
    url = g._build_connection_url(_params(g, {'database': 'db/1'}, user='a@b', password='p'))
    assert url == 'clickhouse+native://a%40b:p@h/db%2F1'


def test_build_url_tls_ipv6_bare_defaults_to_9440(g):
    """A bracketed IPv6 literal with no port gets :9440 appended (brackets preserved)."""
    url = g._build_connection_url(_params(g, host='[::1]', password='pw', tls='true'))
    assert url == 'clickhouse+native://default:pw@[::1]:9440/default?secure=true'


def test_build_url_tls_ipv6_keeps_explicit_port(g):
    """A bracketed IPv6 literal that already has a port is left unchanged."""
    url = g._build_connection_url(_params(g, host='[::1]:9000', password='pw', tls='true'))
    assert url == 'clickhouse+native://default:pw@[::1]:9000/default?secure=true'


def test_build_url_tls_trusts_the_operator_ca_through_a_file_removed_at_end(g, monkeypatch):
    """With tls and the operator's CA, the URL names a roots file that holds it; endGlobal removes the file."""
    # Proves the driver is given the operator's CA (RR_OUTBOUND_CA_FILE) as ca_certs, and only when one is set
    from ai.common.utils import outbound

    # The node bound roots_pem and connection_roots_pem from this module when it loaded, so the CA is set there
    monkeypatch.setattr(outbound, '_current', None)
    url = g._build_connection_url(_params(g, password='pw', tls='true'))
    assert 'ca_certs=' not in url

    pem = private_ca('ClickHouse test operator CA')
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=pem))
    url = g._build_connection_url(_params(g, password='pw', tls='true'))
    prefix = 'clickhouse+native://default:pw@h:9440/default?secure=true&ca_certs='
    assert url.startswith(prefix)
    path = Path(urllib.parse.unquote(url[len(prefix) :]))
    assert pem.strip() in path.read_text(encoding='utf-8')

    g.endGlobal()
    assert not path.exists()


def test_a_roots_file_whose_write_fails_is_not_left_behind(g, monkeypatch):
    """A write that fails (a full disk) removes the file it made: no path of it was recorded for endGlobal."""
    import os
    import tempfile

    made = []
    mkstemp = tempfile.mkstemp

    def recorded(*args, **kwargs):
        handle, path = mkstemp(*args, **kwargs)
        made.append(path)
        return handle, path

    class Full:
        def __init__(self, handle):
            os.close(handle)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def write(self, text):
            raise OSError(28, 'No space left on device')

    monkeypatch.setattr(tempfile, 'mkstemp', recorded)
    monkeypatch.setattr(os, 'fdopen', lambda handle, *args, **kwargs: Full(handle))

    with pytest.raises(OSError):
        g._pem_file('roots')

    assert made and not any(Path(path).exists() for path in made)


def test_a_failed_start_removes_the_roots_file_it_wrote(g, IGlobal, monkeypatch):
    """A start that fails after writing the roots file removes it at once, since endGlobal will not run."""
    written = []

    def failing_start(self):
        written.append(self._pem_file('roots'))
        raise ConnectionError('the first connection failed')

    monkeypatch.setattr(IGlobal.__mro__[1], 'beginGlobal', failing_start)
    # The start resolves the config and fetches the node's connection first, which a bare instance has no engine
    # binding to give
    monkeypatch.setattr(IGlobal, 'config', property(lambda self: {}))
    monkeypatch.setattr(IGlobal, 'server', StandInServer({'clickhouse': {'host': 'h', 'user': 'u', 'password': ''}}))

    with pytest.raises(ConnectionError):
        g.beginGlobal()

    assert written and not any(Path(path).exists() for path in written)


# ---------------------------------------------------------------------------
# _max_validation_attempts / _db_description
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'stored, expected', [({}, 5), ({'max_attempts': 9}, 9), ({'max_attempts': 1}, 1), ({'max_attempts': 20}, 20)]
)
def test_max_validation_attempts(g, stored, expected):
    """max_attempts arrives as the resolved integer, defaulted to 5."""
    assert g._max_validation_attempts(_resolve(stored)) == expected


@pytest.mark.parametrize(
    'stored', [{'max_attempts': 0}, {'max_attempts': -3}, {'max_attempts': 100}, {'max_attempts': '7'}]
)
def test_max_validation_attempts_out_of_range_is_refused(stored):
    """The documented 1..20 bounds are enforced by the resolver, not clamped by the node."""
    with pytest.raises(ConfigError):
        _resolve(stored)


@pytest.mark.parametrize(
    'stored, expected', [({}, ''), ({'db_description': 'sales events'}, 'sales events'), ({'db_description': None}, '')]
)
def test_db_description_always_returns_str(g, stored, expected):
    """_db_description honors its -> str contract; a stored null means the default."""
    result = g._db_description(_resolve(stored))
    assert isinstance(result, str)
    assert result == expected
