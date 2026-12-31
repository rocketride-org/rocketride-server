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

"""What a control of a publication keeps and what it leaves when it becomes its caller's sent run in place.

A different pipeline sent over the caller's own control of a team publication is put on that control in place, and
the control takes the caller's sent-pipeline identity (``TaskServer._put_in_place`` with ``move``):

- Its run log: output from then on goes to the caller's personal stream, never the team stream; a request tree opened
  before the move keeps the stream it opened under.
- A monitor subscribed to the control by its token keeps hearing it, the move's own events included.
- A promotion's repoint, and a name call's isolation, that awaited while the move happened change nothing of it.

And the admission of a caller's control, which those moves rely on:

- Two requests of one caller and pipe that both found nothing serving them admit one control, whatever their shapes.
- A control whose stop has begun is never answered with.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE

import ai.account
from ai.modules.task import run_log, task_engine
from ai.modules.task.commands.cmd_monitor import MonitorCommands
from ai.modules.task.types import TaskError

from . import test_request_rules as rules
from .test_request_rules import BRIEF, _published, _send
from .test_task_engine_sharing import _pipeline, _server

catalog = rules.catalog
engines = rules.engines
deployments = rules.deployments
serving = rules.serving


# =============================================================================
# HELPERS
# =============================================================================


class _StreamWriter:
    """A run-log writer of one stream: its key, as the real writer names it, and every event appended to it."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.last_seq = 0
        self.last_offered_seq = 0
        self.chapter_begin_seq = None
        self.is_live = True
        self.is_opening = False
        self.is_ending = False
        self.appended: List[Dict[str, Any]] = []

    def append(self, event) -> None:
        self.appended.append(event)

    def mark_ending(self) -> None:
        self.is_ending = True

    async def end_run(self, *_args, **_kwargs) -> bool:
        self.is_live = False
        return True


def _logged_streams(
    monkeypatch, *, hold: bool = False
) -> Tuple[Dict[str, _StreamWriter], asyncio.Event, asyncio.Event]:
    """
    Every run-log writer an engine opens, a stub built from the inputs the real one is built from: ``(streams, opening, release)``.

    The engine's own open (``TaskEngine._open_run_log``) runs; only the writer is a stub, its stream named from its
    construction inputs as the real writer names it. With ``hold``, each open waits for ``release`` (``opening`` is
    set once an open has begun); without, opens finish at once.
    """
    streams: Dict[str, _StreamWriter] = {}
    opening, release = asyncio.Event(), asyncio.Event()
    if not hold:
        release.set()

    class _Built(_StreamWriter):
        def __init__(self, _store, owner, project_id, source, run_kind, *_args, version=None, **_kwargs) -> None:
            super().__init__(run_log.continuum_key(owner, project_id, source, run_kind, version))
            assert self.key not in streams, f'a second writer of {self.key}'
            streams[self.key] = self
            self.is_live = False

        async def open(self, **_kwargs) -> None:
            self.is_opening = True
            opening.set()
            await release.wait()
            self.is_opening, self.is_live = False, True

    monkeypatch.setattr(task_engine, 'RunLogWriter', _Built)
    monkeypatch.setattr(ai.account.Store, 'file_store', MagicMock())
    return streams, opening, release


def _stream(control) -> str:
    """The run-log stream ``control`` records on as its identity is now."""
    return run_log.continuum_key(
        control.owner, control.project_id, control.source, control.run_kind, control.pinned_version
    )


def _sse(trace: int) -> Dict[str, Any]:
    """An SSE line of the request tree ``trace``."""
    return {'event': 'apaevt_sse', 'body': {'traceId': trace, 'type': 'x'}}


def _traces(writer: _StreamWriter) -> List[str]:
    """The trace ids of the SSE lines a writer recorded."""
    return [e['body']['traceId'] for e in writer.appended if e.get('event') == 'apaevt_sse']


# =============================================================================
# THE RUN LOG
# =============================================================================


