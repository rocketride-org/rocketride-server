# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A driver whose provider limits a request's media in all refuses a question over that total, before it is sent.

Some providers document a limit for the whole request (Google's inline data, about 20 MB) besides
any per item: two files each under the item limit can be over it together. A driver declares the
total (``ChatBase.media_request_limit``, ``MEDIA_REQUEST_MAX_BYTES`` by default); it is checked
from the files' sizes before any file is read (``LLMBase`` stats every file first, each time it
is named), and a question over it is answered ``invalid_request`` naming the total reached and
the limit.

The question goes through ``LLMBase.writeQuestions`` as the engine sends it, its files served by
a stand-in for the node's ``.tmp`` door; only the request to the provider (``reply_items``) is
stood in for.
"""

from __future__ import annotations

import pytest

from ai.common.chat import ChatBase
from ai.common.llm_base import LLMBase
from ai.common.schema import ImageItem, MediaValue, Question, QuestionHistory, TextItem

#: The model's limits in this test: one image, and a request's media in all.
ITEM_LIMIT = 80
REQUEST_LIMIT = 100


class _TmpDoor:
    """The caller's ``.tmp`` as the files door serves it: ``stat`` and ``read``, each stat and read kept."""

    def __init__(self, files):
        self.files = dict(files)
        self.stats = []
        self.reads = []

    def stat(self, path):
        self.stats.append(path)
        if path not in self.files:
            return {'exists': False}
        return {'exists': True, 'type': 'file', 'size': len(self.files[path])}

    def read(self, path, max_size):
        self.reads.append(path)
        return self.files[path]


class _Chat(ChatBase):
    """A driver whose provider takes ``ITEM_LIMIT`` bytes an image and ``REQUEST_LIMIT`` a request; it answers 'Two cats.'."""

    def __init__(self):
        super().__init__('test', {'model': 'test-model'}, {})
        self.sent = []

    def media_input_limit(self, kind):
        return ITEM_LIMIT

    def media_request_limit(self):
        return REQUEST_LIMIT

    def reply_items(self, question, system, messages, on_chunk, on_reasoning_chunk):
        self.sent.append(messages)
        return [TextItem(value='Two cats.')], 'end_turn'


class _Inner:
    """The instance a node writes its answers to."""

    def __init__(self):
        self.written = []

    def writeAnswers(self, answer):
        self.written.append(answer)

    def sendSSE(self, *args, **kwargs):
        pass


def _ask(sizes):
    """Ask about one image of each size through LLMBase; return the answer, the chat and the door."""
    chat = _Chat()
    door = _TmpDoor({f'a/{i}.png': bytes(size) for i, size in enumerate(sizes)})
    attributes = {
        'IGlobal': type('G', (), {'_chat': chat})(),
        'settings': {'model': 'test-model', 'mediaInput': ['image']},
        'files': type('Files', (), {'tmp': door})(),
    }
    cls = type('Node', (LLMBase,), attributes)
    node = cls.__new__(cls)
    node.instance = _Inner()
    question = Question()
    question.addQuestion('How many cats?')
    for i in range(len(sizes)):
        question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path=f'.tmp/a/{i}.png')))
    node.writeQuestions(question)
    (answer,) = node.instance.written
    return answer, chat, door


def test_images_within_the_request_total_are_sent():
    answer, chat, door = _ask([40, 60])

    assert answer.error is None and answer.getText() == 'Two cats.'
    assert door.reads == ['a/0.png', 'a/1.png'] and len(chat.sent) == 1


def test_images_each_within_their_limit_but_over_the_total_are_refused_before_any_is_read():
    answer, chat, door = _ask([60, 60])

    assert (answer.error.code, answer.error.message) == (
        'invalid_request',
        "the question's media comes to at least 120 bytes; this model node sends at most 100 bytes of media in "
        'one request: send fewer or smaller files',
    )
    assert door.reads == [] and chat.sent == []


def test_an_image_over_its_own_limit_is_named_by_that_limit():
    answer, chat, door = _ask([81])

    assert answer.error.code == 'invalid_request'
    assert 'is 81 bytes; this model node sends at most 80 bytes of image in one item' in answer.error.message
    assert door.reads == [] and chat.sent == []


def _node(chat, door):
    """A model node over `chat` whose caller's ``.tmp`` is `door`."""
    attributes = {
        'IGlobal': type('G', (), {'_chat': chat})(),
        'settings': {'model': 'test-model', 'mediaInput': ['image']},
        'files': type('Files', (), {'tmp': door})(),
    }
    cls = type('Node', (LLMBase,), attributes)
    node = cls.__new__(cls)
    node.instance = _Inner()
    return node


