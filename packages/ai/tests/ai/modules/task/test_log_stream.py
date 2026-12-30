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
Golden tests for the SDK DVR session (rocketride.LogEventStream).

The session is exercised against a REAL RunLogWriter-produced v2 stream
(keyframes + deltas across multiple sealed segments) through a stub client
that proxies rrext_log calls straight to RunLogReader — the same server code
path the wire uses. The hard contract under test: the session's play() must
reconstitute the information-identical event stream (== the server read()
golden), the seed watermark must splice get*()/play() with no gap and no
duplicate, and the pane reads (status/console/traces) must answer exactly
as-of the position.
"""

import asyncio
import shutil
import tempfile
import time

import pytest

import ai.modules.task.run_log as run_log
from ai.account.store_providers.filesystem import FilesystemStore
from rocketride import log_stream as rr_log_stream
from rocketride._log_codec import normalize_stamps
from rocketride.log_stream import LogEventStream

# Shared helpers from the writer test module.
from .test_run_log import (
    OWNER,
    KIND,
    PROJECT,
    SOURCE,
    flow_op,
    make_file_store,
    make_stamp,
    open_writer,
    output_event,
    status_event,
)


# =============================================================================
# FIXTURES + STUB CLIENT
# =============================================================================


@pytest.fixture
def istore():
    temp_path = tempfile.mkdtemp()
    yield FilesystemStore(f'filesystem://{temp_path}')
    shutil.rmtree(temp_path, ignore_errors=True)


@pytest.fixture
def spool_root():
    temp_path = tempfile.mkdtemp()
    yield temp_path
    shutil.rmtree(temp_path, ignore_errors=True)


class _StubLogApi:
    """client.log stand-in: proxies straight to a RunLogReader instance."""

    def __init__(self, reader):
        self._reader = reader

    async def chapters(self, project_id, source, *, team_id='', run_kind='', owner='', version=None):
        return await self._reader.chapters()

    async def segment(
        self, project_id, source, segment, *, team_id='', run_kind='', owner='', version=None, offset=0, max_bytes=None
    ):
        if max_bytes is None:
            return await self._reader.segment_raw(segment, offset=offset)
        return await self._reader.segment_raw(segment, offset=offset, max_bytes=max_bytes)


class _StubClient:
    """Minimal client shape the session needs (just the log namespace)."""

    def __init__(self, reader):
        self.log = _StubLogApi(reader)


def open_session(reader):
    """A session bound to the stub client over the standard test stream."""
    return LogEventStream(_StubClient(reader), PROJECT, SOURCE)


def make_monotonic_stamp(step: float = 0.01):
    """
    Create a stamping callback whose timestamps strictly increase from a clock
    anchored safely behind wall-clock now so coarse clocks (Windows 15.6 ms
    timer resolution) never assign identical eventTime across distinct events
    or consecutive runs.
    """
    base_stamp, raise_floor, state = make_stamp()
    clock = [time.time() - 60.0]

    def stamp(message, *, event_time=None):
        if event_time is None:
            clock[0] += step
            event_time = clock[0]
        return base_stamp(message, event_time=event_time)

    return stamp, raise_floor, state


async def seed_rich(istore, spool_root, monkeypatch):
    """
    One completed run exercising the whole codec across several segments:
    status deltas, a cross-segment trace (begin early / end late), a
    second interior trace, and console output throughout.
    """
    # Tiny seal size forces multiple segments (and thus keyframes + the
    # same-segment-only delta rule) out of a small event count.
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 700)
    stamp, raise_floor, _ = make_monotonic_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)

    # Trace 7 opens near the start and closes near the end (cross-segment).
    writer.append(stamp(status_event(state='running', objects={'ok': 0, 'bad': 0})))
    writer.append(stamp(flow_op('begin', pid=7, component='loader')))
    writer.append(stamp(flow_op('enter', pid=7, component='loader', data={'doc': 'a.txt', 'step': 1})))
    for i in range(20):
        writer.append(stamp(output_event(f'line-{i:03d}-' + 'x' * 30)))
        if i % 4 == 0:
            # Overlapping status bodies so interior updates delta-encode.
            writer.append(stamp(status_event(state='running', objects={'ok': i, 'bad': 0})))
    writer.append(stamp(sse_event(7, 'embedding chunk 3/10')))
    # An SSE on the same SLOT but another tree: a reader correlating by slot
    # would take it; the trace id says it is not this request's
    writer.append(stamp(sse_event(7, 'another tree on slot 7', tree='1.1.70')))
    writer.append(stamp(flow_op('leave', pid=7, component='loader', data={'doc': 'a.txt', 'step': 2})))
    writer.append(stamp(flow_op('end', pid=7, component='loader')))

    # Trace 9 lives in the tail of the stream.
    writer.append(stamp(flow_op('begin', pid=9, component='parser')))
    writer.append(stamp(flow_op('enter', pid=9, component='parser', data={'doc': 'b.txt'})))
    for i in range(10):
        writer.append(stamp(output_event(f'tail-{i:03d}-' + 'y' * 30)))
    writer.append(stamp(flow_op('leave', pid=9, component='parser', data={'doc': 'b.txt', 'done': True})))
    writer.append(stamp(flow_op('end', pid=9, component='parser')))

    # Slot RECYCLE: pid 7 begins a second, different request — slot ids are
    # reused, so only the begin seq can tell the two apart.
    writer.append(stamp(flow_op('begin', pid=7, component='loader')))
    writer.append(stamp(flow_op('enter', pid=7, component='loader', data={'doc': 'c.txt'})))
    writer.append(stamp(flow_op('leave', pid=7, component='loader', data={'doc': 'c.txt', 'again': True})))
    writer.append(stamp(flow_op('end', pid=7, component='loader')))

    await writer._drain_uploads()
    await writer.end_run('ok')
    return run_log.RunLogReader(
        make_file_store(istore),
        OWNER,
        PROJECT,
        SOURCE,
        KIND,
        spool_root=spool_root,
    )


def sse_event(pid, message, tree=None):
    """A node-authored SSE narration message on a pipe slot (unstamped); the tree matches flow_op's unless given."""
    return {
        'type': 'event',
        'event': 'apaevt_sse',
        'body': {'pipeId': pid, 'traceId': tree or f'1.1.{pid}', 'message': message},
    }


