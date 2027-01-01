# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""An ``expectJson`` question on the structured path is repaired as the text path repairs one.

A question with an image goes to ``chat_items``. Its reply's text is read as one JSON item; a
reply that is not JSON is sent again, with the same conversation (its image read once), under
the system prompt with the repair instruction (``Question.getSystemPrompt``), up to the text
path's ``JSON_ATTEMPTS`` replies. A reply that calls a tool is never repaired.

The chat is a real ``ChatBase``; only ``reply_items``, the request to the provider, is stood in
for: it records what each request was sent and answers with the replies it was given.
"""

from __future__ import annotations

import pytest

from ai.common.chat import JSON_ATTEMPTS, ChatBase
from ai.common.llm_tools import MEDIA_READER_VAR, MediaBlock
from ai.common.schema import (
    ImageItem,
    JsonItem,
    MediaValue,
    Question,
    TextItem,
    ToolCallItem,
    ToolCallValue,
)
from ai.common.util import ExplainedError

#: The CRITICAL instruction ``getSystemPrompt(has_previous_json_failed=True)`` adds.
REPAIR_MARKER = 'previous response returned invalid JSON'

PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(16))


class _Chat(ChatBase):
    """A driver with native tools whose provider answers with ``replies``, in order, the last one repeating."""

    SUPPORTS_NATIVE_TOOLS = True

    def __init__(self, *replies):
        super().__init__('test', {'model': 'test-model', 'modelOutputTokens': 4096, 'mediaInput': ['image']}, {})
        self.replies = replies
        self.sent = []

    def reply_items(self, question, system, messages, on_chunk, on_reasoning_chunk):
        self.sent.append((system, messages))
        return self.replies[min(len(self.sent) - 1, len(self.replies) - 1)]


def _text(value):
    return [TextItem(value=value)], 'end_turn'


def _picture_question(**kwargs) -> Question:
    q = Question(expectJson=True, **kwargs)
    q.addQuestion('Describe the picture as {"animal": ...}.')
    q.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/cat.png')))
    return q


@pytest.fixture
def reads():
    """The request's media reader: every read kept."""
    kept = []

    def read(value, max_size):
        kept.append(value.path)
        return PNG

    token = MEDIA_READER_VAR.set(read)
    yield kept
    MEDIA_READER_VAR.reset(token)


def test_a_reply_that_is_not_json_is_repaired_on_the_retry(reads):
    chat = _Chat(_text('A cat, I think.'), _text('```json\n{"animal": "cat"}\n```'))
    question = _picture_question()

    answer = chat.chat(question)

    assert answer.items() == [JsonItem(value={'animal': 'cat'})]
    assert answer.getJson() == {'animal': 'cat'} and answer.stopReason == 'end_turn'
    (first, _), (repair, messages) = chat.sent
    assert first == question.getSystemPrompt() and REPAIR_MARKER not in first
    assert repair == question.getSystemPrompt(has_previous_json_failed=True)
    # The same conversation, its image read once
    assert chat.sent[0][1] is messages and reads == ['.tmp/a/cat.png']
    assert any(isinstance(block, MediaBlock) for block in messages[-1].content)


def test_the_structured_path_is_given_the_text_paths_attempts(reads):
    chat = _Chat(_text('still not JSON'))

    with pytest.raises(ValueError, match=f'after {JSON_ATTEMPTS} attempts') as raised:
        chat.chat(_picture_question())

    assert len(chat.sent) == JSON_ATTEMPTS
    assert [REPAIR_MARKER in system for system, _ in chat.sent] == [False] + [True] * (JSON_ATTEMPTS - 1)
    assert isinstance(raised.value.__cause__, ValueError)
    # Our own sentence, as on the text path: the caller's error quotes nothing of the reply
    assert isinstance(raised.value, ExplainedError) and 'still not JSON' not in str(raised.value)


def test_the_text_path_is_given_the_same_attempts():
    chat = _Chat()
    prompts = []

    def chat_string(prompt, **_kwargs):
        prompts.append(prompt)
        return 'still not JSON'

    chat.chat_string = chat_string
    question = Question(expectJson=True)
    question.addQuestion('Summarize.')

    with pytest.raises(ValueError, match=f'after {JSON_ATTEMPTS} attempts'):
        chat.chat(question)

    assert len(prompts) == JSON_ATTEMPTS


def test_a_reply_that_calls_a_tool_is_not_repaired(reads):
    call = ToolCallItem(value=ToolCallValue(id='call_1', name='lookup', args={'animal': 'cat'}))
    chat = _Chat(([call], 'tool_use'))
    question = _picture_question(tools=[{'name': 'lookup'}])

    answer = chat.chat(question)

    assert len(chat.sent) == 1
    assert answer.items() == [call] and answer.stopReason == 'tool_use'


def test_an_empty_reply_is_not_repaired(reads):
    chat = _Chat(([], 'max_tokens'))

    with pytest.raises(ValueError, match='modelOutputTokens'):
        chat.chat(_picture_question())

    assert len(chat.sent) == 1
