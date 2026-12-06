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

1. No secret setting is read in a mode a node's connection serves. A
   ``credentials`` block with no ``when`` serves every mode, so none of its
   settings is secret. With a ``when``, only the modes it leaves out keep
   theirs: a secret in a selector branch the ``when`` does not list
   (tool_github's App key), or a ``when`` key itself, which selects that
   mode (tool_slack's webhook URL, tool_github's credential map). Any other
   is named in ``WHEN_EXCUSED`` with why the connection never serves it.
2. No new secret setting: ``ALLOWED`` lists each one the tree declares
   today, per services file and setting (so a listed folder gaining one, or
   a new services file with one, fails), and it only shrinks. Its folders
   are pinned a second time in a test of their own.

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

#: Every secret setting the tree declares today, one ``"<folder>/<services file>: <setting>"`` entry a line,
#: sorted. Per setting, not per folder: a listed folder that gains a secret setting, or a new services file
#: with one, fails as a new folder does. This list only shrinks: an entry whose setting stops being secret (its
#: key moves to the connection) leaves it, and none ever joins it. Its folders are pinned a second time, in
#: test_the_allow_list_names_exactly_these_folders, so a new name is a visible edit in two places.
ALLOWED = (
    'aparavi_aql/services.json: aparavi.password',
    'db_clickhouse/services.json: clickhouse.password',
    'discord/services.json: discord.botToken',
    'graph_arango/services.json: arangodb.password',
    'graph_arango/services.json: arangodb.token',
    'graph_falkordb/services.json: graph_falkordb.password',
    'graph_falkordb/services.json: graph_falkordb.url',
    'graph_neo4j/services.json: graph_neo4j.password',
    'graph_neo4j/services.json: graph_neo4j.token',
    'llm_bedrock/services.json: llm_bedrock.accessKey',
    'llm_bedrock/services.json: llm_bedrock.secretKey',
    'memory_persistent/services.json: memory_persistent.redis_password',
    'msservices/services.sharepoint.json: ms.clientSecret',
    'store_atlas/services.json: atlas.host',
    'store_elasticsearch/services.opensearch.json: opensearch.password',
    'store_pinecone/services.json: pinecone.apikey',
    'store_weaviate/services.json: weaviate.apikey',
    'telegram/services.json: telegram.botToken',
    'text_output/services.json: text_output.password',
    'tool_daytona/services.json: tool_daytona.apikey',
    'tool_git/services.json: git.sshKey',
    'tool_git/services.json: git.sshPassphrase',
    'tool_git/services.json: git.token',
    'tool_github/services.json: github.credentialMap',
    'tool_github/services.json: github.credentialValue',
    'tool_github/services.json: github.privateKey',
    'tool_github/services.json: github.token',
    'tool_guild/services.json: tool_guild.apiKeyId',
    'tool_guild/services.json: tool_guild.apiKeySecret',
    'tool_http_request/services.json: http_request.authHeaderValue',
    'tool_http_request/services.json: http_request.authPassword',
    'tool_http_request/services.json: http_request.authToken',
    'tool_laserdata_memory/services.json: laserdata.cloud.connection_string',
    'tool_laserdata_memory/services.json: laserdata.local.connection_string',
    'tool_masky/services.json: tool_masky.apikey',
    'tool_mcp_client/services.butterbase.json: butterbase.bearer',
    'tool_mcp_client/services.json: mcp_client.bearer',
    'tool_mem0/services.json: mem0.api_key',
    'tool_n8n/services.json: tool_n8n.apiKey',
    'tool_n8n/services.json: tool_n8n.webhookHeaderValue',
    'tool_n8n/services.json: tool_n8n.webhookPassword',
    'tool_n8n/services.json: tool_n8n.webhookToken',
    'tool_oura/services.json: oura.token',
    'tool_pipedrive/services.json: pipedrive.apiToken',
    'tool_redis/services.json: tool_redis.password',
    'tool_slack/services.json: slack.webhookUrl',
    'tool_tenki/services.json: tenki.apikey',
)

#: Secret settings a service with a ``credentials.when`` keeps although they sit in a mode its "when" selects,
#: each with why the connection never serves the call that reads it (rule 1).
WHEN_EXCUSED = {
    'nodes/src/nodes/tool_github/services.json: github.token': (
        'the PAT read beside a credential map only, for the repositories no row names; the when holds only with '
        'no map (credentialMap: [null]), so the connection never serves a call that reads it'
    ),
    'nodes/src/nodes/tool_github/services.json: github.credentialValue': (
        "a credential map row's own credential, read only when the map has rows, which the when (credentialMap: "
        '[null]) leaves out'
    ),
}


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


def _setting_name(descriptor: dict, label: str) -> str:
    """A setting's name as the engine keeps it: its own ``name``, else its definition's last segment."""
    name = descriptor.get('name')
    if isinstance(name, str) and name:
        return name.split('.')[-1]
    return label.split(' (')[0].split('.')[-1]


def _walk(specifiers, local: dict, shared: dict, found: list, used: set, branches: tuple = (), depth: int = 0) -> None:
    """
    Collect the secret leaves ``specifiers`` reach into ``found`` and every name they use into ``used``.

    Each secret is ``(label, name, branches)``: its definition's label, its setting's name, and the
    ``(selector, branch)`` pairs it sits under, outermost first.
    """
    if depth > 32 or not isinstance(specifiers, list):
        return
    for specifier in specifiers:
        _walk_one(specifier, local, shared, found, used, branches, depth)


def _walk_one(specifier, local: dict, shared: dict, found: list, used: set, branches: tuple, depth: int) -> None:
    """One specifier of :func:`_walk`: itself, then its group, its selector branches and its array item."""
    if isinstance(specifier, str):
        used.add(specifier)
    elif isinstance(specifier, dict) and isinstance(specifier.get('base'), str):
        used.add(specifier['base'])
    descriptor, label = _resolve(specifier, local, shared)
    if not isinstance(descriptor, dict):
        return
    name = _setting_name(descriptor, label)
    if descriptor.get('secret') is True:
        found.append((label, name, branches))
    _walk(descriptor.get('properties'), local, shared, found, used, branches, depth + 1)
    if isinstance(descriptor.get('enum'), dict):
        for value, branch in descriptor['enum'].items():
            if isinstance(branch, dict):
                _walk(branch.get('properties'), local, shared, found, used, (*branches, (name, value)), depth + 1)
    if 'item' in descriptor:
        _walk_one(descriptor['item'], local, shared, found, used, branches, depth + 1)


def secrets_in_context(service: dict, shared: dict) -> list:
    """
    Every secret setting one service declares, with where it sits.

    Args:
        service: A services file's object.
        shared: ``name -> (definition, file)``, the shared definitions.

    Returns:
        ``(label, name, branches)`` for each ``"secret": true`` setting its ``properties`` reach (a shared one
        labelled with its file), and for each secret local definition it does not reach (no branches) unless
        only its own credential type uses it.
    """
    local = service.get('propertyDefinitions') or {}
    found, used = [], set()
    _walk(service.get('properties'), local, shared, found, used)
    credentials = service.get('credentials')
    connection_found, connection_used = [], set()
    if isinstance(credentials, dict):
        # A credential type the node declares: its fields are the connection's, not settings
        _walk(credentials.get('properties'), local, shared, connection_found, connection_used)
    for name in local:
        if name in used or name in connection_used:
            continue
        descriptor, label = _definition(name, local, shared)
        if isinstance(descriptor, dict) and descriptor.get('secret') is True:
            found.append((label, _setting_name(descriptor, label), ()))
    return found


def secret_settings(service: dict, shared: dict) -> list:
    """
    The secret settings one service declares, sorted.

    Args:
        service: A services file's object.
        shared: ``name -> (definition, file)``, the shared definitions.

    Returns:
        The labels of its ``"secret": true`` settings (:func:`secrets_in_context`).
    """
    return sorted({label for label, _name, _branches in secrets_in_context(service, shared)})


def _covered(when: dict, name: str, branches: tuple) -> bool:
    """
    Whether a secret is read in a mode the connection serves: one its ``when`` can hold in.

    A secret that is itself a ``when`` key selects the other mode (tool_slack's webhook URL, tool_github's
    credential map), and one in a selector branch the ``when`` does not list is read in a mode with no
    connection (tool_github's App key, tool_microsoft_365's user sign-in): neither is covered. Any other is.
    """
    if name in when:
        return False
    for selector, value in branches:
        listed = when.get(selector)
        if isinstance(listed, list) and value not in listed:
            return False
    return True


def rule_one_problems(services: dict, shared: dict, excused: Collection[str] = ()) -> list:
    """
    Every service that declares a secret setting read in a mode its connection serves.

    With no ``when`` the connection serves every mode, so no secret is allowed. With one, the secrets it
    covers (:func:`_covered`) are refused, unless ``excused`` names one, with its reason.

    Args:
        services: ``where -> (folder, service)``, as :func:`_load_tree` returns it.
        shared: The shared definitions.
        excused: ``"<where>: <label>"`` entries a service with a ``when`` may keep (:data:`WHEN_EXCUSED`).

    Returns:
        One line per offending services file, naming its secret settings.
    """
    problems = []
    for where, (_folder, service) in sorted(services.items()):
        credentials = service.get('credentials')
        if not isinstance(credentials, dict):
            continue
        when = credentials.get('when')
        if not isinstance(when, dict):
            secrets = secret_settings(service, shared)
            if secrets:
                problems.append(
                    f'{where}: its credentials block has no "when", so its connection holds every key, '
                    f'yet it declares secret settings {secrets}: remove them (the node reads them from the connection)'
                )
            continue
        covered = sorted(
            {
                label
                for label, name, branches in secrets_in_context(service, shared)
                if _covered(when, name, branches) and f'{where}: {label}' not in excused
            }
        )
        if covered:
            problems.append(
                f'{where}: its connection serves the modes its "when" selects, yet the secret settings {covered} '
                'are read there: remove them, or keep them only in a mode the "when" leaves out'
            )
    return problems


def secret_entries(services: dict, shared: dict) -> set:
    """Every secret setting of the tree, one ``"<folder>/<services file>: <label>"`` entry each."""
    return {
        f'{folder}/{Path(where).name}: {label}'
        for where, (folder, service) in services.items()
        for label in secret_settings(service, shared)
    }


def allow_list_problems(services: dict, shared: dict, allowed: Collection[str]) -> list:
    """
    Every secret setting that breaks the allow list: one it does not list, or one it lists that is gone.

    Per setting, not per folder: a listed folder that gains a secret, or a new services file of one that
    declares any, fails as a new folder does.

    Args:
        services: ``where -> (folder, service)``.
        shared: The shared definitions.
        allowed: The ``"<folder>/<services file>: <label>"`` entries allowed (:data:`ALLOWED`).

    Returns:
        One line per entry.
    """
    declared = secret_entries(services, shared)
    problems = [
        f'{entry} is a secret setting: a node takes its keys from an Agent Connection '
        '(a "credentials" block), never from a "secret": true setting'
        for entry in sorted(declared - set(allowed))
    ]
    problems += [
        f'{entry} is no longer a secret setting: remove it from ALLOWED in {Path(__file__).name}'
        for entry in sorted(set(allowed) - declared)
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
    """
    Rule 1: no secret setting is read in a mode the node's connection serves.

    With no "when" that is every mode. With one, only the secrets in a mode its "when" leaves out (or a "when"
    key itself, which selects that mode) stay, and each other one is named in WHEN_EXCUSED with its reason.
    """
    services, shared = _load_tree(REPO)
    assert rule_one_problems(services, shared, WHEN_EXCUSED) == []


def test_every_when_excuse_names_a_secret_its_when_would_refuse():
    """An excuse that no longer excuses anything (the secret went, or left the mode) is removed."""
    services, shared = _load_tree(REPO)
    for entry in WHEN_EXCUSED:
        where, label = entry.split(': ', 1)
        assert where in services, entry
        refused = rule_one_problems({where: services[where]}, shared)
        assert refused and repr(label) in refused[0], entry


def test_no_secret_setting_outside_the_allow_list_and_the_list_only_shrinks():
    """Rule 2, per setting: none joins the list (a new folder, file or setting), and one that stopped leaves it."""
    services, shared = _load_tree(REPO)
    assert allow_list_problems(services, shared, ALLOWED) == []


def test_the_allow_list_is_sorted_and_names_real_files():
    """The list is kept one entry per line in order, and each names a services file of a node folder."""
    assert list(ALLOWED) == sorted(set(ALLOWED))
    files = {entry.split(': ', 1)[0] for entry in ALLOWED}
    assert [file for file in sorted(files) if not (NODES / file).is_file()] == []


def test_the_allow_list_names_exactly_these_folders():
    """
    The folders ALLOWED names, pinned a second time: a name added there must be added here too, in plain sight.

    Only removals are ever right: a folder leaves both lists when its last secret setting goes.
    """
    assert {entry.split('/', 1)[0] for entry in ALLOWED} == {
        'aparavi_aql',
        'db_clickhouse',
        'discord',
        'graph_arango',
        'graph_falkordb',
        'graph_neo4j',
        'llm_bedrock',
        'memory_persistent',
        'msservices',
        'store_atlas',
        'store_elasticsearch',
        'store_pinecone',
        'store_weaviate',
        'telegram',
        'text_output',
        'tool_daytona',
        'tool_git',
        'tool_github',
        'tool_guild',
        'tool_http_request',
        'tool_laserdata_memory',
        'tool_masky',
        'tool_mcp_client',
        'tool_mem0',
        'tool_n8n',
        'tool_oura',
        'tool_pipedrive',
        'tool_redis',
        'tool_slack',
        'tool_tenki',
    }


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


#: A node with a key mode and a connection mode, its connection declared for the connection mode only.
_MODED = {
    'name': 'mode',
    'type': 'string',
    'enum': {
        'key': {'properties': [{'name': 'apikey', 'type': 'string', 'secret': True}]},
        'connection': {'properties': [{'name': 'region', 'type': 'string'}]},
    },
}


def _moded(*extra, when=None):
    """``{where: (folder, service)}`` for one moded node, with ``extra`` properties and its ``when``."""
    credentials = {'type': 'demo', 'when': when or {'mode': ['connection']}}
    return {
        'nodes/src/nodes/demo/services.json': ('demo', _service(properties=[_MODED, *extra], credentials=credentials))
    }


def test_rule_one_lets_a_when_keep_only_the_secrets_in_the_modes_it_leaves_out():
    """A "when" does not switch rule 1 off: a secret read in a mode the connection serves is still refused."""
    # The key mode's key: in a branch the when does not list, so read with no connection
    assert rule_one_problems(_moded(), SHARED) == []
    # A when key that is itself secret selects the other mode (tool_slack's webhook URL)
    hook = {'name': 'hook', 'type': 'string', 'secret': True}
    assert rule_one_problems(_moded(hook, when={'mode': ['connection'], 'hook': [None]}), SHARED) == []
    # A root secret is read in every mode, the connection's included
    token = {'name': 'token', 'type': 'string', 'secret': True}
    assert rule_one_problems(_moded(token), SHARED) == [
        'nodes/src/nodes/demo/services.json: its connection serves the modes its "when" selects, yet the secret '
        'settings [\'token\'] are read there: remove them, or keep them only in a mode the "when" leaves out'
    ]
    # So is one in the branch the when lists
    served = {**_MODED, 'enum': {**_MODED['enum'], 'connection': {'properties': [token]}}}
    services = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(properties=[served], credentials={'type': 'demo', 'when': {'mode': ['connection']}}),
        ),
    }
    assert len(rule_one_problems(services, SHARED)) == 1
    # Unless it is excused by name, with its reason
    assert rule_one_problems(_moded(token), SHARED, {'nodes/src/nodes/demo/services.json: token'}) == []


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


