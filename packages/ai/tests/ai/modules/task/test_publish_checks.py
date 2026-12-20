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
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.modules.pipe.pipe_validate import pipe_Validate
from ai.modules.task.commands.cmd_misc import MiscCommands
from ai.modules.task.component_checks import MAX_BIND_DEPTH, chain_depth_problems, publish_problem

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
