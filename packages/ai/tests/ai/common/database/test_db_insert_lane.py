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

"""The insert lane binds only the columns the caller owns, and follows the column map refresh_schema rebuilds."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import SAWarning

from ._sqlite_node import make_instance, reflected_map


@pytest.fixture
def instance():
    """Single-threaded instance on an in-memory SQLite database."""
    inst = make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


def _captured_inserts(instance, items):
    """Run an _insertData batch and return every ``(statement, parameters)`` INSERT that reached the driver."""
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


def test_a_supplied_id_is_dropped_before_a_refresh_and_bound_after(instance):
    """On an auto-created table a supplied ``id`` is dropped before refresh_schema and bound after it.

    A bound ``id`` does not advance a PostgreSQL SERIAL sequence, so a later generated key can collide.
    After the refresh a row without ``id`` still leaves it to the database.
    """
    instance.IGlobal.table = 'answers'
    instance._insertData([{'q': 'why', 'a': 'because'}])

    assert set(_compiled_insert_columns(instance, [{'id': 500, 'q': 'how', 'a': 'like this'}])) == {'q', 'a'}
    instance.refresh_schema({})
    assert set(_compiled_insert_columns(instance, [{'q': 'when', 'a': 'now'}])) == {'q', 'a'}
    assert set(_compiled_insert_columns(instance, [{'id': 501, 'q': 'who', 'a': 'me'}])) == {'id', 'q', 'a'}

    rows = instance.execute({'sql': 'SELECT id, q FROM answers ORDER BY id'})['rows']
    assert [(row['id'], row['q']) for row in rows] == [(1, 'why'), (2, 'how'), (3, 'when'), (501, 'who')]


_WIDGETS = 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'
_NOTES = "CREATE TABLE notes (label TEXT, created_at TEXT NOT NULL DEFAULT 'now')"

# id: (ddl, rows, the columns each INSERT binds, the rows stored)
_INSERT_CASES = {
    'generated-only-table-one-statement-per-row': (
        'CREATE TABLE ids (id INTEGER PRIMARY KEY)',
        [{}, {}, {}],
        [[], [], []],
        [{'id': 1}, {'id': 2}, {'id': 3}],
    ),
    # Key presence is decided per row: three runs, input order kept.
    'mixed-supplied-and-generated-keys': (
        _WIDGETS,
        [{'label': 'a'}, {'id': 42, 'label': 'b'}, {'label': 'c'}],
        [['label'], ['id', 'label'], ['label']],
        [{'id': 1, 'label': 'a'}, {'id': 42, 'label': 'b'}, {'id': 43, 'label': 'c'}],
    ),
    # An explicit null on a database-owned column means "no value".
    'explicit-null-generated-key': (_WIDGETS, [{'id': None, 'label': 'a'}], [['label']], [{'id': 1, 'label': 'a'}]),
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
    # A trigger-filled uuid key reflects like this; SQLite can only show the omission.
    'text-pk-left-for-a-trigger': (
        'CREATE TABLE codes (code TEXT PRIMARY KEY, label TEXT)',
        [{'label': 'a'}],
        [['label']],
        [{'code': None, 'label': 'a'}],
    ),
}


@pytest.mark.parametrize('ddl, rows, statements, stored', list(_INSERT_CASES.values()), ids=list(_INSERT_CASES))
def test_insert_column_selection(instance, ddl, rows, statements, stored):
    """Each run binds only the columns the caller owns; the database fills in the rest."""
    iglobal = instance.IGlobal
    iglobal.table = ddl.split()[2]
    instance.execute({'sql': ddl})
    iglobal.schema = reflected_map(iglobal)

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


def test_insert_surfaces_the_drivers_refusal_of_an_ungenerated_primary_key(instance):
    """A key nothing fills in fails at the database: its sentence, no echo, and the whole batch rolled back."""
    iglobal = instance.IGlobal
    iglobal.table = 'codes'

    instance.execute({'sql': 'CREATE TABLE codes (code TEXT NOT NULL PRIMARY KEY, label TEXT)'})
    iglobal.schema = reflected_map(iglobal)

    # SQLAlchemy warns about the same condition before the database refuses it.
    with pytest.warns(SAWarning, match="marked as a member of the primary key for table 'codes'"):
        with pytest.raises(RuntimeError) as excinfo:
            instance._insertData([{'code': 'kept', 'label': 'first'}, {'label': 'second'}])

    message = str(excinfo.value)
    assert 'NOT NULL constraint failed: codes.code' in message
    assert '[SQL:' not in message
    assert '[parameters:' not in message

    # One transaction wraps every run, so the row that WAS accepted is gone too.
    assert instance.execute({'sql': 'SELECT code FROM codes'})['rows'] == []


def test_refresh_schema_rebuilds_the_insert_lane_column_map(instance):
    """refresh_schema rebuilds ``IGlobal.schema`` from its own walk: added and dropped columns reach the next insert."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    iglobal.schema = reflected_map(iglobal)

    for ddl, row, bound in (
        ('ADD COLUMN size INTEGER', {'label': 'a', 'size': 7}, ['label', 'size']),
        ('DROP COLUMN size', {'label': 'b', 'size': 7}, ['label']),
    ):
        instance.execute({'sql': f'ALTER TABLE widgets {ddl}'})
        instance.refresh_schema({})
        assert iglobal.schema == reflected_map(iglobal)
        assert _compiled_insert_columns(instance, [row]) == bound

    assert instance.execute({'sql': 'SELECT label FROM widgets ORDER BY label'})['rows'] == [
        {'label': 'a'},
        {'label': 'b'},
    ]
