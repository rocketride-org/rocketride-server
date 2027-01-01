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
The engine map (``ai.modules.task.engine_map``): its rows, and the feed that sends them.

The controls are real ``TaskControl`` objects and the IGlobal sets a real
``GlobalSlotRegistry``; an engine is a stand-in carrying the attributes the
rows read, and a viewer a stand-in connection. The six cases of the mockup: a
shared engine with three holders, a private engine, a listener engine, a
dormant task, a restarted task with a pipe draining on its old engine, and an
old IGlobal set being released.
"""

import asyncio
import time
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from rocketride import EVENT_TYPE
from ai.modules.task.engine_map import EngineMapFeed, build_engine_map, engine_ref, feed_of
from ai.modules.task.global_slots import GlobalSlotRegistry
from ai.modules.task.task_control import Drain, EngineShape, OpenPipe, TaskControl
from ai.modules.task.types import EngineState

PIPELINE = {
    'schema': 2,
    'name': 'Support bot',
    'components': [
        {'id': 'chat_1', 'provider': 'chat'},
        {'id': 'llm_1', 'provider': 'llm_openai'},
    ],
}


def _engine(key, *, shared=False, self_driven=False, state=EngineState.RUNNING, holds=()):
    """A stand-in engine: what the rows read of a ``TaskEngine``."""
    return SimpleNamespace(
        engine_key=key,
        shared=shared,
        self_driven=self_driven,
        state=state,
        source='chat_1',
        dormant_reason=None,
        listener_restart_notice=None,
        holds=frozenset(holds),
        global_slots=GlobalSlotRegistry(),
        _pipeline=PIPELINE,
        _threads=4,
        _launch=SimpleNamespace(pid=4242),
        _status=SimpleNamespace(
            startTime=4000.0, status='Working', metrics=SimpleNamespace(cpu_percent=12.4, cpu_memory_mb=300.2)
        ),
    )


def _control(n, engine, *, user='user-1', **fields):
    """A real control named by ``n``, holding ``engine``."""
    key = f'=control/{n:032x}'
    return TaskControl(
        id='acme.bot.chat_1',
        control_id=key,
        key=key,
        address='acme.bot.chat_1',
        userId=user,
        caller_id=user,
        orgId='org-1',
        owner_kind='user',
        project_id='bot',
        source='chat_1',
        pipeline=PIPELINE,
        global_key=f'gk-{n}',
        task=engine,
        **fields,
    )


def _built(engine, control, node='chat_1', *, user=None, global_key=None, incarnation=1, action='built'):
    """Apply one slot announcement of ``control`` to the engine's registry."""
    body = {
        'action': action,
        'node': node,
        'controlId': control.key if control is not None else '',
        'orgId': 'org-1' if control is not None else '',
        'userId': (user or control.userId) if control is not None else '',
        'globalKey': (global_key or control.global_key) if control is not None else '',
        'incarnation': incarnation,
        'stackIndex': 0,
    }
    holders = {control.key} if control is not None else set()
    assert engine.global_slots.apply(body, 4500.0, holders) is not None


def _map(controls, operator=True, connections=()):
    """The map of ``controls`` as one viewer is sent it."""
    return build_engine_map(controls, connections, operator)


def _row(rows, control):
    """The control's row."""
    return next(row for row in rows['controls'] if row['controlId'] == control.control_id)


# ---------------------------------------------------------------------------
# The rows
# ---------------------------------------------------------------------------


def test_three_controls_on_one_shared_engine_point_to_the_same_engine_row():
    """A shared engine is one row; each holder has its own row, its own user and its own set."""
    engine = _engine('shape-hash', shared=True)
    controls = [_control(n, engine, user=f'user-{n}') for n in (1, 2, 3)]
    engine.holds = frozenset(c.key for c in controls)
    for control in controls:
        _built(engine, control)

    rows = _map(controls)

    assert len(rows['engines']) == 1
    assert rows['engines'][0]['kind'] == 'shared'
    assert rows['engines'][0]['holders'] == 3
    assert rows['engines'][0]['shape'] == ['chat', 'llm_openai']
    assert {row['engineId'] for row in rows['controls']} == {engine_ref(engine)}
    assert [row['userId'] for row in rows['controls']] == ['user-1', 'user-2', 'user-3']
    assert sorted(row['controlId'] for row in rows['globalSets']) == sorted(c.control_id for c in controls)
    assert all(row['state'] == 'ready' and row['current'] for row in rows['globalSets'])


