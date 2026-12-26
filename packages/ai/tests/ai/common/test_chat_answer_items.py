# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What ``ChatBase.chat``'s text path answers: one item, with the provider's stop reason.

A text question is sent as its prompt text, exactly as ``Question.getPrompt`` renders it,
and its reply is one text item; an ``expectJson`` question's reply is one JSON item. Each answer carries
a ``stopReason``: the provider's, where the shared code reads one (a stream's finish
reason, the default ``_chat``'s message), and ``end_turn`` otherwise.

``chat`` is exercised over a ChatBase built from a plain config, with ``chat_string``
stubbed or a fake LangChain object behind the default ``_chat``, the pattern of
``test_chat_expect_json_retries.py``.

Run with::

    pytest packages/ai/tests/ai/common/test_chat_answer_items.py -v
"""

from __future__ import annotations

from typing import Any, List, Optional

from ai.common.chat import ChatBase
from ai.common.schema import JsonItem, Question, QuestionHistory, TextItem


def _chat(reply: str, finish: Optional[str] = None) -> tuple[ChatBase, List[str]]:
    """A ChatBase whose ``chat_string`` returns ``reply``, reporting ``finish`` to on_finish, and records prompts."""
    prompts: List[str] = []
    chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})

    def _chat_string(prompt: str, on_finish=None, **_kwargs) -> str:
        prompts.append(prompt)
        if finish is not None and on_finish is not None:
            on_finish(finish)
        return reply

    chat.chat_string = _chat_string
    return chat, prompts


def _text_question() -> Question:
    """A plain text question with string history: the text path."""
    q = Question(role='You are helpful.')
    q.addHistory(QuestionHistory(role='user', content='Hello'))
    q.addHistory(QuestionHistory(role='assistant', content='Hi there.'))
    q.addContext('The user is in Paris.')
    q.addQuestion('What is the weather?')
    return q


def test_a_text_question_gives_one_text_item_with_a_stop_reason():
    chat, _ = _chat('It is sunny.')

    answer = chat.chat(_text_question())

    assert answer.items() == [TextItem(value='It is sunny.')]
    assert answer.stopReason == 'end_turn'
    assert (answer.error, answer.message, answer.isJson()) == (None, None, False)


def test_a_plain_question_with_string_history_is_sent_as_exactly_its_prompt_text():
    chat, prompts = _chat('ok')
    q = _text_question()

    chat.chat(q)

    assert prompts == [q.getPrompt()]
    assert '    user: Hello' in prompts[0] and '    assistant: Hi there.' in prompts[0]


def test_a_json_question_gives_one_json_item():
    chat, _ = _chat('```json\n{"total": 5}\n```')
    q = Question(expectJson=True)
    q.addQuestion('Count them.')

    answer = chat.chat(q)

    assert answer.items() == [JsonItem(value={'total': 5})]
    assert answer.getJson() == {'total': 5} and answer.stopReason == 'end_turn'


def test_the_providers_finish_reason_becomes_the_stop_reason():
    chat, _ = _chat('It is sun', finish='length')
    finished: List[Optional[str]] = []

    answer = chat.chat(_text_question(), on_chunk=lambda _t: None, on_finish=finished.append)

    assert answer.stopReason == 'max_tokens'
    # The caller's on_finish still hears the provider's reason
    assert finished == ['length']


def test_a_json_question_keeps_its_finish_reason_without_calling_the_callers_on_finish():
    chat, _ = _chat('{"total": 5}', finish='length')
    finished: List[Optional[str]] = []
    q = Question(expectJson=True)
    q.addQuestion('Count them.')

    answer = chat.chat(q, on_finish=finished.append)

    assert answer.stopReason == 'max_tokens' and finished == []


class _Message:
    """The message a LangChain model's invoke returns: its text and the provider's metadata."""

    def __init__(self, content: str, metadata: dict):
        self.content = content
        self.response_metadata = metadata
        self.usage_metadata = None


class _Model:
    """A LangChain chat model stand-in: bind returns itself, invoke returns one message."""

    def __init__(self, reply: _Message):
        self.reply = reply

    def bind(self, **_kwargs: Any) -> '_Model':
        return self

    def invoke(self, _payload: Any, **_kwargs: Any) -> _Message:
        return self.reply

    def get_num_tokens(self, value: str) -> int:
        return len(value.split())


def test_the_default_chat_reads_the_stop_reason_off_the_providers_message():
    chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
    chat._llm = _Model(_Message('Cut off', {'finish_reason': 'length'}))
    q = Question()
    q.addQuestion('Tell me everything.')

    answer = chat.chat(q)

    assert answer.getText() == 'Cut off' and answer.stopReason == 'max_tokens'


def test_a_driver_that_reads_no_reason_answers_end_turn():
    chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
    chat._llm = _Model(_Message('Done.', {}))
    q = Question()
    q.addQuestion('Say done.')

    assert chat.chat(q).stopReason == 'end_turn'
