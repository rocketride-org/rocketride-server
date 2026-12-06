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

"""Tests for execute()'s error reporting and the refresh_schema tool.

Both cover ``DatabaseInstanceBase`` behaviour that only shows up against a
real engine, so every test here runs on the in-memory SQLite engine the
fixtures build. Deliberately a separate module from ``test_db_base.py``: that
file is being appended to by more than one open pull request.

Covered:

- ``execute`` surfaces the driver's own message instead of a generic string.
- ``refresh_schema`` re-reflects the database, so DDL run after task start
  becomes visible (``get_schema`` keeps serving the start-up snapshot).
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


# ---------------------------------------------------------------------------
# Concrete subclasses satisfying the two ABCs
# ---------------------------------------------------------------------------


class _TestableGlobal(DatabaseGlobalBase):
    """Concrete DatabaseGlobalBase that knows how to build a SQLite URL."""

    def _connection_params(self, config):
        """Trivial mapping — every key passes through."""
        return dict(config)

    def _build_connection_url(self, params):
        """Build a sqlite:///:memory: URL (params ignored)."""
        return 'sqlite:///:memory:'


class _TestableInstance(DatabaseInstanceBase):
    """Concrete DatabaseInstanceBase that satisfies the two abstract methods."""

    def _db_display_name(self):
        """Human-readable name used in tool descriptions."""
        return 'TestDB'

    def _db_dialect(self):
        """Machine-readable dialect identifier."""
        return 'testdb'


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_instance(engine):
    """Build an instance over the given engine, as beginGlobal would leave it.

    The global is a genuine DatabaseGlobalBase subclass, so ``_format_db_error``
    and ``_getDatabaseSchema`` are the production implementations; only the
    fields ``beginGlobal`` sets are filled in by hand. ``db_schema`` starts
    empty, which is exactly what task start leaves behind for a database that
    was empty at the time.
    """
    iglobal = _TestableGlobal.__new__(_TestableGlobal)
    iglobal.engine = engine
    iglobal.schema = {}
    iglobal.db_schema = {}
    iglobal.database = 'main'
    iglobal.allow_execute = True
    iglobal.max_execute_rows = 1000
    # `beginGlobal` gives every node its own reflection lock; the concurrency
    # tests below depend on two globals NOT sharing one, so build it the same way.
    iglobal.reflect_lock = threading.Lock()

    inst = _TestableInstance.__new__(_TestableInstance)
    inst.IGlobal = iglobal
    return inst


def _second_pipe(inst):
    """Return another pipe's instance on the same IGlobal: a second caller of one configuration.

    Each instance owns its pipe's connection, so two of them on one IGlobal
    contend only for what the IGlobal really shares: the reflection lock and
    the column map.
    """
    other = _TestableInstance.__new__(_TestableInstance)
    other.IGlobal = inst.IGlobal
    return other


def _table_schema(iglobal, table):
    """Reflect ``table`` the way the node does, through a connection opened for it and closed after.

    Args:
        iglobal: The global whose ``_getTableSchema`` runs (it publishes ``iglobal.schema`` as it always did).
        table: The table name.

    Returns:
        What ``_getTableSchema`` returns: ``(name, type)`` pairs, or None.
    """
    with iglobal.engine.connect() as conn:
        return iglobal._getTableSchema(conn, table)


@pytest.fixture
def instance():
    """Single-threaded instance on an in-memory SQLite database.

    The default pool reuses one connection per thread, so DDL run through
    execute() is visible to the inspector afterwards.
    """
    inst = _make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


@pytest.fixture
def file_instance(tmp_path):
    """Instance on a file-backed SQLite database, one connection per thread.

    The concurrency tests need two threads to write, and StaticPool hands every
    thread the SAME connection, which would merge their transactions. A file
    database with the default pool gives each thread its own connection while
    still letting all of them see one set of tables.
    """
    engine = create_engine(f'sqlite:///{tmp_path / "test.db"}', connect_args={'check_same_thread': False})
    inst = _make_instance(engine)
    yield inst
    engine.dispose()


@pytest.fixture
def shared_instance():
    """Instance whose in-memory database is shared across threads.

    ``sqlite:///:memory:`` normally hands every thread its own empty database,
    which would make a concurrency test assert nothing. StaticPool plus
    ``check_same_thread`` pins all threads to one connection.
    """
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    inst = _make_instance(engine)
    yield inst
    engine.dispose()


# ---------------------------------------------------------------------------
# execute() error text
# ---------------------------------------------------------------------------


# id: (setup DDL, the call, the exact message or None, text it must carry, text it must not)
_ECHO = ('[SQL:', '[parameters:', 'sqlalche.me')
_ERRORS = {
    'missing-table': (None, {'sql': 'SELECT * FROM no_such_table'}, None, ('no_such_table', 'no such table'), ()),
    'names-the-offending-column': (
        'CREATE TABLE widgets (id INTEGER PRIMARY KEY)',
        {'sql': 'SELECT no_such_column FROM widgets'},
        None,
        ('no_such_column',),
        (),
    ),
    'does-not-point-at-server-logs': (None, {'sql': 'THIS IS NOT SQL'}, None, (), ('check server logs',)),
    'no-statement-or-parameter-echo': (
        'CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)',
        {'sql': 'SELECT no_such_column FROM users WHERE email = $1', 'params': ['ada@example.com']},
        'SQL execution failed: no such column: no_such_column',
        (),
        ('ada@example.com', *_ECHO),
    ),
    # The driver's own sentence may quote the fragment it stopped on; only the echo tail is cut.
    'primary-sentence-verbatim': (
        'CREATE TABLE widgets (label TEXT)',
        {'sql': "INSERT INTO widgets VALUES 'hunter2'"},
        'SQL execution failed: near "\'hunter2\'": syntax error',
        ('hunter2',),
        _ECHO,
    ),
}


@pytest.mark.parametrize('setup, call, exact, present, absent', list(_ERRORS.values()), ids=list(_ERRORS))
def test_execute_error_text(instance, setup, call, exact, present, absent):
    """A failed statement raises with the driver's own message, without SQLAlchemy's echo and without a code."""
    if setup:
        instance.execute({'sql': setup})

    with pytest.raises(RuntimeError) as excinfo:
        instance.execute(call)

    message = str(excinfo.value)
    assert message.startswith('SQL execution failed: ')
    # The driver's failure is not one the node can classify, so it carries no code
    assert getattr(excinfo.value, 'code', None) is None
    if exact is not None:
        assert message == exact
    for text in present:
        assert text in message
    for text in absent:
        assert text not in message


