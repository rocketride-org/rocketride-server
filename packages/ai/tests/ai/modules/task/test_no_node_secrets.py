# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Node configs hold no secrets (D20): a key belongs to the node's connection, never to its settings.

Node settings are moving off ``"secret": true`` (the encrypted block is no
longer supported): a key, token or password is an Agent Connection's field.
Two rules over every services file under ``nodes/src/nodes``, read from the
repository tree with the node lint's own JSONC reader (no engine):

1. A service whose ``credentials`` block has no ``when`` takes every key from
   its connection, so none of its settings is secret. With a ``when`` the
   modes the connection does not replace keep theirs (tool_github's
   credential map, tool_slack's webhook URL).
2. No new node folder declares a secret setting: ``ALLOWED`` lists the
   folders that declare one today, and it only shrinks.

A node's settings are what its ``properties`` reach: a local
``propertyDefinitions`` entry, an inline property, or a shared definition
(``core/services.common*.json``, ``core/services.credentials.json``: a file
with no ``protocol``) the node names by a bare string or a ``{"base": ...}``
specifier, through groups, selector branches and array items. A shared
secret is the referencing node's. A local definition the node never reaches
still counts (it is declared), unless only the node's own credential type
uses it: a connection field is not a setting.
"""

import importlib.util
import json
from pathlib import Path
from typing import Collection

#: The repository root (this file is packages/ai/tests/ai/modules/task/).
REPO = Path(__file__).resolve().parents[6]

#: Where the node folders are.
NODES = REPO / 'nodes' / 'src' / 'nodes'

#: The node folders that declare a "secret": true setting today, sorted, one a
#: line. This list only shrinks: a folder whose settings lose their last secret
#: leaves it, and no folder ever joins it (a new node's key is its connection's).
ALLOWED = (
    'aparavi_aql',
    'db_clickhouse',
    'discord',
    'graph_arango',
    'graph_falkordb',
    'graph_neo4j',
    'landing_ai',
    'llamaparse',
    'llm_bedrock',
    'memory_persistent',
    'msservices',
    'store_atlas',
    'store_elasticsearch',
    'store_pinecone',
    'store_weaviate',
    'telegram',
    'text_output',
    'tool_cognee',
    'tool_daytona',
    'tool_deepl',
    'tool_git',
    'tool_github',
    'tool_gohighlevel',
    'tool_guild',
    'tool_http_request',
    'tool_laserdata_memory',
    'tool_masky',
    'tool_mcp_client',
    'tool_mem0',
    'tool_n8n',
    'tool_notion',
    'tool_oura',
    'tool_pipedrive',
    'tool_redis',
    'tool_slack',
    'tool_tenki',
    'tool_xtrace_memory',
)


def _strip_jsonc():
    """The node lint's own JSONC reader (services files carry // comments and trailing commas)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_secrets', REPO / 'scripts' / 'lint-node-code.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.strip_jsonc


def _load_tree(root: Path):
    """
    Read every services file under ``root``'s nodes.

    Args:
        root: A repository root (``nodes/src/nodes/*/services*.json`` under it).

    Returns:
        ``(services, shared)``: ``services`` maps each service file's path
        (relative to ``root``) to ``(node folder, service)``; ``shared`` maps
        each shared definition's name to ``(definition, its file)``, from the
        definition files (those with no ``protocol``).
    """
    strip_jsonc = _strip_jsonc()
    services, shared = {}, {}
    for path in sorted((root / 'nodes' / 'src' / 'nodes').glob('*/services*.json')):
        doc = json.loads(strip_jsonc(path.read_text(encoding='utf-8')))
        where = path.relative_to(root).as_posix()
        if not isinstance(doc, dict):
            continue
        if 'protocol' in doc:
            services[where] = (path.parent.name, doc)
            continue
        for name, definition in (doc.get('propertyDefinitions') or {}).items():
            shared[name] = (definition, where)
    return services, shared


def _definition(name: str, local: dict, shared: dict, chain: frozenset = frozenset()):
    """
    A named definition with its ``base`` chain merged in: ``(descriptor, label)``.

    The local definition wins over a shared one, except where the chain
    already passed through the local one (``"x": {"base": "x"}`` reaches the
    shared ``x``). A definition may itself be ``{"base": other, ...}``
    (llm_bedrock's keys over ``aws.*``, pinecone's over ``vector.apikey``):
    its members merge over ``other``'s. Unknown names give ``(None, name)``:
    the engine's load refuses them.
    """
    if name in local and ('local', name) not in chain:
        definition, label, key = local[name], name, ('local', name)
    elif name in shared and ('shared', name) not in chain:
        definition, file = shared[name]
        label, key = f'{name} ({file})', ('shared', name)
    else:
        return None, name
    if not isinstance(definition, dict):
        return None, label
    base = definition.get('base')
    if isinstance(base, str):
        inherited, _ = _definition(base, local, shared, chain | {key})
        own = {k: v for k, v in definition.items() if k != 'base'}
        return ({**inherited, **own} if isinstance(inherited, dict) else own), label
    return definition, label


def _resolve(specifier, local: dict, shared: dict):
    """
    One property specifier as the engine expands it: ``(descriptor, label)``.

    A bare string names a definition; a ``{"base": name, ...}`` merges its
    members over that definition; any other object is inline. The label
    names the definition, and the file of a shared one.
    """
    if isinstance(specifier, str):
        return _definition(specifier, local, shared)
    if isinstance(specifier, dict) and isinstance(specifier.get('base'), str):
        definition, label = _definition(specifier['base'], local, shared)
        overrides = {k: v for k, v in specifier.items() if k != 'base'}
        return ({**definition, **overrides} if isinstance(definition, dict) else overrides), label
    if isinstance(specifier, dict):
        return specifier, str(specifier.get('name', '?'))
    return None, repr(specifier)


def _walk(specifiers, local: dict, shared: dict, found: set, used: set, depth: int = 0) -> None:
    """Collect the secret leaves ``specifiers`` reach into ``found`` and every name they use into ``used``."""
    if depth > 32 or not isinstance(specifiers, list):
        return
    for specifier in specifiers:
        _walk_one(specifier, local, shared, found, used, depth)


def _walk_one(specifier, local: dict, shared: dict, found: set, used: set, depth: int) -> None:
    """One specifier of :func:`_walk`: itself, then its group, its selector branches and its array item."""
    if isinstance(specifier, str):
        used.add(specifier)
    elif isinstance(specifier, dict) and isinstance(specifier.get('base'), str):
        used.add(specifier['base'])
    descriptor, label = _resolve(specifier, local, shared)
    if not isinstance(descriptor, dict):
        return
    if descriptor.get('secret') is True:
        found.add(label)
    _walk(descriptor.get('properties'), local, shared, found, used, depth + 1)
    if isinstance(descriptor.get('enum'), dict):
        for branch in descriptor['enum'].values():
            if isinstance(branch, dict):
                _walk(branch.get('properties'), local, shared, found, used, depth + 1)
    if 'item' in descriptor:
        _walk_one(descriptor['item'], local, shared, found, used, depth + 1)


def secret_settings(service: dict, shared: dict) -> list:
    """
    The secret settings one service declares, sorted.

    Args:
        service: A services file's object.
        shared: ``name -> (definition, file)``, the shared definitions.

    Returns:
        The names of its ``"secret": true`` settings: those its ``properties``
        reach (a shared one with its file), and any secret local definition
        it does not reach unless only its own credential type uses it.
    """
    local = service.get('propertyDefinitions') or {}
    found, used = set(), set()
    _walk(service.get('properties'), local, shared, found, used)
    credentials = service.get('credentials')
    connection_found, connection_used = set(), set()
    if isinstance(credentials, dict):
        # A credential type the node declares: its fields are the connection's, not settings
        _walk(credentials.get('properties'), local, shared, connection_found, connection_used)
    for name in local:
        if name in used or name in connection_used:
            continue
        descriptor, label = _definition(name, local, shared)
        if isinstance(descriptor, dict) and descriptor.get('secret') is True:
            found.add(label)
    return sorted(found)


def rule_one_problems(services: dict, shared: dict) -> list:
    """
    Every service whose connection takes every key, yet which declares a secret setting.

    Args:
        services: ``where -> (folder, service)``, as :func:`_load_tree` returns it.
        shared: The shared definitions.

    Returns:
        One line per offending services file, naming its secret settings.
    """
    problems = []
    for where, (_folder, service) in sorted(services.items()):
        credentials = service.get('credentials')
        if not isinstance(credentials, dict) or 'when' in credentials:
            continue
        secrets = secret_settings(service, shared)
        if secrets:
            problems.append(
                f'{where}: its credentials block has no "when", so its connection holds every key, '
                f'yet it declares secret settings {secrets}: remove them (the node reads them from the connection)'
            )
    return problems


def folders_with_secrets(services: dict, shared: dict) -> dict:
    """``folder -> sorted secret settings`` for every node folder that declares one in any of its services files."""
    folders = {}
    for where, (folder, service) in sorted(services.items()):
        secrets = secret_settings(service, shared)
        if secrets:
            folders.setdefault(folder, set()).update(f'{Path(where).name}: {s}' for s in secrets)
    return {folder: sorted(secrets) for folder, secrets in folders.items()}


def allow_list_problems(services: dict, shared: dict, allowed: Collection[str]) -> list:
    """
    Every node folder that breaks the allow list: a new one that declares a secret, or a listed one that no longer does.

    Args:
        services: ``where -> (folder, service)``.
        shared: The shared definitions.
        allowed: The folders allowed a secret setting.

    Returns:
        One line per folder.
    """
    declaring = folders_with_secrets(services, shared)
    problems = [
        f'{folder} declares secret settings {secrets}: a node takes its keys from an Agent Connection '
        '(a "credentials" block), never from a "secret": true setting'
        for folder, secrets in sorted(declaring.items())
        if folder not in allowed
    ]
    problems += [
        f'{folder} no longer declares a secret setting: remove it from ALLOWED in {Path(__file__).name}'
        for folder in sorted(allowed)
        if folder not in declaring
    ]
    return problems


# ============================================================================
# The tree as it stands
# ============================================================================


def test_the_tree_has_services_and_shared_definitions():
    """The walk reads the real tree: a tree it cannot see would pass every rule vacuously."""
    services, shared = _load_tree(REPO)
    assert len(services) > 100
    assert any(file.startswith('nodes/src/nodes/core/services.common.') for _definition, file in shared.values())


def test_a_service_whose_connection_takes_every_key_declares_no_secret_setting():
    """Rule 1: a credentials block without "when" leaves no secret setting on the node."""
    services, shared = _load_tree(REPO)
    assert rule_one_problems(services, shared) == []


def test_no_node_folder_outside_the_allow_list_declares_a_secret_setting_and_the_list_only_shrinks():
    """Rule 2: a new folder never declares a secret; a listed folder that stopped is removed from the list."""
    services, shared = _load_tree(REPO)
    assert allow_list_problems(services, shared, ALLOWED) == []


def test_the_allow_list_is_sorted_and_names_real_folders():
    """The list is kept one name per line in order, and every name is a node folder."""
    assert list(ALLOWED) == sorted(set(ALLOWED))
    assert [folder for folder in ALLOWED if not (NODES / folder).is_dir()] == []


# ============================================================================
# The checks catch a violation (in-memory fixtures)
# ============================================================================

#: A shared definition file's entries, as :func:`_load_tree` returns them.
DEMO_FILE = 'nodes/src/nodes/core/services.common.demo.json'
SHARED = {
    'demo.apikey': ({'type': 'string', 'title': 'API key', 'secret': True}, DEMO_FILE),
    'demo.host': ({'type': 'string', 'title': 'Host'}, DEMO_FILE),
}


def _service(**members):
    """A minimal services object with ``members`` beside its protocol."""
    return {'protocol': 'demo://', **members}


def test_rule_one_catches_a_local_secret_beside_a_connection_and_lets_a_when_keep_it():
    """A secret local setting on a node with a whole connection is named; with a "when" it is allowed."""
    local = {'demo.token': {'type': 'string', 'secret': True}}
    caught = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(propertyDefinitions=local, properties=['demo.token'], credentials={'type': 'demo'}),
        )
    }
    assert rule_one_problems(caught, SHARED) == [
        'nodes/src/nodes/demo/services.json: its credentials block has no "when", so its connection holds every '
        "key, yet it declares secret settings ['demo.token']: remove them (the node reads them from the connection)"
    ]
    allowed = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(
                propertyDefinitions=local,
                properties=['demo.token'],
                credentials={'type': 'demo', 'when': {'mode': ['connection']}},
            ),
        )
    }
    assert rule_one_problems(allowed, SHARED) == []


