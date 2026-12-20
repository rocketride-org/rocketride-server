# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the node scaffolding tool (`tools/scaffold.py`).

The tool exists because the documented node contract is wrong in several
places, so these assert the emitted skeleton against the engine's real
requirements rather than against the docs.
"""

import ast
import json

import pytest

from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import scaffold


def _registry():
    registry = ToolRegistry()
    scaffold.register(registry)
    return registry


async def _scaffold(fake_engine, **args):
    args.setdefault('name', 'my_node')
    return await _registry().handler('scaffold_node')(fake_engine, None, args)


@pytest.fixture
def catalog_engine(fake_engine):
    """A fake engine whose catalog covers the lanes and class types these tests use."""
    fake_engine._services = {
        'services': {
            'question': {'classType': ['text'], 'lanes': {'text': ['questions']}},
            'ocr': {'classType': ['image'], 'lanes': {'image': ['text', 'documents']}},
            'ner': {'classType': ['documents'], 'lanes': {'documents': ['documents']}},
        }
    }
    return fake_engine


@pytest.mark.asyncio
async def test_every_generated_python_file_compiles(catalog_engine):
    """A skeleton that does not import is worse than no skeleton."""
    result = await _scaffold(catalog_engine)

    py = {p: c for p, c in result['files'].items() if p.endswith('.py')}
    assert len(py) == 3, f'expected the node init, IGlobal and IInstance, got {sorted(py)}'
    for path, content in py.items():
        ast.parse(content)  # raises SyntaxError if the template is malformed


@pytest.mark.asyncio
async def test_manifest_carries_the_keys_the_engine_actually_requires(catalog_engine):
    """
    The four traps that stop a node loading, none of them stated correctly in the docs.

    The engine refuses a manifest without the property model (``properties``) at
    load; a manifest without protocol is never registered as a service; register
    must name a factory type; and the import path is nodes.<name>.
    """
    result = await _scaffold(catalog_engine, name='my_node')

    manifest = json.loads(result['files']['nodes/my_node/services.json'])

    assert manifest['protocol'] == 'rocketride.my_node://'
    assert manifest['register'] == 'filter'
    assert manifest['path'] == 'nodes.my_node'
    assert manifest['properties'] == [], 'the engine refuses an old-format manifest (no "properties") at load'
    assert manifest['propertyDefinitions'] == {}
    for old_key in ('preconfig', 'fields', 'shape'):
        assert old_key not in manifest, f'{old_key} is the old format'


@pytest.mark.asyncio
async def test_the_skeleton_follows_the_package_contract(catalog_engine):
    """The engine imports IGlobal/IInstance as submodules; the config is the base class's view."""
    result = await _scaffold(catalog_engine, name='my_node')

    init = result['files']['nodes/my_node/__init__.py']
    assert 'import' not in init, '__init__.py is empty by contract (comment only)'

    iglobal = result['files']['nodes/my_node/IGlobal.py']
    assert 'self.config' in iglobal
    assert 'ai.common.config' not in iglobal and 'getNodeConfig' not in iglobal
    assert 'OPEN_MODE' not in iglobal, 'config mode is the IValidator loader path, not a beginGlobal early return'


@pytest.mark.asyncio
async def test_the_provider_is_the_protocol(catalog_engine):
    """Naming a component by its title instead of its protocol is the issue's own example."""
    result = await _scaffold(catalog_engine, name='my_node')

    assert result['provider'] == 'rocketride.my_node'
    assert any('provider is the protocol' in step for step in result['next_steps'])


@pytest.mark.asyncio
async def test_the_steps_lead_to_an_engine_that_loads_the_node(catalog_engine):
    """The engine lists a new node only from the folder --nodes names, never from its own nodes/ folder.

    Every path starts with nodes/, so the folder to name is the nodes/ under the one they are written to.
    """
    result = await _scaffold(catalog_engine, name='my_node')

    assert all(path.startswith('nodes/my_node/') for path in result['files'])
    steps = result['next_steps']
    assert "relative to a folder of your own, not the engine's" in steps[0]
    assert 'Start the engine with --nodes=<that folder>/nodes' in steps[1]
    assert 'publish it to the engine' in steps[2]


@pytest.mark.asyncio
async def test_the_parent_carries_no_package_marker(catalog_engine):
    """`nodes` is a namespace package: an __init__.py there would close it.

    A regular package resolves to one directory — the first on sys.path — so a
    scaffolded node would hide every node the engine ships, or be hidden by
    them. Leaving the parent unmarked is what lets both be imported.
    """
    result = await _scaffold(catalog_engine)

    assert 'nodes/__init__.py' not in result['files']


@pytest.mark.asyncio
async def test_depends_is_called_from_iglobal_not_init(catalog_engine):
    """README-nodes.md puts depends() in __init__.py and contradicts itself later."""
    result = await _scaffold(catalog_engine, name='my_node')

    assert 'depends(' in result['files']['nodes/my_node/IGlobal.py']
    assert 'depends(' not in result['files']['nodes/my_node/__init__.py']


@pytest.mark.asyncio
async def test_the_handler_matches_the_requested_lane(catalog_engine):
    """A text skeleton for a documents node would not run."""
    result = await _scaffold(catalog_engine, name='doc_node', lane_in='documents', lane_out='documents')

    instance = result['files']['nodes/doc_node/IInstance.py']
    assert 'def writeDocuments(self, documents: list):' in instance
    assert 'self.instance.writeDocuments(documents)' in instance


