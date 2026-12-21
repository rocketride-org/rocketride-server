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
A node's failure reaches a person as the node's own words: never the server's file paths, lines or tracebacks.

Every route a node's exception takes from its engine to a client is driven with the engine's own form of it
(``<kind>: <words> at (<file>:<line>)``): a request's failure, a close's and a tool result's error in a successful
answer, a status error, warning or exit text, and the error a traced tool call left. The two texts are the live
run's own: a connection refusal (``CredentialRefused``, raised in rocketlib) and a login refusal of a database node.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from . import test_task_engine_sharing as sharing
from .test_event_routing import _capture, _everything_sent, _unlogged
from .test_task_engine_sharing import _pipeline, _server, _start

catalog = sharing.catalog
engines = sharing.engines

#: A connection refusal as the engine reported it in the live run
GONE = (
    'Exception: the connection is gone, inactive or of another type now at '
    '(C:\\Projects\\saas\\rocketride-server\\packages\\rocketlib\\lib\\rocketlib\\credentials.py:388)'
)
GONE_SAID = 'the connection is gone, inactive or of another type now'

#: A database node's login refusal as the engine reported it in the live run
NO_LOGIN = (
    'Exception: Sales DB has no login this node may use: it may not write and holds no read-only user at '
    '(C:\\Projects\\saas\\rocketride-server\\packages\\ai\\src\\ai\\common\\database\\logins.py:68)'
)
NO_LOGIN_SAID = 'Sales DB has no login this node may use: it may not write and holds no read-only user'

#: An exception the engine wrapped twice, as it does when it crosses the engine again
TWICE = 'Exception: Exception: division by zero at (/srv/nodes/maths/IGlobal.py:12) at (engine.cpp:90)'

#: A Python traceback, ending with the exception
TRACEBACK = (
    'Traceback (most recent call last):\n'
    '  File "/srv/nodes/maths/IGlobal.py", line 12, in beginGlobal\n'
    '    1 / 0\n'
    'ZeroDivisionError: division by zero'
)


def _no_source(text: str) -> None:
    """Nothing in ``text`` says where in the code a failure was raised."""
    for told in ('.py', '.cpp', 'Traceback', ' at (', 'File "'):
        assert told not in text, (told, text)


async def _engine_answering(answers):
    """A started control's engine whose data channel answers ``answers`` in order."""
    ts = _server()
    control = await _start(ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}))
    engine = control.task
    engine._data_client = SimpleNamespace(
        dap_request=AsyncMock(side_effect=answers), did_fail=lambda response: not response.get('success')
    )
    engine._data_connected = asyncio.Event()
    engine._data_connected.set()
    engine.trace_ref = lambda trace_id: f'1.1.{trace_id}'
    return ts, control, engine


# =============================================================================
# A REQUEST'S ANSWER
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('failure', 'said'),
    [(GONE, GONE_SAID), (NO_LOGIN, NO_LOGIN_SAID), (TWICE, 'division by zero'), (TRACEBACK, None)],
    ids=['connection refusal', 'login refusal', 'wrapped twice', 'traceback'],
)
async def test_a_failed_request_tells_its_caller_the_nodes_own_words(catalog, engines, failure, said):
    """The Playground's answer bubble and the SQL app's banner print this text as it comes."""
    _ts, _control, engine = await _engine_answering([{'success': False, 'message': failure}])

    with pytest.raises(RuntimeError) as failed:
        await engine._send_data({'command': 'apaevt_data', 'arguments': {}})

    _no_source(str(failed.value))
    if said is not None:
        assert str(failed.value) == said
    else:
        assert str(failed.value) == 'ZeroDivisionError: division by zero'


@pytest.mark.asyncio
async def test_a_successful_answer_carries_a_close_or_a_tool_failure_in_the_nodes_own_words(catalog, engines):
    """A close's error and a tool result's error are failures; the rest of the answer is data, left as it is."""
    answer = {'success': True, 'body': {'error': GONE, 'result': {'error': NO_LOGIN}, 'answer': {'error': TWICE}}}
    _ts, _control, engine = await _engine_answering([answer])

    ok = await engine._send_data({'command': 'apaevt_data', 'arguments': {}})

    assert ok['body']['error'] == GONE_SAID
    assert ok['body']['result']['error'] == NO_LOGIN_SAID
    assert ok['body']['answer']['error'] == TWICE


@pytest.mark.parametrize(
    'said',
    [
        'Cannot open /data/report.csv',
        'Cannot open C:\\data\\report.csv',
        'See https://api.example.com/docs for the limits',
        'The model at https://models.example.com/src/main.c is gone',
        'Loaded /srv/weights.h5 and /srv/notes.html',
    ],
)
def test_a_file_or_an_address_that_is_no_source_location_is_kept(said):
    from ai.modules.task.failure_text import person_text

    assert person_text(said) == said


@pytest.mark.asyncio
async def test_text_that_names_no_source_is_answered_as_it_came(catalog, engines):
    """A refusal the server wrote, or a database's own error over several lines, is the person's already."""
    said = 'You have an error in your SQL syntax\nnear "SELEC" at line 1'
    _ts, _control, engine = await _engine_answering([{'success': False, 'message': said}])

    with pytest.raises(RuntimeError) as failed:
        await engine._send_data({'command': 'apaevt_data', 'arguments': {}})

    assert str(failed.value) == said


# =============================================================================
# THE RUN'S STATUS AND ITS EVENTS
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('event', ['apaevt_status_error', 'apaevt_status_warning'])
async def test_a_status_error_or_warning_reaches_the_status_and_its_watchers_in_the_nodes_own_words(
    catalog, engines, event
):
    """A private engine's errors are its owner's: they reach the status body and the detail events, in words."""
    ts = _server()
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    task_events, server_events = _capture(ts)
    _unlogged(control.task)

    await control.task.on_event({'event': event, 'body': {'message': GONE}})

    status = control.status_view()
    assert GONE_SAID in [*status['errors'], *status['warnings']]
    sent = _everything_sent(task_events, server_events)
    assert GONE_SAID in sent
    _no_source(repr(status) + sent)


@pytest.mark.asyncio
async def test_an_exit_text_reaches_the_status_and_a_waiting_request_in_the_nodes_own_words(catalog, engines):
    """A private engine's exit text is its owner's: the status says it, and so does a request that waited on it."""
    ts = _server()
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    _capture(ts)
    _unlogged(control.task)
    control.task._stop_reason = None

    await control.task.on_event({'event': 'apaevt_exit', 'body': {'exitCode': 1, 'message': NO_LOGIN}})

    assert control.status_view()['exitMessage'] == NO_LOGIN_SAID
    assert control.task.holder_exit_text('Task was stopped') == NO_LOGIN_SAID


@pytest.mark.asyncio
async def test_a_traced_tool_failure_reaches_its_watchers_in_the_nodes_own_words(catalog, engines):
    """A tool call's trace names its error: the flow a person watches shows the node's words."""
    ts = _server()
    control = await _start(
        ts, _pipeline(extra={'id': 'local_1', 'provider': 'rocketride.local_tool', 'config': {}}), args=['--isolated']
    )
    task_events, server_events = _capture(ts)
    _unlogged(control.task)
    trace = {'lane': 'tool', 'result': 'error', 'data': {'durationMs': 1.0, 'error': GONE}}

    await control.task.on_event(
        {'event': 'apaevt_trace', 'body': {'op': 'leave', 'pipeId': 1, 'traceId': 3, 'trace': trace}}
    )

    sent = _everything_sent(task_events, server_events)
    assert 'error' in sent
    _no_source(sent)
