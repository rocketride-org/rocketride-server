# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
No pipeline takes a ``${...}`` placeholder, whatever its name and wherever it sits.

A placeholder would be read from the environment the run happens in. A secret belongs in the node's connection
and any other value is written in the node's setting, so validate names every field that holds one, and the start
door, the pre-launch checks and the arguments checks refuse it, on every engine, in one sentence. A published
version holding one is refused too, and told to publish again; nothing is rewritten.
"""

from __future__ import annotations

import pytest

from ai.modules.task.pipeline import (
    ENGINE_ENV_MACRO_REFUSED,
    ENV_PLACEHOLDER_REFUSED,
    ENV_PLACEHOLDER_REFUSED_VERSION,
    validate_placeholders,
)
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .commands.test_cmd_misc import _reply, _validate_conn
from .test_task_engine_sharing import _pipeline, _server, _start

catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock
deployments = sharing.deployments

#: The sentence for a placeholder in the prompt's first instruction
TONE_IN_PROMPT = ENV_PLACEHOLDER_REFUSED.format(where='prompt_1: config.instructions[0]', name='ROCKETRIDE_TONE')


# =============================================================================
# THE SENTENCE AND THE WALK
# =============================================================================


def test_the_sentence_names_the_field_and_where_the_value_goes():
    assert TONE_IN_PROMPT == (
        'prompt_1: config.instructions[0] holds a ${...} placeholder, which would be read from the environment the '
        'run happens in; no pipeline takes one. Choose a connection for the node for a secret, or write the value in '
        "the node's setting."
    )
    assert ENV_PLACEHOLDER_REFUSED_VERSION.endswith(", or write the value in the node's setting, and publish it again.")


def test_the_refusal_names_the_field_path_and_never_any_of_its_text():
    """A literal ``p${ss}w0rd`` in a setting is refused by its field path; no part of the value is echoed."""
    errors = validate_placeholders(_pipeline(instructions=['p${ss}w0rd']))

    assert [entry['id'] for entry in errors] == ['prompt_1']
    assert 'ss}' not in errors[0]['message'] and '${ss}' not in errors[0]['message']
    assert errors[0]['message'].startswith('prompt_1: config.instructions[0] holds a ${...} placeholder, ')


def test_a_rocketride_placeholder_in_a_config_value_is_refused():
    assert validate_placeholders(_pipeline(instructions=['${ROCKETRIDE_TONE}'])) == [
        {'id': 'prompt_1', 'message': TONE_IN_PROMPT}
    ]


@pytest.mark.parametrize(
    ('mutate', 'where', 'name'),
    [
        # Any name, not only the ROCKETRIDE_ ones
        (lambda p: p['components'][1]['config'].update(model='${HOME}'), 'prompt_1: config.model', 'HOME'),
        # Inside a longer string, at depth
        (
            lambda p: p['components'][1]['config'].update(headers=[{'value': 'Bearer ${ROCKETRIDE_KEY}'}]),
            'prompt_1: config.headers[0].value',
            'ROCKETRIDE_KEY',
        ),
        # A key holding one is named by its position
        (
            lambda p: p['components'][1]['config'].update({'${ROCKETRIDE_K}': 'v'}),
            'prompt_1: config.<key 0>',
            'ROCKETRIDE_K',
        ),
        # Outside the config: the provider, an input, the source and the pipeline's own fields
        (
            lambda p: p['components'][1].update(provider='${ROCKETRIDE_PROVIDER}'),
            'prompt_1: provider',
            'ROCKETRIDE_PROVIDER',
        ),
        (
            lambda p: p['components'][1]['input'].__setitem__(0, {'lane': 'questions', 'from': '${ROCKETRIDE_FROM}'}),
            'prompt_1: input[0].from',
            'ROCKETRIDE_FROM',
        ),
        (lambda p: p.update(source='${ROCKETRIDE_SOURCE}'), 'pipeline: source', 'ROCKETRIDE_SOURCE'),
        (lambda p: p.update(description='made for ${ROCKETRIDE_TEAM}'), 'pipeline: description', 'ROCKETRIDE_TEAM'),
    ],
)
def test_a_placeholder_of_any_name_anywhere_is_refused_once_per_field(mutate, where, name):
    pipeline = _pipeline()
    mutate(pipeline)

    errors = validate_placeholders(pipeline)

    assert [entry['message'] for entry in errors] == [ENV_PLACEHOLDER_REFUSED.format(where=where, name=name)]


def test_two_placeholders_in_one_field_make_one_entry_and_two_fields_make_two():
    errors = validate_placeholders(_pipeline(instructions=['${ROCKETRIDE_A} and ${ROCKETRIDE_B}', '${ROCKETRIDE_C}']))
    assert [entry['message'] for entry in errors] == [
        ENV_PLACEHOLDER_REFUSED.format(where='prompt_1: config.instructions[0]', name='ROCKETRIDE_A'),
        ENV_PLACEHOLDER_REFUSED.format(where='prompt_1: config.instructions[1]', name='ROCKETRIDE_C'),
    ]


def test_an_empty_placeholder_is_refused_as_any_other():
    """``${}`` is a placeholder too, as the node's credential check reads one (``check_credential_resolved``)."""
    assert validate_placeholders(_pipeline(instructions=['${}'])) == [
        {'id': 'prompt_1', 'message': ENV_PLACEHOLDER_REFUSED.format(where='prompt_1: config.instructions[0]', name='')}
    ]