def test_rule_two_catches_a_new_setting_in_a_new_folder_a_listed_folder_and_a_new_file_and_one_that_stopped():
    """Per setting: an entry off the list fails wherever it is; a listed entry no longer declared fails too."""
    services = {
        'nodes/src/nodes/fresh/services.json': ('fresh', _service(properties=['demo.apikey'])),
        'nodes/src/nodes/listed/services.json': (
            'listed',
            _service(properties=['demo.apikey', {'name': 'extra', 'type': 'string', 'secret': True}]),
        ),
        'nodes/src/nodes/listed/services.more.json': ('listed', _service(properties=['demo.apikey'])),
        'nodes/src/nodes/clean/services.json': ('clean', _service(properties=['demo.host'])),
    }
    allowed = {f'listed/services.json: demo.apikey ({DEMO_FILE})', 'clean/services.json: demo.host'}
    assert allow_list_problems(services, SHARED, allowed) == [
        f'fresh/services.json: demo.apikey ({DEMO_FILE}) is a secret setting: a node takes its keys from an Agent '
        'Connection (a "credentials" block), never from a "secret": true setting',
        'listed/services.json: extra is a secret setting: a node takes its keys from an Agent Connection '
        '(a "credentials" block), never from a "secret": true setting',
        f'listed/services.more.json: demo.apikey ({DEMO_FILE}) is a secret setting: a node takes its keys from an '
        'Agent Connection (a "credentials" block), never from a "secret": true setting',
        'clean/services.json: demo.host is no longer a secret setting: remove it from ALLOWED in '
        f'{Path(__file__).name}',
    ]
    every = secret_entries(services, SHARED)
    assert allow_list_problems(services, SHARED, every) == []
