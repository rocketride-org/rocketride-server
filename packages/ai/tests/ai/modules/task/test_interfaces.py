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
# =============================================================================
"""The interface map of a pipeline spec (plan 3.6): sources under their own
address, every other node under the pipe address, one entry per catalog
classType, ``name`` always present, no reachability, no engine. And what
each source is (``pipe_sources``): its kind, entry, title and lanes, from its
provider's declaration, under the same address, and the stores its data reaches,
by the engine's own walk.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

from ai.modules.task.interfaces import SOURCE_KINDS, pipe_interfaces, pipe_sources, schedule_refusal, takes_data

# ==== Fixtures =================================================================

CATALOG: Dict[str, Dict[str, Any]] = {
    'rocketride.chat': {
        'title': 'Chat',
        'classType': ['source', 'chat'],
        'sourceKind': 'request',
        'lanes': {'_source': ['questions']},
    },
    'rocketride.tools': {
        'title': 'Tools',
        'classType': ['source', 'tools'],
        'sourceKind': 'request',
        'invoke': {'tool': {'min': 0}},
        'lanes': {'_source': []},
    },
    'rocketride.telegram': {
        'title': 'Telegram Bot',
        'classType': ['source'],
        'sourceKind': 'listener',
        'lanes': {'_source': ['text', 'image', 'tags']},
    },
    'rocketride.filesys': {'title': 'Local File System', 'classType': ['source'], 'lanes': {'_source': ['tags']}},
    'rocketride.odd_kind': {'title': 'Odd', 'classType': ['source'], 'sourceKind': 'remote'},
    'rocketride.tool_pipe': {
        'title': 'Pipeline Tool',
        'classType': ['tool'],
        'sourceKind': 'request',
        'lanes': {'_source': ['text', 'questions']},
    },
    'rocketride.llm_agent': {'classType': ['llm', 'agent']},
    'rocketride.db_postgres': {'classType': ['database', 'tool']},
    'rocketride.db_mysql': {'classType': ['database', 'tool']},
    'rocketride.extract_data': {'classType': ['tool']},
    'rocketride.legacy_source': {'classType': 'source'},
    'rocketride.dropper': {
        'title': 'Dropper',
        'classType': ['source', 'dropper'],
        'sourceKind': 'request',
        'lanes': {'_source': ['tags']},
    },
    'rocketride.parse': {'classType': ['data']},
    'rocketride.embedding': {'classType': ['embedding']},
    'rocketride.vector_db': {'classType': ['store', 'tool']},
    'rocketride.other_db': {'classType': ['store']},
}


async def lookup(provider: str) -> Optional[Dict[str, Any]]:
    """The fake catalog: the entry, or None for an unknown node."""
    return CATALOG.get(provider)


def _pipeline() -> Dict[str, Any]:
    """Two sources: chat → agent → two databases; tools → extract."""
    return {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'chat',
        'components': [
            {'id': 'chat', 'provider': 'rocketride.chat', 'name': 'My Chat Box', 'config': {'mode': 'Source'}},
            {'id': 'agent', 'provider': 'rocketride.llm_agent', 'input': [{'lane': 'questions', 'from': 'chat'}]},
            {'id': 'db_main', 'provider': 'rocketride.db_postgres', 'name': 'Ops DB'},
            {'id': 'mysql_1', 'provider': 'rocketride.db_mysql'},
            {'id': 'tools', 'provider': 'rocketride.tools', 'config': {'mode': 'Source'}},
            {'id': 'parse', 'provider': 'rocketride.extract_data'},
        ],
    }


# ==== Tests ====================================================================


@pytest.mark.asyncio
async def test_sources_sit_under_their_own_address_and_nodes_under_the_pipe_address():
    interfaces = await pipe_interfaces(_pipeline(), 'acme', 'docBrain', lookup)

    assert set(interfaces) == {'acme.docBrain.chat', 'acme.docBrain.tools', 'acme.docBrain'}
    assert interfaces['acme.docBrain.chat'] == {
        'source': [{'nodeId': 'chat', 'name': 'My Chat Box'}],
        'chat': [{'nodeId': 'chat', 'name': 'My Chat Box'}],
    }
    assert interfaces['acme.docBrain.tools']['tools'] == [{'nodeId': 'tools', 'name': 'tools'}]
    assert interfaces['acme.docBrain']['database'] == [
        {'nodeId': 'db_main', 'name': 'Ops DB'},
        {'nodeId': 'mysql_1', 'name': 'mysql_1'},
    ]


@pytest.mark.asyncio
async def test_a_node_contributes_one_entry_per_class_type_it_carries():
    interfaces = await pipe_interfaces(_pipeline(), 'acme', 'docBrain', lookup)
    pipe = interfaces['acme.docBrain']

    # Postgres is a database AND a tool; the agent an llm AND an agent
    assert {'nodeId': 'db_main', 'name': 'Ops DB'} in pipe['database']
    assert {'nodeId': 'db_main', 'name': 'Ops DB'} in pipe['tool']
    assert pipe['llm'] == [{'nodeId': 'agent', 'name': 'agent'}]
    assert pipe['agent'] == [{'nodeId': 'agent', 'name': 'agent'}]
    # extract_data is a tool only
    assert {'nodeId': 'parse', 'name': 'parse'} in pipe['tool']
    assert 'parse' not in [entry['nodeId'] for entry in pipe['database']]


@pytest.mark.asyncio
async def test_name_is_the_display_name_else_the_node_id():
    interfaces = await pipe_interfaces(_pipeline(), 'acme', 'docBrain', lookup)
    names = {entry['nodeId']: entry['name'] for entry in interfaces['acme.docBrain']['database']}

    assert names == {'db_main': 'Ops DB', 'mysql_1': 'mysql_1'}


@pytest.mark.asyncio
async def test_a_spec_marked_source_the_catalog_does_not_know_is_still_a_source():
    pipeline = {
        'schema': 2,
        'components': [{'id': 'mine', 'provider': 'rocketride.custom_src', 'config': {'mode': 'Source'}}],
    }
    interfaces = await pipe_interfaces(pipeline, 'acme', 'p', lookup)

    assert interfaces == {'acme.p.mine': {'source': [{'nodeId': 'mine', 'name': 'mine'}]}}


@pytest.mark.asyncio
async def test_a_string_class_type_is_read_as_one_word():
    pipeline = {'schema': 2, 'components': [{'id': 's', 'provider': 'rocketride.legacy_source'}]}
    interfaces = await pipe_interfaces(pipeline, 'acme', 'p', lookup)

    assert interfaces == {'acme.p.s': {'source': [{'nodeId': 's', 'name': 's'}]}}


@pytest.mark.asyncio
async def test_unknown_nodes_and_unaddressable_components_contribute_nothing():
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'ghost', 'provider': 'rocketride.no_such_node'},
            {'provider': 'rocketride.db_postgres'},
            {'id': 'no_provider'},
            'not a component',
        ],
    }
    interfaces = await pipe_interfaces(pipeline, 'acme', 'p', lookup)

    assert interfaces == {}


@pytest.mark.asyncio
async def test_an_empty_spec_answers_an_empty_map():
    assert await pipe_interfaces({}, 'acme', 'p', lookup) == {}


# ==== pipe_sources ===============================================================


def _sourced(*components: Dict[str, Any]) -> Dict[str, Any]:
    """A spec of the given components, each marked a source."""
    return {'schema': 2, 'components': [{**c, 'config': {'mode': 'Source'}} for c in components]}


@pytest.mark.asyncio
async def test_sources_sit_under_the_addresses_the_interface_map_gives_them():
    interfaces = await pipe_interfaces(_pipeline(), 'acme', 'docBrain', lookup)
    sources = await pipe_sources(_pipeline(), 'acme', 'docBrain', lookup)

    assert list(sources) == ['acme.docBrain.chat', 'acme.docBrain.tools']
    assert set(sources) == {address for address, by_class in interfaces.items() if 'source' in by_class}


@pytest.mark.asyncio
async def test_a_source_is_described_by_what_its_service_declares():
    sources = await pipe_sources(_pipeline(), 'acme', 'docBrain', lookup)

    assert sources['acme.docBrain.chat'] == {
        'nodeId': 'chat',
        'name': 'My Chat Box',
        'title': 'Chat',
        'kind': 'request',
        'entry': 'data',
        'lanes': ['questions'],
        'stores': [],
    }


@pytest.mark.asyncio
async def test_services_that_share_the_source_class_type_alone_are_told_apart():
    # Telegram and the file system both carry ['source'] and nothing else
    pipeline = {
        'schema': 2,
        'components': [{'id': 'tg', 'provider': 'rocketride.telegram'}, {'id': 'fs', 'provider': 'rocketride.filesys'}],
    }
    sources = await pipe_sources(pipeline, 'acme', 'p', lookup)

    assert sources['acme.p.tg']['kind'] == 'listener'
    assert sources['acme.p.tg']['title'] == 'Telegram Bot'
    assert sources['acme.p.tg']['lanes'] == ['text', 'image', 'tags']
    assert sources['acme.p.fs']['kind'] == 'scan'


@pytest.mark.asyncio
async def test_a_service_that_declares_no_kind_or_an_unknown_one_is_a_scan():
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'fs', 'provider': 'rocketride.filesys'},
            {'id': 'odd', 'provider': 'rocketride.odd_kind'},
        ],
    }
    sources = await pipe_sources(pipeline, 'acme', 'p', lookup)

    assert sources['acme.p.fs']['kind'] == 'scan'
    assert sources['acme.p.odd']['kind'] == 'scan'
    assert sources['acme.p.odd']['lanes'] == []


@pytest.mark.asyncio
async def test_a_source_that_hosts_tools_or_is_one_is_entered_by_tool_calls():
    sources = await pipe_sources(
        _sourced({'id': 'host', 'provider': 'rocketride.tools'}, {'id': 'run', 'provider': 'rocketride.tool_pipe'}),
        'acme',
        'p',
        lookup,
    )

    assert sources['acme.p.host']['entry'] == 'tool'
    assert sources['acme.p.run']['entry'] == 'tool'
    assert sources['acme.p.run']['kind'] == 'request'
    assert sources['acme.p.run']['lanes'] == ['text', 'questions']


@pytest.mark.asyncio
async def test_a_source_the_catalog_does_not_know_is_a_scan_titled_by_its_name():
    pipeline = _sourced({'id': 'mine', 'provider': 'rocketride.custom_src', 'name': 'Mine'})
    sources = await pipe_sources(pipeline, 'acme', 'p', lookup)

    assert sources == {
        'acme.p.mine': {
            'nodeId': 'mine',
            'name': 'Mine',
            'title': 'Mine',
            'kind': 'scan',
            'entry': 'data',
            'lanes': [],
            'stores': [],
        }
    }


@pytest.mark.asyncio
async def test_components_that_are_not_sources_are_not_described():
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'agent', 'provider': 'rocketride.llm_agent'},
            {'id': 'run', 'provider': 'rocketride.tool_pipe'},
            {'id': 'ghost', 'provider': 'rocketride.no_such_node'},
            {'provider': 'rocketride.chat'},
            'not a component',
        ],
    }

    assert await pipe_sources(pipeline, 'acme', 'p', lookup) == {}
    assert await pipe_sources({}, 'acme', 'p', lookup) == {}


# ==== The stores a source reaches ==============================================


@pytest.fixture
def engine_walk():
    """These cases follow the wiring with the engine's own walk; without its binding there is nothing to check."""
    from ai.modules.task import engine_key

    if engine_key.pipeline_stack({'components': []}, '') is None:
        pytest.skip('the engine walk is not loaded')


