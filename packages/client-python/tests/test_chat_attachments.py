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
Media in a question, on the client's side of the wire (no server).

- ``fs_upload()`` writes a file in chunks of at most ``STREAM_CHUNK`` bytes on one write handle
  and commits it; a failed write discards the handle instead of committing it;
- ``submit()`` takes the token of a running pipeline and sends to it as ``send()`` does;
- ``chat()`` sends exactly the request ``submit()`` sends for the same question built by hand, by
  token and by name, with a per-call model;
- every attachment of a question, and of its history, is uploaded to ``.tmp/`` and sent by path,
  with no inline ``data`` left in what goes out.

The TypeScript client's ``chat-attachments.test.ts`` holds the same cases.
"""

import asyncio
import base64
import copy
import io
import json
import os
import re

import pytest

from rocketride import RocketRideClient
from rocketride.core.constants import STREAM_CHUNK
from rocketride.core.exceptions import CommandException
from rocketride.mixins import store as store_module
from rocketride.schema import AudioItem, ImageItem, MediaValue, Question, QuestionHistory, TextItem, VideoItem

CONTROL_ID = '=control/' + '1234abcd' * 4

#: The stamps a name call's ``rrext_submit`` answers with
STAMPS = {
    'token': CONTROL_ID,
    'address': 'acme.vision.chat_1',
    'resolved': '@me',
    'engineKey': 'k',
    'converged': 'none',
    'ignored': [],
}


def _client(features=('process',), refuse=None):
    """
    A client whose requests are recorded and answered here, with no transport.

    Args:
        features: What the server named at login (``process``: one-frame requests).
        refuse: A store subcommand to refuse (``fs_write`` ...).
    """
    client = RocketRideClient(uri='http://localhost:1', auth='key')
    client._connect_result = {'serverFeatures': list(features)}
    client.sent = []
    handles = iter(range(1, 1000))

    async def request(message, timeout=None):
        client.sent.append(message)
        arguments = message.get('arguments') or {}
        if message['command'] == 'rrext_store':
            if arguments.get('subcommand') == refuse:
                return {'success': False, 'message': f'{refuse} refused'}
            if arguments['subcommand'] == 'fs_open':
                return {'success': True, 'body': {'handle': f'h{next(handles)}'}}
            if arguments['subcommand'] == 'fs_write':
                return {'success': True, 'body': {'bytesWritten': len(arguments['data'])}}
            return {'success': True, 'body': {}}
        if message['command'] == 'rrext_submit':
            return {'success': True, 'body': {**STAMPS, 'answers': ['by name']}}
        return {'success': True, 'body': {'pipeId': 7, 'answers': ['by token']}}

    client.request = request
    return client


def _store_calls(client):
    """The store requests that were sent, as their arguments."""
    return [message['arguments'] for message in client.sent if message['command'] == 'rrext_store']


def _bytes(count):
    """``count`` bytes counting up, so a chunk out of place shows."""
    return bytes(i % 251 for i in range(count))


def _run(coro):
    return asyncio.run(coro)


def _plain_question():
    """A question built by hand, with nothing to upload."""
    question = Question()
    question.addQuestion('What is in this picture?')
    return question


# ---- fs_upload ---------------------------------------------------------------------------


def test_upload_splits_bytes_into_writes_of_at_most_stream_chunk_and_commits_once():
    client = _client()
    payload = _bytes(STREAM_CHUNK * 2 + 17)

    stored = _run(client.fs_upload('.tmp/a.bin', payload))

    calls = _store_calls(client)
    assert [call['subcommand'] for call in calls] == ['fs_open', 'fs_write', 'fs_write', 'fs_write', 'fs_close']
    assert calls[0]['path'] == '.tmp/a.bin' and calls[0]['mode'] == 'w'
    writes = [call['data'] for call in calls if call['subcommand'] == 'fs_write']
    assert [len(write) for write in writes] == [STREAM_CHUNK, STREAM_CHUNK, 17]
    assert b''.join(writes) == payload
    assert calls[4] == {'subcommand': 'fs_close', 'handle': 'h1', 'mode': 'w'}
    assert stored == {'path': '.tmp/a.bin', 'size': len(payload)}


def test_upload_reads_a_binary_file_object_and_a_local_path(tmp_path):
    payload = _bytes(STREAM_CHUNK + 5)
    local = tmp_path / 'photo.png'
    local.write_bytes(payload)

    for source in (io.BytesIO(payload), str(local), local):
        client = _client()
        stored = _run(client.fs_upload('.tmp/b.png', source))
        writes = [call['data'] for call in _store_calls(client) if call['subcommand'] == 'fs_write']
        assert [len(write) for write in writes] == [STREAM_CHUNK, 5]
        assert b''.join(writes) == payload and stored['size'] == len(payload)


def test_upload_discards_the_handle_when_a_write_fails_and_never_commits_it():
    client = _client(refuse='fs_write')

    with pytest.raises(CommandException):
        _run(client.fs_upload('.tmp/d.bin', _bytes(10)))

    calls = _store_calls(client)
    assert [call['subcommand'] for call in calls] == ['fs_open', 'fs_write', 'fs_close']
    assert calls[2] == {'subcommand': 'fs_close', 'handle': 'h1', 'mode': 'w', 'discard': True}


def test_upload_discards_the_handle_when_the_caller_cancels_it_during_a_write():
    client = _client()
    answer = client.request
    held = {}

    async def request(message, timeout=None):
        # The write stays out until the caller's task is cancelled
        if (message.get('arguments') or {}).get('subcommand') == 'fs_write':
            client.sent.append(message)
            held['write'] = asyncio.get_running_loop().create_future()
            return await held['write']
        return await answer(message, timeout)

    client.request = request

    async def main():
        upload = asyncio.ensure_future(client.fs_upload('.tmp/c.bin', _bytes(10)))
        for _ in range(20):
            await asyncio.sleep(0)
        upload.cancel()
        with pytest.raises(asyncio.CancelledError):
            await upload
        for _ in range(20):
            await asyncio.sleep(0)

    _run(main())
    calls = _store_calls(client)
    assert [call['subcommand'] for call in calls] == ['fs_open', 'fs_write', 'fs_close']
    assert calls[2] == {'subcommand': 'fs_close', 'handle': 'h1', 'mode': 'w', 'discard': True}


def test_upload_opens_no_handle_for_a_local_path_that_cannot_be_read(tmp_path):
    client = _client()

    with pytest.raises(FileNotFoundError):
        _run(client.fs_upload('.tmp/e.png', str(tmp_path / 'missing.png')))
    assert _store_calls(client) == []


def test_upload_refuses_a_text_file_object():
    client = _client()

    with pytest.raises(TypeError, match='binary mode'):
        _run(client.fs_upload('.tmp/f.txt', io.StringIO('text')))
    assert _store_calls(client) == []


# ---- submit() by token -------------------------------------------------------------------


def test_submit_by_token_sends_in_one_process_frame_as_send_does():
    client = _client()

    result = _run(client.submit(token=CONTROL_ID, data='hello', params={'model': 'gpt-5'}, pipeline_trace_level='full'))

    assert len(client.sent) == 1
    message = client.sent[0]
    arguments = message['arguments']
    # The Python client's DAP request carries the token inside its arguments (``build_request``)
    assert message['command'] == 'rrext_process' and arguments['token'] == CONTROL_ID
    assert arguments['subcommand'] == 'process' and arguments['mimeType'] == 'text/plain'
    assert arguments['params'] == {'model': 'gpt-5'} and arguments['pipelineTraceLevel'] == 'full'
    assert arguments['object']['size'] == 5 and arguments['data'] == b'hello'
    # The close body alone: nothing was resolved, so there are no stamps
    assert result == {'pipeId': 7, 'answers': ['by token']}


def test_submit_by_token_streams_through_a_pipe_to_a_server_without_one_frame_requests():
    client = _client(features=())

    _run(client.submit(token=CONTROL_ID, data='hello'))

    assert [message['arguments']['subcommand'] for message in client.sent] == ['open', 'write', 'close']
    assert all(message['arguments']['token'] == CONTROL_ID for message in client.sent)


def test_submit_by_token_refuses_what_does_not_apply_and_a_call_with_no_data():
    client = _client()

    with pytest.raises(ValueError, match='takes no source'):
        _run(client.submit(token=CONTROL_ID, data='x', source='chat_2'))
    with pytest.raises(ValueError, match='needs data'):
        _run(client.submit(token=CONTROL_ID))
    with pytest.raises(ValueError, match='exactly one of name, pipeline, filepath or app'):
        _run(client.submit(token=CONTROL_ID, name='acme.vision', data='x'))
    assert client.sent == []


# ---- chat() sends what submit() sends ----------------------------------------------------


def test_chat_by_token_sends_the_request_submit_sends_for_the_question_by_hand():
    via_chat = _client()
    chat_result = _run(via_chat.chat(token=CONTROL_ID, question=_plain_question()))

    via_submit = _client()
    submit_result = _run(
        via_submit.submit(
            token=CONTROL_ID,
            data=bytes(_plain_question().model_dump_json(), 'utf-8'),
            objinfo={'name': 'Question 1'},
            mimetype='application/rocketride-question',
        )
    )

    assert via_chat.sent == via_submit.sent
    assert via_chat.sent[0]['arguments']['mimeType'] == 'application/rocketride-question'
    assert chat_result == submit_result


def test_chat_by_name_with_a_per_call_model_sends_the_same_rrext_submit_with_the_stamps():
    via_chat = _client()
    chat_result = _run(via_chat.chat(name='acme.vision', question=_plain_question(), params={'model': 'gpt-5'}))

    via_submit = _client()
    _run(
        via_submit.submit(
            name='acme.vision',
            params={'model': 'gpt-5'},
            data=bytes(_plain_question().model_dump_json(), 'utf-8'),
            objinfo={'name': 'Question 1'},
            mimetype='application/rocketride-question',
        )
    )

    assert via_chat.sent == via_submit.sent
    message = via_chat.sent[0]
    assert message['command'] == 'rrext_submit'
    assert message['arguments']['name'] == 'acme.vision' and message['arguments']['params'] == {'model': 'gpt-5'}
    assert message['arguments']['mimetype'] == 'application/rocketride-question'
    assert chat_result['token'] == CONTROL_ID and chat_result['answers'] == ['by name']


def test_chat_by_token_goes_through_a_pipe_to_a_server_without_one_frame_requests():
    client = _client(features=())

    result = _run(client.chat(token=CONTROL_ID, question=_plain_question()))

    assert [message['arguments']['subcommand'] for message in client.sent] == ['open', 'write', 'close']
    assert client.sent[0]['arguments']['mimeType'] == 'application/rocketride-question'
    assert result == {'pipeId': 7, 'answers': ['by token']}


def test_chat_refuses_both_a_token_and_a_name_and_neither():
    client = _client()

    with pytest.raises(ValueError, match='exactly one of token or name'):
        _run(client.chat(token=CONTROL_ID, name='acme.vision', question=_plain_question()))
    with pytest.raises(ValueError, match='exactly one of token or name'):
        _run(client.chat(question=_plain_question()))
    assert client.sent == []


# ---- attachments -------------------------------------------------------------------------


def _question_with_media(tmp_path):
    """A question with an image from bytes, a video from a path, and a history entry holding inline audio."""
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_bytes(20))
    question = Question()
    question.addQuestion('Describe these')
    question.addItem(TextItem(value='Describe these'))
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', file=_bytes(10))))
    question.addItem(VideoItem(value=MediaValue(mimeType='video/mp4', file=video)))
    question.addItem(ImageItem(value=MediaValue(mimeType='image/jpeg', path='.tmp/already.jpg')))
    question.addHistory(QuestionHistory(role='user', content='plain text history stays as it is'))
    audio = base64.b64encode(_bytes(30)).decode('ascii')
    question.addHistory(
        QuestionHistory(role='user', content=[AudioItem(value=MediaValue(mimeType='audio/mpeg', data=audio))])
    )
    return question


def test_attachments_are_uploaded_to_tmp_and_replaced_by_mimetype_and_path(tmp_path):
    client = _client()
    question = _question_with_media(tmp_path)

    _run(client.chat(token=CONTROL_ID, question=question))

    # Three uploads, in the order the question holds them, each committed
    opens = [call['path'] for call in _store_calls(client) if call['subcommand'] == 'fs_open']
    assert len(opens) == 3 and len(set(opens)) == 3
    # .tmp's one layout: a random id with the type's extension, directly in the folder
    assert re.fullmatch(r'\.tmp/[0-9a-f]{32}\.png', opens[0])
    assert re.fullmatch(r'\.tmp/[0-9a-f]{32}\.mp4', opens[1])
    assert re.fullmatch(r'\.tmp/[0-9a-f]{32}\.mp3', opens[2])

    # The question itself now holds the paths, so a second send uploads nothing again
    assert question.items[1].value.model_dump() == {'mimeType': 'image/png', 'path': opens[0]}
    assert question.items[2].value.model_dump() == {'mimeType': 'video/mp4', 'path': opens[1]}
    assert question.items[3].value.model_dump() == {'mimeType': 'image/jpeg', 'path': '.tmp/already.jpg'}
    assert question.history[1].content[0].value.model_dump() == {'mimeType': 'audio/mpeg', 'path': opens[2]}
    assert question.history[0].content == 'plain text history stays as it is'


def test_no_inline_media_goes_out(tmp_path):
    client = _client()

    _run(client.chat(token=CONTROL_ID, question=_question_with_media(tmp_path)))

    message = next(m for m in client.sent if m['command'] == 'rrext_process')
    text = message['arguments']['data'].decode('utf-8')
    assert '"data"' not in text and '"file"' not in text
    wire = json.loads(text)
    media = [item for item in wire['items'] + wire['history'][1]['content'] if item['type'] != 'text']
    assert len(media) == 4
    assert all(sorted(item['value']) == ['mimeType', 'path'] for item in media)


def test_resolve_attachments_runs_on_the_wire_form_a_caller_builds_by_hand():
    client = _client()
    inline = 'data:image/webp;base64,' + base64.b64encode(_bytes(4)).decode('ascii')
    wire = {'items': [{'type': 'image', 'value': {'mimeType': 'image/webp', 'data': inline}}], 'history': []}

    _run(client.resolve_attachments(wire))

    calls = _store_calls(client)
    opened = next(call for call in calls if call['subcommand'] == 'fs_open')
    assert opened['path'].endswith('.webp')
    assert wire['items'][0]['value'] == {'mimeType': 'image/webp', 'path': opened['path']}
    assert next(call for call in calls if call['subcommand'] == 'fs_write')['data'] == _bytes(4)


def _string_file_cases():
    """The shared fixture's string-file cases (``answer_items.json``, ``stringFile``)."""
    with open(os.path.join(os.path.dirname(__file__), 'fixtures', 'answer_items.json'), encoding='utf-8') as handle:
        return json.load(handle)['stringFile']


