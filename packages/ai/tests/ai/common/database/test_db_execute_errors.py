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


"""Tests for execute()'s error reporting, refresh_schema and the insert lane.

Every test runs on SQLite through the real ``DatabaseGlobalBase`` and
``DatabaseInstanceBase`` code; only the fields ``beginGlobal`` sets are filled
in by hand. Kept apart from ``test_db_base.py``.
"""

from __future__ import annotations

import re
import threading

import pytest
from sqlalchemy import MetaData, Table as SQLTable, Text, create_engine, event, insert
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.exc import DBAPIError, NoSuchTableError, SAWarning
from sqlalchemy.pool import StaticPool

import ai.common.database.db_global_base as db_global_base_module
from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.db_instance_base import DatabaseInstanceBase, _format_table, _isDbFailure

# SQLAlchemy's statement echo, which no caller-facing message may carry.
_ECHO = ('[SQL:', '[parameters:', 'sqlalche.me')


# ---------------------------------------------------------------------------
# Concrete subclasses, builders and fixtures
# ---------------------------------------------------------------------------


class _TestableGlobal(DatabaseGlobalBase):
    """Concrete DatabaseGlobalBase that knows how to build a SQLite URL."""

    def _connection_params(self, config):
        return dict(config)

    def _build_connection_url(self, params):
        return 'sqlite:///:memory:'


class _TestableInstance(DatabaseInstanceBase):
    """Concrete DatabaseInstanceBase that satisfies the two abstract methods."""

    def _db_display_name(self):
        return 'TestDB'

    def _db_dialect(self):
        return 'testdb'


def _make_instance(engine):
    """Build an instance over ``engine`` as beginGlobal leaves it for an empty database."""
    iglobal = _TestableGlobal.__new__(_TestableGlobal)
    iglobal.engine = engine
    iglobal.schema = {}
    iglobal.db_schema = {}
    iglobal.database = 'main'
    iglobal.allow_execute = True
    iglobal.max_execute_rows = 1000
    # beginGlobal gives every node its own lock; the concurrency tests rely on that.
    iglobal.reflect_lock = threading.Lock()

    inst = _TestableInstance.__new__(_TestableInstance)
    inst.IGlobal = iglobal
    return inst


def _second_pipe(inst):
    """Another pipe's instance on the same IGlobal: it shares only the lock and the column map."""
    other = _TestableInstance.__new__(_TestableInstance)
    other.IGlobal = inst.IGlobal
    return other


def _table_schema(iglobal, table):
    """Reflect ``table`` through ``_getTableSchema`` on a connection opened for it."""
    with iglobal.engine.connect() as conn:
        return iglobal._getTableSchema(conn, table)


def _column_map(iglobal, table):
    """The insert lane's column map for ``table``, in the shape beginGlobal stores."""
    return {name: (col_type, '') for name, col_type in _table_schema(iglobal, table)}


def _create_and_reflect(instance, ddl):
    """Create the configured table with ``ddl`` and load its column map; returns the IGlobal."""
    iglobal = instance.IGlobal
    iglobal.table = ddl.split()[2]  # CREATE TABLE <name> (...)
    instance.execute({'sql': ddl})
    iglobal.schema = _column_map(iglobal, iglobal.table)
    return iglobal


def _thread(errors, fn, *args):
    """A thread running ``fn(*args)`` that records whatever escapes it in ``errors``."""

    def _run():
        try:
            fn(*args)
        except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
            errors.append(exc)

    return threading.Thread(target=_run)


def _join(*threads):
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)


@pytest.fixture
def instance():
    """In-memory SQLite; the default pool keeps one connection per thread, so DDL is visible."""
    inst = _make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


@pytest.fixture
def file_instance(tmp_path):
    """File-backed SQLite: one connection per thread, one set of tables for all of them."""
    engine = create_engine(f'sqlite:///{tmp_path / "test.db"}', connect_args={'check_same_thread': False})
    yield _make_instance(engine)
    engine.dispose()


@pytest.fixture
def shared_instance():
    """In-memory SQLite pinned to one connection, so every thread sees the same database."""
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    yield _make_instance(engine)
    engine.dispose()


# ---------------------------------------------------------------------------
# execute() error text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'setup, call, exact, present, absent',
    [
        pytest.param(
            None,
            {'sql': 'SELECT * FROM no_such_table'},
            None,
            ('no_such_table', 'no such table'),
            (),
            id='names-the-missing-table',
        ),
        pytest.param(
            'CREATE TABLE widgets (id INTEGER PRIMARY KEY)',
            {'sql': 'SELECT no_such_column FROM widgets'},
            None,
            ('no_such_column',),
            (),
            id='names-the-offending-column',
        ),
        pytest.param(
            None,
            {'sql': 'THIS IS NOT SQL'},
            None,
            (),
            ('check server logs',),
            id='does-not-point-at-server-logs',
        ),
        pytest.param(
            'CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)',
            {'sql': 'SELECT no_such_column FROM users WHERE email = $1', 'params': ['ada@example.com']},
            'SQL execution failed: no such column: no_such_column',
            (),
            ('ada@example.com', *_ECHO),
            id='no-statement-or-parameter-echo',
        ),
        # The driver's own sentence may quote the fragment it stopped on; only the echo tail is cut.
        pytest.param(
            'CREATE TABLE widgets (label TEXT)',
            {'sql': "INSERT INTO widgets VALUES 'hunter2'"},
            'SQL execution failed: near "\'hunter2\'": syntax error',
            ('hunter2',),
            _ECHO,
            id='primary-sentence-verbatim',
        ),
    ],
)
def test_execute_error_text(instance, setup, call, exact, present, absent):
    """A failed statement raises with the driver's message and without SQLAlchemy's echo."""
    if setup:
        instance.execute({'sql': setup})

    with pytest.raises(RuntimeError) as excinfo:
        instance.execute(call)

    message = str(excinfo.value)
    assert message.startswith('SQL execution failed: ')
    if exact is not None:
        assert message == exact
    for text in present:
        assert text in message
    for text in absent:
        assert text not in message