def test_a_private_engines_process_figures_go_to_whoever_sees_its_control():
    """A private engine serves one owner's controls: its key, pid, CPU and memory are theirs to read."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    engine.holds = frozenset({control.key})

    viewer = _map([control], operator=False)['engines'][0]

    assert viewer['kind'] == 'private'
    assert (viewer['key'], viewer['pid']) == ('shape-hash:user-1', 4242)
    assert (viewer['cpuPercent'], viewer['memoryMb'], viewer['holders']) == (12, 300, 1)


def test_a_shared_engines_process_figures_go_to_an_operator_only():
    """A shared engine's figures are every holder's work: a holder is sent its kind, shape and state alone."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    engine.holds = frozenset({control.key, 'someone-else'})

    operator = _map([control], operator=True)['engines'][0]
    holder = _map([control], operator=False)['engines'][0]

    assert (operator['key'], operator['holders']) == ('shape-hash', 2)
    assert set(holder) == {'id', 'kind', 'shape', 'state', 'startTime'}


def test_a_holder_of_a_shared_engine_reads_its_own_counts_and_none_of_the_engines_status():
    """The row is the control's own: its bindings in flight, and no status line of a shared engine."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    control.stats.totalCount = 5
    control.stats.completed(10)
    control.stats.completed(10)

    row = _row(_map([control], operator=False), control)

    assert row['requestsInFlight'] == 3
    assert row['status'] is None
    assert (row['stats']['completed'], row['stats']['completedSize']) == (2, 20)


def test_a_listener_engines_own_set_belongs_to_its_one_control():
    """A self-driven engine's default set names no control: it is shown on the one control that holds the engine."""
    engine = _engine('shape-hash~control:org-1', self_driven=True)
    control = _control(1, engine)
    engine.holds = frozenset({control.key})
    _built(engine, None)

    rows = _map([control])

    assert rows['engines'][0]['kind'] == 'self-driven'
    assert [row['controlId'] for row in rows['globalSets']] == [control.control_id]


def test_a_listener_engines_own_set_is_its_current_set():
    """The default set carries no configuration key, while its control has one: it is still the set the engine runs on."""
    engine = _engine('shape-hash~control:org-1', self_driven=True)
    control = _control(1, engine)
    engine.holds = frozenset({control.key})
    _built(engine, None)

    (found,) = _map([control])['globalSets']

    assert (found['globalKey'], found['state'], found['current']) == ('', 'ready', True)


def test_a_dormant_control_points_to_no_engine_and_its_stopped_engine_is_not_listed():
    """An engine that stopped has no process: the control reads dormant and holds nothing in the map."""
    engine = _engine('shape-hash:user-1', state=EngineState.STOPPED)
    engine.dormant_reason = 'ttl'
    control = _control(1, engine)

    rows = _map([control])

    assert _row(rows, control)['state'] == 'dormant'
    assert _row(rows, control)['engineId'] is None
    assert rows['engines'] == []


def test_a_restarted_control_awaits_a_request_while_its_pipe_drains_on_the_old_engine():
    """The control points to no engine yet; the old engine is listed through the drain and the open pipe."""
    old = _engine('old-shape', shared=True)
    control = _control(1, old)
    old.holds = frozenset({control.key})
    control.moved_to = EngineShape(key='new-shape', shared=True, threads=4)
    control.draining = [Drain(engine=old, global_key='gk-old')]
    control.open_pipes = {
        3: [OpenPipe(engine=old, trace_id='chat_1.7.1', correlation_id='c1', opener=('user-1', 'org-1', ''), bytes=64)]
    }
    _built(old, control, global_key='gk-old')

    rows = _map([control])
    row = _row(rows, control)

    assert row['state'] == 'awaiting'
    assert row['engineId'] is None
    assert [(d['engineId'], d['globalKey']) for d in row['draining']] == [(engine_ref(old), 'gk-old')]
    assert row['draining'][0]['since'] == control.draining[0].since
    assert row['openPipes'] == [
        {
            'engineId': engine_ref(old),
            'slot': 3,
            'traceId': 'chat_1.7.1',
            'bytes': 64,
            'openerId': 'user-1',
            'openerName': None,
        }
    ]
    assert [engine['id'] for engine in rows['engines']] == [engine_ref(old)]
    # The set the draining requests run on is the drain's own, so it is the current one there
    assert [(s['globalKey'], s['current']) for s in rows['globalSets']] == [('gk-old', True)]


def test_an_old_configurations_set_is_shown_releasing_beside_the_new_one():
    """One control, one engine, two sets: the earlier configuration's is releasing and not current."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    engine.holds = frozenset({control.key})
    _built(engine, control, global_key='gk-before')
    _built(engine, control, global_key='gk-before', action='releasing')
    _built(engine, control, incarnation=2)

    sets = {row['globalKey']: row for row in _map([control])['globalSets']}

    assert (sets['gk-before']['state'], sets['gk-before']['current']) == ('releasing', False)
    assert sets['gk-before']['releasingSince'] == 4500.0
    assert (sets['gk-1']['state'], sets['gk-1']['current']) == ('ready', True)
    assert sets['gk-1']['releasingSince'] is None
    assert sets['gk-before']['id'] != sets['gk-1']['id']


def test_one_control_has_a_set_for_each_of_its_callers():
    """Two callers of one control on one engine are two sets, each with its caller."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    engine.holds = frozenset({control.key})
    _built(engine, control, user='user-1')
    _built(engine, control, user='user-9', incarnation=2)

    callers = sorted(row['callerId'] for row in _map([control])['globalSets'])

    assert callers == ['user-1', 'user-9']