def golden_trace_windows(golden):
    """Every request's (beginSeq, [its events]) from the golden stream."""
    windows = []
    for i, ev in enumerate(golden):
        if ev.get('event') != 'apaevt_flow' or (ev.get('body') or {}).get('op') != 'begin':
            continue
        slot = ev['body'].get('id')
        tree = ev['body'].get('traceId')
        window = []
        for later in golden[i:]:
            body = later.get('body') or {}
            is_flow = later.get('event') == 'apaevt_flow' and body.get('id') == slot
            # An SSE belongs to the request by its TREE, never by the reused slot
            is_sse = later.get('event') == 'apaevt_sse' and body.get('traceId') == tree
            if not is_flow and not is_sse:
                continue
            window.append(later)
            if is_flow and body.get('op') == 'end':
                break
        windows.append((seq_of(ev), window))
    return windows


async def wait_until(condition, timeout=5.0):
    """Poll a condition (live pumps idle-loop; task-await would hang)."""
    deadline = time.time() + timeout
    while not condition():
        assert time.time() < deadline, 'condition not met in time'
        await asyncio.sleep(0.02)


def seq_of(ev):
    """The event's continuum seq — body.logSeq, the only place it lives."""
    return ev['body']['logSeq']


def time_of(ev):
    """The event's continuum emission time — body.eventTime."""
    return ev['body']['eventTime']


async def read_golden(reader, **kwargs):
    """Server read + client-side stamp normalization (what a session yields)."""
    return [normalize_stamps(e) for e in (await reader.read(**kwargs))['events']]


async def play_to_end(session, pos):
    """Seek, play at speed 0, and collect everything delivered."""
    played = []
    await session.seek(pos)
    await session.play(None, 0, lambda item: played.append(item['event']))
    await session._pump_task
    return played


# =============================================================================
# GOLDEN RECONSTRUCTION
# =============================================================================


