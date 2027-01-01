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
Unit tests for a question with media on the HTTP door (``/task/data``, ``/webhook``).

- A form with ONE part marked ``application/rocketride-question`` is one
  question: each image, audio or video file is stored in the caller's
  ``.tmp`` (in chunks, through one write handle) and attached as a media item
  by path, in the order sent, before the one pipe opens.
- A form with no question part runs each part as its own object;
  two question parts are refused.
- A raw image body still goes down the image lane.
- A JSON question with inline media reaches the pipeline by path: the body
  goes through the data connection's questions lane, where it is stored.
- A request that fails before its pipe opens leaves none of its files.

The client is a stand-in: its pipes record what was sent, and its file calls
(``fs_open``, ``fs_write``, ``fs_close``, ``fs_delete``) record what was
stored and removed.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import Headers, UploadFile
from starlette.requests import ClientDisconnect

from ai.modules.data import question_media
from ai.modules.data.data_conn import DataConn, DataConnPipe
from ai.modules.task_http import task_data as task_data_mod
from ai.modules.task_http.body import FormField
from ai.modules.task_http.task_data import RequestProcessing

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

QUESTION_TYPE = 'application/rocketride-question'


class _Pipe:
    """A pipe that records what was written to it and answers its close with a canned result."""

    def __init__(self, on_write=None):
        """
        Start with nothing written.

        Args:
            on_write: Called with each write's bytes, as the engine would take them.
        """
        self.pipe_id = 'pipe-1'
        self.writes = []
        self.calls = []
        self._on_write = on_write

    async def write(self, chunk):
        """Record one write."""
        self.writes.append(bytes(chunk))
        self.calls.append('write')
        if self._on_write is not None:
            self._on_write(bytes(chunk))

    async def _write_part(self, chunk, last):
        """Record one piece of a streamed write."""
        if chunk:
            await self.write(chunk)

    async def close(self):
        """Answer the close."""
        self.calls.append('close')
        return {'data': b'ok'}

    async def cancel(self):
        """Record a cancel."""
        self.calls.append('cancel')


class _PipeCM:
    """The SDK's pipe context manager: yields the pipe, closes it on the way out unless the block did."""

    def __init__(self, pipe):
        """Hold the pipe."""
        self._pipe = pipe

    async def __aenter__(self):
        """Yield the pipe."""
        return self._pipe

    async def __aexit__(self, exc_type, exc, tb):
        """Close the pipe unless the block already did."""
        if 'close' not in self._pipe.calls:
            await self._pipe.close()
        return None


class _Request:
    """An HTTP request as the door reads it: a form read whole, or a raw body; and a caller who stays connected."""

    def __init__(self, *, fields=(), chunks=(), content_type='multipart/form-data; boundary=x', account=None):
        """
        Describe the request.

        Args:
            fields: The form's ``(name, value)`` parts, in order.
            chunks: A raw body, chunk by chunk.
            content_type: The request's Content-Type.
            account: The caller's account (``request.state.account``); None for a stand-in with none.
        """
        self.headers = {'Content-Type': content_type}
        self._chunks = list(chunks)
        if self._chunks:
            self.headers['Content-Length'] = str(sum(map(len, self._chunks)))
        self._fields = list(fields)
        self.state = SimpleNamespace()
        if account is not None:
            self.state.account = account

    async def stream(self):
        """The raw body, then its end."""
        for chunk in self._chunks:
            yield chunk
        yield b''

    async def form(self):
        """The form, as the parser hands it over."""
        return SimpleNamespace(multi_items=lambda: list(self._fields))

    async def receive(self):
        """A caller who stays connected sends nothing more."""
        await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def _stand_ins(monkeypatch):
    """The stand-in request hands its form over whole, and objects are plain records."""
    monkeypatch.setattr(task_data_mod, 'read_form', lambda request: request.form())
    monkeypatch.setattr(
        task_data_mod,
        'getObject',
        lambda filename=None: SimpleNamespace(
            objectId='oid', size=None, storeSize=None, toDict=lambda: {'objectId': 'oid'}
        ),
    )


