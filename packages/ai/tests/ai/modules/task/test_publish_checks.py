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

"""What every start refuses in a pipeline's ``roots``, ``source`` and depth, refused at validate and at publish."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import json5
import pytest
from rocketlib import IJson

from ai.account.file_store import MAX_CHECKED_ROOTS, declared_roots, roots_problem
from ai.modules.pipe.pipe_validate import pipe_Validate
from ai.modules.task import component_checks
from ai.modules.task.address import Address
from ai.modules.task.commands.cmd_misc import MiscCommands
from ai.modules.task.component_checks import (
    MAX_BIND_DEPTH,
    SOURCE_NOT_TEXT,
    _loads_as_source,
    chain_depth_problems,
    publish_problem,
)
from ai.modules.task.task_server import TaskServer

from .commands.test_cmd_misc import _make_conn

HOOK = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
ANSWER = {
    'id': 'response_text_1',
    'provider': 'rocketride.response_text',
    'config': {'laneName': 'text'},
    'input': [{'lane': 'text', 'from': 'webhook_1'}],
}


def _pipe(**root):
    """A pipeline a start runs, with ``root`` over it."""
    return {'schema': 2, 'project_id': 'p1', 'source': 'webhook_1', 'components': [HOOK, ANSWER], **root}


async def _validated(pipeline, source=None):
    """The errors the socket's validate and the HTTP function's answer, which must be the same; and the reply."""
    conn = _make_conn(account_info=SimpleNamespace(userId='user-1', devTeam='', organization=None))
    arguments = {'pipeline': pipeline, **({'source': source} if source is not None else {})}
    reply = (await MiscCommands.on_rrext_validate(conn, {'arguments': arguments}))['body']
    answer = json.loads((await pipe_Validate(MagicMock(), pipeline, source)).body)
    assert answer['status'] == 'OK', answer
    errors = [(entry.get('id'), entry['message']) for entry in reply.get('errors') or []]
    over_http = [(entry.get('id'), entry['message']) for entry in answer['data'].get('errors') or []]
    assert sorted(errors, key=str) == sorted(over_http, key=str)
    return errors, reply


# ==== roots ================================================================

BAD_ROOTS = [
    0,
    5,
    True,
    False,
    '',
    '@org/kb',
    {},
    {'a': 1},
    [''],
    [5],
    [None],
    ['kb'],
    ['@me/kb'],
    ['@public/kb'],
    ['=team/'],
    ['@/kb'],
    ['@org/../x'],
    ['@org/.logs'],
    ['@org/.Deployments/x'],
    ['@org/kb.'],
    ['@org/CONTEN~1'],
    ['@org/kb', ''],
]
GOOD_ROOTS = [None, [], ['@org/kb'], ['@Development/kb'], ['=team/team-9/kb'], ['@NoSuchTeam/kb', '@org/docs']]


def _as_a_start_says(roots):
    """What the start of a person who reaches every tree answers of ``roots``, or None."""
    teams = [{'id': t, 'name': n, 'permissions': ['task.data']} for t, n in (('team-9', 'x'), ('d', 'Development'))]
    info = SimpleNamespace(
        userId='u-1',
        devTeam='d',
        endpoints=None,
        organization={'id': 'org-1', 'permissions': ['org.admin', 'org.owner'], 'teams': teams},
    )
    try:
        declared_roots(roots, owner_kind='user', owner_id='u-1', org_id='org-1', account_info=info)
    except (ValueError, PermissionError) as error:
        return str(error)
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize('roots', BAD_ROOTS, ids=repr)
async def test_roots_every_start_refuses_are_refused_at_publish_and_validate_in_the_starts_words(roots):
    said = _as_a_start_says(roots)
    assert said, 'a start takes it'
    assert publish_problem(_pipe(roots=roots)) == said
    assert (None, said) in (await _validated(_pipe(roots=roots)))[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('roots', GOOD_ROOTS, ids=repr)
async def test_roots_a_start_may_take_pass_whoever_publishes(roots):
    """Whether the person reaches them is the start's question: the team named here is nobody's."""
    assert roots_problem(roots) is None
    assert publish_problem(_pipe(roots=roots)) is None
    assert (await _validated(_pipe(roots=roots)))[0] == []


def test_the_checks_read_a_bounded_number_of_roots_and_the_start_every_one():
    """They run on the server's request loop, so a very long list must not hold it."""
    roots = ['@org/kb'] * MAX_CHECKED_ROOTS

    assert roots_problem([*roots[1:], '@me/kb']) == _as_a_start_says([*roots[1:], '@me/kb'])
    assert roots_problem([*roots, '@me/kb']) is None
    assert publish_problem(_pipe(roots=[*roots, '@me/kb'])) is None, 'the deploy docs say add reads the first 1,000'
    assert 'names no team or org tree' in _as_a_start_says([*roots, '@me/kb'])