def test_rule_one_catches_a_shared_secret_the_node_references_in_a_branch_and_an_inline_one():
    """A shared definition named by ``base`` inside a selector branch, and an inline secret, are the node's."""
    service = _service(
        properties=[
            'demo.host',
            {
                'name': 'mode',
                'type': 'string',
                'enum': {
                    'cloud': {'properties': [{'base': 'demo.apikey', 'title': 'Key'}]},
                    'local': {'properties': [{'name': 'password', 'type': 'string', 'secret': True}]},
                },
            },
        ],
        credentials={'type': 'demo'},
    )
    assert secret_settings(service, SHARED) == [f'demo.apikey ({DEMO_FILE})', 'password']
    assert len(rule_one_problems({'x/services.json': ('x', service)}, SHARED)) == 1
    # A local definition built on a shared secret (llm_bedrock's keys over aws.*) inherits the flag
    based = _service(
        propertyDefinitions={'mine.key': {'base': 'demo.apikey', 'required': True}},
        properties=['mine.key'],
        credentials={'type': 'demo'},
    )
    assert secret_settings(based, SHARED) == ['mine.key']
    assert len(rule_one_problems({'x/services.json': ('x', based)}, SHARED)) == 1
    # An override that clears the flag clears the secret
    cleared = _service(properties=[{'base': 'demo.apikey', 'secret': False}], credentials={'type': 'demo'})
    assert rule_one_problems({'x/services.json': ('x', cleared)}, SHARED) == []


