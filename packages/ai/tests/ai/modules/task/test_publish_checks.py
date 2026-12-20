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
from ai.modules.task.component_checks import publish_problem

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
