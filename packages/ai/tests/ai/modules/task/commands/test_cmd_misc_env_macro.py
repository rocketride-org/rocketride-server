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

"""Validate reports the engine's ``$ENV[...]`` macro where a reference RESOLVES to one, on every engine.

Every start checks the pipeline with its ``${ROCKETRIDE_*}`` references resolved, so a reference whose
value holds the macro refuses the run. Validate says so first, naming the field or the key as the author
wrote it, never the resolved text; a reference that resolves to ordinary text passes.
"""

from __future__ import annotations

import copy

import pytest

from ai.modules.task import task_engine
from ai.modules.task.commands import cmd_misc
from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED

from .test_cmd_misc import _reply, _validate_conn

#: The reference the pipeline uses, and a value of it that holds the engine's macro.
TONE = '${ROCKETRIDE_TONE}'
MACRO = '$ENV[ROCKETRIDE_OPENAI_KEY]'


def _prompt(config):
    """A pipeline of one prompt component holding ``config``."""
    return {'schema': 2, 'components': [{'id': 'prompt_1', 'provider': 'prompt', 'config': config}]}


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
        # A value that is the reference, and one that holds it in other text
        ({'instructions': TONE}, 'config.instructions'),
        ({'note': f'tone: {TONE}'}, 'config.note'),
        # Inside an array, at depth
        ({'headers': [{'name': 'Authorization', 'value': TONE}]}, 'config.headers[0].value'),
        # A key, named by its position, never its text
        ({'label': 'x', TONE: 'y'}, 'config.<key 1>'),
    ],
)
async def test_a_reference_that_resolves_to_the_macro_is_named_as_submitted(monkeypatch, hosted, config, path):
    """Reported on the submitted field, never quoting the resolved value."""
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_TONE': MACRO})

    full = await _reply(conn, _prompt(config))
    single = await _reply(conn, {'version': 1, 'component': _prompt(config)['components'][0]})

    expected = [{'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where=f'prompt_1: {path}')}]
    assert _macro_errors(full) == expected and _macro_errors(single) == expected
    assert 'ROCKETRIDE_OPENAI_KEY' not in str(full.get('errors')) + str(single.get('errors'))


@pytest.mark.asyncio
async def test_a_reference_that_resolves_to_ordinary_text_passes(monkeypatch, hosted):
    """A value with no macro in it is not refused."""
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_TONE': 'friendly'})

    reply = await _reply(conn, _prompt({'instructions': TONE, TONE: 'y'}))

    assert _macro_errors(reply) == []


@pytest.mark.asyncio
async def test_a_macro_written_in_the_pipeline_is_reported_once(monkeypatch, hosted):
    """The submitted pass names it; the resolved pass adds nothing for the same place."""
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_TONE': 'friendly'})

    reply = await _reply(conn, _prompt({'instructions': MACRO, 'note': TONE}))

    assert _macro_errors(reply) == [
        {'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.instructions')}
    ]


@pytest.mark.asyncio
async def test_a_self_hosted_validate_reports_the_macro_as_a_hosted_one_does(monkeypatch):
    """A self-hosted engine refuses the macro at every start too, so its validate reports it, written or resolved."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_TONE': MACRO})

    reply = await _reply(conn, _prompt({'instructions': TONE, 'note': MACRO}))

    assert _macro_errors(reply) == [
        {'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.note')},
        {'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.instructions')},
    ]
    assert 'ROCKETRIDE_OPENAI_KEY' not in str(reply.get('errors'))