def test_a_set_of_a_control_the_viewer_does_not_see_is_left_out():
    """Only the listed controls' sets are in the map, whatever else the engine holds."""
    engine = _engine('shape-hash', shared=True)
    mine, other = _control(1, engine, user='user-1'), _control(2, engine, user='user-2')
    engine.holds = frozenset({mine.key, other.key})
    _built(engine, mine)
    _built(engine, other)

    rows = _map([mine])

    assert [row['controlId'] for row in rows['controls']] == [mine.control_id]
    assert [row['controlId'] for row in rows['globalSets']] == [mine.control_id]


def test_names_come_from_the_accounts_of_the_open_connections():
    """A user or org with a connection open has a name; one without has the id alone."""
    engine = _engine('shape-hash', shared=True)
    known, unknown = _control(1, engine, user='user-1'), _control(2, engine, user='user-2')
    connection = SimpleNamespace(
        _account_info=SimpleNamespace(
            userId='user-1', displayName='Ada', email='', organization={'id': 'org-1', 'name': 'Acme'}
        )
    )

    rows = _map([known, unknown], connections=[connection])

    assert (_row(rows, known)['userName'], _row(rows, known)['orgName']) == ('Ada', 'Acme')
    assert _row(rows, unknown)['userName'] is None


# ---------------------------------------------------------------------------
# Failing
# ---------------------------------------------------------------------------


def test_three_failed_bindings_in_a_row_read_as_failing_and_one_that_completes_clears_it():
    """Failing is about now: the streak of failures, never the lifetime count."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)

    control.stats.failed()
    control.stats.failed()
    assert _row(_map([control]), control)['failing'] is False

    control.stats.failed()
    row = _row(_map([control]), control)
    assert (row['failing'], row['failingReason'], row['stats']['failedStreak']) == (True, 'requests', 3)

    control.stats.completed()
    row = _row(_map([control]), control)
    assert (row['failing'], row['stats']['failed']) == (False, 3)


def test_a_control_whose_engine_crashed_and_has_not_come_back_reads_as_failing():
    """An engine that crashed after it ran leaves its control dormant and failing until a request starts it again."""
    engine = _engine('shape-hash:user-1', state=EngineState.STOPPED)
    engine.dormant_reason = 'crash'
    control = _control(1, engine)

    row = _row(_map([control]), control)

    assert (row['state'], row['failing'], row['failingReason']) == ('dormant', True, 'engine')


def test_an_engine_that_stopped_idle_is_dormant_and_not_failing():
    """Stopping on the inactivity timer is no failure."""
    engine = _engine('shape-hash:user-1', state=EngineState.STOPPED)
    engine.dormant_reason = 'ttl'
    control = _control(1, engine)

    assert _row(_map([control]), control)['failing'] is False


# ---------------------------------------------------------------------------
# The feed: one snapshot, then what changed
# ---------------------------------------------------------------------------


def _viewer(conn_id, *, visible=None, operator=True):
    """A stand-in subscribed connection that sees ``visible`` (None: every control)."""
    conn = SimpleNamespace(
        _monitors={'*': EVENT_TYPE.DASHBOARD},
        _session_epoch=1,
        _account_info=None,
        send_event=AsyncMock(),
        get_connection_id=lambda: conn_id,
        scope=(visible, operator),
    )
    conn.engine_map_scope = lambda controls: conn.scope
    return conn


def _server(controls, conns, send_within=None):
    """A stand-in server holding ``controls`` and the connections; its bounded send awaits the send unless given another."""

    async def deliver(conn_id, send, what):
        await send

    return SimpleNamespace(
        _task_control={c.key: c for c in controls},
        _connections={c.get_connection_id(): c for c in conns},
        _send_within=send_within or deliver,
        debug_message=MagicMock(),
    )


def _stalls_until(gate, delivered):
    """A ``send_event`` that waits for ``gate`` while it is unset, and records each body it delivered."""

    async def send_event(event, body):
        await gate.wait()
        delivered.append(body)

    return send_event


#: Turns of the event loop a test gives the feed's concurrent sends: a count of scheduling steps, not a time
_LOOP_TURNS = 10


def _bodies(conn):
    """The bodies of the dashboard events ``conn`` was sent."""
    assert all(call.args == ('apaevt_dashboard',) for call in conn.send_event.await_args_list)
    return [call.kwargs['body'] for call in conn.send_event.await_args_list]


@pytest.mark.asyncio
async def test_a_subscriber_is_sent_the_whole_map_once_and_nothing_while_nothing_changes():
    """The snapshot is the picture; a tick with no change sends no event."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    conn = _viewer(1)
    feed = EngineMapFeed(_server([control], [conn]))
    try:
        await feed.attach(conn)
        await feed.tick()
        await feed.tick()
    finally:
        feed.stop()

    (snapshot,) = _bodies(conn)
    assert (snapshot['action'], snapshot['seq']) == ('engine_map', 0)
    assert [row['controlId'] for row in snapshot['controls']] == [control.control_id]
    assert [row['id'] for row in snapshot['engines']] == [engine_ref(engine)]