def test_execute_returns_rows_on_success(instance):
    assert instance.execute({'sql': 'SELECT 1 AS one'}) == {'rows': [{'one': 1}], 'affected_rows': 0}


def test_execute_still_refuses_when_the_gate_is_off(instance):
    instance.IGlobal.allow_execute = False
    with pytest.raises(ValueError, match='allow_execute'):
        instance.execute({'sql': 'SELECT 1'})


def test_execute_raw_query_returns_a_dict_for_ddl_and_select(instance):
    """_executeRawQuery returns the shaped dict or raises; never None."""
    ddl = instance._executeRawQuery('CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)')
    assert isinstance(ddl, dict)
    assert set(ddl) == {'rows', 'affected_rows'}

    select = instance._executeRawQuery('SELECT label FROM widgets')
    assert isinstance(select, dict)
    assert select == {'rows': [], 'affected_rows': 0}


# ---------------------------------------------------------------------------
# _validateQuery's error text on the ungated get_sql / get_data lanes
# ---------------------------------------------------------------------------

_SECRET_QUERY = "SELECT secret FROM no_such_table WHERE token = 'hunter2'"


def _always_generates(query):
    """Stub _buildSQLQueryOnce with an LLM that keeps proposing one query."""

    def _once(self, question_text, *, limit=250, previous_sql=None, error=None):
        return {'isValid': True, 'query': query}

    return _once


def test_validate_query_reports_the_driver_message_without_the_statement_echo(instance):
    with instance.IGlobal.engine.connect() as conn:
        ok, message = instance.IGlobal._validateQuery(conn, _SECRET_QUERY)

    assert ok is False
    assert 'no such table' in message.lower()
    for text in (*_ECHO, 'hunter2'):
        assert text not in message


def test_validate_query_accepts_a_statement_the_database_can_plan(instance):
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})

    with instance.IGlobal.engine.connect() as conn:
        assert instance.IGlobal._validateQuery(conn, 'SELECT id FROM widgets') == (True, '')


@pytest.mark.parametrize('lane', ['get_sql', 'get_data'])
def test_rejection_carries_no_statement_echo(instance, monkeypatch, lane):
    """Neither lane consults allow_execute, so it is off here; the rejection must still be formatted."""
    instance.IGlobal.allow_execute = False
    instance.IGlobal.max_validation_attempts = 1
    monkeypatch.setattr(_TestableInstance, '_buildSQLQueryOnce', _always_generates(_SECRET_QUERY))

    result = getattr(instance, lane)({'question': 'show me the secrets'})

    assert result['valid'] is False
    assert 'no such table' in result['error'].lower()
    for text in ('[SQL:', '[parameters:', 'hunter2'):
        assert text not in result['error']


# ---------------------------------------------------------------------------
# _isDbFailure and _format_table
# ---------------------------------------------------------------------------


def _clickhouse_style_error():
    """clickhouse-sqlalchemy's shape: a plain Exception carrying ``.orig``."""

    class _DatabaseException(Exception):
        pass

    exc = _DatabaseException('Code: 47.')
    exc.orig = Exception('Code: 47.')
    return exc


@pytest.mark.parametrize(
    'exc, expected',
    [
        pytest.param(NoSuchTableError('widgets'), True, id='sqlalchemy-error'),
        pytest.param(
            DBAPIError.instance(
                'INSERT INTO t (v) VALUES (%(b1)s)', {'b1': 'x'}, Exception('boom'), dbapi_base_err=Exception
            ),
            True,
            id='dbapi-error',
        ),
        pytest.param(_clickhouse_style_error(), True, id='clickhouse-orig'),
        # The max_execute_rows overflow must stay a re-raise.
        pytest.param(RuntimeError('EXECUTE query exceeded max_execute_rows=1000'), False, id='row-limit-overflow'),
        pytest.param(KeyError('table'), False, id='key-error'),
        pytest.param(ValueError('bad params'), False, id='value-error'),
    ],
)
def test_is_db_failure(exc, expected):
    assert _isDbFailure(exc) is expected


_FK = {'columns': ['maker_id'], 'referred_table': 'makers', 'referred_columns': ['id']}


