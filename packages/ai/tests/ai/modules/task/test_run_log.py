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
Unit tests for the run-log writer (per-task JSONL event continuum).

Covers the L2 contract from the run-logging plan: seq seeding + floor lift,
size + backstop + run-end sealing at line boundaries, the continuum across
multiple runs (chapters, chapterStart flags, seq continuity), ring + age retention
deleting BOTH locations and advancing the horizon, control-file state
transitions with the flip-before-delete ordering, payload truncation that
preserves metadata, store-side-only recovery (spooled entries dropped,
uploaded entries trusted), the clock-anomaly belt-and-suspenders marker,
segment read leases with deferred deletes, and spool startup hygiene.
"""

import os
import asyncio
import json
import time
import shutil
import tempfile

import pytest

import ai.modules.task.run_log as run_log
from ai.modules.task.run_log import (
    LEASES,
    RunLogWriter,
    control_store_path,
    segment_store_path,
    spool_path,
    stream_name,
    sweep_spool_root,
    truncate_event,
)
from ai.account.file_store import FileStore
from ai.account.store import Store, StorageError
from ai.account.models import RequestContext
from ai.account.store_providers.filesystem import FilesystemStore

CLIENT = 'user-1'
# The owner every writer here writes for, and its spool / registry scope id (scope_paths)
OWNER = f'=user/{CLIENT}'
SCOPE_ID = f'user-{CLIENT}'
PROJECT = 'proj-1'
SOURCE = 'chat_1'
KIND = 'dev'
STREAM = stream_name(PROJECT, SOURCE, KIND)

# Raw-IStore prefix the account FileStore scopes everything under — tests
# reach BEHIND the FileStore with the raw istore to verify on-store layout.
STORE_PREFIX = f'users/{CLIENT}/files/'

# The continuum starts at 1 on a fresh stream (catalog-seeded thereafter:
# control.lastSeq + 1), matching production.
SEED = 1


# =============================================================================
# HELPERS
# =============================================================================


def make_stamp(start: int = SEED):
    """Build a fake task-side stamp: body eventTime + logSeq, floor-aware."""
    state = {'next': start, 'floor_calls': []}

    def stamp(message, *, event_time=None):
        # Mirror TaskEngine.stamp_log_event: the stamps ride in the BODY (the DAP
        # envelope is pure protocol); eventTime once; logSeq assigned once.
        body = message.get('body')
        if not isinstance(body, dict):
            body = {}
            message['body'] = body
        if 'eventTime' not in body:
            body['eventTime'] = event_time if event_time is not None else time.time()
        if 'logSeq' not in body:
            body['logSeq'] = state['next']
            state['next'] += 1
        return message

    def raise_floor(floor):
        # Mirror TaskEngine.raise_log_seq_floor: only ever move forward.
        state['floor_calls'].append(floor)
        if floor > state['next']:
            state['next'] = floor

    return stamp, raise_floor, state


def output_event(text: str = 'hello'):
    """A minimal loggable output event (unstamped)."""
    return {'type': 'event', 'event': 'output', 'body': {'category': 'console', 'output': text}}


def flow_event(data=None):
    """A minimal loggable flow event (unstamped)."""
    return {
        'type': 'event',
        'event': 'apaevt_flow',
        'body': {'id': 1, 'op': 'enter', 'pipes': ['base', 'x'], 'trace': {'lane': 'text', 'data': data or {}}},
    }


def flow_op(op, pid=1, component='x', data=None, pipes=None):
    """A flow event with an explicit op/component/data (unstamped); its request tree is derived from the slot."""
    body = {'id': pid, 'op': op, 'component': component, 'pipes': pipes or ['base', component], 'traceId': f'1.1.{pid}'}
    if op in ('enter', 'leave'):
        body['trace'] = {'lane': 'open', 'data': data}
    else:
        body['trace'] = {}
    return {'type': 'event', 'event': 'apaevt_flow', 'body': body}


def status_event(**fields):
    """A status-update event with the given body fields (unstamped)."""
    return {'type': 'event', 'event': 'apaevt_status_update', 'body': dict(fields)}


def make_file_store(istore) -> FileStore:
    """An internal-identity FileStore over the shared test istore.

    Each call deliberately wraps the istore in its OWN Store: separate
    handle/lock registries per consumer, modeling independent subsystems
    (writer vs reader vs a fresh process) coordinating only through the
    backend — the shape production has across processes.
    """
    return FileStore(Store(istore), CLIENT, RequestContext.internal('test'))


async def open_writer(istore, spool_root, stamp=None, raise_floor=None, kind=KIND):
    """Create + open a writer with fake stamping callbacks."""
    if stamp is None:
        stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(
        make_file_store(istore),
        OWNER,
        PROJECT,
        SOURCE,
        kind,
        stamp,
        raise_floor,
        spool_root=spool_root,
    )
    await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    return writer


def read_spool_lines(spool_root, stream=STREAM, *, decode=True, keep_keyframes=False):
    """
    Read every JSONL line currently spooled for the stream (flat files).

    Each spool file is one segment: by default its lines are decoded back to
    full events through a per-segment SegmentDecoder and keyframe preambles
    are dropped (pass decode=False / keep_keyframes=True for the raw form).
    """
    prefix = f'{SCOPE_ID}.{stream}.'
    lines = []
    for name in sorted(os.listdir(spool_root)):
        if not (name.startswith(prefix) and name.endswith('.jsonl')):
            continue
        decoder = run_log.SegmentDecoder()
        with open(os.path.join(spool_root, name), encoding='utf-8') as f:
            for line in f:
                if not line.strip():
                    continue
                msg = json.loads(line)
                if msg.get('type') == 'keyframe':
                    if decode:
                        decoder.seed(msg)
                    if keep_keyframes:
                        lines.append(msg)
                    continue
                lines.append(decoder.decode(msg) if decode else msg)
    return lines


async def read_stream_lines(istore, spool_root, stream=STREAM, *, decode=True, keep_keyframes=False):
    """
    Read the ENTIRE stream's lines: uploaded store segments (by ascending
    segment id) followed by whatever is still spooled. Runs force-seal and
    upload at end_run, so post-run assertions must look at the store, not
    the (already flip-and-deleted) spool copy.

    v2 segments carry a keyframe preamble and delta bodies: by default the
    lines are DECODED back to full events (each segment through its own
    SegmentDecoder — which also exercises the codec round-trip), and
    keyframe lines are dropped. Pass decode=False for the raw stored form,
    keep_keyframes=True to receive keyframe lines too.
    """
    lines = []

    def consume(text: str) -> None:
        decoder = run_log.SegmentDecoder()
        for line in text.splitlines():
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get('type') == 'keyframe':
                if decode:
                    decoder.seed(msg)
                if keep_keyframes:
                    lines.append(msg)
                continue
            lines.append(decoder.decode(msg) if decode else msg)

    listing = await istore.list_files(f'{STORE_PREFIX}.logs/{PROJECT}')
    names = sorted(
        path for path in (listing or []) if f'{SOURCE}.{KIND}.' in path.rsplit('/', 1)[-1] and path.endswith('.jsonl')
    )
    for path in names:
        raw = await istore.read_file(path)
        consume(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else str(raw))
    lines.extend(read_spool_lines(spool_root, stream, decode=decode, keep_keyframes=keep_keyframes))
    return lines


# =============================================================================
# FIXTURES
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


# =============================================================================
# BASIC APPEND / MARKERS
# =============================================================================


class TestAppendAndMarkers:
    @pytest.mark.asyncio
    async def test_run_begin_marker_is_first_line_and_credential_free(self, istore, spool_root):
        writer = await open_writer(istore, spool_root)
        await writer.end_run('ok')

        lines = await read_stream_lines(istore, spool_root)
        begin = lines[0]
        assert begin['event'] == 'apaevt_log_lifecycle'
        assert begin['body']['action'] == 'run-begin'
        assert begin['body']['projectId'] == PROJECT
        assert begin['body']['runKind'] == KIND
        # Body stamps present; no token anywhere in the marker.
        assert begin['body']['logSeq'] >= SEED
        assert begin['body']['eventTime'] > 0
        assert 'token' not in json.dumps(begin).lower() or 'tk_' not in json.dumps(begin)

    @pytest.mark.asyncio
    async def test_append_records_all_types_and_samples_status(self, istore, spool_root):
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        # It is a LOG: every event type delivered to clients is recorded.
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_object', 'body': {}}))
        # Two status snapshots inside one sample window: only the first lands.
        now = time.time()
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_update', 'body': {}, 'eventTime': now}))
        writer.append(stamp({'type': 'event', 'event': 'apaevt_status_update', 'body': {}, 'eventTime': now + 0.5}))
        writer.append(stamp(output_event('kept')))
        await writer.end_run('ok')

        events = [ln['event'] for ln in await read_stream_lines(istore, spool_root)]
        assert events.count('apaevt_status_object') == 1
        assert events.count('apaevt_status_update') == 1
        assert events.count('output') == 1

    @pytest.mark.asyncio
    async def test_seq_strictly_monotonic_within_run(self, istore, spool_root):
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for i in range(5):
            writer.append(stamp(output_event(f'line {i}')))
        await writer.end_run('ok')

        seqs = [ln['body']['logSeq'] for ln in await read_stream_lines(istore, spool_root)]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)


# =============================================================================
# SEGMENT CODEC (keyframes + deltas)
# =============================================================================


class TestSegmentCodec:
    @pytest.mark.asyncio
    async def test_every_segment_opens_with_keyframe(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 512)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for i in range(20):
            writer.append(stamp(output_event('x' * 100)))
        await writer._drain_uploads()
        await writer.end_run('ok')

        raw = await read_stream_lines(istore, spool_root, decode=False, keep_keyframes=True)
        # Group by segment: every stored segment file starts with a keyframe.
        listing = await istore.list_files(f'{STORE_PREFIX}.logs/{PROJECT}')
        seg_files = [p for p in (listing or []) if p.endswith('.jsonl')]
        keyframes = [m for m in raw if m.get('type') == 'keyframe']
        assert len(keyframes) == len(seg_files)
        for kf in keyframes:
            assert kf['ver'] == run_log.LOG_SCHEMA_VERSION
            assert 'status' in kf and 'openFrames' in kf and 'console' in kf

    @pytest.mark.asyncio
    async def test_golden_round_trip_status_and_leave_deltas(self, istore, spool_root, monkeypatch):
        """THE writer/reader golden test: reconstruct == exactly what was appended."""
        monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0.0)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        appended = []

        def log(msg):
            appended.append(json.loads(json.dumps(msg)))  # deep copy of the full form
            writer.append(msg)

        big = {'text': 'T' * 500, 'meta': {'name': 'doc.pdf', 'pages': 3}}
        log(stamp(status_event(totalCount=0, metrics={'cpu': 1.5, 'mem': 100})))
        log(stamp(flow_op('begin', pid=7, component='doc.pdf', pipes=['doc.pdf'])))
        log(stamp(flow_op('enter', pid=7, component='parse_1', data=big)))
        # Leave with a barely-changed payload => stored as a small delta
        changed = {'text': big['text'], 'meta': {'name': 'doc.pdf', 'pages': 4}}
        log(stamp(flow_op('leave', pid=7, component='parse_1', data=changed)))
        log(stamp(status_event(totalCount=1, metrics={'cpu': 2.0, 'mem': 100})))
        log(stamp(flow_op('end', pid=7, component='doc.pdf')))
        await writer.end_run('ok')

        # Raw form proves deltas were actually written (not just passthrough)
        raw = await read_stream_lines(istore, spool_root, decode=False)
        raw_leaves = [m for m in raw if m.get('event') == 'apaevt_flow' and m['body'].get('op') == 'leave']
        assert run_log.DELTA_KEY in raw_leaves[0]['body']['trace']['data']
        raw_statuses = [m for m in raw if m.get('event') == 'apaevt_status_update']
        assert run_log.DELTA_KEY in raw_statuses[1]['body']  # second status is a delta

        # Decoded form reconstructs the appended events EXACTLY
        decoded = await read_stream_lines(istore, spool_root)
        decoded_by_seq = {
            m['body']['logSeq']: m for m in decoded if isinstance(m.get('body'), dict) and 'logSeq' in m['body']
        }
        # ... with the seal stamp every record a writer of this version stores carries
        for original in appended:
            assert decoded_by_seq[original['body']['logSeq']] == {**original, run_log.SEAL_STAMP: run_log.SEAL_VERSION}

    @pytest.mark.asyncio
    async def test_cross_segment_leave_stored_full(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 400)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        payload = {'text': 'P' * 120, 'k': 1}
        writer.append(stamp(flow_op('begin', pid=3, component='d.pdf', pipes=['d.pdf'])))
        writer.append(stamp(flow_op('enter', pid=3, component='parse_1', data=payload)))
        # Force a seal between enter and leave: the leave's base is now in a
        # previous segment => it must be stored FULL.
        for i in range(6):
            writer.append(stamp(output_event('pad-' + 'z' * 90)))
        writer.append(stamp(flow_op('leave', pid=3, component='parse_1', data={'text': 'P' * 120, 'k': 2})))
        await writer.end_run('ok')

        raw = await read_stream_lines(istore, spool_root, decode=False)
        leaves = [m for m in raw if m.get('event') == 'apaevt_flow' and m['body'].get('op') == 'leave']
        assert leaves and run_log.DELTA_KEY not in (leaves[0]['body']['trace'].get('data') or {})
        # And the decoded stream still carries the full leave payload
        decoded = await read_stream_lines(istore, spool_root)
        dec_leaves = [m for m in decoded if m.get('event') == 'apaevt_flow' and m['body'].get('op') == 'leave']
        assert dec_leaves[0]['body']['trace']['data'] == {'text': 'P' * 120, 'k': 2}

    @pytest.mark.asyncio
    async def test_keyframe_carries_open_frames_and_console(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 400)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        writer.append(stamp(output_event('console-line-1')))
        writer.append(stamp(flow_op('begin', pid=9, component='open.pdf', pipes=['open.pdf'])))
        writer.append(stamp(flow_op('enter', pid=9, component='parse_1', data={'a': 1})))
        # Pad to force a seal while pid 9 is still open
        for i in range(6):
            writer.append(stamp(output_event('pad-' + 'w' * 90)))
        writer.append(stamp(output_event('after-boundary')))
        await writer.end_run('ok')

        raw = await read_stream_lines(istore, spool_root, decode=False, keep_keyframes=True)
        keyframes = [m for m in raw if m.get('type') == 'keyframe']
        # Some later keyframe must list the still-open frame + carried console
        carried = [kf for kf in keyframes if kf.get('openFrames')]
        assert carried, 'expected a keyframe carrying the open frame across the boundary'
        frame = carried[0]['openFrames'][0]
        assert frame['id'] == 9 and frame['component'] == 'parse_1' and frame['doc'] == 'open.pdf'
        assert isinstance(frame['touched'], list) and frame['touched']
        assert any('console-line-1' in line for line in carried[0]['console']['lines'])

    @pytest.mark.asyncio
    async def test_resumed_stream_marks_first_keyframe_incomplete(self, istore, spool_root):
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('run-1')))
        await writer.end_run('ok')

        # A FRESH process (new writer) resumes the stream: its first keyframe
        # must be marked incomplete (pre-existing open state is unknown).
        writer2 = RunLogWriter(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            stamp,
            raise_floor,
            spool_root=spool_root,
        )
        await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='h2', trace_level=None)
        writer2.append(stamp(output_event('run-2')))
        await writer2.end_run('ok')

        raw = await read_stream_lines(istore, spool_root, decode=False, keep_keyframes=True)
        keyframes = [m for m in raw if m.get('type') == 'keyframe']
        assert keyframes[0]['complete'] is True
        assert any(kf['complete'] is False for kf in keyframes[1:])


# =============================================================================
# SEALING
# =============================================================================


class TestSealing:
    @pytest.mark.asyncio
    async def test_size_seal_cuts_on_line_boundary_and_records_entry(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 512)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        for i in range(20):
            writer.append(stamp(output_event('x' * 100)))

        segments = writer._control['segments']
        assert len(segments) >= 1
        first = segments[0]
        assert first['state'] in ('spooled', 'uploaded')
        assert first['id'] == 0
        assert first['seq'] >= SEED
        assert first['startTime'] > 0 and first['endTime'] > 0
        # Chapter began in segment 0 (the run-begin marker lives there).
        assert first['chapterStart'] is True

        # Sealed spool file parses line-by-line (line-boundary cut).
        path = spool_path(spool_root, SCOPE_ID, STREAM, 0)
        with open(path, encoding='utf-8') as f:
            for line in f:
                json.loads(line)
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_backstop_seal_fires_on_age(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_BACKSTOP_SEAL_SECONDS', 0.01)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('aged')))
        writer._active_start_time -= 1.0  # age the active segment past the backstop

        assert writer._maybe_backstop_seal() is True
        assert writer._control['segments'][-1]['state'] == 'spooled'
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_backstop_does_not_fire_when_young(self, istore, spool_root):
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('young')))
        assert writer._maybe_backstop_seal() is False
        await writer.end_run('ok')


# =============================================================================
# UPLOAD / STATE TRANSITIONS
# =============================================================================


class TestUpload:
    @pytest.mark.asyncio
    async def test_drain_uploads_flips_state_then_deletes_spool(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for _ in range(10):
            writer.append(stamp(output_event('y' * 64)))
        await writer._drain_uploads()

        uploaded = [s for s in writer._control['segments'] if s['state'] == 'uploaded']
        assert uploaded, 'expected at least one uploaded segment'
        seg = uploaded[0]
        # Store object exists and matches the JSONL format.
        data = await istore.read_file(STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, seg['id']))
        for line in data.splitlines():
            json.loads(line)
        # Spool copy deleted (no lease held).
        assert not os.path.exists(spool_path(spool_root, SCOPE_ID, STREAM, seg['id']))
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_upload_failure_keeps_spool_and_retries(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for _ in range(10):
            writer.append(stamp(output_event('z' * 64)))

        # First drain fails: state stays 'spooled', file stays, queue keeps
        # it. The upload is one request (FileStore.put_bytes rides
        # IStore.write_object) — fail it there.
        original = istore.write_object

        async def boom(*args, **kwargs):
            raise RuntimeError('s3 down')

        monkeypatch.setattr(istore, 'write_object', boom)
        await writer._drain_uploads()
        seg = writer._control['segments'][0]
        assert seg['state'] == 'spooled'
        seg_spool = spool_path(spool_root, SCOPE_ID, STREAM, seg['id'])
        assert os.path.exists(seg_spool)

        # Store recovers: retry succeeds and completes the transition.
        monkeypatch.setattr(istore, 'write_object', original)
        await writer._drain_uploads()
        assert writer._control['segments'][0]['state'] == 'uploaded'
        assert not os.path.exists(seg_spool)
        await writer.end_run('ok')


# =============================================================================
# CONTINUUM ACROSS RUNS
# =============================================================================


class TestContinuum:
    @pytest.mark.asyncio
    async def test_two_runs_share_stream_chapters_and_seq_continue(self, istore, spool_root):
        stamp, raise_floor, state = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('run1')))
        await writer.end_run('ok')
        run1_last = int(writer._control['lastSeq'])

        # Second run: same identity, new writer instance (fresh process).
        # A fresh counter always starts at 1 — below the persisted lastSeq —
        # so the catalog floor lift is what carries the continuum forward.
        stamp2, raise_floor2, state2 = make_stamp()
        writer2 = RunLogWriter(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            stamp2,
            raise_floor2,
            spool_root=spool_root,
        )
        await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
        writer2.append(stamp2(output_event('run2')))
        await writer2.end_run('error', 'boom')

        control = writer2._control
        # Two completed chapters, in order, with outcomes.
        chapters = control['chapters']
        assert len(chapters) == 2
        assert chapters[0]['outcome'] == 'ok'
        assert chapters[1]['outcome'] == 'error'
        assert chapters[1]['beginSeq'] > chapters[0]['beginSeq']
        # The chapter records the run's trace level (run 2 opened with
        # 'summary'), so consumers can tell "untraced" from "no data yet".
        assert chapters[1]['traceLevel'] == 'summary'
        # Seq continued past run 1 via the catalog floor lift.
        assert raise_floor2 is not None
        assert state2['floor_calls'] and state2['floor_calls'][0] == run1_last + 1
        assert int(control['lastSeq']) > run1_last


# =============================================================================
# RETENTION (RING + AGE) AND HORIZON
# =============================================================================


class TestRetention:
    @pytest.mark.asyncio
    async def test_ring_evicts_oldest_from_both_locations(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENTS', 2)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        # Force several seals; keep uploads drained so evictions hit the store.
        for _ in range(30):
            writer.append(stamp(output_event('r' * 64)))
            await writer._drain_uploads()
        # Let pending eviction tasks run.
        import asyncio

        await asyncio.sleep(0)
        await asyncio.sleep(0)

        control = writer._control
        assert len(control['segments']) <= 2
        assert int(control['horizonSeq']) > 0
        # Evicted ids are gone from the store; retained ids are present.
        retained = {s['id'] for s in control['segments']}
        evicted_id = 0
        assert evicted_id not in retained
        files = await istore.list_files(f'{STORE_PREFIX}.logs/{PROJECT}')
        assert segment_store_path(PROJECT, SOURCE, KIND, evicted_id).split('/')[-1] not in [
            f.split('/')[-1] for f in files
        ]
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_age_eviction_drops_old_segments_and_trims_chapters(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for _ in range(10):
            writer.append(stamp(output_event('a' * 64)))

        # Backdate everything past the dev history age, then retent.
        cutoff_shift = run_log.history_seconds(KIND) + 1000
        for seg in writer._control['segments']:
            seg['startTime'] -= cutoff_shift
            seg['endTime'] -= cutoff_shift
        for ch in writer._control['chapters']:
            ch['beginTime'] -= cutoff_shift
            if ch.get('endTime'):
                ch['endTime'] -= cutoff_shift
        writer._apply_retention()

        assert writer._control['segments'] == []
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_chapters_capped_at_constant(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_CHAPTERS', 3)
        stamp, raise_floor, _ = make_stamp()
        writer = None
        for i in range(5):
            writer = RunLogWriter(
                make_file_store(istore),
                OWNER,
                PROJECT,
                SOURCE,
                KIND,
                stamp,
                raise_floor,
                spool_root=spool_root,
            )
            await writer.open(trigger='manual', user=CLIENT, pipeline_hash='h', trace_level=None)
            await writer.end_run('ok')
        assert len(writer._control['chapters']) == 3


# =============================================================================
# STORE-SIDE RECOVERY
# =============================================================================


class TestRecovery:
    @pytest.mark.asyncio
    async def test_recovery_trusts_uploaded_drops_spooled(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for _ in range(10):
            writer.append(stamp(output_event('u' * 64)))
        await writer._drain_uploads()

        # Simulate a crash mid-run WITH an un-uploaded sealed segment: craft
        # the control to contain one uploaded + one spooled entry, persist,
        # then "replace the container" (new writer, fresh spool root).
        writer._control['segments'].append(
            {
                'startTime': time.time(),
                'endTime': time.time(),
                'chapterStart': False,
                'seq': SEED + 500,
                'id': 99,
                'state': 'spooled',
            }
        )
        await writer._write_control()

        fresh_spool = tempfile.mkdtemp()
        try:
            stamp2, raise_floor2, state2 = make_stamp()
            writer2 = RunLogWriter(
                make_file_store(istore),
                OWNER,
                PROJECT,
                SOURCE,
                KIND,
                stamp2,
                raise_floor2,
                spool_root=fresh_spool,
            )
            await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='h', trace_level=None)

            segments = writer2._control['segments']
            ids = {s['id'] for s in segments}
            # The spooled entry from the "old container" died with it.
            assert 99 not in ids
            # Every entry that predates the recovery is trusted-as-uploaded;
            # entries the NEW process seals (the tiny test segment size seals
            # even the run-begin marker) are legitimately 'spooled'.
            assert all(s['state'] == 'uploaded' for s in segments if s['id'] < 6)
            # Floor lifted from the persisted lastSeq.
            assert state2['floor_calls'] and state2['floor_calls'][0] > 0
            await writer2.end_run('ok')
        finally:
            shutil.rmtree(fresh_spool, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_fresh_stream_initializes_control(self, istore, spool_root):
        writer = await open_writer(istore, spool_root)
        control_raw = await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND))
        control = json.loads(control_raw)
        assert control['schemaVer'] == run_log.LOG_SCHEMA_VERSION
        assert control['projectId'] == PROJECT
        assert control['runKind'] == KIND
        assert control['completed'] is False
        await writer.end_run('ok')
        control = json.loads(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
        assert control['completed'] is True


# =============================================================================
# TRUNCATION
# =============================================================================


class TestTruncation:
    def test_oversized_trace_data_truncated_metadata_survives(self):
        msg = flow_event(data={'blob': 'x' * 200_000})
        msg['body']['eventTime'] = 123.456
        msg['body']['logSeq'] = SEED
        clipped = truncate_event(msg, max_bytes=1024)
        assert clipped is not msg
        assert clipped['__truncated'] is True
        assert clipped['body']['eventTime'] == 123.456
        assert clipped['body']['logSeq'] == SEED
        assert clipped['body']['op'] == 'enter'
        assert clipped['body']['trace']['data']['__truncated'] is True

    def test_small_events_pass_untouched(self):
        msg = output_event('short')
        assert truncate_event(msg, max_bytes=1024) is msg

    def test_a_token_after_a_literal_escape_is_never_cut_through(self):
        # Failing first: a literal escape (written doubled) right before a sealed token read as escaping the
        # token's start, so the 1024-character cut kept part of the token, which a reader shows as text
        from ai.modules.task.run_log_seal import ESCAPE, TOKEN_END, TOKEN_START

        token = TOKEN_START + 'x' * 100 + TOKEN_END
        msg = {**output_event('a' * 970 + ESCAPE * 2 + token + 'b' * 200_000), 'seal': 1}
        output = truncate_event(msg, max_bytes=1024)['body']['output']
        assert TOKEN_START not in output and output.startswith('a' * 970 + ESCAPE * 2)

    def test_an_unsealed_output_keeps_its_first_1024_characters_whatever_they_hold(self):
        # Failing first: the cut that keeps a sealed token whole ran on records not yet sealed too (they are escaped
        # after the cut), so a literal U+E000 in console output (an icon font's glyph) dropped everything after it
        from ai.modules.task.run_log_seal import TOKEN_START

        text = 'ab' + TOKEN_START + 'x' * 5000
        output = truncate_event(output_event(text), max_bytes=1024)['body']['output']
        assert output == text[:1024] + '…[truncated]'


# =============================================================================
# LEASES + STARTUP HYGIENE
# =============================================================================


class TestLeasesAndSweep:
    def test_lease_defers_delete_until_release(self, tmp_path):
        path = str(tmp_path / 'seg.jsonl')
        with open(path, 'w') as f:
            f.write('{}\n')

        LEASES.acquire(path)
        LEASES.delete(path)
        assert os.path.exists(path), 'delete must defer while leased'
        LEASES.release(path)
        assert not os.path.exists(path), 'deferred delete must run at release'

    def test_unleased_delete_is_immediate(self, tmp_path):
        path = str(tmp_path / 'seg2.jsonl')
        with open(path, 'w') as f:
            f.write('{}\n')
        LEASES.delete(path)
        assert not os.path.exists(path)

    def test_sweep_spool_root_deletes_stale_files_only(self):
        root = tempfile.mkdtemp()
        try:
            # Our pattern: deleted. Foreign files in the shared temp: kept.
            stale = os.path.join(root, 'user-x.proj.src.dev.000003.jsonl')
            with open(stale, 'w') as f:
                f.write('{}\n')
            foreign = os.path.join(root, 'unrelated.txt')
            with open(foreign, 'w') as f:
                f.write('keep me')
            legacy = os.path.join(root, 'rocketride-runlog-spool', 'nested')
            os.makedirs(legacy)
            sweep_spool_root(root)
            assert os.path.isdir(root)
            assert not os.path.exists(stale)
            assert os.path.exists(foreign), 'sweep must never touch foreign files'
            assert not os.path.exists(os.path.join(root, 'rocketride-runlog-spool'))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class TestWriterControlLoad:
    @pytest.mark.asyncio
    async def test_a_failed_control_read_does_not_start_fresh(self, istore, spool_root, monkeypatch):
        # Only a missing control is a first run. A failed read must surface: starting
        # fresh would write an empty control over the stored chapters.
        writer = await open_writer(istore, spool_root)
        await writer.end_run('ok')

        async def failing_read(self, path, max_size=0):
            raise StorageError('boom')

        monkeypatch.setattr(FileStore, 'read', failing_read)
        with pytest.raises(StorageError, match='boom'):
            await open_writer(istore, spool_root)


# =============================================================================
# ONE LIVE WRITER PER STREAM
# =============================================================================


@pytest.mark.asyncio
async def test_an_older_writer_closing_leaves_the_newer_one_registered(istore, spool_root):
    """Two writers opened on one stream (the engine a dormant control held still closing while the one started
    again for it serves): the registry names the newer one, and the older one's end_run deregisters only itself.
    """
    older = await open_writer(istore, spool_root)
    newer = await open_writer(istore, spool_root)
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is newer
    await older.end_run('ok', '', reason='ttl')
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is newer
    await newer.end_run('ok', '', reason='user')
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None


# =============================================================================
# THE GRAMMAR: projectId.source.runKind, never the control id (plan 15 item 20)
# =============================================================================


def test_the_continuum_is_named_by_the_stable_identity_never_the_control_id():
    """C.22 changes no run-log grammar: the stream, control and segment paths are built from the project,
    the source and the run kind alone; the transient control id (32 hex) never enters a stored name.
    """
    from ai.modules.task.task_control import CONTROL_ID, mint_control_id

    control_id = mint_control_id()
    assert CONTROL_ID.match(control_id)
    assert stream_name(PROJECT, SOURCE, KIND) == 'proj-1.chat_1.dev'
    assert control_store_path(PROJECT, SOURCE, KIND) == '.logs/proj-1/chat_1.dev.json'
    assert segment_store_path(PROJECT, SOURCE, KIND, 7) == '.logs/proj-1/chat_1.dev.000007.jsonl'
    assert spool_path('/spool', CLIENT, STREAM, 7) == os.path.join('/spool', 'user-1.proj-1.chat_1.dev.000007.jsonl')
    # Nothing in the writer's signature takes a control id: the identity is (owner, project, source, kind)
    import inspect

    assert 'control_id' not in inspect.signature(RunLogWriter.__init__).parameters
    assert all(
        control_id not in name
        for name in (stream_name(PROJECT, SOURCE, KIND), control_store_path(PROJECT, SOURCE, KIND))
    )


# =============================================================================
# THE SHARED CONTINUUM (two engines of one control, one closing while the next starts)
# =============================================================================


@pytest.mark.asyncio
async def test_a_delta_encoded_status_advances_the_continuums_last_seq(istore, spool_root):
    """The codec may store a status body as a delta; the sequence bookkeeping reads the event as stamped."""
    stamp, raise_floor, _ = make_stamp(start=10)
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(status_event(completedCount=1), event_time=1000.0))
    writer.append(stamp(status_event(completedCount=2), event_time=2000.0))
    assert writer.last_seq == 12
    await writer.end_run('ok', '')


@pytest.mark.asyncio
async def test_a_writer_announces_its_open_before_its_first_storage_read(istore, spool_root):
    """A second engine joining the continuum finds the opening writer and waits for it, never opening a twin."""
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(
        make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor, spool_root=spool_root
    )
    # The storage read is held, as a slow store would hold it
    gate = asyncio.Event()
    real_load = writer._load_control

    async def held_load():
        await gate.wait()
        return await real_load()

    writer._load_control = held_load
    opening = asyncio.create_task(
        writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc', trace_level='summary')
    )
    await asyncio.sleep(0)
    found = run_log.live_writer(OWNER, PROJECT, SOURCE, KIND)
    assert found is writer and writer.is_opening and not writer.is_live
    gate.set()
    assert await writer.wait_opened() is True and writer.is_live
    await opening
    await writer.end_run('ok', '')
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None


@pytest.mark.asyncio
async def test_the_run_end_is_numbered_above_everything_the_continuum_recorded(istore, spool_root):
    """Another engine appended through this writer: the owner's synthetic run-end lifts its floor first."""
    stamp, raise_floor, state = make_stamp(start=10)
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append({'type': 'event', 'event': 'output', 'body': {'eventTime': 1000.0, 'logSeq': 500, 'output': 'x'}})
    await writer.end_run('ok', '')
    assert state['floor_calls'][-1] == 501
    # The run-end itself carried 501: it is the last sequence the continuum recorded
    assert writer.last_seq == 501


