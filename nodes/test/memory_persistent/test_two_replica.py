# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The two-replica test of memory_persistent (plan 4.3, 5.7, section 12).

The calls of one control alternate between two replicas, each with its own
import of the node and its own IGlobal, sharing only the server's state
store: a session written on one replica is read on the other, every answer
equals a single replica's, and another owner naming the same session id
never sees it. The calls carry real ``Question`` and ``Answer`` objects and
name their session with the per-call ``session_id`` parameter.
"""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from test.mocks.redis_fake import FakeRedis

from ai.common.schema import Answer, Question

from ..framework.replicas import NODES_DIR, Call, Caller, Owner, run_alternating_and_alone

NODE_DIR = NODES_DIR / 'memory_persistent'
NODE_ID = 'memory_1'

ALICE = Owner(orgId='org-a', userId='alice')
BOB = Owner(orgId='org-a', userId='bob')

#: The same two owners on the redis branch: both controls point at one Redis.
ALICE_REDIS = Owner(orgId='org-a', userId='alice', config=(('backend', 'redis'),))
BOB_REDIS = Owner(orgId='org-a', userId='bob', config=(('backend', 'redis'),))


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


def _answer(owner, session, text, caller=None, **params):
    """One call carrying an answer on the answers lane of a session (from ``caller``, else the control's own user)."""
    answer = Answer()
    answer.setAnswer(text)
    params = {'session_id': session, **params}
    return Call(owner=owner, params=params, caller=caller, invoke=lambda instance: instance.writeAnswers(answer))


def _question(owner, session, text='What did I say?', caller=None, **params):
    """One call carrying a question on the questions lane of a session (from ``caller``, else the control's own user)."""
    question = Question()
    question.addQuestion(text)
    params = {'session_id': session, **params}
    return Call(owner=owner, params=params, caller=caller, invoke=lambda instance: instance.writeQuestions(question))


def _histories(outputs):
    """The earlier turns each forwarded question carried, as (role, content) pairs."""
    return [
        [(item.role, item.content) for item in args[0].history or []]
        for call in outputs
        for name, args in call
        if name == 'writeQuestions'
    ]


def _run(calls):
    """Play the calls alternately on two replicas and on one."""
    return run_alternating_and_alone(NODE_DIR, 'memory_persistent', NODE_ID, calls)


def test_a_session_written_on_one_replica_is_read_on_the_other():
    calls = [
        _answer(ALICE, 's1', 'first'),
        _question(ALICE, 's1', 'q1'),
        _answer(ALICE, 's1', 'second'),
        _question(ALICE, 's1', 'q2'),
        _question(ALICE, 's2', 'q3'),
    ]
    alternating, reference = _run(calls)
    assert _histories(alternating) == _histories(reference)
    assert _histories(reference) == [
        [('assistant', 'first')],
        [('assistant', 'first'), ('user', 'q1'), ('assistant', 'second')],
        [],
    ]


def test_per_call_settings_reach_the_store_on_either_replica():
    # A short history cap: whichever replica serves a call, the session keeps its newest two turns
    calls = [_answer(ALICE, 's1', f'a{i}', max_history=2) for i in range(5)]
    calls.append(_question(ALICE, 's1', 'q', max_history=2))
    alternating, reference = _run(calls)
    assert _histories(alternating) == _histories(reference)
    # The default cap of 100 would have sent all five answers
    assert _histories(reference) == [[('assistant', 'a3'), ('assistant', 'a4')]]


def test_another_owner_naming_the_same_session_never_sees_it():
    alice = [_answer(ALICE, 'shared', 'secret'), _question(ALICE, 'shared', 'alice asks')]
    bob = [
        _question(BOB, 'shared', 'bob asks'),
        _answer(BOB, 'shared', 'mine'),
        _question(BOB, 'shared', 'bob asks again'),
    ]
    together, _ = _run([alice[0], bob[0], bob[1], alice[1], bob[2]])
    # Bob's first question finds nothing, Alice's finds only her own turn, Bob's last only his
    assert _histories(together) == [
        [],
        [('assistant', 'secret')],
        [('user', 'bob asks'), ('assistant', 'mine')],
    ]


def test_two_callers_of_one_team_deployment_keep_their_own_sessions():
    """Two members calling one team deployment with one session id never see each other's."""
    # One control (a team's deployment), two members calling it with one session id:
    # a session is its caller's conversation, so neither sees the other's
    team_deployment = Owner(orgId='org-a', userId='publisher', owner_kind='team', rung='team')
    carol, dave = Caller(userId='carol', orgId='org-a'), Caller(userId='dave', orgId='org-a')
    calls = [
        _answer(team_deployment, 'shared', 'carol says', caller=carol),
        _question(team_deployment, 'shared', 'dave asks', caller=dave),
        _answer(team_deployment, 'shared', 'dave says', caller=dave),
        _question(team_deployment, 'shared', 'carol asks', caller=carol),
    ]
    alternating, reference = _run(calls)
    assert _histories(alternating) == _histories(reference)
    assert _histories(reference) == [[], [('assistant', 'carol says')]]


def test_one_callers_two_pipelines_continue_one_session():
    """One caller's session id continues one conversation in every pipeline of theirs."""
    # The state keys carry no pipeline address: the caller's session id names one
    # conversation in every pipeline of theirs
    chat = Owner(orgId='org-a', userId='alice', address='acme.chat.webhook')
    support = Owner(orgId='org-a', userId='alice', address='acme.support.webhook')
    alternating, reference = _run([_answer(chat, 's1', 'from chat'), _question(support, 's1')])
    assert _histories(alternating) == _histories(reference)
    assert _histories(reference) == [[('assistant', 'from chat')]]


def test_on_one_redis_another_owner_naming_the_same_session_never_sees_it(one_redis):
    # Both controls reach one Redis: each owner's sessions live in its own namespace
    alice = [_answer(ALICE_REDIS, 'shared', 'secret'), _question(ALICE_REDIS, 'shared', 'alice asks')]
    bob = [
        _question(BOB_REDIS, 'shared', 'bob asks'),
        _answer(BOB_REDIS, 'shared', 'mine'),
        _question(BOB_REDIS, 'shared', 'bob asks again'),
    ]
    together, alone = _run([alice[0], bob[0], bob[1], alice[1], bob[2]])
    assert _histories(together) == _histories(alone)
    assert _histories(together) == [
        [],
        [('assistant', 'secret')],
        [('user', 'bob asks'), ('assistant', 'mine')],
    ]
    # Both runs kept one namespace per owner in the one Redis: four session sets, each holding 'shared'
    session_sets = {key: members for key, members in one_redis._sets.items() if key.endswith(':__sessions__')}
    assert len(session_sets) == 4
    assert all(key.startswith('rr:memory:@') and members == {'shared'} for key, members in session_sets.items())