def test_execute_returns_rows_on_success(instance):
    """The success path is unchanged by the error-handling rewrite."""
    assert instance.execute({'sql': 'SELECT 1 AS one'}) == {'rows': [{'one': 1}], 'affected_rows': 0}


def test_execute_still_refuses_when_the_gate_is_off(instance):
    """The allow_execute gate runs before any of this and is untouched."""
    instance.IGlobal.allow_execute = False
    with pytest.raises(ValueError, match='allow_execute'):
        instance.execute({'sql': 'SELECT 1'})


def _gate_off(inst):
    """Switch the owner's allow_execute gate off."""
    inst.IGlobal.allow_execute = False


def _two_rows_over_a_cap_of_one(inst):
    """Hold two rows in table ``t`` and cap execute's results at one row."""
    inst.execute({'sql': 'CREATE TABLE t (v INTEGER)'})
    inst.execute({'sql': 'INSERT INTO t VALUES (1), (2)'})
    inst.IGlobal.max_execute_rows = 1


# id: (setup, the call, the code, the exact message, which stays what it was before codes)
_REFUSALS = {
    'execute-disabled': (
        _gate_off,
        {'sql': 'SELECT 1'},
        'EXECUTE_DISABLED',
        'execute tool is disabled for this node (set allow_execute=true)',
    ),
    'row-limit-exceeded': (
        _two_rows_over_a_cap_of_one,
        {'sql': 'SELECT v FROM t'},
        'ROW_LIMIT_EXCEEDED',
        'EXECUTE query exceeded max_execute_rows=1',
    ),
    'invalid-statement': (
        None,
        {'sql': 'SELECT $2', 'params': [1]},
        'INVALID_STATEMENT',
        'placeholder $2 out of range for 1 param(s)',
    ),
}


@pytest.mark.parametrize('setup, call, code, message', list(_REFUSALS.values()), ids=list(_REFUSALS))
def test_a_refused_statement_carries_its_code(instance, setup, call, code, message):
    """A statement the node refuses raises with a stable code beside its unchanged message."""
    if setup:
        setup(instance)

    with pytest.raises((RuntimeError, ValueError)) as excinfo:
        instance.execute(call)

    assert (getattr(excinfo.value, 'code', None), str(excinfo.value)) == (code, message)


# ---------------------------------------------------------------------------
# refresh_schema
# ---------------------------------------------------------------------------


def test_refresh_schema_sees_a_table_created_after_startup(instance):
    """refresh_schema must re-reflect, not re-serve the task-start snapshot.

    db_schema is assigned exactly once, in beginGlobal. Without a refresh tool
    a table created through execute stays invisible to get_schema for the whole
    life of the task, so a designer that applies DDL and re-reads the schema
    repaints the pre-DDL shape.
    """
    # The task-start snapshot: empty, as beginGlobal would have left it.
    assert instance.get_schema({}) == {'database': 'main', 'tables': {}}

    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})

    # get_schema still serves the stale snapshot ...
    assert instance.get_schema({})['tables'] == {}

    # ... refresh_schema reflects the live database.
    refreshed = instance.refresh_schema({})
    assert refreshed['database'] == 'main'
    assert [c['column'] for c in refreshed['tables']['widgets']['columns']] == ['id', 'label']
    assert refreshed['tables']['widgets']['primary_key'] == ['id']

    # The cache was replaced, so get_schema now agrees with it.
    assert instance.get_schema({'table': 'widgets'})['tables']['widgets'] == refreshed['tables']['widgets']


def test_refresh_schema_reports_a_utc_timestamp(instance):
    """refreshed_at lets a caller show how current the schema it is holding is."""
    refreshed_at = instance.refresh_schema({})['refreshed_at']
    # ISO-8601 with an explicit UTC offset, e.g. 2026-09-14T20:31:07.123456+00:00.
    assert re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+00:00$', refreshed_at)


def test_refresh_schema_matches_get_schema_shape(instance):
    """Apart from refreshed_at, the two tools return the same payload.

    The table carries a primary key AND a foreign key so the two optional
    entries are exercised in both payloads: an equality check over a table
    that has neither passes even if one side stops emitting them.
    """
    instance.execute({'sql': 'CREATE TABLE makers (id INTEGER PRIMARY KEY, name TEXT)'})
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, maker_id INTEGER REFERENCES makers (id))'})
    refreshed = instance.refresh_schema({})

    assert refreshed.pop('refreshed_at')
    assert refreshed == instance.get_schema({})

    widgets = refreshed['tables']['widgets']
    assert widgets['primary_key'] == ['id']
    assert widgets['foreign_keys'] == [
        {'columns': ['maker_id'], 'referred_table': 'makers', 'referred_columns': ['id']}
    ]


def test_format_table_keeps_the_optional_keys_optional():
    """The one formatter both schema tools use, exercised directly.

    ``get_schema`` and ``refresh_schema`` promise callers the same per-table
    shape, and an LLM picks between the two tools on the strength of that
    sentence. Comparing the two tool payloads to each other cannot catch a key
    added to one side only, so the shape itself is pinned here.
    """
    full = _format_table(
        {
            'columns': [('id', 'INTEGER'), ('maker_id', 'INTEGER')],
            'primary_key': ['id'],
            'foreign_keys': [{'columns': ['maker_id'], 'referred_table': 'makers', 'referred_columns': ['id']}],
        }
    )
    assert full == {
        'columns': [{'column': 'id', 'type': 'INTEGER'}, {'column': 'maker_id', 'type': 'INTEGER'}],
        'primary_key': ['id'],
        'foreign_keys': [{'columns': ['maker_id'], 'referred_table': 'makers', 'referred_columns': ['id']}],
    }

    # An empty primary key / foreign key list is omitted, not emitted empty.
    assert _format_table({'columns': [('label', 'TEXT')], 'primary_key': [], 'foreign_keys': []}) == {
        'columns': [{'column': 'label', 'type': 'TEXT'}]
    }

    # ... and so is a key the reflection never produced.
    assert _format_table({'columns': [('label', 'TEXT')]}) == {'columns': [{'column': 'label', 'type': 'TEXT'}]}

    # A table with no columns still yields the required key.
    assert _format_table({'columns': []}) == {'columns': []}


def test_refresh_schema_ignores_its_input(instance):
    """The tool declares no input; anything passed is ignored rather than fatal."""
    for args in (None, {}, {'unexpected': 1}):
        assert 'tables' in instance.refresh_schema(args)


def test_refresh_schema_drops_a_table_that_no_longer_exists(instance):
    """Re-reflection REPLACES the cache; it does not merge into it."""
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    assert 'widgets' in instance.refresh_schema({})['tables']

    instance.execute({'sql': 'DROP TABLE widgets'})
    assert instance.refresh_schema({})['tables'] == {}