@pytest.mark.asyncio
async def test_a_reader_never_takes_an_opening_writers_empty_catalog(istore, spool_root):
    """While a writer's open awaits storage, a reader of the stream reads the persisted history, not the
    writer's not-yet-loaded catalog.
    """
    first = await open_writer(istore, spool_root)
    first.append(first._stamp({'type': 'event', 'event': 'output', 'body': {'output': 'x'}}))
    await first.end_run('ok', '')
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(
        make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor, spool_root=spool_root
    )
    gate = asyncio.Event()
    real_load = writer._load_control

    async def held_load():
        await gate.wait()
        return await real_load()

    writer._load_control = held_load
    opening = asyncio.create_task(
        writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc', trace_level='summary')
    )
    await asyncio.sleep(0)
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    catalog = await reader._load_control()
    assert catalog.get('chapters'), "the persisted history, not the opening writer's empty catalog"
    gate.set()
    await opening
    await writer.end_run('ok', '')


@pytest.mark.asyncio
async def test_a_failed_open_leaves_no_writer_behind(istore, spool_root):
    """An open that fails after marking the writer open reports not open, deregisters, and closes what it opened."""
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(
        make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor, spool_root=spool_root
    )
    real_write = writer._write_control
    calls = {'n': 0}

    async def failing_write():
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('storage refused the control record')
        return await real_write()

    writer._write_control = failing_write
    with pytest.raises(RuntimeError):
        await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc', trace_level='summary')
    assert writer.is_live is False and await writer.wait_opened() is False
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None
    assert writer._active_file is None and writer._worker is None


