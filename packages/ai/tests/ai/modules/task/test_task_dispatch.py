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
# =============================================================================
"""
The dispatch a ``dispatched`` source's start carries (plan package 2).

Two halves, tested as two: :func:`build_dispatch` decides and refuses, which
is why both fire doors call it while they can still refuse the run; and
:func:`deliver_dispatch` performs the round trip and stops the run, which is
why neither door waits for it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.modules.task.task_dispatch import (
    QUESTION_MIME,
    TEXT_MIME,
    Dispatch,
    build_dispatch,
    deliver_dispatch,
    dispatch_body,
    dispatch_lane,
)

# ==== Fixtures =================================================================

#: An artifact whose agent reads the source's ``questions`` lane.
QUESTIONS_WIRED = {
    'source': 'source_1',
    'components': [
        {'id': 'source_1', 'provider': 'agent_source'},
        {'id': 'agent_1', 'provider': 'agent_rocketride', 'input': [{'lane': 'questions', 'from': 'source_1'}]},
    ],
}

#: One whose only reader takes the source's ``text`` lane.
TEXT_WIRED = {
    'source': 'source_1',
    'components': [
        {'id': 'source_1', 'provider': 'agent_source'},
        {'id': 'chunk_1', 'provider': 'chunker', 'input': [{'lane': 'text', 'from': 'source_1'}]},
    ],
}


def _control(pipeline, *, admitted=None, resolved=None, raises=None):
    """A control stand-in: its pipeline, and the two admission steps as the real one performs them."""
    control = SimpleNamespace(
        pipeline=pipeline,
        source=pipeline.get('source'),
        stopping=0,
        check_params=MagicMock(return_value=dict(admitted or {})),
        resolve_params=MagicMock(return_value=dict(resolved or {})),
    )
    if raises is not None:
        control.check_params = MagicMock(side_effect=raises)
    return control


# ==== The lane the payload is addressed to =======================================


def test_the_payload_goes_out_as_a_question_when_the_pipeline_reads_questions():
    """A prompt is a question, and an agent reads questions: the dispatch has to address the lane that is wired."""
    assert dispatch_lane(QUESTIONS_WIRED, 'source_1') == 'questions'


def test_the_payload_goes_out_as_text_when_that_is_what_is_read():
    """Sent as a question to a pipeline that reads text, it would land on `raw` and reach nobody (``_determine_lane``)."""
    assert dispatch_lane(TEXT_WIRED, 'source_1') == 'text'


def test_a_pipeline_that_reads_both_lanes_gets_the_question():
    both = {
        'source': 'source_1',
        'components': [
            {'id': 'source_1', 'provider': 'agent_source'},
            {'id': 'a', 'provider': 'x', 'input': [{'lane': 'text', 'from': 'source_1'}]},
            {'id': 'b', 'provider': 'y', 'input': [{'lane': 'questions', 'from': 'source_1'}]},
        ],
    }
    assert dispatch_lane(both, 'source_1') == 'questions'


def test_a_source_nothing_reads_yet_dispatches_the_way_a_finished_pipeline_does():
    """A pipeline still being assembled must not dispatch differently from the one it becomes."""
    assert dispatch_lane({'components': [{'id': 'source_1', 'provider': 'agent_source'}]}, 'source_1') == 'questions'
    # A reader of ANOTHER node's lane is not a reader of this source's
    other = {
        'components': [
            {'id': 'source_1', 'provider': 'agent_source'},
            {'id': 'a', 'provider': 'x', 'input': [{'lane': 'text', 'from': 'source_2'}]},
        ]
    }
    assert dispatch_lane(other, 'source_1') == 'questions'


def test_the_question_body_is_the_one_the_question_lane_reads():
    """The same shape ``client.chat`` writes: a questions array of objects with ``text``."""
    data, mime = dispatch_body('What is new in AI?', 'questions')

    assert mime == QUESTION_MIME
    assert json.loads(data.decode('utf-8')) == {'questions': [{'text': 'What is new in AI?'}]}


def test_the_text_body_is_the_text_itself():
    data, mime = dispatch_body('What is new in AI?', 'text')

    assert mime == TEXT_MIME
    assert data == b'What is new in AI?'


# ==== What a start carries =======================================================


def test_a_dispatch_is_admitted_whole_now_and_carries_only_the_public_names():
    """Both halves of admission refuse now; the per-node form is the open's stamp's, made when the delivery goes out."""
    control = _control(
        QUESTIONS_WIRED,
        admitted={'notifyEmail': 'me@example.com'},
        resolved={'mail_1': {'defaultTo': 'me@example.com'}},
    )

    dispatch = build_dispatch(control, 'Summarize the week.', {'notifyEmail': 'me@example.com'})

    assert dispatch.param_names == {'notifyEmail': 'me@example.com'}
    # No per-node form rides the dispatch: one resolved now would be stale
    # by the open if a restart moved a name to another node in between
    assert not hasattr(dispatch, 'params')
    assert dispatch.mime_type == QUESTION_MIME
    assert json.loads(dispatch.payload.decode('utf-8')) == {'questions': [{'text': 'Summarize the week.'}]}
    # Admitted by name FIRST, then by value: the second step reads the first's answer
    control.check_params.assert_called_once_with({'notifyEmail': 'me@example.com'})
    control.resolve_params.assert_called_once_with({'notifyEmail': 'me@example.com'})


def test_a_dispatch_of_a_pipeline_that_reads_text_is_addressed_to_text():
    control = _control(TEXT_WIRED)

    dispatch = build_dispatch(control, 'Summarize the week.')

    assert (dispatch.mime_type, dispatch.payload) == (TEXT_MIME, b'Summarize the week.')


def test_a_value_the_pipeline_does_not_expose_refuses_the_dispatch():
    """It must be refused while a door can still refuse the RUN: afterwards there is nothing but a log line."""
    from ai.modules.task.types import TaskError

    control = _control(QUESTIONS_WIRED, raises=TaskError(TaskError.PARAM_REJECTED, 'params rejected: topic'))

    with pytest.raises(TaskError) as raised:
        build_dispatch(control, 'Summarize the week.', {'topic': 'AI'})
    assert raised.value.code == TaskError.PARAM_REJECTED


# ==== The round trip =============================================================


def _server_and_conn():
    """A server whose control is found by key, and the trusted dispatch connection that started it."""
    control = SimpleNamespace(key='ctl-1', stopping=0)
    server = SimpleNamespace(control_by_key=MagicMock(return_value=control), stop_task=AsyncMock(return_value=True))
    conn = SimpleNamespace(_deliver=AsyncMock(return_value={'objectsCompleted': 1}))
    return server, conn, control


@pytest.mark.asyncio
async def test_the_round_trip_writes_the_dispatch_through_the_submit_door():
    """One door for every request: the dispatch is delivered by the same ``_deliver`` a caller's submit uses."""
    server, conn, control = _server_and_conn()
    dispatch = Dispatch(
        payload=b'{"questions": [{"text": "hi"}]}',
        mime_type=QUESTION_MIME,
        param_names={'notifyEmail': 'me@example.com'},
    )

    body = await deliver_dispatch(server, conn, 'key-1', dispatch)

    assert body == {'objectsCompleted': 1}
    args = conn._deliver.await_args.args
    assert args[0] is control
    assert args[1] == {'objinfo': {'name': 'Dispatch'}, 'mimetype': QUESTION_MIME}
    assert args[2] == dispatch.payload
    # The public names only: the open's stamp resolves them per node
    assert args[3:] == (dispatch.param_names,)


