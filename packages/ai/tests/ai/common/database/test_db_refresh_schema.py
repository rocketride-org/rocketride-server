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

"""refresh_schema re-reflects the database, so DDL run after task start becomes visible, and publishes all or nothing."""

from __future__ import annotations

import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError, NoSuchTableError

import ai.common.database.db_global_base as db_global_base_module
from ai.common.database.db_instance_base import _format_table

from ._sqlite_node import make_instance


@pytest.fixture
def instance():
    """Single-threaded instance on an in-memory SQLite database."""
    inst = make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


def test_refresh_schema_sees_a_table_created_after_startup(instance):
    """refresh_schema re-reflects; get_schema keeps serving the task-start snapshot until then."""
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    assert instance.get_schema({}) == {'database': 'main', 'tables': {}}

    refreshed = instance.refresh_schema({})
    assert [c['column'] for c in refreshed['tables']['widgets']['columns']] == ['id', 'label']
    assert instance.get_schema({'table': 'widgets'})['tables']['widgets'] == refreshed['tables']['widgets']


def test_refresh_schema_matches_get_schema_shape(instance):
    """Apart from a UTC refreshed_at, both tools return the same payload; any input is ignored."""
    instance.execute({'sql': 'CREATE TABLE makers (id INTEGER PRIMARY KEY, name TEXT)'})
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, maker_id INTEGER REFERENCES makers (id))'})
    refreshed = instance.refresh_schema({'unexpected': 1})

    assert re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+00:00$', refreshed.pop('refreshed_at'))
    assert refreshed == instance.get_schema({})
    assert refreshed['tables']['widgets']['foreign_keys'] == [
        {'columns': ['maker_id'], 'referred_table': 'makers', 'referred_columns': ['id']}
    ]


_LABEL = {'columns': [{'column': 'label', 'type': 'TEXT'}]}
# id: (reflected table, formatted table)
_FORMAT_CASES = {
    'full': (
        {'columns': [('id', 'INTEGER')], 'primary_key': ['id'], 'foreign_keys': ['fk']},
        {'columns': [{'column': 'id', 'type': 'INTEGER'}], 'primary_key': ['id'], 'foreign_keys': ['fk']},
    ),
    'empty-keys-omitted': ({'columns': [('label', 'TEXT')], 'primary_key': [], 'foreign_keys': []}, _LABEL),
    'missing-keys-omitted': ({'columns': [('label', 'TEXT')]}, _LABEL),
}


@pytest.mark.parametrize('table_info, expected', list(_FORMAT_CASES.values()), ids=list(_FORMAT_CASES))
def test_format_table(table_info, expected):
    """The per-table shape both schema tools share: empty or missing optional keys are omitted."""
    assert _format_table(table_info) == expected


def test_refresh_schema_replaces_both_caches_when_a_table_is_dropped(instance):
    """Re-reflection replaces the schema and the insert lane's column map; it does not merge into them."""
    instance.IGlobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    instance.refresh_schema({})

    instance.execute({'sql': 'DROP TABLE widgets'})
    assert instance.refresh_schema({})['tables'] == {}
    assert instance.get_schema({})['tables'] == {}
    assert instance.IGlobal.schema == {}


def _permission_denied(name):
    orig = Exception(f'permission denied for table {name}')
    return DBAPIError.instance(f'PRAGMA table_info("{name}")', {}, orig, dbapi_base_err=Exception)


def _reflection_that_fails_on(monkeypatch, table_name, error, extra_table):
    """Make ``get_columns(table_name)`` raise ``error(table_name)``; ``extra_table`` lists it as if dropped mid-walk."""
    real_inspect = db_global_base_module.inspect

    class _FailingInspector:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def get_table_names(self, *args, **kwargs):
            return [*self._inner.get_table_names(*args, **kwargs), *([table_name] if extra_table else [])]

        def get_columns(self, name, *args, **kwargs):
            if name == table_name:
                raise error(name)
            return self._inner.get_columns(name, *args, **kwargs)

    monkeypatch.setattr(db_global_base_module, 'inspect', lambda engine: _FailingInspector(real_inspect(engine)))


# id: (the table whose reflection fails, the error, listed though gone, the whole message)
_REFRESH_FAILURES = {
    'driver-sentence-without-echo': (
        'widgets',
        _permission_denied,
        False,
        'Schema refresh failed: permission denied for table widgets',
    ),
    # NoSuchTableError carries only the table name, so it is named in a sentence
    'table-dropped-mid-walk': (
        'ghost',
        NoSuchTableError,
        True,
        'Schema refresh failed: table "ghost" disappeared while it was being reflected',
    ),
}


@pytest.mark.parametrize('table, error, extra, message', list(_REFRESH_FAILURES.values()), ids=list(_REFRESH_FAILURES))
def test_a_failed_refresh_publishes_nothing(instance, monkeypatch, table, error, extra, message):
    """All or nothing: one sentence for the caller, both caches as they were, and the lock released."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)'})
    instance.refresh_schema({})
    db_schema_before, schema_before = dict(iglobal.db_schema), dict(iglobal.schema)

    instance.execute({'sql': 'CREATE TABLE gadgets (id INTEGER PRIMARY KEY)'})
    _reflection_that_fails_on(monkeypatch, table, error, extra)
    with pytest.raises(RuntimeError) as excinfo:
        instance.refresh_schema({})

    assert str(excinfo.value) == message
    assert (iglobal.db_schema, iglobal.schema) == (db_schema_before, schema_before)
    assert iglobal.reflect_lock.acquire(timeout=5)
    iglobal.reflect_lock.release()


def test_a_global_that_never_ran_begin_global_names_the_missing_lock(instance):
    """The ``reflect_lock = None`` default fails with a sentence naming beginGlobal, not a TypeError."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    iglobal.reflect_lock = None

    with pytest.raises(RuntimeError) as insert_error:
        instance._insertData([{'label': 'a', 'size': 7}])
    with pytest.raises(RuntimeError) as refresh_error:
        instance.refresh_schema({})

    sentence = 'reflect_lock is created in beginGlobal; this global never ran it'
    assert str(insert_error.value) == sentence
    assert str(refresh_error.value) == f'Schema refresh failed: {sentence}'