def _client(pipes=None, *, fail_open_on=0):
    """
    A client stand-in: pipes for the opens, and a file store that records what is stored and removed.

    Args:
        pipes: The pipes the opens hand out, in order; one fresh pipe when None.
        fail_open_on: The 1-based ``fs_open`` the store refuses; 0 for none.

    Returns:
        The client; ``client.files`` maps each committed path to its bytes, ``client.chunks`` each path to its writes.
    """
    client = MagicMock()
    client.debug_message = MagicMock()
    pipes = list(pipes) if pipes is not None else [_Pipe()]
    client.pipe = AsyncMock(side_effect=[_PipeCM(pipe) for pipe in pipes])
    client.files, client.chunks, handles = {}, {}, {}
    opened = []

    async def fs_open(path, mode='r'):
        opened.append(path)
        if len(opened) == fail_open_on:
            raise RuntimeError('STORE_FULL: the store refused the write')
        handle = f'h{len(opened)}'
        handles[handle] = path
        client.chunks[path] = []
        return {'handle': handle}

    async def fs_write(handle, data):
        client.chunks[handles[handle]].append(bytes(data))
        return len(data)

    async def fs_close(handle, mode='r', *, discard=False):
        path = handles.pop(handle)
        if not discard:
            client.files[path] = b''.join(client.chunks[path])

    async def fs_delete(path):
        client.files.pop(path, None)

    client.fs_open = AsyncMock(side_effect=fs_open)
    client.fs_write = AsyncMock(side_effect=fs_write)
    client.fs_close = AsyncMock(side_effect=fs_close)
    client.fs_delete = AsyncMock(side_effect=fs_delete)
    return client


def _upload(content, filename, content_type):
    """A form part with a filename, as the parser keeps it."""
    headers = Headers({'content-type': content_type}) if content_type else Headers({})
    return UploadFile(io.BytesIO(content), filename=filename, headers=headers, size=len(content))


def _question_part(**fields):
    """The question part: a field without a filename, marked as a question."""
    body = json.dumps({'questions': [{'text': 'What changed?'}], **fields}).encode('utf-8')
    return FormField(body, QUESTION_TYPE)


def _sent_question(pipe):
    """The question the one pipe was given, as JSON."""
    return json.loads(b''.join(pipe.writes).decode('utf-8'))


# ---------------------------------------------------------------------------
# A question part with files: one question
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_question_part_and_two_files_run_as_one_question_with_the_files_in_order():
    """One pipe, one object: the files are stored in .tmp and attached by path in the order the parts were sent."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('question', _question_part()),
            ('before', _upload(b'first picture', 'before.png', 'image/png')),
            ('after', _upload(b'second picture', 'after.jpg', 'image/jpeg')),
        ]
    )

    results = await asyncio.wait_for(proc._processMultipart(request), 5)

    # One object, under the question part's key, on one pipe opened as a question
    assert results.objectsRequested == 1 and list(results.objects) == ['question']
    assert results.objects['question']['status'] == 'OK'
    client.pipe.assert_awaited_once()
    assert client.pipe.await_args.args[2] == QUESTION_TYPE

    # Both files stored in the caller's .tmp, under names of their own, with their bytes
    first, second = [call.args[0] for call in client.fs_open.await_args_list]
    assert first.startswith('.tmp/') and first.endswith('.png')
    assert second.startswith('.tmp/') and second.endswith('.jpg')
    assert client.files == {first: b'first picture', second: b'second picture'}

    # The question carries them as media items by path, in order, and its own text as sent
    sent = _sent_question(pipe)
    assert [entry['text'] for entry in sent['questions']] == ['What changed?']
    assert sent['items'] == [
        {'type': 'image', 'value': {'mimeType': 'image/png', 'path': first}},
        {'type': 'image', 'value': {'mimeType': 'image/jpeg', 'path': second}},
    ]


@pytest.mark.asyncio
async def test_an_attachment_is_written_in_chunks_through_one_handle(monkeypatch):
    """The file goes to the store piece by piece, never as one whole write."""
    monkeypatch.setattr(task_data_mod, 'CONST_HTTP_UNPACK_WRITE_BYTES', 4)
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(fields=[('question', _question_part()), ('clip', _upload(b'0123456789', 'a.mp3', 'audio/mpeg'))])

    await asyncio.wait_for(proc._processMultipart(request), 5)

    (path,) = client.files
    assert client.chunks[path] == [b'0123', b'4567', b'89']
    assert client.fs_open.await_count == 1 and client.fs_close.await_count == 1


@pytest.mark.asyncio
async def test_audio_and_video_attach_as_their_own_kinds():
    """The kind of the item is the kind the file's type names."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('question', _question_part()),
            ('voice', _upload(b'mp3', 'voice.mp3', 'audio/mpeg')),
            ('movie', _upload(b'mp4', 'movie.mp4', 'video/mp4')),
        ]
    )

    await asyncio.wait_for(proc._processMultipart(request), 5)

    assert [item['type'] for item in _sent_question(pipe)['items']] == ['audio', 'video']