@pytest.mark.parametrize(
    'reflected, expected',
    [
        pytest.param(
            {'columns': [('id', 'INTEGER'), ('maker_id', 'INTEGER')], 'primary_key': ['id'], 'foreign_keys': [_FK]},
            {
                'columns': [{'column': 'id', 'type': 'INTEGER'}, {'column': 'maker_id', 'type': 'INTEGER'}],
                'primary_key': ['id'],
                'foreign_keys': [_FK],
            },
            id='full',
        ),
        pytest.param(
            {'columns': [('label', 'TEXT')], 'primary_key': [], 'foreign_keys': []},
            {'columns': [{'column': 'label', 'type': 'TEXT'}]},
            id='empty-keys-omitted',
        ),
        pytest.param(
            {'columns': [('label', 'TEXT')]},
            {'columns': [{'column': 'label', 'type': 'TEXT'}]},
            id='missing-keys-omitted',
        ),
        pytest.param({'columns': []}, {'columns': []}, id='no-columns'),
    ],
)
def test_format_table(reflected, expected):
    """The per-table shape get_schema and refresh_schema share."""
    assert _format_table(reflected) == expected


# ---------------------------------------------------------------------------
# refresh_schema
# ---------------------------------------------------------------------------


def test_refresh_schema_sees_a_table_created_after_startup(instance):
    """get_schema serves the task-start snapshot; refresh_schema re-reflects and replaces it."""
    assert instance.get_schema({}) == {'database': 'main', 'tables': {}}

    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    assert instance.get_schema({})['tables'] == {}

    refreshed = instance.refresh_schema({})
    assert refreshed['database'] == 'main'
    assert [c['column'] for c in refreshed['tables']['widgets']['columns']] == ['id', 'label']
    assert refreshed['tables']['widgets']['primary_key'] == ['id']
    assert instance.get_schema({'table': 'widgets'})['tables']['widgets'] == refreshed['tables']['widgets']


def test_refresh_schema_reports_a_utc_timestamp(instance):
    refreshed_at = instance.refresh_schema({})['refreshed_at']
    assert re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+00:00$', refreshed_at)


def test_refresh_schema_matches_get_schema_shape(instance):
    """Apart from refreshed_at the payloads match, primary and foreign keys included."""
    instance.execute({'sql': 'CREATE TABLE makers (id INTEGER PRIMARY KEY, name TEXT)'})
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, maker_id INTEGER REFERENCES makers (id))'})
    refreshed = instance.refresh_schema({})

    assert refreshed.pop('refreshed_at')
    assert refreshed == instance.get_schema({})
    assert refreshed['tables']['widgets']['primary_key'] == ['id']
    assert refreshed['tables']['widgets']['foreign_keys'] == [_FK]


@pytest.mark.parametrize('args', [None, {}, {'unexpected': 1}], ids=['none', 'empty', 'unexpected-key'])
def test_refresh_schema_ignores_its_input(instance, args):
    assert 'tables' in instance.refresh_schema(args)


def test_refresh_schema_drops_a_table_that_no_longer_exists(instance):
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    assert 'widgets' in instance.refresh_schema({})['tables']

    instance.execute({'sql': 'DROP TABLE widgets'})
    assert instance.refresh_schema({})['tables'] == {}


def test_concurrent_refresh_schema_calls_all_succeed(shared_instance):
    shared_instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    results: list[dict] = []
    errors: list[BaseException] = []

    threads = [_thread(errors, lambda: results.append(shared_instance.refresh_schema({}))) for _ in range(4)]
    for thread in threads:
        thread.start()
    _join(*threads)

    assert errors == []
    assert len(results) == 4
    assert all('widgets' in result['tables'] for result in results)


class _FakeReflectionError(Exception):
    """Stand-in for the DBAPI error a driver raises while reflecting a table."""


def _patch_inspector(monkeypatch, columns_hook, extra_tables=()):
    """Route ``inspect()`` through a proxy whose ``get_columns`` calls ``columns_hook(name)`` first."""
    real_inspect = db_global_base_module.inspect

    class _Inspector:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def get_table_names(self, *args, **kwargs):
            return [*self._inner.get_table_names(*args, **kwargs), *extra_tables]

        def get_columns(self, name, *args, **kwargs):
            columns_hook(name)
            return self._inner.get_columns(name, *args, **kwargs)

    monkeypatch.setattr(db_global_base_module, 'inspect', lambda engine: _Inspector(real_inspect(engine)))


def _reflection_that_fails_on(monkeypatch, table_name):
    """Make ``get_columns(table_name)`` raise a wrapped driver error, part-way through the walk."""

    def _hook(name):
        if name == table_name:
            orig = _FakeReflectionError(f'permission denied for table {name}')
            raise DBAPIError.instance(f'PRAGMA table_info("{name}")', {}, orig, dbapi_base_err=Exception)

    _patch_inspector(monkeypatch, _hook)


def test_refresh_schema_reports_a_failed_reflection_with_the_driver_message(instance, monkeypatch):
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    _reflection_that_fails_on(monkeypatch, 'widgets')

    with pytest.raises(RuntimeError) as excinfo:
        instance.refresh_schema({})

    message = str(excinfo.value)
    assert message.startswith('Schema refresh failed: ')
    assert 'permission denied for table widgets' in message
    assert '[SQL:' not in message
    assert 'PRAGMA' not in message