def test_concurrent_refresh_schema_calls_all_succeed(shared_instance):
    """The lock serialises reflection without deadlocking or losing a result."""
    shared_instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    results: list[dict] = []
    errors: list[BaseException] = []

    def _refresh():
        try:
            results.append(shared_instance.refresh_schema({}))
        except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
            errors.append(exc)

    threads = [threading.Thread(target=_refresh) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(results) == 4
    assert all('widgets' in result['tables'] for result in results)


class _FakeReflectionError(Exception):
    """Stand-in for the DBAPI error a driver raises while reflecting a table."""


def _reflection_that_fails_on(monkeypatch, table_name):
    """Make ``inspect().get_columns(table_name)`` raise a wrapped driver error.

    Patches the ``inspect`` symbol ``_getDatabaseSchema`` resolves, so the walk
    fails exactly where a real permission or lock error would: part-way through,
    after ``get_table_names`` has already succeeded. No PostgreSQL is available
    here to revoke a grant on, so the failure is injected rather than provoked.
    """
    real_inspect = db_global_base_module.inspect

    class _FailingInspector:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def get_columns(self, name, *args, **kwargs):
            if name == table_name:
                orig = _FakeReflectionError(f'permission denied for table {name}')
                raise DBAPIError.instance(f'PRAGMA table_info("{name}")', {}, orig, dbapi_base_err=Exception)
            return self._inner.get_columns(name, *args, **kwargs)

    monkeypatch.setattr(db_global_base_module, 'inspect', lambda engine: _FailingInspector(real_inspect(engine)))


def test_refresh_schema_reports_a_failed_reflection_with_the_driver_message(instance, monkeypatch):
    """A reflection failure must not reach the agent as the SQLAlchemy repr.

    ``_getDatabaseSchema`` has no per-table guard, so one failing
    ``get_columns`` propagates out of the whole walk. Unguarded, that exception
    left refresh_schema as the one tool in this file whose error text still
    carried ``[SQL: …]`` — and reached a caller with no allow_execute gate in
    front of them.
    """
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
    """The one reflection failure with no driver sentence must still read as one.

    A table dropped between ``get_table_names`` and its ``get_columns`` makes
    SQLAlchemy raise ``NoSuchTableError``, which carries the table name and
    nothing else — no ``.orig``, no server text — so the generic formatter
    would answer "Schema refresh failed: ghost". Constructed here (the drop is
    injected rather than raced against a live server), but the exception is the
    one SQLite, PostgreSQL and MySQL all raise from ``Inspector.get_columns``
    for a table that is not there.
    """
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    instance.refresh_schema({})
    db_schema_before = dict(instance.IGlobal.db_schema)

    real_inspect = db_global_base_module.inspect

    class _GhostInspector:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def get_table_names(self, *args, **kwargs):
            return [*self._inner.get_table_names(*args, **kwargs), 'ghost']

        def get_columns(self, name, *args, **kwargs):
            if name == 'ghost':
                raise NoSuchTableError('ghost')
            return self._inner.get_columns(name, *args, **kwargs)

    monkeypatch.setattr(db_global_base_module, 'inspect', lambda engine: _GhostInspector(real_inspect(engine)))

    with pytest.raises(RuntimeError) as excinfo:
        instance.refresh_schema({})

    message = str(excinfo.value)
    assert message == 'Schema refresh failed: table "ghost" disappeared while it was being reflected'
    assert instance.IGlobal.db_schema == db_schema_before


def test_a_failed_refresh_leaves_both_caches_exactly_as_they_were(instance, monkeypatch):
    """Publish all or nothing: a half-walked database must not become the cache.

    The two caches move together or not at all. Clearing ``IGlobal.schema``
    while ``db_schema`` kept its old value would leave the node claiming a
    refresh it did not perform, and re-arming the insert lane's lazy rebuild
    against a database that just refused to be reflected.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'

    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    instance.refresh_schema({})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}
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
    """A failure inside the locked block must not strand later callers.

    The ``with`` statement already guarantees this; the test is here because a
    refresh that raises is new behaviour and a stranded ``reflect_lock`` would
    wedge this node's answers lane and every later refresh for the life of the
    task, with no error to say why.
    """
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    _reflection_that_fails_on(monkeypatch, 'widgets')

    with pytest.raises(RuntimeError):
        instance.refresh_schema({})

    assert instance.IGlobal.reflect_lock.acquire(timeout=5)
    instance.IGlobal.reflect_lock.release()

    monkeypatch.undo()
    assert 'widgets' in instance.refresh_schema({})['tables']


def test_a_global_that_never_ran_begin_global_names_the_missing_lock(instance):
    """The ``reflect_lock = None`` default must fail with a sentence, not a TypeError.

    The class attribute is ``None`` on purpose, so a global built without
    ``beginGlobal`` cannot silently share one lock across every node in the
    process. ``with None:`` on its own raises "'NoneType' object does not
    support the context manager protocol", which names neither the attribute
    nor the call that creates it — and on the answers lane ``writeAnswers``
    reduces any exception to one log line, so that is all an operator would
    ever see.
    """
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
    """The answers lane must be as current as the tool's own return value.

    ``refresh_schema`` replaces ``IGlobal.db_schema`` (what the LLM path
    describes) but ``_insertData`` builds every INSERT from ``IGlobal.schema``,
    a separate start-up snapshot of the configured table. Leaving that behind
    made the node current on one path and stale on the other: a column added
    by the very DDL that prompted the refresh would still be dropped.

    It used to be emptied, which re-armed the lazy rebuild and cost the next
    insert a second reflection of a table the walk had just read
    (dylan-savage, review 5215826786 nit 4). It is rebuilt from the walk's own
    result instead, in the shape ``_getTableSchema`` publishes.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'

    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    # Start-up state: beginGlobal reflected the one-column table.
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}
    assert set(iglobal.schema) == {'label'}

    instance.execute({'sql': 'ALTER TABLE widgets ADD COLUMN size INTEGER'})
    instance.refresh_schema({})

    # Rebuilt, not emptied -- and in the shape _getTableSchema publishes.
    assert iglobal.schema == {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}
    assert set(iglobal.schema) == {'label', 'size'}

    instance._insertData([{'label': 'a', 'size': 7}])

    assert instance.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'a', 'size': 7}]
    assert set(iglobal.schema) == {'label', 'size'}