@pytest.mark.asyncio
async def test_roots_are_judged_in_a_pipeline_that_has_no_components_too():
    errors, _reply = await _validated({'schema': 2, 'project_id': 'p1', 'roots': 5})
    assert (None, _as_a_start_says(5)) in errors


def test_a_pipeline_with_no_roots_passes():
    assert publish_problem(_pipe()) is None


# ==== the source ===========================================================


def _not_a_source(component_id, provider):
    return (
        f'"{component_id}" is not a source: its node {provider} cannot start a pipeline. '
        'Name a source component as the source'
    )


@pytest.mark.asyncio
async def test_a_source_whose_node_is_none_is_refused_at_publish_and_validate():
    said = _not_a_source('response_text_1', 'rocketride.response_text')

    assert publish_problem(_pipe(source='response_text_1')) == said
    assert (await _validated(_pipe(source='response_text_1')))[0] == [('response_text_1', said)]


@pytest.mark.asyncio
async def test_validate_judges_only_the_source_the_request_names():
    said = _not_a_source('response_text_1', 'rocketride.response_text')

    # A source the request names hides a stored one publish refuses: the CLI page and the CHANGELOG say so
    assert (await _validated(_pipe(source='response_text_1'), source='webhook_1'))[0] == []
    assert publish_problem(_pipe(source='response_text_1')) == said
    assert (await _validated(_pipe(source=['x']), source='webhook_1'))[0] == []
    assert publish_problem(_pipe(source=['x'])) == SOURCE_NOT_TEXT
    assert (await _validated(_pipe(), source='response_text_1'))[0] == [('response_text_1', said)]


@pytest.mark.asyncio
async def test_the_source_a_pipeline_marks_is_judged_as_the_one_it_names():
    """With no ``source``, a start enters at the component whose mode is Source, whatever its node is."""
    marked = {**ANSWER, 'config': {'laneName': 'text', 'mode': 'Source'}}
    pipeline = _pipe(source=None, components=[{**HOOK, 'config': {}}, marked])
    said = _not_a_source('response_text_1', 'rocketride.response_text')

    # Publish names its ``mode`` first, which a response node does not take
    assert component_checks._default_source(pipeline) == 'response_text_1'
    assert ('response_text_1', said) in (await _validated(pipeline))[0]


def test_the_pipeline_tool_as_the_source_is_refused():
    tool = {'id': 'tool_1', 'provider': 'rocketride.tool_pipe', 'config': {}}

    assert publish_problem(_pipe(source='tool_1', components=[HOOK, ANSWER, tool])) == _not_a_source(
        'tool_1', 'rocketride.tool_pipe'
    )


#: Every node of the repository a run can start from, by its definition (two are fixtures of the server's own tests)
SOURCES = {
    'rocketride.aws',
    'rocketride.azure',
    'rocketride.chat',
    'rocketride.discord',
    'rocketride.dropper',
    'rocketride.filestore_source',
    'rocketride.filesys',
    'rocketride.local_text_output',
    'rocketride.ms_sharepointcpp',
    'rocketride.objstore',
    'rocketride.scraper_beautifulsoup_source',
    'rocketride.telegram',
    'rocketride.test_doors_listen',
    'rocketride.test_doors_scan',
    'rocketride.tools',
    'rocketride.webhook',
}


