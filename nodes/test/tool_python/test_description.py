# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""tool_python tells the model which names the sandbox withholds.

The sandbox withholds some names of its default modules (see
``ai.common.sandbox._WITHHELD``); the tool description the model reads lists
them and says that a name a default module does not offer raises an error,
naming what to use instead when the sandbox has an alternative.
"""

import sys
from types import SimpleNamespace

from ai.common.sandbox import _WITHHELD
from nodes.tool_python.IInstance import IInstance


def _description(monkeypatch) -> str:
    """The tool description for a call with no settings, off the engine's shared host."""
    monkeypatch.setattr(sys, 'argv', [a for a in sys.argv if a not in ('--hosted', '--shared-host')])
    describe = IInstance.execute.__tool_meta__['description']
    return describe(SimpleNamespace(settings={}))


def test_description_lists_every_withheld_name(monkeypatch):
    text = _description(monkeypatch)
    missing = [name for name in _WITHHELD if name not in text]
    assert missing == []


def test_description_says_an_unoffered_name_raises(monkeypatch):
    text = _description(monkeypatch)
    assert 'raises an error; when the sandbox has an alternative, the error also says what to use instead' in text


def test_description_advises_deepcopy_for_a_module_value(monkeypatch):
    text = _description(monkeypatch)
    assert (
        'For a data structure (a list, dict or set, nested ones included) copy it first with copy.deepcopy(x)' in text
    )
    assert 'A module, or a class the script did not define, stays refused' in text
    assert 'list(x)' not in text and 'x[:]' not in text


def test_description_says_type_takes_one_argument(monkeypatch):
    text = _description(monkeypatch)
    assert 'type() takes one argument' in text
    assert 'class statement' in text


def test_description_says_how_to_compare_a_library_type(monkeypatch):
    text = _description(monkeypatch)
    assert 'test it with issubclass(origin, list), which is true for a subclass too, not with == or is' in text
