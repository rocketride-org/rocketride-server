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
provider's declaration, under the same address, and the stores its data
is wired to, lane by lane.
"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

from ai.modules.task.interfaces import (
    SOURCE_KINDS,
    pipe_interfaces,
    pipe_permission,
    pipe_sources,
    schedule_refusal,
    takes_data,
)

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
    'rocketride.llm_agent': {'classType': ['llm', 'agent'], 'lanes': {'questions': ['answers']}},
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
    'rocketride.webhook': {
        'title': 'Webhook',
        'classType': ['source', 'webhook'],
        'sourceKind': 'request',
        'lanes': {'_source': ['tags', 'text', 'questions']},
    },
    'rocketride.parse': {'classType': ['data'], 'lanes': {'tags': ['text', 'table'], 'text': ['text']}},
    'rocketride.prep': {'classType': ['preprocessor'], 'lanes': {'text': ['documents'], 'table': ['documents']}},
    'rocketride.embedding': {
        'classType': ['embedding'],
        'lanes': {'documents': ['documents'], 'questions': ['questions']},
    },
    'rocketride.vector_db': {
        'classType': ['store', 'tool'],
        'lanes': {'documents': [], 'questions': ['documents', 'answers', 'questions']},
    },
    'rocketride.file_store': {'classType': ['store'], 'lanes': {'documents': ['json'], 'text': ['json']}},
    'rocketride.text_output': {'classType': ['target'], 'lanes': {'text': []}},
    'rocketride.prompt': {'classType': ['text'], 'lanes': {'text': [], 'questions': ['questions']}},
    'rocketride.no_lanes': {'classType': ['data']},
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


# ==== The stores a source is wired to ==========================================


def _node(node_id: str, provider: str, *inputs: Tuple[str, str], control: str = '') -> Dict[str, Any]:
    """One component fed by ``(lane, from)`` pairs, and called as a tool by ``control`` when it names a node."""
    node: Dict[str, Any] = {'id': node_id, 'provider': f'rocketride.{provider}', 'config': {}}
    if inputs:
        node['input'] = [{'lane': lane, 'from': source} for lane, source in inputs]
    if control:
        node['control'] = [{'classType': 'tool', 'from': control}]
    return node


async def _stores(*components: Dict[str, Any]) -> Dict[str, Any]:
    """The ``stores`` of every source of a spec, by the source's id; ``unknown`` for one that has no such field."""
    sources = await pipe_sources({'schema': 2, 'components': list(components)}, 'acme', 'p', lookup)
    return {source['nodeId']: source.get('stores', 'unknown') for source in sources.values()}


def _fed(store: str, *lanes: str) -> Dict[str, Any]:
    """One store as a source reports it."""
    return {'nodeId': store, 'lanes': list(lanes)}


def _ingest(name: str) -> list:
    """A dropper and what turns its files into documents, ending in ``prep_<name>``."""
    return [
        _node(f'drop_{name}', 'dropper'),
        _node(f'parse_{name}', 'parse', ('tags', f'drop_{name}')),
        _node(f'prep_{name}', 'prep', ('text', f'parse_{name}'), ('table', f'parse_{name}')),
    ]


@pytest.mark.asyncio
async def test_a_source_wired_to_a_store_names_it():
    assert await _stores(_node('hook', 'webhook'), _node('files', 'file_store', ('text', 'hook'))) == {
        'hook': [_fed('files', 'text')]
    }


@pytest.mark.asyncio
async def test_a_store_behind_other_nodes_is_named_whatever_the_order_of_the_file():
    components = [*_ingest('a'), _node('embed', 'embedding', ('documents', 'prep_a'))]
    components.append(_node('db', 'vector_db', ('documents', 'embed')))
    assert await _stores(*components) == {'drop_a': [_fed('db', 'documents')]}
    assert await _stores(*reversed(components)) == {'drop_a': [_fed('db', 'documents')]}


@pytest.mark.asyncio
async def test_of_two_like_sources_only_the_wired_one_names_the_store():
    # The second dropper ends in a parser that feeds nothing: a file sent to it completes with no error to show
    assert await _stores(*_ingest('a'), _node('db', 'vector_db', ('documents', 'prep_a')), *_ingest('b')) == {
        'drop_a': [_fed('db', 'documents')],
        'drop_b': [],
    }


