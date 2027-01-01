# =============================================================================
# RocketRide Engine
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
Neo4j on its Neo4j connection: the node always signs in with what the server holds.

The node asks the server for its ``neo4j`` connection when the control starts, holds it on the IGlobal instance, and
opens its Bolt driver on the connection's URI with the connection's user and password or token; the database is the
node's own, or the one database the connection allows when it names none. The node declares no URI and no login of its own, and a stored pipeline that still holds one is refused,
naming the setting. The node is loaded as test_graph_neo4j loads it, its config resolved by the engine's schema; its
driver is a recording stand-in, so nothing reaches a network.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from .test_graph_neo4j import _FakeDriver, _glb_mod, _unstarted

SERVICES = Path(__file__).resolve().parents[1] / 'src' / 'nodes' / 'graph_neo4j' / 'services.json'

#: The connection's password, which no error may quote
PASSWORD = 'neo4j-CONNECTION-password'

#: The connection's token, which no error may quote
TOKEN = 'neo4j-CONNECTION-token'

#: A Neo4j server that is not this machine, which no refusal may name
REMOTE_HOST = 'graph.remote.example'

#: The connection's URI: another machine, over TLS
REMOTE = f'neo4j+s://{REMOTE_HOST}:7687'

#: The node's stored config: the connection it names and its own database
ON_CONNECTION = {'connection': 'Neo4j', 'database': 'movies'}

#: What the connection allows for the database: every one, or only ``neo4j``, which a node naming none takes
ALL = {'neo4j': {'database': ['*']}}
ONE = {'neo4j': {'database': ['neo4j']}}

#: A password a pipeline stored in the node's own settings, which no refusal may quote
OWN_PASSWORD = 'neo4j-OWN-password'


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


class _RecordedDriver(_FakeDriver):
    """A Bolt driver that answers every start query with no rows, and records that it was closed."""

    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def opened(monkeypatch):
    """Every Bolt driver the node builds, as ``(uri, auth, driver)``."""
    record: list = []

    def driver(uri, **kwargs):
        built = _RecordedDriver()
        record.append((uri, kwargs.get('auth'), built))
        return built

    monkeypatch.setattr(_glb_mod.neo4j, 'GraphDatabase', types.SimpleNamespace(driver=driver))
    return record


# ==== The service file ================================================================


def test_the_service_always_takes_a_neo4j_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'neo4j' and block['label'] == 'Neo4j' and block['description']
    assert 'when' not in block
    assert block['properties'] == [
        'graph_neo4j_connection.uri',
        'graph_neo4j_connection.user',
        'graph_neo4j_connection.password',
        'graph_neo4j_connection.token',
        'graph_neo4j_connection.noLogin',
    ]
    # A "oneOf" cannot say "neither": a server with authentication off is the No authentication switch, set on purpose
    assert 'oneOf' not in block
    # The database is a scoped setting with no default: the connection narrows it and gives it when it is empty
    assert block['scopes'] == [{'field': 'database'}]
    definitions = services['propertyDefinitions']
    assert 'default' not in definitions['graph_neo4j.database']
    assert not definitions['graph_neo4j.database'].get('required')
    uri = definitions['graph_neo4j_connection.uri']
    assert uri['required'] is True and uri['format'] == 'url' and 'secret' not in uri
    no_login = definitions['graph_neo4j_connection.noLogin']
    assert no_login['type'] == 'boolean' and no_login['default'] is False and 'secret' not in no_login
    for name in ('password', 'token'):
        field = definitions[f'graph_neo4j_connection.{name}']
        # Neither is required: a connection holds one of them, or No authentication
        assert field['secret'] is True and 'required' not in field, name
    assert definitions['graph_neo4j_connection.password']['trim'] is False
    # The URI and the login are the connection's only: the node declares none of its own, and no secret
    for own in ('uri', 'user', 'password', 'token', 'noLogin'):
        assert f'graph_neo4j.{own}' not in definitions, own
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


def test_the_settings_are_the_database_and_the_query_settings_at_the_root():
    """No authentication selector is left: the node's own settings sit at the root, as they were stored."""
    assert _services()['properties'] == [
        'graph_neo4j.db_description',
        'graph_neo4j.database',
        'graph_neo4j.max_attempts',
        'graph_neo4j.allow_execute',
        'graph_neo4j.max_execute_rows',
        'graph_neo4j.extra_read_procedures',
    ]


# ==== The connection ======================================================================


