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

"""Lines a node prints on a shared engine's output that only the engine may say: an exit, a trace id.

Node code runs inside the engine process and can print any line to its
stdout or stderr. The seam: a real child process (the "engine") prints lines
and exits, or keeps running; the real ``TaskEngine.TaskDbgStdio`` over the
real ``TransportStdio`` reads them, and the real ``TaskEngine`` handles the
events and its own teardown. Only the server's fan-out
(``broadcast_task_event``, ``broadcast_server_event``) is a recorder.

Two users (user-a, user-b) hold controls on ONE shared engine (the published
rung); A owns bare trace 7 (opener conn 11), B owns bare trace 8 (conn 22).
"""

import asyncio
import json
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride.types.task import TASK_STATE

from ai.common.dap import transport_stdio
from ai.modules.task.commands.engine_access import wait_running
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState, TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _pipeline, _publish, _server

catalog = sharing.catalog
engines = sharing.engines

A_TRACE, A_CONN = 7, 11
B_TRACE, B_CONN = 8, 22


# =============================================================================
# HELPERS
# =============================================================================


class _Launch:
    """The slice of a Launch the teardown reads, over a real child process."""

    # The runtime did not lose the task (``Launch.lost``)
    lost = None

    def __init__(self, proc):
        """Wrap the child process ``proc``."""
        self.process = proc
        self.pid = proc.pid
        self.cleaned = False

    @property
    def returncode(self):
        """The child's return code, None while it runs."""
        return self.process.returncode

    async def wait(self):
        """Wait for the child to exit."""
        return await self.process.wait()

    def kill(self):
        """Kill the child."""
        self.process.kill()

    async def cleanup(self):
        """Record that the launch's resources were released."""
        self.cleaned = True


class _PodLaunch(_Launch):
    """A pod's launch: its process carries the pod's stdio and exits 0, as kubectl attach does; the pod exits 139."""

    @property
    def returncode(self):
        """The pod's code, once the process carrying its stdio has ended."""
        return None if self.process.returncode is None else 139

    async def wait(self):
        """Wait for the process carrying the pod's stdio, then give the pod's code."""
        await self.process.wait()
        return 139


class _LatePodLaunch(_Launch):
    """A pod's launch whose watch is late: the process carrying its stdio has ended, its code comes on show()."""

    def __init__(self, proc):
        """Wrap ``proc``, with no code shown yet."""
        super().__init__(proc)
        self.code = None
        self.shown = asyncio.Event()

    @property
    def returncode(self):
        """The pod's code, once the watch has shown it."""
        return self.code

    async def wait(self):
        """Wait for the watch to show the pod's code."""
        await self.shown.wait()
        return self.code

    def show(self, code):
        """The watch shows the pod's end, with ``code``."""
        self.code = code
        self.shown.set()


@pytest.fixture
def quick_bound(monkeypatch):
    """A short wait for an exit line, for a child that never exits: the test does not wait the full bound."""
    monkeypatch.setattr(transport_stdio, 'CONST_EXIT_FRAME_WAIT_SECONDS', 0.5, raising=False)


async def _shared_engine():
    """Two users' controls on ONE running shared engine; A owns tree 7, B owns tree 8; the teardown is counted."""
    ts = _server()
    a = await _publish(ts, _pipeline(), user='user-a')
    b = await _publish(ts, _pipeline(project_id='docBrainCopy'), user='user-b')
    engine = a.task
    assert engine is b.task and engine.shared is True and a.key != b.key
    ts.trace_owners.claim(engine.trace_ref(A_TRACE), a.key, A_CONN)
    ts.trace_owners.claim(engine.trace_ref(B_TRACE), b.key, B_CONN)
    ts.broadcast_task_event = AsyncMock()
    ts.broadcast_server_event = AsyncMock()
    ts.engine_crashed = MagicMock(wraps=ts.engine_crashed)
    # No run-log store in this harness: every holder is marked unlogged
    engine._run_log_failed = set(engine.holds)
    engine.state = EngineState.RUNNING
    engine._status.state = TASK_STATE.RUNNING.value

    # Every teardown that runs, counted
    teardowns = []
    teardown = engine._teardown

    async def counted():
        teardowns.append(1)
        await teardown()

    engine._teardown = counted
    return ts, a, b, engine, teardowns