def _node(node_id: str, provider: str, *inputs: Tuple[str, str], control: str = '') -> Dict[str, Any]:
    """One component fed by ``(lane, from)`` pairs, and called as a tool by ``control`` when it names a node."""
    node: Dict[str, Any] = {'id': node_id, 'provider': f'rocketride.{provider}', 'config': {}}
    if inputs:
        node['input'] = [{'lane': lane, 'from': source} for lane, source in inputs]
    if control:
        node['control'] = [{'classType': 'tool', 'from': control}]
    return node


async def _stores(*components: Dict[str, Any]) -> Dict[str, Any]:
    """The ``stores`` of every source of a spec, by the source's id."""
    sources = await pipe_sources({'schema': 2, 'components': list(components)}, 'acme', 'p', lookup)
    return {source['nodeId']: source['stores'] for source in sources.values()}


@pytest.mark.asyncio
async def test_a_source_wired_to_a_store_reaches_it(engine_walk):
    assert await _stores(_node('drop', 'dropper'), _node('db', 'vector_db', ('documents', 'drop'))) == {
        'drop': [{'nodeId': 'db', 'lanes': ['documents']}]
    }


@pytest.mark.asyncio
async def test_a_store_behind_intermediate_nodes_is_reached(engine_walk):
    # The file lists the store first: the walk follows the wiring, not the file's order
    assert await _stores(
        _node('db', 'vector_db', ('documents', 'embed')),
        _node('embed', 'embedding', ('documents', 'parse')),
        _node('parse', 'parse', ('tags', 'drop')),
        _node('drop', 'dropper'),
    ) == {'drop': [{'nodeId': 'db', 'lanes': ['documents']}]}