class TestGoldenPlayback:
    @pytest.mark.asyncio
    async def test_play_from_start_reconstructs_stream(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        # Sanity: the scenario really produced multiple segments.
        timeline = await reader.chapters()
        assert len(timeline['segments']) >= 3

        session = open_session(reader)
        played = await play_to_end(session, time_of(golden[0]) - 1.0)
        # The hard contract: play() reproduces the server read() exactly —
        # every event, fully reconstructed, in seq order.
        assert played == golden
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_seek_splice_no_gap_no_duplicate(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)

        session = open_session(reader)
        mid_pos = time_of(golden[len(golden) // 2])
        await session.seek(mid_pos)
        # Capture the SEED watermark before play advances it.
        watermark = session._watermark
        played = []
        await session.play(None, 0, lambda item: played.append(item['event']))
        await session._pump_task

        # The watermark must actually sit inside the stream (not trivial).
        assert seq_of(golden[0]) <= watermark < seq_of(golden[-1])
        # Everything after the watermark arrives exactly once, in order.
        assert played == [e for e in golden if seq_of(e) > watermark]
        # And nothing below it is replayed: seed + played tile the stream.
        seeded = [e for e in golden if seq_of(e) <= watermark]
        assert len(seeded) + len(played) == len(golden)
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_lru_cap_evicts_and_still_reconstructs(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        timeline = await reader.chapters()
        assert len(timeline['segments']) > 2, 'scenario must exceed the test cap'

        # Cap below the segment count forces evictions DURING playback.
        monkeypatch.setattr(rr_log_stream, '_MAX_RESIDENT_SEGMENTS', 2)
        session = open_session(reader)
        played = await play_to_end(session, time_of(golden[0]) - 1.0)
        # Reconstruction is unharmed by eviction (re-fetch on demand)...
        assert played == golden
        # ...and residency respected the cap throughout (checked at the end;
        # the cap is enforced on every insert).
        assert len(session._cache) <= 2
        # Seeded reads after eviction re-materialize the covering segment.
        await session.seek(time_of(golden[-1]))
        expected = [e['body'] for e in golden if e['event'] == 'apaevt_status_update'][-1]
        assert await session.get_status() == expected
        assert len(session._cache) <= 2
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_closed_session_rejects_use(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        session = open_session(reader)
        session.close_event_stream()
        with pytest.raises(RuntimeError):
            await session.seek(0.0)


# =============================================================================
# SEEDED PANE READS
# =============================================================================


class TestSeededReads:
    @pytest.mark.asyncio
    async def test_get_chapters_matches_reader(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        session = open_session(reader)
        assert await session.get_chapters() == (await reader.chapters())['chapters']

    @pytest.mark.asyncio
    async def test_get_status_at_end_is_last_status(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        session = open_session(reader)
        await session.seek(time_of(golden[-1]))
        status = await session.get_status()
        expected = [e['body'] for e in golden if e['event'] == 'apaevt_status_update'][-1]
        assert status == expected

    @pytest.mark.asyncio
    async def test_get_status_analytics_exact_at_every_position(self, istore, spool_root, monkeypatch):
        """
        The run-analytics status fields (componentStats / slowestDocs /
        completionSeconds) reconstruct EXACTLY at every status position on
        the continuum — the keyframe+delta codec must carry the nested dict
        (per-component shallow-delta) and the list (wholesale) through
        multiple sealed segments with no fold-window or recency caveats.
        """
        # Tiny seal size forces the evolving statuses across several
        # segments, so mid-stream reads exercise keyframe + delta merging.
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 700)

        # EVERY event — run markers included — draws a strictly-increasing
        # time from one clock, so every seek position is unambiguous
        # (wall-clock stamps can collide within resolution and the markers
        # would otherwise stamp real now around the synthetic times).
        # Anchored just BEHIND now: retention and the backstop seal judge
        # segment times against the real clock, so a synthetic epoch would
        # read as ancient and be sealed/evicted out of the stream.
        stamp, raise_floor, _ = make_monotonic_stamp(step=1.0)
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        def emit(ev):
            writer.append(stamp(ev))

        # Analytics evolve one component at a time so interior updates
        # delta-encode only the changed entries.
        emit(status_event(state='running', completionSeconds=0.0, componentStats={}, slowestDocs=[]))
        for i in range(1, 6):
            for j in range(6):
                emit(output_event(f'fill-{i}-{j}-' + 'x' * 30))
            stats = {'parse': {'calls': i, 'totalSeconds': round(i * 0.7, 2), 'maxSeconds': 0.7}}
            if i > 2:
                stats['llm'] = {'calls': i - 2, 'totalSeconds': round((i - 2) * 2.1, 2), 'maxSeconds': 2.1}
            docs = [
                {'name': f'doc-{k}.txt', 'elapsed': round(3.0 - k * 0.5, 2), 'beginTime': 900.0 + k, 'beginSeq': k}
                for k in range(min(i, 3))
            ]
            emit(
                status_event(
                    state='running', completionSeconds=round(i * 1.5, 2), componentStats=stats, slowestDocs=docs
                )
            )
        await writer._drain_uploads()
        await writer.end_run('ok')
        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )

        golden = await read_golden(reader, from_seq=0)
        # Sanity: the scenario really spans multiple segments.
        assert len((await reader.chapters())['segments']) >= 3

        session = open_session(reader)
        statuses = [e for e in golden if e['event'] == 'apaevt_status_update']
        assert len(statuses) == 6
        # As-of ANY status position, statusAt answers that exact body.
        for expected in statuses:
            await session.seek(time_of(expected))
            assert await session.get_status() == expected['body']
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_get_status_folds_status_deltas_between_snapshots(self, istore, spool_root):
        """Between 5s status_update samples, get_status() folds counts/message/error/warning/object deltas."""
        base_stamp, raise_floor, _ = make_stamp()
        clock = [time.time() - 30.0]

        def stamp(message):
            clock[0] += 1.0
            return base_stamp(message, event_time=clock[0])

        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        t_pre = clock[0] + 1.0
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_message', 'body': {'message': 'Too early'}}))
        t_init = clock[0] + 1.0
        writer.append(
            stamp(
                status_event(
                    state=3,
                    serviceUp=True,
                    status='Starting',
                    completedCount=0,
                    failedCount=0,
                    errors=[],
                    warnings=[],
                )
            )
        )
        t_msg = clock[0] + 1.0
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_message', 'body': {'message': 'Webhook ready'}}))
        t_counts = clock[0] + 1.0
        writer.append(
            stamp(
                {
                    'type': 'event',
                    'event': 'apaevt_status_counts',
                    'body': {'completedCount': 4, 'failedCount': 1, 'totalCount': 5},
                }
            )
        )
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_error', 'body': {'message': 'bad json'}}))
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_warning', 'body': {'message': 'slow node'}}))
        writer.append(
            stamp({'type': 'event', 'event': 'apaevt_status_object', 'body': {'object': 'q3.txt', 'size': 42}})
        )
        t_after_deltas = clock[0]
        clock[0] += 10.0
        t_next_snap = clock[0] + 1.0
        writer.append(
            stamp(
                status_event(
                    state=3,
                    serviceUp=True,
                    status='Webhook ready',
                    completedCount=5,
                    failedCount=1,
                    errors=['bad json'],
                    warnings=['slow node'],
                )
            )
        )
        await writer.end_run('ok')

        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )
        session = open_session(reader)

        # Delta before the first status_update snapshot still yields None
        await session.seek(t_pre)
        assert await session.get_status() is None

        await session.seek(t_msg)
        s_msg = await session.get_status()
        assert s_msg is not None and s_msg['status'] == 'Webhook ready' and s_msg['completedCount'] == 0

        await session.seek(t_counts)
        s_counts = await session.get_status()
        assert s_counts is not None and s_counts['completedCount'] == 4 and s_counts['failedCount'] == 1

        await session.seek(t_after_deltas)
        s_end = await session.get_status()
        assert s_end is not None
        assert s_end['errors'] == ['bad json']
        assert s_end['warnings'] == ['slow node']
        assert s_end['currentObject'] == 'q3.txt'
        assert s_end['currentSize'] == 42

        # Subsequent full snapshot replaces folded state without duplicating errors/warnings
        await session.seek(t_next_snap)
        s_next = await session.get_status()
        assert s_next is not None
        assert s_next['completedCount'] == 5
        assert s_next['errors'] == ['bad json']
        assert s_next['warnings'] == ['slow node']

        # Earlier seek still sees the unmutated initial snapshot
        await session.seek(t_init)
        s_init = await session.get_status()
        assert s_init is not None and s_init['status'] == 'Starting' and s_init['errors'] == []
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_get_status_preserves_folded_counts_across_segment_rollover(self, istore, spool_root, monkeypatch):
        """Folded status deltas survive segment rollover and keep the new segment's delta base consistent."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 512)
        base_stamp, raise_floor, _ = make_stamp()
        clock = [time.time() - 30.0]

        def stamp(message):
            clock[0] += 1.0
            return base_stamp(message, event_time=clock[0])

        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(
            stamp(
                status_event(
                    state=3,
                    serviceUp=True,
                    status='Running',
                    completedCount=0,
                    failedCount=0,
                    errors=[],
                    warnings=[],
                )
            )
        )
        t_counts = clock[0] + 1.0
        writer.append(
            stamp(
                {
                    'type': 'event',
                    'event': 'apaevt_status_counts',
                    'body': {'completedCount': 4, 'failedCount': 0, 'totalCount': 4},
                }
            )
        )
        # Emit enough output to force rollover into a fresh segment before the next status snapshot
        for i in range(6):
            writer.append(stamp({'type': 'event', 'event': 'output', 'body': {'output': f'pad-{i}-' + ('x' * 120)}}))
        t_after_rollover = clock[0]

        # Later full snapshot in the new segment (encoded as a delta against the rolled keyframe base)
        clock[0] += 10.0
        t_next_snap = clock[0] + 1.0
        writer.append(
            stamp(
                status_event(
                    state=3,
                    serviceUp=True,
                    status='Still running',
                    completedCount=4,
                    failedCount=0,
                    errors=[],
                    warnings=[],
                )
            )
        )
        await writer.end_run('ok')

        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )
        timeline = await reader.chapters()
        assert len(timeline['segments']) >= 2

        session = open_session(reader)
        await session.seek(t_counts)
        s_pre = await session.get_status()
        assert s_pre is not None and s_pre['completedCount'] == 4

        await session.seek(t_after_rollover)
        s_rolled = await session.get_status()
        assert s_rolled is not None and s_rolled['completedCount'] == 4

        await session.seek(t_next_snap)
        s_next = await session.get_status()
        assert s_next is not None and s_next['completedCount'] == 4 and s_next['status'] == 'Still running'
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_get_console_exact_at_position(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        session = open_session(reader)
        await session.seek(time_of(golden[-1]))
        lines = await session.get_console(2000)
        # Terminal semantics: exactly what the console printed, in order —
        # the keyframe scrollback folds seamlessly into interior output.
        expected = [e['body']['output'] for e in golden if e['event'] == 'output']
        assert lines == expected[-2000:]

    @pytest.mark.asyncio
    async def test_get_traces_window_and_limit(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        session = open_session(reader)
        await session.seek(time_of(golden[-1]))
        with pytest.raises(ValueError):
            await session.get_traces(51)
        result = await session.get_traces(50)
        # Both traces are closed at the end of the run; none are in flight.
        assert result['open'] == []
        closed_ids = [t['id'] for t in result['closed']]
        assert 7 in closed_ids and 9 in closed_ids

    @pytest.mark.asyncio
    async def test_get_traces_open_across_seal_keeps_begin_seq_and_calls(self, istore, spool_root, monkeypatch):
        """A trace open across a segment seal keeps its true beginSeq, beginTime, and call count (R14-C03-03-b2)."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 700)
        stamp, raise_floor, _ = make_monotonic_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        # Trace 7 opens, enters once, then forces a seal while still inside the frame, then enters again and ends.
        writer.append(stamp(flow_op('begin', pid=7, component='loader')))
        writer.append(stamp(flow_op('enter', pid=7, component='loader', data={'step': 1})))
        for i in range(15):
            writer.append(stamp(output_event(f'in-frame-{i:02d}-' + 'x' * 40)))
        writer.append(stamp(flow_op('leave', pid=7, component='loader', data={'step': 1})))
        # Force a second seal while trace 7 is open between frames (empty stack).
        for i in range(15):
            writer.append(stamp(output_event(f'between-frames-{i:02d}-' + 'y' * 40)))
        writer.append(stamp(flow_op('enter', pid=7, component='parser', data={'step': 2})))
        writer.append(stamp(flow_op('leave', pid=7, component='parser', data={'step': 2})))
        writer.append(stamp(flow_op('end', pid=7, component='loader')))
        await writer._drain_uploads()
        await writer.end_run('ok')

        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        golden = await read_golden(reader, from_seq=0)
        timeline = await reader.chapters()
        assert len(timeline['segments']) >= 3, 'expected seals both in-frame and between-frames'

        begin_ev = next(e for e in golden if e.get('event') == 'apaevt_flow' and e['body'].get('op') == 'begin')
        end_ev = next(e for e in golden if e.get('event') == 'apaevt_flow' and e['body'].get('op') == 'end')
        true_begin_seq = seq_of(begin_ev)
        true_begin_time = time_of(begin_ev)

        # Check right after the first seal (in-frame), right after the between-frames seal, and at end.
        session = open_session(reader)
        for seg_span in timeline['segments'][1:]:
            first_ev = next((e for e in golden if seq_of(e) >= seg_span['seq']), None)
            if first_ev is None or seq_of(first_ev) >= seq_of(end_ev):
                continue
            await session.seek(time_of(first_ev))
            traces = await session.get_traces(50)
            assert len(traces['open']) == 1, f'expected trace 7 open at seg {seg_span["id"]}'
            summary = traces['open'][0]
            assert summary['beginSeq'] == true_begin_seq
            assert summary['beginTime'] == true_begin_time
            expected_calls = sum(
                1
                for e in golden
                if seq_of(e) <= seq_of(first_ev) and e.get('event') == 'apaevt_flow' and e['body'].get('op') == 'enter'
            )
            assert summary['calls'] == expected_calls
            detail = await session.get_trace(summary['beginSeq'])
            assert len(detail['events']) > 0

        await session.seek(time_of(end_ev))
        final_traces = await session.get_traces(50)
        assert final_traces['open'] == []
        assert len(final_traces['closed']) == 1
        closed = final_traces['closed'][0]
        assert closed['beginSeq'] == true_begin_seq
        assert closed['beginTime'] == true_begin_time
        assert closed['calls'] == 2
        detail = await session.get_trace(closed['beginSeq'])
        assert seq_of(detail['events'][0]) == true_begin_seq
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_keyframe_open_ceiling_caps_traces_and_frames_independently(self, istore, spool_root, monkeypatch):
        """Hitting CONST_LOG_KF_OPEN_CEILING on openTraces does not empty openFrames (R14-C03-03-b2)."""
        monkeypatch.setattr(run_log, 'CONST_LOG_KF_OPEN_CEILING', 2)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for pid in (1, 2, 3):
            writer.append(stamp(flow_op('begin', pid=pid, component=f'doc-{pid}')))
            writer.append(stamp(flow_op('enter', pid=pid, component=f'node-{pid}', data={'p': pid})))
        kf = writer._keyframe_dict()
        assert kf['partial'] is True
        assert len(kf['openTraces']) == 2
        assert len(kf['openFrames']) == 2
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_get_traces_includes_sse_only_segment_in_touched(self, istore, spool_root, monkeypatch):
        """An SSE-only segment for a seeded open trace is added to touched without incrementing calls."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 700)
        stamp, raise_floor, _ = make_monotonic_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        writer.append(stamp(flow_op('begin', pid=7, component='loader')))
        writer.append(stamp(flow_op('enter', pid=7, component='loader', data={'step': 1})))
        writer.append(stamp(flow_op('leave', pid=7, component='loader', data={'step': 1})))
        for i in range(15):
            writer.append(stamp(output_event(f'pad-{i:02d}-' + 'x' * 40)))
        sse_ev = stamp({'type': 'event', 'event': 'apaevt_sse', 'body': {'pipeId': 7, 'text': 'working'}})
        writer.append(sse_ev)
        await writer._drain_uploads()
        await writer.end_run('ok')

        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        timeline = await reader.chapters()
        assert len(timeline['segments']) >= 2
        sse_seg = next(s['id'] for s in reversed(timeline['segments']) if int(s['seq']) <= seq_of(sse_ev))
        assert sse_seg > 0

        session = open_session(reader)
        await session.seek(time_of(sse_ev))
        traces = await session.get_traces(50)
        assert len(traces['open']) == 1
        summary = traces['open'][0]
        assert summary['id'] == 7
        assert summary['calls'] == 1
        assert 0 in summary['touched'] and sse_seg in summary['touched']
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_get_trace_by_begin_seq(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        session = open_session(reader)
        # Identity contract: EVERY request resolves by its begin seq to
        # exactly its own begin..end window — including the two requests
        # sharing slot 7 (cross-segment first cycle, recycled second cycle)
        # — with NO dependence on the session position (never seeked).
        windows = golden_trace_windows(golden)
        assert len(windows) == 3, 'seed must contain three requests'
        slot7 = [w for w in windows if w[1][0]['body'].get('id') == 7]
        assert len(slot7) == 2, 'slot 7 must be recycled'
        assert any(e.get('event') == 'apaevt_sse' for _, w in windows for e in w), 'seed must narrate'
        for begin_seq, expected in windows:
            detail = await session.get_trace(begin_seq)
            assert detail['events'] == expected
            assert detail['summary']['id'] == begin_seq
            assert detail['summary']['open'] is False
        # A seq where nothing begins, and one below the horizon: both fail.
        with pytest.raises(KeyError):
            await session.get_trace(seq_of(golden[-1]) + 999)
        with pytest.raises(KeyError):
            await session.get_trace(1)

    @pytest.mark.asyncio
    async def test_get_trace_reaches_active_segment_growth(self, istore, spool_root, monkeypatch):
        # The live scenario: the session caches the ACTIVE segment, then a
        # NEW request runs — its events exist only in the segment's growth
        # (and the live tail). get_trace must re-extend the stale cached
        # copy and resolve the new begin seq.
        # A live run (one large segment, so everything stays in the active
        # one) holding one finished request, and a reader over its stream
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1 << 20)
        stamp, raise_floor, state = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(flow_op('begin', pid=3, component='x')))
        writer.append(stamp(flow_op('end', pid=3, component='x')))
        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )

        session = open_session(reader)
        # Cache the active segment NOW — it goes stale the moment more
        # events land behind it.
        await session.seek(time.time())

        # A new request runs: its events exist only in the active segment's growth
        begin_seq = state['next']
        writer.append(stamp(flow_op('begin', pid=3, component='y')))
        writer.append(stamp(flow_op('enter', pid=3, component='y', data={'k': 1})))
        writer.append(stamp(flow_op('leave', pid=3, component='y', data={'k': 2})))
        writer.append(stamp(flow_op('end', pid=3, component='y')))

        # get_trace re-extends the stale cached copy and resolves it by its begin seq
        detail = await session.get_trace(begin_seq)
        assert [e['body']['op'] for e in detail['events']] == ['begin', 'enter', 'leave', 'end']
        # The growth decodes correctly too (leave deltas resolve against
        # their enter through the persisted per-segment decoder).
        assert detail['events'][2]['body']['trace']['data'] == {'k': 2}
        assert detail['summary']['open'] is False
        session.close_event_stream()
        # The run stayed live for the test; ending it closes its spool file
        # and stops its worker, as the task does at teardown
        await writer.end_run('ok')


# =============================================================================
# LIVE INGEST
# =============================================================================


class TestLiveIngest:
    @pytest.mark.asyncio
    async def test_live_arrivals_deliver_through_the_pump(self, istore, spool_root, monkeypatch):
        # A LIVE (no end_run) stream: play drains the disk and auto-pins;
        # arrivals then POKE the pump, which is the one delivery path.
        # A live run with one event (one large segment) and a reader over its stream
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1 << 20)
        stamp, raise_floor, state = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('boot')))
        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )

        # Playing from the start drains the disk and flips the session to live mode
        session = open_session(reader)
        delivered = []
        await session.seek(0.0)
        await session.play(None, 0, lambda item: delivered.append(item['event']))
        await session._pump_task
        assert session._pinned is True, 'exhausting the walk on a live stream flips to live mode'
        base = len(delivered)

        # The very next event, recorded before it is sent, as the engine does:
        # the writer assigns its seq, and the wire copy is what a session is fed
        next_seq = state['next']
        writer.append(stamp(output_event('live-line')))
        (event,) = await read_golden(reader, from_seq=next_seq)
        # LIVE MODE: bucket append + direct, synchronous delivery.
        session.ingest_live(event)
        assert delivered[base:] == [event]
        session.ingest_live(event)  # duplicate seq must be dropped silently
        assert delivered[base:] == [event]
        assert session._watermark == seq_of(event)

        # An arrival PAST a gap is never delivered across it. Two more events
        # are recorded and only the SECOND reaches this wire (the first was
        # sent while the connection was down): the session reads the disk
        # first (DISK FIRST), and delivers the recorded one before the arrival
        missed_seq = state['next']
        writer.append(stamp(output_event('recorded, never on this wire')))
        writer.append(stamp(output_event('past a gap')))
        missed, ahead = await read_golden(reader, from_seq=missed_seq)
        session.ingest_live(ahead)
        assert delivered[base:] == [event]
        await session._pump_task
        assert [seq_of(e) for e in delivered[base:]] == [seq_of(event), seq_of(missed), seq_of(ahead)]
        assert delivered[base + 1]['body']['output'] == 'recorded, never on this wire'
        assert session._watermark == seq_of(ahead)
        session.close_event_stream()
        # The run stayed live for the test; ending it closes its spool file
        # and stops its worker, as the task does at teardown
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_raced_fetch_still_delivers_through_poke(self, istore, spool_root, monkeypatch):
        # The stop-the-job case: a disk fetch (getTrace) races ahead of
        # the wire — the arrivals are then "already on disk" and skipped,
        # but they MUST still deliver: the dropped arrival pokes the pump,
        # which serves the fetched growth from the cache in order.
        # A live run with one event (one large segment) and a reader over its stream
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1 << 20)
        stamp, raise_floor, state = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('boot')))
        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )

        # Playing from the start drains the disk and flips the session to live mode
        session = open_session(reader)
        delivered = []
        await session.seek(0.0)
        await session.play(None, 0, lambda item: delivered.append(item['event']))
        await session._pump_task
        assert session._pinned is True
        base = len(delivered)

        # Disk grows: a whole trace lands in the spool...
        begin_seq = state['next']
        writer.append(stamp(flow_op('begin', pid=5, component='z')))
        writer.append(stamp(flow_op('enter', pid=5, component='z', data={'n': 1})))
        writer.append(stamp(flow_op('leave', pid=5, component='z', data={'n': 2})))
        writer.append(stamp(flow_op('end', pid=5, component='z')))
        # ...and a fetch pulls those bytes into the cache (getTrace).
        await session.get_trace(begin_seq)
        assert delivered[base:] == [], 'a fetch alone must not deliver'

        # The wire copies arrive as they always do — disk copies are
        # IRRELEVANT to live delivery: each arrival delivers directly,
        # exactly once, in order.
        golden = await read_golden(reader, from_seq=begin_seq)
        for wire_copy in golden:
            session.ingest_live(wire_copy)
        assert [e['body']['op'] for e in delivered[base:]] == ['begin', 'enter', 'leave', 'end']

        # And a HISTORY walk over the same range delivers each event once —
        # the cursor skips the disk/bucket overlap on its own.
        replayed = []
        await session.seek(0.0)
        await session.play(None, 0, lambda item: replayed.append(item['event']))
        await session._pump_task
        seqs = [seq_of(e) for e in replayed]
        assert seqs == sorted(set(seqs)), 'no duplicates, strict order'
        assert [seq_of(e) for e in golden] == seqs[-len(golden) :]
        session.close_event_stream()
        # The run stayed live for the test; ending it closes its spool file
        # and stops its worker, as the task does at teardown
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_size_trigger_reconciles_tail_against_catalog(self, istore, spool_root, monkeypatch):
        reader = await seed_rich(istore, spool_root, monkeypatch)
        golden = await read_golden(reader, from_seq=0)
        timeline = await reader.chapters()
        # Catalog coverage cutoff: the newest segment's first seq — anything
        # below it lives in a sealed, cataloged segment.
        cutoff = timeline['segments'][-1]['seq']
        sealed = [e for e in golden if seq_of(e) < cutoff]
        assert sealed, 'scenario must span multiple segments'

        session = open_session(reader)
        # Tiny threshold so a handful of events trips the reconcile.
        monkeypatch.setattr(rr_log_stream, '_LIVE_BUCKET_SPLIT_BYTES', 200)
        for event in sealed:
            session.ingest_live(event)
        # One event beyond the catalog must SURVIVE the reconcile.
        fresh = dict(golden[-1])
        fresh['body'] = dict(fresh['body'])
        fresh['body']['logSeq'] = seq_of(golden[-1]) + 999
        session.ingest_live(fresh)
        # Await the reconcile task itself (yield loops cannot cover its
        # real file I/O deterministically).
        assert session._reconcile_task is not None
        await session._reconcile_task
        assert all(seq_of(e) >= cutoff for e in session._live.events)
        assert any(seq_of(e) == seq_of(fresh) for e in session._live.events)
        # Byte accounting matches what is actually retained.
        assert session._live_bytes > 0
        assert not session._reconciling


class TestCrashedRunTraces:
    @pytest.mark.asyncio
    async def test_crashed_run_closes_open_trace_with_error_and_does_not_stitch_next_run(
        self, istore, spool_root, monkeypatch
    ):
        """R15-C11-05-b2: end_run closes any open trace with an error end event; a later run never stitches into it."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1 << 20)
        stamp, raise_floor, state = make_monotonic_stamp()

        writer1 = await open_writer(istore, spool_root, stamp, raise_floor)
        run1_begin = state['next']
        ev_begin1 = flow_op('begin', pid=0, component='doc1.txt', pipes=['doc1.txt'])
        ev_begin1['body']['controlId'] = '=control/run1'
        ev_begin1['body']['userId'] = 'user-a'
        writer1.append(stamp(ev_begin1))
        ev_enter1 = flow_op('enter', pid=0, component='fail_1', pipes=['doc1.txt', 'fail_1'], data={'text': 'sigkill'})
        ev_enter1['body']['controlId'] = '=control/run1'
        ev_enter1['body']['userId'] = 'user-a'
        writer1.append(stamp(ev_enter1))
        await writer1.end_run('error', 'worker killed by SIGKILL')

        writer2 = await open_writer(istore, spool_root, stamp, raise_floor)
        run2_begin = state['next']
        for op, comp in [('begin', 'doc2.txt'), ('enter', 'fail_1'), ('leave', 'fail_1'), ('end', 'doc2.txt')]:
            ev = flow_op(op, pid=0, component=comp, pipes=['doc2.txt'])
            ev['body']['controlId'] = '=control/run2'
            ev['body']['userId'] = 'user-a'
            writer2.append(stamp(ev))
        await writer2.end_run('ok')

        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )
        session = open_session(reader)
        chapters = await session.get_chapters()
        assert len(chapters) == 2

        await session.seek(chapters[0]['endTime'])
        traces = await session.get_traces(50)
        assert traces['open'] == []
        assert len(traces['closed']) == 1
        assert traces['closed'][0]['beginSeq'] == run1_begin
        assert traces['closed'][0]['open'] is False

        detail1 = await session.get_trace(run1_begin)
        assert detail1['summary']['open'] is False
        ops1 = [e['body'].get('op') for e in detail1['events']]
        assert ops1 == ['begin', 'enter', 'end']
        assert {e['body'].get('controlId') for e in detail1['events']} == {'=control/run1'}
        assert {e['body'].get('userId') for e in detail1['events']} == {'user-a'}
        assert detail1['events'][-1]['body']['trace'] == {'result': 'error', 'error': 'worker killed by SIGKILL'}

        detail2 = await session.get_trace(run2_begin)
        assert detail2['summary']['open'] is False
        assert [e['body'].get('op') for e in detail2['events']] == ['begin', 'enter', 'leave', 'end']
        assert {e['body'].get('controlId') for e in detail2['events']} == {'=control/run2'}
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_legacy_unclosed_trace_stops_at_run_boundary_and_chapter_end(self):
        """R15-C11-05-b2: even without a synthetic end event, get_traces and get_trace never leak open or stitch runs."""
        import json as _json

        base = 1700000000.0
        # Recording with NO synthetic end event on run 1 (e.g. abrupt server crash or legacy segment)
        seg0 = (
            '\n'.join(
                [
                    _json.dumps(
                        {
                            'type': 'keyframe',
                            'ver': 2,
                            'status': {},
                            'openFrames': [],
                            'closedRecent': [],
                            'console': {'lines': []},
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_log_lifecycle',
                            'body': {'action': 'run-begin', 'logSeq': 1, 'eventTime': base},
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'begin',
                                'component': 'a.txt',
                                'pipes': ['a.txt'],
                                'controlId': '=control/1',
                                'logSeq': 2,
                                'eventTime': base + 1,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'enter',
                                'component': 'n1',
                                'pipes': ['a.txt', 'n1'],
                                'controlId': '=control/1',
                                'logSeq': 3,
                                'eventTime': base + 2,
                            },
                        }
                    ),
                    # Interleaved event from a different control on the same slot must be ignored
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'end',
                                'component': 'other.txt',
                                'pipes': ['other.txt'],
                                'controlId': '=control/other',
                                'logSeq': 4,
                                'eventTime': base + 2.5,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_log_lifecycle',
                            'body': {'action': 'run-end', 'outcome': 'error', 'logSeq': 5, 'eventTime': base + 3},
                        }
                    ),
                ]
            )
            + '\n'
        )
        seg1 = (
            '\n'.join(
                [
                    _json.dumps(
                        {
                            'type': 'keyframe',
                            'ver': 2,
                            'status': {},
                            'openFrames': [],
                            'closedRecent': [],
                            'console': {'lines': []},
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_log_lifecycle',
                            'body': {'action': 'run-begin', 'logSeq': 6, 'eventTime': base + 10},
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'begin',
                                'component': 'b.txt',
                                'pipes': ['b.txt'],
                                'controlId': '=control/2',
                                'logSeq': 7,
                                'eventTime': base + 11,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'end',
                                'component': 'b.txt',
                                'pipes': ['b.txt'],
                                'controlId': '=control/2',
                                'logSeq': 8,
                                'eventTime': base + 12,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_log_lifecycle',
                            'body': {'action': 'run-end', 'outcome': 'ok', 'logSeq': 9, 'eventTime': base + 13},
                        }
                    ),
                ]
            )
            + '\n'
        )

        class _FakeReader:
            async def chapters(self):
                return {
                    'chapters': [
                        {'beginSeq': 1, 'beginTime': base, 'endTime': base + 3, 'outcome': 'error'},
                        {'beginSeq': 6, 'beginTime': base + 10, 'endTime': base + 13, 'outcome': 'ok'},
                    ],
                    'segments': [
                        {
                            'id': 0,
                            'startTime': base,
                            'endTime': base + 3,
                            'seq': 1,
                            'state': 'uploaded',
                            'bytes': len(seg0),
                        },
                        {
                            'id': 1,
                            'startTime': base + 10,
                            'endTime': base + 13,
                            'seq': 6,
                            'state': 'uploaded',
                            'bytes': len(seg1),
                        },
                    ],
                    'horizonSeq': 1,
                    'completed': True,
                }

            async def segment_raw(self, seg_id, offset=0, max_bytes=None):
                raw = (seg0 if seg_id == 0 else seg1).encode('utf-8')
                return {'data': raw[offset:].decode('utf-8'), 'size': len(raw), 'nextOffset': None, 'final': True}

        session = open_session(_FakeReader())
        # Mid-run before run-end: trace is still open
        await session.seek(base + 2)
        mid = await session.get_traces(50)
        assert len(mid['open']) == 1 and mid['open'][0]['beginSeq'] == 2

        # At run-end: trace is closed, not open
        await session.seek(base + 3)
        after = await session.get_traces(50)
        assert after['open'] == []
        assert len(after['closed']) == 1 and after['closed'][0]['beginSeq'] == 2
        assert after['closed'][0]['open'] is False
        assert after['closed'][0]['elapsed'] == pytest.approx(2.0)

        # get_trace stops at run-end, ignores other controlId, and never stitches run 2
        detail = await session.get_trace(2)
        assert detail['summary']['open'] is False
        assert detail['summary']['elapsed'] == pytest.approx(2.0)
        assert [e['body']['logSeq'] for e in detail['events']] == [2, 3]
        assert {e['body']['controlId'] for e in detail['events']} == {'=control/1'}
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_no_run_end_chapter_fallback_and_recycled_slot_begin(self):
        """R15-C11-05-b2: server crash without run-end closes via chapter endTime without fetching later chapters; recycled begin stops mid-chapter."""
        import json as _json

        base = 1700000100.0
        kf = _json.dumps(
            {'type': 'keyframe', 'ver': 2, 'status': {}, 'openFrames': [], 'closedRecent': [], 'console': {'lines': []}}
        )
        # No run-end in seg0; trace at seq 2 is followed by a recycled begin at seq 4 on the same slot,
        # and trace at seq 4 is left open when chapter 1 ends abruptly (closed via chapter.endTime).
        seg0 = (
            '\n'.join(
                [
                    kf,
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_log_lifecycle',
                            'body': {'action': 'run-begin', 'logSeq': 1, 'eventTime': base},
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'begin',
                                'component': 'first.txt',
                                'pipes': ['first.txt'],
                                'logSeq': 2,
                                'eventTime': base + 1,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'enter',
                                'component': 'n1',
                                'pipes': ['first.txt', 'n1'],
                                'logSeq': 3,
                                'eventTime': base + 1.5,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'begin',
                                'component': 'second.txt',
                                'pipes': ['second.txt'],
                                'logSeq': 4,
                                'eventTime': base + 2,
                            },
                        }
                    ),
                ]
            )
            + '\n'
        )
        fetched_segs = []

        class _CrashReader:
            async def chapters(self):
                return {
                    'chapters': [
                        {'beginSeq': 1, 'beginTime': base, 'endTime': base + 5, 'outcome': 'interrupted'},
                        {'beginSeq': 10, 'beginTime': base + 20, 'endTime': base + 25, 'outcome': 'ok'},
                    ],
                    'segments': [
                        {
                            'id': 0,
                            'startTime': base,
                            'endTime': base + 5,
                            'seq': 1,
                            'state': 'uploaded',
                            'bytes': len(seg0),
                        },
                        {
                            'id': 1,
                            'startTime': base + 20,
                            'endTime': base + 25,
                            'seq': 10,
                            'state': 'uploaded',
                            'bytes': 100,
                        },
                    ],
                    'horizonSeq': 1,
                    'completed': True,
                }

            async def segment_raw(self, seg_id, offset=0, max_bytes=None):
                fetched_segs.append(seg_id)
                raw = seg0.encode('utf-8') if seg_id == 0 else b''
                return {'data': raw[offset:].decode('utf-8'), 'size': len(raw), 'nextOffset': None, 'final': True}

        session = open_session(_CrashReader())
        # Recycled begin stops trace 2 before seq 4
        d1 = await session.get_trace(2)
        assert d1['summary']['open'] is False
        assert [e['body']['logSeq'] for e in d1['events']] == [2, 3]

        # Trace 4 has no end and no run-end; closes via chapter endTime without fetching seg 1
        d2 = await session.get_trace(4)
        assert d2['summary']['open'] is False
        assert d2['summary']['elapsed'] == pytest.approx(3.0)
        assert [e['body']['logSeq'] for e in d2['events']] == [4]
        assert 1 not in fetched_segs

        # Seeking to chapter 1 endTime closes trace 4 via chapter endTime fallback
        await session.seek(base + 5)
        tr = await session.get_traces(50)
        assert tr['open'] == []
        assert len(tr['closed']) == 1 and tr['closed'][0]['beginSeq'] == 4
        assert tr['closed'][0]['elapsed'] == pytest.approx(3.0)
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_keyframe_bare_slot_is_reconciled_when_reused_by_control_begin(self):
        """A later begin with controlId replaces an unended keyframe entry seeded under the bare slot id."""
        import json as _json

        base = 2000.0
        seg0 = (
            '\n'.join(
                [
                    _json.dumps(
                        {
                            'type': 'keyframe',
                            'ver': 2,
                            'status': {},
                            'openFrames': [{'id': 0, 'enterSeq': 1, 'doc': 'stale.txt', 'enterTime': base}],
                            'closedRecent': [],
                            'console': {'lines': []},
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'begin',
                                'component': 'fresh.txt',
                                'pipes': ['fresh.txt'],
                                'controlId': '=control/1',
                                'logSeq': 2,
                                'eventTime': base + 1,
                            },
                        }
                    ),
                    _json.dumps(
                        {
                            'type': 'event',
                            'event': 'apaevt_flow',
                            'body': {
                                'id': 0,
                                'op': 'end',
                                'component': 'fresh.txt',
                                'pipes': ['fresh.txt'],
                                'controlId': '=control/1',
                                'logSeq': 3,
                                'eventTime': base + 2,
                            },
                        }
                    ),
                ]
            )
            + '\n'
        )

        class _KeyframeReuseReader:
            async def chapters(self):
                return {
                    'chapters': [{'beginSeq': 1, 'beginTime': base, 'endTime': None, 'outcome': None}],
                    'segments': [
                        {
                            'id': 0,
                            'startTime': base,
                            'endTime': base + 2,
                            'seq': 1,
                            'state': 'uploaded',
                            'bytes': len(seg0),
                        }
                    ],
                    'horizonSeq': 1,
                    'completed': False,
                }

            async def segment_raw(self, seg_id, offset=0, max_bytes=None):
                raw = seg0.encode('utf-8')
                return {'data': raw[offset:].decode('utf-8'), 'size': len(raw), 'nextOffset': None, 'final': True}

        session = open_session(_KeyframeReuseReader())
        await session.seek(base + 2)
        tr = await session.get_traces(50)
        assert tr['open'] == []
        assert len(tr['closed']) == 1 and tr['closed'][0]['beginSeq'] == 2
        session.close_event_stream()

    @pytest.mark.asyncio
    async def test_keyframe_seeded_closure_uses_trace_begin_time_or_omits_elapsed(self):
        """Keyframe-seeded traces compute elapsed from trace beginTime and omit elapsed when only enterTime exists."""
        import json as _json

        base = 3000.0
        # Trace 1 has true beginTime=base (entered component at base+10); trace 2 is legacy (only enterTime=base+10).
        seg_ch_end = (
            _json.dumps(
                {
                    'type': 'keyframe',
                    'ver': 2,
                    'status': {},
                    'openFrames': [
                        {'id': 1, 'beginSeq': 1, 'beginTime': base, 'enterSeq': 2, 'enterTime': base + 10, 'doc': 'a'},
                        {'id': 2, 'enterSeq': 3, 'enterTime': base + 10, 'doc': 'b'},
                    ],
                    'closedRecent': [],
                    'console': {'lines': []},
                }
            )
            + '\n'
        )
        seg_run_end = seg_ch_end + (
            _json.dumps(
                {
                    'type': 'event',
                    'event': 'apaevt_log_lifecycle',
                    'body': {'action': 'run-end', 'logSeq': 4, 'eventTime': base + 20},
                }
            )
            + '\n'
        )

        class _Reader:
            def __init__(self, data, ch_end):
                self._data = data
                self._ch_end = ch_end

            async def chapters(self):
                return {
                    'chapters': [{'beginSeq': 1, 'beginTime': base, 'endTime': self._ch_end, 'outcome': 'ok'}],
                    'segments': [
                        {
                            'id': 0,
                            'startTime': base,
                            'endTime': base + 20,
                            'seq': 1,
                            'state': 'uploaded',
                            'bytes': len(self._data),
                        }
                    ],
                    'horizonSeq': 1,
                    'completed': True,
                }

            async def segment_raw(self, seg_id, offset=0, max_bytes=None):
                raw = self._data.encode('utf-8')
                return {'data': raw[offset:].decode('utf-8'), 'size': len(raw), 'nextOffset': None, 'final': True}

        # Chapter-end closure path (get_traces)
        s1 = open_session(_Reader(seg_ch_end, base + 20))
        await s1.seek(base + 20)
        tr1 = await s1.get_traces(50)
        by_id_1 = {e['id']: e for e in tr1['closed']}
        assert tr1['open'] == []
        assert by_id_1[1]['elapsed'] == pytest.approx(20.0)
        assert 'elapsed' not in by_id_1[2]
        s1.close_event_stream()

        # Run-end lifecycle closure path (_fold_traces)
        s2 = open_session(_Reader(seg_run_end, None))
        await s2.seek(base + 20)
        tr2 = await s2.get_traces(50)
        by_id_2 = {e['id']: e for e in tr2['closed']}
        assert tr2['open'] == []
        assert by_id_2[1]['elapsed'] == pytest.approx(20.0)
        assert 'elapsed' not in by_id_2[2]
        s2.close_event_stream()
