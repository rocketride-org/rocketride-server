# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Azure Blob pipe converts onto an azure_blob connection, naming the account it used and the containers it reads.

The node now reaches the storage account through the egress proxy, on an
``azure_blob`` connection that holds the account's endpoint, name and key. A
pipe's account key and endpoint suffix are dropped; its account name stays as
the account label its paths start with (D3); the containers it reads become
the node's ``containers`` scope, read from the first segment of each include
path (D2). The conversion names the account, the suffix and the containers
(``legacy.warn``, ``legacy.scopeFromPaths``). A path outside a listed scope,
or one whose container is a pattern, is refused.

These run the real converter over this tree's definition of the node, which
the engine resolves under a test-only protocol (the engine's own ``azure`` may
be another tree's until the node is synced).
"""

import importlib.util
import json
from pathlib import Path

import pytest
from rocketlib import IJson, getServiceDefinitions

from ai.modules.task.task_convert import _resolves, convert_pipeline
from ai.modules.task.task_credentials import credential_decl, node_scopes

#: The repository root (this file is nodes/test/azure/).
REPO = Path(__file__).resolve().parents[3]

#: The protocol this tree's definition is resolved under, beside the engine's own azure.
_TEST_TYPE = 'azure_convert_test'

#: The warnings the node's legacy block gives.
ACCOUNT = (
    'this pipe used the storage account {}: choose an Azure Blob Storage connection for that account in '
    'Settings > Agent Connections (the name stays as the account label its paths start with)'
)
SUFFIX = 'this pipe used the endpoint suffix {0}: choose an Azure Blob Storage connection whose endpoint is https://<account>.{0}'
CONTAINERS = (
    'this pipe reads the containers {}, the first segment of its include paths: '
    'its Azure Blob Storage connection must allow each'
)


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


def _convert(node, config):
    """Convert one azure component: ``(result, its config as it stands)``."""
    schema, definition = node
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'azure_1', 'provider': 'azure', 'name': 'Azure', 'config': config}],
    }
    result = convert_pipeline(pipe, lambda provider: (schema, definition) if provider == 'azure' else (None, None))
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


#: An Azure pipe as it was saved before the connection: the account's name, key and suffix.
SAVED = {
    'parameters': {'accountName': 'contosodata', 'accountKey': 'a2V5', 'endpointSuffix': 'blob.core.windows.net'},
    'include': ['reports/2026/*', 'archive/q1', 'reports/2025'],
}


def test_the_node_declares_the_azure_blob_connection_scoped_by_its_containers(node):
    schema, definition = node
    decl = credential_decl(definition, schema)
    assert decl.type == 'azure_blob'
    scopes = node_scopes(decl, {'containers': ['archive', 'reports']}, 'azure_1')
    assert scopes.targets == ('archive', 'reports') and scopes.names == ()


def test_a_saved_pipe_keeps_its_account_as_the_label_and_derives_its_containers(node):
    result, kept = _convert(node, SAVED)

    assert not result.errors, result.errors
    assert kept == {
        'parameters': {'account': 'contosodata'},
        'containers': ['archive', 'reports'],
        'include': ['reports/2026/*', 'archive/q1', 'reports/2025'],
        # A9: the old endpoint key, kept while the connection is for that account
        'stateKey': {'key': 'contosodata/blob.core.windows.net', 'store': ['contosodata.blob.core.windows.net']},
    }
    messages = _messages(result.warnings)
    assert ACCOUNT.format('contosodata') in messages
    assert SUFFIX.format('blob.core.windows.net') in messages
    assert CONTAINERS.format('archive, reports') in messages
    # The key is never named
    assert not any('a2V5' in message for message in messages)


def test_a_pipe_that_read_the_accounts_system_containers_keeps_them(node):
    # R344 group 6: $root, $web and $logs are containers a connection allows by name, as before E5
    config = {**SAVED, 'include': ['$web/site/*', '$root/readme.txt', '$logs/blob']}
    result, kept = _convert(node, config)

    assert not result.errors, result.errors
    assert kept['containers'] == ['$logs', '$root', '$web']
    assert CONTAINERS.format('$logs, $root, $web') in _messages(result.warnings)


def test_a_sovereign_suffix_is_named_so_its_connection_is_made_for_it(node):
    config = {**SAVED, 'parameters': {**SAVED['parameters'], 'endpointSuffix': 'blob.core.chinacloudapi.cn'}}
    result, kept = _convert(node, config)
    assert not result.errors
    assert 'endpointSuffix' not in json.dumps(kept)
    assert SUFFIX.format('blob.core.chinacloudapi.cn') in _messages(result.warnings)


def test_a_converted_pipe_converts_to_itself(node):
    once, kept = _convert(node, SAVED)
    twice, again = _convert(node, kept)
    assert not twice.errors and not twice.touched and not twice.warnings
    assert again == kept


def test_a_listed_container_scope_is_kept_and_a_path_outside_it_refused(node):
    current = {'parameters': {'account': 'acct'}, 'containers': ['reports'], 'include': ['reports/x']}
    result, kept = _convert(node, current)
    assert not result.errors and not result.touched and kept == current

    outside = {**current, 'include': ['reports/x', 'archive/y']}
    result, kept = _convert(node, outside)
    assert _messages(result.errors) == [
        'the include path archive/y starts with archive, which containers does not list: '
        'add it to containers or remove the path'
    ]
    assert kept == outside and not result.touched


def test_a_container_pattern_is_refused(node):
    # The old node scanned every container of the account for "*"; a connection allows names only
    config = {**SAVED, 'include': ['*/docs']}
    result, kept = _convert(node, config)
    assert len(result.errors) == 1 and 'names no single one of its containers' in result.errors[0]['message']
    assert kept == config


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


#: The shared cases (testdata/contracts/state_key_cases.json): the engine's nodetest reads the same table.
_STATE_CASES = [
    case
    for case in json.loads((REPO / 'testdata' / 'contracts' / 'state_key_cases.json').read_text(encoding='utf-8'))[
        'cases'
    ]
    if case['service'] == 'azure'
]


@pytest.mark.parametrize('case', _STATE_CASES, ids=[case['name'] for case in _STATE_CASES])
def test_a_converted_node_keeps_the_old_key_while_its_connection_is_for_that_account(node, case):
    """A9: the old key named every object URL: account name, "/", suffix (blob.cpp:102-109 @ a4a7e1e2c2)."""
    from ai.egress.keyring import AccountRef
    from ai.modules.task.task_convert import state_key_rule
    from ai.modules.task.task_credentials import fill_state_key

    result, kept = _convert(node, {'parameters': case['parameters'], 'include': ['reports/*']})
    assert not result.errors, result.errors
    connection = AccountRef(
        row_id='row-1',
        scope='user',
        provider='azure_blob',
        name='Store',
        origin=case['connection']['origin'],
        fields={'account': case['old']['accountName']},
        scopes=(),
    )

    key = fill_state_key(kept['stateKey'], connection, state_key_rule('azure'))

    assert key == case['stateKey']
    if key is not None:
        assert key == f'{case["old"]["accountName"]}/{case["old"]["endpointSuffix"]}'


def test_a_pipe_with_no_account_name_never_ran_so_has_no_old_key(node):
    result, kept = _convert(node, {'parameters': {'accountKey': 'k'}, 'include': ['reports/*']})
    assert 'stateKey' not in kept


def test_a_pipe_with_no_paths_converts_with_no_containers(node):
    # The start then refuses it (an empty scope field), naming the field
    result, kept = _convert(node, {'parameters': {'accountName': 'acct', 'accountKey': 'k'}})
    assert not result.errors
    assert kept == {
        'parameters': {'account': 'acct'},
        'stateKey': {'key': 'acct/blob.core.windows.net', 'store': ['acct.blob.core.windows.net']},
    }
    assert not any('reads the containers' in message for message in _messages(result.warnings))