def test_an_insert_after_a_refresh_does_not_reflect_the_table_again(instance, monkeypatch):
    """The point of rebuilding instead of emptying: no second round trip.

    ``refresh_schema``'s walk has already read the configured table's columns.
    Emptying ``IGlobal.schema`` made the next ``_insertData`` call
    ``_getTableSchema`` to read them a second time.
    """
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
    """Pins why the rebuild above is needed, not just that it happens."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'

    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}

    instance.execute({'sql': 'ALTER TABLE widgets ADD COLUMN size INTEGER'})
    # No refresh_schema call: the stale map still has only `label`.
    instance._insertData([{'label': 'a', 'size': 7}])

    assert instance.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'a', 'size': None}]


def test_refresh_schema_empties_the_column_map_when_the_table_is_gone(instance):
    """A dropped configured table leaves a falsy map, matching task start."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'

    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}

    instance.execute({'sql': 'DROP TABLE widgets'})
    instance.refresh_schema({})

    assert iglobal.schema == {}


# ---------------------------------------------------------------------------
# The lazy rebuild that refresh_schema re-arms must be safe under concurrency
# ---------------------------------------------------------------------------


class _PausingInspector:
    """Inspector proxy that suspends one ``get_columns`` walk mid-flight.

    ``_getTableSchema`` iterates the column list it gets back, so returning an
    iterable that stops partway leaves the rebuild genuinely in progress --
    which is the state a concurrent reader used to be able to observe. Every
    other inspector call is delegated untouched.
    """

    def __init__(self, inner, *, entered, release, armed, fail_after=None):
        self._inner = inner
        self._entered = entered
        self._release = release
        self._armed = armed
        self._fail_after = fail_after

    def __getattr__(self, name):
        """Delegate everything this proxy does not override."""
        return getattr(self._inner, name)

    def get_columns(self, table, *args, **kwargs):
        """Return the real column list, pausing (once) partway through it."""
        columns = self._inner.get_columns(table, *args, **kwargs)
        if not self._armed.is_set():
            return columns
        self._armed.clear()  # one walk only; later reflections run at full speed
        return self._pause_midway(columns)

    def _pause_midway(self, columns):
        for index, column in enumerate(columns):
            if index == 1:
                self._entered.set()
                assert self._release.wait(timeout=10), 'the paused rebuild was never released'
                if self._fail_after:
                    raise RuntimeError('reflection failed midway')
            yield column


def _install_pausing_inspector(monkeypatch, *, entered, release, armed, fail_after=None):
    """Patch the inspect() db_global_base calls so one column walk can be paused."""
    real_inspect = db_global_base_module.inspect

    def _inspect(target):
        return _PausingInspector(
            real_inspect(target), entered=entered, release=release, armed=armed, fail_after=fail_after
        )

    monkeypatch.setattr(db_global_base_module, 'inspect', _inspect)


def test_a_concurrent_insert_waits_for_the_schema_rebuild(file_instance, monkeypatch):
    """A second insert must never build its row from a half-rebuilt column map.

    An empty ``IGlobal.schema`` -- task start, or a ``refresh_schema`` whose
    walk did not find the configured table -- makes the next ``_insertData``
    refill it through ``_getTableSchema``, which used to publish the map and
    then grow it column by column. A second insert arriving inside that window
    found a truthy but incomplete map, skipped the rebuild, and silently
    dropped every column not yet added -- the row landed with NULLs in columns
    the caller had supplied.

    The rebuild is held open inside the column walk, so the window is real and
    not simulated. Once the lock covers check + rebuild + snapshot, the second
    insert provably cannot proceed until the first has published, so the
    assertions below do not depend on how long the window is held open.

    The second insert is another caller's pipe on the same IGlobal: each pipe
    has its own connection, so what it waits on is the shared reflection lock,
    not the first pipe's connection.
    """
    inst = file_instance
    other = _second_pipe(inst)
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    iglobal.schema = {}  # the state refresh_schema leaves behind

    entered, release, armed = threading.Event(), threading.Event(), threading.Event()
    reached_table_check = threading.Event()
    armed.set()
    _install_pausing_inspector(monkeypatch, entered=entered, release=release, armed=armed)

    errors: list[BaseException] = []

    def _insert(pipe, row, ready=None):
        try:
            if ready is not None:
                ready.set()
            pipe._insertData([row])
        except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
            errors.append(exc)

    rebuilder = threading.Thread(target=_insert, args=(inst, {'label': 'a', 'size': 1}))
    rebuilder.start()
    assert entered.wait(timeout=10), 'the rebuild never started'

    reader = threading.Thread(target=_insert, args=(other, {'label': 'b', 'size': 2}, reached_table_check))
    reader.start()
    assert reached_table_check.wait(timeout=10)
    # Give the reader every chance to race ahead into the schema check; under
    # the lock it cannot finish, so the timeout is the expected outcome here.
    reader.join(timeout=0.5)
    release.set()

    for thread in (rebuilder, reader):
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in (rebuilder, reader))
    assert errors == []

    assert set(iglobal.schema) == {'label', 'size'}
    rows = inst.execute({'sql': 'SELECT label, size FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'a', 'size': 1}, {'label': 'b', 'size': 2}]


def test_refresh_schema_overlapping_a_rebuild_is_safe(file_instance, monkeypatch):
    """refresh_schema arriving during a rebuild must not raise or lose columns."""
    inst = file_instance
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    iglobal.schema = {}

    entered, release, armed = threading.Event(), threading.Event(), threading.Event()
    armed.set()
    _install_pausing_inspector(monkeypatch, entered=entered, release=release, armed=armed)

    errors: list[BaseException] = []

    def _insert():
        try:
            inst._insertData([{'label': 'a', 'size': 1}])
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def _refresh():
        try:
            inst.refresh_schema({})
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    rebuilder = threading.Thread(target=_insert)
    rebuilder.start()
    assert entered.wait(timeout=10), 'the rebuild never started'

    refresher = threading.Thread(target=_refresh)
    refresher.start()
    refresher.join(timeout=0.5)
    release.set()

    for thread in (rebuilder, refresher):
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in (rebuilder, refresher))
    assert errors == []

    # Whichever order the two finished in, the next insert sees every column.
    inst._insertData([{'label': 'b', 'size': 2}])
    assert set(iglobal.schema) == {'label', 'size'}
    rows = inst.execute({'sql': 'SELECT label, size FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'a', 'size': 1}, {'label': 'b', 'size': 2}]


def test_a_refresh_does_not_block_another_nodes_insert(tmp_path, monkeypatch):
    """One node's reflection must not stall a DIFFERENT node's answers lane.

    The lock that serialises reflection used to be module-level, so a
    ``refresh_schema`` walking a wide database held it across every
    ``get_columns`` round trip while every other DB node in the same engine
    process queued behind it on the unconditional acquire at the top of
    ``_insertData``. That is cross-node blocking the pre-PR code never had: the
    two nodes share no cache, so there is nothing for them to race on.

    Two globals, two engines, two databases -- the only thing they shared was
    the lock. The refresh is paused inside the column walk, so the second
    node's insert is asserted to finish while the first is provably still
    holding whatever lock it took.
    """
    engine_a = create_engine(f'sqlite:///{tmp_path / "a.db"}', connect_args={'check_same_thread': False})
    engine_b = create_engine(f'sqlite:///{tmp_path / "b.db"}', connect_args={'check_same_thread': False})
    inst_a = _make_instance(engine_a)
    inst_b = _make_instance(engine_b)
    try:
        inst_a.IGlobal.table = 'widgets'
        inst_b.IGlobal.table = 'widgets'
        inst_a.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
        inst_b.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
        inst_b.IGlobal.schema = {}  # force the locked rebuild, the contended path

        entered, release, armed = threading.Event(), threading.Event(), threading.Event()
        armed.set()
        _install_pausing_inspector(monkeypatch, entered=entered, release=release, armed=armed)

        errors: list[BaseException] = []

        def _refresh():
            try:
                inst_a.refresh_schema({})
            except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
                errors.append(exc)

        def _insert():
            try:
                inst_b._insertData([{'label': 'b', 'size': 2}])
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        refresher = threading.Thread(target=_refresh)
        refresher.start()
        assert entered.wait(timeout=10), 'the refresh never reached the column walk'

        inserter = threading.Thread(target=_insert)
        inserter.start()
        # Well inside the paused walk's own 10s release timeout, so the refresh
        # is still holding its lock when this returns either way.
        inserter.join(timeout=5)
        insert_finished = not inserter.is_alive()

        release.set()
        for thread in (refresher, inserter):
            thread.join(timeout=10)
        assert not any(thread.is_alive() for thread in (refresher, inserter))
        assert insert_finished, "the second node's insert waited for the first node's refresh"
        assert errors == []

        assert set(inst_b.IGlobal.schema) == {'label', 'size'}
        assert inst_b.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'b', 'size': 2}]
    finally:
        engine_a.dispose()
        engine_b.dispose()


def test_a_failed_rebuild_leaves_no_partial_column_map(file_instance, monkeypatch):
    """A rebuild that dies midway must leave the cache untouched, not half built.

    ``_getTableSchema`` published ``self.schema = {}`` before reading a single
    column, so a reflection that failed partway left a map holding whichever
    columns it had reached. The next insert would have believed it.
    """
    inst = file_instance
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER, colour TEXT)'})
    iglobal.schema = {}

    entered, release, armed = threading.Event(), threading.Event(), threading.Event()
    armed.set()
    release.set()  # fail immediately rather than pausing
    _install_pausing_inspector(monkeypatch, entered=entered, release=release, armed=armed, fail_after=True)

    with pytest.raises(RuntimeError, match='schema could not be retrieved'):
        inst._insertData([{'label': 'a', 'size': 1, 'colour': 'red'}])

    assert iglobal.schema == {}

    # The lock is released on the failure path, not stranded.
    assert iglobal.reflect_lock.acquire(blocking=False)
    iglobal.reflect_lock.release()