# =============================================================================
# A GRACEFUL STOP COMPLETES THE LIVE RUNS' RECORDINGS
# =============================================================================


@pytest.mark.asyncio
async def test_a_graceful_stop_ends_every_live_run_and_uploads_its_tail(istore, spool_root, monkeypatch):
    """A server stopped with a run in flight keeps that run's recording: its tail is sealed and in the store."""
    # Only this test's writers are live
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('before the stop')))
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is writer

    assert await run_log.end_live_runs() == 1

    # The run is completed as interrupted by the stop, with the time it happened
    chapter = writer._control['chapters'][-1]
    assert (chapter['outcome'], chapter['reason']) == ('interrupted', 'shutdown')
    assert chapter['endTime'] is not None and writer._control['completed'] is True
    assert writer.is_live is False and run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None
    # Nothing is left for the start-up sweep to delete: the whole run is in the store
    assert read_spool_lines(spool_root) == []
    lines = await read_stream_lines(istore, spool_root)
    assert [line['body']['output'] for line in lines if line.get('event') == 'output'] == ['before the stop']
    assert lines[-1]['body']['action'] == 'run-end'

    # The engine's own end of the run, when it comes, changes nothing
    await writer.end_run('cancelled', '', reason='user')
    assert writer._control['chapters'][-1]['outcome'] == 'interrupted'


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_run_that_cannot_be_ended_in_the_bound_never_holds_the_stop(istore, spool_root, monkeypatch):
    """A store that does not answer costs the stop its bound; the writer is cut off closed, and its stream's next open closes the chapter."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stuck = await open_writer(istore, spool_root)

    async def hangs(path, data):
        """A store write that never answers (the REAL end_run reaches it)."""
        await asyncio.Event().wait()

    monkeypatch.setattr(stuck._store, 'put_bytes', hangs)
    started = time.monotonic()
    assert await run_log.end_live_runs(bound_seconds=0.2) == 0
    # The bound, not the store, decides (generous for a loaded machine)
    assert time.monotonic() - started < 10.0

    # Cut off closed: not live, deregistered, its worker stopped. Nothing of it
    # lingers to take appends or a second end
    assert stuck.is_live is False and stuck._worker is None
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None

    # The store still holds the control as the open wrote it, so the stream's
    # next open closes that chapter as interrupted, as after a kill. The next
    # open is a restart's, and a start sweeps the spool first (the sealed but
    # unuploaded tail is not salvaged: the spool is ephemeral)
    sweep_spool_root(spool_root)
    reopened = await open_writer(istore, spool_root)
    assert reopened._control['chapters'][0]['outcome'] == 'interrupted'
    await reopened.end_run('ok', '')


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_run_whose_own_end_is_in_flight_when_the_stop_begins_is_waited_for(istore, spool_root, monkeypatch):
    """A connection that closed ended its run as the stop began: the stop waits for that end's upload, in its bound."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('before the stop')))

    # The engine's own end, whose segment upload is slow
    release = asyncio.Event()
    real_put = writer._store.put_bytes
    calls = {'n': 0}

    started = asyncio.Event()

    async def slow_put(path, data):
        calls['n'] += 1
        if calls['n'] == 1:
            started.set()
            await release.wait()
        return await real_put(path, data)

    monkeypatch.setattr(writer._store, 'put_bytes', slow_put)
    engines_end = asyncio.ensure_future(writer.end_run('ok', ''))
    try:
        # Bounded: an end that returned or raised before its upload fails here, not by hanging
        await asyncio.wait_for(asyncio.shield(started.wait()), 10)
    except asyncio.TimeoutError:
        release.set()
        pytest.fail(f'the end never began its upload (done: {engines_end.done()})')
    assert not engines_end.done()
    assert writer.is_live is False

    # The stop begins while that upload is out: it waits for it
    stopping = asyncio.ensure_future(run_log.end_live_runs(bound_seconds=30))
    await asyncio.sleep(0.05)
    assert not stopping.done()
    release.set()
    assert await stopping == 1
    await engines_end

    # The run's end is the engine's (the stop wrote none of its own), and the whole run is in the store
    assert writer._control['chapters'][-1]['outcome'] == 'ok'
    assert read_spool_lines(spool_root) == []
    lines = await read_stream_lines(istore, spool_root)
    assert [line['body']['output'] for line in lines if line.get('event') == 'output'] == ['before the stop']


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_run_still_opening_when_the_stop_begins_is_opened_then_ended(istore, spool_root, monkeypatch):
    """A writer the stop finds opening is not passed over: it is ended once it is open."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(
        make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor, spool_root=spool_root
    )
    release = asyncio.Event()
    real_open_stream = writer._open_stream

    async def slow_open(*args, **kwargs):
        await release.wait()
        return await real_open_stream(*args, **kwargs)

    monkeypatch.setattr(writer, '_open_stream', slow_open)
    opening = asyncio.ensure_future(
        writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc', trace_level='summary')
    )
    await asyncio.sleep(0)
    assert writer.is_opening is True

    stopping = asyncio.ensure_future(run_log.end_live_runs(bound_seconds=30))
    await asyncio.sleep(0.05)
    release.set()
    await opening
    assert await stopping == 1
    chapter = writer._control['chapters'][-1]
    assert (chapter['outcome'], chapter['reason']) == ('interrupted', 'shutdown')
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None


@pytest.mark.asyncio
async def test_a_status_sampled_away_still_counts_as_offered(istore, spool_root):
    """A status the writer did not record was still delivered under its seq: a second engine numbers above it."""
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    first = stamp(status_event())
    writer.append(first)
    # The next status inside the sampling interval is not recorded
    second = stamp(status_event())
    writer.append(second)
    assert writer.last_seq == first['body']['logSeq']
    assert writer.last_offered_seq == second['body']['logSeq'] > writer.last_seq
    await writer.end_run('ok', '')


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_run_whose_engine_is_tearing_down_writes_its_own_outcome(istore, spool_root, monkeypatch):
    """A clean exit still sending its final events is not closed as interrupted in front of them."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    # The engine has begun its teardown: its final status and end are on their way
    writer.mark_ending()
    stopping = asyncio.ensure_future(run_log.end_live_runs(bound_seconds=30))
    await asyncio.sleep(0.05)
    assert not stopping.done()
    writer.append(stamp(output_event('the final line')))
    await writer.end_run('ok', '')
    assert await stopping == 1
    assert writer._control['chapters'][-1]['outcome'] == 'ok'


