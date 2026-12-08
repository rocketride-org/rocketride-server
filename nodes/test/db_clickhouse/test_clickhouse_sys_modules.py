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
"""
The db_clickhouse test loaders leave the real db_clickhouse modules in sys.modules.

test_clickhouse_dsn.py and test_clickhouse_transactions.py load the node's modules under a synthetic package.
When the load ends, each db_clickhouse entry must be the same object it was before (or absent, as before), and
no module built under the synthetic package may stay registered, so a later test imports the real node.
"""

import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from . import test_clickhouse_dsn, test_clickhouse_transactions

NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
_ABSENT = object()
_LOADERS = {'dsn': test_clickhouse_dsn._load_node, 'transactions': test_clickhouse_transactions._load_node}


def _node_entries() -> dict:
    """The db_clickhouse entries in sys.modules, by name."""
    return {name: module for name, module in sys.modules.items() if name.split('.')[0] == 'db_clickhouse'}


def _differences(before: dict) -> tuple:
    """The entries that are no longer the same object (or absence), and the entries added since *before*."""
    changed = sorted(name for name, module in before.items() if sys.modules.get(name, _ABSENT) is not module)
    added = sorted(set(sys.modules) - set(before))
    return changed, added


@pytest.mark.parametrize('loader', sorted(_LOADERS))
def test_the_loader_puts_back_the_registered_real_modules(monkeypatch, loader) -> None:
    """With the real package, IGlobal and IInstance registered, the loader builds its own and puts them back."""
    monkeypatch.syspath_prepend(str(NODES_DIR))

    # patch.dict removes the real db_clickhouse modules this test imports once the test ends
    with patch.dict(sys.modules):
        real_instance = importlib.import_module('db_clickhouse.IInstance')
        real = _node_entries()
        assert {'db_clickhouse', 'db_clickhouse.IGlobal', 'db_clickhouse.IInstance'} <= set(real)
        before, attributes = dict(sys.modules), dict(vars(real['db_clickhouse']))

        with _LOADERS[loader]() as loaded:
            built = loaded if loader == 'dsn' else loaded.IGlobal
            assert built is not real['db_clickhouse.IGlobal'].IGlobal
            assert sys.modules['db_clickhouse'] is not real['db_clickhouse']

        assert _differences(before) == ([], [])
        assert dict(vars(real['db_clickhouse'])) == attributes
        assert sys.modules['db_clickhouse.IInstance'] is real_instance


@pytest.mark.parametrize('loader', sorted(_LOADERS))
def test_the_loader_leaves_no_node_module_when_none_was_registered(loader) -> None:
    """With no db_clickhouse module registered, none is registered after the load either."""
    with patch.dict(sys.modules):
        for name in _node_entries():
            del sys.modules[name]
        before = dict(sys.modules)

        with _LOADERS[loader]():
            assert 'db_clickhouse.IGlobal' in sys.modules

        changed, added = _differences(before)
        assert changed == [] and _node_entries() == {}
        # Anything else the load imported for the first time is a real module loaded from disk
        assert [name for name in added if getattr(sys.modules[name], '__file__', None) is None] == []


def test_a_later_import_gets_the_real_node(monkeypatch) -> None:
    """After the loaders have run in this worker, db_clickhouse imports from the node directory as a real package."""
    # The synthetic package has no __file__; a real db_clickhouse another test imported is fine
    assert [name for name, module in _node_entries().items() if getattr(module, '__file__', None) is None] == []
    monkeypatch.syspath_prepend(str(NODES_DIR))
    with patch.dict(sys.modules):
        instance = importlib.import_module('db_clickhouse.IInstance')
        package = sys.modules['db_clickhouse']
        assert package.__file__ and Path(instance.__file__).parent == NODES_DIR / 'db_clickhouse'
        assert sys.modules['db_clickhouse.IGlobal'].IGlobal is instance.IGlobal