def test_the_node_fetches_once_and_signs_in_with_the_connections_password(opened):
    """Red on the code that signed in with the node's own login unless its authentication method named the connection."""
    served = StandInServer({'neo4j': {'uri': f'  {REMOTE}  ', 'user': 'reader', 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert served.fetches == ['neo4j'], 'one fetch, in beginGlobal'
        # The connection's URI and login; the node's database
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('reader', PASSWORD))]
        assert node.uri == REMOTE and node.database == 'movies'
        assert {'database': 'movies'} in opened[0][2].session_kwargs
    finally:
        node.endGlobal()


def test_a_node_with_nothing_stored_signs_in_with_its_connection_on_its_one_database(opened):
    """Red on the code that signed in to its default URI as neo4j with an empty password and asked for nothing.

    The database is the connection's one allowed database: the node has no default of its own.
    """
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes=ONE)
    node = _unstarted({}, served)
    node.beginGlobal()
    try:
        assert served.fetches == ['neo4j']
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('neo4j', PASSWORD))]
        assert node.database == 'neo4j'
    finally:
        node.endGlobal()


def test_the_node_signs_in_with_the_connections_token(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'user': 'ignored', 'token': f' {TOKEN} '}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert served.fetches == ['neo4j']
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, ('bearer', TOKEN))]
    finally:
        node.endGlobal()