@pytest.mark.asyncio
async def test_of_two_like_sources_only_the_wired_one_reaches_the_store(engine_walk):
    # The second dropper ends in a parser that feeds nothing: a file sent to it completes and is stored nowhere
    assert await _stores(
        _node('drop_1', 'dropper'),
        _node('parse_1', 'parse', ('tags', 'drop_1')),
        _node('db', 'vector_db', ('documents', 'parse_1')),
        _node('drop_2', 'dropper'),
        _node('parse_2', 'parse', ('tags', 'drop_2')),
    ) == {'drop_1': [{'nodeId': 'db', 'lanes': ['documents']}], 'drop_2': []}


@pytest.mark.asyncio
async def test_the_lanes_tell_a_source_that_stores_from_one_that_searches(engine_walk):
    assert await _stores(
        _node('chat', 'chat'),
        _node('drop', 'dropper'),
        _node('embed', 'embedding', ('questions', 'chat')),
        _node('db', 'vector_db', ('questions', 'embed'), ('documents', 'drop')),
    ) == {
        'chat': [{'nodeId': 'db', 'lanes': ['questions']}],
        'drop': [{'nodeId': 'db', 'lanes': ['documents']}],
    }


@pytest.mark.asyncio
async def test_several_stores_are_in_the_order_of_the_pipeline_each_lane_once(engine_walk):
    assert await _stores(
        _node('drop', 'dropper'),
        _node('z_db', 'other_db', ('questions', 'parse'), ('documents', 'parse'), ('documents', 'drop')),
        _node('parse', 'parse', ('tags', 'drop')),
        _node('a_db', 'vector_db', ('documents', 'parse')),
    ) == {'drop': [{'nodeId': 'z_db', 'lanes': ['questions', 'documents']}, {'nodeId': 'a_db', 'lanes': ['documents']}]}