@pytest.mark.asyncio
async def test_a_tail_the_store_refused_is_not_counted_and_its_spool_copy_stays(istore, spool_root, monkeypatch):
    """A seal is counted only when the tail and the final catalog are both in the store."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    writer = await open_writer(istore, spool_root)

    async def refused(path, data):
        raise StorageError('the store refused the segment')

    monkeypatch.setattr(writer._store, 'put_bytes', refused)
    assert await run_log.end_live_runs(bound_seconds=30) == 0
    assert read_spool_lines(spool_root) != []


@pytest.mark.asyncio
async def test_a_catalog_the_store_refused_keeps_the_spool_copy_of_a_segment_it_never_listed(
    istore, spool_root, monkeypatch
):
    """The segment reached the store, the catalog saying so did not: the spool copy stays, and the seal is not counted."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    writer = await open_writer(istore, spool_root)
    real_put = writer._store.put_bytes

    async def catalog_refused(path, data):
        if path == writer._control_path():
            raise StorageError('the store refused the catalog')
        return await real_put(path, data)

    monkeypatch.setattr(writer._store, 'put_bytes', catalog_refused)
    assert await run_log.end_live_runs(bound_seconds=30) == 0
    assert read_spool_lines(spool_root) != []
    # In memory the segment is flagged as stored, so the next catalog written lists it
    assert writer._control['segments'] and all(seg['state'] == 'uploaded' for seg in writer._control['segments'])