@pytest.mark.asyncio
async def test_a_file_part_without_a_type_takes_the_one_its_extension_names():
    """``application/octet-stream`` (or none) beside a .png name: an image/png item."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[('question', _question_part()), ('pic', _upload(b'png', 'pic.PNG', 'application/octet-stream'))]
    )

    await asyncio.wait_for(proc._processMultipart(request), 5)

    assert _sent_question(pipe)['items'][0]['value']['mimeType'] == 'image/png'


@pytest.mark.asyncio
async def test_the_questions_own_items_come_first_and_the_files_after_them():
    """A question part that already holds items keeps them; the files are appended."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('question', _question_part(items=[{'type': 'text', 'value': 'Compare:'}])),
            ('pic', _upload(b'png', 'pic.png', 'image/png')),
        ]
    )

    await asyncio.wait_for(proc._processMultipart(request), 5)

    assert [item['type'] for item in _sent_question(pipe)['items']] == ['text', 'image']


@pytest.mark.asyncio
async def test_a_question_part_alone_is_one_question_and_stores_nothing():
    """No files: the question goes on as sent, on its own pipe."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')

    results = await asyncio.wait_for(proc._processMultipart(_Request(fields=[('q', _question_part())])), 5)

    assert results.objectsRequested == 1
    assert [entry['text'] for entry in _sent_question(pipe)['questions']] == ['What changed?']
    client.fs_open.assert_not_awaited()


# ---------------------------------------------------------------------------
# No question part: each part is its own object. Two: refused
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_form_with_no_question_part_runs_each_part_as_its_own_object():
    """A text field and a file: two pipes, two objects, nothing stored."""
    pipes = [_Pipe(), _Pipe()]
    client = _client(pipes)
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('question', FormField(b'What is this?', 'text/plain')),
            ('pic', _upload(b'png', 'pic.png', 'image/png')),
        ]
    )

    results = await asyncio.wait_for(proc._processMultipart(request), 5)

    assert results.objectsRequested == 2 and set(results.objects) == {'question', 'pic'}
    assert sorted(call.args[2] for call in client.pipe.await_args_list) == ['image/png', 'text/plain']
    client.fs_open.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_question_parts_are_refused_and_nothing_runs():
    """Which question would the files belong to? A 400 naming both, before anything is stored or opened."""
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('one', _question_part()),
            ('two', _question_part()),
            ('pic', _upload(b'png', 'pic.png', 'image/png')),
        ]
    )

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400
    body = json.loads(answer.body)
    assert 'one part marked application/rocketride-question' in body['error']['message']
    assert body['error']['code'] == 'TASK_INVALID_ARGUMENT'
    client.pipe.assert_not_awaited()
    client.fs_open.assert_not_awaited()


# ---------------------------------------------------------------------------
# Parts that do not attach, and callers that cannot store: refused before anything is stored
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'part, said',
    [
        # A file that is not media: it neither attaches nor runs on its own
        (_upload(b'%PDF', 'report.pdf', 'application/pdf'), 'only image, audio and video files attach'),
        # Text beside a question belongs in the question
        (FormField(b'Some notes', 'text/plain'), 'is not a file'),
    ],
)
async def test_a_part_that_is_not_a_media_file_refuses_the_form(part, said):
    """The whole form is refused (400), the good file beside it is not stored, and no pipe opens."""
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[('question', _question_part()), ('pic', _upload(b'png', 'pic.png', 'image/png')), ('other', part)]
    )

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400 and said in json.loads(answer.body)['error']['message']
    client.fs_open.assert_not_awaited()
    client.pipe.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_question_part_that_is_not_a_question_is_refused():
    """Marked a question and not one: a 400 naming the part."""
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[('q', FormField(b'not json', QUESTION_TYPE)), ('pic', _upload(b'p', 'p.png', 'image/png'))]
    )

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400 and '"q" is marked' in json.loads(answer.body)['error']['message']
    client.fs_open.assert_not_awaited()


@pytest.mark.asyncio
async def test_files_with_a_turn_mode_question_are_refused():
    """Items cannot ride a question with messages: refused before anything is stored."""
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    turn = FormField(json.dumps({'messages': [{'role': 'user', 'content': 'hi'}]}).encode('utf-8'), QUESTION_TYPE)
    request = _Request(fields=[('q', turn), ('pic', _upload(b'p', 'p.png', 'image/png'))])

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400 and 'cannot be used with messages' in json.loads(answer.body)['error']['message']
    client.fs_open.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_caller_with_no_user_cannot_attach_files():
    """A credential that names no user has no .tmp: refused in words, nothing stored, no pipe."""
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[('q', _question_part()), ('pic', _upload(b'p', 'p.png', 'image/png'))],
        account=SimpleNamespace(userId=''),
    )

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400 and 'names no user' in json.loads(answer.body)['error']['message']
    client.fs_open.assert_not_awaited()
    client.pipe.assert_not_awaited()


# ---------------------------------------------------------------------------
# Clean-up: a request that fails before its pipe opens leaves no files
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_later_file_too_large_removes_the_earlier_one_and_answers_413(monkeypatch):
    """The second file passes the limit: the first, already stored, is removed; no pipe opens."""
    monkeypatch.setattr(task_data_mod, 'ATTACHMENT_MAX_BYTES', 8)
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('q', _question_part()),
            ('small', _upload(b'small', 'small.png', 'image/png')),
            ('large', _upload(b'far too large', 'large.png', 'image/png')),
        ]
    )

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 413
    assert client.files == {} and client.fs_delete.await_count == 1
    client.pipe.assert_not_awaited()


#: The question part's own limit, 4 MiB, as the CHANGELOG and the webhook page give it.
QUESTION_PART_LIMIT = 4 * 1024 * 1024


def _question_of_size(size):
    """A question's JSON of exactly ``size`` bytes: one question whose text pads it."""
    shell = b'{"questions":[{"text":""}]}'
    return shell[:-4] + b'x' * (size - len(shell)) + shell[-4:]


