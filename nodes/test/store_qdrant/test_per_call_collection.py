# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Qdrant node's collection is chosen per call, and its service scopes it.

``vector.collection`` is a per-call parameter (``"param": true, "tool": false``) and the setting the node's
``qdrant`` connection scopes (``{"field": "collection"}``): a pipe's ``parameters`` map may name it, a call may
set it, and the node checks each call's collection against its connection (``StoreGlobalBase``).
"""

import importlib.util
import json
from pathlib import Path

from ai.common.parameters import resolve_call_params, validate_parameters

#: The repository root (this file is nodes/test/store_qdrant/).
REPO = Path(__file__).resolve().parents[3]


def _definition():
    """This tree's services.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_qdrant', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'store_qdrant' / 'services.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


def _pipeline(config, parameters=None):
    """
    A one-store pipeline whose parameters map lets a call choose the collection.

    Its provider is the engine's own ``qdrant``: a config view resolves only
    a registered service, and the node test run syncs this tree's nodes into
    the engine first.
    """
    return {
        'schema': 2,
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'store_1', 'provider': 'rocketride.qdrant', 'name': 'Qdrant', 'config': config}],
        'parameters': parameters if parameters is not None else {'collection': 'store_1.collection'},
    }


def test_the_service_scopes_the_collection_a_call_names():
    assert _definition()['credentials']['scopes'] == [{'field': 'collection', 'segment': True}]


def test_a_parameters_map_naming_the_collection_is_valid_and_a_call_sets_it():
    pipeline = _pipeline({'collection': 'ROCKETRIDE'})

    # The component resolves (a map into one that did not would be skipped, not checked):
    # a key that is no parameter is still refused beside it
    refused = validate_parameters(_pipeline({'collection': 'ROCKETRIDE'}, {'name': 'store_1.serverNameX'}))
    assert refused and refused[0]['id'] == 'store_1'
    assert validate_parameters(pipeline) == []
    per_node, errors = resolve_call_params(pipeline, pipeline['parameters'], {'collection': 'invoices'})
    assert errors == []
    assert per_node == {'store_1': {'collection': 'invoices'}}