def test_a_connection_with_no_user_signs_in_as_neo4j(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'user': ' ', 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert [auth for _, auth, _ in opened] == [('neo4j', PASSWORD)]
    finally:
        node.endGlobal()


def test_the_connections_login_is_held_on_the_instance_and_let_go_at_the_end(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    assert node.__dict__['connection']['password'] == PASSWORD
    # The class holds nothing of it
    assert _glb_mod.IGlobal.connection is None
    node.endGlobal()
    assert node.connection is None and node.driver is None
    assert opened[0][2].closed is True


def test_the_save_time_probe_opens_no_driver(monkeypatch, opened):
    """Red on the code that probed the node's own URI: the URI is the connection's, which only a start fetches."""
    warnings: list = []
    monkeypatch.setattr(_glb_mod, 'warning', lambda msg, *a, **kw: warnings.append(str(msg)))
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node._probe_connection({'database': 'movies'})
    assert warnings == [] and opened == [] and served.fetches == []


# ==== A stored URI or login of the node's own =============================================


@pytest.mark.parametrize(
    'stored, name',
    [
        ({'uri': 'bolt://127.0.0.1:7687'}, 'uri'),
        ({'auth_method': 'userpass', 'userpass': {'user': 'me', 'password': OWN_PASSWORD}}, 'userpass'),
        ({'auth_method': 'token', 'token': {'token': OWN_PASSWORD}}, 'token'),
        ({'auth_method': 'connection'}, 'auth_method'),
    ],
    ids=['uri', 'userpass', 'token', 'auth-method'],
)
def test_a_stored_uri_or_login_of_the_nodes_own_is_refused_by_name(opened, stored, name):
    """Red on the code that took the node's own URI and login: the settings are gone, and the resolver names them."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted({'database': 'movies', **stored}, served)
    with pytest.raises(ConfigError, match=name) as refused:
        node.beginGlobal()
    assert OWN_PASSWORD not in str(refused.value)
    assert opened == [] and served.fetches == []


# ==== Refusals ============================================================================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_driver(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    served.refuse('neo4j', 'unavailable', 'No connection is chosen for this node')
    node = _unstarted(ON_CONNECTION, served)

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert 'No connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert not isinstance(refused.value, CredentialRefused)
    assert PASSWORD not in message
    assert served.fetches == ['neo4j']
    assert opened == [] and node.driver is None and node.connection is None


def _start(node):
    """Start the node; what the start raised, or None when it started."""
    try:
        node.beginGlobal()
    except Exception as e:
        return e
    return None


@pytest.mark.parametrize('no_login', [True, 'true'], ids=['switch', 'switch-as-text'])
def test_no_authentication_opens_the_driver_with_no_login(opened, no_login):
    """Red on the code that refused a connection holding neither a password nor a token."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'noLogin': no_login}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    try:
        assert _start(node) is None
        # The driver's "none" scheme: no user, password or token reaches the server
        assert [(uri, auth) for uri, auth, _ in opened] == [(REMOTE, None)]
    finally:
        node.endGlobal()


@pytest.mark.parametrize(
    'fields',
    [{'uri': REMOTE, 'noLogin': True, 'password': PASSWORD}, {'uri': REMOTE, 'noLogin': True, 'token': TOKEN}],
    ids=['password', 'token'],
)
def test_no_authentication_with_a_password_or_token_held_is_refused(opened, fields):
    """Red on the code that signed in with what the connection held: which one it means is not said."""
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': fields}, scopes=ALL))
    with pytest.raises(ValueError, match='No authentication is on') as refused:
        node.beginGlobal()
    assert PASSWORD not in str(refused.value) and TOKEN not in str(refused.value)
    assert opened == [] and node.driver is None


@pytest.mark.parametrize(
    'uri',
    [f'neo4j+s://neo4j:{PASSWORD}@{REMOTE_HOST}:7687', f'bolt://reader@{REMOTE_HOST}:7687'],
    ids=['user-and-password', 'user-only'],
)
def test_a_login_in_the_uri_is_refused_at_start_and_no_driver_is_opened(opened, uri):
    """The driver's own refusal of a login in a URI quotes the whole URI, password and all."""
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': {'uri': uri, 'password': 'another'}}, scopes=ALL))
    with pytest.raises(ValueError, match="Neo4j: the Neo4j connection's URI holds a login") as refused:
        node.beginGlobal()
    assert PASSWORD not in str(refused.value) and REMOTE_HOST not in str(refused.value)
    assert opened == [] and node.driver is None


@pytest.mark.parametrize(
    'fields, said',
    [
        ({'uri': ' ', 'password': PASSWORD}, "connection's URI is empty"),
        ({'uri': REMOTE}, 'neither a password nor a token: set one, or turn on No authentication'),
        ({'uri': REMOTE, 'noLogin': False}, 'neither a password nor a token: set one, or turn on No authentication'),
        ({'uri': REMOTE, 'password': PASSWORD, 'token': TOKEN}, 'both a password and a token'),
    ],
    ids=['no-uri', 'no-login', 'no-login-switch-off', 'two-logins'],
)
def test_a_connection_with_no_usable_login_is_refused_without_quoting_it(opened, fields, said):
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': fields}, scopes=ALL))

    with pytest.raises(ValueError, match=said) as refused:
        node.beginGlobal()

    message = str(refused.value)
    assert PASSWORD not in message and TOKEN not in message and REMOTE_HOST not in message
    assert opened == [] and node.driver is None and node.connection is None


# ==== The database: the node's, or the one its connection allows ===========================


@pytest.mark.parametrize(
    ('stored', 'allowed', 'words'),
    [
        pytest.param({}, ['a', 'b'], 'allows more than one database', id='none-named-several-allowed'),
        pytest.param({}, ['*'], 'allows more than one database', id='none-named-every-one-allowed'),
        pytest.param({}, [], 'does not allow any database', id='none-named-none-allowed'),
        pytest.param({'database': 'other'}, ['movies'], 'does not allow other', id='named-not-allowed'),
    ],
)
def test_a_database_the_connection_does_not_give_is_refused_before_any_driver(opened, stored, allowed, words):
    served = StandInServer(
        {'neo4j': {'uri': REMOTE, 'password': PASSWORD}},
        scopes={'neo4j': {'database': allowed}},
        names={'neo4j': 'Graph prod'},
    )
    node = _unstarted(stored, served)

    with pytest.raises(CredentialRefused, match=f'^Graph prod .*{words}') as refused:
        node.beginGlobal()

    assert refused.value.code == 'not_allowed'
    assert opened == [] and node.driver is None and node.credential is None


@pytest.mark.parametrize(
    'query',
    [
        'USE other MATCH (n) RETURN n',
        'use `other` MATCH (n) RETURN n',
        'MATCH (n) CALL { USE other MATCH (m) RETURN m } RETURN n',
        "USE graph.byName('other') MATCH (n) RETURN n",
        'USE `composite`.`other` MATCH (n) RETURN n',
        '/* the archive */ USE other MATCH (n) RETURN n',
        'MATCH (n) RETURN n; USE other MATCH (m) RETURN m',
        'CYPHER 5 runtime=slotted PROFILE USE other MATCH (n) RETURN n',
        'EXPLAIN USE other MATCH (n) RETURN n',
        'MATCH (n) RETURN n UNION ALL USE other MATCH (n) RETURN n',
        'MATCH (n) CALL (n) { USE other MATCH (m) RETURN m } RETURN m',
        'UNWIND [1] AS x CALL { WITH x USE other MATCH (m) RETURN m } RETURN m',
        'UNWIND [1] AS x CALL {\n  WITH *\n  USE other MATCH (m) RETURN m\n} RETURN m',
        # Valid Cypher a list of the clause's places missed: a graph in parentheses, options in any order, NEXT
        # (Cypher 25), and a back-quoted name that the removal of literals turned into a space
        'USE(other) MATCH (n) RETURN n',
        'CALL () { USE(other) MATCH (n) RETURN n } RETURN n',
        'PROFILE CYPHER 5 USE other MATCH (n) RETURN n',
        'RETURN 1 AS x NEXT USE other MATCH (n) RETURN n',
        'CALL { WITH `n` USE other MATCH (m) RETURN m } RETURN m',
        # Other places, none of them listed by the rule: it reads only what touches the word
        'WHEN true THEN USE other MATCH (n) RETURN n',
        'MATCH (n) RETURN n UNION USE(other) MATCH (n) RETURN n',
        'USE/* the archive */other MATCH (n) RETURN n',
        'USE\tother MATCH (n) RETURN n',
        'USE $db MATCH (n) RETURN n',
        'USE ((other)) MATCH (n) RETURN n',
        'USE `composite`.`other` MATCH (n) RETURN n',
        "USE 'other' MATCH (n) RETURN n",
        # A word as before the USE is an imported variable, not the keyword AS
        'UNWIND [1] AS as CALL { WITH as USE other MATCH (m) RETURN m } RETURN m',
        'UNWIND [1] AS as WITH 1 AS a, as CALL { WITH a, as USE other MATCH (m) RETURN m } RETURN m',
        'UNWIND [1] AS x CALL { WITH x AS as USE other MATCH (m) RETURN m } RETURN m',
    ],
)
def test_a_statement_naming_its_database_is_refused_on_a_limited_connection(opened, query):
    """A USE clause runs the statement on another database than the session's: refused before it is sent."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes={'neo4j': {'database': ['movies']}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        with pytest.raises(CredentialRefused, match='names its database'):
            node.check_databases(query)
        ok, reason = node._validate_query(query, settings={})
        assert not ok and 'names its database' in reason
    finally:
        node.endGlobal()


@pytest.mark.parametrize(
    'query',
    [
        # Data: a string, a comment, a back-quoted name
        'MATCH (n {use: "USE other"}) RETURN n.use',
        "RETURN 'USE other' AS x",
        'MATCH (n) // USE other\nRETURN n',
        'MATCH (n) /* USE other */ RETURN n',
        'MATCH (`use`:Person) RETURN `use` ORDER BY `use`',
        # A name by what comes before it: . $ : ( or AS after an expression (each with a word after it, which
        # alone would be refused)
        'MATCH (n) RETURN n.use AS x',
        'MATCH (n) WHERE n.name = $use RETURN n',
        'MATCH (n) WHERE n:use RETURN n',
        'MATCH ()-[r:use]->() RETURN r',
        'MATCH (n) RETURN {k: use IS NULL}',
        'MATCH (use:Person) RETURN 1',
        'WITH 1 AS x RETURN (use IS NULL)',
        'MATCH (use) CALL (use) { RETURN 1 AS x } RETURN x',
        'MATCH (n) RETURN 1 AS use',
        'MATCH (n) RETURN n.name AS use ORDER BY use',
        'MATCH (n) RETURN count(*) AS use ORDER BY use',
        'UNWIND [1] AS use RETURN 1',
        'MATCH (n) RETURN {a: 1} AS use ORDER BY 1',
        "RETURN 'x' AS use ORDER BY 1",
        'RETURN 1 AS /* the alias */ use ORDER BY 1',
        # A name by what comes after it: the end, or a sign no graph starts with
        'MATCH (use:Person) RETURN use',
        'WITH 1 AS use RETURN use',
        'MATCH (n) RETURN n {use: n.name}',
        'MATCH (n) RETURN n { use : n.name }',
        'WITH 1 AS use MATCH (n) RETURN n { use }',
        'UNWIND [1] AS x CALL { WITH x UNWIND [x] AS use RETURN use } RETURN use',
        'MATCH (use:Person) WHERE use.age > 1 RETURN use.name',
        'WITH [1] AS use RETURN use[0], use + 1, use = [1]',
        'MATCH (use) RETURN use; ',
    ],
)
def test_a_statement_with_use_only_as_data_or_a_name_is_not_refused(opened, query):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes={'neo4j': {'database': ['movies']}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        node.check_databases(query)
    finally:
        node.endGlobal()


@pytest.mark.parametrize(
    'query',
    [
        'MATCH (use:Person) WHERE use.age > 1 RETURN use ORDER BY use',
        'MATCH (use) RETURN use UNION MATCH (use) RETURN use',
        'WITH 1 AS use WHERE use IS NOT NULL RETURN 1',
        'WITH 1 AS as WITH as AS use RETURN use',
    ],
)
def test_a_name_use_between_two_words_is_refused_in_doubt_and_back_quoted_it_passes(opened, query):
    """Refuse when in doubt: ``use`` between two words reads as a clause; the message says to back-quote it."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes={'neo4j': {'database': ['movies']}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        with pytest.raises(CredentialRefused, match='write a variable named use as `use`'):
            node.check_databases(query)
        node.check_databases(query.replace('use', '`use`'))
    finally:
        node.endGlobal()


def test_the_use_check_reads_a_bounded_window_before_each_use(opened, monkeypatch):
    """
    Thousands of ``n.use`` are checked without reading the statement again for each one.

    Rule 1 looks a bounded window back from each ``use``. Reading from the statement's start each time cost the
    square of its length: 4,000 expressions took seconds, before any query timeout applies. What is counted
    here is how much of the statement each look reads, not how long it takes: a time limit fails on a slow
    machine and says nothing about the cost.
    """
    spans = []
    name_before = _glb_mod._NAME_BEFORE

    class _Counted:
        """The module's own pattern, recording how many characters each look back is given."""

        @staticmethod
        def search(words, start, end):
            spans.append(end - start)
            return name_before.search(words, start, end)

    monkeypatch.setattr(_glb_mod, '_NAME_BEFORE', _Counted)
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes={'neo4j': {'database': ['movies']}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        query = 'MATCH (n) RETURN [' + ', '.join(['n.use'] * 20000) + ']'
        node.check_databases(query)
        assert len(spans) == 20000
        assert max(spans) <= _glb_mod._NAME_BEFORE_WINDOW
        # A clause after all of them is still found
        with pytest.raises(CredentialRefused, match='names its database'):
            node.check_databases(query + ' UNION USE other MATCH (m) RETURN m')
    finally:
        node.endGlobal()


def test_a_name_set_further_before_use_than_the_check_looks_is_refused_in_doubt(opened):
    """What makes ``use`` a name stands right before it; past the window the word reads as a clause, the safe way."""
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes={'neo4j': {'database': ['movies']}})
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        node.check_databases('MATCH (' + ' ' * 200 + 'use other) RETURN 1')
        with pytest.raises(CredentialRefused, match='names its database'):
            node.check_databases('MATCH (' + ' ' * 300 + 'use other) RETURN 1')
    finally:
        node.endGlobal()


def test_a_connection_that_allows_every_database_does_not_check_statements(opened):
    served = StandInServer({'neo4j': {'uri': REMOTE, 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        node.check_databases('USE other MATCH (n) RETURN n')
    finally:
        node.endGlobal()


# ==== Plain http ==========================================================================


@pytest.mark.parametrize('uri', [f'http://{REMOTE_HOST}:7474', 'http://localhost:7474'])
def test_a_connections_login_is_sent_over_plain_http_to_any_server(opened, uri):
    served = StandInServer({'neo4j': {'uri': uri, 'password': PASSWORD}}, scopes=ALL)
    node = _unstarted(ON_CONNECTION, served)
    node.beginGlobal()
    try:
        assert [(built, auth) for built, auth, _ in opened] == [(uri, ('neo4j', PASSWORD))]
    finally:
        node.endGlobal()


# ==== No message quotes a secret ===========================================================


@pytest.mark.parametrize(
    'fields',
    [
        {'uri': '', 'password': PASSWORD},
        {'uri': REMOTE},
        {'uri': REMOTE, 'password': PASSWORD, 'token': TOKEN},
    ],
    ids=['no-uri', 'neither', 'both'],
)
def test_no_error_names_a_secret_value(opened, fields):
    node = _unstarted(ON_CONNECTION, StandInServer({'neo4j': fields}, scopes=ALL))
    with pytest.raises(Exception) as refused:
        node.beginGlobal()
    message = str(refused.value)
    assert PASSWORD not in message and TOKEN not in message
    assert opened == []