def _parses(monkeypatch):
    """Record each parse of a question part (the thread it ran on), and parse it as the door does."""
    parses = []
    parse = task_data_mod.Question.model_validate_json

    def recorded(cls, data):
        parses.append(threading.get_ident())
        return parse(data)

    monkeypatch.setattr(task_data_mod.Question, 'model_validate_json', classmethod(recorded))
    return parses


def _dumps(monkeypatch):
    """Record each serialization of a question (the thread it ran on), and serialize it as the door does."""
    dumps = []
    dump = task_data_mod.Question.model_dump_json

    def recorded(self, *args, **kwargs):
        dumps.append(threading.get_ident())
        return dump(self, *args, **kwargs)

    monkeypatch.setattr(task_data_mod.Question, 'model_dump_json', recorded)
    return dumps


@pytest.mark.asyncio
async def test_a_question_part_over_its_limit_answers_413_and_nothing_is_parsed_read_or_stored(monkeypatch):
    """
    A question file part one byte over 4 MiB: refused from its size, before a byte of it is read; nothing runs.

    A question part without a filename (a field) never gets here: the form parser refuses a field past 1 MiB (400).
    """
    parses = _parses(monkeypatch)
    part = _upload(_question_of_size(QUESTION_PART_LIMIT + 1), 'q.json', QUESTION_TYPE)
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(fields=[('q', part), ('photo', _upload(b'picture', 'photo.png', 'image/png'))])

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert (answer.status_code, json.loads(answer.body)['error']['message']) == (
        413,
        'The question part "q" may be at most 4 MiB: send its images, audio and video as file parts of the form, '
        'not inside the question',
    )
    assert parses == [] and client.files == {}
    client.fs_open.assert_not_awaited()
    client.pipe.assert_not_awaited()
    assert part.file.tell() == 0  # not a byte of the part was read