def test_every_source_of_the_repository_is_read_as_one_and_no_other_node_is():
    """
    Read from the definition files themselves, so the nodes this platform's engine leaves out are tested too, and
    written out by name, so that a new node or a changed definition is looked at.

    Azure and SharePoint carry no class at all. The Pipeline Tool declares a sourceKind and is no source a run starts
    from: it is a filter, with no endpoint to load.
    """
    definitions, read = {}, 0
    for path in (Path(__file__).parents[6] / 'nodes/src/nodes').glob('*/services*.json'):
        text = path.read_text(encoding='utf-8-sig')
        read += 1
        # Parsing one takes a tenth of a second, and one that holds none of these can be no source
        if not re.search(r'["\'](source|_source|sourceKind|endpoint)["\']', text):
            continue
        definition = json5.loads(text)
        # The common files define shared fields, no node
        if 'protocol' in definition:
            definitions[definition['protocol'].split('://')[0]] = definition

    found = {name for name, definition in definitions.items() if _loads_as_source(definition)}

    assert read > 150 and 'rocketride.tool_pipe' in definitions
    assert found == SOURCES, found ^ SOURCES


@pytest.mark.parametrize(
    ('definition', 'expected'),
    [
        ({'classType': ['source']}, True),
        ({'classType': 'source'}, True),
        ({'classType': [], 'register': 'endpoint'}, True),
        ({'classType': [], 'sourceKind': 'request'}, True),
        ({'lanes': {'_source': ['text']}}, True),
        ({'register': 'filter', 'sourceKind': 'request', 'lanes': {'_source': ['text']}}, False),
        ({'register': 'filter', 'classType': ['text']}, False),
        ({'classType': ['tool'], 'sourceKind': 'nothing known'}, False),
        ({'lanes': {'text': ['text']}}, False),
        ({'lanes': ['_source'], 'classType': 7}, False),
        ({}, False),
    ],
)
def test_what_makes_a_definition_a_source(definition, expected):
    assert _loads_as_source(definition) is expected


def test_a_node_this_server_does_not_know_is_not_judged():
    components = [{'id': 'a', 'provider': 'acme.unknown', 'config': {}}, 'no component', {'id': 'b'}]

    assert component_checks.not_a_source_sentence('a', components) is None
    assert component_checks.not_a_source_sentence('absent', components) is None
    assert component_checks.not_a_source_sentence(None, components) is None
    assert component_checks.not_a_source_sentence('a', None) is None
    # No source, and a component with no id, are not the same component
    assert component_checks.not_a_source_sentence(None, [{'provider': 'rocketride.prompt'}]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('component_id', [['webhook_1'], {'a': 1}, 5, None, ''], ids=repr)
async def test_a_marked_source_whose_id_is_no_text_is_named_and_stops_no_other_check(component_id):
    marked = {**HOOK, 'id': component_id}
    errors, reply = await _validated({**_pipe(components=[marked, ANSWER], roots=5), 'source': None})

    assert any("'id' must be a non-empty string" in message for _id, message in errors), errors
    assert (None, _as_a_start_says(5)) in errors
    # A component is marked, so nothing says that none is
    assert not [w for w in reply.get('warnings') or [] if 'no source component' in w['message']]


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [True, 5, 0.5, ['webhook_1'], [[]], {'id': 'webhook_1'}], ids=repr)
async def test_a_source_that_is_no_text_is_refused_in_the_engines_words(source):
    assert publish_problem(_pipe(source=source)) == SOURCE_NOT_TEXT
    assert (await _validated(_pipe(source=source)))[0] == [(None, SOURCE_NOT_TEXT)]
    # The one a request names is judged by the same rule, and neither is also told as a source that is missing
    errors, reply = await _validated(_pipe(), source=source)
    assert errors == [(None, SOURCE_NOT_TEXT)]
    assert not [w for w in reply.get('warnings') or [] if 'source' in w['message']]


@pytest.mark.asyncio
async def test_a_source_of_0_is_a_number_in_the_pipeline_and_not_given_in_a_request():
    assert publish_problem(_pipe(source=0)) == SOURCE_NOT_TEXT
    assert (await _validated(_pipe(source=0)))[0] == [(None, SOURCE_NOT_TEXT)]
    assert (await _validated(_pipe(), source=0))[0] == []


