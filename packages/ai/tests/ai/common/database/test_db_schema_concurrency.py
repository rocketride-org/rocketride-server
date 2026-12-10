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

"""The insert lane's column map under concurrency: a batch never reads it half built, and the lock is per node."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import Text, create_engine

from ai.common.database.db_global_base import DatabaseGlobalBase

from ._sqlite_node import make_instance, pause_one_column_walk, second_pipe


@pytest.fixture
def file_instance(tmp_path):
    """Instance on a file-backed SQLite database: one connection per thread, one set of tables."""
    engine = create_engine(f'sqlite:///{tmp_path / "test.db"}', connect_args={'check_same_thread': False})
    inst = make_instance(engine)
    yield inst
    engine.dispose()


def _in_thread(errors, fn, *args):
    """Start ``fn(*args)`` on a thread, appending whatever it raises to ``errors``."""

    def _run():
        try:
            fn(*args)
        except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
            errors.append(exc)

    thread = threading.Thread(target=_run)
    thread.start()
    return thread


def _join(*threads):
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)


def test_a_concurrent_insert_waits_for_the_schema_rebuild(file_instance, monkeypatch):
    """A second pipe's insert waits on the reflection lock, never building its row from a half-rebuilt map."""
    inst, iglobal, errors = file_instance, file_instance.IGlobal, []
    iglobal.table = 'widgets'
    inst.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
    entered, release = pause_one_column_walk(monkeypatch)

    rebuilder = _in_thread(errors, inst._insertData, [{'label': 'a', 'size': 1}])
    assert entered.wait(timeout=10), 'the rebuild never started'
    reader = _in_thread(errors, second_pipe(inst)._insertData, [{'label': 'b', 'size': 2}])
    # Under the lock the reader cannot finish while the rebuild is paused, so this times out
    reader.join(timeout=0.5)
    release.set()

    _join(rebuilder, reader)
    assert errors == []
    rows = inst.execute({'sql': 'SELECT label, size FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'a', 'size': 1}, {'label': 'b', 'size': 2}]


def test_a_refresh_does_not_block_another_nodes_insert(tmp_path, monkeypatch):
    """One node's paused refresh does not stall a DIFFERENT node's insert: the lock is per node."""
    nodes = [
        make_instance(create_engine(f'sqlite:///{tmp_path / name}', connect_args={'check_same_thread': False}))
        for name in ('a.db', 'b.db')
    ]
    try:
        for node in nodes:
            node.IGlobal.table = 'widgets'
            node.execute({'sql': 'CREATE TABLE widgets (label TEXT, size INTEGER)'})
        inst_a, inst_b = nodes
        entered, release = pause_one_column_walk(monkeypatch)
        errors: list[BaseException] = []

        refresher = _in_thread(errors, inst_a.refresh_schema, {})
        assert entered.wait(timeout=10), 'the refresh never reached the column walk'
        inserter = _in_thread(errors, inst_b._insertData, [{'label': 'b', 'size': 2}])
        # Inside the paused walk's own 10s timeout, so the refresh still holds its lock either way
        inserter.join(timeout=5)
        insert_finished = not inserter.is_alive()
        release.set()

        _join(refresher, inserter)
        assert insert_finished, "the second node's insert waited for the first node's refresh"
        assert errors == []
        assert inst_b.execute({'sql': 'SELECT label, size FROM widgets'})['rows'] == [{'label': 'b', 'size': 2}]
    finally:
        for node in nodes:
            node.IGlobal.engine.dispose()


def test_a_concurrent_insert_waits_for_the_auto_created_column_map(file_instance, monkeypatch):
    """The auto-create path publishes its column map whole, so a second pipe's batch drops no column."""
    inst, iglobal, errors = file_instance, file_instance.IGlobal, []
    iglobal.table = 'widgets'
    entered, release = threading.Event(), threading.Event()
    calls = []

    class _PausingText(Text):
        def __str__(self):
            """Stringify as TEXT, pausing once on the second column of the fill loop."""
            calls.append(1)
            if len(calls) == 2:
                entered.set()
                assert release.wait(timeout=10), 'the paused fill loop was never released'
            return 'TEXT'

    monkeypatch.setattr(DatabaseGlobalBase, '_inferColumnType', lambda self, value: _PausingText)

    creator = _in_thread(errors, inst._insertData, [{'label': 'a', 'size': 'one', 'colour': 'red'}])
    assert entered.wait(timeout=10), 'the auto-create never reached its fill loop'
    # The table exists and the shared map holds none of its columns yet, never a part of them
    assert iglobal.schema == {}
    reader = _in_thread(errors, second_pipe(inst)._insertData, [{'label': 'b', 'size': 'two', 'colour': 'blue'}])
    reader.join(timeout=0.5)
    release.set()

    _join(creator, reader)
    assert errors == []
    rows = inst.execute({'sql': 'SELECT label, size, colour FROM widgets ORDER BY label'})['rows']
    assert rows == [{'label': 'a', 'size': 'one', 'colour': 'red'}, {'label': 'b', 'size': 'two', 'colour': 'blue'}]