@pytest.mark.asyncio
async def test_a_question_part_at_its_limit_is_parsed_and_serialized_off_the_event_loop_and_runs():
    """A question part of exactly 4 MiB is parsed, and its question with the file serialized, in worker threads."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('q', _upload(_question_of_size(QUESTION_PART_LIMIT), 'q.json', QUESTION_TYPE)),
            ('photo', _upload(b'picture', 'photo.png', 'image/png')),
        ]
    )
    loop_thread = threading.get_ident()
    with pytest.MonkeyPatch.context() as patch:
        parses, dumps = _parses(patch), _dumps(patch)
        results = await asyncio.wait_for(proc._processMultipart(request), 120)

    assert results.objects['q']['status'] == 'OK'
    assert len(parses) == 1 and parses[0] != loop_thread
    assert len(dumps) == 1 and dumps[0] != loop_thread
    assert len(_sent_question(pipe)['items']) == 1


@pytest.mark.asyncio
async def test_other_callers_are_served_while_a_question_part_is_parsed(monkeypatch):
    """While a parse is in flight, the loop runs another caller's work: counted, in order, not timed."""
    started, release, served, expired = threading.Event(), threading.Event(), [], []
    parse = task_data_mod.Question.model_validate_json

    def slow(cls, data):
        started.set()
        # Released only by the other caller, which runs only while the loop is free. The guard is for a hang: its
        # expiry is noted for the test to fail on (an error raised here would reach it only as the door's refusal)
        if not release.wait(60):
            expired.append('the parse was never released: it held the event loop')
        served.append('parsed')
        return parse(data)

    monkeypatch.setattr(task_data_mod.Question, 'model_validate_json', classmethod(slow))
    proc = RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')
    request = _Request(fields=[('q', _question_part()), ('photo', _upload(b'picture', 'photo.png', 'image/png'))])

    async def other_caller():
        """Run three steps on the loop while the parse holds its worker, then let the parse end."""
        assert await asyncio.to_thread(started.wait, 60), 'the parse never started'
        for step in range(3):
            served.append(step)
            await asyncio.sleep(0)
        served.append('released')
        release.set()

    results, _ = await asyncio.wait_for(asyncio.gather(proc._processMultipart(request), other_caller()), 120)

    assert expired == []
    assert served == [0, 1, 2, 'released', 'parsed'] and results.objects['q']['status'] == 'OK'


def _asking(text):
    """The parts of a form whose question part asks ``text``, with one image."""
    question = json.dumps({'questions': [{'text': text}]}).encode('utf-8')
    return [('q', FormField(question, QUESTION_TYPE)), ('photo', _upload(b'picture', 'photo.png', 'image/png'))]