def test_refresh_schema_names_a_table_dropped_mid_walk(instance, monkeypatch):
    """NoSuchTableError carries only the name, so the message is written for it."""
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    instance.refresh_schema({})
    db_schema_before = dict(instance.IGlobal.db_schema)

    def _hook(name):
        if name == 'ghost':
            raise NoSuchTableError('ghost')

    _patch_inspector(monkeypatch, _hook, extra_tables=('ghost',))

    with pytest.raises(RuntimeError) as excinfo:
        instance.refresh_schema({})

    assert str(excinfo.value) == 'Schema refresh failed: table "ghost" disappeared while it was being reflected'
    assert instance.IGlobal.db_schema == db_schema_before


def test_a_failed_refresh_leaves_both_caches_exactly_as_they_were(instance, monkeypatch):
    """Publish all or nothing: neither db_schema nor the column map moves on failure."""
    iglobal = _create_and_reflect(instance, 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)')
    instance.refresh_schema({})
    db_schema_before = dict(iglobal.db_schema)
    schema_before = dict(iglobal.schema)

    instance.execute({'sql': 'CREATE TABLE gadgets (id INTEGER PRIMARY KEY)'})
    _reflection_that_fails_on(monkeypatch, 'widgets')

    with pytest.raises(RuntimeError):
        instance.refresh_schema({})

    assert iglobal.db_schema == db_schema_before
    assert 'gadgets' not in iglobal.db_schema
    assert iglobal.schema == schema_before


def test_refresh_schema_releases_the_lock_when_the_reflection_fails(instance, monkeypatch):
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    _reflection_that_fails_on(monkeypatch, 'widgets')

    with pytest.raises(RuntimeError):
        instance.refresh_schema({})

    assert instance.IGlobal.reflect_lock.acquire(timeout=5)
    instance.IGlobal.reflect_lock.release()

    monkeypatch.undo()
    assert 'widgets' in instance.refresh_schema({})['tables']


