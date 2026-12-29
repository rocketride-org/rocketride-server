# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Tests for ai.doors.graph: the graph door's AGE backend.

No Postgres for most of them: a fake psycopg2 connection records every
statement, and the expected statements are the translation layer's own plan,
run in the order ``rocketride_graph`` ran it (``SET TRANSACTION READ ONLY``
first on the safe path, then the plan's statements, the row cap and the reply
cap before the commit). Every statement the door sends carries
``SET LOCAL statement_timeout = <ms left>`` in front of it; the fake records
that bound apart from the statement. The live tests need ``RR_TEST_PG_DSN``
on a server with Apache AGE, and skip without it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai.common.graph.age import FirewallConfig, TranslateMode, translate
from ai.common.graph.age.decode import AgeTranslationError, AgtypeTooLarge
from ai.doors import graph
from ai.doors.backend import (
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    MAX_REPLY_BYTES,
    DoorConnectFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
    reply_bytes,
)
from ai.doors.graph import SCHEMAS, GraphBackend, libpq_url
from ai.doors.values import decode_value

SECRET = 'pa55word'
URL = f'postgresql+psycopg2://tenant_user:{SECRET}@db.example:5432/tenant'
TARGET = Target(key='o1', kind='org', owner_id='o1', org_id='o1', dialect='postgresql', url=URL)
OTHER = Target(key='team:t1', kind='team', owner_id='t1', org_id='o1', dialect='postgresql', url=URL)

AGE_VERSION = '1.5.0'
AGE_CHECK = "SELECT extversion FROM pg_catalog.pg_extension WHERE extname OPERATOR(pg_catalog.=) 'age'"
CONNECTED = [AGE_CHECK, 'COMMIT']
READ_ONLY = 'SET TRANSACTION READ ONLY'
GRAPH_EXISTS = 'SELECT 1 FROM ag_catalog.ag_graph WHERE name OPERATOR(pg_catalog.=) %s'
LABELS = 'ag_catalog.ag_label'

READ = 'MATCH (n:Person) RETURN n.name AS name'
WRITE = "CREATE (n:Person {name: 'Ann'})"

#: The door's bound in front of each statement, and its milliseconds
_BOUND = re.compile(r'SET LOCAL statement_timeout = (\d+); ')


# ==== The fake driver ========================================================


class FakePgError(Exception):
    """A driver error shaped as psycopg2's: ``args[0]`` the full text, ``pgcode`` and ``diag``."""

    def __init__(self, message, pgcode=None, primary=None):
        super().__init__(message)
        self.pgcode = pgcode
        self.diag = SimpleNamespace(message_primary=primary)


class Seq:
    """Answers for successive statements that match one rule."""

    def __init__(self, *answers):
        self.answers = list(answers)

    def __call__(self, conn):
        return self.answers.pop(0)


def _text(statement):
    """A statement as text: a psycopg2 ``sql`` composition with its identifiers quoted."""
    if isinstance(statement, str):
        return statement
    from psycopg2 import sql

    parts = []
    for part in statement.seq:
        if isinstance(part, sql.Identifier):
            parts.append('.'.join(f'"{s}"' for s in part.strings))
        else:
            parts.append(part.string)
    return ''.join(parts)


class FakeCursor:
    """A psycopg2 cursor: answers each statement by the first rule whose needle is in it."""

    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, binds=None):
        text = _text(statement)
        self.conn.round_trips.append(text)
        # The door's bound of the time left, recorded apart from the statement it is sent with
        bound = _BOUND.match(text)
        if bound:
            self.conn.bounds.append(int(bound.group(1)))
            text = text[bound.end() :]
        self.conn.log.append(text)
        self.conn.calls.append((text, binds))
        answer = None
        for needle, value in self.conn.script:
            if needle in text:
                answer = value
                break
        # A rule's answer may be a function of the connection, or a Seq of them
        while callable(answer):
            answer = answer(self.conn)
        if isinstance(answer, BaseException):
            raise answer
        self.description, self._rows = (None, []) if answer is None else ([('c',)], list(answer))

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, size):
        rows, self._rows = self._rows[:size], self._rows[size:]
        self.conn.fetched.append(len(rows))
        return rows


class FakeConnection:
    """A psycopg2 connection: every statement, COMMIT, ROLLBACK and CLOSE in order."""

    def __init__(self, script, dsn, kwargs):
        self.script = script
        self.dsn = dsn
        self.kwargs = kwargs
        self.log = []
        self.calls = []
        self.bounds = []
        self.round_trips = []
        self.fetched = []
        self.closed = 0
        self.autocommit = True
        self.fail_close = False
        self.cancels = 0
        self.on_cancel = None

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.log.append('COMMIT')

    def rollback(self):
        self.log.append('ROLLBACK')

    def close(self):
        self.log.append('CLOSE')
        self.closed = 1
        if self.fail_close:
            raise RuntimeError('close failed')

    def cancel(self):
        self.cancels += 1
        if self.on_cancel is not None:
            self.on_cancel()

    def ops(self):
        """The statements after the connect's AGE check."""
        assert self.log[:2] == CONNECTED
        return self.log[2:]


@pytest.fixture(autouse=True)
def _fresh_schema_cache():
    SCHEMAS.clear()
    yield
    SCHEMAS.clear()


@pytest.fixture
def connect(monkeypatch):
    """Install a fake driver answering by the given rules; returns the list of connections it made."""
    hosts = []

    def install(*rules):
        made = []

        def fake_connect(dsn, **kwargs):
            conn = FakeConnection(list(rules) + [('extversion', [(AGE_VERSION,)])], dsn, kwargs)
            made.append(conn)
            return conn

        monkeypatch.setattr(graph, '_driver_connect', fake_connect)
        # The hosted server's TLS rule resolves the host; here it only records it
        monkeypatch.setattr(graph, 'pg_connect_args', lambda host: hosts.append(host) or {})
        return made

    install.hosts = hosts
    return install


def _plan(cypher, *, mode=TranslateMode.SAFE, limit=None, params=None, timeout_ms=30000, graph_name='rocketride'):
    """The plan the door builds for the same call."""
    return translate(
        cypher,
        params=params,
        limit=limit,
        mode=mode,
        graph_name=graph_name,
        age_version=AGE_VERSION,
        firewall=FirewallConfig(statement_timeout_ms=timeout_ms),
    )


# ==== Opening ================================================================


def test_sqlite_target_is_refused_with_the_c26_sentence(connect):
    made = connect()
    target = Target(
        key='/data/org.db', kind='org', owner_id='local', org_id='local', dialect='sqlite', url='sqlite:////data/org.db'
    )
    with pytest.raises(DoorRefusal) as info:
        GraphBackend(target)
    assert str(info.value) == graph.GRAPH_NEEDS_AGE
    assert made == []