@pytest.mark.asyncio
async def test_a_cycle_ends_the_walk_and_hides_no_store(engine_walk):
    assert await _stores(
        _node('drop', 'dropper', ('tags', 'two')),
        _node('one', 'parse', ('tags', 'drop'), ('text', 'two')),
        _node('two', 'parse', ('text', 'one')),
        _node('db', 'vector_db', ('documents', 'two')),
        _node('lone', 'vector_db', ('documents', 'lone')),
    ) == {'drop': [{'nodeId': 'db', 'lanes': ['documents']}]}


@pytest.mark.asyncio
async def test_a_store_that_is_only_called_as_a_tool_is_not_reached(engine_walk):
    # A control connection is a call, with arguments of its own: what the source is sent never arrives there
    assert await _stores(
        _node('drop', 'dropper'),
        _node('agent', 'llm_agent', ('questions', 'drop')),
        _node('db', 'vector_db', control='agent'),
        _node('tools', 'tools'),
        _node('fed', 'vector_db', ('documents', 'drop'), control='tools'),
    ) == {'drop': [{'nodeId': 'fed', 'lanes': ['documents']}], 'tools': []}


@pytest.mark.asyncio
async def test_a_pipeline_with_no_stores_says_so_without_a_walk(monkeypatch):
    from ai.modules.task import engine_key

    monkeypatch.setattr(engine_key, 'pipeline_stack', lambda *_: pytest.fail('nothing to look for, nothing to walk'))

    assert await _stores(_node('drop', 'dropper'), _node('parse', 'parse', ('tags', 'drop'))) == {'drop': []}


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['no engine', 'refused'])
async def test_wiring_that_cannot_be_followed_is_not_reported_as_reaching_nothing(monkeypatch, failure):
    from ai.modules.task import engine_key

    def walk(pipeline, source):
        if failure == 'refused':
            raise ValueError('two components have one id')
        return None

    monkeypatch.setattr(engine_key, 'pipeline_stack', walk)
    pipeline = {'schema': 2, 'components': [_node('drop', 'dropper'), _node('db', 'vector_db', ('documents', 'drop'))]}
    sources = await pipe_sources(pipeline, 'acme', 'p', lookup)

    assert 'stores' not in sources['acme.p.drop']
    assert sources['acme.p.drop']['lanes'] == ['tags']


