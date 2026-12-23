# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The conversation memory_persistent keeps for an agent (#3342).

Calls reach the node as an agent's do, through ``invoke`` with the channel's own
ops, on two replicas sharing only the server's state store (or one Redis).
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from types import ModuleType

import pytest
from rocketlib import IGlobalBase
from rocketlib.testing.credentials import StandInServer
from rocketlib.types import IInvokeConversation

from nodes.memory_persistent.memory_store import (
    MAX_CONVERSATION_CHARS,
    MAX_MESSAGE_CHARS,
    MAX_STATE_SESSIONS,
    PersistentMemoryStore,
    RedisBackend,
    StateBackend,
)
from test.mocks.redis_fake import FakeRedis

from ..framework.replicas import NODES_DIR, Call, Caller, Owner, run_alternating_and_alone

REDIS = (('connection', 'Persistent memory Redis'), ('backend', 'redis'))


@pytest.fixture(params=['memory', 'redis'])
def config(request, monkeypatch):
    """The node's stored config on each backend; every Redis connection reaches one fake server."""
    if request.param == 'memory':
        return ()
    server = FakeRedis()
    redis = ModuleType('redis')
    redis.Redis = lambda **kwargs: server
    monkeypatch.setitem(sys.modules, 'redis', redis)
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setattr(IGlobalBase, 'server', StandInServer({'memory_redis': {'host': 'cache.example.com'}}))
    return REDIS


def _append(owner, session, user, assistant, caller=None, **params):
    """One agent run saving its exchange."""
    op = IInvokeConversation.Append(user=user, assistant=assistant)
    return Call(owner=owner, caller=caller, params={'session_id': session, **params}, invoke=lambda i: i.invoke(op))


def _load(owner, session, caller=None, **params):
    """One agent run loading its conversation; the turns are forwarded as text."""

    def invoke(instance):
        op = IInvokeConversation.Load()
        instance.invoke(op)
        instance.instance.writeText(repr(op.turns))

    return Call(owner=owner, caller=caller, params={'session_id': session, **params}, invoke=invoke)


def _turns(calls):
    """What each load returned, with the calls alternating on two replicas and equal to one replica's."""
    alternating, alone = run_alternating_and_alone(
        NODES_DIR / 'memory_persistent', 'rocketride.memory_persistent', 'memory_1', calls
    )
    assert alternating == alone
    return [args[0] for call in alternating for name, args in call if name == 'writeText']


def _said(*exchanges):
    """The turns of these exchanges, as a load returns them."""
    roles = ('user', 'assistant')
    return repr([{'role': role, 'content': text} for pair in exchanges for role, text in zip(roles, pair)])


def test_a_conversation_continues_on_another_replica(config):
    alice = Owner(orgId='org-a', userId='alice', config=config)
    assert _turns(
        [
            _load(alice, 's1'),
            _append(alice, 's1', 'hi', 'hello'),
            _load(alice, 's1'),
            _append(alice, 's1', 'more', 'sure'),
            _load(alice, 's1'),
            _load(alice, 's2'),
        ]
    ) == [_said(), _said(('hi', 'hello')), _said(('hi', 'hello'), ('more', 'sure')), _said()]


def test_two_callers_naming_one_session_never_see_each_others(config):
    team = Owner(orgId='org-a', userId='publisher', owner_kind='team', rung='team', config=config)
    carol, dave = Caller(userId='carol', orgId='org-a'), Caller(userId='dave', orgId='org-a')
    assert _turns(
        [
            _append(team, 'shared', 'carol asks', 'a', caller=carol),
            _load(team, 'shared', caller=dave),
            _append(team, 'shared', 'dave asks', 'b', caller=dave),
            _load(team, 'shared', caller=carol),
            _load(team, 'shared', caller=dave),
        ]
    ) == [_said(), _said(('carol asks', 'a')), _said(('dave asks', 'b'))]


def test_a_call_with_no_session_id_keeps_nothing(config):
    alice = Owner(orgId='org-a', userId='alice', config=config)
    assert _turns([_append(alice, '', 'hi', 'hello'), _load(alice, '')]) == ['None']