STRING_FILE = _string_file_cases()


def _opened_paths(monkeypatch):
    """Record every local path the upload's chunk reader opens; the open itself is the real one."""
    opened = []

    def recording_open(file, *args, **kwargs):
        opened.append(os.fspath(file))
        return open(file, *args, **kwargs)

    monkeypatch.setattr(store_module, 'open', recording_open, raising=False)
    return opened


@pytest.mark.parametrize('where', ['items', 'history'])
@pytest.mark.parametrize('case', STRING_FILE['cases'], ids=lambda case: case['name'])
def test_resolve_attachments_refuses_a_string_file_in_a_wire_dict_and_reads_nothing(case, where, tmp_path, monkeypatch):
    # The dict's string file is never opened, and nothing is uploaded to .tmp
    local = tmp_path / 'secret.txt'
    local.write_bytes(b'not for upload')
    item = copy.deepcopy(case['item'])
    item['value']['file'] = str(local)
    wire = {'items': [item], 'history': []} if where == 'items' else {'history': [{'role': 'user', 'content': [item]}]}
    opened = _opened_paths(monkeypatch)
    client = _client()

    with pytest.raises(ValueError, match=STRING_FILE['rule']):
        _run(client.resolve_attachments(wire))

    assert opened == [] and _store_calls(client) == []
    assert item['value']['file'] == str(local)