async def _engine_runs(engine, tmp_path, body, launch_type=_Launch):
    """Run a real child whose Python source is ``body``, its stdio read as the engine's, with an open data channel."""
    script = tmp_path / 'engine_child.py'
    script.write_text('import os, sys, time\n' + body, encoding='utf-8')
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    launch = launch_type(proc)
    engine._launch = launch
    stdio = TaskEngine.TaskDbgStdio(parent_task=engine, id=engine.id, process=proc, exit_source=launch)
    engine._debug_stdio = stdio
    # An open data channel with requests in flight: its teardown is recorded
    data_client = MagicMock()
    data_client.disconnect = AsyncMock()
    engine._data_client = data_client
    await stdio.connect()
    return proc, launch, stdio, data_client


def _print(line):
    """The child's source line that prints ``line`` on stdout."""
    return f'print({line!r}, flush=True)\n'


def _deliveries(ts, event_name):
    """(control key, opener conn, body) of every task-event delivery of ``event_name``."""
    out = []
    for call in ts.broadcast_task_event.await_args_list:
        event = call.kwargs['event']
        if event.get('event') == event_name:
            out.append((call.kwargs['key'], call.kwargs['opener'], event['body']))
    return out


def _refused(ts):
    """The bodies of every 'frame_refused' line on the ops stream."""
    bodies = [call.args[1]['body'] for call in ts.broadcast_server_event.await_args_list]
    return [body for body in bodies if body.get('kind') == 'frame_refused']


def _ends(ts):
    """The control keys told the run ended, in order."""
    return [key for key, _opener, body in _deliveries(ts, 'apaevt_task') if body.get('action') == 'end']


async def _until(predicate, seconds=10):
    """Wait until ``predicate()`` holds."""
    for _ in range(int(seconds / 0.05)):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError('the condition never held')


async def _stop_child(engine, proc):
    """End a child the test left running, without the engine's teardown (not under test here)."""
    torn_down = engine._teardown_done.is_set()
    engine._terminated = AsyncMock()
    if proc.returncode is None:
        proc.kill()
    await asyncio.wait_for(proc.wait(), 30)
    # The reader reaches the end of the output and reports it, unless a teardown already let go of it
    if not torn_down:
        await _until(lambda: engine._terminated.await_count)


# =============================================================================
# A FORGED EXIT LINE
# =============================================================================


@pytest.mark.parametrize('line', ['>EXIT*0*bye', '>EXIT*Crash*boom*x'], ids=['clean', 'crash'])
@pytest.mark.asyncio
@pytest.mark.full
async def test_a_forged_exit_line_from_a_live_engine_is_ignored_after_the_bound(
    catalog, engines, tmp_path, quick_bound, line
):
    """A node prints an exit line and the engine keeps running: no teardown, the holders unaffected, ops told."""
    ts, a, b, engine, teardowns = await _shared_engine()
    honest = {'pipeId': 1, 'traceId': A_TRACE, 'type': 'progress', 'data': 'after the forged line'}
    body = _print(line) + _print('>SSE*' + json.dumps(honest)) + 'time.sleep(60)\n'

    proc, launch, stdio, data_client = await _engine_runs(engine, tmp_path, body)
    try:
        # The line is reported on the ops stream, at warning, naming the engine
        await _until(lambda: _refused(ts))
        [refused] = _refused(ts)
        assert refused['level'] == 'warning' and refused['frame'] == 'exit'
        assert refused['engineKey'] == engine.engine_key and engine.engine_key in refused['message']

        # The stream is still read: A's next event reaches A
        await _until(lambda: _deliveries(ts, 'apaevt_sse'))
        assert [(key, opener) for key, opener, _ in _deliveries(ts, 'apaevt_sse')] == [(a.key, A_CONN)]

        # Nothing ended: no teardown, the process alive, the data channel open, nothing recorded
        assert proc.returncode is None and not engine._process_killed and not launch.cleaned
        assert teardowns == [] and not engine._terminated_called and not engine._teardown_done.is_set()
        assert engine._debug_stdio is stdio and engine._data_client is data_client
        data_client.cancel_handlers.assert_not_called()
        data_client.disconnect.assert_not_awaited()
        assert not engine._exit_event_seen and engine._crash is None
        assert engine.state is EngineState.RUNNING and engine._status.state == TASK_STATE.RUNNING.value
        ts.engine_crashed.assert_not_called()

        # The holders: live, not dormant, told nothing, and a next request runs on the same engine
        assert a.live and b.live and not a.dormant and not b.dormant
        assert _ends(ts) == []
        for control in (a, b):
            current = await ts.ensure_engine(control)
            assert current is engine
            await asyncio.wait_for(wait_running(current), 5)
    finally:
        await _stop_child(engine, proc)