def test_a_concurrent_insert_waits_for_the_auto_created_column_map(file_instance, monkeypatch):
    """The auto-create path is the second writer of the map, and it publishes too.

    ``_createTableFromData`` created the table and then filled ``self.schema``
    column by column, outside ``reflect_lock`` — the same publish-then-fill
    shape ``_getTableSchema`` was fixed for. A second first-batch arriving
    after the CREATE found a truthy one-column map, snapshotted it under the
    lock, and silently dropped every other column the row carried. Now the
    map is built whole, returned, and published by ``_insertData`` once the
    unit that created the table has committed, so nothing partial is ever on
    the shared IGlobal.

    The fill loop is paused through the type object it stringifies, so the real
    loop runs; the lock is NOT widened over table creation. The second batch is
    another caller's pipe on the same IGlobal.
    """
    inst = file_instance
    other = _second_pipe(inst)
    iglobal = inst.IGlobal
    iglobal.table = 'widgets'

    entered, release = threading.Event(), threading.Event()
    calls = {'n': 0}

    class _PausingText(Text):
        """A Text type whose str() blocks once, partway through the fill loop."""

        def __str__(self):
            """Stringify as TEXT, pausing on the second column of the first pass."""
            calls['n'] += 1
            if calls['n'] == 2 and not entered.is_set():
                entered.set()
                assert release.wait(timeout=10), 'the paused fill loop was never released'
            return 'TEXT'

    monkeypatch.setattr(db_global_base_module.DatabaseGlobalBase, '_inferColumnType', lambda self, value: _PausingText)

    errors: list[BaseException] = []

    def _insert(pipe, row):
        try:
            pipe._insertData([row])
        except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
            errors.append(exc)

    creator = threading.Thread(target=_insert, args=(inst, {'label': 'a', 'size': 'one', 'colour': 'red'}))
    creator.start()
    assert entered.wait(timeout=10), 'the auto-create never reached its fill loop'
    # The table now exists and the shared map holds none of its columns yet, never a part of them.
    assert iglobal.schema == {}

    reader = threading.Thread(target=_insert, args=(other, {'label': 'b', 'size': 'two', 'colour': 'blue'}))
    reader.start()
    # Under the lock the reader cannot finish while the map is unpublished, so
    # this timeout is the expected outcome; without it the window is wider.
    reader.join(timeout=0.5)
    release.set()

    for thread in (creator, reader):
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in (creator, reader))
    assert errors == []

    rows = inst.execute({'sql': 'SELECT label, size, colour FROM widgets ORDER BY label'})['rows']
    assert rows == [
        {'label': 'a', 'size': 'one', 'colour': 'red'},
        {'label': 'b', 'size': 'two', 'colour': 'blue'},
    ]


def test_a_failed_reflection_leaves_the_previous_column_map_in_place(file_instance, monkeypatch):
    """Publishing once means the OLD map survives a failure, not that it is reset.

    The concurrency test above starts from an empty map, so it cannot tell
    "left untouched" from "reset to {}". This one seeds a stale map and calls
    ``_getTableSchema`` directly.
    """
    inst = file_instance
    iglobal = inst.IGlobal
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})

    stale = {'stale_column': ('TEXT', 'from an earlier reflection')}
    iglobal.schema = dict(stale)

    entered, release, armed = threading.Event(), threading.Event(), threading.Event()
    armed.set()
    release.set()  # fail immediately rather than pausing
    _install_pausing_inspector(monkeypatch, entered=entered, release=release, armed=armed, fail_after=True)

    assert _table_schema(iglobal, 'widgets') is None
    assert iglobal.schema == stale


