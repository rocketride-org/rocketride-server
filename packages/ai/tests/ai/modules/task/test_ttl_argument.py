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

"""
The ``ttl`` a run is started or restarted with: its idle time-to-live in seconds, 0 for none.

A positive fraction of a second is a timeout of that length, never "no
timeout"; the idle clock and its schedule are monotonic floats, so the value
is kept as given. A value that is not a finite number of seconds, zero or
more, is refused as every other bad argument of the command is
(``TASK_INVALID_ARGUMENT``, naming the field), before anything starts.
"""

import math

import pytest

from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_restart_in_place import _restart
from .test_task_engine_sharing import _pipeline, _server, _start

# The runtime-model fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines

#: Values that are not a finite number of seconds, zero or more.
#: An integer too large for a float (a JSON number of any length reads as a Python int) is one of them.
_REFUSED = [
    -1,
    -0.5,
    math.inf,
    -math.inf,
    math.nan,
    10**400,
    -(10**400),
    True,
    False,
    '60',
    '0.5',
    [60],
    {'seconds': 60},
]


@pytest.mark.asyncio
@pytest.mark.parametrize('ttl', [0.5, 1.9, 0.001])
async def test_a_fractional_ttl_is_a_timeout_of_that_length(catalog, engines, ttl):
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=ttl)
    # Kept as given: a timeout, never 0 (no timeout)
    assert control.ttl == ttl
    # and scheduled on the idle clock, as every timeout is
    assert [entry[2] for entry in ts._control_expiry] == [control.key]


@pytest.mark.asyncio
@pytest.mark.parametrize('ttl, kept', [(0, 0), (60, 60), (None, 15 * 60)])
async def test_whole_seconds_zero_and_the_default_are_as_before(catalog, engines, ttl, kept):
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=ttl)
    assert control.ttl == kept


@pytest.mark.asyncio
@pytest.mark.parametrize('ttl', _REFUSED)
async def test_a_ttl_that_is_not_a_finite_number_of_seconds_is_refused(catalog, engines, ttl):
    ts = _server()
    with pytest.raises(TaskError) as refused:
        await _start(ts, _pipeline(), ttl=ttl)
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'ttl')
    # Refused before anything was registered
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_a_restart_keeps_a_fractional_ttl(catalog, engines):
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=600)
    await _restart(ts, control, _pipeline(), ttl=1.5)
    assert control.ttl == 1.5


@pytest.mark.asyncio
@pytest.mark.parametrize('ttl', [-1, math.inf, math.nan, 10**400, True, '60'])
async def test_a_restart_refuses_a_ttl_that_is_not_a_finite_number_of_seconds(catalog, engines, ttl):
    ts = _server()
    control = await _start(ts, _pipeline(), ttl=600)
    with pytest.raises(TaskError) as refused:
        await _restart(ts, control, _pipeline(), ttl=ttl)
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'ttl')
    # The control keeps the ttl it had
    assert control.ttl == 600
