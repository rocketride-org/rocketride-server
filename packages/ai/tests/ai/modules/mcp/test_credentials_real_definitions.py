# Copyright 2026 Aparavi Software AG. MIT License.
"""The MCP credentials catalog against the REAL node definitions (R276).

Every node whose definition carries a `credentials` block runs on a keyring
connection and declares no `env` property, so a catalog built from `env`
properties alone drops it: MCP then reports "no setup" for it and its start
is refused AUTH_REQUIRED. These tests read the shipped definitions, not
fixtures, so a node converted later is covered the day it lands.

Two sources: the `services*.json` files of this source tree (always), and
the definitions the engine resolves (`rocketlib.getServiceDefinitions`),
when the engine is importable. The engine's nodes are its own install, which
may predate this tree, so each source is checked against itself.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict

import pytest

from ai.modules.mcp import credentials as creds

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
    file, such as ``core/services.credentials.json``, whose ``credentials``
    is the shared types, not a node's block) and is left out. The logical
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
    assert {'llm_openai', 'llm_anthropic', 'qdrant'} <= set(credentialed), sorted(credentialed)
    assert _missing_from_catalog(definitions) == []


def test_source_connection_nodes_are_never_configured_and_have_no_wiring():
    # With no connections read, every one is unconfirmed: never configured,
    # whatever variables the caller has
    catalog = creds.catalog_from_definitions(_source_definitions())
    connection_specs = [spec for spec in catalog.values() if spec.connection is not None]

    assert connection_specs
    for spec in connection_specs:
        described = creds.describe_state(spec, creds.evaluate(spec, ['ROCKETRIDE_OPENAI_KEY']))
        assert described['status'] == creds.UNCONFIRMED, spec.name
        assert 'wiring' not in described, spec.name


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
