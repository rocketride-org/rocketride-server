# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Conversation memory in ``AgentBase.run_agent`` (#3342).

The base loads a conversation's turns before a run and saves the exchange after
it, so no driver has code of its own for it. The first half pins the rules on a
stub driver; the second runs real drivers and reads the prompt their model got.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from ai.common.agent import AgentBase
from ai.common.schema import Question, QuestionHistory
from rocketlib.process import ProcessApi

EARLIER = [
    {'role': 'user', 'content': 'My code word is BLUEBIRD.'},
    {'role': 'assistant', 'content': 'Noted.'},
]


class _Conversation:
    """The host's conversation channel over a list; ``turns=None`` is a call that names no conversation."""

    def __init__(self, turns: Optional[List[Dict[str, str]]], load_error=None, append_error=None) -> None:
        self.turns = turns
        self.saved: List[tuple] = []
        self.loads = 0
        self._load_error = load_error
        self._append_error = append_error

    def load(self) -> Optional[List[Dict[str, str]]]:
        self.loads += 1
        if self._load_error:
            raise self._load_error
        return self.turns

    def append(self, user: str, assistant: str) -> None:
        if self._append_error:
            raise self._append_error
        self.saved.append((user, assistant))


class _Memory:
    """The run-scoped memory agent_rocketride requires."""

    def __init__(self) -> None:
        self.store: Dict[str, Any] = {}

    def put(self, key, value):
        self.store[key] = value
        return {'ok': True}

    def get(self, key):
        return {'ok': key in self.store, 'value': self.store.get(key)}

    def clear(self, key=None):
        self.store.pop(key, None)
        return {'ok': True}

    def list(self):
        return {'ok': True, 'keys': list(self.store)}


def _instance(conversation: Optional[_Conversation], **settings: Any) -> SimpleNamespace:
    """An agent's IInstance whose host is already built; ``written`` collects the answers."""
    written: List[Any] = []
    return SimpleNamespace(
        _agent_host=SimpleNamespace(
            llm=object(), tools=SimpleNamespace(list=[]), memory=_Memory(), conversation=conversation
        ),
        instance=SimpleNamespace(pipeId=1, writeAnswers=written.append, sendSSE=lambda *a, **k: None),
        settings=settings,
        written=written,
    )


class _Driver(AgentBase):
    """Returns (or raises) ``outcome`` and keeps the question it was given."""

    FRAMEWORK = 'stub'

    def __init__(self, outcome: Any = ('It is BLUEBIRD.', None)) -> None:
        self.outcome = outcome
        self.question: Optional[Question] = None

    def _run(self, *, context, question):
        self.question = question
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _ask(text: str = 'What is my code word?') -> Question:
    question = Question()
    question.addQuestion(text)
    return question


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


def test_earlier_turns_reach_the_run_and_the_exchange_is_saved():
    conversation, driver, question = _Conversation(EARLIER), _Driver(), _ask()
    driver.run_agent(_instance(conversation), question)

    assert [(turn.role, turn.content) for turn in driver.question.history] == [
        ('user', 'My code word is BLUEBIRD.'),
        ('assistant', 'Noted.'),
    ]
    assert conversation.saved == [('What is my code word?', 'It is BLUEBIRD.')]
    # The lane hands this same question to every listener: the next agent must not see the turns
    assert not question.history


def test_the_first_question_of_a_conversation_is_saved():
    conversation, driver = _Conversation([]), _Driver()
    driver.run_agent(_instance(conversation), _ask())
    assert not driver.question.history
    assert len(conversation.saved) == 1


def test_a_call_that_names_no_conversation_runs_as_before():
    conversation, driver = _Conversation(None), _Driver()
    driver.run_agent(_instance(conversation), _ask())
    assert not driver.question.history
    assert conversation.saved == []


def test_history_the_caller_sent_is_used_alone():
    conversation, driver, question = _Conversation(EARLIER), _Driver(), _ask()
    question.addHistory(QuestionHistory(role='user', content='from the caller'))
    driver.run_agent(_instance(conversation), question)
    assert [turn.content for turn in driver.question.history] == ['from the caller']
    assert len(conversation.saved) == 1


def test_a_sub_agent_neither_reads_nor_writes_the_conversation():
    conversation, driver = _Conversation(EARLIER), _Driver()
    driver.run_agent(_instance(conversation), _ask(), emit_answers_lane=False)
    assert conversation.loads == 0
    assert conversation.saved == []
    assert not driver.question.history


@pytest.mark.parametrize(
    ('outcome', 'settings'),
    [
        (RuntimeError('model down'), {}),
        (('partial report', {'stop_reason': 'error'}), {}),
        (('', None), {}),
        (('made up', None), {'require_tool_call': True}),
    ],
    ids=['raised', 'ended-in-error', 'empty', 'refused-by-the-guard'],
)
def test_a_run_with_no_good_answer_saves_nothing(outcome, settings):
    conversation = _Conversation(EARLIER)
    _Driver(outcome).run_agent(_instance(conversation, **settings), _ask())
    assert conversation.saved == []


def test_a_failed_load_fails_the_run_with_its_reason():
    # Answering as if there were no conversation would look like a right answer
    conversation, driver = _Conversation(None, load_error=ValueError('Invalid session_id')), _Driver()
    payload = driver.run_agent(_instance(conversation), _ask())
    assert driver.question is None
    assert payload['meta']['stop_reason'] == 'error'
    assert 'Invalid session_id' in payload['content']


def test_a_failed_save_still_delivers_the_answer():
    instance = _instance(_Conversation(EARLIER, append_error=RuntimeError('store down')))
    payload = _Driver().run_agent(instance, _ask())
    assert payload['content'] == 'It is BLUEBIRD.'
    assert [answer.getText() for answer in instance.written] == ['It is BLUEBIRD.']


# ---------------------------------------------------------------------------
# Real drivers: the turns are in the prompt the model gets
# ---------------------------------------------------------------------------


def test_agent_rocketride_plans_with_the_earlier_turns():
    from nodes.agent_rocketride.rocketride_agent import RocketRideDriver

    driver = RocketRideDriver.__new__(RocketRideDriver)
    driver._process = ProcessApi()
    prompts: List[str] = []

    def plan(_context, prompt, **_kwargs):
        prompts.append(prompt.getPrompt())
        return {'done': True, 'answer': 'BLUEBIRD', 'tool_calls': []}

    driver.call_llm_json = plan
    conversation = _Conversation(EARLIER)
    driver.run_agent(_instance(conversation), _ask())

    assert 'My code word is BLUEBIRD.' in prompts[0]
    assert conversation.saved == [('What is my code word?', 'BLUEBIRD')]


def test_agent_langchain_asks_with_the_earlier_turns():
    pytest.importorskip('langchain')
    from nodes.agent_langchain.langchain import LangChainDriver

    driver = LangChainDriver.__new__(LangChainDriver)
    driver._process = ProcessApi()
    prompts: List[str] = []

    def call_llm(_context, prompt, **_kwargs):
        prompts.append(prompt if isinstance(prompt, str) else str(prompt))
        return '{"type": "final", "content": "BLUEBIRD"}'

    driver.call_llm = call_llm
    conversation = _Conversation(EARLIER)
    payload = driver.run_agent(_instance(conversation), _ask())

    assert 'My code word is BLUEBIRD.' in prompts[0]
    assert conversation.saved == [('What is my code word?', payload['content'])]