def _held_parses(monkeypatch, order, hold, release):
    """
    Parse each question part as the door does, noting in ``order`` when each parse starts and ends.

    The parse of the question that asks ``hold`` waits for ``release``; the guard is for a hang, and its
    expiry is noted in ``order`` (each caller asserts ``order`` whole, so the note fails it in these words: an
    error raised here would reach the test only as the door's refusal). Returns the event set once that parse
    has started.
    """
    parse = task_data_mod.Question.model_validate_json
    started = threading.Event()

    def held(cls, data):
        text = json.loads(data)['questions'][0]['text']
        order.append(f'{text} starts')
        if text == hold:
            started.set()
            if not release.wait(60):
                order.append(f'the parse of {text!r} was never released')
        order.append(f'{text} ends')
        return parse(data)

    monkeypatch.setattr(task_data_mod.Question, 'model_validate_json', classmethod(held))
    return started


class _Leaving(_Request):
    """A request whose caller goes away once ``leave`` is set."""

    def __init__(self, leave, **kwargs):
        """Describe the request, and when its caller leaves."""
        super().__init__(**kwargs)
        self._leave = leave

    async def receive(self):
        """The disconnect, once the caller has left."""
        await self._leave.wait()
        return {'type': 'http.disconnect'}


@pytest.mark.asyncio
async def test_past_its_parse_slots_a_question_part_waits_for_one_while_other_callers_are_served(monkeypatch):
    """With one slot, the second form's parse starts only once the first's has ended; the loop serves others meanwhile."""
    # The slots are made per event loop on their first use (_parse_slots), and each test runs on a loop of its own,
    # so the patched count is the one this test's slots are made with
    monkeypatch.setattr(task_data_mod, 'QUESTION_PARSE_SLOTS', 1)
    order, release = [], threading.Event()
    started = _held_parses(monkeypatch, order, 'one', release)
    first = RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')
    second = RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')

    async def other_caller():
        """Run three steps on the loop while the first parse holds the slot, then let it end."""
        assert await asyncio.to_thread(started.wait, 60), 'the first parse never started'
        for step in range(3):
            order.append(f'served {step}')
            await asyncio.sleep(0)
        order.append('released')
        release.set()

    one, two, _ = await asyncio.wait_for(
        asyncio.gather(
            first._processMultipart(_Request(fields=_asking('one'))),
            second._processMultipart(_Request(fields=_asking('two'))),
            other_caller(),
        ),
        120,
    )

    assert order == ['one starts', 'served 0', 'served 1', 'served 2', 'released', 'one ends', 'two starts', 'two ends']
    assert one.objects['q']['status'] == two.objects['q']['status'] == 'OK'


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['cancelled', 'disconnected'])
async def test_a_request_that_stops_waiting_for_a_parse_slot_takes_none(monkeypatch, how):
    """A waiter cancelled, or whose caller leaves, is never parsed and leaves the slot to the next request."""
    monkeypatch.setattr(task_data_mod, 'QUESTION_PARSE_SLOTS', 1)
    order, release, leave = [], threading.Event(), asyncio.Event()
    started = _held_parses(monkeypatch, order, 'one', release)
    first = asyncio.ensure_future(
        RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')._processMultipart(_Request(fields=_asking('one')))
    )
    assert await asyncio.to_thread(started.wait, 60), 'the first parse never started'
    second = asyncio.ensure_future(
        RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')._processMultipart(
            _Leaving(leave, fields=_asking('two'))
        )
    )
    for _ in range(10):
        await asyncio.sleep(0)
    # The witness: the first holds the only slot, so the second waits for it however far it has run
    assert task_data_mod._parse_slots().locked()
    assert not second.done()

    if how == 'cancelled':
        second.cancel()
    else:
        leave.set()
    (stopped,) = await asyncio.gather(second, return_exceptions=True)
    release.set()
    third = RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')._processMultipart(
        _Request(fields=_asking('three'))
    )
    # A slot the second kept would leave the third waiting: the guard's expiry fails the test
    one, three = await asyncio.wait_for(asyncio.gather(first, third), 120)

    assert isinstance(stopped, asyncio.CancelledError if how == 'cancelled' else ClientDisconnect)
    assert order == ['one starts', 'one ends', 'three starts', 'three ends']
    assert one.objects['q']['status'] == three.objects['q']['status'] == 'OK'