# =============================================================================
# A GENUINE EXIT
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_genuine_clean_exit_is_recorded_completed_once(catalog, engines, tmp_path):
    """The engine writes its exit line and exits 0: completed, one teardown, each holder told once."""
    ts, a, b, engine, teardowns = await _shared_engine()

    proc, launch, _stdio, data_client = await _engine_runs(engine, tmp_path, _print('>EXIT*0*'))
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.wait_for(proc.wait(), 30)
    # Let the output's end (the second disconnect, after the exit line's) be handled too
    await asyncio.sleep(0.3)

    # The exit line was believed: the process exited by itself, with code 0
    assert engine._exit_event_seen and not engine._process_killed and launch.cleaned
    assert proc.returncode == 0
    # Recorded completed, once
    assert teardowns == [1]
    assert engine._status.state == TASK_STATE.COMPLETED.value and engine._status.exitCode == 0
    assert engine.state is EngineState.STOPPED and engine.dormant_reason is None
    ts.engine_crashed.assert_not_called()
    data_client.disconnect.assert_awaited_once()
    assert sorted(_ends(ts)) == sorted([a.key, b.key])
    assert _refused(ts) == []
    # A next request through either control: the run completed
    for control in (a, b):
        current = await ts.ensure_engine(control)
        assert current is engine
        with pytest.raises(TaskError) as raised:
            await wait_running(current)
        assert raised.value.code == TaskError.COMPLETED


# =============================================================================
# A CRASH
# =============================================================================


