# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The ClickHouse node tells agents it has no transactions, and closes its sockets when a pipe ends.

clickhouse-sqlalchemy's native connector makes ``commit`` and ``rollback`` no-ops and ClickHouse has no savepoints,
so ``IInstance`` overrides the shared ``_hasTransactions`` hook. The shared tool descriptions read it; their wording
is covered by ``packages/ai/tests/database/test_pipe_transactions.py``. This pins that the real node opts out, so an
agent reading the ClickHouse tools is never told its work can be rolled back.

The same connector's ``close()`` does nothing either, and clickhouse-driver's client has no finalizer, so the node's
engine disconnects the client whenever SQLAlchemy closes a connection: a pipe that ends leaves no socket open.
"""

import contextlib
import importlib
import sys
import types
from pathlib import Path

import pytest
from sqlalchemy.pool import NullPool

from ai.common.database import DatabaseInstanceBase

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_clickhouse'


@contextlib.contextmanager
def _load_node():
    """Load db_clickhouse's IGlobal and IInstance without running the package ``__init__``.

    The ``__init__`` calls ``depends()`` for the package; a bare package module with the node directory as its
    path lets ``IInstance``'s relative import of ``IGlobal`` resolve. Every ``db_clickhouse`` entry (or its
    absence) is recorded before anything loads; the registered ones are set aside through monkeypatch, so the
    load builds fresh modules from the node directory and the real objects come back when it ends, and a
    ``db_clickhouse`` module the load added is removed again. Modules imported for the first time from outside
    the node are real and stay, as after any import: removing them would make the next importer build a copy.

    Yields:
        The two classes, as ``node.IGlobal`` and ``node.IInstance``.
    """
    package = types.ModuleType('db_clickhouse')
    package.__path__ = [str(NODE_DIR)]
    with pytest.MonkeyPatch.context() as mp:
        before = set(sys.modules)
        for name in [name for name in before if name == 'db_clickhouse' or name.startswith('db_clickhouse.')]:
            mp.delitem(sys.modules, name)
        mp.setitem(sys.modules, 'db_clickhouse', package)
        try:
            # IInstance imports IGlobal, so both are loaded from the node directory
            instance_module = importlib.import_module('db_clickhouse.IInstance')
            global_module = importlib.import_module('db_clickhouse.IGlobal')
            yield types.SimpleNamespace(IGlobal=global_module.IGlobal, IInstance=instance_module.IInstance)
        finally:
            for name in [name for name in sys.modules if name.startswith('db_clickhouse.') and name not in before]:
                del sys.modules[name]


@pytest.fixture(scope='module')
def node():
    """Load db_clickhouse's IGlobal and IInstance without running the package ``__init__``.

    Yields:
        The two classes, as ``node.IGlobal`` and ``node.IInstance``.
    """
    with _load_node() as loaded:
        yield loaded


def _describe(inst, name):
    """The description an agent reads for one of the node's tools."""
    return getattr(DatabaseInstanceBase, name).__tool_meta__['description'](inst)


def test_clickhouse_has_no_transactions(node):
    """The node overrides the hook the shared descriptions read."""
    inst = node.IInstance.__new__(node.IInstance)

    assert inst._hasTransactions() is False


def test_clickhouse_tools_promise_no_rollback(node):
    """``execute``, ``begin``, ``commit`` and ``rollback`` all say that nothing is ever undone."""
    inst = node.IInstance.__new__(node.IInstance)

    assert 'ClickHouse has no transactions' in _describe(inst, 'execute')
    assert 'rollback to savepoint' not in _describe(inst, 'execute')
    assert _describe(inst, 'begin').startswith('ClickHouse has no transactions: begin opens none.')
    assert _describe(inst, 'commit').startswith('End what begin started on this pipe. It commits nothing')
    assert _describe(inst, 'rollback').startswith('End what begin started on this pipe. This undoes nothing')


def test_the_engine_pools_nothing_and_disconnects_the_driver_on_every_close(node):
    """Closing a connection (an ordinary close or an invalidation alike) disconnects clickhouse-driver's client."""
    glb = node.IGlobal.__new__(node.IGlobal)
    engine = glb._create_engine('clickhouse+native://user:pass@localhost:9000/db')
    assert isinstance(engine.pool, NullPool)

    # SQLAlchemy fires the pool's close event for each DBAPI connection it closes; the client is disconnected
    calls = []
    dbapi_connection = types.SimpleNamespace(transport=types.SimpleNamespace(disconnect=lambda: calls.append(1)))
    engine.pool.dispatch.close(dbapi_connection, None)
    assert calls == [1]

    # A connection whose client is missing (a connect that failed half-way) or already gone is no failure
    engine.pool.dispatch.close(types.SimpleNamespace(), None)

    def gone():
        """Fail the way a client whose server dropped the socket fails."""
        raise OSError('socket already closed')

    engine.pool.dispatch.close(types.SimpleNamespace(transport=types.SimpleNamespace(disconnect=gone)), None)
    engine.dispose()