@pytest.mark.asyncio
async def test_a_request_cancelled_while_its_parse_runs_keeps_the_slot_until_the_parse_ends(monkeypatch):
    """The slot follows the parsing thread: the next form's parse starts only once the cancelled one's has ended."""
    monkeypatch.setattr(task_data_mod, 'QUESTION_PARSE_SLOTS', 1)
    order, release = [], threading.Event()
    started = _held_parses(monkeypatch, order, 'one', release)
    first = asyncio.ensure_future(
        RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')._processMultipart(_Request(fields=_asking('one')))
    )
    assert await asyncio.to_thread(started.wait, 60), 'the first parse never started'
    first.cancel()
    (stopped,) = await asyncio.gather(first, return_exceptions=True)
    # The witness: the first request is gone and its thread still parses, so its slot is still taken (the only one).
    # A slot given back at the cancel lets the next parse start on a worker thread while this one runs
    held = task_data_mod._parse_slots().locked()
    second = asyncio.ensure_future(
        RequestProcessing(_client([_Pipe()]), 'acme.vision.chat')._processMultipart(_Request(fields=_asking('two')))
    )
    # A slot still taken lets no second parse start before the release, whatever the loop runs meanwhile
    release.set()
    two = await asyncio.wait_for(second, 120)

    assert isinstance(stopped, asyncio.CancelledError)
    assert held
    assert order == ['one starts', 'one ends', 'two starts', 'two ends']
    assert two.objects['q']['status'] == 'OK'


@pytest.mark.asyncio
async def test_a_file_that_grows_past_the_limit_as_it_is_read_is_discarded(monkeypatch):
    """A part whose size the parser did not count is stopped mid-write: its handle is discarded, never committed."""
    monkeypatch.setattr(task_data_mod, 'ATTACHMENT_MAX_BYTES', 8)
    monkeypatch.setattr(task_data_mod, 'CONST_HTTP_UNPACK_WRITE_BYTES', 4)
    client = _client()
    proc = RequestProcessing(client, 'acme.vision.chat')
    unsized = UploadFile(io.BytesIO(b'far too large'), filename='x.png', headers=Headers({'content-type': 'image/png'}))
    request = _Request(fields=[('q', _question_part()), ('x', unsized)])

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 413
    assert client.files == {}
    assert client.fs_close.await_args.kwargs == {'discard': True}


@pytest.mark.asyncio
async def test_a_store_that_fails_on_a_later_file_removes_the_earlier_one():
    """The store refuses the second file: the first is removed and the request is refused; no pipe opens."""
    client = _client(fail_open_on=2)
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('q', _question_part()),
            ('a', _upload(b'a', 'a.png', 'image/png')),
            ('b', _upload(b'b', 'b.png', 'image/png')),
        ]
    )

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400 and 'STORE_FULL' in json.loads(answer.body)['error']['message']
    assert client.files == {} and client.fs_delete.await_count == 1
    client.pipe.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_open_the_server_refuses_leaves_no_files():
    """The pipe's open is refused (out of credits, say): nothing ran, so the stored files are removed."""

    class Refused(RuntimeError):
        code = 'OUT_OF_CREDITS'

    client = _client()
    client.pipe = AsyncMock(side_effect=Refused('Out of credits'))
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(fields=[('q', _question_part()), ('a', _upload(b'a', 'a.png', 'image/png'))])

    answer = await asyncio.wait_for(proc.process(request), 5)

    assert answer.status_code == 400
    assert client.fs_open.await_count == 1 and client.files == {} and client.fs_delete.await_count == 1