@pytest.mark.asyncio
async def test_a_change_sends_the_changed_row_whole_and_only_that_row():
    """A pipe opening on one control sends that control's row; the other control and the engine are not resent."""
    engine = _engine('shape-hash', shared=True)
    first, second = _control(1, engine), _control(2, engine)
    conn = _viewer(1)
    feed = EngineMapFeed(_server([first, second], [conn]))
    try:
        await feed.attach(conn)
        first.open_pipes = {
            1: [OpenPipe(engine=engine, trace_id='chat_1.1.1', correlation_id='c', opener=('user-1', 'org-1', ''))]
        }
        await feed.tick()
    finally:
        feed.stop()

    update = _bodies(conn)[1]
    assert (update['action'], update['seq']) == ('engine_map_update', 1)
    assert [row['controlId'] for row in update['controls']] == [first.control_id]
    assert len(update['controls'][0]['openPipes']) == 1 and 'rung' in update['controls'][0]
    assert (update['engines'], update['globalSets']) == ([], [])
    assert update['removed'] == {'controls': [], 'engines': [], 'globalSets': []}


@pytest.mark.asyncio
async def test_a_control_that_ended_and_the_engine_it_alone_pointed_to_are_removed():
    """Rows that left are named by id: the control, its set, and the engine nothing listed points to any more."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    engine.holds = frozenset({control.key})
    _built(engine, control)
    conn = _viewer(1)
    server = _server([control], [conn])
    feed = EngineMapFeed(server)
    try:
        await feed.attach(conn)
        set_id = _bodies(conn)[0]['globalSets'][0]['id']
        del server._task_control[control.key]
        await feed.tick()
    finally:
        feed.stop()

    update = _bodies(conn)[1]
    assert update['removed'] == {
        'controls': [control.control_id],
        'engines': [engine_ref(engine)],
        'globalSets': [set_id],
    }


@pytest.mark.asyncio
async def test_each_viewer_is_sent_only_the_controls_it_sees_on_a_shared_engine():
    """Two holders of one shared engine: each gets its own control and set, the engine without figures."""
    engine = _engine('shape-hash', shared=True)
    mine, theirs = _control(1, engine, user='user-1'), _control(2, engine, user='user-2')
    engine.holds = frozenset({mine.key, theirs.key})
    _built(engine, mine)
    _built(engine, theirs)
    me, them = _viewer(1, visible={mine.key}, operator=False), _viewer(2, visible={theirs.key}, operator=False)
    feed = EngineMapFeed(_server([mine, theirs], [me, them]))
    try:
        await feed.attach(me)
        await feed.attach(them)
        theirs.stats.totalCount += 1
        await feed.tick()
    finally:
        feed.stop()

    snapshot = _bodies(me)[0]
    assert [row['controlId'] for row in snapshot['controls']] == [mine.control_id]
    assert [row['controlId'] for row in snapshot['globalSets']] == [mine.control_id]
    assert 'holders' not in snapshot['engines'][0] and 'cpuPercent' not in snapshot['engines'][0]
    # The other holder's request changed the other holder's row alone: this viewer hears nothing of it
    assert len(_bodies(me)) == 1
    assert [row['controlId'] for row in _bodies(them)[1]['controls']] == [theirs.control_id]
    assert theirs.control_id not in str(_bodies(me))
    assert 'user-2' not in str(_bodies(me))


@pytest.mark.asyncio
async def test_a_run_the_viewer_stops_seeing_is_removed_from_its_map():
    """Sight is judged every tick: a run that left it is removed, though it still runs."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    conn = _viewer(1, visible={control.key}, operator=False)
    feed = EngineMapFeed(_server([control], [conn]))
    try:
        await feed.attach(conn)
        conn.scope = (set(), False)
        await feed.tick()
    finally:
        feed.stop()

    assert _bodies(conn)[1]['removed']['controls'] == [control.control_id]


