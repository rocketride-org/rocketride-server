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

"""What a hosted engine refuses before a control holds an engine, on a restart and on a dormant control's wake.

A restart is checked in full before it touches the control (``TaskServer._build_spec``): on a hosted engine
that includes the pipeline's own arguments, by the policy its launch applies, so a restart carrying an
argument the launch would refuse never lets go of the engine the control runs on. A dormant control that
rejoins an engine is asked again about the settings it keeps decoded, which the check on its encoded spec
cannot see (R468 (b)).
"""

from __future__ import annotations

import pytest

from ai.modules.task import task_engine as task_engine_module
from ai.modules.task import task_server as task_server_module
from ai.modules.task.pipeline import ENGINE_ENV_MACRO_REFUSED
from ai.modules.task.task_engine import (
    HOSTED_ENGINE_SET_OPTION_REFUSED,
    HOSTED_PIPELINE_NON_OPTION_REFUSED,
    HOSTED_PIPELINE_OPTION_REFUSED,
)

from . import test_task_engine_sharing as sharing
from .test_restart_in_place import _restart, _snapshot
from .test_task_engine_sharing import _pipeline, _server, _start

# The runtime-model fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock
serving = sharing.serving


# =============================================================================
# A RESTART'S ARGUMENTS
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'args, refusal',
    [
        (['--stream'], HOSTED_PIPELINE_OPTION_REFUSED.format(option='--stream')),
        (['--data_host=10.0.0.9'], HOSTED_ENGINE_SET_OPTION_REFUSED.format(option='--data_host')),
        (['other.json'], HOSTED_PIPELINE_NON_OPTION_REFUSED),
    ],
)
async def test_a_hosted_restart_with_arguments_its_launch_would_refuse_touches_nothing(
    catalog, engines, monkeypatch, args, refusal
):
    """Refused in the launch's own words before the spec goes on the control: the engine and its hold stay."""
    # A live control, and the engine is hosted from here on
    ts = _server()
    control = await _start(ts, _pipeline())
    before = _snapshot(control)
    monkeypatch.setattr(task_server_module, '_is_saas_engine', lambda: True)

    with pytest.raises(ValueError) as err:
        await _restart(ts, control, _pipeline(), args=args)

    # The launch's sentence, which names the option and never a value; nothing moved and nothing stopped
    assert str(err.value) == refusal
    assert _snapshot(control) == before and ts._task_control[control.key] is control
    assert engines == [] and list(ts._engines) == [control.task.engine_key]


@pytest.mark.asyncio
async def test_a_hosted_restart_with_arguments_its_launch_takes_starts_on_the_next_request(
    catalog, engines, serving, monkeypatch
):
    """A --trace the hosted launch takes is admitted: the control moves, and its next request starts the engine."""
    ts = _server()
    control = await _start(ts, _pipeline())
    old = control.task
    monkeypatch.setattr(task_server_module, '_is_saas_engine', lambda: True)

    await _restart(ts, control, _pipeline(), args=['--trace=debugOut'])

    # Off policy on @spec, the arguments key an engine of their own, which the restart does not start
    assert control.moved and engines == [(old, 'restart')] and dict(ts._engines) == {}
    engine = await ts.ensure_engine(control)
    assert engine.engine_key == control.spec_engine_key and engine._launch_args['args'] == ['--trace=debugOut']


# =============================================================================
# A DORMANT CONTROL'S DECODED SETTINGS
# =============================================================================


@pytest.mark.asyncio
async def test_a_dormant_control_whose_decoded_settings_hold_the_macro_never_joins_a_running_engine(
    catalog, engines, clock, monkeypatch
):
    """Its encoded spec passes, but the config its open would carry holds $ENV[: refused before the hold, named by place."""
    # Two controls of one engine, both dormant once it stops on its timer; the keeper's request starts it again
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=3600)
    keeper = await _start(ts, sharing._copy(), ttl=3600)
    await sharing._idle_out(ts, clock)
    started = await ts.ensure_engine(keeper)

    # The control kept, decoded, a value its encoded spec never showed (a secure parameter admitted while the
    # engine was self-hosted), and the engine now reads as hosted
    components = control.index_map.order(control.pipeline['components'])
    for component, stored in zip(components, control.config):
        if component['id'] == 'prompt_1':
            stored['instructions'] = ['$ENV[ROCKETRIDE_OPENAI_KEY]']
    monkeypatch.setattr(task_engine_module, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(task_engine_module, 'saas_pipeline_violation', lambda *args, **kwargs: None)

    with pytest.raises(ValueError) as err:
        await ts.ensure_engine(control)

    # Named by its component and field, never its value; the control holds nothing of the running engine
    assert str(err.value) == ENGINE_ENV_MACRO_REFUSED.format(where='prompt_1: config.instructions[0]')
    assert 'ROCKETRIDE_OPENAI_KEY' not in str(err.value)
    assert control.key not in started.holds and control.task is not started and control.dormant