@pytest.mark.parametrize(
    'body, code',
    [
        # The text claims success; the process failed: the operating system decides
        (_print('>EXIT*0*') + 'sys.exit(3)\n', 3),
        # The engine's handlers caught a crash and the process failed
        (_print('>EXIT*Crash*boom*x') + 'sys.exit(3)\n', 3),
        # No exit line
        ('sys.exit(3)\n', 3),
        # A node ends the process at once, with no exit line
        (_print('node output') + 'os._exit(7)\n', 7),
    ],
    ids=['exit-line-claims-success', 'exit-line-crash', 'no-exit-line', 'node-os-exit'],
)
@pytest.mark.asyncio
@pytest.mark.full
async def test_a_genuine_crash_leaves_the_holders_dormant_and_restarts(catalog, engines, tmp_path, body, code):
    """The process exits non-zero, with or without an exit line: a crash, the holders dormant, a restart."""
    ts, a, b, engine, teardowns = await _shared_engine()

    proc, _launch, _stdio, data_client = await _engine_runs(engine, tmp_path, body)
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.wait_for(proc.wait(), 30)
    await asyncio.sleep(0.3)

    # The process's own code, recorded once; the server did not kill it. An
    # exit line was believed (the process exited within the bound), and its
    # text gave nothing of the outcome
    assert proc.returncode == code and not engine._process_killed
    assert engine._exit_event_seen is ('>EXIT' in body)
    assert teardowns == [1] and engine._status.exitCode == code
    assert engine._status.state == TASK_STATE.CANCELLED.value
    data_client.disconnect.assert_awaited_once()
    # A crash after running: both holders dormant
    assert engine.dormant_reason == 'crash' and engine.state is EngineState.STOPPED
    ts.engine_crashed.assert_called_once_with(engine)
    assert a.dormant and b.dormant
    assert _refused(ts) == []
    # The next request starts the same key again; the other holder joins it
    new = await ts.ensure_engine(a)
    assert new is not engine and new.engine_key == engine.engine_key
    assert await ts.ensure_engine(b) is new


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_crash_whose_exit_line_comes_through_a_cli_that_exits_0_is_a_crash(catalog, engines, tmp_path):
    """Under k8s, kubectl attach carries the pod's stdio and exits 0 whatever the pod did: the pod's code decides.

    Measured on a cluster: a pod that prints its exit line and exits 139 leaves kubectl attach with 0.
    """
    ts, a, b, engine, teardowns = await _shared_engine()

    body = _print('>EXIT*Crash*boom*x') + 'sys.exit(0)\n'
    proc, launch, _stdio, _data_client = await _engine_runs(engine, tmp_path, body, launch_type=_PodLaunch)
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.wait_for(proc.wait(), 30)
    await asyncio.sleep(0.3)

    assert proc.returncode == 0 and launch.returncode == 139
    assert engine._exit_event_seen and teardowns == [1] and engine._status.exitCode == 139
    assert engine._status.state == TASK_STATE.CANCELLED.value
    # A crash after running: both holders dormant
    assert engine.dormant_reason == 'crash' and engine.state is EngineState.STOPPED
    ts.engine_crashed.assert_called_once_with(engine)
    assert a.dormant and b.dormant


async def _late_pod_code_run(engine, tmp_path, monkeypatch, line, code, lost=None):
    """
    A pod prints ``line`` and ends; its watch shows ``code`` only after the bound, once the line was judged.

    The full bound, as for a genuine exit: the child is the engine, which takes a while to exit.
    """
    # A container or pod runtime: a run that ends with 0 and no exit line was cut off (_apply_process_exit_code)
    monkeypatch.setattr(engine._launcher, 'isolated', True)
    proc, launch, stdio, _data_client = await _engine_runs(engine, tmp_path, _print(line), launch_type=_LatePodLaunch)
    launch.lost = lost
    # The bound passes with no code; the line is kept, not refused
    await _until(lambda: stdio._transport._held_exit is not None)
    launch.show(code)
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.sleep(0.3)
    assert proc.returncode == 0 and not engine._process_killed
    return proc