@pytest.mark.asyncio
async def test_an_open_refused_for_any_reason_leaves_no_files():
    """A refused per-call parameter is not an open-refused code, and still nothing ran: the files are removed."""

    class Rejected(RuntimeError):
        code = 'TASK_PARAM_REJECTED'

    client = _client()
    client.pipe = AsyncMock(side_effect=Rejected("params rejected on 'acme.vision.chat': zzbad"))
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(fields=[('q', _question_part()), ('a', _upload(b'a', 'a.png', 'image/png'))])

    results = await asyncio.wait_for(proc._processMultipart(request), 5)

    assert results.objects['q']['status'] != 'OK'
    assert client.fs_open.await_count == 1 and client.files == {} and client.fs_delete.await_count == 1


@pytest.mark.asyncio
async def test_a_question_part_named_like_a_generated_key_is_still_the_question():
    """Two parts named ``image`` get the keys image_0 and image_1; a question part named image_0 is told apart by its place."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    request = _Request(
        fields=[
            ('image', _upload(b'first picture', 'one.png', 'image/png')),
            ('image', _upload(b'second picture', 'two.png', 'image/png')),
            ('image_0', _question_part()),
        ]
    )

    results = await asyncio.wait_for(proc._processMultipart(request), 5)

    assert results.objectsRequested == 1 and results.objects['image_0']['status'] == 'OK'
    sent = _sent_question(pipe)
    assert [item['type'] for item in sent['items']] == ['image', 'image']
    assert sorted(client.files.values()) == [b'first picture', b'second picture']


# ---------------------------------------------------------------------------
# Raw bodies: unchanged
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'content_type, lane', [('image/png', 'image'), ('audio/mpeg', 'audio'), ('video/mp4', 'video')]
)
async def test_a_raw_media_body_still_goes_down_its_lane(content_type, lane):
    """A raw image, audio or video body is one object on its own lane: nothing is stored."""
    pipe = _Pipe()
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')

    await asyncio.wait_for(proc._processSingle(_Request(chunks=[b'bytes'], content_type=content_type)), 5)

    opened = client.pipe.await_args.args[2]
    assert opened == content_type and pipe.writes == [b'bytes']
    client.fs_open.assert_not_awaited()
    engine_pipe = MagicMock()
    engine_pipe.getListeners = MagicMock(return_value={'image', 'audio', 'video', 'questions'})
    assert DataConn._determine_lane(DataConn.__new__(DataConn), opened, engine_pipe) == lane


@pytest.mark.asyncio
async def test_a_json_question_with_an_inline_image_reaches_the_pipeline_by_path(monkeypatch):
    """The raw question body goes to the questions lane, where its inline image is stored in .tmp before any node."""
    # The caller's .tmp, as the files door reaches it from the data connection
    stored = {}
    door = SimpleNamespace(write=lambda name, data: stored.__setitem__(name, bytes(data)), delete=stored.pop)
    monkeypatch.setattr(question_media, 'NodeFiles', lambda binding, *, folder: door)

    # The engine side of the pipe: the questions lane of a real data connection
    conn = DataConn.__new__(DataConn)
    conn.debug_message = MagicMock()
    engine = MagicMock()
    binding = DataConnPipe(
        pipe_id=1,
        pipe=engine,
        mime_type=QUESTION_TYPE,
        lane='questions',
        is_open=True,
        entry=SimpleNamespace(objectFailed=False),
        caller={'correlationId': 'corr-1', 'userId': 'user-1'},
    )
    pipe = _Pipe(on_write=lambda data: conn._write_sync(binding, data))
    client = _client([pipe])
    proc = RequestProcessing(client, 'acme.vision.chat')
    picture = b'\x89PNG picture bytes'
    body = json.dumps(
        {
            'questions': [{'text': 'What is this?'}],
            'items': [
                {'type': 'image', 'value': {'mimeType': 'image/png', 'data': base64.b64encode(picture).decode()}}
            ],
        }
    ).encode('utf-8')

    results = await asyncio.wait_for(proc._processSingle(_Request(chunks=[body], content_type=QUESTION_TYPE)), 5)

    assert results.objects['body']['status'] == 'OK'
    (question,), _ = engine.writeQuestions.call_args
    (name,) = stored
    assert stored[name] == picture
    assert question.items[0].value.path == f'.tmp/{name}' and question.items[0].value.data is None