@pytest.mark.asyncio
async def test_after_the_move_new_output_goes_to_the_personal_stream_and_an_earlier_tree_keeps_its_own(
    catalog, engines, deployments, monkeypatch
):
    """A tree opened as the team's run records on the team stream; one opened after the move, on the caller's own."""
    ts = _server()
    published = await _published(ts, deployments)
    engine = published.task
    streams, _opening, _release = _logged_streams(monkeypatch)
    ts.broadcast_task_event = AsyncMock()
    team_stream = _stream(published)

    # A tree opened while the control is the team publication's run, and its first line
    ts.trace_owners.claim(engine.trace_ref(7), published.key, 11, team=published.audience, version=published.version)
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))
    assert _traces(streams[team_stream]) == [engine.trace_ref(7)]

    # Another configuration of the same shape: the control stays on the engine and becomes the caller's sent run
    await _send(ts, _pipeline(instructions=BRIEF))
    assert published.deployment is None and published.task is engine
    personal_stream = _stream(published)
    assert personal_stream != team_stream

    # A tree opened after the move, the earlier tree's next line, and the engine's status
    ts.trace_owners.claim(engine.trace_ref(8), published.key, 11, team=published.audience, version=published.version)
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(8))
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))
    await engine._forward_task_event(
        EVENT_TYPE.SUMMARY, {'event': 'apaevt_status_update', 'body': {'completedCount': 1}}
    )

    assert set(streams) == {team_stream, personal_stream}
    team, personal = streams[team_stream], streams[personal_stream]
    assert _traces(team) == [engine.trace_ref(7), engine.trace_ref(7)]
    assert _traces(personal) == [engine.trace_ref(8)]
    assert any(e.get('event') == 'apaevt_status_update' for e in personal.appended)
    assert not any(
        e.get('event') == 'apaevt_status_update' and e['body'].get('runKind') == 'dev' for e in team.appended
    )


@pytest.mark.asyncio
async def test_a_late_line_whose_grace_ends_while_its_run_log_resolves_stays_on_the_stream_its_tree_opened_on(
    catalog, engines, deployments, monkeypatch
):
    """Tree 7 was opened as the team's run and closed into its grace; the control then became the caller's sent
    run. A late line of tree 7 is accepted while the grace lasts, and the grace ends while its run log resolves
    (an await): the line still records on the team stream, never on the caller's personal one.
    """
    ts = _server()
    published = await _published(ts, deployments)
    engine = published.task
    streams, _opening, _release = _logged_streams(monkeypatch)
    ts.broadcast_task_event = AsyncMock()
    team_stream = _stream(published)
    wire = engine.trace_ref(7)

    ts.trace_owners.claim(wire, published.key, 11, team=published.audience, version=published.version)
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))
    await _send(ts, _pipeline(instructions=BRIEF))
    personal_stream = _stream(published)
    assert personal_stream != team_stream and published.task is engine
    # The personal stream's writer is open before the late line comes
    await engine._forward_task_event(
        EVENT_TYPE.SUMMARY, {'event': 'apaevt_status_update', 'body': {'completedCount': 1}}
    )
    ts.trace_owners.release(wire)
    assert ts.trace_owners.owner(wire).late

    # The grace ends during the await that resolves the control's run log
    resolve = engine._run_log_for

    async def grace_ends_meanwhile(key):
        writer = await resolve(key)
        ts.trace_owners._released.pop(wire, None)
        assert ts.trace_owners.owner(wire) is None
        return writer

    monkeypatch.setattr(engine, '_run_log_for', grace_ends_meanwhile)
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))

    team, personal = streams[team_stream], streams[personal_stream]
    assert _traces(team) == [wire, wire]
    assert _traces(personal) == []
    late = [e for e in team.appended if e.get('event') == 'apaevt_sse'][-1]
    assert late['body'].get('late') is True


async def _after_the_move(ts, engine, control) -> None:
    """Tree 8 opened after the move and its line, tree 7's next line, then the engine's status."""
    ts.trace_owners.claim(engine.trace_ref(8), control.key, 11, team=control.audience, version=control.version)
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(8))
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))
    await engine._forward_task_event(
        EVENT_TYPE.SUMMARY, {'event': 'apaevt_status_update', 'body': {'completedCount': 1}}
    )


def _statuses(writer: _StreamWriter) -> int:
    """How many status lines a writer recorded."""
    return sum(1 for e in writer.appended if e.get('event') == 'apaevt_status_update')