def test_a_long_run_of_unclosed_openings_is_read_in_linear_time():
    """A field or an argument of ``${`` openings with no ``}`` holds no placeholder, and is read at once."""
    import time

    from ai.modules.task.task_engine import pipeline_args_macro_refusal

    text = '${' * 50000
    start = time.perf_counter()
    assert validate_placeholders(_pipeline(instructions=[text])) == []
    assert pipeline_args_macro_refusal(['--trace=' + text]) is None
    assert time.perf_counter() - start < 1.0


def test_a_published_version_is_told_to_publish_again():
    errors = validate_placeholders(_pipeline(instructions=['${ROCKETRIDE_TONE}']), version=True)
    assert errors[0]['message'].endswith(', and publish it again.')


def test_the_env_macro_sentence_no_longer_names_a_placeholder():
    sentence = ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.model')
    assert '${' not in sentence and 'ROCKETRIDE_' not in sentence
    assert sentence.endswith('Put the value in the node’s settings or its connection.')


# =============================================================================
# VALIDATE
# =============================================================================


@pytest.mark.asyncio
async def test_validate_names_every_field_holding_a_placeholder(monkeypatch):
    import copy

    from ai.modules.task.commands import cmd_misc

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))
    conn = _validate_conn(monkeypatch)

    reply = await _reply(conn, _pipeline(instructions=['${ROCKETRIDE_TONE}']))

    assert {'id': 'prompt_1', 'message': TONE_IN_PROMPT} in reply['errors']


# =============================================================================
# START, PRE-LAUNCH AND THE ARGUMENTS
# =============================================================================


@pytest.fixture
def starts(engines, monkeypatch):
    """The engines fixture's engines, each start recorded; returns the start log."""
    from ai.modules.task.task_engine import TaskEngine

    started: list = []
    start = TaskEngine.start_task

    async def recorded(self):
        started.append(self)
        await start(self)

    monkeypatch.setattr(TaskEngine, 'start_task', recorded)
    return started


@pytest.mark.asyncio
async def test_start_refuses_a_pipeline_holding_a_placeholder_in_the_sentence(catalog, engines, starts):
    ts = _server()
    with pytest.raises(TaskError) as err:
        await _start(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']))
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'pipeline'
    assert str(err.value) == f'placeholders: {TONE_IN_PROMPT}'
    assert starts == [] and engines == []


@pytest.mark.asyncio
async def test_a_published_versions_start_is_refused_and_told_to_publish_again(catalog, engines, starts):
    from .test_restart_in_place import _team_run

    ts = _server()
    with pytest.raises(TaskError) as err:
        await _team_run(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']))
    assert str(err.value).startswith('placeholders: prompt_1: config.instructions[0] holds a ${...} placeholder')
    assert str(err.value).endswith(', and publish it again.')
    assert starts == [] and engines == []


@pytest.mark.asyncio
async def test_a_dormant_control_admitted_before_the_rule_is_refused_before_its_engine_starts_again(
    catalog, engines, clock
):
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=3600)
    stopped = control.task
    await sharing._idle_out(ts, clock)
    assert control.dormant

    # Its spec as it was admitted under the old rule
    control.pipeline['components'][1]['config']['instructions'] = ['${ROCKETRIDE_TONE}']

    with pytest.raises(
        ValueError, match=r'^placeholders: prompt_1: config\.instructions\[0\] holds a \$\{\.\.\.\} placeholder'
    ):
        await ts.ensure_engine(control)
    assert control.dormant and control.task is stopped


@pytest.mark.parametrize('saas', [True, False])
def test_every_engine_refuses_a_spec_holding_a_placeholder_before_launch(monkeypatch, saas):
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: {'path': f'nodes.{provider}'})
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *args, **kwargs: None)

    assert engine.hosted_refusal(_pipeline(instructions=['${ROCKETRIDE_TONE}']), environ={}) == TONE_IN_PROMPT


@pytest.mark.parametrize('saas', [True, False])
@pytest.mark.parametrize('arg', ['--trace=${ROCKETRIDE_LEVEL}', '${ROCKETRIDE_TASK}', '--trace=${}'])
def test_every_engine_refuses_a_pipeline_argument_holding_a_placeholder(arg, saas):
    from ai.modules.task.task_engine import hosted_pipeline_args_refusal, pipeline_args_macro_refusal

    check = hosted_pipeline_args_refusal if saas else pipeline_args_macro_refusal
    refusal = check(['--trace=debugOut', arg])

    assert refusal is not None and 'which would be read from the environment the run happens in' in refusal
    assert 'no pipeline takes one. Remove it from the arguments.' in refusal
    # The argument is named, never its text
    assert 'ROCKETRIDE_' not in refusal and '${}' not in refusal
