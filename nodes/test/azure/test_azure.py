# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Azure Blob node's connection and its account label, read from this tree's definition of the node.

The node reaches the storage account on an ``azure_blob`` connection whose
scope is the node's ``containers`` field, and its ``account`` parameter is a
storage account's name. These run over this tree's definition, which the
engine resolves under a test-only protocol (the engine's own ``azure`` may be
another tree's until the node is synced).
"""

import importlib.util
import json
from pathlib import Path

import pytest
from rocketlib import ConfigError, IJson, getServiceDefinitions, resolveConfig

from ai.modules.task.task_credentials import credential_decl, node_scopes

#: The repository root (this file is nodes/test/azure/).
REPO = Path(__file__).resolve().parents[3]

#: The protocol this tree's definition is resolved under, beside the engine's own azure.
_TEST_TYPE = 'azure_definition_test'


def _definition():
    """This tree's services.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_azure', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'azure' / 'services.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


@pytest.fixture(scope='module')
def node():
    """``(resolved schema, definition)`` of this tree's azure node, resolved by the engine."""
    definition = _definition()
    custom = {**definition, 'protocol': f'{_TEST_TYPE}://'}
    custom.pop('icon', None)  # a custom service's icon must be inline
    # The azure_blob form is the node's own, already registered: a custom service may only reference the type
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


def _resolves(schema, config):
    """Run the node's resolver over ``config``: None when it fits, else the resolver's message."""
    try:
        resolveConfig(schema, IJson.toDict(config))
    except (ConfigError, ValueError) as error:
        return str(error)
    return None


def test_the_node_declares_the_azure_blob_connection_scoped_by_its_containers(node):
    schema, definition = node
    decl = credential_decl(definition, schema)
    assert decl.type == 'azure_blob'
    scopes = node_scopes(decl, {'containers': ['archive', 'reports']}, 'azure_1')
    assert scopes.targets == ('archive', 'reports') and scopes.names == ()


@pytest.mark.parametrize('account', ['ab', 'a' * 25])
def test_an_account_label_of_the_wrong_length_does_not_resolve(node, account):
    # 3 to 24 characters, as a storage account's name is. Its characters (lowercase
    # letters and digits) the node checks at save and at start (the nodetest's cases):
    # the resolver takes no pattern
    schema, _ = node
    assert _resolves(schema, {'parameters': {'account': account}, 'containers': ['reports']}) is not None


@pytest.mark.parametrize('account', ['abc', 'contosodata', 'devstoreaccount1', 'a' * 24])
def test_a_storage_account_name_is_a_valid_label(node, account):
    schema, _ = node
    assert _resolves(schema, {'parameters': {'account': account}, 'containers': ['reports']}) is None