def test_only_the_newest_exchanges_are_kept(config):
    alice = Owner(orgId='org-a', userId='alice', config=config)
    calls = [_append(alice, 's1', f'q{i}', f'a{i}', max_exchanges=2) for i in range(4)]
    # A later call with a higher limit shows what was stored, not what was returned
    assert _turns([*calls, _load(alice, 's1')]) == [_said(('q2', 'a2'), ('q3', 'a3'))]


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


@pytest.fixture(params=['state', 'redis'])
def store(request, state, monkeypatch):
    """The store over each backend."""
    if request.param == 'state':
        return PersistentMemoryStore(StateBackend(state))
    redis = ModuleType('redis')
    redis.Redis = lambda **kwargs: FakeRedis()
    monkeypatch.setitem(sys.modules, 'redis', redis)
    return PersistentMemoryStore(RedisBackend())


@pytest.mark.parametrize('session_id', ['a b', '../x', 'x' * 129])
def test_a_malformed_session_id_is_refused(store, session_id):
    with pytest.raises(ValueError, match='Invalid session_id'):
        store.load_turns(session_id)
    with pytest.raises(ValueError, match='Invalid session_id'):
        store.append_turns(session_id, 'q', 'a')


def test_a_long_message_is_cut_and_marked(store):
    store.append_turns('s1', 'x' * (MAX_MESSAGE_CHARS + 1), 'a')
    content = store.load_turns('s1')[0]['content']
    assert len(content) == MAX_MESSAGE_CHARS
    assert content.endswith('[cut]')


def test_a_conversation_stays_within_its_size_whatever_the_text(store):
    # An emoji is the longest a character gets in JSON: the state store refuses a value over 512 KiB
    long = '\U0001f600' * MAX_MESSAGE_CHARS
    for _ in range(4):
        store.append_turns('s1', long, long)
    store.append_turns('s1', 'last question', 'last answer')
    turns = store.load_turns('s1')
    assert sum(len(turn['content']) for turn in turns) <= MAX_CONVERSATION_CHARS
    assert turns[-1]['content'] == 'last answer'


def test_deleting_a_session_forgets_its_conversation(store):
    store.append_turns('s1', 'q', 'a')
    assert store.delete_session('s1')['ok']
    store.append_turns('s1', 'new', 'b')
    assert [turn['content'] for turn in store.load_turns('s1')] == ['new', 'b']


def test_a_new_conversation_takes_the_place_of_the_one_used_longest_ago(state):
    store = PersistentMemoryStore(StateBackend(state))
    for i in range(MAX_STATE_SESSIONS):
        store.append_turns(f's{i}', 'q', 'a')
    store.append_turns('s0', 'again', 'a')  # s0 is the oldest, and in use
    store.append_turns('new', 'q', 'a')

    assert store.load_turns('new')
    assert len(store.load_turns('s0')) == 4
    assert store.load_turns('s1') == []
    assert len(store.list_sessions()) == MAX_STATE_SESSIONS


def test_exchanges_saved_at_once_are_all_kept(state):
    store = PersistentMemoryStore(StateBackend(state))
    with ThreadPoolExecutor(8) as pool:
        # Each thread runs in a copy of the context, which names the harness's engine
        saves = [pool.submit(copy_context().run, store.append_turns, 's1', f'q{i}', f'a{i}') for i in range(8)]
        for save in saves:
            save.result()
    turns = store.load_turns('s1')
    assert sorted(turn['content'] for turn in turns if turn['role'] == 'user') == [f'q{i}' for i in range(8)]
    # A question is always followed by its own answer
    assert all(q['content'][1:] == a['content'][1:] for q, a in zip(turns[::2], turns[1::2]))


class _Interrupted:
    """``target``, with ``between`` run once just before its method ``name`` is called for the first time."""

    def __init__(self, target, name, between):
        self._target, self._name, self._between = target, name, between

    def __getattr__(self, name):
        if name == self._name and self._between is not None:
            between, self._between = self._between, None
            between()
        return getattr(self._target, name)