def test_insert_follows_a_column_added_and_then_dropped(instance):
    """Added and dropped columns both reach the insert lane after a refresh."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'

    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}

    instance.execute({'sql': 'ALTER TABLE widgets ADD COLUMN size INTEGER'})
    instance.refresh_schema({})
    assert _compiled_insert_columns(instance, [{'label': 'a', 'size': 7}]) == ['label', 'size']
    assert instance.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'a', 'size': 7}]

    instance.execute({'sql': 'ALTER TABLE widgets DROP COLUMN size'})
    instance.refresh_schema({})
    # The dropped column is gone from the rebuilt map, so it is never bound.
    assert _compiled_insert_columns(instance, [{'label': 'b', 'size': 7}]) == ['label']
    assert instance.execute({'sql': 'SELECT label FROM widgets ORDER BY label'})['rows'] == [
        {'label': 'a'},
        {'label': 'b'},
    ]


# ---------------------------------------------------------------------------
# The answers lane must not bind a database-generated primary key
# ---------------------------------------------------------------------------


def _captured_inserts(instance, items):
    """Run an _insertData batch and return every INSERT that reached the driver.

    Each entry is ``(statement, parameters)``. A batch is no longer one
    statement: rows that share a key set go out together as an executemany,
    and a row with nothing to bind gets its own default-values statement, so a
    test that looked only at the first statement would miss what the rest did.
    """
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
    """Return the column names an _insertData batch binds in its first statement.

    Capturing the compiled statement is the only way to assert on the column
    list rather than on whatever the database happened to tolerate.
    """
    captured = _captured_inserts(instance, items)
    assert captured, 'no INSERT reached the driver'
    return _statement_columns(captured[0][0])


def test_insert_after_refresh_does_not_bind_the_generated_primary_key(instance):
    """refresh_schema must not change what an auto-created table inserts.

    ``_createTableFromData`` prepends an auto-increment ``id`` and then caches
    the DATA columns only, because the database generates the key. Refreshing
    replaces that curated map with a plain reflection that includes ``id``;
    without the guard in ``_insertData`` every later row would bind ``id=None``
    -- harmless on SQLite's rowid alias, a not-null violation against the
    ``id SERIAL NOT NULL`` Postgres renders for the same column.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'answers'

    # Auto-create through the real path, then confirm the curated map.
    instance._insertData([{'q': 'why', 'a': 'because'}])
    assert set(iglobal.schema) == {'q', 'a'}

    instance.refresh_schema({})
    # The rebuilt map is a full reflection, primary key included ...
    instance._insertData([{'q': 'how', 'a': 'like this'}])
    assert set(iglobal.schema) == {'id', 'q', 'a'}

    # ... but the INSERT still carries the data columns only.
    columns = _compiled_insert_columns(instance, [{'q': 'when', 'a': 'now'}])
    assert 'id' not in columns
    assert set(columns) == {'q', 'a'}

    rows = instance.execute({'sql': 'SELECT id, q FROM answers ORDER BY id'})['rows']
    assert [row['q'] for row in rows] == ['why', 'how', 'when']
    assert all(row['id'] is not None for row in rows)


