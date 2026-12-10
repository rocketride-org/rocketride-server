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

"""The insert lane binds only the columns the caller owns and leaves the rest to the database."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import SAWarning

from ._sqlite_node import captured_inserts, make_instance, reflected_map, statement_columns


@pytest.fixture
def instance():
    """Single-threaded instance on an in-memory SQLite database."""
    inst = make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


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
}


@pytest.mark.parametrize('ddl, rows, statements, stored', list(_INSERT_CASES.values()), ids=list(_INSERT_CASES))
def test_insert_column_selection(instance, ddl, rows, statements, stored):
    """Each run binds only the columns the caller owns; the database fills in the rest."""
    iglobal = instance.IGlobal
    iglobal.table = ddl.split()[2]
    instance.execute({'sql': ddl})
    iglobal.schema = reflected_map(iglobal)

    captured = captured_inserts(instance, rows)

    assert [statement_columns(statement) for statement, _ in captured] == statements
    for statement, parameters in captured:
        if not statement_columns(statement):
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
