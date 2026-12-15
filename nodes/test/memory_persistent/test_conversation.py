# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A conversation carried by memory_persistent: what one call says reaches the next call's prompt.

The calls carry real ``Question`` and ``Answer`` objects, as the questions and
answers lanes deliver them, and name their session with the per-call
``session_id`` parameter. They alternate between two replicas that share only
the server's state store.
"""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from test.mocks.redis_fake import FakeRedis

from ai.common.schema import Answer, Question

from ..framework.replicas import NODES_DIR, Call, Owner, run_alternating_and_alone

NODE_DIR = NODES_DIR / 'memory_persistent'
NODE_ID = 'memory_1'

ALICE = Owner(orgId='org-a', userId='alice')
BOB = Owner(orgId='org-a', userId='bob')


@pytest.fixture
def one_redis(monkeypatch):
    """Every control's pool reaches one fake Redis server; the redis client package is never installed."""
    server = FakeRedis()
    redis = ModuleType('redis')
    redis.Redis = lambda **kwargs: server
    monkeypatch.setitem(sys.modules, 'redis', redis)
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    return server


def _ask(owner, text, **params):
    """One call carrying a question on the questions lane."""
    question = Question()
    question.addQuestion(text)
    return Call(owner=owner, params=params, invoke=lambda instance: instance.writeQuestions(question))


def _reply(owner, text, **params):
    """One call carrying the answer to the call before it on the answers lane."""
    answer = Answer()
    answer.setAnswer(text)
    return Call(owner=owner, params=params, invoke=lambda instance: instance.writeAnswers(answer))


def _forwarded_questions(outputs):
    """Each question the node forwarded, in call order."""
    return [args[0] for call in outputs for name, args in call if name == 'writeQuestions']


def _history(question):
    """A forwarded question's history as (role, content) pairs."""
    return [(item.role, item.content) for item in question.history or []]


def test_the_next_question_carries_the_session_s_earlier_turns():
    calls = [
        _ask(ALICE, 'I prefer answers in French.', session_id='s1'),
        _reply(ALICE, 'Noted.', session_id='s1'),
        _ask(ALICE, 'Which language do I prefer?', session_id='s1'),
    ]
    alternating, reference = run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, calls)
    first, second = _forwarded_questions(reference)

    # The first question of a session carries no earlier turns
    assert _history(first) == []
    # The next one carries both turns, in the field every LLM and agent node renders
    assert _history(second) == [('user', 'I prefer answers in French.'), ('assistant', 'Noted.')]
    assert 'I prefer answers in French.' in second.getPrompt()
    # Either replica serves the same conversation
    assert [_history(q) for q in _forwarded_questions(alternating)] == [_history(first), _history(second)]


def test_a_call_with_no_session_passes_through_and_keeps_nothing():
    calls = [
        _ask(ALICE, 'I prefer answers in French.'),
        _reply(ALICE, 'Noted.'),
        _ask(ALICE, 'Which language do I prefer?', session_id='s1'),
    ]
    _, reference = run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, calls)
    assert [_history(q) for q in _forwarded_questions(reference)] == [[], []]


def test_another_caller_naming_the_same_session_never_sees_it():
    calls = [
        _ask(ALICE, 'My code word is BLUEBIRD.', session_id='shared'),
        _reply(ALICE, 'Noted.', session_id='shared'),
        _ask(BOB, 'What is my code word?', session_id='shared'),
    ]
    _, reference = run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, calls)
    assert _history(_forwarded_questions(reference)[1]) == []


def test_a_redis_session_keeps_the_same_conversation(one_redis):
    redis = Owner(orgId='org-a', userId='alice', config=(('backend', 'redis'),))
    calls = [
        _ask(redis, 'I prefer answers in French.', session_id='s1'),
        _reply(redis, 'Noted.', session_id='s1'),
        _ask(redis, 'Which language do I prefer?', session_id='s1'),
    ]
    _, reference = run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, calls)
    assert _history(_forwarded_questions(reference)[1]) == [
        ('user', 'I prefer answers in French.'),
        ('assistant', 'Noted.'),
    ]


def test_only_the_newest_turns_are_kept():
    calls = []
    for n in range(3):
        calls += [
            _ask(ALICE, f'q{n}', session_id='s1', max_history=2),
            _reply(ALICE, f'a{n}', session_id='s1', max_history=2),
        ]
    calls.append(_ask(ALICE, 'last', session_id='s1', max_history=2))
    _, reference = run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, calls)
    assert _history(_forwarded_questions(reference)[-1]) == [('user', 'q2'), ('assistant', 'a2')]


def test_a_session_id_the_store_refuses_fails_the_call_naming_the_rule():
    with pytest.raises(ValueError, match='Must be 1-128 alphanumeric characters'):
        run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, [_ask(ALICE, 'hello', session_id='bad id!')])


def test_a_turn_mode_question_with_a_session_fails_the_call():
    turn = Question(messages=[{'role': 'user', 'content': 'Which language do I prefer?'}])
    call = Call(owner=ALICE, params={'session_id': 's1'}, invoke=lambda instance: instance.writeQuestions(turn))
    with pytest.raises(ValueError, match='turn-mode question'):
        run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, [call])


def test_a_pipeline_saved_with_the_retired_auto_summarize_still_starts():
    saved = Owner(orgId='org-a', userId='alice', config=(('backend', 'memory'), ('auto_summarize', True)))
    _, reference = run_alternating_and_alone(
        NODE_DIR, 'memory_persistent', NODE_ID, [_ask(saved, 'hello', session_id='s1')]
    )
    assert len(_forwarded_questions(reference)) == 1