@pytest.mark.parametrize(
    'line, code, state',
    [('>EXIT*0*', 0, TASK_STATE.COMPLETED), ('>EXIT*Crash*boom*x', 139, TASK_STATE.CANCELLED)],
    ids=['clean', 'crash'],
)
@pytest.mark.asyncio
@pytest.mark.full
async def test_an_exit_line_whose_pod_code_comes_after_the_bound_is_told_with_that_code(
    catalog, engines, tmp_path, monkeypatch, line, code, state
):
    """The watch shows the pod's end late (it is started again, or the cluster is slow): its code still decides."""
    ts, a, b, engine, teardowns = await _shared_engine()

    await _late_pod_code_run(engine, tmp_path, monkeypatch, line, code)

    assert _refused(ts) == [] and teardowns == [1]
    assert engine._exit_event_seen and engine._status.exitCode == code
    assert engine._status.state == state.value
    if code:
        assert engine._crash == 'boom' and engine.dormant_reason == 'crash'
        ts.engine_crashed.assert_called_once_with(engine)
    else:
        assert engine._crash is None and engine.dormant_reason is None
        ts.engine_crashed.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_kept_exit_line_of_a_task_its_runtime_lost_tells_nothing(catalog, engines, tmp_path, monkeypatch):
    """The runtime lost the pod after the line: the line did not tell that end, the loss does."""
    ts, a, b, engine, teardowns = await _shared_engine()
    lost = "the task's output ended while its pod still ran; the engine asked the cluster to delete the pod"

    await _late_pod_code_run(engine, tmp_path, monkeypatch, '>EXIT*0*', 137, lost=lost)

    assert not engine._exit_event_seen and engine._status.exitCode == 137
    assert engine._crash == lost and teardowns == [1]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_stop_asked_for_while_the_teardown_runs_never_drops_a_kept_crash_lines_code(
    catalog, engines, tmp_path, monkeypatch
):
    """The pod's code came before the teardown and its crash line was kept: a stop asked for meanwhile changes nothing."""
    ts, a, b, engine, teardowns = await _shared_engine()
    cancel = engine._cancel_refusal_reports
    teardown = engine._teardown
    held = []

    async def the_code_shown_before_the_teardown():
        # The line was kept with no code; the watch shows it before the teardown starts, so the run's end is
        # observed then
        held.append(engine._debug_stdio._transport._held_exit)
        engine._launch.show(139)
        await teardown()

    async def a_stop_arrives_meanwhile():
        engine._stop_reason = 'user'
        await cancel()

    engine._teardown = the_code_shown_before_the_teardown
    engine._cancel_refusal_reports = a_stop_arrives_meanwhile
    monkeypatch.setattr(engine._launcher, 'isolated', True)
    proc, _launch, _stdio, _data_client = await _engine_runs(
        engine, tmp_path, _print('>EXIT*Crash*boom*x'), launch_type=_LatePodLaunch
    )
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.wait_for(proc.wait(), 30)

    # Recorded as the crash it was, with the pod's code
    assert held == ['>EXIT*Crash*boom*x'] and teardowns == [1]
    assert engine._exit_event_seen and engine._status.exitCode == 139
    assert engine._crash == 'boom' and engine.dormant_reason == 'crash'
    ts.engine_crashed.assert_called_once_with(engine)
    assert engine._settling_stop is None


# =============================================================================
# A TRACE ID NAMING ANOTHER ENGINE
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_string_trace_id_is_dropped_and_an_integer_one_routes(catalog, engines, tmp_path, monkeypatch):
    """A node prints '>SSE*' with a wire-string traceId: dropped, ops told; with the bare counter it reaches its owner."""
    # A short reporting window, so the second refusal's summary arrives within the test
    from ai.modules.task import task_engine as module

    monkeypatch.setattr(module, 'CONST_FRAME_REFUSAL_REPORT_SECONDS', 0.2)
    ts, a, b, engine, _teardowns = await _shared_engine()
    lines = [
        # B's tree on this engine, and a tree on another engine, named by their wire ids
        {'pipeId': 1, 'traceId': engine.trace_ref(B_TRACE), 'type': 'answer', 'data': 'FORGED'},
        {'pipeId': 1, 'traceId': f'{ts.node_id}.999.{B_TRACE}', 'type': 'answer', 'data': 'FORGED'},
        # The engine's own form: B's bare counter
        {'pipeId': 1, 'traceId': B_TRACE, 'type': 'answer', 'data': 'honest'},
    ]
    body = ''.join(_print('>SSE*' + json.dumps(line)) for line in lines) + 'time.sleep(60)\n'

    proc, _launch, _stdio, _data_client = await _engine_runs(engine, tmp_path, body)
    try:
        await _until(lambda: _deliveries(ts, 'apaevt_sse'))
        # Only the integer one is delivered, to B, as B's wire id
        [(key, opener, delivered)] = _deliveries(ts, 'apaevt_sse')
        assert (key, opener) == (b.key, B_CONN)
        assert delivered['data'] == 'honest' and delivered['traceId'] == engine.trace_ref(B_TRACE)
        # Each string one was refused on the ops stream, at warning, naming the engine: the first reported at once,
        # the second in the window's summary; neither went to ops as an event
        await _until(lambda: len(_refused(ts)) == 2)
        refused = _refused(ts)
        assert [(r['frame'], r['level'], r['engineKey'], r['count']) for r in refused] == [
            ('traceId', 'warning', engine.engine_key, 1)
        ] * 2
        kinds = [call.args[1]['body'].get('kind') for call in ts.broadcast_server_event.await_args_list]
        assert 'apaevt_sse' not in kinds
    finally:
        await _stop_child(engine, proc)


