# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The RocketRide vector store announces Vector Explorer as its front end, once per control.

The note is the node's Explore button on the canvas (``open-tool``, published
with ``monitorUser``). Vector Explorer reaches a store only through its tools,
so the node announces it only while they are exposed, which is off by default.
No other store announces anything: theirs have no such switch, so every
pipeline that uses one would show the button.
"""

from __future__ import annotations

import importlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'
_VECTOR = 'rocketride_vector'


def _other_stores() -> list[str]:
    """The folders of every other ``store`` node, read from their services."""
    found = set()
    for path in _NODES.glob('*/services*.json'):
        declared = re.search(r'^\s*"classType"\s*:\s*(\[[^\]]*\])', path.read_text(encoding='utf-8'), re.MULTILINE)
        if declared and 'store' in json.loads(declared.group(1)):
            found.add(path.parent.name)
    return sorted(found - {_VECTOR})


@pytest.fixture
def sent(monkeypatch) -> list:
    """The ``open-tool`` notes published; ``depends`` stood in, so importing a node installs nothing."""
    from ai.common import open_tool

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    notes: list = []
    monkeypatch.setattr(open_tool, 'monitorUser', notes.append)
    return notes


def _control(node_id: str = 'store_1', **config):
    """The node's IGlobal, begun on a stored config that the engine's own schema resolves."""
    glb = importlib.import_module(f'nodes.{_VECTOR}.IGlobal').IGlobal()
    glb.glb = SimpleNamespace(id=node_id, logicalType=f'rocketride.{_VECTOR}', connConfig=config)
    glb.beginGlobal()
    return glb


def _begin(glb, node: str = _VECTOR) -> None:
    """Begin one binding of a node on a control, as the engine does."""
    instance = object.__new__(importlib.import_module(f'nodes.{node}.IInstance').IInstance)
    instance.IGlobal = glb
    instance._settings = {}
    instance.beginInstance()


def test_with_its_tools_on_the_node_announces_vector_explorer_once_per_control(sent):
    """Two bindings of one control send one note; another control sends its own."""
    glb = _control('store_1', expose_tools=True)
    _begin(glb)
    _begin(glb)
    assert sent == [
        [{'button-text': 'Explore', 'open-tool': 'rocketride.vector', 'nodeId': 'store_1', 'address': '{address}'}]
    ]

    _begin(_control('store_2', expose_tools=True))
    assert [notes[0]['nodeId'] for notes in sent] == ['store_1', 'store_2']


def test_with_the_default_config_the_node_announces_nothing(sent):
    """Expose as tools is off until someone turns it on, and the app could only show an error."""
    _begin(_control())
    assert sent == []


@pytest.mark.parametrize('node', _other_stores())
def test_no_other_store_announces_anything_even_with_tools_on(sent, node):
    """Their tools are always on, with no setting to turn them off."""
    identity = SimpleNamespace(node=SimpleNamespace(id='store_1'))
    _begin(SimpleNamespace(config=identity, expose_tools=True), node)
    assert sent == []


def test_a_note_that_could_not_go_out_fails_no_call_and_is_tried_again(sent, monkeypatch):
    """A refusing monitor costs the button only; the control's next binding sends the note."""
    from ai.common import open_tool

    def refuse(_notes):
        raise RuntimeError('no monitor')

    glb = _control(expose_tools=True)
    with monkeypatch.context() as patch:
        patch.setattr(open_tool, 'monitorUser', refuse)
        _begin(glb)
    _begin(glb)
    assert len(sent) == 1