def test_opening_connects_lazily_and_answers_the_protocol(connect):
    made = connect()
    backend = GraphBackend(TARGET)
    assert made == []
    assert backend.dialect == 'postgresql'
    assert backend.in_transaction is False
    assert SECRET not in repr(backend) and 'db.example' not in repr(backend)


def test_info_connects_directly_with_a_libpq_url_and_reports_the_version(connect):
    made = connect()
    body, data = GraphBackend(TARGET).call('info', {}, None)
    assert body == {'engine': 'age', 'version': AGE_VERSION}
    assert data is None
    conn = made[0]
    # Straight to the target: the libpq URL, a bounded connect, and the TLS rule asked for the target's host
    assert conn.dsn == f'postgresql://tenant_user:{SECRET}@db.example:5432/tenant'
    assert conn.kwargs == {'connect_timeout': graph.CONNECT_TIMEOUT}
    assert connect.hosts == ['db.example']
    assert conn.autocommit is False
    assert conn.log == CONNECTED
    # The AGE check is bounded by the operation's time left, in its own round trip
    assert conn.round_trips[0].startswith('SET LOCAL statement_timeout = ')
    assert 0 < conn.bounds[0] <= 30000


def test_the_hosted_servers_tls_arguments_reach_the_driver(connect, monkeypatch):
    made = connect()
    tls = {'sslmode': 'verify-full', 'sslrootcert': '/tmp/roots.pem'}
    monkeypatch.setattr(graph, 'pg_connect_args', lambda host: tls if host == 'db.example' else {})
    GraphBackend(TARGET).call('info', {}, None)
    assert made[0].kwargs == {'connect_timeout': graph.CONNECT_TIMEOUT, **tls}