def test_a_driver_naming_no_total_still_refuses_one_file_named_many_times_before_any_is_read(monkeypatch):
    # Failing first: with no total by default, one stored file named again and again was read once per item
    import ai.common.chat as chat_module

    monkeypatch.setattr(chat_module, 'MEDIA_REQUEST_MAX_BYTES', REQUEST_LIMIT)
    monkeypatch.setattr(_Chat, 'media_request_limit', ChatBase.media_request_limit)
    chat = _Chat()
    door = _TmpDoor({'a/big.png': bytes(60)})
    node = _node(chat, door)
    question = Question()
    question.addQuestion('How many cats?')
    for _ in range(50):
        question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/big.png')))

    node.writeQuestions(question)

    (answer,) = node.instance.written
    assert door.reads == [] and chat.sent == []
    assert (answer.error.code, answer.error.message) == (
        'invalid_request',
        "the question's media comes to at least 120 bytes; this model node sends at most 100 bytes of media in "
        'one request: send fewer or smaller files',
    )


def test_a_question_with_no_media_asks_for_no_limit_and_reads_nothing(monkeypatch):
    asked = []
    monkeypatch.setattr(_Chat, 'media_request_limit', lambda self: asked.append('total') or REQUEST_LIMIT)
    monkeypatch.setattr(_Chat, 'media_input_limit', lambda self, kind: asked.append(kind) or ITEM_LIMIT)
    chat = _Chat()
    door = _TmpDoor({})
    node = _node(chat, door)
    question = Question()
    question.addHistory(QuestionHistory(role='user', content='Hello'))
    question.addQuestion('How many cats?')

    node.writeQuestions(question)

    # What the chat does with a text prompt is not this test's: only that no limit was asked and nothing read
    assert asked == [] and door.reads == []


def test_the_default_total_is_four_items_at_their_limit():
    from ai.common.llm_tools import MEDIA_INPUT_MAX_BYTES

    assert ChatBase.media_request_limit(_Chat()) == 4 * MEDIA_INPUT_MAX_BYTES == 64 * 1024 * 1024


def test_a_history_entrys_media_counts_toward_the_total_before_any_file_is_read():
    chat = _Chat()
    door = _TmpDoor({'a/0.png': bytes(60), 'a/1.png': bytes(60)})
    node = _node(chat, door)
    question = Question()
    question.addHistory(
        QuestionHistory(role='user', content=[ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/0.png'))])
    )
    question.addHistory(QuestionHistory(role='assistant', content='One cat.'))
    question.addQuestion('And now?')
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/1.png')))

    node.writeQuestions(question)

    (answer,) = node.instance.written
    assert answer.error.code == 'invalid_request'
    assert "the question's media comes to at least 120 bytes" in answer.error.message
    assert door.reads == [] and chat.sent == []


def _ask_tiny(monkeypatch, on_question, in_history=0, role='user'):
    """
    Ask with one 1-byte file named `on_question` times on the question and `in_history` times in one history entry.

    The total is set far above what the items come to, so only their number can refuse them.
    """
    monkeypatch.setattr(_Chat, 'media_request_limit', lambda self: 10**6)
    chat = _Chat()
    door = _TmpDoor({'a/t.png': b'\x89'})
    node = _node(chat, door)
    image = ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/t.png'))
    question = Question()
    if in_history:
        question.addHistory(QuestionHistory(role=role, content=[image] * in_history))
        question.addHistory(QuestionHistory(role='assistant' if role == 'user' else 'user', content='Noted.'))
    question.addQuestion('Describe these.')
    for _ in range(on_question):
        question.addItem(image)
    node.writeQuestions(question)
    (answer,) = node.instance.written
    return answer, chat, door


@pytest.mark.parametrize(('on_question', 'in_history'), [(101, 0), (100, 1)], ids=['question', 'history'])
def test_more_media_items_than_a_request_sends_are_refused_before_any_file_is_stat_or_read(
    monkeypatch, on_question, in_history
):
    # Failing first: one tiny file named again and again never reached the total, so each was stat'd and read
    answer, chat, door = _ask_tiny(monkeypatch, on_question, in_history)

    assert door.stats == [] and door.reads == [] and chat.sent == []
    assert (answer.error.code, answer.error.message) == (
        'invalid_request',
        'the question sends 101 media items; this model node sends at most 100 media items in one request: '
        'send fewer files',
    )


@pytest.mark.parametrize(
    ('on_question', 'in_history', 'role'), [(100, 0, 'user'), (100, 5, 'assistant')], ids=['question', 'assistant']
)
def test_as_many_media_items_as_a_request_sends_are_sent(monkeypatch, on_question, in_history, role):
    # An assistant entry's media is not sent (question_media), so it is not counted
    answer, chat, door = _ask_tiny(monkeypatch, on_question, in_history, role)

    assert answer.error is None and answer.getText() == 'Two cats.'
    assert len(door.reads) == 100 and len(chat.sent) == 1
