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

"""The insert lane after refresh_schema and after a failed rebuild: it follows the new map, or raises."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from ._sqlite_node import compiled_insert_columns, make_instance, pause_one_column_walk, reflected_map


@pytest.fixture
def instance():
    """Single-threaded instance on an in-memory SQLite database."""
    inst = make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


def test_a_supplied_id_is_dropped_before_a_refresh_and_bound_after(instance):
    """On an auto-created table a supplied ``id`` is dropped before refresh_schema and bound after it.

    A bound ``id`` does not advance a PostgreSQL SERIAL sequence, so a later generated key can collide.
    After the refresh a row without ``id`` still leaves it to the database.
    """
    instance.IGlobal.table = 'answers'
    instance._insertData([{'q': 'why', 'a': 'because'}])

    assert set(compiled_insert_columns(instance, [{'id': 500, 'q': 'how', 'a': 'like this'}])) == {'q', 'a'}
    instance.refresh_schema({})
    assert set(compiled_insert_columns(instance, [{'q': 'when', 'a': 'now'}])) == {'q', 'a'}
    assert set(compiled_insert_columns(instance, [{'id': 501, 'q': 'who', 'a': 'me'}])) == {'id', 'q', 'a'}

    rows = instance.execute({'sql': 'SELECT id, q FROM answers ORDER BY id'})['rows']
    assert [(row['id'], row['q']) for row in rows] == [(1, 'why'), (2, 'how'), (3, 'when'), (501, 'who')]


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
        assert compiled_insert_columns(instance, [row]) == bound

    assert instance.execute({'sql': 'SELECT label FROM widgets ORDER BY label'})['rows'] == [
        {'label': 'a'},
        {'label': 'b'},
    ]


def test_refresh_schema_replaces_both_caches_when_a_table_is_dropped(instance):
    """Re-reflection replaces the schema and the insert lane's column map; it does not merge into them."""
    instance.IGlobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT)'})
    instance.refresh_schema({})

    instance.execute({'sql': 'DROP TABLE widgets'})
    assert instance.refresh_schema({})['tables'] == {}
    assert instance.get_schema({})['tables'] == {}
    assert instance.IGlobal.schema == {}


def test_a_failed_rebuild_raises_publishes_nothing_and_frees_the_lock(instance, monkeypatch):
    """A rebuild that dies midway fails the batch, never drops it; no map is published, and the lock is free again."""
    iglobal = instance.IGlobal
    iglobal.table = 'widgets'
    instance.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    pause_one_column_walk(monkeypatch, fail=True)[1].set()

    with pytest.raises(RuntimeError, match='Table "widgets" schema could not be retrieved.'):
        instance._insertData([{'label': 'a', 'size': 1}])
    assert iglobal.schema == {}
    assert iglobal.reflect_lock.acquire(blocking=False)
    iglobal.reflect_lock.release()

    # Over an earlier map the failed walk leaves that map, not a reset or half-built one
    stale = {'stale_column': ('TEXT', 'from an earlier reflection')}
    iglobal.schema = dict(stale)
    pause_one_column_walk(monkeypatch, fail=True)[1].set()
    with iglobal.engine.connect() as conn:
        assert iglobal._getTableSchema(conn, 'widgets') is None
    assert iglobal.schema == stale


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