def test_a_shared_secret_no_node_references_is_no_nodes():
    """A shared definition is attributed only to the nodes that name it."""
    service = _service(properties=['demo.host'])
    assert secret_settings(service, SHARED) == []


def test_a_connection_field_of_the_nodes_own_credential_type_is_not_a_setting():
    """A local secret used only by the node's own credential type is the connection's field."""
    service = _service(
        propertyDefinitions={'demo.key': {'type': 'string', 'secret': True}},
        properties=[],
        credentials={'type': 'demo_own', 'properties': ['demo.key'], 'scopes': []},
    )
    assert secret_settings(service, SHARED) == []


def test_rule_two_catches_a_new_folder_and_a_listed_folder_that_stopped():
    """A folder off the list with a secret fails; a listed folder without one fails, telling to remove it."""
    services = {
        'nodes/src/nodes/fresh/services.json': ('fresh', _service(properties=['demo.apikey'])),
        'nodes/src/nodes/clean/services.json': ('clean', _service(properties=['demo.host'])),
    }
    problems = allow_list_problems(services, SHARED, frozenset({'clean'}))
    assert len(problems) == 2
    assert problems[0].startswith('fresh declares secret settings')
    assert problems[1] == f'clean no longer declares a secret setting: remove it from ALLOWED in {Path(__file__).name}'
    assert allow_list_problems(services, SHARED, frozenset({'fresh'})) == []