def test_a_string_file_set_on_a_built_value_is_refused_when_sent(tmp_path, monkeypatch):
    # A model value changed after it was built is checked again when sent, so its string path never reaches the upload
    local = tmp_path / 'secret.txt'
    local.write_bytes(b'not for upload')
    question = _plain_question()
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', file=b'\x89PNG')))
    question.items[0].value.file = str(local)
    opened = _opened_paths(monkeypatch)
    client = _client()

    with pytest.raises(ValueError, match=STRING_FILE['rule']):
        _run(client.chat(token=CONTROL_ID, question=question))

    assert opened == [] and client.sent == []


@pytest.mark.parametrize('kind', ['Path', 'bytes', 'open file'])
def test_a_path_bytes_or_an_open_file_still_attaches_its_bytes(kind, tmp_path):
    local = tmp_path / 'photo.png'
    payload = _bytes(STREAM_CHUNK + 3)
    local.write_bytes(payload)
    client = _client()
    with open(local, 'rb') as handle:
        source = {'Path': local, 'bytes': payload, 'open file': handle}[kind]
        question = _plain_question()
        question.addItem({'type': 'image', 'value': {'mimeType': 'image/png', 'file': source}})

        _run(client.chat(token=CONTROL_ID, question=question))

    writes = [call['data'] for call in _store_calls(client) if call['subcommand'] == 'fs_write']
    assert b''.join(writes) == payload
    assert question.items[0].value.model_dump()['path'].startswith('.tmp/')


def test_nothing_is_sent_when_an_upload_fails(tmp_path):
    client = _client(refuse='fs_write')

    with pytest.raises(CommandException):
        _run(client.chat(token=CONTROL_ID, question=_question_with_media(tmp_path)))
    assert not any(m['command'] in ('rrext_process', 'rrext_submit') for m in client.sent)