@pytest.mark.asyncio
async def test_a_move_while_the_team_streams_writer_opens_sends_what_follows_to_the_personal_stream(
    catalog, engines, deployments, monkeypatch
):
    """The team stream's writer is opening when the control becomes the caller's sent run: it is still the team
    stream's, so tree 7 (opened before) keeps it, and tree 8 and the status after the move go to the personal stream.
    """
    ts = _server()
    published = await _published(ts, deployments)
    engine = published.task
    streams, opening, release = _logged_streams(monkeypatch, hold=True)
    ts.broadcast_task_event = AsyncMock()
    team_stream = _stream(published)

    # Tree 7's first line opens the team stream's writer; the move lands while that open waits
    ts.trace_owners.claim(engine.trace_ref(7), published.key, 11, team=published.audience, version=published.version)
    first = asyncio.create_task(engine._forward_task_event(EVENT_TYPE.SSE, _sse(7)))
    await asyncio.wait_for(opening.wait(), 5)
    await asyncio.wait_for(_send(ts, _pipeline(instructions=BRIEF)), 5)
    assert published.deployment is None and published.task is engine
    personal_stream = _stream(published)
    assert personal_stream != team_stream
    release.set()
    await asyncio.wait_for(first, 5)

    await _after_the_move(ts, engine, published)

    assert set(streams) == {team_stream, personal_stream}
    team, personal = streams[team_stream], streams[personal_stream]
    assert _traces(team) == [engine.trace_ref(7), engine.trace_ref(7)]
    assert _traces(personal) == [engine.trace_ref(8)]
    assert (_statuses(team), _statuses(personal)) == (0, 1)


@pytest.mark.asyncio
async def test_a_tree_recorded_through_another_engines_writer_keeps_it_after_the_move(
    catalog, engines, deployments, monkeypatch
):
    """The team stream's open writer is another engine's (the one the control left, draining): tree 7 records through
    it before the move and after it; tree 8 and the status after the move go to the personal stream; that engine's
    writer stays open, its end being that engine's. Once that engine has ended it and nothing has the team stream
    open, tree 7's next line is recorded nowhere, never on the personal stream.
    """
    ts = _server()
    published = await _published(ts, deployments)
    engine = published.task
    streams, _opening, _release = _logged_streams(monkeypatch)
    ts.broadcast_task_event = AsyncMock()
    team_stream = _stream(published)
    borrowed = _StreamWriter(team_stream)
    monkeypatch.setitem(run_log.WRITERS, team_stream, borrowed)

    ts.trace_owners.claim(engine.trace_ref(7), published.key, 11, team=published.audience, version=published.version)
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))
    assert _traces(borrowed) == [engine.trace_ref(7)] and streams == {}

    await _send(ts, _pipeline(instructions=BRIEF))
    assert published.deployment is None and published.task is engine
    personal_stream = _stream(published)
    await _after_the_move(ts, engine, published)

    assert set(streams) == {personal_stream}
    personal = streams[personal_stream]
    assert _traces(borrowed) == [engine.trace_ref(7), engine.trace_ref(7)]
    assert _traces(personal) == [engine.trace_ref(8)]
    assert (_statuses(borrowed), _statuses(personal)) == (0, 1)
    assert borrowed.is_live and not borrowed.is_ending

    # Its engine ends it: tree 7's next line has no team stream writer to go to, and the personal stream never gets it
    borrowed.is_live = False
    del run_log.WRITERS[team_stream]
    await engine._forward_task_event(EVENT_TYPE.SSE, _sse(7))
    assert _traces(personal) == [engine.trace_ref(8)]
    assert set(streams) == {personal_stream}


# =============================================================================
# MONITORS
# =============================================================================


def _monitor(ts, number: int) -> MonitorCommands:
    """A connection of user-a with no subscription yet, on the real subscription and delivery paths."""
    listener = MonitorCommands.__new__(MonitorCommands)
    listener._task_order = asyncio.Lock()
    listener._server = ts
    listener._monitors = {}
    listener._continuum_monitors = set()
    listener._account_info = rules._account('user-a')
    listener._session_epoch = 0
    listener._client_info = {}
    listener.get_connection_id = MagicMock(return_value=number)
    listener.debug_message = MagicMock()
    listener.verify_permission = MagicMock()
    listener.send_event = AsyncMock()
    ts._connections[number] = listener
    return listener


def _heard(listener) -> List[tuple]:
    """``(event, action, controlId)`` of every task event a listener was sent, in order."""
    heard = []
    for call in listener.send_event.await_args_list:
        name = call.args[0] if call.args else call.kwargs.get('event')
        body = call.kwargs.get('body') or {}
        heard.append((name, body.get('action'), body.get('controlId')))
    return heard