@pytest.mark.asyncio
async def test_a_catalog_refused_once_still_ends_with_the_segment_listed_uploaded(istore, spool_root, monkeypatch):
    """The catalog after an upload is refused once: the final catalog lists the segment uploaded, the spool copy goes, the seal counts, the object is put once."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    writer = await open_writer(istore, spool_root)
    real_put = writer._store.put_bytes
    puts = []
    refusals = {'left': 1}

    async def catalog_refused_once(path, data):
        puts.append(path)
        if path == writer._control_path() and refusals['left']:
            refusals['left'] -= 1
            raise StorageError('the store refused the catalog, once')
        return await real_put(path, data)

    monkeypatch.setattr(writer._store, 'put_bytes', catalog_refused_once)
    assert await run_log.end_live_runs(bound_seconds=30) == 1
    assert refusals['left'] == 0

    # The stored catalog lists every segment as uploaded, and the spool holds none of it
    control = json.loads(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert control['segments'] and all(seg['state'] == 'uploaded' for seg in control['segments'])
    assert read_spool_lines(spool_root) == []
    # Each segment went to the store once: the retry wrote only the catalog
    segment_puts = [path for path in puts if path != writer._control_path()]
    assert len(segment_puts) == len(set(segment_puts)) == len(control['segments'])


@pytest.mark.asyncio
async def test_the_run_end_is_numbered_above_what_was_offered(istore, spool_root):
    """A second engine's status the writer sampled away was still sent under its seq: the run-end goes above it."""
    stamp, raise_floor, state = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(status_event()))
    # Another engine on this continuum offers a status ten seqs on, inside the sampling interval
    other, _, _ = make_stamp(start=state['next'] + 10)
    offered = other(status_event())
    writer.append(offered)
    assert writer.last_seq < offered['body']['logSeq'] == writer.last_offered_seq
    await writer.end_run('ok', '')
    lines = await read_stream_lines(istore, spool_root)
    assert lines[-1]['body']['action'] == 'run-end'
    assert lines[-1]['body']['logSeq'] == offered['body']['logSeq'] + 1