@pytest.mark.asyncio
async def test_following_the_wiring_leaves_the_pipeline_as_it_was(engine_walk):
    components = [_node('drop', 'dropper'), _node('db', 'vector_db', ('documents', 'drop'), control='drop')]
    before = json.dumps(components)

    await _stores(*components)

    assert json.dumps(components) == before


@pytest.mark.parametrize(
    ('provider', 'expected'),
    [
        ('rocketride.chat', True),  # a request source entered as data
        ('rocketride.tools', False),  # a request source entered by tool calls
        ('rocketride.tool_pipe', False),  # a source that is itself a tool
        ('rocketride.telegram', False),  # a listener drives itself
        ('rocketride.filesys', False),  # no declared kind: a scan
        ('rocketride.odd_kind', False),  # a kind the engine would refuse reads as a scan
        ('rocketride.no_such_node', False),  # unknown to the catalog
    ],
)
def test_takes_data_is_a_request_source_entered_as_data(provider, expected):
    """A caller's upload or send reaches only a request source entered as data, by the same rules as pipe_sources."""
    assert takes_data(CATALOG.get(provider)) is expected


# ==== What takes a schedule or a run-now =======================================

NOT_A_SOURCE = '"it" is not a source: only a source takes a schedule or a run-now'


async def _refusals(entry: Optional[Dict[str, Any]], config: Any = None, **component: Any) -> list:
    """The refusals of one component of that entry: of a schedule, of one with a run window, and of a run-now."""
    pipeline = {'schema': 2, 'components': [{'id': 'it', 'provider': 'rocketride.it', 'config': config, **component}]}

    async def entry_of(provider: str) -> Optional[Dict[str, Any]]:
        """The one entry, or None for an unknown node."""
        return entry

    return [
        await schedule_refusal(pipeline, 'it', entry_of),
        await schedule_refusal(pipeline, 'it', entry_of, window=60),
        await schedule_refusal(pipeline, 'it', entry_of, run_now=True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'entry',
    [
        {},
        {'classType': []},
        {'classType': ['target']},
        {'classType': ['tool'], 'invoke': {'tool': {'min': 0}}},
        {'classType': ['data'], 'lanes': {'text': ['text']}},
        {'classType': ['llm'], 'sourceKind': 'remote'},
        {'classType': ['sources'], 'lanes': None},
    ],
)
@pytest.mark.parametrize('config', [None, {}, {'mode': 'Target'}, {'mode': None}, 'Source'])
async def test_a_component_nothing_calls_a_source_takes_no_schedule_and_no_run_now(entry, config):
    assert await _refusals(entry, config) == [NOT_A_SOURCE] * 3


@pytest.mark.asyncio
async def test_the_refusal_names_the_component():
    refusals = await _refusals({'classType': ['target']}, name='Return text')
    assert refusals[0] == '"Return text" is not a source: only a source takes a schedule or a run-now'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'entry, config',
    [
        # Each mark is enough by itself
        ({'classType': ['source']}, None),
        ({'classType': 'source'}, None),
        ({'classType': [], 'sourceKind': 'scan'}, None),
        ({'classType': [], 'lanes': {'_source': ['tags']}}, None),
        ({'classType': [], 'lanes': {'_source': []}}, None),
        # The pipeline's own mark, in any letter case, as the engine reads it
        ({'classType': []}, {'mode': 'Source'}),
        ({'classType': []}, {'mode': 'source'}),
        ({'classType': []}, {'mode': 'SOURCE'}),
        # A node the catalog does not know
        (None, None),
        (None, {'mode': 'Target'}),
    ],
)
async def test_one_mark_is_enough_and_an_unknown_node_is_let_through(entry, config):
    assert await _refusals(entry, config) == [None] * 3


