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
What a published pipe's deployment failures record, as the server sees an engine end and a request fail.

An engine that ends because the server stops is no failure (R01-C11-04-b1). A node that cannot start for a request is
recorded once for its publisher, while its engine runs on (R01-C11-04-b2). The engine's teardown is the real one
(``_terminated``), and so is its data path (``_send_data``); only the process, the connection and the store are
stand-ins.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.modules.task import deployment_failures
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server import TaskServer

from .test_engine_stops import _running, _sent
from .test_task_engine import _ending_task

START_TEXT = 'QA_FAIL_BEGIN marker: this node refuses to start'


def _web_server(**flags):
    """The uvicorn server the web server holds, its stop flags as given."""
    return SimpleNamespace(server=SimpleNamespace(**{'should_exit': False, 'force_exit': False, **flags}))


def _server_state(web_server=None, restarts_stopped=False):
    """What ``TaskServer.is_stopping`` reads."""
    return SimpleNamespace(_server=web_server, _restarts_stopped=restarts_stopped)


def _is_stopping(state):
    is_stopping = getattr(TaskServer, 'is_stopping', None)
    assert is_stopping is not None, 'the server cannot say that it stops'
    return is_stopping(state)


@pytest.mark.parametrize(
    'state, stopping',
    [
        (_server_state(), False),
        (_server_state(_web_server()), False),
        (_server_state(_web_server(should_exit=True)), True),  # a signal, or WebServer.stop, before the lifespan's end
        (_server_state(_web_server(force_exit=True)), True),
        (_server_state(restarts_stopped=True), True),  # the lifespan's end began (stop_listener_restarts)
    ],
)
def test_the_server_says_when_it_stops(state, stopping):
    assert _is_stopping(state) is stopping


async def _shared_engine_that_ends(monkeypatch, *, stopping):
    """A shared engine that ran and exits with an error, the server stopping or not; what it recorded."""
    recorded = AsyncMock(return_value=1)
    monkeypatch.setattr(deployment_failures, 'record_engine_end', recorded)
    t = _ending_task(1)
    t.shared = True
    t._server.broadcast_server_event = AsyncMock()
    t._server.control_by_key = {'holder-key': SimpleNamespace(name='holder')}.__getitem__
    t._server.is_stopping = lambda: _is_stopping(_server_state(restarts_stopped=stopping))
    t._holds = {'holder-key': False}
    t._first_holder = 'holder-key'
    t._run_logs = {}
    t._run_log_streams = {}
    t._run_logs_left = {}
    t._run_logs_borrowed = {}
    t._run_logs_left_borrowed = {}
    await TaskEngine.on_event(
        t, {'type': 'event', 'event': 'apaevt_exit', 'body': {'exitCode': 1, 'message': 'the server went away'}}
    )
    await TaskEngine._terminated(t)
    return recorded


@pytest.mark.asyncio
async def test_an_engine_that_ends_while_the_server_stops_is_no_failure(monkeypatch):
    """R01-C11-04-b1. Before: every running published pipe got an ``exited_with_error`` row at a clean server stop."""
    recorded = await _shared_engine_that_ends(monkeypatch, stopping=True)
    recorded.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_engine_that_ends_with_an_error_while_the_server_runs_is_still_recorded(monkeypatch):
    recorded = await _shared_engine_that_ends(monkeypatch, stopping=False)
    recorded.assert_awaited_once()
    assert recorded.await_args.args[2] == deployment_failures.KIND_EXITED_WITH_ERROR


def _failed_start_answer():
    """The engine's answer to a request a node could not start for (``DataConn.on_rrext_process``)."""
    return {'success': False, 'message': START_TEXT, 'failedStart': {'node': 'f_1', 'text': START_TEXT}}


def _engine_with(control, monkeypatch):
    """A running engine whose request fails at a node's start, with the control it came through; what it records."""
    t, client = _running()
    client.dap_request = AsyncMock(return_value=_failed_start_answer())
    t._server.control_by_key = {'ctl-1': control}.__getitem__
    background = []
    t._server._in_background = lambda work, what: background.append(work)
    recorded = AsyncMock(return_value=True)
    monkeypatch.setattr(deployment_failures, 'record_node_start', recorded, raising=False)
    return t, background, recorded


def _caller():
    return {'controlId': 'ctl-1', 'correlationId': 'req-1', 'userId': 'user-1', 'orgId': 'org-1'}


@pytest.mark.asyncio
async def test_a_node_that_cannot_start_for_a_request_is_recorded_and_the_caller_is_told_as_before(monkeypatch):
    """R01-C11-04-b2. Before: every call failed, and the deployment's failures stayed empty."""
    control = SimpleNamespace(deployment=SimpleNamespace(org_id='org-1'))
    t, background, recorded = _engine_with(control, monkeypatch)

    send = await _sent(t, _caller=_caller())
    with pytest.raises(RuntimeError) as told:
        send.result()
    assert str(told.value) == START_TEXT  # the caller's answer is as it was, with no mark

    assert len(background) == 1, 'nothing recorded the node that could not start'
    await background[0]
    _account, got_control, text, requester = recorded.await_args.args
    assert (got_control, text) == (control, START_TEXT)
    # whose connection the node started on goes with it: the request's caller, as the server stamped it
    assert (requester['userId'], requester['orgId']) == ('user-1', 'org-1')


@pytest.mark.asyncio
@pytest.mark.parametrize('control', [SimpleNamespace(deployment=None), None])  # a development run; a control gone
async def test_a_node_start_of_a_run_with_no_deployment_records_nothing(monkeypatch, control):
    t, background, recorded = _engine_with(control, monkeypatch)
    if control is None:
        t._server.control_by_key = {}.__getitem__
    send = await _sent(t, _caller=_caller())
    with pytest.raises(RuntimeError):
        send.result()
    assert background == []