@pytest.mark.asyncio
async def test_a_monitor_by_token_keeps_hearing_the_control_after_the_move_and_a_team_wide_one_does_not(
    catalog, engines, deployments, monkeypatch
):
    """By token: the move's restart and what follows reach it. By the publication's team scope: nothing after the move."""
    ts = _server()
    ts._connections = {}
    published = await _published(ts, deployments)
    engine = published.task
    _logged_streams(monkeypatch)
    ts.broadcast_server_event = AsyncMock()
    by_token = _monitor(ts, 1)
    team_wide = _monitor(ts, 2)
    watched = EVENT_TYPE.TASK | EVENT_TYPE.SUMMARY
    await by_token.set_monitor(token=published.control_id, type=watched)
    await team_wide.set_monitor(
        project_id=published.project_id, source=published.source, team_id='team-2', type=watched
    )
    by_token.send_event.reset_mock()
    team_wide.send_event.reset_mock()

    # Another configuration of the same shape: the control becomes the caller's sent run, then reports its status
    await _send(ts, _pipeline(instructions=BRIEF))
    assert published.deployment is None
    await engine._forward_task_event(
        EVENT_TYPE.SUMMARY, {'event': 'apaevt_status_update', 'body': {'completedCount': 1}}
    )

    heard = _heard(by_token)
    assert ('apaevt_task', 'restart', published.key) in heard
    assert ('apaevt_status_update', None, published.key) in heard
    assert _heard(team_wide) == []


# =============================================================================
# A REPOINT AND AN ISOLATION THAT AWAITED WHILE THE MOVE HAPPENED
# =============================================================================


def _held_build(ts, monkeypatch, holds):
    """Hold ``_build_spec`` for the spec ``holds`` picks until released: ``(arrived, release)``."""
    arrived, release = asyncio.Event(), asyncio.Event()
    build_spec = ts._build_spec

    async def held(control, *args, **kwargs):
        shape = await build_spec(control, *args, **kwargs)
        if holds(control):
            arrived.set()
            await release.wait()
        return shape

    monkeypatch.setattr(ts, '_build_spec', held)
    return arrived, release


@pytest.mark.asyncio
async def test_a_repoint_that_awaited_while_the_control_became_a_sent_run_leaves_the_sent_run(
    catalog, engines, deployments, monkeypatch
):
    """A promotion's repoint checks the control still serves the deployment and version it read: the edit stands."""
    ts = _server()
    published = await _published(ts, deployments)
    assert published.version == 1
    deployments.deploy('=team/team-2', version=2, pipeline=_pipeline(instructions=['v2']))
    arrived, release = _held_build(ts, monkeypatch, lambda c: c.deployment is not None and c.version == 2)

    # The name call reads version 2 and holds in the repoint's checks; meanwhile the caller sends an edit
    call = asyncio.ensure_future(rules._attempt(rules._call(ts)))
    await asyncio.wait_for(arrived.wait(), 5)
    await _send(ts, _pipeline(instructions=BRIEF))
    assert published.deployment is None
    release.set()
    answer = await asyncio.wait_for(call, 5)

    # The sent run is as the edit left it, and the call says to send it again
    assert (published.deployment, published.version) == (None, None)
    assert rules._instructions(published) == BRIEF
    assert isinstance(answer, TaskError) and answer.code == TaskError.ENGINE_UNAVAILABLE
    assert answer.reason == 'restarted'


@pytest.mark.asyncio
async def test_a_repoint_whose_consent_grant_was_revoked_while_it_awaited_leaves_the_version(
    catalog, engines, deployments, monkeypatch
):
    """A grant the new version's check rested on, revoked before the version goes on, refuses the repoint."""
    import time

    from ai.modules.task.task_consent import ConsentBasis, Revoked

    ts = _server()
    published = await _published(ts, deployments)
    deployments.deploy('=team/team-2', version=2, pipeline=_pipeline(instructions=['v2']))
    grant = Revoked('org-1', 'user', 'user-a', 'org-1', 'pipeline:acme.v2')
    build_spec = ts._build_spec

    async def checked(control, *args, **kwargs):
        shape = await build_spec(control, *args, **kwargs)
        if control.deployment is not None and control.version == 2:
            # The new version's check rested on the grant; the grant is revoked before the version goes on
            control.consent_basis = ConsentBasis(read_at=time.monotonic(), grants=frozenset({grant}))
            ts._consent_revoked_at = {grant: time.monotonic()}
        return shape

    monkeypatch.setattr(ts, '_build_spec', checked)
    answer = await asyncio.wait_for(rules._attempt(rules._call(ts)), 5)

    assert published.version == 1
    assert isinstance(answer, TaskError) and answer.code == TaskError.ENGINE_UNAVAILABLE
    assert answer.reason == 'consent revoked'