@pytest.mark.asyncio
async def test_a_viewer_who_unsubscribed_changed_session_or_left_is_fed_nothing_more():
    """No DASHBOARD bit, another session or a closed connection: the feed forgets the viewer."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    unsubscribed, resigned, closed = (_viewer(n) for n in (1, 2, 3))
    server = _server([control], [unsubscribed, resigned, closed])
    feed = EngineMapFeed(server)
    try:
        for conn in (unsubscribed, resigned, closed):
            await feed.attach(conn)
        unsubscribed._monitors = {'*': EVENT_TYPE.SUMMARY}
        resigned._session_epoch = 2
        del server._connections[3]
        control.stats.totalCount += 1
        await feed.tick()
        assert feed.viewers == 0
    finally:
        feed.stop()

    assert [len(_bodies(conn)) for conn in (unsubscribed, resigned, closed)] == [1, 1, 1]


def _sent(conn):
    """Each event ``conn`` was sent, as its action, its seq and the ids of the controls it carries."""
    return [(body['action'], body['seq'], [row['controlId'] for row in body['controls']]) for body in _bodies(conn)]


@pytest.mark.asyncio
async def test_a_viewer_whose_permission_lapsed_is_cleared_kept_and_sent_the_whole_map_when_it_returns():
    """The subscription stands while the permission is away: one empty map, nothing more, then the whole map."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    conn = _viewer(1, visible={control.key}, operator=False)
    feed = EngineMapFeed(_server([control], [conn]))
    try:
        await feed.attach(conn)
        conn.scope = None
        await feed.tick()
        control.stats.totalCount += 1
        await feed.tick()
        kept = feed.viewers
        conn.scope = ({control.key}, False)
        await feed.tick()
        await feed.tick()
    finally:
        feed.stop()

    assert kept == 1
    assert _sent(conn) == [
        ('engine_map', 0, [control.control_id]),
        ('engine_map', 0, []),
        ('engine_map', 0, [control.control_id]),
    ]
    cleared = _bodies(conn)[1]
    assert (cleared['engines'], cleared['globalSets']) == ([], [])
    # Only the cleared map is marked: the client tells "you may not see this" from "nothing is running"
    assert ['lapsed' in body for body in _bodies(conn)] == [False, True, False]
    assert cleared['lapsed'] is True
    assert _bodies(conn)[2]['controls'][0]['stats']['total'] == control.stats.totalCount


@pytest.mark.asyncio
async def test_a_subscription_made_after_its_viewer_was_forgotten_mid_send_goes_out_after_that_send():
    """The turn is the connection's: a snapshot asked for while an update to a forgotten viewer is being sent waits for it."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    conn = _viewer(1)
    gate, started, delivered = asyncio.Event(), [], []
    gate.set()

    async def send_event(event, body):
        started.append(body['action'])
        await gate.wait()
        delivered.append(body['action'])

    conn.send_event = send_event
    feed = EngineMapFeed(_server([control], [conn]))
    try:
        await feed.attach(conn)
        control.stats.totalCount += 1
        gate.clear()
        tick = asyncio.create_task(feed.tick())
        for _ in range(_LOOP_TURNS):
            await asyncio.sleep(0)
        # The update's send is under way. The client drops its subscription and subscribes again
        feed.detach(conn)
        again = asyncio.create_task(feed.attach(conn))
        for _ in range(_LOOP_TURNS):
            await asyncio.sleep(0)
        started_while_the_update_was_out = list(started)
        gate.set()
        await tick
        await again
    finally:
        feed.stop()

    assert started_while_the_update_was_out == ['engine_map', 'engine_map_update']
    assert delivered == ['engine_map', 'engine_map_update', 'engine_map']


@pytest.mark.asyncio
async def test_the_turn_of_a_connection_that_closed_is_forgotten():
    """
    A connection's turn is kept while it is open, with or without a viewer, and dropped once it is gone.

    This pins the feed's housekeeping only (it reads ``_slots``, which the code before did not have, so it
    is no witness of the earlier behaviour). What the kept turn is for is witnessed by
    ``test_a_subscription_made_after_its_viewer_was_forgotten_mid_send_goes_out_after_that_send``.
    """
    control = _control(1, _engine('shape-hash:user-1'))
    stays, leaves = _viewer(1), _viewer(2)
    server = _server([control], [stays, leaves])
    feed = EngineMapFeed(server)
    try:
        await feed.attach(stays)
        await feed.attach(leaves)
        feed.detach(leaves)
        await feed.tick()
        kept_while_open = sorted(feed._slots)
        del server._connections[leaves.get_connection_id()]
        await feed.tick()
        kept_once_closed = sorted(feed._slots)
    finally:
        feed.stop()

    assert (kept_while_open, kept_once_closed) == ([1, 2], [1])


@pytest.mark.asyncio
async def test_a_subscription_made_while_the_permission_is_away_is_told_so_and_sent_the_map_when_it_returns():
    """The scope lapsed before the subscription's snapshot was sent: one empty map marked lapsed, then the map follows the permission back."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    conn = _viewer(1, visible={control.key}, operator=False)
    conn.scope = None
    feed = EngineMapFeed(_server([control], [conn]))
    try:
        await feed.attach(conn)
        await feed.tick()
        kept, sent_while_away = feed.viewers, len(_bodies(conn))
        conn.scope = ({control.key}, False)
        await feed.tick()
    finally:
        feed.stop()

    assert (kept, sent_while_away) == (1, 1)
    assert _sent(conn) == [('engine_map', 0, []), ('engine_map', 0, [control.control_id])]
    assert ['lapsed' in body for body in _bodies(conn)] == [True, False]