def test_a_supplied_id_is_dropped_before_a_refresh_and_bound_after(instance):
    """Pin the one INSERT that refresh_schema does change, on an auto-created table.

    ``_createTableFromData`` prepends an ``id`` primary key and then curates it
    OUT of ``IGlobal.schema``, so a row that carries its own ``id`` has it
    silently dropped and the database generates a different one.
    ``refresh_schema`` replaces that curated map with a plain reflection, which
    has ``id`` in it, so the same row now binds the caller's value. Every other
    column behaves identically across the refresh; this is the flip, and the
    comment in ``refresh_schema`` that concedes it had nothing holding it.

    The consequence is invisible in this file and real in production. SQLite
    picks the next rowid from the current maximum, so a row that jumps the
    counter simply moves it. PostgreSQL renders the same column as ``id
    SERIAL``, whose sequence is advanced only by rows that take the DEFAULT: a
    bound ``id`` of 501 leaves the sequence at 3, and the next row that omits
    ``id`` collides on the primary key. ``writeAnswers`` logs that failure and
    drops the batch. Curating ``id`` into the auto-create map, so both maps
    agree, is the fix for that and is a product decision, not this PR's; the
    test exists so the deferral is visible rather than only commented.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'answers'

    instance._insertData([{'q': 'why', 'a': 'because'}])
    assert set(iglobal.schema) == {'q', 'a'}

    # Before the refresh: the curated map has no `id`, so the supplied one is
    # dropped and the database generates its own.
    columns_before = _compiled_insert_columns(instance, [{'id': 500, 'q': 'how', 'a': 'like this'}])
    assert set(columns_before) == {'q', 'a'}

    instance.refresh_schema({})

    # After it: the reflected map has `id`, and the row's own value is bound.
    columns_after = _compiled_insert_columns(instance, [{'id': 501, 'q': 'when', 'a': 'now'}])
    assert set(columns_after) == {'id', 'q', 'a'}

    rows = instance.execute({'sql': 'SELECT id, q FROM answers ORDER BY id'})['rows']
    assert [(row['id'], row['q']) for row in rows] == [(1, 'why'), (2, 'how'), (501, 'when')]


_WIDGETS = 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'
_IDS = 'CREATE TABLE ids (id INTEGER PRIMARY KEY)'
_NOTES = "CREATE TABLE notes (label TEXT, created_at TEXT NOT NULL DEFAULT 'now')"

# id: (ddl, rows, the columns each INSERT binds, the rows stored)
_INSERT_CASES = {
    # The reflected map holds the key; the INSERT still leaves it to the database.
    'integer-pk-generates-itself': (_WIDGETS, [{'label': 'a'}], [['label']], [{'id': 1, 'label': 'a'}]),
    'supplied-pk-is-bound': (_WIDGETS, [{'id': 42, 'label': 'a'}], [['id', 'label']], [{'id': 42, 'label': 'a'}]),
    'generated-only-table-default-values': (_IDS, [{'label': 'ignored'}], [[]], [{'id': 1}]),
    'generated-only-table-one-statement-per-row': (_IDS, [{}, {}, {}], [[], [], []], [{'id': 1}, {'id': 2}, {'id': 3}]),
    # Reflection cannot see triggers, so an ungenerated sole key is still the database's call.
    'ungenerated-sole-pk': ('CREATE TABLE codes (code TEXT PRIMARY KEY)', [{'label': 'x'}], [[]], [{'code': None}]),
    # Key presence is decided per row: three runs, input order kept.
    'mixed-supplied-and-generated-keys': (
        _WIDGETS,
        [{'label': 'a'}, {'id': 42, 'label': 'b'}, {'label': 'c'}],
        [['label'], ['id', 'label'], ['label']],
        [{'id': 1, 'label': 'a'}, {'id': 42, 'label': 'b'}, {'id': 43, 'label': 'c'}],
    ),
    # An explicit null on a database-owned column means "no value".
    'explicit-null-generated-key': (_WIDGETS, [{'id': None, 'label': 'a'}], [['label']], [{'id': 1, 'label': 'a'}]),
    'explicit-null-not-null-default-omitted': (
        _NOTES,
        [{'label': 'a', 'created_at': None}],
        [['label']],
        [{'label': 'a', 'created_at': 'now'}],
    ),
    'explicit-null-nullable-default-omitted': (
        "CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT, note TEXT DEFAULT 'unset')",
        [{'label': 'a', 'note': None}],
        [['label']],
        [{'id': 1, 'label': 'a', 'note': 'unset'}],
    ),
    'explicit-null-plain-column-bound': (
        'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT, note TEXT)',
        [{'label': 'a', 'note': None}],
        [['label', 'note']],
        [{'id': 1, 'label': 'a', 'note': None}],
    ),
    'explicit-null-and-omission-one-run': (
        _NOTES,
        [{'label': 'a', 'created_at': None}, {'label': 'b'}, {'label': 'c', 'created_at': None}],
        [['label']],
        [{'label': label, 'created_at': 'now'} for label in 'abc'],
    ),
    'supplied-value-beats-server-default': (
        _NOTES,
        [{'label': 'a', 'created_at': 'yesterday'}],
        [['label', 'created_at']],
        [{'label': 'a', 'created_at': 'yesterday'}],
    ),
    'omitted-plain-column-bound-null': (
        'CREATE TABLE widgets (label TEXT, note TEXT)',
        [{'label': 'a'}],
        [['label', 'note']],
        [{'label': 'a', 'note': None}],
    ),
    'composite-pk-half-omitted': (
        'CREATE TABLE pairs (a INTEGER, b INTEGER, PRIMARY KEY (a, b))',
        [{'a': 1, 'b': 2}, {'a': 3}],
        [['a', 'b'], ['a']],
        [{'a': 1, 'b': 2}, {'a': 3, 'b': None}],
    ),
    # A trigger-filled uuid key reflects like this; SQLite can only show the omission.
    'text-pk-left-for-a-trigger': (
        'CREATE TABLE codes (code TEXT PRIMARY KEY, label TEXT)',
        [{'label': 'a'}],
        [['label']],
        [{'code': None, 'label': 'a'}],
    ),
    'server-default-pk-generates-itself': (
        "CREATE TABLE codes (code TEXT PRIMARY KEY DEFAULT 'generated', label TEXT)",
        [{'label': 'a'}],
        [['label']],
        [{'code': 'generated', 'label': 'a'}],
    ),
}


@pytest.mark.parametrize('ddl, rows, statements, stored', list(_INSERT_CASES.values()), ids=list(_INSERT_CASES))
def test_insert_column_selection(instance, ddl, rows, statements, stored):
    """Each run binds only the columns the caller owns; the database fills in the rest."""
    iglobal = instance.IGlobal
    iglobal.table = ddl.split()[2]
    instance.execute({'sql': ddl})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, iglobal.table)}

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
    """Compile-only: the dialect-correct form of a values-less INSERT.

    There is no live PostgreSQL or MySQL in this suite, so the cross-dialect
    claim is proven by compilation rather than execution. SQLAlchemy renders
    ``DEFAULT VALUES`` for PostgreSQL and SQLite and ``() VALUES ()`` for
    MySQL, which is the whole reason this path hands the statement no values
    instead of binding NULL itself.
    """
    instance.execute({'sql': 'CREATE TABLE ids (id INTEGER PRIMARY KEY)'})
    table = SQLTable('ids', MetaData(), autoload_with=instance.IGlobal.engine)
    statement = insert(table)

    assert str(statement.compile(dialect=postgresql.dialect(), column_keys=[])) == (
        'INSERT INTO ids DEFAULT VALUES RETURNING ids.id'
    )
    assert str(statement.compile(dialect=mysql.dialect(), column_keys=[])) == 'INSERT INTO ids () VALUES ()'
    assert str(statement.compile(dialect=sqlite.dialect(), column_keys=[])) == 'INSERT INTO ids DEFAULT VALUES'


def test_insert_leaves_a_new_not_null_default_column_to_the_database(instance):
    """A column added by DDL and picked up by refresh_schema must not bind NULL.

    The sequence the refresh tool invites: the answers table is auto-created as
    (id, q, a) with the curated map {q, a}; an agent runs ALTER TABLE ... ADD
    COLUMN created_at ... NOT NULL DEFAULT ...; the tool description tells it
    to call refresh_schema, so the next batch rebuilds the map by reflection
    and now holds created_at as well. Binding an explicit NULL there overrides
    the server default and violates NOT NULL -- and writeAnswers only logs, so
    the batch that worked before the DDL now vanishes with one log line.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'answers'

    instance._insertData([{'q': 'why', 'a': 'because'}])
    assert set(iglobal.schema) == {'q', 'a'}

    instance.execute({'sql': "ALTER TABLE answers ADD COLUMN created_at TEXT NOT NULL DEFAULT 'now'"})
    instance.refresh_schema({})

    columns = _compiled_insert_columns(instance, [{'q': 'how', 'a': 'like this'}])
    assert columns == ['q', 'a']

    rows = instance.execute({'sql': 'SELECT q, created_at FROM answers ORDER BY q'})['rows']
    assert rows == [{'q': 'how', 'created_at': 'now'}, {'q': 'why', 'created_at': 'now'}]


