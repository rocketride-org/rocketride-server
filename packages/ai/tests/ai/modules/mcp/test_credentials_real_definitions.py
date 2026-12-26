# Copyright 2026 Aparavi Software AG. MIT License.
"""The MCP credentials catalog against the REAL node definitions (R276).

Every node whose definition carries a `credentials` block runs on a keyring
connection, so a catalog that missed the block would report "no setup" for
it and its start would be refused AUTH_REQUIRED. Every other node with a
setting flagged secret is listed 'set on the node', and nothing the catalog
answers holds a ``${NAME}`` placeholder. The ``env`` members some services
files may still carry are not read: every assertion here holds with or
without them. These tests read the shipped definitions, not fixtures, so a
node converted later is covered the day it lands.

A block's `when` (D10) is checked here too: every shipped one names root
settings of its node and values their enums list, as the server's loader
holds it (`task_credentials.read_when`).

Two sources: the `services*.json` files of this source tree (always), and
the definitions the engine resolves (`rocketlib.getServiceDefinitions`),
when the engine is importable. The engine's nodes are its own install, which
may predate this tree, so each source is checked against itself.
"""

import dataclasses
import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from ai.modules.mcp import credentials as creds
from ai.modules.mcp.redact import clean_text

#: The repository root: packages/ai/tests/ai/modules/mcp/ is six levels below it.
REPO_ROOT = Path(__file__).resolve().parents[6]

#: Where the nodes' service definitions live.
NODES_DIR = REPO_ROOT / 'nodes' / 'src' / 'nodes'