def test_a_global_that_never_ran_begin_global_names_the_missing_lock(instance):
    """reflect_lock = None fails with a sentence on both the insert and refresh paths."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    iglobal.reflect_lock = None

    with pytest.raises(RuntimeError) as insert_error:
        instance._insertData([{'label': 'a', 'size': 7}])
    with pytest.raises(RuntimeError) as refresh_error:
        instance.refresh_schema({})

    for excinfo in (insert_error, refresh_error):
        assert str(excinfo.value) == 'reflect_lock is created in beginGlobal; this global never ran it'


def test_refresh_schema_rebuilds_the_insert_lane_column_map(instance):
    """The column map is rebuilt from the walk (not emptied), so a new column is inserted."""
    iglobal = _create_and_reflect(instance, 'CREATE TABLE widgets (label TEXT)')
    assert set(iglobal.schema) == {'label'}

    instance.execute({'sql': 'ALTER TABLE widgets ADD COLUMN size INTEGER'})
    instance.refresh_schema({})

    assert iglobal.schema == _column_map(iglobal, 'widgets')
    assert set(iglobal.schema) == {'label', 'size'}

    instance._insertData([{'label': 'a', 'size': 7}])

    assert instance.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'a', 'size': 7}]
    assert set(iglobal.schema) == {'label', 'size'}


def test_an_insert_after_a_refresh_does_not_reflect_the_table_again(instance, monkeypatch):
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    instance.refresh_schema({})

    calls: list[str] = []
    real_get_table_schema = type(iglobal)._getTableSchema

    def _spy(self, conn, table):
        calls.append(table)
        return real_get_table_schema(self, conn, table)

    monkeypatch.setattr(type(iglobal), '_getTableSchema', _spy)

    instance._insertData([{'label': 'a'}])

    assert calls == []
    assert instance.execute({'sql': 'SELECT label FROM widgets'})['rows'] == [{'label': 'a'}]


def test_insert_lane_drops_a_new_column_without_a_refresh(instance):
    """Why the rebuild is needed: the stale map still has only ``label``."""
    _create_and_reflect(instance, 'CREATE TABLE widgets (label TEXT)')

    instance.execute({'sql': 'ALTER TABLE widgets ADD COLUMN size INTEGER'})
    instance._insertData([{'label': 'a', 'size': 7}])

    assert instance.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'a', 'size': None}]


def test_refresh_schema_empties_the_column_map_when_the_table_is_gone(instance):
    iglobal = _create_and_reflect(instance, 'CREATE TABLE widgets (label TEXT)')

    instance.execute({'sql': 'DROP TABLE widgets'})
    instance.refresh_schema({})

    assert iglobal.schema == {}


def test_insert_follows_a_column_added_and_then_dropped(instance):
    _create_and_reflect(instance, 'CREATE TABLE widgets (label TEXT)')

    instance.execute({'sql': 'ALTER TABLE widgets ADD COLUMN size INTEGER'})
    instance.refresh_schema({})
    assert _compiled_insert_columns(instance, [{'label': 'a', 'size': 7}]) == ['label', 'size']
    assert instance.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'a', 'size': 7}]

    instance.execute({'sql': 'ALTER TABLE widgets DROP COLUMN size'})
    instance.refresh_schema({})
    assert _compiled_insert_columns(instance, [{'label': 'b', 'size': 7}]) == ['label']
    assert instance.execute({'sql': 'SELECT label FROM widgets ORDER BY label'})['rows'] == [
        {'label': 'a'},
        {'label': 'b'},
    ]


# ---------------------------------------------------------------------------
# The column map under concurrency
# ---------------------------------------------------------------------------


class _PausingInspector:
    """Inspector proxy whose first armed ``get_columns`` walk pauses (or fails) at its second column."""

    def __init__(self, inner, *, entered, release, armed, fail_after=None):
        self._inner = inner
        self._entered = entered
        self._release = release
        self._armed = armed
        self._fail_after = fail_after

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_columns(self, table, *args, **kwargs):
        columns = self._inner.get_columns(table, *args, **kwargs)
        if not self._armed.is_set():
            return columns
        self._armed.clear()  # one walk only
        return self._pause_midway(columns)

    def _pause_midway(self, columns):
        for index, column in enumerate(columns):
            if index == 1:
                self._entered.set()
                assert self._release.wait(timeout=10), 'the paused rebuild was never released'
                if self._fail_after:
                    raise RuntimeError('reflection failed midway')
            yield column


def _install_pausing_inspector(monkeypatch, *, fail=False):
    """Arm one pausing walk; returns its ``(entered, release)`` events. ``fail`` fails it at once."""
    entered, release, armed = threading.Event(), threading.Event(), threading.Event()
    armed.set()
    if fail:
        release.set()
    real_inspect = db_global_base_module.inspect

    def _inspect(target):
        return _PausingInspector(real_inspect(target), entered=entered, release=release, armed=armed, fail_after=fail)

    monkeypatch.setattr(db_global_base_module, 'inspect', _inspect)
    return entered, release


def test_a_concurrent_insert_waits_for_the_schema_rebuild(file_instance, monkeypatch):
    """A second pipe's insert waits on the shared lock while the first rebuilds the empty map."""
    inst = file_instance
    other = _second_pipe(inst)
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    iglobal.schema = {}  # the state refresh_schema leaves behind

    entered, release = _install_pausing_inspector(monkeypatch)
    reached_table_check = threading.Event()
    errors: list[BaseException] = []

    def _read():
        reached_table_check.set()
        other._insertData([{'label': 'b', 'size': 2}])

    rebuilder = _thread(errors, inst._insertData, [{'label': 'a', 'size': 1}])
    rebuilder.start()
    assert entered.wait(timeout=10), 'the rebuild never started'

    reader = _thread(errors, _read)
    reader.start()
    assert reached_table_check.wait(timeout=10)
    reader.join(timeout=0.5)  # under the lock the reader cannot finish yet
    release.set()

    _join(rebuilder, reader)
    assert errors == []
    assert set(iglobal.schema) == {'label', 'size'}
    rows = inst.execute({'sql': 'SELECT label, size FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'a', 'size': 1}, {'label': 'b', 'size': 2}]


def test_refresh_schema_overlapping_a_rebuild_is_safe(file_instance, monkeypatch):
    inst = file_instance
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    iglobal.schema = {}

    entered, release = _install_pausing_inspector(monkeypatch)
    errors: list[BaseException] = []

    rebuilder = _thread(errors, inst._insertData, [{'label': 'a', 'size': 1}])
    rebuilder.start()
    assert entered.wait(timeout=10), 'the rebuild never started'

    refresher = _thread(errors, inst.refresh_schema, {})
    refresher.start()
    refresher.join(timeout=0.5)
    release.set()

    _join(rebuilder, refresher)
    assert errors == []

    # Whichever finished last, the next insert sees every column.
    inst._insertData([{'label': 'b', 'size': 2}])
    assert set(iglobal.schema) == {'label', 'size'}
    rows = inst.execute({'sql': 'SELECT label, size FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'a', 'size': 1}, {'label': 'b', 'size': 2}]


def test_a_refresh_does_not_block_another_nodes_insert(tmp_path, monkeypatch):
    """Two nodes share no lock: B's insert finishes while A's refresh is paused mid-walk."""
    engine_a = create_engine(f'sqlite:///{tmp_path / "a.db"}', connect_args={'check_same_thread': False})
    engine_b = create_engine(f'sqlite:///{tmp_path / "b.db"}', connect_args={'check_same_thread': False})
    inst_a = _make_instance(engine_a)
    inst_b = _make_instance(engine_b)
    try:
        for inst in (inst_a, inst_b):
            inst.IGlobal.table = 'widgets'
            inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
        inst_b.IGlobal.schema = {}  # force the locked rebuild, the contended path

        entered, release = _install_pausing_inspector(monkeypatch)
        errors: list[BaseException] = []

        refresher = _thread(errors, inst_a.refresh_schema, {})
        refresher.start()
        assert entered.wait(timeout=10), 'the refresh never reached the column walk'

        inserter = _thread(errors, inst_b._insertData, [{'label': 'b', 'size': 2}])
        inserter.start()
        # Inside the paused walk's own 10s timeout, so A still holds its lock either way.
        inserter.join(timeout=5)
        insert_finished = not inserter.is_alive()

        release.set()
        _join(refresher, inserter)
        assert insert_finished, "the second node's insert waited for the first node's refresh"
        assert errors == []

        assert set(inst_b.IGlobal.schema) == {'label', 'size'}
        assert inst_b.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'b', 'size': 2}]
    finally:
        engine_a.dispose()
        engine_b.dispose()


def test_a_failed_rebuild_leaves_no_partial_column_map(file_instance, monkeypatch):
    inst = file_instance
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER, colour TEXT)'})
    iglobal.schema = {}
    _install_pausing_inspector(monkeypatch, fail=True)

    with pytest.raises(RuntimeError, match='schema could not be retrieved'):
        inst._insertData([{'label': 'a', 'size': 1, 'colour': 'red'}])

    assert iglobal.schema == {}
    assert iglobal.reflect_lock.acquire(blocking=False)
    iglobal.reflect_lock.release()


def test_a_concurrent_insert_waits_for_the_auto_created_column_map(file_instance, monkeypatch):
    """Auto-create builds the map whole and publishes it after commit; a second batch never sees part of it."""
    inst = file_instance
    other = _second_pipe(inst)
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'

    entered, release = threading.Event(), threading.Event()
    calls = {'n': 0}

    class _PausingText(Text):
        """A Text type whose str() blocks once, on the second column of the fill loop."""

        def __str__(self):
            calls['n'] += 1
            if calls['n'] == 2 and not entered.is_set():
                entered.set()
                assert release.wait(timeout=10), 'the paused fill loop was never released'
            return 'TEXT'

    monkeypatch.setattr(db_global_base_module.DatabaseGlobalBase, '_inferColumnType', lambda self, value: _PausingText)
    errors: list[BaseException] = []

    creator = _thread(errors, inst._insertData, [{'label': 'a', 'size': 'one', 'colour': 'red'}])
    creator.start()
    assert entered.wait(timeout=10), 'the auto-create never reached its fill loop'
    assert iglobal.schema == {}

    reader = _thread(errors, other._insertData, [{'label': 'b', 'size': 'two', 'colour': 'blue'}])
    reader.start()
    reader.join(timeout=0.5)  # under the lock the reader cannot finish yet
    release.set()

    _join(creator, reader)
    assert errors == []
    rows = inst.execute({'sql': 'SELECT label, size, colour FROM widgets ORDER BY label'})['rows']
    assert rows == [
        {'label': 'a', 'size': 'one', 'colour': 'red'},
        {'label': 'b', 'size': 'two', 'colour': 'blue'},
    ]


def test_a_failed_reflection_leaves_the_previous_column_map_in_place(file_instance, monkeypatch):
    """Untouched, not reset to {}: a stale map survives a failed _getTableSchema."""
    inst = file_instance
    iglobal = inst.IGlobal
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    stale = {'stale_column': ('TEXT', 'from an earlier reflection')}
    iglobal.schema = dict(stale)
    _install_pausing_inspector(monkeypatch, fail=True)

    assert _table_schema(iglobal, 'widgets') is None
    assert iglobal.schema == stale


# ---------------------------------------------------------------------------
# Insert lane column selection
# ---------------------------------------------------------------------------


def _captured_inserts(instance, items):
    """Run an _insertData batch and return every ``(statement, parameters)`` INSERT the driver saw."""
    captured: list[tuple[str, object]] = []
    engine = instance.IGlobal.engine

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith('INSERT'):
            captured.append((statement, parameters))

    event.listen(engine, 'before_cursor_execute', _before_cursor_execute)
    try:
        instance._insertData(items)
    finally:
        event.remove(engine, 'before_cursor_execute', _before_cursor_execute)
    return captured


def _statement_columns(statement):
    """Return the column names a captured INSERT binds (empty for DEFAULT VALUES)."""
    if '(' not in statement:
        return []
    inside = statement[statement.index('(') + 1 : statement.index(')')]
    return [name.strip().strip('"').strip('`') for name in inside.split(',') if name.strip()]


def _compiled_insert_columns(instance, items):
    """Return the column names an _insertData batch binds in its first statement."""
    captured = _captured_inserts(instance, items)
    assert captured, 'no INSERT reached the driver'
    return _statement_columns(captured[0][0])


@pytest.mark.parametrize(
    'ddl, rows, statements, stored',
    [
        # The reflected map holds the key; the INSERT still leaves it to the database.
        pytest.param(
            'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)',
            [{'label': 'a'}],
            [['label']],
            [{'id': 1, 'label': 'a'}],
            id='integer-pk-generates-itself',
        ),
        pytest.param(
            'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)',
            [{'id': 42, 'label': 'a'}],
            [['id', 'label']],
            [{'id': 42, 'label': 'a'}],
            id='supplied-pk-is-bound',
        ),
        pytest.param(
            'CREATE TABLE ids (id INTEGER PRIMARY KEY)',
            [{'label': 'ignored'}],
            [[]],
            [{'id': 1}],
            id='generated-only-table-default-values',
        ),
        pytest.param(
            'CREATE TABLE ids (id INTEGER PRIMARY KEY)',
            [{}, {}, {}],
            [[], [], []],
            [{'id': 1}, {'id': 2}, {'id': 3}],
            id='generated-only-table-one-statement-per-row',
        ),
        # Reflection cannot see triggers, so an ungenerated sole key is still the database's call.
        pytest.param(
            'CREATE TABLE codes (code TEXT PRIMARY KEY)',
            [{'label': 'ignored'}],
            [[]],
            [{'code': None}],
            id='ungenerated-sole-pk-default-values',
        ),
        # Key presence is decided per row: three runs, input order kept.
        pytest.param(
            'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)',
            [{'label': 'a'}, {'id': 42, 'label': 'b'}, {'label': 'c'}],
            [['label'], ['id', 'label'], ['label']],
            [{'id': 1, 'label': 'a'}, {'id': 42, 'label': 'b'}, {'id': 43, 'label': 'c'}],
            id='mixed-supplied-and-generated-keys',
        ),
        # An explicit null on a database-owned column means "no value".
        pytest.param(
            'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)',
            [{'id': None, 'label': 'a'}],
            [['label']],
            [{'id': 1, 'label': 'a'}],
            id='explicit-null-generated-key-omitted',
        ),
        pytest.param(
            "CREATE TABLE notes (label TEXT, created_at TEXT NOT NULL DEFAULT 'now')",
            [{'label': 'a', 'created_at': None}],
            [['label']],
            [{'label': 'a', 'created_at': 'now'}],
            id='explicit-null-not-null-default-omitted',
        ),
        pytest.param(
            "CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT, note TEXT DEFAULT 'unset')",
            [{'label': 'a', 'note': None}],
            [['label']],
            [{'id': 1, 'label': 'a', 'note': 'unset'}],
            id='explicit-null-nullable-default-omitted',
        ),
        pytest.param(
            'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT, note TEXT)',
            [{'label': 'a', 'note': None}],
            [['label', 'note']],
            [{'id': 1, 'label': 'a', 'note': None}],
            id='explicit-null-plain-column-bound',
        ),
        pytest.param(
            "CREATE TABLE notes (label TEXT, created_at TEXT NOT NULL DEFAULT 'now')",
            [{'label': 'a', 'created_at': None}, {'label': 'b'}, {'label': 'c', 'created_at': None}],
            [['label']],
            [
                {'label': 'a', 'created_at': 'now'},
                {'label': 'b', 'created_at': 'now'},
                {'label': 'c', 'created_at': 'now'},
            ],
            id='explicit-null-and-omission-one-run',
        ),
        pytest.param(
            "CREATE TABLE notes (label TEXT, created_at TEXT NOT NULL DEFAULT 'now')",
            [{'label': 'a', 'created_at': 'yesterday'}],
            [['label', 'created_at']],
            [{'label': 'a', 'created_at': 'yesterday'}],
            id='supplied-value-beats-server-default',
        ),
        pytest.param(
            'CREATE TABLE widgets (label TEXT, note TEXT)',
            [{'label': 'a'}],
            [['label', 'note']],
            [{'label': 'a', 'note': None}],
            id='omitted-plain-column-bound-null',
        ),
        pytest.param(
            'CREATE TABLE pairs (a INTEGER, b INTEGER, PRIMARY KEY (a, b))',
            [{'a': 1, 'b': 2}, {'a': 3}],
            [['a', 'b'], ['a']],
            [{'a': 1, 'b': 2}, {'a': 3, 'b': None}],
            id='composite-pk-half-omitted',
        ),
        # A trigger-filled uuid key reflects like this; SQLite can only show the omission.
        pytest.param(
            'CREATE TABLE codes (code TEXT PRIMARY KEY, label TEXT)',
            [{'label': 'a'}],
            [['label']],
            [{'code': None, 'label': 'a'}],
            id='text-pk-left-for-a-trigger',
        ),
        pytest.param(
            "CREATE TABLE codes (code TEXT PRIMARY KEY DEFAULT 'generated', label TEXT)",
            [{'label': 'a'}],
            [['label']],
            [{'code': 'generated', 'label': 'a'}],
            id='server-default-pk-generates-itself',
        ),
    ],
)
def test_insert_column_selection(instance, ddl, rows, statements, stored):
    """Each run binds only the columns the caller owns; the database fills in the rest."""
    iglobal = _create_and_reflect(instance, ddl)

    captured = _captured_inserts(instance, rows)

    assert [_statement_columns(statement) for statement, _ in captured] == statements
    for statement, parameters in captured:
        if not _statement_columns(statement):
            assert 'DEFAULT VALUES' in statement.upper()
            assert not parameters
    if len(rows) == 1 and len(captured) == 1:
        assert list(captured[0][1]) == [rows[0].get(column) for column in statements[0]]
    assert instance.execute({'sql': f'SELECT * FROM {iglobal.table} ORDER BY rowid'})['rows'] == stored
    # The reflected map covers every column, so what is left out was left out by the insert.
    assert set(iglobal.schema) == set(stored[0])


def test_default_values_insert_compiles_for_postgres_mysql_and_sqlite(instance):
    """Compile-only: no live PostgreSQL or MySQL here."""
    instance.execute({'sql': 'CREATE TABLE ids (id INTEGER PRIMARY KEY)'})
    statement = insert(SQLTable('ids', MetaData(), autoload_with=instance.IGlobal.engine))

    assert str(statement.compile(dialect=postgresql.dialect(), column_keys=[])) == (
        'INSERT INTO ids DEFAULT VALUES RETURNING ids.id'
    )
    assert str(statement.compile(dialect=mysql.dialect(), column_keys=[])) == 'INSERT INTO ids () VALUES ()'
    assert str(statement.compile(dialect=sqlite.dialect(), column_keys=[])) == 'INSERT INTO ids DEFAULT VALUES'


def test_insert_after_refresh_does_not_bind_the_generated_primary_key(instance):
    """An auto-created table's map omits ``id``; the refreshed map has it, the INSERT still does not."""
    iglobal = instance.IGlobal
    iglobal.table = 'answers'

    instance._insertData([{'q': 'why', 'a': 'because'}])
    assert set(iglobal.schema) == {'q', 'a'}

    instance.refresh_schema({})
    instance._insertData([{'q': 'how', 'a': 'like this'}])
    assert set(iglobal.schema) == {'id', 'q', 'a'}

    columns = _compiled_insert_columns(instance, [{'q': 'when', 'a': 'now'}])
    assert 'id' not in columns
    assert set(columns) == {'q', 'a'}

    rows = instance.execute({'sql': 'SELECT id, q FROM answers ORDER BY id'})['rows']
    assert [row['q'] for row in rows] == ['why', 'how', 'when']
    assert all(row['id'] is not None for row in rows)


def test_a_supplied_id_is_dropped_before_a_refresh_and_bound_after(instance):
    """The one INSERT refresh_schema changes: a supplied ``id`` on an auto-created table.

    Before the refresh the curated map has no ``id``, so it is dropped; after, the
    reflected map has it and it is bound. On PostgreSQL's ``SERIAL`` that can
    later collide with the sequence; deciding that is out of scope here.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'answers'

    instance._insertData([{'q': 'why', 'a': 'because'}])
    assert set(iglobal.schema) == {'q', 'a'}

    columns_before = _compiled_insert_columns(instance, [{'id': 500, 'q': 'how', 'a': 'like this'}])
    assert set(columns_before) == {'q', 'a'}

    instance.refresh_schema({})

    columns_after = _compiled_insert_columns(instance, [{'id': 501, 'q': 'when', 'a': 'now'}])
    assert set(columns_after) == {'id', 'q', 'a'}

    rows = instance.execute({'sql': 'SELECT id, q FROM answers ORDER BY id'})['rows']
    assert [(row['id'], row['q']) for row in rows] == [(1, 'why'), (2, 'how'), (501, 'when')]


def test_insert_leaves_a_new_not_null_default_column_to_the_database(instance):
    """A NOT NULL DEFAULT column added by DDL and picked up by refresh_schema is not bound NULL."""
    iglobal = instance.IGlobal
    iglobal.table = 'answers'

    instance._insertData([{'q': 'why', 'a': 'because'}])
    assert set(iglobal.schema) == {'q', 'a'}

    instance.execute({'sql': "ALTER TABLE answers ADD COLUMN created_at TEXT NOT NULL DEFAULT 'now'"})
    instance.refresh_schema({})

    assert _compiled_insert_columns(instance, [{'q': 'how', 'a': 'like this'}]) == ['q', 'a']

    rows = instance.execute({'sql': 'SELECT q, created_at FROM answers ORDER BY q'})['rows']
    assert rows == [{'q': 'how', 'created_at': 'now'}, {'q': 'why', 'created_at': 'now'}]


def test_insert_surfaces_the_drivers_refusal_of_an_ungenerated_primary_key(instance):
    """The database refuses the row with its own sentence, and the whole batch rolls back."""
    _create_and_reflect(instance, 'CREATE TABLE codes (code TEXT NOT NULL PRIMARY KEY, label TEXT)')

    # SQLAlchemy warns about the key with no default and no value before the database refuses it.
    with pytest.warns(SAWarning, match="marked as a member of the primary key for table 'codes'"):
        with pytest.raises(RuntimeError) as excinfo:
            instance._insertData([{'code': 'kept', 'label': 'first'}, {'label': 'second'}])

    message = str(excinfo.value)
    assert 'NOT NULL constraint failed: codes.code' in message
    assert '[SQL:' not in message
    assert '[parameters:' not in message
    assert instance.execute({'sql': 'SELECT code FROM codes'})['rows'] == []


def test_a_failing_run_rolls_back_the_rows_of_every_other_run(instance):
    """All runs of a batch share one transaction."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT UNIQUE)'})
    instance.execute({'sql': "INSERT INTO widgets (id, label) VALUES (1, 'taken')"})
    iglobal.schema = _column_map(iglobal, 'widgets')

    with pytest.raises(Exception):  # noqa: B017 - the driver's IntegrityError, whatever it is called
        instance._insertData([{'label': 'fresh'}, {'id': 9, 'label': 'taken'}])

    rows = instance.execute({'sql': 'SELECT label FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'taken'}]
