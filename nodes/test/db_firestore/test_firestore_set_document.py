# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""set_document refuses ``data`` that is not an object; it used to write an empty document and report success."""

import importlib
import sys
import types

import pytest


class _Collection:
    """A Firestore collection that records every write."""

    def __init__(self, writes):
        self.writes = writes

    def add(self, data):
        self.writes.append(data)
        return None, types.SimpleNamespace(id='new-id')

    def document(self, document_id):
        return types.SimpleNamespace(set=lambda data, merge: self.writes.append(data))


@pytest.fixture
def node(monkeypatch):
    """The node's IInstance on a client that records writes (installer stubbed, as the sibling tests do)."""
    depends = types.ModuleType('depends')
    depends.depends = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    module = importlib.import_module('nodes.db_firestore.IInstance')
    writes = []
    inst = module.IInstance()
    inst.IGlobal = types.SimpleNamespace(client=types.SimpleNamespace(collection=lambda name: _Collection(writes)))
    return inst, writes


@pytest.mark.parametrize('data', ['{"a": 1}', [{'a': 1}], None], ids=['json-text', 'list', 'missing'])
def test_data_that_is_not_an_object_is_refused_and_nothing_is_written(node, data):
    inst, writes = node
    args = {'collection': 'orders'} if data is None else {'collection': 'orders', 'data': data}
    reply = inst.set_document(args)
    assert reply.startswith('Error: data is required and must be a JSON object')
    assert writes == []


def test_an_object_is_written(node):
    inst, writes = node
    assert inst.set_document({'collection': 'orders', 'data': {'a': 1}}) == (
        'Successfully added document with ID new-id to orders.'
    )
    assert writes == [{'a': 1}]