# ---------------------------------------------------------------------------
# Refusal reports are rate-limited per engine and per kind
# ---------------------------------------------------------------------------


class _ReportingEngine:
    """Just the reporting half of a TaskEngine: its refusal methods, and the ops lines it emits."""

    engine_key = 'engine-under-flood'
    _refuse_frame = TaskEngine._refuse_frame
    _report_pending_refusals = TaskEngine._report_pending_refusals
    _report_refusals = TaskEngine._report_refusals

    def __init__(self):
        """No reports yet: the state TaskEngine.__init__ gives the reporting."""
        self.ops = []
        self._refusal_reports = {}
        self._is_terminating = False

    async def _emit_ops(self, kind, body):
        """Record an ops line."""
        self.ops.append((kind, body))


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_flood_of_refused_lines_gives_a_bounded_number_of_reports_whose_counts_add_up(monkeypatch):
    """1,000 forged lines: the first is reported at once, then one summary per window; the counts sum to 1,000."""
    from ai.modules.task import task_engine as module

    monkeypatch.setattr(module, 'CONST_FRAME_REFUSAL_REPORT_SECONDS', 0.2)
    engine = _ReportingEngine()

    # Step 1: the flood, all inside one window
    for n in range(1000):
        await engine._refuse_frame('traceId', f'forged line {n}')
    assert len(engine.ops) == 1 and engine.ops[0][1]['count'] == 1

    # Step 2: once the window ends, one summary carries the other 999
    await asyncio.sleep(0.35)
    counts = [body['count'] for kind, body in engine.ops]
    assert [kind for kind, _ in engine.ops] == ['frame_refused'] * 2
    assert counts == [1, 999] and sum(counts) == 1000
    assert '999 lines of this kind refused since the last report' in engine.ops[1][1]['message']

    # Step 3: another kind is limited on its own, and a quiet window reports the next line at once
    await engine._refuse_frame('exit', 'an exit line')
    await asyncio.sleep(0.25)
    await engine._refuse_frame('traceId', 'a later forged line')
    assert [(b['frame'], b['count']) for _, b in engine.ops[2:]] == [('exit', 1), ('traceId', 1)]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_teardown_inside_the_window_reports_nothing_more_and_leaves_no_task(catalog, engines, tmp_path):
    """Two forged lines, then a genuine exit within the window: the summary never goes out, and no task is left."""
    ts, a, b, engine, _teardowns = await _shared_engine()
    forged = {'pipeId': 1, 'traceId': engine.trace_ref(B_TRACE), 'type': 'answer', 'data': 'FORGED'}
    body = _print('>SSE*' + json.dumps(forged)) * 2 + 'time.sleep(1)\n' + _print('>EXIT*0*')

    proc, _launch, _stdio, _data_client = await _engine_runs(engine, tmp_path, body)
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.wait_for(proc.wait(), 30)

    # The first refusal was reported at once; the second waited for the window (60 s), which the teardown ended
    assert [r['count'] for r in _refused(ts)] == [1]
    assert engine._refusal_reports == {}
    pending = [t for t in asyncio.all_tasks() if '_report_pending_refusals' in repr(t.get_coro())]
    assert pending == []
    # Nothing more arrives after the teardown
    await asyncio.sleep(0.3)
    assert [r['count'] for r in _refused(ts)] == [1]


class _DevEngine(_ReportingEngine):
    """
    A dev engine's event dispatch: on_event and the activity it reads and writes.
    """

    on_event = TaskEngine.on_event
    _cancel_refusal_reports = TaskEngine._cancel_refusal_reports

    def __init__(self):
        """A private engine a request started (its pipeline events are its activity), with none yet."""
        super().__init__()
        self.id = 'dev-engine'
        self._run_kind = 'dev'
        self.shared = False
        self._run_trigger = ''
        self._last_pipeline_event = 0.0
        self._last_event_time = 0.0


