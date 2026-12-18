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
The tool_git tests leave sys.modules as they found it.

test_tools.py loads tool_git against stand-ins (a MagicMock pygit2 among them) and loads a second copy of
git_repo.py against the real pygit2. Each load must leave every sys.modules entry as the same object, or the
same absence, so a later test in the same worker that imports pygit2 or tool_git gets the real module.
"""

import importlib
import sys
from pathlib import Path
from unittest.mock import NonCallableMock, patch

import pytest

from . import test_tools

NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
_ABSENT = object()

try:
    import pygit2
except ImportError:  # not installed outside the engine
    pygit2 = None


def _differences(before: dict) -> tuple:
    """The entries that are no longer the same object (or absence), and the entries added since *before*."""
    changed = sorted(name for name, module in before.items() if sys.modules.get(name, _ABSENT) is not module)
    added = sorted(set(sys.modules) - set(before))
    return changed, added


def _stub_entries() -> list:
    """The pygit2 and tool_git entries in sys.modules that are stand-ins rather than modules loaded from disk."""
    names = [name for name in sys.modules if name.split('.')[0] in ('pygit2', 'tool_git')]
    return sorted(name for name in names if isinstance(sys.modules[name], NonCallableMock))


def test_the_stubbed_load_puts_back_a_registered_tool_git_and_pygit2(monkeypatch) -> None:
    """With the real pygit2 and tool_git registered, the stubbed load builds its own copies and puts the real ones back."""
    if pygit2 is None:
        pytest.skip('pygit2 is not installed, so the real tool_git cannot be imported')
    monkeypatch.syspath_prepend(str(NODES_DIR))

    # patch.dict removes the real tool_git this test imports once the test ends
    with patch.dict(sys.modules):
        real = importlib.import_module('tool_git.IInstance')
        package = sys.modules['tool_git']
        before, attributes = dict(sys.modules), dict(vars(package))

        loaded = test_tools._load_tool_git()

        assert _differences(before) == ([], [])
        assert dict(vars(package)) == attributes
        assert loaded.IInstance is not real and loaded.IInstance.pygit2 is test_tools._pygit2_stub
        assert sys.modules['pygit2'] is pygit2


def test_the_stubbed_load_adds_nothing_when_tool_git_is_not_registered() -> None:
    """Without tool_git registered, the stubbed load leaves pygit2 (or its absence) and adds no tool_git entry."""
    before = dict(sys.modules)

    test_tools._load_tool_git()

    assert _differences(before) == ([], [])
    assert sys.modules.get('pygit2', _ABSENT) is (pygit2 if pygit2 is not None else _ABSENT)


def test_the_real_git_repo_load_leaves_sys_modules_as_it_found_it() -> None:
    """Loading git_repo.py against the real pygit2 swaps in the depends stand-in only while it runs."""
    before = dict(sys.modules)

    if pygit2 is None:
        with pytest.raises(ImportError):
            test_tools._load_real_git_repo()
    else:
        assert test_tools._load_real_git_repo().pygit2 is pygit2

    assert _differences(before) == ([], [])


def test_a_later_import_gets_the_real_modules(monkeypatch) -> None:
    """After test_tools has run in this worker, pygit2 and tool_git import as the real modules."""
    assert _stub_entries() == []
    if pygit2 is None:
        assert 'pygit2' not in sys.modules
        return
    assert importlib.import_module('pygit2') is pygit2 and pygit2.__file__
    monkeypatch.syspath_prepend(str(NODES_DIR))
    with patch.dict(sys.modules):
        git_repo = importlib.import_module('tool_git.git_repo')
        assert git_repo.pygit2 is pygit2 and git_repo.__file__
