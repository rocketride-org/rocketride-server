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
Unit tests for ai.modules.data.question_media: a question's inline media stored on arrival.

Every Question a client sends is built in one place, the questions lane of
``DataConn._write_sync`` (``question_of``). A media item whose value holds
base64 ``data``, in the question's ``items`` or in a history entry, is
decoded, written to the caller's ``.tmp`` through the files door, and its
value replaced by ``{mimeType, path}`` before any node sees it. The files door
is a stand-in here (``_Door``): it records what was written and deleted.
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib import Ec
from rocketlib.doors import DoorError

from ai.modules.data import question_media
from ai.modules.data.data_conn import DataConn, DataConnPipe
from ai.modules.data.question_media import QuestionRefused, question_of

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: The caller the server stamps on a request: its binding and its user.
CALLER = {'correlationId': 'corr-1', 'userId': 'user-1'}

#: A picture's bytes, and the same as base64.
PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(64))
PNG_B64 = base64.b64encode(PNG).decode('ascii')


class _Door:
    """The caller's ``.tmp`` door: records each file written and deleted; may refuse the n-th write."""

    def __init__(self, fail_on: int = 0, stored_first: bool = False):
        """
        Start with nothing stored.

        Args:
            fail_on: The 1-based write that the server refuses; 0 for none.
            stored_first: The refused write's commit stored the file before it failed, as the
                storage contract allows (``close_write`` raising after the content landed).
        """
        self.files = {}
        self.deleted = []
        self._writes = 0
        self._fail_on = fail_on
        self._stored_first = stored_first

    def write(self, path, data):
        """Store a file whole, or refuse it as the server would."""
        self._writes += 1
        if self._writes == self._fail_on:
            if self._stored_first:
                self.files[path] = bytes(data)
            raise DoorError('fs_open: the store is full')
        self.files[path] = bytes(data)

    def delete(self, path):
        """Delete a file."""
        self.deleted.append(path)
        self.files.pop(path, None)


def _image(data=PNG_B64, mime_type='image/png'):
    """An image item's wire form with inline data."""
    value = {'data': data}
    if mime_type is not None:
        value['mimeType'] = mime_type
    return {'type': 'image', 'value': value}


def _question(**fields):
    """A question's JSON bytes with one question text and the given fields."""
    return json.dumps({'questions': [{'text': 'What is in it?'}], **fields}).encode('utf-8')


# ---------------------------------------------------------------------------
# Stored on arrival, passed on by path
# ---------------------------------------------------------------------------


def test_an_inline_image_is_stored_in_the_callers_tmp_and_passed_on_by_path():
    """The bytes go to .tmp under a name of their own; the item keeps only its type and path."""
    door = _Door()

    question = question_of(_question(items=[{'type': 'text', 'value': 'Look:'}, _image()]), CALLER, door)

    # One file, the decoded bytes, named with the extension its type names
    assert len(door.files) == 1
    ((name, stored),) = door.files.items()
    assert stored == PNG and name.endswith('.png') and '/' not in name

    # The item is a path in the caller's own .tmp, and the bytes are gone from the question
    value = question.items[1].value
    assert value.mimeType == 'image/png' and value.path == f'.tmp/{name}' and value.data is None
    assert 'data' not in question.model_dump_json() and PNG_B64 not in question.model_dump_json()
    assert question.items[0].value == 'Look:'


def test_inline_media_in_a_history_entry_is_stored_the_same_way():
    """An inline answer appended to a conversation is stored too, so the bytes never ride the history."""
    door = _Door()
    history = [
        {'role': 'user', 'content': 'Draw a cat'},
        {'role': 'assistant', 'content': [{'type': 'text', 'value': 'Here:'}, _image()]},
    ]

    question = question_of(_question(history=history), CALLER, door)

    ((name, stored),) = door.files.items()
    assert stored == PNG
    entry = question.history[1].content[1]
    assert entry.value.path == f'.tmp/{name}' and entry.value.data is None
    assert question.history[0].content == 'Draw a cat'


def test_every_inline_item_gets_its_own_file_in_order():
    """Two items, two files: the first item names the first file written."""
    door = _Door()
    second = base64.b64encode(b'second picture').decode('ascii')

    question = question_of(_question(items=[_image(), _image(second, 'image/jpeg')]), CALLER, door)

    names = list(door.files)
    assert [door.files[name] for name in names] == [PNG, b'second picture']
    assert [item.value.path for item in question.items] == [f'.tmp/{names[0]}', f'.tmp/{names[1]}']
    assert names[1].endswith('.jpg')