@pytest.mark.asyncio
async def test_an_isolation_that_awaited_while_an_edit_went_on_the_control_never_restores_the_old_pipeline(
    catalog, engines, deployments, monkeypatch
):
    """A name call asking for isolation copies the pipeline, then awaits its checks; an edit put meanwhile stands."""
    ts = _server()
    sent = rules._of(ts, await _send(ts, _pipeline()))
    arrived, release = _held_build(ts, monkeypatch, lambda c: c.isolated and c.deployment is None)

    call = asyncio.ensure_future(rules._attempt(rules._call(ts, args=['--isolated'])))
    await asyncio.wait_for(arrived.wait(), 5)
    await _send(ts, _pipeline(instructions=BRIEF))
    assert rules._instructions(sent) == BRIEF
    release.set()
    answer = await asyncio.wait_for(call, 5)

    # The edit stands, the run is not isolated by the stale call, and the call says to send it again
    assert rules._instructions(sent) == BRIEF and not sent.isolated
    assert isinstance(answer, TaskError) and answer.code == TaskError.ENGINE_UNAVAILABLE
    assert answer.reason == 'restarted'


# =============================================================================
# ONE CONTROL PER CALLER AND PIPE, WHATEVER THE SHAPES OF TWO REQUESTS
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('limit', [None, 1], ids=['room', 'last-slot'])
async def test_two_sends_of_one_pipe_in_other_shapes_admit_one_control(
    catalog, engines, deployments, monkeypatch, limit
):
    """Two requests of one caller and pipe that both found nothing: the second answers by the rules, on the first's."""
    ts = _server()
    if limit is not None:

        async def at_limit(org_id):
            return limit

        monkeypatch.setattr(deployments, 'concurrency_limit', at_limit)

    # The first holds once its spec is built; the second is let go once it reaches the admission or its own build
    first_built, release, second_reached = asyncio.Event(), asyncio.Event(), asyncio.Event()
    builds = []
    build_spec = ts._build_spec

    async def held(control, *args, **kwargs):
        builds.append(control)
        if len(builds) == 2:
            second_reached.set()
        shape = await build_spec(control, *args, **kwargs)
        if len(builds) == 1:
            first_built.set()
            await release.wait()
        return shape

    monkeypatch.setattr(ts, '_build_spec', held)
    admissions = []
    admission_lock = ts._engines.control_start_lock

    def counted(key):
        admissions.append(key)
        if len(admissions) == 2:
            second_reached.set()
        return admission_lock(key)

    monkeypatch.setattr(ts._engines, 'control_start_lock', counted)

    first = asyncio.ensure_future(rules._attempt(_send(ts, _pipeline())))
    await asyncio.wait_for(first_built.wait(), 5)
    second = asyncio.ensure_future(rules._attempt(_send(ts, rules._rewired())))
    await asyncio.wait_for(second_reached.wait(), 5)
    release.set()
    one, two = await asyncio.wait_for(asyncio.gather(first, second), 5)

    assert isinstance(one, dict) and isinstance(two, dict), (one, two)
    assert two['token'] == one['token'] and (two['reused'], two['converged']) == (True, 'none')
    assert len(ts._task_control) == 1


# =============================================================================
# A CONTROL WHOSE STOP HAS BEGUN IS NEVER ANSWERED WITH
# =============================================================================


@pytest.mark.asyncio
async def test_an_identical_send_over_a_control_whose_stop_began_starts_its_own(catalog, engines, deployments):
    """The stop of one holder of a shared engine has begun: the lookup passes it over, and a new control answers."""
    ts = _server()
    first = await _send(ts, _pipeline())
    stopping = rules._of(ts, first)
    stopping.stopping = 1

    again = await _send(ts, _pipeline())

    assert again['token'] != first['token'] and again['converged'] == 'started'


@pytest.mark.asyncio
async def test_a_reused_control_whose_stop_began_while_its_engine_came_up_is_not_answered(
    catalog, engines, deployments, monkeypatch
):
    """Asked again after the waits: a stop that began while the reused control's engine came up refuses the call."""
    ts = _server()
    control = rules._of(ts, await _send(ts, _pipeline()))
    ensure_engine = ts.ensure_engine

    async def stopped_meanwhile(target, **kwargs):
        engine = await ensure_engine(target, **kwargs)
        target.stopping = 1
        return engine

    monkeypatch.setattr(ts, 'ensure_engine', stopped_meanwhile)
    answer = await rules._attempt(_send(ts, _pipeline()))

    assert isinstance(answer, TaskError) and answer.code == TaskError.STOPPED
    assert control.stopping == 1