@pytest.mark.asyncio
async def test_the_rules_of_the_kinds_stay_word_for_word():
    request = '"it" is a request source: its callers start it, so it takes no schedule or run-now'
    listener = '"it" is a listener source: it runs until its run window closes, so its schedule needs a run window'
    for marks in ({'classType': ['source']}, {'classType': ['tool']}, {'classType': []}):
        assert await _refusals({**marks, 'sourceKind': 'request'}) == [request] * 3
        assert await _refusals({**marks, 'sourceKind': 'listener'}) == [listener, None, None]
        assert await _refusals({**marks, 'sourceKind': 'scan'}) == [None] * 3


@pytest.mark.asyncio
async def test_a_component_the_version_does_not_contain_is_left_to_the_callers_check():
    assert await schedule_refusal({'components': []}, 'gone', lookup) is None


#: The nodes that called themselves a source when the rule was written: none may ever be refused as "not a source".
#: Azure, SharePoint and the Pipeline Tool are not in the class ``source``. No run starts from the Pipeline Tool (an
#: agent's calls enter it), but it declares a kind, so it gets the request source's sentence.
SHIPPED_SOURCES = {
    'rocketride.aws',
    'rocketride.azure',
    'rocketride.chat',
    'rocketride.discord',
    'rocketride.dropper',
    'rocketride.filestore_source',
    'rocketride.filesys',
    'rocketride.ms_sharepointcpp',
    'rocketride.objstore',
    'rocketride.scraper_beautifulsoup_source',
    'rocketride.telegram',
    'rocketride.test_doors_listen',
    'rocketride.test_doors_scan',
    'rocketride.tool_pipe',
    'rocketride.tools',
    'rocketride.webhook',
}


def _definitions() -> Dict[str, Dict[str, Any]]:
    """Every node this tree defines, by full name, as authored (the node lint's own reader of commented JSON)."""
    root = Path(__file__).resolve().parents[6]
    spec = importlib.util.spec_from_file_location('_lint_for_schedules', root / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    definitions = {}
    for path in sorted((root / 'nodes' / 'src' / 'nodes').glob('*/services*.json')):
        definition = json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))
        name = str(definition.get('protocol') or '').split(':')[0]
        if name:
            definitions[name] = definition
    return definitions


def _made_as_a_source(definition: Dict[str, Any]) -> bool:
    """
    Whether anything in a node's definition calls it a source, read without the rule under test.

    Wider than the rule: the source form (``source.mode``) and an endpoint
    that is no target count too. A later source that says so ONLY there
    would be refused its schedules, and fails the test below until it
    declares its ``sourceKind``.
    """
    class_types = definition.get('classType') or []
    return (
        'source' in class_types
        or definition.get('sourceKind') in SOURCE_KINDS
        or '_source' in (definition.get('lanes') or {})
        or '"source.mode"' in json.dumps(definition)
        or (definition.get('register') == 'endpoint' and 'target' not in class_types)
    )


@pytest.mark.asyncio
async def test_every_source_this_tree_ships_stays_accepted_and_nothing_else_is():
    """Over every node definition: a source is never told it is not one, and every other node is."""
    definitions = _definitions()
    refused = {name for name, entry in definitions.items() if (await _refusals(entry))[0] == NOT_A_SOURCE}
    sources = {name for name, definition in definitions.items() if _made_as_a_source(definition)}

    assert SHIPPED_SOURCES <= set(definitions)
    assert not refused & (sources | SHIPPED_SOURCES)
    assert refused == set(definitions) - sources and len(refused) > 150


@pytest.mark.asyncio
async def test_the_servers_own_catalog_keeps_the_marks_the_rule_reads():
    """The entries the server answers with, not the files: each shipped source it knows is judged a source."""
    from ai.modules.task import services_catalog

    known = {name: await services_catalog.lookup_for(None)(name) for name in sorted(SHIPPED_SOURCES)}
    known = {name: entry for name, entry in known.items() if entry is not None}
    assert {'rocketride.azure', 'rocketride.webhook', 'rocketride.tool_pipe'} <= set(known)
    for name, entry in known.items():
        assert NOT_A_SOURCE not in await _refusals(entry), name
    request = '"it" is a request source: its callers start it, so it takes no schedule or run-now'
    assert await _refusals(known['rocketride.tool_pipe']) == [request] * 3
    parse = await services_catalog.lookup_for(None)('rocketride.parse')
    assert await _refusals(parse) == [NOT_A_SOURCE] * 3
