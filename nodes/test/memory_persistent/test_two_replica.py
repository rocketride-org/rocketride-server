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
never sees it. The questions and answers are plain objects carrying the
``metadata`` the node reads, as the node's other tests use.
"""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib import IGlobalBase
from rocketlib.testing.credentials import StandInServer

from test.mocks.redis_fake import FakeRedis

from ..framework.replicas import NODES_DIR, Call, Caller, Owner, run_alternating_and_alone

NODE_DIR = NODES_DIR / 'memory_persistent'
NODE_ID = 'memory_1'

ALICE = Owner(orgId='org-a', userId='alice')
BOB = Owner(orgId='org-a', userId='bob')

#: The same two owners on the redis branch: both controls name one Redis connection.
ALICE_REDIS = Owner(
    orgId='org-a', userId='alice', config=(('connection', 'Persistent memory Redis'), ('backend', 'redis'))
)
BOB_REDIS = Owner(orgId='org-a', userId='bob', config=(('connection', 'Persistent memory Redis'), ('backend', 'redis')))


@pytest.fixture
def one_redis(monkeypatch):
    """Every control's connection names one fake Redis server; the redis client package is never installed."""
    server = FakeRedis()
    redis = ModuleType('redis')
    redis.Redis = lambda **kwargs: server
    monkeypatch.setitem(sys.modules, 'redis', redis)
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    # Each replica imports its own copy of the node, so the stand-in answers self.server on their shared base
    monkeypatch.setattr(IGlobalBase, 'server', StandInServer({'memory_redis': {'host': 'cache.example.com'}}))
    return server


def _text(value):
    """A stable text accessor (one function object, so outputs compare equal)."""
    return lambda: value


def _answer(owner, session, text, caller=None, **params):
    """One call carrying an answer for a session (from ``caller``, else the control's own user)."""
    answer = SimpleNamespace(metadata={'session_id': session}, getText=_text(text))
    return Call(owner=owner, params=params, caller=caller, invoke=lambda instance: instance.writeAnswers(answer))


def _question(owner, session, caller=None, **params):
    """One call carrying a question for a session (from ``caller``, else the control's own user)."""
    question = SimpleNamespace(metadata={'session_id': session})
    return Call(owner=owner, params=params, caller=caller, invoke=lambda instance: instance.writeQuestions(question))


def _history(owner, session):
    """One call reading a session's history; forwards each entry's op (the timestamps differ run to run)."""

    def invoke(instance):
        entries = instance._store().get_history(session, limit=0).get('entries', [])
        instance.instance.writeText(repr([(entry['op'], entry.get('summarized_count')) for entry in entries]))

    return Call(owner=owner, invoke=invoke)


def _texts(outputs):
    """The text each call forwarded."""
    return [args[0] for call in outputs for name, args in call if name == 'writeText']


def _contexts(outputs):
    """The memory context each forwarded question carried (None when it carried none)."""
    return [
        args[0].metadata.get('memory_context') for call in outputs for name, args in call if name == 'writeQuestions'
    ]


def _run(calls):
    """Play the calls alternately on two replicas and on one."""
    return run_alternating_and_alone(NODE_DIR, 'rocketride.memory_persistent', NODE_ID, calls)


def test_a_session_written_on_one_replica_is_read_on_the_other():
    calls = [
        _answer(ALICE, 's1', 'first'),
        _question(ALICE, 's1'),
        _answer(ALICE, 's1', 'second'),
        _question(ALICE, 's1'),
        _question(ALICE, 's2'),
    ]
    alternating, reference = _run(calls)
    assert alternating == reference
    assert _contexts(reference) == [
        {'last_answer': 'first', 'answer_count': 1},
        {'last_answer': 'second', 'answer_count': 2},
        None,
    ]


def test_per_call_settings_reach_the_store_on_either_replica():
    # A short history cap with summarization on: the session keeps working
    # whichever replica summarizes it
    calls = [_answer(ALICE, 's1', f'a{i}', max_history=2) for i in range(5)]
    calls += [_question(ALICE, 's1'), _history(ALICE, 's1')]
    alternating, reference = _run(calls)
    assert alternating == reference
    assert _contexts(reference) == [{'last_answer': 'a4', 'answer_count': 5}]
    # The cap of 2 held: ten writes left one summary and the newest write (the
    # default cap of 100 would have kept all ten)
    assert _texts(reference) == [repr([('summary', 2), ('put', None)])]


def test_another_owner_naming_the_same_session_never_sees_it():
    alice = [_answer(ALICE, 'shared', 'secret'), _question(ALICE, 'shared')]
    bob = [_question(BOB, 'shared'), _answer(BOB, 'shared', 'mine'), _question(BOB, 'shared')]
    together, _ = _run([alice[0], bob[0], bob[1], alice[1], bob[2]])
    contexts = _contexts(together)
    # Bob's first question finds nothing, Alice's finds only her own answer, Bob's last only his
    assert contexts == [None, {'last_answer': 'secret', 'answer_count': 1}, {'last_answer': 'mine', 'answer_count': 1}]


def test_two_callers_of_one_team_deployment_keep_their_own_sessions():
    """Two members calling one team deployment with one session id never see each other's."""
    # One control (a team's deployment), two members calling it with one session id:
    # a session is its caller's conversation, so neither sees the other's
    team_deployment = Owner(orgId='org-a', userId='publisher', owner_kind='team', rung='team')
    carol, dave = Caller(userId='carol', orgId='org-a'), Caller(userId='dave', orgId='org-a')
    calls = [
        _answer(team_deployment, 'shared', 'carol says', caller=carol),
        _question(team_deployment, 'shared', caller=dave),
        _answer(team_deployment, 'shared', 'dave says', caller=dave),
        _question(team_deployment, 'shared', caller=carol),
    ]
    alternating, reference = _run(calls)
    assert alternating == reference
    assert _contexts(reference) == [None, {'last_answer': 'carol says', 'answer_count': 1}]


def test_one_callers_two_pipelines_continue_one_session():
    """One caller's session id continues one conversation in every pipeline of theirs."""
    # The state keys carry no pipeline address: the caller's session id names one
    # conversation in every pipeline of theirs
    chat = Owner(orgId='org-a', userId='alice', address='acme.chat.webhook')
    support = Owner(orgId='org-a', userId='alice', address='acme.support.webhook')
    alternating, reference = _run([_answer(chat, 's1', 'from chat'), _question(support, 's1')])
    assert alternating == reference
    assert _contexts(reference) == [{'last_answer': 'from chat', 'answer_count': 1}]


def test_on_one_redis_another_owner_naming_the_same_session_never_sees_it(one_redis):
    # Both controls reach one Redis: each owner's sessions live in its own namespace
    alice = [_answer(ALICE_REDIS, 'shared', 'secret'), _question(ALICE_REDIS, 'shared')]
    bob = [_question(BOB_REDIS, 'shared'), _answer(BOB_REDIS, 'shared', 'mine'), _question(BOB_REDIS, 'shared')]
    together, alone = _run([alice[0], bob[0], bob[1], alice[1], bob[2]])
    assert together == alone
    contexts = _contexts(together)
    assert contexts == [None, {'last_answer': 'secret', 'answer_count': 1}, {'last_answer': 'mine', 'answer_count': 1}]
    # Both runs kept one namespace per owner in the one Redis: four session sets, each holding 'shared'
    session_sets = {key: members for key, members in one_redis._sets.items() if key.endswith(':__sessions__')}
    assert len(session_sets) == 4
    assert all(key.startswith('rr:memory:@') and members == {'shared'} for key, members in session_sets.items())