def test_an_age_version_without_rules_is_warned_in_the_reply_on_info_and_the_first_query(connect):
    made = connect(('extversion', [('1.4.0',)]), ('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    text = 'no Cypher rules for Apache AGE 1.4.0; using the strict AGE 1.5.0 rules'
    assert graph.AGE_VERSION_WARNING.format(version='1.4.0', default='1.5.0') == text
    body, _ = backend.call('info', {}, None)
    assert body == {'engine': 'age', 'version': '1.4.0', 'warnings': [text]}
    assert backend.call('info', {}, None)[0]['warnings'] == [text]
    first, _ = backend.call('query', {'cypher': READ}, None)
    assert first['warnings'] == [text]
    second, _ = backend.call('query', {'cypher': READ}, None)
    assert 'warnings' not in second
    assert len(made) == 1


def test_the_version_warning_counts_toward_the_reply_cap_only_in_the_reply_that_carries_it(connect, monkeypatch):
    # The first query's reply carries the warning; a later one does not, so its size is not counted there: a reply
    # that fits without the warning is answered, though with the warning it would be past the cap
    connect(('extversion', [('1.4.0',)]), ('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    first, _ = backend.call('query', {'cypher': READ}, None)
    later = {key: value for key, value in first.items() if key != 'warnings'}
    # The backend counts a comma after every row, so one byte more than the body itself
    monkeypatch.setattr(graph, 'MAX_REPLY_BYTES', reply_bytes(later) + 1)
    assert reply_bytes(first) > graph.MAX_REPLY_BYTES
    second, _ = backend.call('query', {'cypher': READ}, None)
    assert second == later


def test_a_failed_first_query_leaves_the_warning_for_the_next(connect):
    made = connect(('extversion', [('1.4.0',)]), ('cypher(', Seq(FakePgError('boom'), [('"Ann"',)])))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure):
        backend.call('query', {'cypher': READ}, None)
    body, _ = backend.call('query', {'cypher': READ}, None)
    assert body['warnings'] and len(made) == 1


def test_an_age_version_with_rules_carries_no_warnings(connect):
    connect(('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    assert 'warnings' not in backend.call('info', {}, None)[0]
    assert 'warnings' not in backend.call('query', {'cypher': READ}, None)[0]


def test_a_database_without_age_is_refused(connect):
    made = connect(('extversion', []))
    with pytest.raises(DoorRefusal) as info:
        GraphBackend(TARGET).call('info', {}, None)
    assert str(info.value) == graph.NO_AGE_EXTENSION
    assert made[0].closed


def test_a_connect_failure_names_no_host_user_or_password(connect, monkeypatch, caplog):
    connect()

    def refuse(dsn, **kwargs):
        raise Exception(
            f'connection to server at "db.example" (10.0.0.1), port 5432 failed: '
            f'password authentication failed for user "tenant_user" ({SECRET})'
        )

    monkeypatch.setattr(graph, '_driver_connect', refuse)
    with caplog.at_level(logging.DEBUG, logger='ai.doors.graph'):
        with pytest.raises(DoorConnectFailure) as info:
            GraphBackend(TARGET).call('info', {}, None)
    assert str(info.value) == 'cannot connect to the graph database' == graph.CONNECT_FAILED
    for leak in ('db.example', '10.0.0.1', '5432', 'tenant_user', SECRET):
        assert leak not in str(info.value)
        assert leak not in caplog.text
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_an_unknown_operation_or_arguments_not_an_object_are_refused(connect):
    made = connect()
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorRefusal):
        backend.call('begin', {}, None)
    with pytest.raises(ValueError):
        backend.call('info', ['x'], None)
    assert made == []


def test_libpq_url_drops_the_driver_name():
    assert libpq_url('postgresql+psycopg2://u:p@h/db') == 'postgresql://u:p@h/db'
    assert libpq_url('postgres://u:p@h/db') == 'postgresql://u:p@h/db'
    assert libpq_url('postgresql://u:p@h/db?sslmode=require') == 'postgresql://u:p@h/db?sslmode=require'


def test_the_services_names_are_the_operation_limit():
    # The doors service reads both; neither is longer than an operation may run
    assert graph.DEFAULT_TIMEOUT == graph.MAX_GRAPH_TIMEOUT == graph.OPERATION_SECONDS == 30.0


# ==== graphs and ensure ======================================================


def test_graphs_lists_names_in_a_read_only_transaction(connect):
    made = connect(('ORDER BY name', [('g1',), ('rocketride',)]))
    body, _ = GraphBackend(TARGET).call('graphs', {}, None)
    assert body == {'graphs': ['g1', 'rocketride']}
    assert made[0].ops() == [READ_ONLY, 'SELECT name FROM ag_catalog.ag_graph ORDER BY name', 'COMMIT']


def test_ensure_creates_a_missing_graph_with_bound_names(connect):
    made = connect((GRAPH_EXISTS, []))
    body, _ = GraphBackend(TARGET).call('ensure', {'graph': 'g1'}, None)
    assert body == {'created': True}
    # ag_catalog first on the path: AGE 1.8's create_graph needs its graphid_ops (live: 42704 without it)
    assert made[0].ops() == [
        'SET LOCAL search_path = ag_catalog,"$user",public',
        GRAPH_EXISTS,
        'SELECT ag_catalog.create_graph(%s)',
        'COMMIT',
    ]
    assert ('SELECT ag_catalog.create_graph(%s)', ('g1',)) in made[0].calls


def test_ensure_leaves_an_existing_graph(connect):
    made = connect((GRAPH_EXISTS, [(1,)]))
    body, _ = GraphBackend(TARGET).call('ensure', {'graph': 'g1'}, None)
    assert body == {'created': False}
    assert not any('create_graph' in s for s in made[0].log)


def test_ensure_losing_a_race_answers_not_created(connect):
    made = connect(
        (GRAPH_EXISTS, Seq([], [(1,)])),
        ('create_graph', FakePgError('graph "g1" already exists', pgcode='42P06')),
    )
    body, _ = GraphBackend(TARGET).call('ensure', {'graph': 'g1'}, None)
    assert body == {'created': False}
    assert 'ROLLBACK' in made[0].log


def test_ensure_needs_a_graph(connect):
    connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('ensure', {}, None)


# ==== query ==================================================================


def test_a_read_runs_the_safe_plan_in_a_read_only_transaction(connect):
    made = connect(('cypher(', [('"Ann"',), ('"Bob"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert body == {'columns': ['name'], 'rows': [{'name': 'Ann'}, {'name': 'Bob'}], 'more': False}
    # One row past the cap is asked for, to tell a cut result
    plan = _plan(READ, limit=1001)
    assert made[0].ops() == [READ_ONLY, *plan.statements, 'COMMIT']
    assert plan.statements[0] == 'SET LOCAL search_path = ag_catalog,"$user",public'
    assert plan.statements[1] == "SET LOCAL statement_timeout = '30000ms'"
    assert plan.statements[2].endswith(' LIMIT 1001')
    # Every SET is LOCAL or the transaction's own, and no LOAD is sent (AGE is preloaded)
    for statement in made[0].log:
        if statement.startswith('SET '):
            assert statement.startswith('SET LOCAL ') or statement == READ_ONLY
    assert not any(s.upper().startswith('LOAD') for s in made[0].log)


#: A write of graph data that calls only listed Cypher functions: allowed on the write path
WRITE_WITH_FUNCTIONS = "CREATE (n:Person {name: toUpper('ann'), at: timestamp()}) SET n.n = size(keys(n))"


def test_a_graph_write_runs_the_raw_plan_limited_to_its_cap_plus_one_and_commits(connect):
    for cypher in (WRITE, WRITE_WITH_FUNCTIONS):
        made = connect(('cypher(', None))
        body, _ = GraphBackend(TARGET).call('query', {'cypher': cypher, 'readOnly': False}, None)
        assert body == {'columns': [], 'rows': [], 'more': False}
        plan = _plan(cypher, mode=TranslateMode.RAW, limit=1001)
        assert made[-1].ops() == [*plan.statements, 'COMMIT']
        assert READ_ONLY not in made[-1].log
        assert plan.statements[-1].endswith(' AS (v agtype) LIMIT 1001')


#: query_to_xml, then one per family the reach rules refuse by name on both plans
POSTGRES_REACH = [
    "RETURN pg_catalog.query_to_xml('<any SQL>',true,false,'')",
    "RETURN query_to_xml('SELECT 1',true,false,'')",
    "RETURN cursor_to_xml('c',1,true,false,'')",
    "RETURN dblink('host=x','SELECT 1')",
    "RETURN lo_import('/etc/passwd')",
    "RETURN pg_read_file('postgresql.conf')",
    "RETURN set_config('work_mem','2GB',false)",
    'RETURN pg_advisory_lock(1)',
    'RETURN pg_sleep(60)',
    'RETURN pg_terminate_backend(1)',
    "RETURN nextval('rocketride._ag_label_vertex_id_seq')",
    "CREATE (n:P {x: query_to_xml('DELETE FROM public.t',true,false,'')})",
    "MATCH (n) SET n.x = `pg_catalog`.`set_config`('work_mem','2GB',false)",
    'RETURN pg_catalog.pg_backend_pid()',
    'RETURN pg_catalog.txid_current()',
    'RETURN pg_catalog.random()',
    'RETURN pg_backend_pid()',
    'RETURN inet_server_port()',
]


@pytest.mark.parametrize('read_only', [True, False])
@pytest.mark.parametrize('cypher', POSTGRES_REACH)
def test_a_postgres_function_is_refused_before_the_database_on_both_plans(connect, cypher, read_only):
    made = connect(('cypher(', [('"leaked"',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'readOnly': read_only}, None)
    assert info.value.kind == KIND_QUERY
    assert str(info.value).startswith('Query rejected by firewall (')
    assert re.search(r'\((function_refused|schema_qualified_function|function_not_allowed)\)', str(info.value))
    assert made[0].ops() == []


@pytest.mark.parametrize('read_only', [True, False])
def test_a_call_is_refused_before_the_database_on_both_plans(connect, read_only):
    made = connect(('cypher(', [('"leaked"',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': 'CALL db.labels()', 'readOnly': read_only}, None)
    assert '(procedure_call)' in str(info.value)
    assert made[0].ops() == []


def test_a_write_on_the_read_only_path_is_refused_before_the_database(connect):
    made = connect()
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': WRITE}, None)
    assert info.value.kind == KIND_QUERY
    assert made[0].ops() == []


def test_a_postgres_function_on_the_read_only_path_is_refused_and_explained_before_the_database(connect):
    made = connect(('cypher(', [('"leaked"',)]))
    backend = GraphBackend(TARGET)
    cypher = "RETURN set_config('work_mem','2GB',false)"
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'cypher': cypher}, None)
    assert info.value.kind == KIND_QUERY and 'Cypher functions' in str(info.value)
    body, _ = backend.call('explain', {'cypher': cypher}, None)
    assert body['valid'] is False and 'Cypher functions' in body['error']
    assert made[0].ops() == []


def test_cypher_functions_still_run_on_the_read_only_path(connect):
    made = connect(('cypher(', [('3', '"Ann"')]))
    body, _ = GraphBackend(TARGET).call(
        'query', {'cypher': 'MATCH (n:Person) RETURN count(n) AS c, toUpper(n.name) AS u'}, None
    )
    assert body['rows'] == [{'c': 3, 'u': 'Ann'}]
    assert made[0].log[-1] == 'COMMIT'


def test_a_read_is_cut_at_its_cap_and_says_so(connect):
    made = connect(('cypher(', [('"a"',), ('"b"',), ('"c"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 2}, None)
    assert body['rows'] == [{'name': 'a'}, {'name': 'b'}]
    assert body['more'] is True
    assert made[0].log[-1] == 'COMMIT' and 'ROLLBACK' not in made[0].log
    assert any(s.endswith(' LIMIT 3') for s in made[0].log)
    assert made[0].fetched == [3]


def test_a_read_that_fits_its_cap_answers_no_more(connect):
    connect(('cypher(', [('"a"',), ('"b"',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 2}, None)
    assert body['rows'] == [{'name': 'a'}, {'name': 'b'}]
    assert body['more'] is False


def test_a_write_over_the_row_cap_saves_nothing(connect):
    made = connect(('cypher(', [('1',), ('2',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call(
            'query', {'cypher': 'CREATE (n:P) RETURN n.x AS x', 'readOnly': False, 'maxRows': 1}, None
        )
    assert info.value.kind == KIND_OVERFLOW
    assert made[0].log[-1] == 'ROLLBACK' and 'COMMIT' not in made[0].ops()


def test_a_write_within_the_row_cap_answers_its_rows_and_commits(connect):
    made = connect(('cypher(', [('1',)]))
    body, _ = GraphBackend(TARGET).call(
        'query', {'cypher': 'CREATE (n:P) RETURN n.x AS x', 'readOnly': False, 'maxRows': 1}, None
    )
    assert body['rows'] == [{'x': 1}] and body['more'] is False
    assert made[0].log[-1] == 'COMMIT'


# ==== The reply's cap: MAX_REPLY_BYTES =======================================

#: One row's value: a string of six tenths of the reply's cap, so two rows pass the cap and one does not
_HALF_CHARS = MAX_REPLY_BYTES * 6 // 10
_HALF = '"' + 'x' * _HALF_CHARS + '"'


@pytest.mark.parametrize('read_only', [True, False])
def test_a_result_over_the_reply_cap_is_refused_as_an_overflow_and_nothing_is_committed(connect, read_only):
    made = connect(('cypher(', [(_HALF,), (_HALF,)]))
    cypher = READ if read_only else 'CREATE (n:Person) RETURN n.name AS name'
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'readOnly': read_only}, None)
    assert info.value.kind == KIND_OVERFLOW
    # The words name the limit, and nothing of the result is returned or committed
    assert str(MAX_REPLY_BYTES) in str(info.value) and '16 MiB' in str(info.value)
    assert made[0].log[-1] == 'ROLLBACK' and 'COMMIT' not in made[0].ops()


def test_a_result_within_the_reply_cap_is_answered_whole(connect):
    # The mutation pair of the one above: one such row fits
    connect(('cypher(', [(_HALF,)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert body['rows'] == [{'name': 'x' * _HALF_CHARS}]
    assert len(json.dumps(body['rows'], separators=(',', ':'))) <= MAX_REPLY_BYTES


def test_a_reply_is_measured_as_it_travels_in_utf8(connect):
    # Two-byte characters, four tenths of the cap of them: eight tenths of it as UTF-8 a row, so two rows pass the
    # cap though their characters together are under it
    wide = '"' + 'é' * (MAX_REPLY_BYTES * 4 // 10) + '"'
    connect(('cypher(', [(wide,), (wide,)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_OVERFLOW


def test_one_value_too_large_to_decode_is_an_overflow_in_its_own_words(connect):
    # An annotated value (a vertex, an edge, a path) over 1 MiB is refused by the decoder before it is parsed
    vertices = ', '.join(
        f'{{"id": {i}, "label": "P", "properties": {{"pad": "{"p" * 100}"}}}}::vertex' for i in range(9000)
    )
    made = connect(('cypher(', [(f'[{vertices}]',)]))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': 'MATCH (n) RETURN collect(n) AS c'}, None)
    assert info.value.kind == KIND_OVERFLOW and 'too large to decode' in str(info.value)
    assert made[0].log[-1] == 'ROLLBACK'
    # The decoder's refusal is the overflow; any other translation error stays a query failure
    assert graph._failure(AgtypeTooLarge('a result value is too large to decode')).kind == KIND_OVERFLOW
    assert graph._failure(AgeTranslationError('agtype syntax error')).kind == KIND_QUERY


# ==== Arguments ==============================================================


@pytest.mark.parametrize('value', [0, -1, True, '5', 2.5])
def test_max_rows_must_be_a_positive_whole_number(connect, value):
    made = connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': value}, None)
    assert made == []


def test_max_rows_over_the_door_cap_is_an_overflow_before_anything_runs(connect):
    made = connect()
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ, 'maxRows': 25001}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert made == []


@pytest.mark.parametrize('timeout, expected', [(5, '5000ms'), (0.5, '500ms'), (30, '30000ms'), (600, '30000ms')])
def test_the_timeout_is_held_to_the_operation_limit(connect, timeout, expected):
    made = connect(('cypher(', []))
    GraphBackend(TARGET).call('query', {'cypher': READ, 'timeout': timeout}, None)
    assert f"SET LOCAL statement_timeout = '{expected}'" in made[0].log
    # Every statement the door sends is bounded by the operation's time left, never more than its timeout
    expected_ms = int(expected[:-2])
    assert made[0].bounds and all(0 < ms <= expected_ms for ms in made[0].bounds)


@pytest.mark.parametrize('timeout', [0, -1, True, '30', float('nan'), 10**400])
def test_a_timeout_that_is_not_a_positive_number_is_refused(connect, timeout):
    made = connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('query', {'cypher': READ, 'timeout': timeout}, None)
    assert made == []


def test_params_must_be_an_object(connect):
    connect()
    with pytest.raises(ValueError):
        GraphBackend(TARGET).call('query', {'cypher': READ, 'params': ['Ann']}, None)


@pytest.mark.parametrize('name', ['bad-name', "x'); DROP TABLE t; --", 'a' * 64, '1abc', '', '   ', 5])
def test_graph_names_are_identifiers(connect, name):
    made = connect()
    backend = GraphBackend(TARGET)
    for op, args in (
        ('query', {'cypher': READ, 'graph': name}),
        ('explain', {'cypher': READ, 'graph': name}),
        ('schema', {'graph': name}),
        ('ensure', {'graph': name}),
    ):
        with pytest.raises(ValueError):
            backend.call(op, args, None)
    assert made == []


def test_a_graph_name_is_stripped_as_rocketride_graph_stripped_it(connect):
    made = connect(('cypher(', []))
    GraphBackend(TARGET).call('query', {'cypher': READ, 'graph': '  g1 '}, None)
    assert any("cypher('g1'," in s for s in made[0].log)


# ==== Time and cancel ========================================================


def test_a_statement_over_its_timeout_is_a_timeout_naming_the_limit(connect):
    made = connect(('cypher(', FakePgError('canceling statement due to statement timeout', pgcode='57014')))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert str(info.value) == graph.TIME_OVER.format(seconds=30) and '30 s' in str(info.value)
    assert made[0].log[-1] == 'ROLLBACK'
    # A shorter timeout is the one the words name
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ, 'timeout': 5}, None)
    assert '5 s' in str(info.value)


def test_nothing_is_sent_once_the_operations_time_is_over(connect):
    backend = GraphBackend(TARGET)

    def run_out(conn):
        # The operation's deadline passes while the search_path is set
        backend._deadline = time.monotonic() - 1
        return None

    made = connect(('search_path', run_out))
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'cypher': READ}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert not any('cypher(' in s for s in made[0].log)
    assert made[0].log[-1] == 'ROLLBACK'


def test_decoding_a_value_stops_when_the_operations_time_is_over(connect, monkeypatch):
    # An annotated value is parsed by the grammar, which runs the operation's check every 1,024 tokens
    vertices = ', '.join(f'{{"id": {i}, "label": "P", "properties": {{"k": {i}}}}}::vertex' for i in range(2000))
    connect(('cypher(', [(f'[{vertices}]',)]))
    backend = GraphBackend(TARGET)
    real = graph.decode_row

    def late(plan, values, *, check=None):
        backend._deadline = time.monotonic() - 1
        return real(plan, values, check=check)

    monkeypatch.setattr(graph, 'decode_row', late)
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'cypher': 'MATCH (n) RETURN collect(n) AS c'}, None)
    assert info.value.kind == KIND_TIMEOUT


def test_cancel_from_another_thread_ends_a_blocked_query_as_a_timeout(connect):
    released = threading.Event()
    entered = threading.Event()

    def block(conn):
        conn.on_cancel = released.set
        entered.set()
        assert released.wait(5)
        return FakePgError('canceling statement due to user request', pgcode='57014')

    made = connect(('cypher(', Seq(block, [('"Ann"',)])))
    backend = GraphBackend(TARGET)
    outcome = []

    def run():
        try:
            backend.call('query', {'cypher': READ}, None)
        except DoorQueryFailure as exc:
            outcome.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(5)
    backend.cancel()
    worker.join(5)
    assert outcome and outcome[0].kind == KIND_TIMEOUT
    assert made[0].cancels == 1 and made[0].log[-1] == 'ROLLBACK'
    # The connection is kept: the next call runs on it
    assert backend.call('query', {'cypher': READ}, None)[0]['rows'] == [{'name': 'Ann'}]
    assert len(made) == 1


def test_cancel_with_nothing_running_does_nothing(connect):
    made = connect(('cypher(', [('"Ann"',)]))
    backend = GraphBackend(TARGET)
    backend.cancel()
    assert backend.call('query', {'cypher': READ}, None)[0]['rows'] == [{'name': 'Ann'}]
    backend.cancel()
    assert backend.call('query', {'cypher': READ}, None)[0]['rows'] == [{'name': 'Ann'}]
    assert len(made) == 1 and made[0].cancels == 0 and not made[0].closed


# ==== Parameters and values ==================================================


def test_params_bind_through_the_prepared_statement(connect):
    cypher = 'MATCH (n:Person) WHERE n.name = $name RETURN n'
    made = connect(('EXECUTE _rr_age_', [('{"id": 1, "label": "Person", "properties": {"name": "Ann"}}::vertex',)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'name': 'Ann'}}, None)
    assert body == {
        'columns': ['n'],
        'rows': [{'n': {'id': 1, 'label': 'Person', 'properties': {'name': 'Ann'}}}],
        'more': False,
    }
    log = made[0].ops()
    assert log[0] == READ_ONLY
    assert log[3].startswith('PREPARE _rr_age_') and '$1' in log[3]
    assert log[4].startswith('EXECUTE _rr_age_') and log[4].endswith('(%s::agtype)')
    assert log[5].startswith('DEALLOCATE _rr_age_')
    assert log[6] == 'COMMIT'
    # The value travels as the bound JSON document, never in the query text
    assert (log[4], ('{"name": "Ann"}',)) in made[0].calls
    assert not any('Ann' in s for s in log)


def test_a_tagged_param_decodes_and_meets_the_age_json_rule(connect):
    made = connect()
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call(
            'query', {'cypher': 'MATCH (n) WHERE n.blob = $blob RETURN n', 'params': {'blob': {'$bytes': 'AAE='}}}, None
        )
    assert info.value.kind == KIND_QUERY
    assert 'JSON' in str(info.value) and 'AAE=' not in str(info.value)
    assert made[0].ops() == []


def test_a_property_that_looks_like_a_tag_comes_back_as_that_object(connect):
    vertex = '{"id": 1, "label": "P", "properties": {"d": {"$date": "x"}, "e": {"$decimal": "1"}}}::vertex'
    connect(('cypher(', [(vertex,)]))
    body, _ = GraphBackend(TARGET).call('query', {'cypher': 'MATCH (n:P) RETURN n'}, None)
    (row,) = body['rows']
    assert row['n']['properties'] == {'d': {'$object': {'$date': 'x'}}, 'e': {'$object': {'$decimal': '1'}}}
    assert decode_value(row) == {
        'n': {'id': 1, 'label': 'P', 'properties': {'d': {'$date': 'x'}, 'e': {'$decimal': '1'}}}
    }


def test_values_come_back_as_the_node_reads_them(connect):
    # Plain agtype is JSON; a ::numeric is a float; an edge carries its ends; a path is a list of its entities
    edge = '{"id": 3, "label": "R", "end_id": 2, "start_id": 1, "properties": {}}::edge'
    vertex = '{"id": 1, "label": "P", "properties": {}}::vertex'
    connect(
        ('cypher(', [('[1, 2.5, "s", null, true, {"k": [1]}]', '12.50::numeric', edge, f'[{vertex}, {edge}]::path')])
    )
    body, _ = GraphBackend(TARGET).call('query', {'cypher': 'MATCH p = (a)-[r]->(b) RETURN 1 AS a, 2 AS b, r, p'}, None)
    (row,) = body['rows']
    assert row['a'] == [1, 2.5, 's', None, True, {'k': [1]}]
    assert row['b'] == 12.5
    assert row['r'] == {'id': 3, 'label': 'R', 'start_id': 1, 'end_id': 2, 'properties': {}}
    assert row['p'] == [{'id': 1, 'label': 'P', 'properties': {}}, row['r']]


def test_a_param_that_looks_like_a_tag_binds_as_that_object(connect):
    made = connect(('EXECUTE _rr_age_', []))
    GraphBackend(TARGET).call(
        'query', {'cypher': 'MATCH (n) WHERE n.d = $p RETURN n', 'params': {'p': {'$object': {'$decimal': '1'}}}}, None
    )
    execute = next(s for s in made[0].log if s.startswith('EXECUTE _rr_age_'))
    assert (execute, ('{"p": {"$decimal": "1"}}',)) in made[0].calls


def test_a_failed_execute_frees_its_prepared_statement_and_strips_the_echo(connect):
    cypher = 'MATCH (n:Person) WHERE n.name = $name RETURN n'
    made = connect(
        (
            'EXECUTE _rr_age_',
            FakePgError('invalid input syntax for type agtype\nLINE 1: EXECUTE x(\'{"name": "Ann"}\')'),
        ),
    )
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': cypher, 'params': {'name': 'Ann'}}, None)
    assert info.value.kind == KIND_QUERY
    assert str(info.value) == 'invalid input syntax for type agtype'
    log = made[0].ops()
    execute = next(i for i, s in enumerate(log) if s.startswith('EXECUTE _rr_age_'))
    assert log[execute + 1 :] == ['ROLLBACK', log[3].replace('PREPARE', 'DEALLOCATE').split('(')[0], 'ROLLBACK']
    assert 'COMMIT' not in log


def test_a_row_that_will_not_decode_frees_its_prepared_statement(connect):
    made = connect(('EXECUTE _rr_age_', [('{"bad"',)]))
    with pytest.raises(DoorQueryFailure):
        GraphBackend(TARGET).call(
            'query', {'cypher': 'MATCH (n:Person) WHERE n.name = $name RETURN n', 'params': {'name': 'Ann'}}, None
        )
    log = made[0].ops()
    execute = next(i for i, s in enumerate(log) if s.startswith('EXECUTE _rr_age_'))
    assert any(s.startswith('DEALLOCATE _rr_age_') for s in log[execute + 1 :])
    assert log[-1] == 'ROLLBACK' and 'COMMIT' not in log


def test_a_database_error_keeps_its_primary_sentence_only(connect):
    error = FakePgError(
        'syntax error at or near "x"\nLINE 1: SELECT secret', pgcode='42601', primary='syntax error at or near "x"'
    )
    made = connect(('cypher(', error))
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('query', {'cypher': READ}, None)
    assert str(info.value) == 'Error 42601: syntax error at or near "x"'
    assert 'secret' not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert made[0].log[-1] == 'ROLLBACK'


def test_a_lost_connection_is_replaced_on_the_next_call(connect):
    def drop(conn):
        conn.closed = 2
        return FakePgError('server closed the connection unexpectedly')

    made = connect(('cypher(', drop))
    backend = GraphBackend(TARGET)
    with pytest.raises(DoorQueryFailure):
        backend.call('query', {'cypher': READ}, None)
    backend.call('info', {}, None)
    assert len(made) == 2


# ==== explain ================================================================


def test_explain_runs_nothing_and_rolls_back(connect):
    made = connect(('EXPLAIN ', []))
    body, _ = GraphBackend(TARGET).call('explain', {'cypher': READ}, None)
    assert body == {'valid': True, 'error': None}
    plan = _plan(READ)
    assert made[0].ops() == [
        READ_ONLY,
        plan.statements[0],
        plan.statements[1],
        'EXPLAIN ' + plan.statements[2],
        'ROLLBACK',
    ]


def test_explain_answers_a_database_error_stripped(connect):
    made = connect(('EXPLAIN ', FakePgError('column "x" does not exist\nLINE 1: EXPLAIN SELECT secret')))
    body, _ = GraphBackend(TARGET).call('explain', {'cypher': READ}, None)
    assert body == {'valid': False, 'error': 'column "x" does not exist'}
    assert made[0].log[-1] == 'ROLLBACK' and 'COMMIT' not in made[0].ops()


@pytest.mark.parametrize('cypher', ['MATCH (n RETURN n', WRITE])
def test_explain_answers_a_translation_error_without_the_database(connect, cypher):
    made = connect()
    body, _ = GraphBackend(TARGET).call('explain', {'cypher': cypher}, None)
    assert body['valid'] is False and body['error']
    assert made[0].ops() == []


def test_an_explain_past_its_time_is_a_timeout_not_an_answer(connect):
    backend = GraphBackend(TARGET)

    def run_out(conn):
        backend._deadline = time.monotonic() - 1
        return FakePgError('canceling statement due to statement timeout', pgcode='57014')

    connect(('EXPLAIN ', run_out))
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('explain', {'cypher': READ}, None)
    assert info.value.kind == KIND_TIMEOUT


# ==== schema =================================================================

SCHEMA = {
    'nodes': {'Person': [['name', 'str']]},
    'edges': [{'type': 'KNOWS', 'start': 'Person', 'end': 'Company'}],
}


def _schema_rules(*extra):
    return (
        *extra,
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [('Person', 'v'), ('KNOWS', 'e')]),
        ('SELECT properties FROM', [('{"name": "Ann"}',)]),
        ('label(a)', [('"Person"', '"Company"')]),
    )


def _properties(count, *, key=lambda i: f'p{i}'):
    """One vertex's properties map as the sample's agtype text: ``count`` int properties."""
    return '{' + ', '.join(f'"{key(i)}": {i}' for i in range(count)) + '}'


def _sampled(text, *labels):
    """Schema rules whose every vertex label samples ``text``; no edge labels."""
    return (
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [(label, 'v') for label in labels or ('Person',)]),
        ('SELECT properties FROM', [(text,)]),
    )


def test_schema_reflects_nodes_and_edges(connect):
    made = connect(*_schema_rules())
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body == SCHEMA
    log = made[0].log
    assert 'SELECT properties FROM "rocketride"."Person" LIMIT 1' in log
    assert (
        'SELECT l.name, l.kind FROM ag_catalog.ag_label l JOIN ag_catalog.ag_graph g ON l.graph = g.graphid '
        "WHERE (g.name OPERATOR(pg_catalog.=) %s) AND (l.name OPERATOR(pg_catalog.!~~) '\\_ag\\_%%')",
        ('rocketride',),
    ) in made[0].calls
    edge = _plan('MATCH (a)-[r:KNOWS]->(b) RETURN label(a) AS s, label(b) AS e', limit=1)
    assert edge.statements[-1] in log
    assert 'ROLLBACK' not in log


def test_a_failed_label_listing_gives_an_empty_schema_that_is_not_cached(connect):
    made = connect((GRAPH_EXISTS, [(1,)]), (LABELS, FakePgError('permission denied for table ag_label')))
    backend = GraphBackend(TARGET)
    assert backend.call('schema', {}, None)[0] == {'nodes': {}, 'edges': []}
    before = len([s for s in made[0].log if LABELS in s])
    backend.call('schema', {}, None)
    assert len([s for s in made[0].log if LABELS in s]) == before + 1


def test_schema_is_cached_per_target_and_graph(connect):
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    assert backend.call('schema', {'graph': 'rocketride'}, None)[0] == SCHEMA
    assert len(made[0].log) == before
    # Another target has its own entry
    GraphBackend(OTHER).call('schema', {}, None)
    assert len(made) == 2 and len(made[1].log) > 2


def test_refresh_drops_the_entry(connect):
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    backend.call('schema', {'refresh': True}, None)
    assert len(made[0].log) > before


def test_a_write_drops_the_entry_and_a_read_keeps_it(connect):
    made = connect(*_schema_rules(('CREATE', None)))
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    backend.call('query', {'cypher': READ}, None)
    backend.call('schema', {}, None)
    assert not any(LABELS in s for s in made[0].log[before:])
    backend.call('query', {'cypher': WRITE, 'readOnly': False}, None)
    before = len(made[0].log)
    backend.call('schema', {}, None)
    assert any(LABELS in s for s in made[0].log[before:])


def test_an_entry_expires_after_sixty_seconds(connect, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(SCHEMAS, 'clock', lambda: now[0])
    made = connect(*_schema_rules())
    backend = GraphBackend(TARGET)
    backend.call('schema', {}, None)
    before = len(made[0].log)
    now[0] += 59.0
    backend.call('schema', {}, None)
    assert len(made[0].log) == before
    now[0] += 2.0
    backend.call('schema', {}, None)
    assert len(made[0].log) > before


def test_the_schema_cache_lets_the_least_recently_used_go_past_its_limit():
    cache = graph._SchemaCache(60.0, 2, clock=lambda: 0.0)
    cache.put(('t', 'a'), {'a': 1})
    cache.put(('t', 'b'), {'b': 1})
    assert cache.get(('t', 'a')) == {'a': 1}
    cache.put(('t', 'c'), {'c': 1})
    assert cache.get(('t', 'b')) is None and cache.get(('t', 'a')) == {'a': 1} and len(cache) == 2
    cache.drop(('t', 'a'))
    cache.clear()
    assert len(cache) == 0


def test_a_missing_graph_is_a_failure_and_not_cached(connect):
    made = connect((GRAPH_EXISTS, []))
    backend = GraphBackend(TARGET)
    for _ in range(2):
        with pytest.raises(DoorQueryFailure) as info:
            backend.call('schema', {'graph': 'g1'}, None)
        assert info.value.kind == KIND_QUERY and 'ensure' in str(info.value)
    assert sum(1 for s in made[0].log if s == GRAPH_EXISTS) == 2


def test_a_failed_sample_leaves_its_entry_empty(connect):
    connect(*_schema_rules(('SELECT properties FROM', FakePgError('permission denied for table Person'))))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body['nodes'] == {'Person': []}
    assert body['edges'] == SCHEMA['edges']


def test_a_failed_sample_is_logged_in_its_primary_sentence_alone(connect, caplog):
    error = FakePgError('permission denied for table Person\nDETAIL:  the row holds rr-secret-detail')
    connect(*_schema_rules(('SELECT properties FROM', error), ('label(a)', error)))
    with caplog.at_level('WARNING', logger='ai.doors.graph'):
        GraphBackend(TARGET).call('schema', {}, None)
    sampled = [record.getMessage() for record in caplog.records if 'cannot sample' in record.getMessage()]
    assert any('cannot sample label' in message for message in sampled)
    assert any('cannot sample edge' in message for message in sampled)
    assert all('rr-secret-detail' not in message for message in sampled)


def test_a_schema_cut_short_by_the_clock_is_a_timeout_not_an_empty_entry(connect):
    backend = GraphBackend(TARGET)

    def run_out(conn):
        backend._deadline = time.monotonic() - 1
        return FakePgError('canceling statement due to statement timeout', pgcode='57014')

    connect(*_schema_rules(('SELECT properties FROM', run_out)))
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('schema', {}, None)
    assert info.value.kind == KIND_TIMEOUT
    assert SCHEMAS.get((TARGET.key, 'rocketride')) is None


def test_a_non_identifier_edge_label_is_never_spliced(connect):
    made = connect(*_schema_rules((LABELS, [('weird label', 'e')])))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body == {'nodes': {}, 'edges': [{'type': 'weird label', 'start': '', 'end': ''}]}
    assert not any('weird' in s for s in made[0].log)


def test_a_wide_label_lists_at_most_the_cap_and_the_reply_says_it_was_cut(connect):
    connect(*_sampled(_properties(100_000), 'Wide'))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body['nodes']['Wide'] == [[f'p{i}', 'int'] for i in range(graph.SCHEMA_PROPERTY_LIMIT)]
    assert body['more'] is True
    assert body['propertyCounts'] == {'Wide': 100_000}
    assert SCHEMAS.get((TARGET.key, 'rocketride')) == body


def test_a_schema_lists_at_most_its_pair_cap_in_all_and_each_cut_label_keeps_its_count(connect):
    full = graph.SCHEMA_PAIR_LIMIT // graph.SCHEMA_PROPERTY_LIMIT
    labels = [f'L{i}' for i in range(full + 3)]
    connect(*_sampled(_properties(graph.SCHEMA_PROPERTY_LIMIT), *labels))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert sum(len(pairs) for pairs in body['nodes'].values()) == graph.SCHEMA_PAIR_LIMIT
    assert all(len(body['nodes'][label]) == graph.SCHEMA_PROPERTY_LIMIT for label in labels[:full])
    assert body['more'] is True
    assert body['propertyCounts'] == {label: graph.SCHEMA_PROPERTY_LIMIT for label in labels[full:]}


def test_a_property_name_over_the_key_cap_is_not_listed_and_the_cut_is_told(connect):
    long_name = 'n' * (graph.SCHEMA_KEY_CHARS + 1)
    connect(*_sampled(_properties(2, key=lambda i: long_name if i else 'name')))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert body['nodes'] == {'Person': [['name', 'int']]}
    assert body['more'] is True and body['propertyCounts'] == {'Person': 2}


def test_a_schema_within_every_cap_carries_no_cut_keys(connect):
    connect(*_sampled(_properties(graph.SCHEMA_PROPERTY_LIMIT)))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert set(body) == {'nodes', 'edges'}
    assert len(body['nodes']['Person']) == graph.SCHEMA_PROPERTY_LIMIT


def test_a_schema_over_the_reply_cap_is_an_overflow_and_not_cached(connect, monkeypatch):
    connect(*_sampled(_properties(200)))
    monkeypatch.setattr(graph, 'MAX_REPLY_BYTES', 1000)
    with pytest.raises(DoorQueryFailure) as info:
        GraphBackend(TARGET).call('schema', {}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert SCHEMAS.get((TARGET.key, 'rocketride')) is None


def test_vertex_labels_past_the_label_cap_are_told_with_their_full_count(connect, monkeypatch):
    monkeypatch.setattr(graph, 'SCHEMA_LABEL_LIMIT', 3)
    labels = [f'L{i}' for i in range(5)]
    connect(*_sampled(_properties(1), *labels))
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert list(body['nodes']) == labels[:3]
    assert body['more'] is True
    assert body['labelCounts'] == {'nodes': 5}
    assert 'propertyCounts' not in body


def test_edge_labels_past_the_relationship_cap_are_told_with_their_full_count(connect, monkeypatch):
    monkeypatch.setattr(graph, 'SCHEMA_REL_LIMIT', 2)
    monkeypatch.setattr(GraphBackend, '_sample_edge_endpoints', lambda self, graph_name, etype: ('A', 'B'))
    connect(
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [('Person', 'v')] + [(f'E{i}', 'e') for i in range(4)]),
        ('SELECT properties FROM', [(_properties(1),)]),
    )
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert [edge['type'] for edge in body['edges']] == ['E0', 'E1']
    assert body['more'] is True
    assert body['labelCounts'] == {'edges': 4}


def test_labels_within_both_label_caps_carry_no_label_counts(connect, monkeypatch):
    monkeypatch.setattr(GraphBackend, '_sample_edge_endpoints', lambda self, graph_name, etype: ('A', 'B'))
    connect(
        (GRAPH_EXISTS, [(1,)]),
        (LABELS, [('Person', 'v'), ('KNOWS', 'e')]),
        ('SELECT properties FROM', [(_properties(1),)]),
    )
    body, _ = GraphBackend(TARGET).call('schema', {}, None)
    assert set(body) == {'nodes', 'edges'}


# ==== close ==================================================================


def test_close_is_idempotent_and_never_raises(connect):
    made = connect()
    backend = GraphBackend(TARGET)
    backend.close()
    backend.call('info', {}, None)
    made[0].fail_close = True
    backend.close()
    backend.close()
    assert made[0].closed
    assert made[0].log[-2:] == ['ROLLBACK', 'CLOSE']
    # A call after close opens a new connection
    backend.call('info', {}, None)
    assert len(made) == 2


# ==== Live: a real PostgreSQL with Apache AGE ================================


@pytest.fixture
def live_age():
    """A graph backend on ``RR_TEST_PG_DSN`` and a fresh graph; skipped without it or without Apache AGE."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the graph door against a live PostgreSQL server')
    psycopg2 = pytest.importorskip('psycopg2')
    admin = psycopg2.connect(libpq_url(dsn))
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'age'")
        row = cur.fetchone()
    if row is None:
        admin.close()
        pytest.skip('The live PostgreSQL server has no Apache AGE extension')
    name = f'rr_live_{uuid4().hex[:12]}'
    backend = GraphBackend(
        Target(key=f'live:{name}', kind='org', owner_id='org-1', org_id='org-1', dialect='postgresql', url=dsn)
    )
    backend.call('ensure', {'graph': name}, None)
    try:
        yield backend, name
    finally:
        backend.close()
        with admin.cursor() as cur:
            cur.execute('SELECT ag_catalog.drop_graph(%s, true)', (name,))
        admin.close()


#: Every kind of agtype value a RETURN gives, without and with $params
LIVE_SHAPES = [
    ('MATCH (n:P) RETURN n ORDER BY n.k', 'MATCH (n:P) WHERE n.k >= $lo RETURN n ORDER BY n.k'),
    ('MATCH ()-[r:R]->() RETURN r', 'MATCH ()-[r:R]->() WHERE r.w >= $lo RETURN r'),
    ('MATCH p = ()-[:R]->() RETURN p', 'MATCH p = (a)-[:R]->() WHERE a.k >= $lo RETURN p'),
    ('MATCH (n:P) RETURN collect(n) AS ns', 'MATCH (n:P) WHERE n.k >= $lo RETURN collect(n) AS ns'),
    ('MATCH (n:P) RETURN n.k AS k ORDER BY n.k', 'MATCH (n:P) WHERE n.k >= $lo RETURN n.k AS k ORDER BY n.k'),
]


@pytest.mark.parametrize('plain, with_params', LIVE_SHAPES, ids=['vertex', 'edge', 'path', 'collect', 'scalar'])
def test_live_age_answers_every_agtype_value_on_both_paths(live_age, plain, with_params):
    backend, name = live_age
    backend.call(
        'query', {'graph': name, 'cypher': 'CREATE (:P {k: 1})-[:R {w: 2}]->(:P {k: 2})', 'readOnly': False}, None
    )
    plain_body, _ = backend.call('query', {'graph': name, 'cypher': plain}, None)
    params_body, _ = backend.call('query', {'graph': name, 'cypher': with_params, 'params': {'lo': 0}}, None)
    assert plain_body['rows'] and plain_body['rows'] == params_body['rows']
    schema, _ = backend.call('schema', {'graph': name}, None)
    assert schema['nodes'] == {'P': [['k', 'int']]}
    assert schema['edges'] == [{'type': 'R', 'start': 'P', 'end': 'P'}]


def test_live_age_a_result_over_the_reply_cap_is_an_overflow(live_age):
    backend, name = live_age
    started = time.perf_counter()
    with pytest.raises(DoorQueryFailure) as info:
        backend.call('query', {'graph': name, 'cypher': 'UNWIND range(1, 1000000) AS i RETURN collect(i) AS c'}, None)
    assert info.value.kind == KIND_OVERFLOW
    assert time.perf_counter() - started < graph.OPERATION_SECONDS
    # The handle is still good
    body, _ = backend.call('query', {'graph': name, 'cypher': 'RETURN 3 AS n'}, None)
    assert body['rows'] == [{'n': 3}]


def test_live_age_a_statement_past_its_timeout_is_a_timeout(live_age):
    backend, name = live_age
    with pytest.raises(DoorQueryFailure) as info:
        backend.call(
            'query',
            {'graph': name, 'cypher': 'UNWIND range(1, 100000000) AS i WITH i WHERE i < 0 RETURN i', 'timeout': 0.5},
            None,
        )
    assert info.value.kind == KIND_TIMEOUT