@pytest.mark.asyncio
async def test_a_close_that_failed_still_closes_the_writer_before_it_is_deregistered(istore, spool_root, monkeypatch):
    """Writing the run-end raised: the writer takes no more appends, leaves the registry, and its spool file stays on disk."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('before the failure')))
    spool_file = writer._active_path

    def disk_full(message):
        raise OSError('no space left on the spool disk')

    monkeypatch.setattr(writer, '_append_event', disk_full)
    with pytest.raises(OSError):
        await writer.end_run('ok', '')
    assert writer.is_live is False and writer._active_file is None and writer._worker is None
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None
    assert os.path.exists(spool_file)


@pytest.mark.asyncio
@pytest.mark.full
async def test_one_deadline_bounds_the_whole_stop(istore, spool_root, monkeypatch):
    """A deadline shared by the stop's seals: a later seal spends what is left of it, never a fresh bound."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stuck = await open_writer(istore, spool_root)

    async def hangs(path, data):
        await asyncio.Event().wait()

    monkeypatch.setattr(stuck._store, 'put_bytes', hangs)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.3
    started = time.monotonic()
    assert await run_log.end_live_runs(deadline=deadline) == 0
    assert time.monotonic() - started < 2.0

    # A run started between the seals, stuck too: the second seal of the same
    # stop finds the deadline passed and spends only the floor, never a fresh bound
    late = await open_writer(istore, spool_root)
    monkeypatch.setattr(late._store, 'put_bytes', hangs)
    second = time.monotonic()
    assert await run_log.end_live_runs(deadline=deadline) == 0
    assert time.monotonic() - second < run_log._STOP_SEAL_FLOOR_SECONDS + 1.5


