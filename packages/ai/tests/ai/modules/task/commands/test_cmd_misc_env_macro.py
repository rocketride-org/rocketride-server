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

"""Validate reports the engine's ``$ENV[...]`` macro written in a pipeline, on every engine.

Every start refuses a pipeline holding the macro, so validate says so first, once per field, naming the field
or the key where the author wrote it, never its text.
"""

from __future__ import annotations

import copy

import pytest

from ai.modules.task import task_engine
from ai.modules.task.commands import cmd_misc
from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED

from .test_cmd_misc import _reply, _validate_conn

#: A value that holds the engine's macro.
MACRO = '$ENV[ROCKETRIDE_OPENAI_KEY]'


def _prompt(config):
    """A pipeline of one prompt component holding ``config``."""
    return {'schema': 2, 'components': [{'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': config}]}


def _macro_errors(reply):
    """The reply's errors that are the macro refusal."""
    return [entry for entry in reply.get('errors') or [] if 'holds $ENV[' in entry['message']]


@pytest.fixture
def hosted(monkeypatch):
    """The engine reads as hosted; the validator echoes what it is given."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'config, path',
    [
        # A value that is the macro, and one that holds it in other text
        ({'instructions': MACRO}, 'config.instructions'),
        ({'note': f'key: {MACRO}'}, 'config.note'),
        # Inside an array, at depth
        ({'headers': [{'name': 'Authorization', 'value': MACRO}]}, 'config.headers[0].value'),
        # A key, named by its position, never its text
        ({'label': 'x', MACRO: 'y'}, 'config.<key 1>'),
    ],
)
async def test_a_macro_written_in_the_pipeline_is_reported_once_where_it_was_written(monkeypatch, hosted, config, path):
    """One entry on the field, in both payload forms, never quoting the macro's text."""
    conn = _validate_conn(monkeypatch)

    full = await _reply(conn, _prompt(config))
    single = await _reply(conn, {'version': 1, 'component': _prompt(config)['components'][0]})

    expected = [{'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where=f'prompt_1: {path}')}]
    assert _macro_errors(full) == expected and _macro_errors(single) == expected
    assert 'ROCKETRIDE_OPENAI_KEY' not in str(full.get('errors')) + str(single.get('errors'))


@pytest.mark.asyncio
async def test_the_macro_sentence_suggests_no_placeholder(monkeypatch, hosted):
    """The refusal says where the value goes (the node's settings or its connection), and names no ${...}."""
    conn = _validate_conn(monkeypatch)

    reply = await _reply(conn, _prompt({'instructions': MACRO}))

    [entry] = _macro_errors(reply)
    assert '${' not in entry['message'] and 'ROCKETRIDE_' not in entry['message']
    assert entry['message'].endswith('Put the value in the node’s settings or its connection.')


@pytest.mark.asyncio
async def test_a_self_hosted_validate_reports_the_macro_as_a_hosted_one_does(monkeypatch):
    """A self-hosted engine refuses the macro at every start too, so its validate reports it."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))
    conn = _validate_conn(monkeypatch)

    reply = await _reply(conn, _prompt({'instructions': 'Be brief.', 'note': MACRO}))

    assert _macro_errors(reply) == [
        {'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.note')},
    ]
    assert 'ROCKETRIDE_OPENAI_KEY' not in str(reply.get('errors'))