def test_a_conversation_used_as_it_is_about_to_be_replaced_is_kept(state):
    store = PersistentMemoryStore(StateBackend(state))
    for i in range(MAX_STATE_SESSIONS):
        store.append_turns(f's{i}', 'q', 'a')

    # s0 is chosen as the oldest; before its lock is taken, another call adds to it
    late = StateBackend(_Interrupted(state, 'lock', lambda: store.append_turns('s0', 'again', 'a')))
    late.replace_oldest('new')

    assert len(store.load_turns('s0')) == 4
    assert 'new' in store.list_sessions()
    assert store.load_turns('s1') == []


def test_new_conversations_started_at_once_when_full_are_all_saved(state):
    store = PersistentMemoryStore(StateBackend(state))
    for i in range(MAX_STATE_SESSIONS):
        store.append_turns(f'old{i}', 'q', 'a')
    with ThreadPoolExecutor(8) as pool:
        saves = [pool.submit(copy_context().run, store.append_turns, f'new{i}', 'q', 'a') for i in range(8)]
        for save in saves:
            save.result()
    assert all(store.load_turns(f'new{i}') for i in range(8))
    assert len(store.list_sessions()) == MAX_STATE_SESSIONS


@pytest.fixture
def redis_server(monkeypatch):
    """One fake Redis server every backend of the test connects to."""
    server = FakeRedis()
    redis = ModuleType('redis')
    redis.Redis = lambda **kwargs: server
    monkeypatch.setitem(sys.modules, 'redis', redis)
    return server


META = 'rr:memory:s1:__meta__'


def _turns_keys(server):
    return [key for key in server._lists if ':__turns__' in key]


def test_on_redis_the_conversation_expires_with_its_session(redis_server):
    store = PersistentMemoryStore(RedisBackend(), session_ttl_hours=1)
    store.append_turns('s1', 'q', 'a')
    (turns_key,) = _turns_keys(redis_server)
    assert 0 < redis_server.pttl(turns_key) <= 3_600_000


@pytest.mark.parametrize('step', ['pipeline', 'delete'], ids=['before-the-save', 'before-the-cleanup'])
@pytest.mark.parametrize('recreated', [True, False], ids=['recreated', 'expired'])
def test_on_redis_no_exchange_is_lost_when_the_session_expires_during_a_save(redis_server, step, recreated):
    """Replica A saves as the session expires; replica B starts it again at either point of A's save."""
    a, b = (PersistentMemoryStore(RedisBackend(), session_ttl_hours=1) for _ in range(2))
    a.append_turns('s1', 'old', '-')

    def restart():
        redis_server.delete(META)
        if recreated:
            b.append_turns('s1', 'from b', '-')

    if step == 'delete':
        # A must find the session gone to reach its cleanup: it expires before A saves
        a.backend._client = _Interrupted(
            _Interrupted(redis_server, 'pipeline', lambda: redis_server.delete(META)), 'delete', restart
        )
    else:
        a.backend._client = _Interrupted(redis_server, 'pipeline', restart)
    a.append_turns('s1', 'from a', '-')

    asked = [turn['content'] for turn in b.load_turns('s1') if turn['role'] == 'user']
    assert asked == (['from b', 'from a'] if recreated else ['from a'])
    # B's session is still listed, and nothing of the expired one is left to be read
    assert b.list_sessions() == ['s1']
    assert b.delete_session('s1')['ok'] and b.load_turns('s1') == []


def test_on_redis_two_replicas_starting_a_conversation_at_once_share_it(redis_server):
    a, b = (PersistentMemoryStore(RedisBackend(), session_ttl_hours=1) for _ in range(2))
    # A finds no session; before it creates one, B does and saves
    a.backend._client = _Interrupted(redis_server, 'pipeline', lambda: b.append_turns('s1', 'from b', '-'))
    a.append_turns('s1', 'from a', '-')
    assert [turn['content'] for turn in a.load_turns('s1')] == ['from b', '-', 'from a', '-']


def test_on_redis_a_session_created_before_conversations_were_kept_can_hold_one(redis_server):
    store = PersistentMemoryStore(RedisBackend())
    store.create_session('s1')
    del redis_server._hashes[META]['turns']
    store.append_turns('s1', 'q', 'a')
    assert [turn['content'] for turn in store.load_turns('s1')] == ['q', 'a']