@pytest.mark.asyncio
async def test_a_healthy_run_started_after_the_deadline_still_gets_its_end(istore, spool_root, monkeypatch):
    """A later seal of the stop finds the deadline passed: a healthy run started between the seals still gets the floor, and its end."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    late = await open_writer(istore, spool_root)
    deadline = asyncio.get_running_loop().time() - 1.0
    assert await run_log.end_live_runs(deadline=deadline) == 1
    assert late._control['chapters'][-1]['outcome'] == 'interrupted'
    assert read_spool_lines(spool_root) == []


@pytest.mark.asyncio
@pytest.mark.full
async def test_an_ending_run_whose_engine_never_ends_it_is_sealed_after_half_the_bound(istore, spool_root, monkeypatch):
    """The engine marked its teardown and then hung: the stop waits half its bound, then closes the run as interrupted.

    The bound guards the stop's total time: half of it waits for the hung
    engine's own end, and the seal and upload of the run's tail must fit in
    the rest (less the cancel grace). At 1 s that left 0.4 s for the seal,
    which a busy machine (two test workers) missed; at 5 s the seal has 2 s.
    The floor stays half the bound, less a margin: the stop must not seal
    before it has waited for the engine.
    """
    bound = 5.0
    monkeypatch.setattr(run_log, 'WRITERS', {})
    writer = await open_writer(istore, spool_root)
    writer.mark_ending()
    started = time.monotonic()
    assert await run_log.end_live_runs(bound_seconds=bound) == 1
    assert time.monotonic() - started >= 0.45 * bound
    assert writer._control['chapters'][-1]['outcome'] == 'interrupted'
    assert writer.is_live is False


@pytest.mark.asyncio
async def test_a_segment_retention_evicts_leaves_the_upload_queue(istore, spool_root, monkeypatch):
    """A queued upload whose segment retention evicted is dropped from the queue: it never blocks the uploads behind it."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    original = istore.write_object

    async def down(*args, **kwargs):
        raise RuntimeError('the store is down')

    # The uploads queue up behind a store that is down
    monkeypatch.setattr(istore, 'write_object', down)
    for _ in range(10):
        writer.append(stamp(output_event('q' * 64)))
    await writer._drain_uploads()
    queued = list(writer._upload_queue)
    assert queued

    # Retention evicts every one of them (all past the history age)
    cutoff_shift = run_log.history_seconds(KIND) + 1000
    for seg in writer._control['segments']:
        seg['startTime'] -= cutoff_shift
        seg['endTime'] -= cutoff_shift
    writer._apply_retention()
    assert not any(seg_id in writer._upload_queue for seg_id in queued)

    # The store is back: the drain is not stuck on an evicted head
    monkeypatch.setattr(istore, 'write_object', original)
    assert await writer._drain_uploads() is True
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_a_head_evicted_while_its_upload_is_awaited_never_costs_the_next_segment(istore, spool_root, monkeypatch):
    """Retention runs on append while the drain awaits the head's upload: the next segment is still uploaded and listed."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    original = istore.write_object

    async def down(*args, **kwargs):
        raise RuntimeError('the store is down')

    # Two or more sealed segments queue up behind a store that is down
    monkeypatch.setattr(istore, 'write_object', down)
    for _ in range(10):
        writer.append(stamp(output_event('r' * 64)))
    await writer._drain_uploads()
    queued = list(writer._upload_queue)
    assert len(queued) >= 2
    head = queued[0]

    # The store is back; while the head's upload is in flight, retention evicts the head
    monkeypatch.setattr(istore, 'write_object', original)
    real_put = writer._store.put_bytes
    evicted = []

    async def put_while_retention_runs(path, data):
        if path == writer._segment_path(head) and not evicted:
            cutoff_shift = run_log.history_seconds(KIND) + 1000
            entry = next(seg for seg in writer._control['segments'] if seg['id'] == head)
            entry['startTime'] -= cutoff_shift
            entry['endTime'] -= cutoff_shift
            writer._apply_retention()
            evicted.append(head)
        return await real_put(path, data)

    monkeypatch.setattr(writer._store, 'put_bytes', put_while_retention_runs)
    assert await writer._drain_uploads() is True
    assert evicted == [head]
    assert head not in [seg['id'] for seg in writer._control['segments']]

    # Every segment the queue held besides the evicted head is in the store and listed so
    states = {seg['id']: seg['state'] for seg in writer._control['segments']}
    for seg_id in queued[1:]:
        assert states[seg_id] == 'uploaded', seg_id
    assert writer._upload_queue == []
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_a_graceful_stop_with_no_live_run_does_nothing(monkeypatch):
    monkeypatch.setattr(run_log, 'WRITERS', {})
    assert await run_log.end_live_runs() == 0