@pytest.mark.asyncio
async def test_class_type_is_checked_against_the_live_catalog(catalog_engine):
    """The allowed set follows the engine, so it cannot drift as nodes are added."""
    result = await _scaffold(catalog_engine, class_type='not_a_class')

    assert result['ok'] is False
    assert 'not_a_class' in result['message']
    assert 'text' in result['hint'], 'the hint should name what is actually available'


@pytest.mark.asyncio
async def test_a_name_that_is_not_importable_is_rejected(catalog_engine):
    """The engine imports nodes.<name>, so a bad name fails at load, not here."""
    for bad in ('My-Node', '9lives', 'class', 'my node'):
        result = await _scaffold(catalog_engine, name=bad)
        assert result['ok'] is False, f'{bad!r} should be rejected'


@pytest.mark.asyncio
async def test_an_unsupported_lane_is_refused_rather_than_guessed(catalog_engine):
    """Emitting a handler for a lane with no template would produce a node that cannot run."""
    result = await _scaffold(catalog_engine, lane_in='audio')

    assert result['ok'] is False
    assert 'audio' in result['message']


@pytest.mark.asyncio
async def test_the_tool_writes_nothing_itself(catalog_engine):
    """Files come back for the caller to write, matching load_pipeline's stance on reads."""
    result = await _scaffold(catalog_engine)

    assert isinstance(result['files'], dict)
    assert all(isinstance(c, str) for c in result['files'].values())


@pytest.mark.asyncio
async def test_a_malformed_class_type_entry_is_ignored(fake_engine):
    """A catalog entry holding a bare string must not widen the allowed set.

    Iterating it yields characters, so 'text' would admit 't', 'e' and 'x' as
    class types and reject the real one.
    """
    fake_engine._services = {
        'services': {
            'broken': {'classType': 'text', 'lanes': {'text': ['text']}},
            'good': {'classType': ['documents'], 'lanes': {'text': ['text']}},
        }
    }

    assert scaffold._class_types(fake_engine._services['services']) == {'documents'}

    result = await _scaffold(fake_engine, lane_in='text', class_type='x')
    assert result['ok'] is False, 'a character from a malformed entry is not a class type'


@pytest.mark.asyncio
async def test_a_non_string_argument_is_refused_rather_than_raised(catalog_engine):
    """Dispatch does not apply inputSchema, so arguments arrive with any type."""
    result = await _scaffold(catalog_engine, name=123)
    assert result['ok'] is False
    assert 'identifier' in result['message']

    # Falsy values included: `or` defaulting would swallow these before the check.
    for field in ('lane_in', 'lane_out', 'class_type'):
        for value in (42, 0, [], False):
            result = await _scaffold(catalog_engine, **{field: value})
            assert result['ok'] is False, f'{field} accepted {value!r}'
            assert field in result['message']


@pytest.mark.asyncio
async def test_lane_in_is_checked_against_the_live_catalog(catalog_engine):
    """A lane with a local template still has to be one the engine serves."""
    result = await _scaffold(catalog_engine, lane_in='table', lane_out='text', class_type='text')

    assert result['ok'] is False
    assert 'lane_in' in result['message'], result


@pytest.mark.asyncio
async def test_an_empty_catalog_refuses_the_node_rather_than_writing_unchecked_values(fake_engine):
    """With no components, class_type and the lanes cannot be checked, so nothing is written."""
    for empty in ({}, {'services': {}}, {'services': {'bare': {}}}):
        fake_engine._services = empty
        result = await _scaffold(fake_engine, class_type='text', lane_out='text')
        assert result['ok'] is False, empty
        assert 'no components' in result['message']
        assert 'files' not in result


#: A value holding a quote, a brace and a backslash: written raw, it would end its string and open structure.
HOSTILE = 'te"x}t\\{'


@pytest.mark.asyncio
async def test_a_quote_or_a_brace_in_a_field_stays_inside_its_json_string(fake_engine):
    """Every templated value is written as a JSON literal, so the manifest parses to exactly the values given."""
    fake_engine._services = {
        'services': {'odd': {'classType': [HOSTILE], 'lanes': {'text': [HOSTILE]}}},
    }

    result = await _scaffold(fake_engine, name='my_node', lane_in='text', lane_out=HOSTILE, class_type=HOSTILE)

    assert result['ok'] is True, result
    manifest = json.loads(result['files']['nodes/my_node/services.json'])
    assert manifest['classType'] == [HOSTILE]
    assert manifest['lanes'] == {'text': [HOSTILE]}
    assert (manifest['title'], manifest['protocol'], manifest['path']) == (
        'My Node',
        'rocketride.my_node://',
        'nodes.my_node',
    )


@pytest.mark.asyncio
async def test_lane_in_with_a_quote_or_a_brace_is_refused_before_any_template(catalog_engine):
    """lane_in picks the handler template, so only a lane with a template passes, whatever the catalog holds."""
    result = await _scaffold(catalog_engine, lane_in=HOSTILE)
    assert result['ok'] is False
    assert 'no handler template' in result['message']