@pytest.mark.asyncio
async def test_sources_that_share_a_node_keep_their_lanes_apart():
    # One embedding serves the files and the questions, as pipelines are drawn: what goes in as a question
    # does not come out as a document
    assert await _stores(
        *_ingest('a'),
        _node('chat', 'chat'),
        _node('hook', 'webhook'),
        _node('embed', 'embedding', ('documents', 'prep_a'), ('questions', 'chat'), ('questions', 'hook')),
        _node('db', 'vector_db', ('documents', 'embed'), ('questions', 'embed')),
    ) == {
        'drop_a': [_fed('db', 'documents')],
        'chat': [_fed('db', 'questions')],
        'hook': [_fed('db', 'questions')],
    }


@pytest.mark.asyncio
async def test_a_source_that_enters_a_shared_node_on_both_lanes_names_both():
    assert await _stores(
        _node('hook', 'webhook'),
        _node('prep', 'prep', ('text', 'hook')),
        _node('embed', 'embedding', ('questions', 'hook'), ('documents', 'prep')),
        _node('db', 'vector_db', ('questions', 'embed'), ('documents', 'embed')),
        *_ingest('a'),
        _node('also', 'embedding', ('documents', 'prep_a'), ('documents', 'prep')),
        _node('second', 'vector_db', ('documents', 'also')),
    ) == {
        'hook': [_fed('db', 'documents', 'questions'), _fed('second', 'documents')],
        'drop_a': [_fed('second', 'documents')],
    }


@pytest.mark.asyncio
async def test_the_lanes_of_a_store_come_in_the_order_it_declares_them():
    # Whatever the order of the connections, and not the order of the alphabet
    entry = {'classType': ['store'], 'lanes': {'text': [], 'questions': [], 'image': [], 'documents': []}}

    async def with_table_store(provider: str) -> Optional[Dict[str, Any]]:
        return entry if provider == 'rocketride.table_store' else await lookup(provider)

    components = [
        _node('hook', 'webhook'),
        _node('prep', 'prep', ('text', 'hook')),
        _node('db', 'table_store', ('documents', 'prep'), ('questions', 'hook'), ('text', 'hook')),
    ]
    sources = await pipe_sources({'schema': 2, 'components': components}, 'acme', 'p', with_table_store)
    assert [source['stores'] for source in sources.values()] == [[_fed('db', 'text', 'questions', 'documents')]]


@pytest.mark.asyncio
async def test_a_node_is_taken_at_the_word_of_its_declared_lanes():
    # The prompt node sends its text on as a question, and declares nothing for text. The answer follows the
    # declaration, so the store behind it is not named for text, and is for questions
    assert await _stores(
        *_ingest('a'),
        _node('chat', 'chat'),
        _node('prompt', 'prompt', ('text', 'parse_a'), ('questions', 'chat')),
        _node('db', 'vector_db', ('questions', 'prompt')),
    ) == {'drop_a': [], 'chat': [_fed('db', 'questions')]}


@pytest.mark.asyncio
async def test_what_a_store_answers_goes_on_to_the_next_one():
    # The found documents of a search are data too
    assert await _stores(
        _node('chat', 'chat'),
        _node('db', 'vector_db', ('questions', 'chat')),
        _node('files', 'file_store', ('documents', 'db')),
        _node('hook', 'webhook'),
        _node('prep', 'prep', ('text', 'hook')),
        _node('own', 'vector_db', ('documents', 'prep')),
        _node('after', 'file_store', ('documents', 'own')),
    ) == {'chat': [_fed('db', 'questions'), _fed('files', 'documents')], 'hook': [_fed('own', 'documents')]}


@pytest.mark.asyncio
async def test_a_cycle_ends_and_hides_no_store():
    assert await _stores(
        _node('drop', 'dropper'),
        _node('one', 'parse', ('tags', 'drop'), ('text', 'two')),
        _node('two', 'parse', ('text', 'one')),
        _node('files', 'file_store', ('text', 'two')),
    ) == {'drop': [_fed('files', 'text')]}


@pytest.mark.asyncio
async def test_a_store_that_is_only_called_as_a_tool_is_not_named():
    # A control connection is a call, with arguments of its own: what the source is sent never arrives there
    assert await _stores(
        _node('chat', 'chat'),
        _node('agent', 'llm_agent', ('questions', 'chat')),
        _node('db', 'vector_db', control='agent'),
        _node('tools', 'tools'),
        _node('fed', 'vector_db', ('questions', 'chat'), control='tools'),
    ) == {'chat': [_fed('fed', 'questions')], 'tools': []}