@pytest.mark.asyncio
async def test_a_viewer_of_an_empty_map_whose_permission_lapsed_is_told_once():
    """Nothing runs and the client holds no rows: the lapse is still said, once, or the page goes on reporting an idle server."""
    conn = _viewer(1, visible=set(), operator=False)
    feed = EngineMapFeed(_server([], [conn]))
    try:
        await feed.attach(conn)
        conn.scope = None
        await feed.tick()
        await feed.tick()
        told = [(body['action'], body.get('lapsed')) for body in _bodies(conn)]
        conn.scope = (set(), False)
        await feed.tick()
        conn.scope = None
        await feed.tick()
    finally:
        feed.stop()

    # The subscription's empty map, then the lapse once however many ticks pass
    assert told == [('engine_map', None), ('engine_map', True)]
    # The permission returned (an unmarked map) and lapsed again: said again
    assert [body.get('lapsed') for body in _bodies(conn)] == [None, True, None, True]


@pytest.mark.asyncio
async def test_an_idle_control_reads_the_same_last_activity_every_tick():
    """Idle time is never pushed: the row carries when the control was last active, which does not move by itself."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    conn = _viewer(1)
    feed = EngineMapFeed(_server([control], [conn]))
    try:
        await feed.attach(conn)
        time.sleep(0.05)
        await feed.tick()
    finally:
        feed.stop()

    assert len(_bodies(conn)) == 1


# ---------------------------------------------------------------------------
# The feed: who is sent what is judged at the send
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['reauthenticated', 'permission lapsed', 'run no longer visible'])
async def test_an_update_is_judged_when_it_is_sent_not_when_it_was_built(change):
    """A session or a sight that changes after an update was handed to its bounded send is the one that judges it."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    conn = _viewer(1, visible={control.key}, operator=False)

    async def send_within(conn_id, send, what):
        # The change lands between the feed handing the update over and the send running
        if change == 'reauthenticated':
            conn._session_epoch += 1
            conn._monitors.clear()
        elif change == 'permission lapsed':
            conn.scope = None
        else:
            conn.scope = (set(), False)
        await send

    feed = EngineMapFeed(_server([control], [conn], send_within))
    try:
        await feed.attach(conn)
        control.stats.totalCount += 1
        await feed.tick()
    finally:
        feed.stop()

    # The changed row of the run went to no one: the new session, or a viewer that no longer sees it
    sent_rows = [row for body in _bodies(conn)[1:] for row in body['controls']]
    assert sent_rows == []


@pytest.mark.asyncio
async def test_an_update_queued_for_a_viewer_a_new_subscription_replaced_is_not_sent():
    """A connection that subscribes again while its update waits behind another viewer's send is sent no update of the old map."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    replaced, other = _viewer(1), _viewer(2)

    async def send_within(conn_id, send, what):
        if conn_id == other.get_connection_id() and control.key in server._task_control:
            # While the other viewer's send is under way, the task ends and the first connection subscribes again
            del server._task_control[control.key]
            await feed.attach(replaced)
        await send

    server = _server([control], [replaced, other], send_within)
    feed = EngineMapFeed(server)
    try:
        await feed.attach(other)
        await feed.attach(replaced)
        control.stats.totalCount += 1
        await feed.tick()
        await feed.tick()
    finally:
        feed.stop()

    # The new snapshot (no task) is the last word: the old update would have brought the ended task back
    actions = [(body['action'], body['seq'], len(body['controls'])) for body in _bodies(replaced)]
    assert actions == [('engine_map', 0, 1), ('engine_map', 0, 0)]


@pytest.mark.asyncio
async def test_an_update_that_was_not_delivered_is_repaired_by_a_snapshot_on_the_next_tick():
    """The update removing the last task times out; nothing else changes, and the next tick still sends the map without it."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    conn = _viewer(1)
    gate, delivered = asyncio.Event(), []
    gate.set()
    conn.send_event = AsyncMock(side_effect=_stalls_until(gate, delivered))

    async def send_within(conn_id, send, what):
        # The bound runs out while the client is not reading: the send is cancelled and the event lost
        sending = asyncio.ensure_future(send)
        await asyncio.sleep(0)
        if not sending.done():
            sending.cancel()
            with suppress(asyncio.CancelledError):
                await sending

    server = _server([control], [conn], send_within)
    feed = EngineMapFeed(server)
    try:
        await feed.attach(conn)
        del server._task_control[control.key]
        gate.clear()
        await feed.tick()
        gate.set()
        await feed.tick()
    finally:
        feed.stop()

    assert [(body['action'], body['controls']) for body in delivered] == [
        ('engine_map', [_bodies(conn)[0]['controls'][0]]),
        ('engine_map', []),
    ]