@pytest.mark.asyncio
async def test_a_refused_line_is_never_pipeline_activity_so_it_never_postpones_a_dev_runs_expiry():
    """Forged exit lines and string trace ids are refused before the activity mark, which they never move."""
    engine = _DevEngine()
    for _ in range(3):
        await engine.on_event({'event': 'apaevt_exit_ignored', 'body': {'channel': 'stdout'}})
        await engine.on_event({'event': 'apaevt_sse', 'body': {'traceId': 'n.e.8', 'type': 'answer'}})
    assert engine._last_pipeline_event == 0.0
    assert [b['frame'] for _, b in engine.ops] == ['exit', 'traceId']
    await engine._cancel_refusal_reports()


@pytest.mark.asyncio
async def test_a_summary_that_already_failed_never_stops_the_teardown_cancelling_the_rest():
    """A due summary whose ops write raised: cancelling the reports logs it and goes on, so a teardown completes."""
    engine = _DevEngine()
    engine.logged = []
    engine.debug_message = engine.logged.append

    async def failing():
        raise RuntimeError('the ops stream is down')

    failed = asyncio.create_task(failing())
    await asyncio.sleep(0)
    pending = asyncio.create_task(asyncio.sleep(60))
    engine._refusal_reports = {
        'exit': {'at': 0.0, 'pending': 1, 'last': 'x', 'timer': failed},
        'traceId': {'at': 0.0, 'pending': 1, 'last': 'y', 'timer': pending},
    }

    await engine._cancel_refusal_reports()

    assert engine._refusal_reports == {} and pending.cancelled()
    assert any('the ops stream is down' in line for line in engine.logged)


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_summary_in_flight_stays_cancellable_and_lines_refused_meanwhile_are_reported_next(monkeypatch):
    """A summary whose ops write is still pending is found and cancelled by a teardown; while it runs, counts go on."""
    from ai.modules.task import task_engine as module

    monkeypatch.setattr(module, 'CONST_FRAME_REFUSAL_REPORT_SECONDS', 0.05)
    engine = _ReportingEngine()
    release = asyncio.Event()
    plain_emit = engine._emit_ops

    async def slow_emit(kind, body):
        if body.get('count', 1) > 1:
            await release.wait()
        await plain_emit(kind, body)

    engine._emit_ops = slow_emit

    # Step 1: the first is reported at once; two more make a summary, whose write then hangs
    for n in range(3):
        await engine._refuse_frame('traceId', f'line {n}')
    await asyncio.sleep(0.15)
    in_flight = engine._refusal_reports['traceId']['timer']
    assert in_flight is not None and not in_flight.done()

    # Step 2: lines refused while it reports are counted, all due once it is written: every refused
    # line is in some report
    for n in range(4):
        await engine._refuse_frame('traceId', f'late {n}')
    release.set()
    await asyncio.sleep(0.2)
    assert sum(b['count'] for _, b in engine.ops) == 7
    assert engine._refusal_reports['traceId']['timer'] is None

    # Step 3: a summary in flight at a teardown is cancelled and awaited, and reports nothing more
    release.clear()
    for n in range(3):
        await engine._refuse_frame('traceId', f'again {n}')
    await asyncio.sleep(0.15)
    hanging = engine._refusal_reports['traceId']['timer']
    assert hanging is not None and not hanging.done()
    reported = len(engine.ops)
    await TaskEngine._cancel_refusal_reports(engine)
    assert hanging.done() and engine._refusal_reports == {}
    release.set()
    await asyncio.sleep(0.1)
    assert len(engine.ops) == reported


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_summary_writing_past_the_next_window_keeps_its_place_until_the_teardown(monkeypatch):
    """A refusal after the window, while a summary's write still hangs, never replaces that summary (#3670, 4781752008)."""
    from ai.modules.task import task_engine as module

    monkeypatch.setattr(module, 'CONST_FRAME_REFUSAL_REPORT_SECONDS', 0.05)
    engine = _ReportingEngine()
    release = asyncio.Event()
    plain_emit = engine._emit_ops

    async def slow_emit(kind, body):
        if body.get('count', 1) > 1:
            await release.wait()
        await plain_emit(kind, body)

    engine._emit_ops = slow_emit

    # Step 1: a summary whose write hangs
    for n in range(3):
        await engine._refuse_frame('traceId', f'line {n}')
    await asyncio.sleep(0.15)
    writing = engine._refusal_reports['traceId']['timer']
    assert writing is not None and not writing.done()

    # Step 2: well past the next window, another refusal: counted, and the writing summary keeps its place
    await asyncio.sleep(0.15)
    await engine._refuse_frame('traceId', 'after the window')
    assert engine._refusal_reports['traceId']['timer'] is writing
    assert engine._refusal_reports['traceId']['pending'] == 1
    assert [b['count'] for _, b in engine.ops] == [1]

    # Step 3: a teardown before the write is released finds it, cancels it and waits for it
    await TaskEngine._cancel_refusal_reports(engine)
    assert writing.done() and engine._refusal_reports == {}
    release.set()
    await asyncio.sleep(0.1)
    assert [b['count'] for _, b in engine.ops] == [1]
    pending = [t for t in asyncio.all_tasks() if '_report_pending_refusals' in repr(t.get_coro())]
    assert pending == []


