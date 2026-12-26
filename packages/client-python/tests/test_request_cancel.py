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
Cancelling a call with a ``signal``, on the client's side of the wire (no server).

- set while the one-frame ``process`` request is out: exactly one cancel frame, naming the
  request's ``seq``; the call waits for the cancel's answer, not the request's, and ends
  ``TASK_CANCELLED`` (also when the cancel is not answered within the request timeout);
- a cancel that comes too late: its refusal is logged, and the call returns the real result;
- the cases both SDKs run, from ``fixtures/request_cancel.json`` (``request-cancel.test.ts``);
- a signal set before the call: nothing is sent, and the call fails ``TASK_CANCELLED``;
- the pipe path (a server without one-frame requests): the signal cancels the pipe with its own
  ``cancel()``, also when it is set while the open is out;
- a call by name, pipeline or app (``rrext_submit``) is cancelled the same way: one cancel frame
  naming the submit's ``seq``, and the submit's own answer decides;
- the caller's task cancelled while a one-frame request is out (``asyncio.wait_for`` running out),
  with a signal or without: one cancel naming the request, as the pipe path does; and a signal and
  then a task cancel on the pipe path send one cancel, not two;
- set while ``chat()`` uploads attachments: no further upload starts and nothing is sent;
- the watch on the signal ends with the call, so an event reused across calls sends no cancel for
  a call that has ended.