def _strip_jsonc():
    """The node lint's own JSONC reader (services files carry // comments and trailing commas)."""
    spec = importlib.util.spec_from_file_location(
        '_lint_node_code_for_r276', REPO_ROOT / 'scripts' / 'lint-node-code.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.strip_jsonc


def _source_definitions() -> Dict[str, Dict[str, Any]]:
    """Every service this tree's nodes define, by logical type, as authored.

    A file with no ``protocol`` defines no service (a property definition
    file, such as ``core/services.common.json``) and is left out. The logical
    type is the protocol up to its first ``:``, as the engine keys it.
    """
    strip_jsonc = _strip_jsonc()
    definitions = {}
    for path in sorted(NODES_DIR.glob('*/services*.json')):
        definition = json.loads(strip_jsonc(path.read_text(encoding='utf-8')))
        protocol = definition.get('protocol') if isinstance(definition, dict) else None
        if not isinstance(protocol, str) or not protocol.split(':')[0]:
            continue
        definitions[protocol.split(':')[0]] = definition
    return definitions


def _with_credentials_block(definitions: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The definitions that carry a `credentials` block, by name."""
    return {
        name: definition
        for name, definition in definitions.items()
        if isinstance(definition, dict) and isinstance(definition.get('credentials'), dict)
    }


def _missing_from_catalog(definitions: Dict[str, Any]) -> list:
    """Each credentials node the catalog leaves out or lists with the wrong type or scopes, one line each."""
    catalog = creds.catalog_from_definitions(definitions)
    problems = []
    for name, definition in sorted(_with_credentials_block(definitions).items()):
        block = definition['credentials']
        spec = catalog.get(name)
        if spec is None:
            problems.append(f'{name}: not in the catalog')
            continue
        if spec.connection != block.get('type'):
            problems.append(f'{name}: connection {spec.connection!r}, its block names {block.get("type")!r}')
        if spec.scopes != tuple(block.get('scopes') or ()):
            problems.append(f'{name}: scopes {spec.scopes!r}, its block has {block.get("scopes")!r}')
    return problems


def test_every_source_node_with_a_credentials_block_is_in_the_catalog():
    definitions = _source_definitions()
    credentialed = _with_credentials_block(definitions)

    # Guard against a vacuous pass: #3615's two providers and Qdrant's scope
    # must be among them, or the walk found the wrong files
    assert {'rocketride.llm_openai', 'rocketride.llm_anthropic', 'rocketride.qdrant'} <= set(credentialed), sorted(
        credentialed
    )
    assert _missing_from_catalog(definitions) == []


def test_source_connection_nodes_are_never_configured_and_have_no_wiring():
    # With no connections read, every one is unconfirmed: never configured
    catalog = creds.catalog_from_definitions(_source_definitions())
    connection_specs = [spec for spec in catalog.values() if spec.connection is not None]

    assert connection_specs
    for spec in connection_specs:
        described = creds.describe_state(spec, creds.evaluate(spec))
        assert described['status'] == creds.UNCONFIRMED, spec.name
        assert 'wiring' not in described, spec.name
        assert spec.fields == (), spec.name


def _when_problems(definitions: Dict[str, Any], schema_of) -> list:
    """Each block's ``when`` the server refuses, one line each, read as ``credential_decl`` reads it.

    A ``when`` names root settings of the node and values their enums list,
    which only the node's engine-resolved schema can say: a node carrying
    one whose schema cannot be had is a problem too, never a pass.
    """
    from ai.modules.task.task_credentials import read_when

    problems = []
    for name, definition in sorted(_with_credentials_block(definitions).items()):
        # A block with no member has none; an explicit null is a when read_when refuses
        if 'when' not in definition['credentials']:
            continue
        raw = definition['credentials']['when']
        schema = schema_of(name)
        if schema is None:
            problems.append(f'{name}: carries "when", but no engine-resolved schema to check it against')
            continue
        try:
            read_when(raw, schema)
        except ValueError as error:
            problems.append(f'{name}: {error}')
    return problems


def _global_definitions() -> Dict[str, Any]:
    """The property definitions every node may name: core/services.common*.json."""
    strip_jsonc = _strip_jsonc()
    found: Dict[str, Any] = {}
    for path in sorted((NODES_DIR / 'core').glob('services.common*.json')):
        found.update(json.loads(strip_jsonc(path.read_text(encoding='utf-8'))).get('propertyDefinitions') or {})
    return found


def _file_schema(definition: Dict[str, Any], global_definitions: Dict[str, Any]) -> Dict[str, Any]:
    """
    A node's schema built from its services file alone, as far as a ``when`` reads it: no engine catalog.

    Each property definition is resolved by name (local over global, a
    ``base`` chain merged under its overrides), a leaf takes its path (a
    group's members under the group, a selector's branch leaves under the
    branch), and every ``"param": true`` leaf is listed in ``params``.
    The engine also hoists a leaf every branch shares; a ``when`` reads
    only root leaves, which hoisting never makes or unmakes.
    """
    named = {**global_definitions, **(definition.get('propertyDefinitions') or {})}
    params: List[Dict[str, str]] = []

    def resolve(spec: Any) -> Optional[Dict[str, Any]]:
        if isinstance(spec, str):
            found, name = dict(named.get(spec) or {}), spec.rsplit('.', 1)[-1]
        elif isinstance(spec, dict):
            found = dict(spec)
            name = found.get('name') or (
                found['base'].rsplit('.', 1)[-1] if isinstance(found.get('base'), str) else None
            )
        else:
            return None
        while isinstance(found.get('base'), str):
            base = found.pop('base')
            found = {**(named.get(base) or {}), **found}
        found['name'] = name
        return found if name else None

    def walk(specs: Any, prefix: str) -> List[Dict[str, Any]]:
        out = []
        for spec in specs if isinstance(specs, list) else []:
            prop = resolve(spec)
            if prop is None:
                continue
            if isinstance(prop.get('properties'), list) and not isinstance(prop.get('enum'), dict):
                prop['properties'] = walk(prop['properties'], f'{prefix}{prop["name"]}.')
                out.append(prop)
                continue
            prop['path'] = f'{prefix}{prop["name"]}'
            if prop.pop('param', False):
                params.append({'field': prop['path']})
            if isinstance(prop.get('enum'), dict):
                prop['enum'] = {
                    branch: {**(body or {}), 'properties': walk((body or {}).get('properties'), f'{prefix}{branch}.')}
                    for branch, body in prop['enum'].items()
                }
            out.append(prop)
        return out

    properties = walk(definition.get('properties'), '')
    return {'capabilities': 0, 'params': params, 'properties': properties}


def test_every_shipped_credentials_when_is_well_formed():
    # D10: a when's keys are root settings of the node that are no parameter, its values ones their
    # enums list, only null for a secret setting or one that never holds text; read from the services
    # files themselves, so it is checked wherever the tests run, the engine or none
    definitions = _source_definitions()
    global_definitions = _global_definitions()
    carrying = [
        name for name, definition in _with_credentials_block(definitions).items() if 'when' in definition['credentials']
    ]
    # Guard against a vacuous pass: the services that convert one auth mode carry a when
    assert carrying, 'the walk found no credentials block with a when'
    assert _when_problems(definitions, lambda name: _file_schema(definitions[name], global_definitions)) == []


def test_every_shipped_credentials_when_is_well_formed_against_the_engine():
    # The same, against the engine-resolved schema where the engine is here
    pytest.importorskip('engLib', reason="this one reads the node's engine-resolved schema")
    from ai.common import node_config

    definitions = _source_definitions()
    carrying = [name for name, item in _with_credentials_block(definitions).items() if 'when' in item['credentials']]
    if not any(node_config.node_schema(name) is not None for name in carrying):
        pytest.skip('the engine has none of the nodes that carry a when loaded')
    assert _with_credentials_block(definitions), 'the walk found no node with a credentials block'
    assert _when_problems(definitions, node_config.node_schema) == []


def test_the_shipped_when_check_names_each_node_whose_when_is_refused():
    # The walk's own guard: a bad when, one on a parameter, and one no schema can check, are each a problem
    schema = {
        'properties': [
            {'name': 'auth', 'path': 'auth', 'type': 'string', 'enum': [['key', 'Key'], ['connection', 'Connection']]},
            {'name': 'repo', 'path': 'repo', 'type': 'string'},
        ],
        'params': [{'field': 'repo'}],
    }
    definitions = {
        'fx_good': {'credentials': {'type': 'openai', 'when': {'auth': ['connection', None]}}},
        'fx_bad': {'credentials': {'type': 'openai', 'when': {'auth': ['vault']}}},
        'fx_param': {'credentials': {'type': 'openai', 'when': {'repo': [None]}}},
        'fx_unknown': {'credentials': {'type': 'openai', 'when': {'auth': ['key']}}},
        'fx_plain': {'credentials': {'type': 'openai'}},
    }

    problems = _when_problems(definitions, lambda name: None if name == 'fx_unknown' else schema)

    assert problems == [
        'fx_bad: "credentials.when" gives "auth" \'vault\', which is not one of its values',
        'fx_param: "credentials.when" names "repo", which is a parameter: '
        'a when setting must be configuration, which no call can set',
        'fx_unknown: carries "when", but no engine-resolved schema to check it against',
    ]


def test_every_engine_resolved_node_with_a_credentials_block_is_in_the_catalog():
    pytest.importorskip('engLib', reason='the resolved definitions come from the engine')
    import rocketlib
    from rocketlib import IJson

    definitions = IJson.toDict(rocketlib.getServiceDefinitions())['services']
    credentialed = _with_credentials_block(definitions)

    assert credentialed, 'the engine resolved no node with a credentials block'
    assert _missing_from_catalog(definitions) == []
    catalog = creds.catalog_from_definitions(definitions)
    for name, definition in credentialed.items():
        # The engine resolves the block into its type, label included
        assert catalog[name].connection_label == definition['credentials'].get('label', catalog[name].connection)


def _resolved_source_definitions() -> Dict[str, Dict[str, Any]]:
    """Each source definition with its properties resolved from its file alone, as `_file_schema` builds them.

    An authored file lists its settings by name; the engine hands each one
    over as an object with its ``path``, which is what the catalog walks.
    """
    definitions = _source_definitions()
    global_definitions = _global_definitions()
    return {
        name: {**definition, 'properties': _file_schema(definition, global_definitions)['properties']}
        for name, definition in definitions.items()
    }


def _catalog_reply(spec) -> str:
    """Everything the catalog answers about ``spec`` with no connections read, as one JSON text."""
    state = creds.evaluate(spec)
    return json.dumps(
        {
            'entry': dataclasses.asdict(spec),
            'state': state,
            'described': creds.describe_state(spec, state),
            'setup': creds.setup_block(spec, state),
        }
    )


def test_no_shipped_source_node_takes_its_secret_in_its_own_setting():
    """No secret is ever a node setting: every shipped node that needs one names a connection, and the catalog's
    walk agrees with an independent read of the resolved definitions.
    """
    definitions = _resolved_source_definitions()
    catalog = creds.catalog_from_definitions(definitions)
    # Read independently of the catalog's walk: a resolved setting flagged secret anywhere in a node with no block
    with_block = _with_credentials_block(definitions)
    with_secret = {
        name
        for name, definition in definitions.items()
        if name not in with_block and '"secret": true' in json.dumps(definition['properties'])
    }
    secret_only = {name for name, spec in catalog.items() if spec.connection is None}

    # Guard against a vacuous pass: the walk read the shipped nodes, and some of them take a connection
    assert with_block, 'the walk found no node that takes a connection'
    assert secret_only == with_secret == set()


@pytest.mark.parametrize('resolved', [False, True], ids=['as_authored', 'resolved'])
def test_no_source_node_reply_holds_a_placeholder(resolved):
    definitions = _resolved_source_definitions() if resolved else _source_definitions()
    catalog = creds.catalog_from_definitions(definitions)

    assert catalog
    for name, spec in sorted(catalog.items()):
        reply = _catalog_reply(spec)
        assert '${' not in reply, name
        for gone in ('"wiring"', '"suggests"', '"variables"', '"candidates"'):
            assert gone not in reply, (name, gone)


def test_no_engine_resolved_node_reply_holds_a_placeholder():
    pytest.importorskip('engLib', reason='the resolved definitions come from the engine')
    import rocketlib
    from rocketlib import IJson

    catalog = creds.catalog_from_definitions(IJson.toDict(rocketlib.getServiceDefinitions())['services'])

    assert catalog, 'the engine resolved no node with a credential'
    for name, spec in sorted(catalog.items()):
        assert '${' not in _catalog_reply(spec), name
        if spec.connection is None:
            assert creds.evaluate(spec)['status'] == creds.SET_ON_NODE, name


# A secret field whose name alone is an ordinary word. FalkorDB's url and MongoDB Atlas's host hold a
# login only as ``user:password@``, which clean_text cuts from any URL; Guild's keyId is the key's id,
# useless without its keySecret.
_PLAIN_NAMES = {'url', 'host', 'keyId'}


def _properties(value: Any, into: Dict[str, Any]) -> Dict[str, Any]:
    """Every property definition of a services file, at any depth, by its key; the first one seen wins."""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, dict):
                into.setdefault(key, item)
            _properties(item, into)
    elif isinstance(value, list):
        for item in value:
            _properties(item, into)
    return into


def _is_secret(properties: Dict[str, Any], key: str, seen: tuple = ()) -> bool:
    """Whether the property ``key`` is flagged ``secret``, itself or through its ``base``, as the engine expands it."""
    prop = properties.get(key)
    if not isinstance(prop, dict) or key in seen:
        return False
    if 'secret' in prop:
        return prop['secret'] is True
    return isinstance(prop.get('base'), str) and _is_secret(properties, prop['base'], (*seen, key))


def _secret_names(properties: Dict[str, Any]) -> tuple:
    """
    The names a connection stores its secret fields under.

    Returns:
        The short name of every secret property (``grant``), and the stored path of every secret field of a
        credential mode (``user.grant``): ``<mode>.<short name>``, as ``ai.credentials.credential_types`` reads it.
    """
    short = {key.split('.')[-1] for key in properties if _is_secret(properties, key)}
    stored = set()
    for key, prop in properties.items():
        modes = prop.get('enum') if key.split('.')[-1] == 'credentialMode' else None
        for mode, branch in (modes or {}).items() if isinstance(modes, dict) else ():
            for field in branch.get('properties', ()) if isinstance(branch, dict) else ():
                if isinstance(field, str) and _is_secret(properties, field):
                    stored.add(f'{mode}.{field.split(".")[-1]}')
    return short, stored


def test_errors_clean_every_secret_field_a_connection_holds():
    """Error text that repeats a connection's fields, by short name or stored path, never shows a secret one's value."""
    strip_jsonc = _strip_jsonc()
    properties: Dict[str, Any] = {}
    for path in sorted(NODES_DIR.glob('*/services*.json')):
        _properties(json.loads(strip_jsonc(path.read_text(encoding='utf-8'))), properties)
    short, stored = _secret_names(properties)
    assert {'serviceAccountKey', 'grant', 'connectionSshKey', 'webhookUrl'} <= short, short
    # The stored paths the review found shown (one per mode field it ran), and a mode's field by its base
    assert {
        'user.grant',
        'serviceAccount.serviceAccountKey',
        'pat.pat',
        'streamableHttp.bearer',
        'streamableHttp.headers',
        'sse.bearer',
        'sse.headers',
        'stdio.env',
        'header.webhookHeaderValue',
        'webhook.webhookUrl',
        'own.apikey',
    } <= stored, stored

    names = short | stored
    shown = [
        text
        for field in sorted(name for name in names if name.split('.')[-1] not in _PLAIN_NAMES)
        for text in (f'{field}=hunter2zz', f'"{field}": "hunter2zz"', f"{{'{field}': 'hunter2zz'}}")
        if 'hunter2zz' in clean_text(text)
    ]
    assert shown == []
    for url in ('redis://default:hunter2zz@db.example:6379', 'mongodb+srv://u:hunter2zz@c0.example.net/x'):
        assert 'hunter2zz' not in clean_text(f'url={url}') and 'hunter2zz' not in clean_text(f'host: "{url}"')