@pytest.mark.asyncio
async def test_a_source_that_is_no_text_is_named_beside_several_marked_ones():
    """The marked ones are not asked then: two of them would raise instead."""
    second = {**HOOK, 'id': 'webhook_2'}
    errors, _reply = await _validated(_pipe(components=[HOOK, second, ANSWER], source=['webhook_1']))
    assert (None, SOURCE_NOT_TEXT) in errors


@pytest.mark.asyncio
async def test_a_source_that_is_no_text_is_not_also_told_as_missing():
    errors, reply = await _validated(_pipe(components=[{**HOOK, 'config': {}}, ANSWER], source=['webhook_1']))
    assert (None, SOURCE_NOT_TEXT) in errors
    assert not [w for w in reply.get('warnings') or [] if 'no source component' in w['message']]


def test_the_sentence_for_a_source_that_is_no_text_is_the_engines_own():
    """A change of the engine's wording turns this red rather than leaving publish's sentence stale."""
    from rocketlib import validatePipeline

    data = IJson.toDict(validatePipeline({'pipeline': {**_pipe(source=5), 'version': 1}}, []))
    assert SOURCE_NOT_TEXT in [str(entry.get('message')) for entry in data.get('errors') or []]


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [None, '', False, [], {}], ids=repr)
async def test_an_empty_source_means_not_given(source):
    """The pipeline's marked source is then the one a run starts from, as a start reads it."""
    assert component_checks._default_source(_pipe(source=source)) == 'webhook_1'
    assert TaskServer._artifact_source(_pipe(source=source), Address('acme', 'p1', None)) == ('webhook_1', True)
    assert publish_problem(_pipe(source=source)) is None
    assert (await _validated(_pipe(source=source)))[0] == []
    assert (await _validated(_pipe(), source=source))[0] == []


def test_a_node_outside_the_class_source_is_an_entry_only_when_named():
    """A run can start from it, but an address that names an unmarked one finds a source by its class alone."""
    pipeline = _pipe(
        components=[{'id': 'out_1', 'provider': 'rocketride.local_text_output', 'config': {}}], source=None
    )

    assert component_checks.start_sources(pipeline) == []
    assert component_checks.start_sources({**pipeline, 'source': 'out_1'}) == ['out_1']


def test_a_source_naming_no_component_keeps_its_sentence():
    assert publish_problem(_pipe(source='nope')) == "'pipeline.source' references unknown component id: nope"


# ==== a component with no config ===========================================


@pytest.mark.asyncio
@pytest.mark.parametrize('config', [{}, {'config': None}], ids=['absent', 'null'])
async def test_validate_reads_a_component_with_no_config_as_a_start_does(config):
    """No error for it, and the reply carries the component as the caller wrote it."""
    bare = {'id': 'webhook_1', 'provider': 'rocketride.webhook', **config}
    pipeline = _pipe(components=[bare, ANSWER])
    sent = json.loads(json.dumps(pipeline))

    errors, reply = await _validated(pipeline)

    assert errors == [] and publish_problem(pipeline) is None
    assert reply['pipeline']['components'] == sent['components'] and pipeline == sent


@pytest.mark.asyncio
@pytest.mark.parametrize('config', [{}, {'config': None}], ids=['absent', 'null'])
async def test_validate_of_one_component_with_no_config_reads_it_as_a_start_does(config):
    bare = {'id': 'webhook_1', 'provider': 'rocketride.webhook', **config}

    errors, reply = await _validated({'version': 1, 'component': bare})

    assert errors == [] and reply['component'] == bare


@pytest.mark.asyncio
async def test_a_config_of_another_type_is_still_refused():
    for config in ('text', ['a'], 5):
        component = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': config}
        errors, _reply = await _validated({'version': 1, 'component': component})
        # In the engine's words, which an empty config in its place would lose
        assert (None, "Component webhook_1 missing 'config' object") in errors, (config, errors)


@pytest.mark.asyncio
async def test_a_mistake_in_the_wiring_is_named_beside_a_component_with_no_config():
    """The engine's refusal of a missing config used to hide it."""
    bare = {'id': 'webhook_1', 'provider': 'rocketride.webhook'}
    answer = {**ANSWER, 'input': [{'lane': 'text', 'from': 'gone'}]}

    errors, _reply = await _validated(_pipe(components=[bare, answer]))

    assert any('gone' in message for _id, message in errors), errors