@pytest.mark.asyncio
@pytest.mark.full
async def test_lines_refused_after_the_teardown_cancelled_the_summaries_start_no_summary(monkeypatch):
    """The reader can still deliver lines while the teardown waits for the exit: none of them starts a summary (#3670, 4781751998)."""
    from ai.modules.task import task_engine as module

    monkeypatch.setattr(module, 'CONST_FRAME_REFUSAL_REPORT_SECONDS', 0.05)
    engine = _ReportingEngine()

    # Step 1: a first refusal reported at once, then the teardown begins and cancels the summaries
    await engine._refuse_frame('traceId', 'before the teardown')
    engine._is_terminating = True
    await TaskEngine._cancel_refusal_reports(engine)

    # Step 2: two refused lines delivered while the teardown waits for the exit
    await engine._refuse_frame('traceId', 'during the exit wait 1')
    await engine._refuse_frame('traceId', 'during the exit wait 2')

    # Step 3: no summary is started, none is left, and none reports later
    assert all(state['timer'] is None for state in engine._refusal_reports.values())
    pending = [t for t in asyncio.all_tasks() if '_report_pending_refusals' in repr(t.get_coro())]
    assert pending == []
    reported = len(engine.ops)
    await asyncio.sleep(0.15)
    assert len(engine.ops) == reported


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_stop_asked_for_while_the_teardown_waits_on_a_summary_never_turns_a_crash_into_a_stop(
    catalog, engines, tmp_path
):
    """What the run was and why it ended are read before the summaries are cancelled, so a stop meanwhile changes nothing."""
    ts, a, b, engine, _teardowns = await _shared_engine()
    cancel = engine._cancel_refusal_reports
    teardown = engine._teardown

    async def a_crash_already_reported():
        # The run's end is observed when its teardown starts: the engine reported its crash (a live process's
        # reason is read again after the exit wait, by design: a stop that ends it is why it ended)
        engine._crash = engine._crash or 'boom'
        await teardown()

    async def a_stop_arrives_meanwhile():
        engine._stop_reason = 'user'
        await cancel()

    engine._teardown = a_crash_already_reported
    engine._cancel_refusal_reports = a_stop_arrives_meanwhile
    proc, _launch, _stdio, _data_client = await _engine_runs(engine, tmp_path, 'sys.exit(3)\n')
    await asyncio.wait_for(engine._teardown_done.wait(), 30)
    await asyncio.wait_for(proc.wait(), 30)

    # Recorded as the crash it was: the holders dormant, the server told of a crash
    assert engine.dormant_reason == 'crash' and engine._status.exitCode == 3
    ts.engine_crashed.assert_called_once_with(engine)
    assert a.dormant and b.dormant