def test_a_data_url_is_read_as_its_base64():
    """``data:image/png;base64,...``, as the SDKs take it."""
    door = _Door()

    question_of(_question(items=[_image(f'data:image/png;base64,{PNG_B64}')]), CALLER, door)

    assert list(door.files.values()) == [PNG]


def test_a_question_without_inline_media_stores_nothing_and_needs_no_door():
    """Plain questions, and media already given by path, are built as they were sent: no door is even made."""
    question = question_of(
        _question(items=[{'type': 'image', 'value': {'mimeType': 'image/png', 'path': '.tmp/a.png'}}]), None
    )

    assert question.items[0].value.path == '.tmp/a.png'


def test_a_file_key_on_the_wire_is_never_honoured():
    """``file`` is the client's own field: an item whose only content is a file is refused, never read."""
    item = {'type': 'image', 'value': {'mimeType': 'image/png', 'file': 'C:/secret.png'}}

    with pytest.raises(ValueError):
        question_of(_question(items=[item]), CALLER, _Door())


# ---------------------------------------------------------------------------
# Refused with a clear invalid-request error; nothing left behind
# ---------------------------------------------------------------------------


def test_bad_base64_is_refused_and_nothing_is_stored():
    """A character outside the alphabet is refused, not skipped; the refusal carries the invalid-request code."""
    door = _Door()

    with pytest.raises(QuestionRefused, match=r'items\[0\].*not base64') as raised:
        question_of(_question(items=[_image('not base64 at all!')]), CALLER, door)

    assert raised.value.code == 'TASK_INVALID_ARGUMENT'
    assert door.files == {}


def test_inline_media_without_a_mimetype_is_refused_in_words():
    """The parser's own failure is replaced by a sentence naming the item and what it lacks."""
    with pytest.raises(QuestionRefused, match=r'items\[0\]: an inline image item needs its mimeType'):
        question_of(_question(items=[_image(mime_type=None)]), CALLER, _Door())


def test_an_item_over_the_limit_is_refused_and_nothing_is_stored(monkeypatch):
    """The per-item limit is on the decoded bytes; a larger item is refused before anything is written."""
    monkeypatch.setattr(question_media, 'INLINE_MAX_BYTES', len(PNG) - 1)
    door = _Door()

    with pytest.raises(QuestionRefused, match='may be at most'):
        question_of(_question(items=[_image()]), CALLER, door)

    assert door.files == {}


def test_the_16_mib_limit_is_the_default():
    """One inline item's limit is the one an inline answer has: 16 MiB decoded."""
    assert question_media.INLINE_MAX_BYTES == 16 * 1024 * 1024


def test_more_inline_items_than_the_limit_are_refused_before_any_is_decoded_or_stored():
    """Each inline item becomes a file of its own, so one question carries at most 32; a history entry's count too."""
    door = _Door()
    tiny = _image('AA==')
    history = [{'role': 'user', 'content': [tiny] * 3}]

    with pytest.raises(QuestionRefused) as raised:
        question_of(_question(items=[tiny] * 30, history=history), CALLER, door)

    assert str(raised.value) == (
        'a question may carry at most 32 inline media items, and this one carries 33: '
        'store the files and send their paths'
    )
    assert raised.value.code == 'TASK_INVALID_ARGUMENT'
    assert door.files == {} and door.deleted == []


def test_as_many_inline_items_as_the_limit_are_stored():
    """32 inline items, each its own file."""
    door = _Door()

    question_of(_question(items=[_image('AA==')] * 32), CALLER, door)

    assert len(door.files) == 32


def test_one_bad_item_stores_none_of_the_good_ones():
    """Every inline value is checked before anything is stored: a bad second item leaves no first file."""
    door = _Door()

    with pytest.raises(QuestionRefused):
        question_of(_question(items=[_image(), _image('%%%')]), CALLER, door)

    assert door.files == {} and door.deleted == []


def test_a_store_that_fails_partway_removes_what_it_had_stored():
    """The second write is refused by the server: the first file is deleted, and the refusal says why."""
    door = _Door(fail_on=2)

    with pytest.raises(QuestionRefused, match=r"items\[1\].*could not be stored in the caller's .tmp"):
        question_of(_question(items=[_image(), _image()]), CALLER, door)

    # Both names are removed: the refused write's too, whose commit may have stored it
    assert door.files == {} and len(door.deleted) == 2