@pytest.mark.asyncio
async def test_a_target_is_no_store():
    # Text Output keeps what it is given and is no store node: the empty list speaks of store nodes only
    assert await _stores(_node('hook', 'webhook'), _node('out', 'text_output', ('text', 'hook'))) == {'hook': []}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'on_the_way',
    [
        pytest.param([_node('gone', 'not_served', ('text', 'hook'))], id='a provider the catalog does not know'),
        pytest.param([_node('mute', 'no_lanes', ('text', 'hook'))], id='a service that declares no lanes'),
        pytest.param([_node('chat2', 'text_output', ('questions', 'hook'))], id='a lane the node does not take'),
        pytest.param([_node('two', 'parse', ('audio', 'hook'))], id='a lane the source does not give'),
        pytest.param([_node('files', 'text_output')], id='two components with one id'),
    ],
)
async def test_what_the_catalog_cannot_follow_is_not_known_never_none_and_never_a_part(on_the_way):
    # The store beside it is named by nothing: a client that is told a part would take it for the whole
    components = [_node('hook', 'webhook'), _node('files', 'file_store', ('text', 'hook')), *on_the_way]
    assert await _stores(*components) == {'hook': 'unknown'}


@pytest.mark.asyncio
async def test_an_unknown_node_leaves_the_other_sources_known():
    assert await _stores(
        _node('hook', 'webhook'),
        _node('gone', 'not_served', ('text', 'hook')),
        _node('chat', 'chat'),
        _node('db', 'vector_db', ('questions', 'chat')),
    ) == {'hook': 'unknown', 'chat': [_fed('db', 'questions')]}


@pytest.mark.asyncio
async def test_a_large_pipeline_with_many_sources_is_answered_at_once():
    # Every source goes through one long chain. One engine walk per source took minutes here
    chain = [_node('n0', 'parse', *[('tags', f's{i}') for i in range(100)])]
    chain += [_node(f'n{i}', 'parse', ('text', f'n{i - 1}')) for i in range(1, 2000)]
    components = [
        *(_node(f's{i}', 'dropper') for i in range(100)),
        *chain,
        _node('db', 'file_store', ('text', 'n1999')),
    ]

    started = time.perf_counter()
    stores = await _stores(*components)

    assert stores == {f's{i}': [_fed('db', 'text')] for i in range(100)}
    assert time.perf_counter() - started < 10


# ==== pipe_permission ==========================================================

#: Nodes as the catalog serves them, each declaring what it can do (or not)
PERMISSION_CATALOG: Dict[str, Dict[str, Any]] = {
    'rocketride.chat': {'permission': 'read'},
    'rocketride.llm_openai': {'permission': 'read'},
    'rocketride.store_qdrant': {'permission': 'write'},
    'rocketride.tool_python': {'permission': 'destructive'},
    'rocketride.undeclared': {'title': 'No permission'},
    'rocketride.refused_value': {'permission': 'admin'},
    'acme.reader': {'permission': 'read'},
}


async def permission_lookup(provider: str) -> Optional[Dict[str, Any]]:
    """The fake catalog as ``services_catalog.lookup_in`` reads it: keyed by full node name."""
    return PERMISSION_CATALOG.get(provider)


def _spec(*providers: str) -> Dict[str, Any]:
    return {'schema': 2, 'components': [{'id': f'n{i}', 'provider': p} for i, p in enumerate(providers)]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'providers, expected',
    [
        (('rocketride.chat', 'rocketride.llm_openai'), 'read'),
        (('rocketride.chat', 'rocketride.store_qdrant', 'rocketride.llm_openai'), 'write'),
        (('rocketride.chat', 'rocketride.store_qdrant', 'rocketride.tool_python'), 'destructive'),
        # A canvas note is saved as a component and runs nothing
        (('rocketride.chat', 'annotation'), 'read'),
    ],
)
async def test_a_pipe_takes_the_most_permissive_of_its_nodes(providers, expected):
    assert await pipe_permission(_spec(*providers), permission_lookup) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'odd_one',
    ['rocketride.undeclared', 'rocketride.refused_value', 'rocketride.no_such_node', 'acme.reader', 'chat', ''],
    ids=['declares-none', 'refused-value', 'unknown-or-not-served', 'user-published', 'bare-name', 'no-provider'],
)
async def test_a_node_that_cannot_vouch_for_itself_makes_the_pipe_destructive(odd_one):
    # A published node's own "read" is its author's word, so it counts as destructive too
    assert await pipe_permission(_spec('rocketride.chat', odd_one), permission_lookup) == 'destructive'


@pytest.mark.asyncio
async def test_a_spec_with_no_components_is_destructive():
    assert await pipe_permission({}, permission_lookup) == 'destructive'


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