The TypeScript client's ``request-cancel.test.ts`` holds the same cases.
"""

import asyncio
import json
from pathlib import Path

import pytest

from rocketride import RocketRideClient
from rocketride.core import constants
from rocketride.core.exceptions import PipeException
from rocketride.schema import Question

TOKEN = '=control/' + '1234abcd' * 4

#: The cases both SDKs run: ``request-cancel.test.ts`` reads the same file
SHARED = json.loads((Path(__file__).parent / 'fixtures' / 'request_cancel.json').read_text(encoding='utf-8'))

#: What a landed cancel makes the cancelled request answer
CANCELLED = {'success': False, 'code': 'TASK_CANCELLED', 'message': 'the request was cancelled'}


def _client(answer, features=('process',), on_trace=None, request_timeout=None):
    """
    A client whose requests are recorded and answered by ``answer``, with no transport.

    Args:
        answer: async ``answer(message)`` giving the answer to one request (it may wait on a future the test settles).
        features: What the server named at login (``process``: one-frame requests).
        on_trace: The client's ``on_trace`` callback, or None.
        request_timeout: The client's ``request_timeout`` in ms, or None.
    """
    client = RocketRideClient(uri='http://localhost:1', auth='key', on_trace=on_trace, request_timeout=request_timeout)
    client._connect_result = {'serverFeatures': list(features)}
    client.sent = []
    client.logged = []
    # The timeout each request was sent with, by seq
    client.timeouts = {}

    async def request(message, timeout=None):
        client.sent.append(message)
        client.timeouts[message.get('seq')] = timeout
        return await answer(message)

    client.request = request
    # A refused cancel is logged on the debug channel; read back here
    client.debug_message = client.logged.append
    return client


def _sub(message):
    """The subcommand of a request."""
    return (message.get('arguments') or {}).get('subcommand')


def _frames(client, subcommand):
    """The requests of one subcommand."""
    return [message for message in client.sent if _sub(message) == subcommand]


def _run(coro):
    return asyncio.run(coro)


def _plain_question():
    """A question with nothing to upload."""
    question = Question()
    question.addQuestion('What is in this picture?')
    return question


async def _flush():
    """Let every task that is ready run, through a few hops each."""
    for _ in range(50):
        await asyncio.sleep(0)


def _one_frame_server(process_answer, cancel_answer):
    """
    A one-frame server: the ``process`` request stays out until a cancel arrives, which it answers
    with ``cancel_answer``, and then answers the request with ``process_answer``.

    Returns:
        ``answer`` for ``_client``; the future is made in the loop of the call.
    """
    state = {}

    async def answer(message):
        if 'process' not in state:
            state['process'] = asyncio.get_running_loop().create_future()
        if _sub(message) == 'process':
            return await state['process']
        if _sub(message) == 'cancel':
            state['process'].set_result(process_answer)
            return cancel_answer
        return {'success': True, 'body': {}}

    return answer


# ---- the one-frame request in flight ------------------------------------------------------


def test_cancel_in_flight_sends_one_cancel_naming_the_seq_and_ends_task_cancelled():
    client = _client(_one_frame_server(CANCELLED, {'success': True, 'body': {'cancelled': True}}))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        signal.set()
        with pytest.raises(PipeException) as err:
            await call
        return err.value

    error = _run(main())
    assert error.code == 'TASK_CANCELLED'

    process = _frames(client, 'process')
    cancels = _frames(client, 'cancel')
    assert len(process) == 1 and len(cancels) == 1
    assert cancels[0]['command'] == 'rrext_process'
    assert cancels[0]['arguments'] == {'subcommand': 'cancel', 'requestSeq': process[0]['seq'], 'token': TOKEN}


def test_chat_by_token_cancels_the_same_way():
    client = _client(_one_frame_server(CANCELLED, {'success': True, 'body': {'cancelled': True}}))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.chat(token=TOKEN, question=_plain_question(), signal=signal))
        await _flush()
        assert len(_frames(client, 'process')) == 1
        signal.set()
        with pytest.raises(PipeException) as err:
            await call
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    cancels = _frames(client, 'cancel')
    assert len(cancels) == 1
    assert cancels[0]['arguments']['requestSeq'] == _frames(client, 'process')[0]['seq']


def test_send_cancels_the_same_way():
    client = _client(_one_frame_server(CANCELLED, {'success': True, 'body': {'cancelled': True}}))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.send(TOKEN, 'hello', signal=signal))
        await _flush()
        signal.set()
        with pytest.raises(PipeException) as err:
            await call
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    assert len(_frames(client, 'cancel')) == 1


def test_cancel_too_late_is_refused_logged_and_the_call_returns_the_real_result():
    too_late = {
        'success': False,
        'message': 'Cancel request is too late: its close has begun, and the request answers with its result',
    }
    client = _client(_one_frame_server({'success': True, 'body': {'answers': ['the real one']}}, too_late))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        signal.set()
        return await call

    assert _run(main()) == {'answers': ['the real one']}
    assert len(_frames(client, 'cancel')) == 1
    assert any('too late' in line for line in client.logged)


def test_the_call_waits_for_the_cancel_answer_and_not_for_the_request():
    state = {}

    async def answer(message):
        if 'cancel' not in state:
            state['cancel'] = asyncio.get_running_loop().create_future()
        if _sub(message) == 'process':
            # Never answered: the call must not wait for it
            await asyncio.get_running_loop().create_future()
        if _sub(message) == 'cancel':
            return await state['cancel']
        return {'success': True, 'body': {}}

    client = _client(answer)

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        signal.set()
        await _flush()
        # The cancel's answer is out: the call waits for it
        assert not call.done()
        state['cancel'].set_result({'success': True, 'body': {'cancelled': True}})
        await _flush()
        assert call.done()
        with pytest.raises(PipeException) as err:
            call.result()
        return err.value.code

    assert _run(main()) == 'TASK_CANCELLED'
    assert [_sub(message) for message in client.sent] == ['process', 'cancel']


# ---- the cases both SDKs run (fixtures/request_cancel.json) -------------------------------


def _names(client):
    """Every frame sent, in order: a request by its subcommand, a stream event by its event name."""
    return [message['event'] if message.get('type') == 'event' else _sub(message) for message in client.sent]


def _shared_server(case, state, client_timeouts):
    """
    The server a shared case describes (see the fixture's ``about``).

    Args:
        case: The case.
        state: Where the server keeps the open's gate (``open``) and the requests it holds (``held``).
        client_timeouts: The timeout each request was sent with, by seq (``_client``'s record).

    Returns:
        ``answer`` for ``_client``.
    """
    pipe = case['path'] != 'one-frame'

    async def answer(message):
        loop = asyncio.get_running_loop()
        subcommand = _sub(message)
        if subcommand == 'open':
            if case['signalWhile'] == 'open':
                state['open'] = loop.create_future()
                await state['open']
            return {'success': True, 'body': {'pipeId': 7, 'traceId': '1.2.9'}}
        if subcommand in ('process', 'write'):
            if case['requestAnswer'] == 'refused':
                return {'success': False, 'message': 'frame 3 never arrived'}
            held = loop.create_future()
            state['held'].append(held)
            return await held
        if subcommand == 'cancel':
            if case['requestAnswer'] == 'result':
                # Too late to stop: the request answers with its result as the cancel is refused
                for held in state['held']:
                    held.set_result({'success': True, 'body': {} if pipe else SHARED['result']})
            if case['cancelAnswer'] == 'refused':
                # A held close is in its close pass: it answers as the cancel is refused
                for close in state['closes']:
                    close.set_result({'success': True, 'body': SHARED['result']})
                return {'success': False, 'message': 'Cancel request is too late: its close has begun'}
            if case['cancelAnswer'] == 'timeout':
                raise asyncio.TimeoutError('Request timed out after 50ms')
            if case['cancelAnswer'] == 'never':
                # As the client's request does: with no timeout it waits for good, with one it runs out
                timeout = client_timeouts.get(message.get('seq'))
                if timeout is None:
                    await loop.create_future()
                raise asyncio.TimeoutError(f'Request timed out after {timeout}ms')
            return {'success': True, 'body': {'cancelled': True}}
        if subcommand == 'close':
            if case.get('closeAnswer') == 'held':
                close = loop.create_future()
                state['closes'].append(close)
                return await close
            return {'success': True, 'body': SHARED['result']} if case['cancelAnswer'] == 'refused' else CANCELLED
        return {'success': True, 'body': {}}

    return answer


@pytest.mark.parametrize('case', SHARED['cases'], ids=[case['name'] for case in SHARED['cases']])
def test_a_cancelled_call_ends_as_the_shared_case_says(case, monkeypatch):
    # The bound on a cancel's answer, read at each cancel, set to the fixture's
    monkeypatch.setattr(constants, 'CANCEL_ANSWER_MS', SHARED['cancelAnswerMs'])
    state = {'held': [], 'closes': []}
    timeouts = {}
    features = {'one-frame': ('process',), 'pipe': (), 'stream': (constants.FEATURE_STREAM,)}[case['path']]
    client = _client(
        _shared_server(case, state, timeouts), features=features, request_timeout=case.get('requestTimeout')
    )
    client.timeouts = timeouts

    # A stream's events have no answer: recorded where the requests are
    async def send_within(message, timeout=None):
        client.sent.append(message)

    client._send_within = send_within
    data = b'x' * (constants.STREAM_CHUNK + 1) if case['path'] == 'stream' else 'hello'

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data=data, signal=signal))
        await _flush()
        if case['signalWhile'] is not None:
            assert _names(client)[-1] == case['signalWhile']
            signal.set()
            if case['signalWhile'] == 'open':
                state['open'].set_result(None)
        await _flush()
        # Ended, though the requests the server holds have not answered
        assert call.done(), _names(client)
        # They answer now, as a landed cancel makes them: the call has nothing left to take from them
        for held in state['held'] + state['closes']:
            if not held.done():
                held.set_result(CANCELLED)
        await _flush()
        return call

    call = _run(main())
    assert _names(client) == case['frames']
    if 'cancelTimeout' in case:
        # The cancel went with the client's request timeout, or CANCEL_ANSWER_MS without one
        (cancel,) = [message for message in client.sent if _sub(message) == 'cancel']
        assert client.timeouts[cancel['seq']] == case['cancelTimeout']
    returns = case['returns']
    if 'result' in returns:
        assert call.result() == SHARED['result']
        return
    with pytest.raises(PipeException) as err:
        call.result()
    if 'code' in returns:
        assert err.value.code == returns['code']
    if 'message' in returns:
        assert returns['message'] in str(err.value)


# ---- a signal set before the call ---------------------------------------------------------


def test_signal_set_before_the_call_sends_nothing_and_fails_as_a_landed_cancel():
    async def answer(message):
        return {'success': True, 'body': {}}

    client = _client(answer)

    async def main():
        signal = asyncio.Event()
        signal.set()
        codes = []
        for call in (
            client.submit(token=TOKEN, data='hello', signal=signal),
            client.send(TOKEN, 'hello', signal=signal),
            client.chat(token=TOKEN, question=_plain_question(), signal=signal),
        ):
            with pytest.raises(PipeException) as err:
                await call
            codes.append(err.value.code)
        return codes

    assert _run(main()) == ['TASK_CANCELLED'] * 3
    assert client.sent == []


def test_signal_set_before_the_call_sends_nothing_on_the_pipe_path_either():
    async def answer(message):
        return {'success': True, 'body': {}}

    client = _client(answer, features=())

    async def main():
        signal = asyncio.Event()
        signal.set()
        with pytest.raises(PipeException) as err:
            await client.submit(token=TOKEN, data='hello', signal=signal)
        return err.value.code

    assert _run(main()) == 'TASK_CANCELLED'
    assert client.sent == []


def test_signal_set_by_the_on_trace_callback_of_the_request_itself_sends_nothing():
    async def answer(message):
        return {'success': True, 'body': {'answers': ['ok']}}

    signal = asyncio.Event()

    # The trace of the submit's own request comes after the call's last check and before the send
    def on_trace(trace_type, message):
        if trace_type == RocketRideClient.TRACE_REQUEST:
            signal.set()

    client = _client(answer, on_trace=on_trace)

    async def main():
        with pytest.raises(PipeException) as err:
            await client.submit(name='acme.vision', data='hello', signal=signal)
        return err.value.code

    assert _run(main()) == 'TASK_CANCELLED'
    assert client.sent == []


def test_signal_set_while_the_request_is_being_sent_cancels_it_after_the_send():
    state = {}
    signal = asyncio.Event()

    async def answer(message):
        if 'process' not in state:
            state['process'] = asyncio.get_running_loop().create_future()
        if _sub(message) == 'process':
            # Set during the send itself, as an on_protocol_message callback may, before the frame is written
            signal.set()
            return await state['process']
        if _sub(message) == 'cancel':
            state['process'].set_result(CANCELLED)
            return {'success': True, 'body': {'cancelled': True}}
        return {'success': True, 'body': {}}

    client = _client(answer)

    async def main():
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        # The request went, and its cancel after it, naming it
        assert [_sub(message) for message in client.sent] == ['process', 'cancel']
        assert _frames(client, 'cancel')[0]['arguments']['requestSeq'] == _frames(client, 'process')[0]['seq']
        with pytest.raises(PipeException) as err:
            await call
        return err.value.code

    assert _run(main()) == 'TASK_CANCELLED'


# ---- a call by name, pipeline or app (rrext_submit) ---------------------------------------


def _commands(client, command):
    """The requests of one command."""
    return [message for message in client.sent if message.get('command') == command]


def _submit_server(submit_answer, cancel_answer):
    """
    A server whose ``rrext_submit`` stays out until a cancel arrives, which it answers with
    ``cancel_answer``, and then answers the submit with ``submit_answer``.

    Returns:
        ``answer`` for ``_client``; the future is made in the loop of the call.
    """
    state = {}

    async def answer(message):
        if 'submit' not in state:
            state['submit'] = asyncio.get_running_loop().create_future()
        if message.get('command') == 'rrext_submit':
            return await state['submit']
        if _sub(message) == 'cancel':
            state['submit'].set_result(submit_answer)
            return cancel_answer
        return {'success': True, 'body': {}}

    return answer


@pytest.mark.parametrize(
    'form, target',
    [
        ('name', {'name': 'acme.vision'}),
        ('pipeline', {'pipeline': {'project_id': 'p-1', 'source': 'chat_1', 'components': []}}),
        ('app', {'app': {'appId': 'acme.app', 'pipe': 'pipelines/main.pipe', 'version': 1}}),
    ],
)
def test_submit_by_any_form_sends_one_cancel_naming_the_submit_seq_and_no_token(form, target):
    client = _client(_submit_server(CANCELLED, {'success': True, 'body': {'cancelled': True}}))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(**target, data='hello', signal=signal))
        await _flush()
        signal.set()
        signal.set()
        with pytest.raises(PipeException) as err:
            await call
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    submits = _commands(client, 'rrext_submit')
    cancels = _frames(client, 'cancel')
    assert len(submits) == 1 and len(cancels) == 1
    assert cancels[0]['command'] == 'rrext_process'
    assert cancels[0]['arguments'] == {'subcommand': 'cancel', 'requestSeq': submits[0]['seq']}


def test_chat_by_name_cancels_the_same_way():
    client = _client(_submit_server(CANCELLED, {'success': True, 'body': {'cancelled': True}}))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.chat(name='acme.vision', question=_plain_question(), signal=signal))
        await _flush()
        assert len(_commands(client, 'rrext_submit')) == 1
        signal.set()
        with pytest.raises(PipeException) as err:
            await call
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    cancels = _frames(client, 'cancel')
    assert len(cancels) == 1
    assert cancels[0]['arguments']['requestSeq'] == _commands(client, 'rrext_submit')[0]['seq']


def test_submit_by_name_cancel_too_late_is_refused_logged_and_the_call_returns_the_submit_result():
    result = {'answers': ['the real one'], 'token': TOKEN, 'address': 'acme.vision'}
    refused = {'success': False, 'message': 'Request 3 is not running on your control'}
    client = _client(_submit_server({'success': True, 'body': result}, refused))

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(name='acme.vision', data='hello', signal=signal))
        await _flush()
        signal.set()
        return await call

    assert _run(main()) == result
    assert len(_frames(client, 'cancel')) == 1
    assert any('not running on your control' in line for line in client.logged)


def test_signal_set_before_a_call_by_name_sends_nothing():
    async def answer(message):
        return {'success': True, 'body': {}}

    client = _client(answer)

    async def main():
        signal = asyncio.Event()
        signal.set()
        codes = []
        for call in (
            client.submit(name='acme.vision', data='hello', signal=signal),
            client.chat(name='acme.vision', question=_plain_question(), signal=signal),
        ):
            with pytest.raises(PipeException) as err:
                await call
            codes.append(err.value.code)
        return codes

    assert _run(main()) == ['TASK_CANCELLED'] * 2
    assert client.sent == []


def test_the_watch_ends_with_a_call_by_name_so_a_reused_event_cancels_nothing():
    async def answer(message):
        if message.get('command') == 'rrext_submit':
            return {'success': True, 'body': {'answers': ['ok'], 'token': TOKEN}}
        return {'success': True, 'body': {}}

    client = _client(answer)

    async def main():
        signal = asyncio.Event()
        await client.submit(name='acme.vision', data='one', signal=signal)
        await _flush()
        assert asyncio.all_tasks() == {asyncio.current_task()}
        signal.set()
        await _flush()

    _run(main())
    assert _frames(client, 'cancel') == []


# ---- the caller's task cancelled while a one-frame request is out -------------------------


def _unanswered_server(cancel_gate=None):
    """
    A server that never answers a ``process`` or a ``submit`` (the run goes on) and answers a cancel.

    Args:
        cancel_gate: A zero-argument callable giving an awaitable the cancel's answer waits on, or None.

    Returns:
        ``answer`` for ``_client``.
    """

    async def answer(message):
        if _sub(message) == 'cancel':
            if cancel_gate is not None:
                await cancel_gate()
            return {'success': True, 'body': {'cancelled': True}}
        # Held for good: the request's own task is what the client cancels
        await asyncio.get_running_loop().create_future()

    return answer


@pytest.mark.parametrize('with_signal', [False, True], ids=['no signal', 'with a signal'])
@pytest.mark.parametrize(
    'form',
    ['submit by token', 'submit by name', 'chat by token'],
)
def test_a_cancelled_task_cancels_the_one_frame_request_it_left_out(form, with_signal):
    client = _client(_unanswered_server())

    async def main():
        signal = asyncio.Event() if with_signal else None
        if form == 'submit by token':
            call = client.submit(token=TOKEN, data='hello', signal=signal)
        elif form == 'submit by name':
            call = client.submit(name='acme.vision', data='hello', signal=signal)
        else:
            call = client.chat(token=TOKEN, question=_plain_question(), signal=signal)
        # The caller bounds the call: its task is cancelled while the request is out
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(call, 0.05)
        await _flush()

    _run(main())
    # The request, and one cancel naming it after it: the server stops a run nobody waits for
    assert len(client.sent) == 2, [message['arguments'] for message in client.sent]
    request, cancel = client.sent
    assert _sub(cancel) == 'cancel' and cancel['command'] == 'rrext_process'
    if form == 'submit by name':
        assert request['command'] == 'rrext_submit'
        assert cancel['arguments'] == {'subcommand': 'cancel', 'requestSeq': request['seq']}
    else:
        assert _sub(request) == 'process'
        assert cancel['arguments'] == {'subcommand': 'cancel', 'requestSeq': request['seq'], 'token': TOKEN}


def test_a_task_cancelled_after_its_signal_cancel_sends_no_second_cancel():
    gate = {}
    client = _client(_unanswered_server(lambda: gate['cancel']))

    async def main():
        # The signal's cancel is out, its answer held, when the caller's task is cancelled
        gate['cancel'] = asyncio.get_running_loop().create_future()
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        signal.set()
        await _flush()
        assert [_sub(message) for message in client.sent] == ['process', 'cancel']
        call.cancel()
        # Raised at once: the cancel's answer is still held
        with pytest.raises(asyncio.CancelledError):
            await call
        gate['cancel'].set_result(None)
        await _flush()

    _run(main())
    assert [_sub(message) for message in client.sent] == ['process', 'cancel']


# ---- chat() uploading attachments ---------------------------------------------------------


def test_signal_set_during_an_upload_starts_no_further_upload_and_sends_nothing():
    from rocketride.schema.question import ImageItem, MediaValue

    async def answer(message):
        return {'success': True, 'body': {}}

    client = _client(answer)
    uploads = []
    state = {}

    async def fs_upload(path, file):
        uploads.append(path)
        if len(uploads) == 1:
            await state['first']
        return {'path': path, 'size': 3}

    client.fs_upload = fs_upload
    question = _plain_question()
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', data='AAEC')))
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', data='AwQF')))

    async def main():
        state['first'] = asyncio.get_running_loop().create_future()
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.chat(name='acme.vision', question=question, signal=signal))
        await _flush()
        assert len(uploads) == 1
        signal.set()
        state['first'].set_result(None)
        with pytest.raises(PipeException) as err:
            await call
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    assert len(uploads) == 1
    assert client.sent == []


# ---- the pipe path ------------------------------------------------------------------------


def _pipe_server(open_gate=None, cancel_gate=None):
    """
    A server without one-frame requests: the write stays out until the pipe's cancel arrives, and
    then fails ``TASK_CANCELLED``; the close answers as a cancelled pipe's does.

    Args:
        open_gate: A zero-argument callable giving an awaitable the open waits on, or None.
        cancel_gate: A zero-argument callable giving an awaitable the cancel's answer waits on (the
            cancel lands at once), or None.
    """
    state = {'cancelled': False}

    async def answer(message):
        if 'write' not in state:
            state['write'] = asyncio.get_running_loop().create_future()
        subcommand = _sub(message)
        if subcommand == 'open':
            if open_gate is not None:
                await open_gate()
            return {'success': True, 'body': {'pipeId': 7, 'traceId': '1.2.9'}}
        if subcommand == 'write':
            # A pipe already cancelled fails its next write at once
            if state['cancelled']:
                return CANCELLED
            return await state['write']
        if subcommand == 'cancel':
            state['cancelled'] = True
            if not state['write'].done():
                state['write'].set_result(CANCELLED)
            if cancel_gate is not None:
                await cancel_gate()
            return {'success': True, 'body': {'pipeId': 7, 'cancelled': True}}
        if subcommand == 'close':
            return CANCELLED if state['cancelled'] else {'success': True, 'body': {'answers': ['done']}}
        return {'success': True, 'body': {}}

    return answer


def test_pipe_path_set_during_the_write_cancels_the_pipe_once_and_ends_task_cancelled():
    client = _client(_pipe_server(), features=())

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        assert len(_frames(client, 'write')) == 1
        signal.set()
        with pytest.raises(PipeException) as err:
            await call
        # The close that releases the pipe goes on a task of its own, once the loop runs
        await _flush()
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    assert [_sub(message) for message in client.sent] == ['open', 'write', 'cancel', 'close']
    cancel = _frames(client, 'cancel')[0]['arguments']
    assert cancel['pipeId'] == 7 and cancel['traceId'] == '1.2.9'
    assert 'requestSeq' not in cancel


def test_pipe_path_set_while_the_open_is_out_writes_nothing_and_ends_once_the_cancel_has_answered():
    gate = {}

    def open_gate():
        return gate['open']

    def cancel_gate():
        return gate['cancel']

    client = _client(_pipe_server(open_gate, cancel_gate), features=())

    async def main():
        loop = asyncio.get_running_loop()
        gate['open'] = loop.create_future()
        gate['cancel'] = loop.create_future()
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        signal.set()
        await _flush()
        # No pipe to name yet: nothing but the open has gone
        assert [_sub(message) for message in client.sent] == ['open']
        gate['open'].set_result(None)
        await _flush()
        # The cancel has gone and its answer is held: the call waits for it, and no data went
        assert not call.done()
        assert [_sub(message) for message in client.sent] == ['open', 'cancel']
        # The cancel answers: the call ends, and the close that releases the pipe goes
        gate['cancel'].set_result(None)
        await _flush()
        assert call.done()
        with pytest.raises(PipeException) as err:
            call.result()
        return err.value

    assert _run(main()).code == 'TASK_CANCELLED'
    assert [_sub(message) for message in client.sent] == ['open', 'cancel', 'close']


def _slow_write_server(cancel_gate):
    """
    A server without one-frame requests whose write stays out after an accepted cancel (a node finishing its step).

    Args:
        cancel_gate: A zero-argument callable giving an awaitable every cancel's answer waits on.

    Returns:
        ``answer`` for ``_client``.
    """

    async def answer(message):
        subcommand = _sub(message)
        if subcommand == 'open':
            return {'success': True, 'body': {'pipeId': 7, 'traceId': '1.2.9'}}
        if subcommand == 'write':
            # Held for good: the call's own task is what the client cancels
            await asyncio.get_running_loop().create_future()
        if subcommand == 'cancel':
            await cancel_gate()
            return {'success': True, 'body': {'pipeId': 7, 'cancelled': True}}
        if subcommand == 'close':
            return CANCELLED
        return {'success': True, 'body': {}}

    return answer


@pytest.mark.parametrize('with_signal', [False, True], ids=['no signal', 'a signal never set'])
def test_pipe_path_a_task_cancelled_while_the_close_is_out_cancels_the_pipe(with_signal):
    async def answer(message):
        subcommand = _sub(message)
        if subcommand == 'open':
            return {'success': True, 'body': {'pipeId': 7, 'traceId': '1.2.9'}}
        if subcommand == 'close':
            # Held: the server is still finishing the object when the caller gives up
            await asyncio.get_running_loop().create_future()
        return {'success': True, 'body': {}}

    client = _client(answer, features=())

    async def main():
        signal = asyncio.Event() if with_signal else None
        call = asyncio.ensure_future(client.send(TOKEN, 'hello', signal=signal))
        await _flush()
        assert [_sub(message) for message in client.sent] == ['open', 'write', 'close']
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await _flush()

    _run(main())
    # The close went for nobody: the pipe's request is cancelled, so the server finishes nothing
    assert [_sub(message) for message in client.sent] == ['open', 'write', 'close', 'cancel']


@pytest.mark.parametrize('same_pass', [False, True], ids=['task cancelled later', 'task cancelled in the same pass'])
def test_pipe_path_a_signal_and_then_a_task_cancel_send_one_cancel(same_pass):
    gate = {}
    client = _client(_slow_write_server(lambda: gate['cancel']), features=())

    async def main():
        gate['cancel'] = asyncio.get_running_loop().create_future()
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', signal=signal))
        await _flush()
        assert [_sub(message) for message in client.sent] == ['open', 'write']
        signal.set()
        if not same_pass:
            # The signal's cancel goes; the write is still out, and then the caller gives up on it
            await _flush()
            assert [_sub(message) for message in client.sent] == ['open', 'write', 'cancel']
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await _flush()
        # Whichever cancel was seen first, one goes, and the close waits for its answer
        assert [_sub(message) for message in client.sent] == ['open', 'write', 'cancel']
        gate['cancel'].set_result(None)
        await _flush()

    _run(main())
    # One cancel of the pipe, then the close that releases it
    assert [_sub(message) for message in client.sent] == ['open', 'write', 'cancel', 'close']


# ---- the watch on the signal ends with the call -------------------------------------------


def test_the_watch_ends_on_success_and_on_failure_so_a_reused_event_cancels_nothing():
    state = {'fail': False}

    async def answer(message):
        if _sub(message) != 'process':
            return {'success': True, 'body': {}}
        if state['fail']:
            return {'success': False, 'message': 'pipeline failed'}
        return {'success': True, 'body': {'answers': ['ok']}}

    client = _client(answer)

    async def main():
        signal = asyncio.Event()
        await client.submit(token=TOKEN, data='one', signal=signal)
        state['fail'] = True
        with pytest.raises(PipeException):
            await client.submit(token=TOKEN, data='two', signal=signal)
        await _flush()
        # Nothing of either call is left watching the event
        assert asyncio.all_tasks() == {asyncio.current_task()}
        signal.set()
        await _flush()

    _run(main())
    assert _frames(client, 'cancel') == []


def test_the_watch_ends_on_the_pipe_path_too():
    async def answer(message):
        if _sub(message) == 'open':
            return {'success': True, 'body': {'pipeId': 7}}
        if _sub(message) == 'close':
            return {'success': True, 'body': {'answers': ['ok']}}
        return {'success': True, 'body': {}}

    client = _client(answer, features=())

    async def main():
        signal = asyncio.Event()
        result = await client.submit(token=TOKEN, data='one', signal=signal)
        await _flush()
        assert asyncio.all_tasks() == {asyncio.current_task()}
        signal.set()
        await _flush()
        return result

    assert _run(main()) == {'answers': ['ok']}
    assert _frames(client, 'cancel') == []


# ---- what a cancelled call leaves behind --------------------------------------------------


@pytest.mark.parametrize('path', ['one-frame', 'pipe'])
def test_a_cancelled_call_releases_its_sse_callback_at_once(path):
    async def answer(message):
        subcommand = _sub(message)
        if subcommand == 'open':
            return {'success': True, 'body': {'pipeId': 7, 'traceId': '1.2.9'}}
        if subcommand in ('process', 'write', 'close'):
            # Held: neither the request nor the close that releases the pipe answers while the test looks
            await asyncio.get_running_loop().create_future()
        return {'success': True, 'body': {'cancelled': True}}

    client = _client(answer, features=('process',) if path == 'one-frame' else ())

    async def on_sse(kind, data):
        """The call's SSE callback; never reached here."""

    async def main():
        signal = asyncio.Event()
        call = asyncio.ensure_future(client.submit(token=TOKEN, data='hello', on_sse=on_sse, signal=signal))
        await _flush()
        assert client._sse_request_callbacks or client._sse_pipe_callbacks
        signal.set()
        with pytest.raises(PipeException):
            await call
        await _flush()
        # Ended cancelled, its request and its close still out: nothing of the call is listening
        return dict(client._sse_request_callbacks), dict(client._sse_pipe_callbacks)

    assert _run(main()) == ({}, {})


def test_pipe_path_a_task_cancelled_while_the_open_is_out_releases_the_pipe_once_the_open_answers():
    gate = {}

    async def answer(message):
        subcommand = _sub(message)
        if subcommand == 'open':
            # The server answers the open whatever the client does meanwhile
            await asyncio.shield(gate['open'])
            return {'success': True, 'body': {'pipeId': 7, 'traceId': '1.2.9'}}
        if subcommand == 'close':
            return CANCELLED
        return {'success': True, 'body': {'cancelled': True}}

    client = _client(answer, features=())

    async def main():
        gate['open'] = asyncio.get_running_loop().create_future()
        call = asyncio.ensure_future(client.send(TOKEN, 'hello'))
        await _flush()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert [_sub(message) for message in client.sent] == ['open']
        # The open answers after the caller has gone: the pipe it opened is cancelled, then closed
        gate['open'].set_result(None)
        await _flush()

    _run(main())
    assert [_sub(message) for message in client.sent] == ['open', 'cancel', 'close']
