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
A ``${...}`` in a pipeline is text: nothing fills it, and nothing refuses it.

The server substitutes nothing and takes no environment, and the engine expands only its own ``$ENV[...]``
macro (refused everywhere, its cases in test_engine_env_macro.py). So a pipeline holding ``${ROCKETRIDE_X}`` or
``${HOME}`` validates and starts, and the node receives the text exactly as written.
"""

from __future__ import annotations

import pytest

from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .commands.test_cmd_misc import _reply, _validate_conn
from .test_task_engine_sharing import _pipeline, _server, _start

catalog = sharing.catalog
engines = sharing.engines

#: Prompt text holding a ${...}: one in the clients' namespace, one a shell would fill from its own environment
TEXTS = ['Answer in a ${ROCKETRIDE_X} tone.', 'The files are under ${HOME}/docs.']


@pytest.mark.asyncio
@pytest.mark.parametrize('text', TEXTS)
async def test_a_pipeline_holding_dollar_brace_text_starts_and_the_node_receives_it_as_written(
    catalog, engines, monkeypatch, text
):
    from ai.modules.task.task_engine import TaskEngine

    started: list = []
    start = TaskEngine.start_task

    async def recorded(self):
        started.append(self)
        await start(self)

    monkeypatch.setattr(TaskEngine, 'start_task', recorded)

    ts = _server()
    try:
        control = await _start(ts, _pipeline(instructions=[text]))
    except TaskError as refused:
        pytest.fail(f'the start was refused: {refused}')

    assert started, 'no engine started'
    # The node's open carries the text unchanged, and so does the spec the control keeps
    assert {'instructions': [text]} in control.caller_config()
    assert control.pipeline['components'][1]['config']['instructions'] == [text]


@pytest.mark.asyncio
@pytest.mark.parametrize('text', TEXTS)
async def test_validate_names_no_field_for_dollar_brace_text(monkeypatch, text):
    import copy

    from ai.modules.task.commands import cmd_misc

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))
    conn = _validate_conn(monkeypatch)

    reply = await _reply(conn, _pipeline(instructions=[text]))

    assert [entry for entry in reply.get('errors') or [] if 'instructions' in entry.get('message', '')] == []


@pytest.mark.parametrize('saas', [True, False])
@pytest.mark.parametrize('text', TEXTS)
def test_no_engine_refuses_dollar_brace_text_before_launch(monkeypatch, saas, text):
    import rocketlib

    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', lambda provider: {'path': f'nodes.{provider}'})
    monkeypatch.setattr(engine, 'saas_pipeline_violation', lambda *args, **kwargs: None)

    assert engine.hosted_refusal(_pipeline(instructions=[text]), environ={}) is None


@pytest.mark.parametrize('arg', ['${ROCKETRIDE_TASK}', '--name=${HOME}'])
def test_a_pipeline_argument_holding_dollar_brace_text_is_not_refused(arg):
    from ai.modules.task.task_engine import pipeline_args_macro_refusal

    assert pipeline_args_macro_refusal(['--trace=debugOut', arg]) is None


def test_the_engines_env_macro_is_still_refused_in_the_same_pipeline():
    from ai.modules.task.pipeline import engine_env_macro_errors

    pipeline = _pipeline(instructions=['${HOME}', '$ENV[HOME]'])

    assert engine_env_macro_errors(pipeline) == [
        {'id': 'prompt_1', 'message': ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.instructions[1]')}
    ]