@pytest.mark.asyncio
async def test_a_viewer_that_stopped_reading_holds_back_no_other():
    """The first viewer's send stalls; the second viewer's update goes out while it does."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    stalled, healthy = _viewer(1), _viewer(2)
    gate, delivered = asyncio.Event(), []
    gate.set()
    stalled.send_event = AsyncMock(side_effect=_stalls_until(gate, delivered))
    feed = EngineMapFeed(_server([control], [stalled, healthy]))
    try:
        await feed.attach(stalled)
        await feed.attach(healthy)
        gate.clear()
        control.stats.totalCount += 1
        ticking = asyncio.ensure_future(feed.tick())
        for _ in range(_LOOP_TURNS):
            await asyncio.sleep(0)
        healthy_sent, stalled_sent = len(_bodies(healthy)), len(delivered)
        gate.set()
        await ticking
    finally:
        gate.set()
        feed.stop()

    # The healthy viewer had its update while the stalled one had still only its snapshot
    assert (healthy_sent, stalled_sent) == (2, 1)
    assert len(delivered) == 2


async def _settle():
    """Give the feed's concurrent sends ``_LOOP_TURNS`` turns of the event loop."""
    for _ in range(_LOOP_TURNS):
        await asyncio.sleep(0)


async def _cancel(*tasks):
    """Cancel and await each task still running (the end of a test that failed while they waited)."""
    for task in tasks:
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