def test_a_write_whose_commit_stored_the_file_and_then_failed_leaves_nothing():
    """The storage contract lets a failed commit keep the new content: that file is removed with the others."""
    door = _Door(fail_on=2, stored_first=True)

    with pytest.raises(QuestionRefused, match=r"items\[1\].*could not be stored in the caller's .tmp"):
        question_of(_question(items=[_image(), _image()]), CALLER, door)

    assert door.files == {}


@pytest.mark.parametrize('caller', [None, {'correlationId': 'corr-1', 'userId': ''}, {'userId': 'user-1'}])
def test_a_caller_with_no_user_or_binding_has_no_tmp_and_is_refused(caller):
    """No user (or no binding): there is no .tmp to store in, and the refusal says what to do instead."""
    with pytest.raises(QuestionRefused, match='no .tmp'):
        question_of(_question(items=[_image()]), caller)


def test_the_callers_door_is_the_tmp_folder_of_the_requests_binding(monkeypatch):
    """The door is built on the request's binding and the .tmp folder: the caller's own .tmp."""
    made = []

    def door(binding, *, folder):
        made.append((binding, folder))
        return _Door()

    monkeypatch.setattr(question_media, 'NodeFiles', door)

    question_of(_question(items=[_image()]), CALLER)

    assert made == [('corr-1', '.tmp')]


# ---------------------------------------------------------------------------
# The one place: the questions lane of the data connection
# ---------------------------------------------------------------------------


def _questions_binding():
    """A binding on the questions lane whose engine records the Question it is given, and whose object keeps its outcome."""
    entry = SimpleNamespace(objectFailed=False, completionError=None)

    def completion_code(code, message=''):
        entry.objectFailed = True
        entry.completionError = {'code': code, 'message': message}

    entry.completionCode = MagicMock(side_effect=completion_code)
    pipe = MagicMock()
    return DataConnPipe(
        pipe_id=1,
        pipe=pipe,
        mime_type='application/rocketride-question',
        lane='questions',
        is_open=True,
        entry=entry,
        caller=dict(CALLER),
    )


def _conn():
    """A data connection with __init__ bypassed."""
    conn = DataConn.__new__(DataConn)
    conn.debug_message = MagicMock()
    return conn


def test_the_questions_lane_gives_the_pipeline_the_question_by_path(monkeypatch):
    """The write that carries a question hands the pipeline a Question whose media is a path; the door is the caller's."""
    door = _Door()
    monkeypatch.setattr(question_media, 'NodeFiles', lambda binding, *, folder: door)
    binding = _questions_binding()

    _conn()._write_sync(binding, _question(items=[_image()]))

    (question,), _ = binding.pipe.writeQuestions.call_args
    (name,) = door.files
    assert question.items[0].value.path == f'.tmp/{name}' and question.items[0].value.data is None


def test_a_streamed_question_is_normalised_once_it_is_whole(monkeypatch):
    """A question streamed in frames is put together, then built in the same place."""
    door = _Door()
    monkeypatch.setattr(question_media, 'NodeFiles', lambda binding, *, folder: door)
    binding = _questions_binding()
    body = _question(items=[_image()])

    _conn()._stream_write_sync(binding, [(body[:10], False), (body[10:], True)])

    (question,), _ = binding.pipe.writeQuestions.call_args
    assert question.items[0].value.path.startswith('.tmp/') and len(door.files) == 1


def test_a_refused_question_fails_its_object_and_reaches_no_node(monkeypatch):
    """Bad base64 on the lane: the write is refused, the object failed with the reason, the pipeline never called."""
    monkeypatch.setattr(question_media, 'NodeFiles', lambda binding, *, folder: _Door())
    binding = _questions_binding()

    with pytest.raises(QuestionRefused):
        _conn()._write_sync(binding, _question(items=[_image('***')]))

    binding.pipe.writeQuestions.assert_not_called()
    assert binding.has_failed and binding.entry.objectFailed
    assert binding.entry.completionCode.call_args.args[0] == Ec.Failed
    assert 'not base64' in binding.entry.completionError['message']


def test_a_question_that_does_not_parse_is_refused_as_before():
    """Not a question at all: the parser's own words, as a ValueError, as the lane always refused it."""
    binding = _questions_binding()

    with pytest.raises(ValueError):
        _conn()._write_sync(binding, b'{"questions": "not a list"}')

    binding.pipe.writeQuestions.assert_not_called()