# ==== the depth ============================================================


def _chain(length, last='rocketride.response_text', provider='rocketride.anomaly_detector', source='webhook_1'):
    """``length`` components in a row: a webhook, passing nodes, and ``last``."""
    components = [{**HOOK, 'id': source}]
    for index in range(1, length):
        node = last if index == length - 1 else provider
        config = {'laneName': 'text'} if node == 'rocketride.response_text' else {}
        upstream = [{'lane': 'text', 'from': components[-1]['id']}]
        components.append({'id': f'n{index}', 'provider': node, 'config': config, 'input': upstream})
    return components


@pytest.mark.asyncio
async def test_a_response_node_64_lanes_below_the_source_is_refused_and_63_pass():
    """The engine calls it at level 64 and it makes one call more, which the engine refuses."""
    assert publish_problem(_pipe(components=_chain(MAX_BIND_DEPTH))) is None
    assert (await _validated(_pipe(components=_chain(MAX_BIND_DEPTH))))[0] == []

    too_deep = _pipe(components=_chain(MAX_BIND_DEPTH + 1))
    problem = publish_problem(too_deep)
    assert problem.startswith(
        f'n{MAX_BIND_DEPTH}: the data of source webhook_1 reaches it through 64 nested lane calls'
    )
    assert 'a response node makes one more' in problem
    assert (await _validated(too_deep))[0] == [(f'n{MAX_BIND_DEPTH}', problem)]


def test_another_last_node_keeps_the_limit_of_64_lanes():
    """It may pass nothing on, and so run."""
    at_limit = _pipe(components=_chain(MAX_BIND_DEPTH + 1, last='rocketride.anomaly_detector'))
    past = _pipe(components=_chain(MAX_BIND_DEPTH + 2, last='rocketride.anomaly_detector'))

    assert publish_problem(at_limit) is None
    assert 'more than 64 nested lane calls' in publish_problem(past)


def test_a_component_on_a_response_nodes_far_side_is_named_once():
    """A response node 65 lanes down is past the limit itself: one entry, in the words of any other component."""
    problems = chain_depth_problems({'components': _chain(MAX_BIND_DEPTH + 2)}, ['webhook_1'])

    assert [entry['id'] for entry in problems] == [f'n{MAX_BIND_DEPTH + 1}']
    assert 'more than 64 nested lane calls' in problems[0]['message']


@pytest.mark.asyncio
async def test_publish_measures_below_any_source_and_validate_below_the_one_it_judges():
    deep = _chain(MAX_BIND_DEPTH + 1, source='hook_2')
    pipeline = _pipe(components=[HOOK, ANSWER, *deep])

    assert 'the data of source hook_2' in publish_problem(pipeline)
    assert (await _validated(pipeline))[0] == []
    errors, _reply = await _validated(pipeline, source='hook_2')
    assert [component_id for component_id, _message in errors] == [f'n{MAX_BIND_DEPTH}']


def test_a_response_node_is_known_by_its_module():
    """Every node whose module is the response node's makes the one call more, the plain one included."""
    for provider in ('rocketride.response', 'rocketride.response_text', 'rocketride.response_json'):
        chain = {'components': _chain(MAX_BIND_DEPTH + 1, last=provider)}
        assert [entry['id'] for entry in chain_depth_problems(chain, ['webhook_1'])] == [f'n{MAX_BIND_DEPTH}']


@pytest.mark.asyncio
async def test_with_no_source_named_or_marked_every_source_is_measured():
    """An address can still name one, so a chain too deep below it is refused at every door."""
    hook, *rest = _chain(MAX_BIND_DEPTH + 1)

    errors, _reply = await _validated({**_pipe(components=[{**hook, 'config': {}}, *rest]), 'source': None})
    assert [entry for entry in errors if 'nested lane calls' in entry[1]], errors


def test_a_pipeline_with_several_marked_sources_and_none_named_is_published():
    """An address names the one to start; its plain name asks for one."""
    assert publish_problem({**_pipe(components=[HOOK, {**HOOK, 'id': 'webhook_2'}, ANSWER]), 'source': None}) is None