@pytest.mark.asyncio
async def test_a_subscription_snapshot_that_stalls_holds_back_no_tick():
    """One viewer's own snapshot blocks in its transport: every tick still ends and feeds the others, and it catches up after."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    blocked, healthy = _viewer(1), _viewer(2)
    gate, delivered = asyncio.Event(), []
    blocked.send_event = AsyncMock(side_effect=_stalls_until(gate, delivered))
    feed = EngineMapFeed(_server([control], [blocked, healthy]))
    before = control.stats.totalCount
    attaching = ticking = None
    try:
        await feed.attach(healthy)

        # The blocked viewer subscribes: its snapshot holds the viewer's lock while its client takes nothing
        attaching = asyncio.ensure_future(feed.attach(blocked))
        await _settle()
        assert blocked.send_event.await_count == 1 and not attaching.done()

        # Two ticks while it is blocked: each one ends, and the healthy viewer is sent each change
        for n in (1, 2):
            control.stats.totalCount += 1
            ticking = asyncio.ensure_future(feed.tick())
            await _settle()
            assert ticking.done(), f'tick {n} is waiting for the blocked viewer'
            await ticking
        healthy_seqs = [body['seq'] for body in _bodies(healthy)]
        blocked_sends = blocked.send_event.await_count

        # The snapshot goes out at last; the next tick sends that viewer the changes the snapshot did not hold
        gate.set()
        await attaching
        await feed.tick()
    finally:
        gate.set()
        await _cancel(ticking, attaching)
        feed.stop()

    assert healthy_seqs == [0, 1, 2]
    assert blocked_sends == 1
    assert [(body['action'], body['seq'], body['controls'][0]['stats']['total']) for body in delivered] == [
        ('engine_map', 0, before),
        ('engine_map_update', 1, before + 2),
    ]


def _waits_in_turn(gates, delivered):
    """A ``send_event`` whose first calls each wait for the next of ``gates``, and later ones not; it records each body it delivered."""

    async def send_event(event, body):
        if gates:
            await gates.pop(0).wait()
        delivered.append(body)

    return send_event


@pytest.mark.asyncio
async def test_a_tick_that_meets_a_snapshot_being_handed_the_turn_does_not_wait_for_it():
    """Snapshot A ends as a tick starts and hands the connection's turn to snapshot B, queued behind it, which then stalls: the tick ends."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    conn = _viewer(1)
    first, second, delivered = asyncio.Event(), asyncio.Event(), []
    conn.send_event = AsyncMock(side_effect=_waits_in_turn([first, second], delivered))
    feed = EngineMapFeed(_server([control], [conn]))
    before = control.stats.totalCount
    a = b = ticking = None
    try:
        # Subscription A's snapshot is in flight; B, the same connection subscribing again, waits behind it
        a = asyncio.ensure_future(feed.attach(conn))
        await _settle()
        b = asyncio.ensure_future(feed.attach(conn))
        await _settle()
        assert conn.send_event.await_count == 1 and not a.done() and not b.done()

        # In one turn of the loop a tick starts and A's client takes the snapshot. The tick's step runs first and
        # queues the viewer's part; A runs next, ends and hands the turn to B; the viewer's part runs before B does
        control.stats.totalCount += 1
        ticking = asyncio.ensure_future(feed.tick())
        first.set()
        await _settle()
        assert conn.send_event.await_count == 2 and a.done() and not b.done()
        assert ticking.done(), 'the tick is waiting for the snapshot that was being handed the turn'
        await ticking

        # B's snapshot goes out at last, and a later tick sends that viewer what changed after it
        second.set()
        await b
        control.stats.totalCount += 1
        await feed.tick()
    finally:
        first.set()
        second.set()
        await _cancel(ticking, a, b)
        feed.stop()

    assert [(body['action'], body['seq'], body['controls'][0]['stats']['total']) for body in delivered] == [
        ('engine_map', 0, before),
        ('engine_map', 0, before + 1),
        ('engine_map_update', 1, before + 2),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('when', ['while it waits', 'as it is handed the turn'])
async def test_a_queued_subscription_snapshot_that_is_cancelled_leaves_the_turn_to_the_next_tick(when):
    """Subscription B waits behind A's snapshot and its handler is cancelled: the turn is not lost, and a tick sends B's viewer the map."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    conn = _viewer(1)
    first, delivered = asyncio.Event(), []
    conn.send_event = AsyncMock(side_effect=_waits_in_turn([first], delivered))
    feed = EngineMapFeed(_server([control], [conn]))
    a = b = None
    try:
        a = asyncio.ensure_future(feed.attach(conn))
        await _settle()
        b = asyncio.ensure_future(feed.attach(conn))
        await _settle()
        if when == 'while it waits':
            b.cancel()
            await _settle()
            first.set()
        else:
            # A runs first, ends and hands B the turn; B is cancelled before it runs
            first.set()
            asyncio.get_running_loop().call_soon(b.cancel)
        await _settle()
        assert a.done() and b.cancelled()
        await feed.tick()
    finally:
        first.set()
        await _cancel(a, b)
        feed.stop()

    assert [body['action'] for body in delivered] == ['engine_map', 'engine_map']


@pytest.mark.asyncio
async def test_a_replacement_subscription_queued_when_the_permission_lapses_still_clears_the_clients_map():
    """The client holds rows; it subscribes again behind an update being sent, and the permission lapses meanwhile: its map is cleared."""
    engine = _engine('shape-hash:user-1')
    control = _control(1, engine)
    conn = _viewer(1, visible={control.key}, operator=False)
    gate, delivered = asyncio.Event(), []
    gate.set()
    conn.send_event = AsyncMock(side_effect=_stalls_until(gate, delivered))
    feed = EngineMapFeed(_server([control], [conn]))
    attaching = ticking = None
    try:
        await feed.attach(conn)

        # A tick's update is being sent when the client subscribes again: the new viewer's snapshot waits behind it
        gate.clear()
        control.stats.totalCount += 1
        ticking = asyncio.ensure_future(feed.tick())
        await _settle()
        attaching = asyncio.ensure_future(feed.attach(conn))
        await _settle()

        # The permission lapses during that wait; a tick of the lapse follows, then the permission returns
        conn.scope = None
        gate.set()
        await ticking
        await attaching
        await feed.tick()
        conn.scope = ({control.key}, False)
        await feed.tick()
    finally:
        gate.set()
        await _cancel(ticking, attaching)
        feed.stop()

    assert [(body['action'], body['seq'], [row['controlId'] for row in body['controls']]) for body in delivered] == [
        ('engine_map', 0, [control.control_id]),
        ('engine_map_update', 1, [control.control_id]),
        ('engine_map', 0, []),
        ('engine_map', 0, [control.control_id]),
    ]


@pytest.mark.asyncio
async def test_a_subscription_snapshot_is_not_sent_once_the_client_unsubscribed():
    """The client subscribes again while an update is being sent, then unsubscribes: the snapshot that waited is not sent."""
    engine = _engine('shape-hash', shared=True)
    control = _control(1, engine)
    conn = _viewer(1)
    gate, delivered = asyncio.Event(), []
    gate.set()
    conn.send_event = AsyncMock(side_effect=_stalls_until(gate, delivered))
    feed = EngineMapFeed(_server([control], [conn]))
    attaching = ticking = None
    try:
        await feed.attach(conn)

        # A tick's update is being sent when the client subscribes again: that snapshot waits behind it
        gate.clear()
        control.stats.totalCount += 1
        ticking = asyncio.ensure_future(feed.tick())
        await _settle()
        attaching = asyncio.ensure_future(feed.attach(conn))
        await _settle()

        # The client drops the subscription before the update's send ends
        conn._monitors = {}
        gate.set()
        await ticking
        await attaching
        left = feed.viewers
    finally:
        gate.set()
        await _cancel(ticking, attaching)
        feed.stop()

    assert [body['action'] for body in delivered] == ['engine_map', 'engine_map_update']
    assert left == 0


def test_a_server_has_one_feed():
    """Every subscriber of a server is fed by the same feed."""
    server = _server([], [])

    assert feed_of(server) is feed_of(server)
