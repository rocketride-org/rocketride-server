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

"""A node instance over a real SQLite engine, and the helpers the database suites share to watch and pause it."""

from __future__ import annotations

import threading

from sqlalchemy import event

import ai.common.database.db_global_base as db_global_base_module
from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.db_instance_base import DatabaseInstanceBase


class SqliteNodeGlobal(DatabaseGlobalBase):
    def _connection_params(self, config):
        return dict(config)

    def _build_connection_url(self, params):
        return 'sqlite:///:memory:'


class SqliteNodeInstance(DatabaseInstanceBase):
    def _db_display_name(self):
        return 'TestDB'

    def _db_dialect(self):
        return 'testdb'


def make_instance(engine):
    """Build an instance over the given engine, with the fields beginGlobal sets filled in by hand."""
    iglobal = SqliteNodeGlobal.__new__(SqliteNodeGlobal)
    iglobal.engine = engine
    iglobal.schema = {}
    iglobal.db_schema = {}
    iglobal.database = 'main'
    iglobal.allow_execute = True
    iglobal.max_execute_rows = 1000
    # beginGlobal gives every node its own reflection lock; the per-node lock test depends on it
    iglobal.reflect_lock = threading.Lock()

    inst = SqliteNodeInstance.__new__(SqliteNodeInstance)
    inst.IGlobal = iglobal
    return inst


def second_pipe(inst):
    """Return another pipe's instance on the same IGlobal: its own connection, the shared lock and map."""
    other = SqliteNodeInstance.__new__(SqliteNodeInstance)
    other.IGlobal = inst.IGlobal
    return other


def reflected_map(iglobal):
    """The configured table's column map as a reflection builds it, without publishing it."""
    with iglobal.engine.connect() as conn:
        return {name: (col_type, '') for name, col_type in iglobal._getTableSchema(conn, iglobal.table, publish=False)}


def captured_inserts(instance, items):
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


def statement_columns(statement):
    """Return the column names a captured INSERT binds (empty for DEFAULT VALUES)."""
    if '(' not in statement:
        return []
    inside = statement[statement.index('(') + 1 : statement.index(')')]
    return [name.strip().strip('"').strip('`') for name in inside.split(',') if name.strip()]


def compiled_insert_columns(instance, items):
    """Return the column names an _insertData batch binds in its first statement."""
    captured = captured_inserts(instance, items)
    assert captured, 'no INSERT reached the driver'
    return statement_columns(captured[0][0])


class _PausingInspector:
    """Inspector proxy that suspends one ``get_columns`` walk after its first column."""

    def __init__(self, inner, entered, release, fail):
        self._inner, self._entered, self._release, self._fail = inner, entered, release, fail

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_columns(self, table, *args, **kwargs):
        columns = self._inner.get_columns(table, *args, **kwargs)
        if self._entered.is_set():
            return columns  # one walk only; later reflections run at full speed
        return self._pause_midway(columns)

    def _pause_midway(self, columns):
        for index, column in enumerate(columns):
            if index == 1:
                self._entered.set()
                assert self._release.wait(timeout=10), 'the paused walk was never released'
                if self._fail:
                    raise RuntimeError('reflection failed midway')
            yield column


def pause_one_column_walk(monkeypatch, *, fail=False):
    """Patch inspect() so the next column walk pauses (or fails) midway; returns its (entered, release) events."""
    entered, release = threading.Event(), threading.Event()
    real_inspect = db_global_base_module.inspect
    monkeypatch.setattr(
        db_global_base_module, 'inspect', lambda target: _PausingInspector(real_inspect(target), entered, release, fail)
    )
    return entered, release