@pytest.mark.asyncio
async def test_the_run_is_stopped_when_the_round_trip_ends():
    """The dispatch WAS the work, and the source's node blocks forever: a run nobody stops holds the schedule shut."""
    server, conn, _ = _server_and_conn()

    await deliver_dispatch(server, conn, 'key-1', Dispatch(payload=b'hi', mime_type=TEXT_MIME))

    # Its work done: the engine records the run as ok, not as cancelled
    server.stop_task.assert_awaited_once_with('key-1', reason='dispatch')


@pytest.mark.asyncio
async def test_a_round_trip_that_raises_still_stops_the_run():
    """A delivery that fails must not leave the run — and the schedule's overlap guard — standing."""
    server, conn, _ = _server_and_conn()
    conn._deliver = AsyncMock(side_effect=RuntimeError('the engine went away'))

    with pytest.raises(RuntimeError):
        await deliver_dispatch(server, conn, 'key-1', Dispatch(payload=b'hi', mime_type=TEXT_MIME))

    # Stopped as a dispatch that failed: the engine records an error
    server.stop_task.assert_awaited_once_with('key-1', reason='dispatch_failed')


@pytest.mark.asyncio
async def test_a_close_that_answers_with_an_error_stops_the_run_as_failed():
    """The close answers normally for an object the pipeline failed: its error is the dispatch's verdict."""
    server, conn, _ = _server_and_conn()
    conn._deliver = AsyncMock(return_value={'error': 'node raised'})

    body = await deliver_dispatch(server, conn, 'key-1', Dispatch(payload=b'hi', mime_type=TEXT_MIME))

    assert body == {'error': 'node raised'}
    server.stop_task.assert_awaited_once_with('key-1', reason='dispatch_failed')


