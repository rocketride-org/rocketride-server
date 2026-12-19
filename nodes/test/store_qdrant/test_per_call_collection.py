# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Qdrant node's collection is chosen per call again, and a pipe that fixed it in config keeps working.

Before the node reached Qdrant through a connection, ``vector.collection``
was a per-call parameter (``"param": true, "tool": false``). The connection
made it the credential's scope, which a parameter could not be, so a
pipe's ``parameters`` map naming it, and a call setting it, were refused.
Per-call scopes (``{"field": "collection", "perCall": true}``) lift that:
the node is granted every collection its connection lists, and the proxy
judges each request's collection against that list.

These run the real loader and the real parameters check over this tree's
definition of the node, which the engine resolves under a test-only
protocol (the engine's own ``qdrant`` may be another tree's until the node
is synced).
"""

import importlib.util
import json
from pathlib import Path

import pytest
from rocketlib import IJson, getServiceDefinitions

from ai.common.parameters import resolve_call_params, validate_parameters
from ai.modules.task.task_credentials import NodeScopes, ScopeField, credential_decl, node_scopes

#: The repository root (this file is nodes/test/store_qdrant/).
REPO = Path(__file__).resolve().parents[3]

#: The protocol this tree's definition is resolved under, beside the engine's own qdrant.
_TEST_TYPE = 'qdrant_per_call_test'


def _definition():
    """This tree's services.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_qdrant', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'store_qdrant' / 'services.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


@pytest.fixture(scope='module')
def node():
    """``(resolved schema, definition)`` of this tree's store_qdrant, resolved by the engine."""
    definition = _definition()
    custom = {**definition, 'protocol': f'{_TEST_TYPE}://'}
    custom.pop('icon', None)  # a custom service's icon must be inline
    # The node's form is already registered: a custom service may only reference its type
    custom['credentials'] = {
        key: value
        for key, value in definition['credentials'].items()
        if key not in ('label', 'description', 'properties')
    }
    try:
        listed = IJson.toDict(getServiceDefinitions([custom], True))
    except Exception as error:  # registered by an earlier module in this process
        if 'already registered' not in str(error):
            raise
        listed = IJson.toDict(getServiceDefinitions([], True))
    entry = listed['services'][_TEST_TYPE]
    schema = {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}
    return schema, definition


def _pipeline(config, parameters=None):
    """
    A one-store pipeline whose parameters map lets a call choose the collection.

    Its provider is the engine's own ``qdrant``: a config view resolves only
    a registered service (the test protocol is listed, never registered),
    and the node test run syncs this tree's nodes into the engine first.
    """
    return {
        'schema': 2,
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'store_1', 'provider': 'rocketride.qdrant', 'name': 'Qdrant', 'config': config}],
        'parameters': parameters if parameters is not None else {'collection': 'store_1.collection'},
    }


def test_the_loader_takes_the_per_call_collection_though_it_is_a_parameter(node):
    schema, definition = node

    # The engine lists the collection among the node's per-call parameters
    assert 'collection' in [param.get('field') for param in schema.get('params', [])]
    # D3 amended: a per-call scope's field may be a parameter
    decl = credential_decl(definition, schema)
    assert decl.type == 'qdrant'
    assert decl.scopes == (ScopeField('collection', True),)


def test_a_pipe_that_fixed_its_collection_in_config_is_granted_its_connections_whole_list(node):
    schema, definition = node
    decl = credential_decl(definition, schema)

    # No value is read for the grant: the fixed collection, like any a call names, is judged by the proxy
    assert node_scopes(decl, {'collection': 'ROCKETRIDE'}, 'store_1') == NodeScopes((), (), True)
    assert node_scopes(decl, {}, 'store_1') == NodeScopes((), (), True)


def test_a_parameters_map_naming_the_collection_is_valid_and_a_call_sets_it():
    pipeline = _pipeline({'collection': 'ROCKETRIDE'})

    # The component resolves (a map into one that did not would be skipped, not checked):
    # a key that is no parameter is still refused beside it
    refused = validate_parameters(_pipeline({'collection': 'ROCKETRIDE'}, {'name': 'store_1.serverNameX'}))
    assert refused and refused[0]['id'] == 'store_1'
    # Was refused: "store_1.collection is not a per-call parameter"
    assert validate_parameters(pipeline) == []
    per_node, errors = resolve_call_params(pipeline, pipeline['parameters'], {'collection': 'invoices'})
    assert errors == []
    assert per_node == {'store_1': {'collection': 'invoices'}}
