# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A vector store node announces Vector Explorer as its front end, once per control.

The note is the node's Explore button on the canvas (``open-tool``, published
with ``monitorUser``). Vector Explorer talks to a store only through its tools,
and its picker lists the nodes whose ``classType`` holds both ``store`` and
``tool``, so those nodes announce it, and only while they expose their tools.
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


def _store_nodes(*, tool: bool) -> list[str]:
    """The folders of the ``store`` nodes that are (or are not) also a ``tool``, read from their services."""
    found = set()
    for path in _NODES.glob('*/services*.json'):
        declared = re.search(r'^\s*"classType"\s*:\s*(\[[^\]]*\])', path.read_text(encoding='utf-8'), re.MULTILINE)
        kinds = json.loads(declared.group(1)) if declared else []
        if 'store' in kinds and ('tool' in kinds) is tool:
            found.add(path.parent.name)
    return sorted(found)


@pytest.fixture
def sent(monkeypatch) -> list:
    """The notes the store base publishes; ``depends`` stood in, so importing a node installs nothing."""
    from ai.common.store import store_instance_base

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    notes: list = []
    monkeypatch.setattr(store_instance_base, 'monitorUser', notes.append, raising=False)
    return notes


def _global(node_id: str = 'store_1', **values):
    """One control's IGlobal, as far as the note reads it: the node's identity and its tool switch."""
    return SimpleNamespace(config=SimpleNamespace(node=SimpleNamespace(id=node_id)), **values)


def _begin(node: str, glb) -> None:
    """Begin one binding of a node on a control, as the engine does."""
    cls = importlib.import_module(f'nodes.{node}.IInstance').IInstance
    instance = object.__new__(cls)
    instance.IGlobal = glb
    instance._settings = {}
    instance.beginInstance()


@pytest.mark.parametrize('node', _store_nodes(tool=True))
def test_a_store_with_its_tools_on_announces_vector_explorer_once_per_control(sent, node):
    """Two bindings of one control send one note; another control sends its own."""
    glb = _global('store_1', expose_tools=True)
    _begin(node, glb)
    _begin(node, glb)
    assert sent == [
        [{'button-text': 'Explore', 'open-tool': 'rocketride.vector', 'nodeId': 'store_1', 'address': '{address}'}]
    ]

    _begin(node, _global('store_2', expose_tools=True))
    assert [notes[0]['nodeId'] for notes in sent] == ['store_1', 'store_2']


@pytest.mark.parametrize('node', _store_nodes(tool=True))
def test_a_store_with_its_tools_off_announces_nothing(sent, node):
    """The app could only show an error for such a node, so it gets no button."""
    _begin(node, _global(expose_tools=False))
    assert sent == []


@pytest.mark.parametrize('node', _store_nodes(tool=False))
def test_a_store_that_is_no_tool_does_not_have_the_announcement(node, monkeypatch):
    """The app's picker refuses a store without the ``tool`` class (Elasticsearch, OpenSearch)."""
    from ai.common.store import StoreInstanceBase

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    assert not issubclass(importlib.import_module(f'nodes.{node}.IInstance').IInstance, StoreInstanceBase)


def test_a_note_that_could_not_go_out_fails_no_call_and_is_tried_again(sent, monkeypatch):
    """No identity or a refusing monitor costs the button only; the control's next binding sends it."""
    from ai.common.store import store_instance_base

    def refuse(_notes):
        raise RuntimeError('no monitor')

    _begin('rocketride_vector', _global('', expose_tools=True))
    assert sent == []

    glb = _global(expose_tools=True)
    with monkeypatch.context() as patch:
        patch.setattr(store_instance_base, 'monitorUser', refuse, raising=False)
        _begin('rocketride_vector', glb)
    _begin('rocketride_vector', glb)
    assert len(sent) == 1