@pytest.mark.asyncio
async def test_a_run_a_person_is_already_stopping_keeps_that_stop_as_its_end():
    """A terminate ended the round trip: stopping again would restate the reason, and the cancel would read as a failure."""
    server, conn, control = _server_and_conn()

    async def terminated(*args):
        """The person's stop is under way when the round trip ends."""
        control.stopping = 1
        raise RuntimeError('the pipe was closed under the request')

    conn._deliver = AsyncMock(side_effect=terminated)

    with pytest.raises(RuntimeError):
        await deliver_dispatch(server, conn, 'key-1', Dispatch(payload=b'hi', mime_type=TEXT_MIME))

    server.stop_task.assert_not_awaited()


# ==== The facade's half: admit now, deliver later ================================


def _started(control):
    """A server with one started control, its background runner recording instead of running."""
    started = []
    server = SimpleNamespace(
        control_by_key=MagicMock(return_value=control),
        stop_task=AsyncMock(return_value=True),
        _in_background=MagicMock(side_effect=lambda work, what: started.append((work, what))),
    )
    return server, started


@pytest.mark.asyncio
async def test_the_round_trip_is_handed_to_the_background_so_the_door_can_answer():
    """A run-now answers its caller with the run's id, and a tick must go on: neither can wait for the pipeline."""
    from ai.modules.task.task_server_facade import _dispatch_the_work

    control = _control(QUESTIONS_WIRED, admitted={'topic': 'AI'}, resolved={'agent_1': {'goal': 'AI'}})
    server, started = _started(control)
    conn = SimpleNamespace(_deliver=AsyncMock(return_value={}))

    await _dispatch_the_work(server, conn, 'key-1', 'Summarize the week.', {'topic': 'AI'})

    # Handed over, not awaited: nothing was delivered by the time this returned
    assert len(started) == 1
    conn._deliver.assert_not_awaited()
    server.stop_task.assert_not_awaited()

    # And what was handed over is the round trip itself
    work, what = started[0]
    assert 'key-1' in what
    await work
    conn._deliver.assert_awaited_once()
    server.stop_task.assert_awaited_once_with('key-1', reason='dispatch')


@pytest.mark.asyncio
async def test_a_refused_parameter_stops_the_run_it_would_have_left_behind():
    """The run is already started when the values are admitted: a refusal that left it running would hold the guard shut."""
    from ai.modules.task.types import TaskError
    from ai.modules.task.task_server_facade import _dispatch_the_work

    control = _control(QUESTIONS_WIRED, raises=TaskError(TaskError.PARAM_REJECTED, 'params rejected: topic'))
    server, started = _started(control)
    conn = SimpleNamespace(_deliver=AsyncMock())

    with pytest.raises(TaskError):
        await _dispatch_the_work(server, conn, 'key-1', 'Summarize the week.', {'topic': 'AI'})

    # A run that did none of its work: recorded as a failed dispatch, not as ok
    server.stop_task.assert_awaited_once_with('key-1', reason='dispatch_failed')
    assert started == [], 'nothing was dispatched for a run that was refused'
    conn._deliver.assert_not_awaited()