def test_insert_surfaces_the_drivers_refusal_of_an_ungenerated_primary_key(instance):
    """When the database does refuse the row, its own message is what comes back.

    This is the other half of removing the pre-flight rejection: the node no
    longer guesses, so a key nothing fills in has to fail at the database. The
    failure is formatted like every other insert failure -- the driver's own
    sentence, with SQLAlchemy's ``[SQL: ...]`` / ``[parameters: ...]`` echo cut
    -- and the transaction that wraps every run of the batch rolls back, so no
    row of the batch survives.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'codes'

    instance.execute({'sql': 'CREATE TABLE codes (code TEXT NOT NULL PRIMARY KEY, label TEXT)'})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'codes')}

    # SQLAlchemy announces the same condition before the database refuses it: a
    # primary key column with no default and no value. That announcement is
    # part of what this case provokes, so it is expected here, not left to
    # surface in the run's warnings.
    with pytest.warns(SAWarning, match="marked as a member of the primary key for table 'codes'"):
        with pytest.raises(RuntimeError) as excinfo:
            instance._insertData([{'code': 'kept', 'label': 'first'}, {'label': 'second'}])

    message = str(excinfo.value)
    assert 'NOT NULL constraint failed: codes.code' in message
    assert '[SQL:' not in message
    assert '[parameters:' not in message

    # One transaction wraps every run, so the row that WAS accepted is gone too.
    assert instance.execute({'sql': 'SELECT code FROM codes'})['rows'] == []


def test_a_failing_run_rolls_back_the_rows_of_every_other_run(instance):
    """Splitting a batch into runs must not split its transaction.

    All the runs share one unit of work on the pipe's connection, so a
    constraint violation in the second discards the first as well -- the
    all-or-nothing semantics a single executemany used to give for free.
    """
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'

    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT UNIQUE)'})
    instance.execute({'sql': "INSERT INTO widgets (id, label) VALUES (1, 'taken')"})
    iglobal.schema = {name: (col_type, '') for name, col_type in _table_schema(iglobal, 'widgets')}

    with pytest.raises(Exception):  # noqa: B017 - the driver's IntegrityError, whatever it is called
        instance._insertData([{'label': 'fresh'}, {'id': 9, 'label': 'taken'}])

    # The first run's row must not survive the second run's failure.
    rows = instance.execute({'sql': 'SELECT label FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'taken'}]


# ---------------------------------------------------------------------------
# _executeRawQuery always returns a dict or raises
# ---------------------------------------------------------------------------


def test_execute_raw_query_returns_a_dict_for_ddl_and_select(instance):
    """The only caller (``execute``) never has to test the result for None.

    ``_executeRawQuery`` was annotated ``dict | None`` while its body either
    returned the shaped dict or raised, so ``execute`` carried a dead None
    guard whose message ('check server logs for details') was the opaque
    string this work replaced.
    """
    ddl = instance._executeRawQuery('CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)')
    assert isinstance(ddl, dict)
    assert set(ddl) == {'rows', 'affected_rows'}

    select = instance._executeRawQuery('SELECT label FROM widgets')
    assert isinstance(select, dict)
    assert select == {'rows': [], 'affected_rows': 0}


# ---------------------------------------------------------------------------
# _validateQuery's error text on the get_sql / get_data lanes
#
# execute() is gated on IGlobal.allow_execute, but get_sql and get_data are
# not, and both carry the EXPLAIN failure back to the caller verbatim. So the
# EXPLAIN error has to be formatted the same way execute()'s is, or the
# statement echo reaches a caller who was never granted raw SQL.
# ---------------------------------------------------------------------------


def _always_generates(query):
    """Stub _buildSQLQueryOnce with an LLM that keeps proposing one query."""

    def _once(self, question_text, *, limit=250, previous_sql=None, error=None):
        return {'isValid': True, 'query': query}

    return _once


def test_validate_query_reports_the_driver_message_without_the_statement_echo(instance):
    """EXPLAIN's failure is formatted, not ``str(e)``.

    ``str()`` of a SQLAlchemy StatementError appends ``[SQL: …]`` and
    ``[parameters: …]``, so the raw string carried the whole EXPLAIN statement
    -- bind values included -- out of a helper whose callers have no
    allow_execute gate in front of them.
    """
    with instance.IGlobal.engine.connect() as conn:
        ok, message = instance.IGlobal._validateQuery(conn, "SELECT secret FROM no_such_table WHERE token = 'hunter2'")

    assert ok is False
    assert 'no such table' in message.lower()
    assert '[SQL:' not in message
    assert '[parameters:' not in message
    assert 'sqlalche.me' not in message
    assert 'hunter2' not in message


def test_validate_query_accepts_a_statement_the_database_can_plan(instance):
    """The success half of the contract is unchanged: ``(True, '')``."""
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})

    with instance.IGlobal.engine.connect() as conn:
        assert instance.IGlobal._validateQuery(conn, 'SELECT id FROM widgets') == (True, '')


@pytest.mark.parametrize('lane', ['get_sql', 'get_data'])
def test_rejection_carries_no_statement_echo(instance, monkeypatch, lane):
    """Neither lane consults allow_execute, so it is off here; the rejection must still be formatted."""
    instance.IGlobal.allow_execute = False
    instance.IGlobal.max_validation_attempts = 1
    monkeypatch.setattr(
        _TestableInstance,
        '_buildSQLQueryOnce',
        _always_generates("SELECT secret FROM no_such_table WHERE token = 'hunter2'"),
    )

    result = getattr(instance, lane)({'question': 'show me the secrets'})

    assert result['valid'] is False
    assert 'no such table' in result['error'].lower()
    assert '[SQL:' not in result['error']
    assert '[parameters:' not in result['error']
    assert 'hunter2' not in result['error']


# ---------------------------------------------------------------------------
# The database-failure predicate the three except sites share
# ---------------------------------------------------------------------------


def test_is_db_failure_answers_for_every_shape_the_except_arms_used_to_test():
    """One predicate replaces the copy-pasted SQLAlchemyError / `.orig` duck-test.

    The sites (`_executeRawQuery`, commit and rollback, `_explain`,
    `_executeSQLQuery`, `_insertData`) each have ONE `except Exception` arm
    that asks this. The cases below are exactly what the
    old arms distinguished, and the RuntimeError one is the load-bearing half:
    the `max_execute_rows` overflow must stay a re-raise, because its wording
    and its rollback are pinned by other tests.
    """
    # A SQLAlchemy error, with or without a driver original behind it.
    assert _isDbFailure(NoSuchTableError('widgets')) is True
    dbapi_error = DBAPIError.instance(
        'INSERT INTO t (v) VALUES (%(b1)s)', {'b1': 'x'}, Exception('boom'), dbapi_base_err=Exception
    )
    assert _isDbFailure(dbapi_error) is True

    # clickhouse-sqlalchemy's shape: a plain Exception carrying `.orig`.
    class _DatabaseException(Exception):
        pass

    unwrapped = _DatabaseException('Code: 47.')
    unwrapped.orig = Exception('Code: 47.')
    assert _isDbFailure(unwrapped) is True

    # Everything else, the max_execute_rows overflow above all.
    assert _isDbFailure(RuntimeError('EXECUTE query exceeded max_execute_rows=1000')) is False
    assert _isDbFailure(KeyError('table')) is False
    assert _isDbFailure(ValueError('bad params')) is False
