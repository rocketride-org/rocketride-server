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
multiple runs (chapters, chapterStart flags, seq continuity), size + age retention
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
from types import SimpleNamespace

import pytest
from rocketlib import extended_length_path

import ai.modules.task.run_log as run_log
from ai.constants import CONST_LOG_HISTORY_SECONDS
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
from ai.account.store import Store, StorageError, StorageNotFoundError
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


@pytest.fixture(autouse=True)
def _no_unsalvaged_streams(monkeypatch):
    """Each test starts with no stream held back by an earlier test's failed salvage."""
    monkeypatch.setattr(run_log, '_UNSALVAGED', {})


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
    async def test_append_never_samples_away_state_transition(self, istore, spool_root):
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)

        now = time.time()
        writer.append(stamp(status_event(state=1, serviceUp=False, status=''), event_time=now))
        # State change inside the 5s window must land immediately.
        writer.append(stamp(status_event(state=3, serviceUp=True, status='Ready'), event_time=now + 0.5))
        # Same state inside the 5s window is still sampled away.
        writer.append(stamp(status_event(state=3, serviceUp=True, status='Still ready'), event_time=now + 1.0))
        await writer.end_run('ok')

        statuses = [
            ln['body'] for ln in await read_stream_lines(istore, spool_root) if ln['event'] == 'apaevt_status_update'
        ]
        assert [(s['state'], s['serviceUp']) for s in statuses] == [(1, False), (3, True)]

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
# RETENTION (SIZE + AGE + CATALOG LENGTH) AND HORIZON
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
        cutoff_shift = CONST_LOG_HISTORY_SECONDS + 1000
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

    @pytest.mark.asyncio
    async def test_ring_eviction_trims_evicted_run_chapter_and_advances_horizon(self, istore, spool_root, monkeypatch):
        """Evicting a single-segment run trims its chapter too, so chapters()[0] is readable (R14-C03-04-b2)."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENTS', 2)
        stamp, raise_floor, _ = make_stamp()
        begin_seqs = []
        for i in range(4):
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
            begin_seqs.append(writer.chapter_begin_seq)
            writer.append(stamp(output_event(f'run-{i}')))
            await writer.end_run('ok')

        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        listing = await reader.chapters()
        assert len(listing['segments']) == 2
        assert [ch['beginSeq'] for ch in listing['chapters']] == begin_seqs[2:]
        assert listing['horizonSeq'] == listing['segments'][0]['seq'] == begin_seqs[2]

        # Reading an evicted run reports truncation at the first retained seq.
        evicted_page = await reader.read(from_seq=begin_seqs[1], max_events=1)
        assert evicted_page['truncatedAtSeq'] == begin_seqs[2]
        assert evicted_page['events'][0]['body']['logSeq'] == begin_seqs[2]

        # Reading the oldest listed chapter returns that exact run with no truncation marker.
        oldest_page = await reader.read(from_seq=listing['chapters'][0]['beginSeq'], max_events=1)
        assert oldest_page.get('truncatedAtSeq') is None
        assert oldest_page['events'][0]['body']['logSeq'] == begin_seqs[2]

    @pytest.mark.asyncio
    async def test_ring_eviction_keeps_straddling_multi_segment_chapter(self, istore, spool_root, monkeypatch):
        """A multi-segment run whose first segment is evicted keeps its chapter while later segments remain (R14-C03-04-b2)."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 300)
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENTS', 2)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        begin_seq = writer.chapter_begin_seq
        for i in range(12):
            writer.append(stamp(output_event(f'chunk-{i:02d}-' + 'x' * 80)))
        await writer.end_run('ok')

        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        listing = await reader.chapters()
        assert len(listing['segments']) == 2
        assert listing['segments'][0]['chapterStart'] is False
        assert [ch['beginSeq'] for ch in listing['chapters']] == [begin_seq]
        page = await reader.read(from_seq=begin_seq, max_events=1)
        assert page['truncatedAtSeq'] == listing['segments'][0]['seq'] == listing['horizonSeq']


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

    def test_non_ascii_event_under_utf8_cap_passes_untouched_and_over_cap_reports_utf8_bytes(self):
        # 12,000 CJK chars = 36 KB UTF-8 (under 64 KB), even though ASCII-escaped JSON would exceed 72 KB
        under = flow_event(data={'text': '日' * 12_000})
        assert truncate_event(under) is under

        # 25,000 CJK chars = 75 KB UTF-8 (over 64 KB): __originalBytes must report UTF-8 bytes, not escaped length
        over = flow_event(data={'text': '日' * 25_000})
        expected_bytes = len(json.dumps(over, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        clipped = truncate_event(over)
        assert clipped['__truncated'] is True
        assert clipped['body']['trace']['data'] == {'__truncated': True, '__originalBytes': expected_bytes}

    def test_a_token_after_a_literal_escape_is_never_cut_through(self):
        # Failing first: a literal escape (written doubled) right before a sealed token read as escaping the
        # token's start, so the 1024-character cut kept part of the token, which a reader shows as text
        from ai.modules.task.run_log_seal import ESCAPE, TOKEN_END, TOKEN_START

        token = TOKEN_START + 'x' * 100 + TOKEN_END
        msg = {**output_event('a' * 970 + ESCAPE * 2 + token + 'b' * 200_000), 'seal': 1}
        output = truncate_event(msg, max_bytes=4096)['body']['output']
        assert TOKEN_START not in output and output.startswith('a' * 970 + ESCAPE * 2)

    def test_an_unsealed_output_keeps_its_first_1024_characters_whatever_they_hold(self):
        # Failing first: the cut that keeps a sealed token whole ran on records not yet sealed too (they are escaped
        # after the cut), so a literal U+E000 in console output (an icon font's glyph) dropped everything after it
        from ai.modules.task.run_log_seal import TOKEN_START

        text = 'ab' + TOKEN_START + 'x' * 5000
        output = truncate_event(output_event(text), max_bytes=4096)['body']['output']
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
            # Our pattern, untouched for longer than a running server leaves a
            # spool file: deleted. Foreign files in the shared temp: kept.
            stale = os.path.join(root, 'user-x.proj.src.dev.000003.jsonl')
            with open(stale, 'w') as f:
                f.write('{}\n')
            long_ago = time.time() - run_log._FLAT_SPOOL_STALE_SECONDS - 60
            os.utime(stale, (long_ago, long_ago))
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

    @pytest.mark.asyncio
    @pytest.mark.parametrize('corrupt_payload', ['{"segments":[{"id":0,', 'null', '[]'])
    async def test_corrupt_control_rebuilds_from_stored_segments(
        self, istore, spool_root, monkeypatch, corrupt_payload
    ):
        for i in range(3):
            stamp, raise_floor, _ = make_stamp()
            writer = await open_writer(istore, spool_root, stamp, raise_floor)
            writer.append(stamp(output_event(f'run-{i}')))
            await writer.end_run('ok')

        ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
        seg0_path = STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, 0)
        before_ctrl = stored_control(await istore.read_file(ctrl_path))
        before_last_seq = int(before_ctrl['lastSeq'])
        before_begins = [ch['beginSeq'] for ch in before_ctrl['chapters']]
        seg0_before = await istore.read_file(seg0_path)
        assert [s['id'] for s in before_ctrl['segments']] == [0, 1, 2]

        # A sibling pinned-version segment in the same directory must not be folded into this stream.
        pinned_path = STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, 99, version=1)
        await istore.write_file(pinned_path, 'not-part-of-dev\n')
        await istore.write_file(ctrl_path, corrupt_payload)

        warnings: list[str] = []
        monkeypatch.setattr(run_log, '_warn', warnings.append)

        stamp4, raise_floor4, _ = make_stamp()
        writer4 = await open_writer(istore, spool_root, stamp4, raise_floor4)
        writer4.append(stamp4(output_event('run-3')))
        await writer4.end_run('ok')

        assert await istore.read_file(seg0_path) == seg0_before
        assert len(warnings) == 1 and STREAM in warnings[0]
        after_ctrl = stored_control(await istore.read_file(ctrl_path))
        assert [s['id'] for s in after_ctrl['segments']] == [0, 1, 2, 3]
        assert after_ctrl['nextSegmentId'] == 4
        assert [ch['beginSeq'] for ch in after_ctrl['chapters'][:3]] == before_begins
        assert after_ctrl['chapters'][3]['beginSeq'] > before_last_seq
        assert [ch['outcome'] for ch in after_ctrl['chapters']] == ['ok', 'ok', 'ok', 'ok']

    @pytest.mark.asyncio
    async def test_corrupt_control_propagates_list_dir_failure(self, istore, spool_root, monkeypatch):
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('run-0')))
        await writer.end_run('ok')

        ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
        seg0_path = STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, 0)
        seg0_before = await istore.read_file(seg0_path)
        await istore.write_file(ctrl_path, '{"segments":[{"id":0,')

        async def failing_list_dir(self, path='', *, with_info=True):
            raise StorageError('list boom')

        monkeypatch.setattr(FileStore, 'list_dir', failing_list_dir)
        with pytest.raises(StorageError, match='list boom'):
            await open_writer(istore, spool_root)
        assert await istore.read_file(seg0_path) == seg0_before

    @pytest.mark.asyncio
    async def test_corrupt_control_recovers_chapter_from_keyframe_after_eviction(self, istore, spool_root):
        t0, t1 = time.time() - 20.0, time.time() - 10.0
        ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
        kf = {'type': 'keyframe', 'ver': 1, 'chapter': {'beginSeq': 2, 'beginTime': t0}}
        end = {
            'event': 'apaevt_log_lifecycle',
            'body': {'action': 'run-end', 'logSeq': 9, 'eventTime': t1, 'outcome': 'ok'},
        }
        await istore.write_file(
            STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, 1), f'{json.dumps(kf)}\n{json.dumps(end)}\n'
        )
        await istore.write_file(ctrl_path, '{corrupt')
        writer = await open_writer(istore, spool_root)
        await writer.end_run('ok')
        ctrl = stored_control(await istore.read_file(ctrl_path))
        assert ctrl['chapters'][0] == {
            'beginTime': t0,
            'beginSeq': 2,
            'endTime': t1,
            'outcome': 'ok',
            'traceLevel': None,
        }
        assert ctrl['horizonSeq'] == 9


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
    spooled = os.path.join('/spool', 'user-1.proj-1.chat_1.dev.000007.jsonl')
    assert spool_path('/spool', CLIENT, STREAM, 7) == extended_length_path(spooled)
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

    answer = asyncio.Event()

    async def hangs(path, data):
        """A store write that does not answer within the bound (the REAL end_run reaches it)."""
        await answer.wait()

    monkeypatch.setattr(stuck._store, 'put_bytes', hangs)
    # The store never answers, so that the stop returns at all is the bound deciding, and it ended no run
    assert await run_log.end_live_runs(bound_seconds=0.2) == 0

    # Cut off closed: not live, deregistered, its worker stopped. Nothing of it
    # lingers to take appends or a second end
    assert stuck.is_live is False and stuck._worker is None
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None

    # The store still holds the control as the open wrote it, so the stream's
    # next open closes that chapter as interrupted, as after a kill. The next
    # open is a restart's: a start removes the spool folder of the server
    # that is gone (the sealed but unuploaded tail is not salvaged: the spool
    # is ephemeral), which here is the folder's content
    for name in os.listdir(spool_root):
        os.remove(os.path.join(spool_root, name))
    # While the cut-off write has not answered, the stream stays fenced (a backend thread
    # may still land it), so the next open is refused and deferred by its caller
    assert run_log.has_inflight_storage_writes(stuck.key)
    with pytest.raises(run_log.StreamStorageFencedError):
        await open_writer(istore, spool_root)
    answer.set()
    for _ in range(200):
        if not run_log.has_inflight_storage_writes(stuck.key):
            break
        await asyncio.sleep(0.01)
    reopened = await open_writer(istore, spool_root)
    assert reopened._control['chapters'][0]['outcome'] == 'interrupted'
    await reopened.end_run('ok', '')


def _entered(monkeypatch, writer, name: str) -> asyncio.Event:
    """
    An event set when ``writer.<name>`` is next called: the stop has reached the call it waits in.

    The call itself is the writer's own. A test that then finds the stop not done has seen it waiting
    there, with no sleep to let it get that far.
    """
    entered = asyncio.Event()
    real = getattr(writer, name)

    async def seen(*args, **kwargs):
        entered.set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(writer, name, seen)
    return entered


async def _reached(entered: asyncio.Event, what: str) -> None:
    """Wait for ``entered`` under a hang guard that says what never happened."""
    try:
        await asyncio.wait_for(entered.wait(), 60)
    except asyncio.TimeoutError:
        pytest.fail(f'the stop never {what}')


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

    # The stop begins while that upload is out: it asks for the run's end, which waits behind the engine's
    asked = _entered(monkeypatch, writer, 'end_run')
    stopping = asyncio.ensure_future(run_log.end_live_runs(bound_seconds=30))
    await _reached(asked, "asked for the run's end")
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

    # The stop finds the writer opening and waits for the open, which is still held
    waiting = _entered(monkeypatch, writer, 'wait_opened')
    stopping = asyncio.ensure_future(run_log.end_live_runs(bound_seconds=30))
    await _reached(waiting, 'waited for the open')
    assert not stopping.done()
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
    waiting = _entered(monkeypatch, writer, 'wait_ended')
    stopping = asyncio.ensure_future(run_log.end_live_runs(bound_seconds=30))
    await _reached(waiting, "waited for the engine's own end")
    assert not stopping.done()
    writer.append(stamp(output_event('the final line')))
    await writer.end_run('ok', '')
    assert await stopping == 1
    assert writer._control['chapters'][-1]['outcome'] == 'ok'


@pytest.mark.asyncio
async def test_a_tail_the_store_refused_is_not_counted_and_its_spool_copy_stays(istore, tmp_path, monkeypatch):
    """A seal is counted only when the tail and the final catalog are both in the store."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setenv('RR_LOG_SPOOL_ROOT', str(tmp_path))
    warnings: list[str] = []
    monkeypatch.setattr(run_log, '_warn', warnings.append)
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor)
    await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    writer.append(stamp(output_event('before refused stop')))

    async def refused(path, data):
        raise StorageError('[Errno 13] Permission denied')

    monkeypatch.setattr(writer._store, 'put_bytes', refused)
    assert await run_log.end_live_runs(bound_seconds=30) == 0
    spool_file = writer._spool_path(0)
    assert os.path.exists(spool_file)
    assert len(warnings) == 1
    assert STREAM in warnings[0] and 'Permission denied' in warnings[0]

    # After restart when the store accepts writes again, startup recovery
    # uploads the sealed spool and closes the chapter from its trailing run-end.
    dead_folder = os.path.dirname(spool_file)
    run_log.WRITERS.clear()
    run_log._PROCESS_SPOOL_DIRS.clear()
    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: make_file_store(istore))
    assert not os.path.exists(dead_folder)
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND)
    events = (await reader.read(from_seq=0))['events']
    assert [e['body']['output'] for e in events if e.get('event') == 'output'] == ['before refused stop']
    control = json.loads(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    chapter = control['chapters'][-1]
    assert (chapter['outcome'], chapter['reason']) == ('interrupted', 'shutdown')
    assert chapter['endTime'] is not None and control['completed'] is True


@pytest.mark.asyncio
async def test_salvage_stale_run_end_leaves_newer_open_chapter_alone(istore, tmp_path, monkeypatch):
    """Salvaging an older spooled run-end must not close a newer open chapter."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    store, ctrl_path = make_file_store(istore), control_store_path(PROJECT, SOURCE, KIND)
    run2 = {'beginSeq': 10, 'beginTime': 5.0, 'endTime': None}
    ch1 = {'beginSeq': 0, 'beginTime': 1.0, 'endTime': 2.0, 'outcome': 'ok'}
    seg_meta = {'id': 0, 'seq': 0, 'state': 'spooled', 'startTime': 1.0, 'endTime': 2.0, 'chapterStart': True}
    ctrl = {'nextSegmentId': 2, 'lastSeq': 10, 'completed': False, 'segments': [seg_meta], 'chapters': [ch1, run2]}
    await store.put_bytes(ctrl_path, json.dumps(ctrl).encode('utf-8'))
    seg = tmp_path / 'seg-0.jsonl'
    body = {'action': 'run-end', 'logSeq': 2, 'eventTime': 2.0, 'outcome': 'interrupted', 'reason': 'old'}
    seg.write_text(json.dumps({'event': 'apaevt_log_lifecycle', 'body': body}) + '\n')
    assert await run_log._salvage_stream(OWNER, CLIENT, PROJECT, SOURCE, KIND, None, [(0, str(seg))], lambda _: store)
    after = json.loads(await store.read(ctrl_path))
    assert after['segments'][0]['state'] == 'uploaded' and not seg.exists()
    assert after['chapters'][1] == run2 and after['completed'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [b'{corrupt', b'null', b'{"segments":null}', b'{"segments":["bad"]}'])
async def test_salvage_preserves_spool_on_malformed_control(istore, tmp_path, monkeypatch, payload):
    monkeypatch.setattr(run_log, 'WRITERS', {})
    store, ctrl_path = make_file_store(istore), control_store_path(PROJECT, SOURCE, KIND)
    await store.put_bytes(ctrl_path, payload)
    seg = tmp_path / 'seg-0.jsonl'
    seg.write_text('{"event":"apaevt_log_lifecycle","body":{"action":"run-begin","logSeq":1,"eventTime":1.0}}\n')
    assert not await run_log._salvage_stream(
        OWNER, CLIENT, PROJECT, SOURCE, KIND, None, [(0, str(seg))], lambda _: store
    )
    assert seg.exists()


@pytest.mark.asyncio
async def test_salvage_preserves_spool_on_unreadable_segment(istore, tmp_path, monkeypatch):
    monkeypatch.setattr(run_log, 'WRITERS', {})
    store, ctrl_path = make_file_store(istore), control_store_path(PROJECT, SOURCE, KIND)
    ctrl = {'nextSegmentId': 0, 'lastSeq': 0, 'completed': False, 'segments': [], 'chapters': []}
    await store.put_bytes(ctrl_path, json.dumps(ctrl).encode('utf-8'))

    unreadable = tmp_path / 'seg-0.jsonl'
    unreadable.write_text('{"event":"output","body":{"logSeq":1,"eventTime":1.0,"output":"keep"}}\n')

    def _fail_read(_path):
        raise PermissionError('transient read denial')

    monkeypatch.setattr(run_log, '_scan_spool_segment', _fail_read)
    assert not await run_log._salvage_stream(
        OWNER, CLIENT, PROJECT, SOURCE, KIND, None, [(0, str(unreadable))], lambda _: store
    )
    assert unreadable.exists()


@pytest.mark.asyncio
async def test_salvage_removes_empty_segment_on_successful_scan(istore, tmp_path, monkeypatch):
    monkeypatch.setattr(run_log, 'WRITERS', {})
    store, ctrl_path = make_file_store(istore), control_store_path(PROJECT, SOURCE, KIND)
    ctrl = {'nextSegmentId': 0, 'lastSeq': 0, 'completed': False, 'segments': [], 'chapters': []}
    await store.put_bytes(ctrl_path, json.dumps(ctrl).encode('utf-8'))

    empty = tmp_path / 'seg-0.jsonl'
    empty.write_text('')
    assert await run_log._salvage_stream(OWNER, CLIENT, PROJECT, SOURCE, KIND, None, [(0, str(empty))], lambda _: store)
    assert not empty.exists()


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
async def test_failed_end_run_stays_readable_and_retries_after_store_recovery(istore, spool_root, monkeypatch):
    """A run that ends during a store outage stays readable from spool and uploads once the store recovers."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 0.02)
    real_write = istore.write_object

    async def refused(*args, **kwargs):
        raise StorageError('store read-only')

    monkeypatch.setattr(istore, 'write_object', refused)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('during outage')))
    assert await writer.end_run('ok', '') is False
    assert writer.is_live is False and writer.has_pending_flush is True
    assert run_log.live_writer(OWNER, PROJECT, SOURCE, KIND) is None

    # Readable from spool during the outage
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    assert len((await reader.chapters())['chapters']) == 1
    outage_events = (await reader.read(from_seq=0))['events']
    assert [e['body']['output'] for e in outage_events if e.get('event') == 'output'] == ['during outage']

    # Once the store accepts writes again, the worker flushes and deregisters the writer
    monkeypatch.setattr(istore, 'write_object', real_write)
    for _ in range(100):
        if not run_log.WRITERS:
            break
        await asyncio.sleep(0.02)
    assert run_log.WRITERS == {} and writer.has_pending_flush is False and writer._worker is None
    assert read_spool_lines(spool_root) == []
    control = stored_control(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert len(control['chapters']) == 1 and control['chapters'][0]['outcome'] == 'ok'
    assert [(s['id'], s['state']) for s in control['segments']] == [(0, 'uploaded')]


@pytest.mark.asyncio
async def test_a_worker_that_wakes_while_end_run_awaits_the_store_waits_for_the_lock_and_keeps_the_flush(
    istore, spool_root, monkeypatch
):
    """
    The worker decides whether to stop under the lock only.

    end_run marks the writer closed and then awaits its store writes while it holds the lock. A worker
    that woke then and looked without the lock saw a closed writer with no pending flush and quit, so the
    flush end_run then left pending had no worker and the run never reached the store.
    """
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 0.01)
    real_write = istore.write_object
    entered = asyncio.Event()
    release = asyncio.Event()
    state = {'first': True, 'recovered': False}

    async def blocked_then_refused(*args, **kwargs):
        if state['recovered']:
            return await real_write(*args, **kwargs)
        if state['first']:
            state['first'] = False
            entered.set()
            await release.wait()
        raise StorageError('store read-only')

    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('raced')))
    # The open wrote its catalog already; from here the first store write blocks, then the store refuses
    monkeypatch.setattr(istore, 'write_object', blocked_then_refused)

    ending = asyncio.create_task(writer.end_run('ok', ''))
    await asyncio.wait_for(entered.wait(), timeout=5.0)
    # end_run holds the lock and has closed the writer; the worker wakes many times meanwhile
    assert writer.is_live is False and writer.has_pending_flush is False
    await asyncio.sleep(0.1)
    worker = writer._worker
    assert worker is not None and not worker.done(), 'the worker quit while end_run held the lock'

    release.set()
    assert await asyncio.wait_for(ending, timeout=5.0) is False
    assert writer.has_pending_flush is True and writer._worker is worker and not worker.done()

    # The store recovers: the worker that waited out end_run flushes the run and deregisters the writer
    state['recovered'] = True
    await asyncio.wait_for(worker, timeout=5.0)
    assert run_log.WRITERS == {} and writer.has_pending_flush is False and writer._worker is None
    control = stored_control(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert len(control['chapters']) == 1 and control['chapters'][0]['outcome'] == 'ok'
    assert [(s['id'], s['state']) for s in control['segments']] == [(0, 'uploaded')]


@pytest.mark.asyncio
async def test_reopen_while_previous_run_pending_flush_preserves_segment_and_seqs(istore, spool_root, monkeypatch):
    """Opening a second run before a pending-flush predecessor drains adopts its catalog and avoids logSeq reuse."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp1, raise_floor1, _ = make_stamp()
    first = await open_writer(istore, spool_root, stamp1, raise_floor1)
    first.append(stamp1(output_event('run-one')))
    real_write = istore.write_object

    async def refused(*args, **kwargs):
        raise StorageError('store read-only')

    monkeypatch.setattr(istore, 'write_object', refused)
    assert await first.end_run('ok', '') is False
    assert first.has_pending_flush is True

    # Store recovers, second run opens before first's 60 s worker wakes
    monkeypatch.setattr(istore, 'write_object', real_write)
    stamp2, raise_floor2, _ = make_stamp()
    second = await open_writer(istore, spool_root, stamp2, raise_floor2)
    assert first.has_pending_flush is False and first._worker is None
    second.append(stamp2(output_event('run-two')))
    assert await second.end_run('ok', '') is True

    assert run_log.WRITERS == {} and read_spool_lines(spool_root) == []
    control = stored_control(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert [c['outcome'] for c in control['chapters']] == ['ok', 'ok']
    assert [(s['id'], s['state']) for s in control['segments']] == [(0, 'uploaded'), (1, 'uploaded')]
    lines = await read_stream_lines(istore, spool_root)
    seqs = [line['body']['logSeq'] for line in lines if 'logSeq' in line.get('body', {})]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))


@pytest.mark.asyncio
async def test_pending_flush_worker_crash_and_dead_worker_do_not_pin_writer(istore, spool_root, monkeypatch):
    """A worker crash drops a pending-flush writer, and an already-done worker cannot enter pending flush."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 0.01)

    async def refused(*args, **kwargs):
        raise StorageError('store read-only')

    monkeypatch.setattr(istore, 'write_object', refused)
    writer = await open_writer(istore, spool_root)
    assert await writer.end_run('ok', '') is False
    assert writer.has_pending_flush is True and writer._worker is not None

    async def boom():
        raise RuntimeError('unexpected')

    monkeypatch.setattr(writer, '_flush_pending', boom)
    await asyncio.wait_for(writer._worker, timeout=1.0)
    assert run_log.WRITERS == {} and writer.has_pending_flush is False and writer._worker is None

    second = await open_writer(istore, spool_root)
    worker = second._worker
    worker.cancel()
    try:
        await worker
    except asyncio.CancelledError:
        pass
    assert second._worker is worker and worker.done()
    assert await second.end_run('ok', '') is False
    assert run_log.WRITERS == {} and second.has_pending_flush is False


@pytest.mark.asyncio
async def test_pending_flush_releases_write_refs_and_expires_after_history_ttl(istore, spool_root, monkeypatch):
    """Pending-flush writers detach engine callbacks/keyframe state and exit once the log history age (CONST_LOG_HISTORY_SECONDS) elapses."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 0.01)

    async def refused(*args, **kwargs):
        raise StorageError('store read-only')

    debug_calls = []
    stamp, raise_floor, _ = make_stamp()
    monkeypatch.setattr(istore, 'write_object', refused)
    writer = RunLogWriter(
        make_file_store(istore),
        OWNER,
        PROJECT,
        SOURCE,
        KIND,
        stamp,
        raise_floor,
        spool_root=spool_root,
        debug=debug_calls.append,
    )
    await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    writer.append(stamp(output_event('hi')))
    assert await writer.end_run('ok', '') is False
    assert writer._stamp is None and writer._raise_seq_floor is None
    assert writer._kf_prev_status is None and writer._kf_chapter is None
    assert not (writer._kf_open or writer._kf_docs or writer._kf_closed or writer._kf_console or writer._kf_by_pipe)
    before = len(debug_calls)
    writer._debug('after-close')
    assert len(debug_calls) == before

    writer._pending_since -= run_log.CONST_LOG_HISTORY_SECONDS + 1
    await asyncio.wait_for(writer._worker, timeout=1.0)
    assert run_log.WRITERS == {} and writer.has_pending_flush is False and writer._worker is None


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
    """A deadline shared by the stop's seals: a later seal spends what is left of it, never a fresh bound.

    What each seal may spend is read from the waits it asks for, not from a clock. The store write hangs
    for ever, so a seal's own wait can only run out: once the write is reached that wait is cut to nothing,
    which changes no outcome and waits no seconds.
    """
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stuck = await open_writer(istore, spool_root)
    reached = asyncio.Event()
    answer = asyncio.Event()

    async def hangs(path, data):
        reached.set()
        await answer.wait()

    waits, sealing = [], [False]
    real_wait = asyncio.wait

    async def recorded_wait(tasks, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        """Record a bounded wait; the seal's own, over a write that hangs, ends as run out once the write is reached."""
        if timeout is None:
            return await real_wait(tasks, return_when=return_when)
        waits.append(timeout)
        if sealing[0]:
            sealing[0] = False
            await reached.wait()
            timeout = 0
        return await real_wait(tasks, timeout=timeout, return_when=return_when)

    async def seal(deadline):
        """One seal of the stop; answers what it stored and the waits it asked for."""
        del waits[:]
        reached.clear()
        sealing[0] = True
        return await run_log.end_live_runs(deadline=deadline), list(waits)

    monkeypatch.setattr(stuck._store, 'put_bytes', hangs)
    monkeypatch.setattr(asyncio, 'wait', recorded_wait)
    floor = run_log._STOP_SEAL_FLOOR_SECONDS
    grace = min(run_log._STOP_CANCEL_GRACE_SECONDS, floor / 10)
    # Less than the floor is left of the deadline: the seal gets the floor, and its cancel grace out of it
    deadline = asyncio.get_running_loop().time() + 0.3
    assert await seal(deadline) == (0, [floor - grace, grace])

    # The cut-off write keeps the stream fenced until it answers; let it answer
    # so the next run of the stream can open
    answer.set()
    for _ in range(200):
        if not run_log.has_inflight_storage_writes(stuck.key):
            break
        await asyncio.sleep(0.01)
    answer.clear()

    # A run started between the seals, stuck too: the second seal of the same
    # stop spends the floor again, never a fresh bound
    late = await open_writer(istore, spool_root)
    monkeypatch.setattr(late._store, 'put_bytes', hangs)
    assert floor < run_log.CONST_LOG_STOP_SEAL_SECONDS
    assert await seal(deadline) == (0, [floor - grace, grace])
    answer.set()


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
    engine's own end, and the seal and upload of the run's tail have the
    rest (less the cancel grace). The half is read from the wait the stop
    asks for, which runs out here at once: the engine never ends the run,
    so no seconds need to pass. The bound is a hang guard, so the seal's
    own work is never short of time (at 1 s a busy machine missed it).
    """
    bound = 600.0
    monkeypatch.setattr(run_log, 'WRITERS', {})
    writer = await open_writer(istore, spool_root)
    writer.mark_ending()
    waited = []
    real_wait_for = asyncio.wait_for

    async def recorded_wait_for(awaitable, timeout):
        """The stop's wait for the engine's own end runs out at once; every other wait is the real one."""
        if timeout != bound / 2:
            return await real_wait_for(awaitable, timeout)
        waited.append(timeout)
        awaitable.cancel()
        raise asyncio.TimeoutError

    monkeypatch.setattr(asyncio, 'wait_for', recorded_wait_for)
    assert await run_log.end_live_runs(bound_seconds=bound) == 1
    assert waited == [bound / 2]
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
    cutoff_shift = CONST_LOG_HISTORY_SECONDS + 1000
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
@pytest.mark.parametrize('run_kind', ['dev', 'deploy'])
async def test_every_runs_log_is_kept_30_days(istore, spool_root, monkeypatch, run_kind):
    """A sent run's stream and a publication's keep their segments 30 days, and evict them after."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor, kind=run_kind)
    for _ in range(6):
        writer.append(stamp(output_event('h' * 64)))
    await writer._drain_uploads()
    sealed = [seg['id'] for seg in writer._control['segments'] if seg.get('endTime')]
    assert sealed

    def _age(days: float) -> None:
        """Move every sealed segment ``days`` further into the past."""
        for seg in writer._control['segments']:
            if seg['id'] in sealed:
                seg['startTime'] -= days * 24 * 60 * 60
                seg['endTime'] -= days * 24 * 60 * 60

    # 29 days old: kept, whatever the run kind
    _age(29)
    writer._apply_retention()
    assert all(seg_id in [seg['id'] for seg in writer._control['segments']] for seg_id in sealed)

    # 31 days old: evicted
    _age(2)
    writer._apply_retention()
    assert not any(seg_id in [seg['id'] for seg in writer._control['segments']] for seg_id in sealed)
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
            cutoff_shift = CONST_LOG_HISTORY_SECONDS + 1000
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


# =============================================================================
# ONE WRITER PER STREAM: the next open waits on the stream lock
# =============================================================================


def narration_event(text: str):
    """An event the writer keeps no keyframe state for, so a segment's size is its events' (unstamped)."""
    return {'type': 'event', 'event': 'apaevt_sse', 'body': {'pipeId': 7, 'data': text}}


def stored_control(raw) -> dict:
    """The catalog a store read returned, parsed."""
    return json.loads(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else raw)


async def stored_segment_text(istore, seg_id: int) -> str:
    """One stored segment object's text."""
    raw = await istore.read_file(STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, seg_id))
    return raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else str(raw)


@pytest.mark.asyncio
async def test_a_run_opened_while_the_one_before_it_is_sealing_loses_nothing_of_either(istore, spool_root, monkeypatch):
    """The second run of a stream opens while the first one's last segment is still uploading.

    The first run's catalog is not stored yet, so a writer that opened now
    would read the catalog from before the seal, write into the first run's
    segment and store a catalog without it. The open waits on the stream's
    lock, which the first writer holds until its final catalog is stored:
    both chapters end as they ended, each run has its own segment, and the
    store holds both.
    """
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    first = await open_writer(istore, spool_root, stamp, raise_floor)
    first.append(stamp(output_event('run-one')))

    # The first run's segment upload is held in flight
    real_put = first._store.put_bytes
    uploading = asyncio.Event()
    release = asyncio.Event()

    async def held_put(path, data):
        """The segment's upload waits for the test; the catalog's goes through."""
        if path.endswith('.jsonl'):
            uploading.set()
            await release.wait()
        return await real_put(path, data)

    monkeypatch.setattr(first._store, 'put_bytes', held_put)
    ending = asyncio.ensure_future(first.end_run('ok'))
    await asyncio.wait_for(uploading.wait(), 10)
    assert first.is_live is False

    # The second run opens meanwhile, on its own engine's numbering
    stamp2, raise_floor2, _ = make_stamp()
    opening = asyncio.ensure_future(open_writer(istore, spool_root, stamp2, raise_floor2))
    for _ in range(20):
        await asyncio.sleep(0.01)
    release.set()
    assert await asyncio.wait_for(ending, 10) is True
    second = await asyncio.wait_for(opening, 10)
    second.append(stamp2(output_event('run-two')))
    assert await second.end_run('ok') is True

    control = stored_control(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert [chapter['outcome'] for chapter in control['chapters']] == ['ok', 'ok']
    assert [(seg['id'], seg['state']) for seg in control['segments']] == [(0, 'uploaded'), (1, 'uploaded')]
    one, two = await stored_segment_text(istore, 0), await stored_segment_text(istore, 1)
    assert 'run-one' in one and 'run-two' not in one
    assert 'run-two' in two and 'run-one' not in two


@pytest.mark.asyncio
async def test_every_writer_of_one_stream_holds_one_lock_and_another_streams_writer_another(istore, spool_root):
    """The lock that orders a writer's close before the next one's open is the stream's, not the writer's."""

    def writer(owner=OWNER, kind=KIND) -> RunLogWriter:
        """A writer of the stream named by ``owner`` and ``kind``, not opened."""
        stamp, raise_floor, _ = make_stamp()
        return RunLogWriter(
            make_file_store(istore), owner, PROJECT, SOURCE, kind, stamp, raise_floor, spool_root=spool_root
        )

    # Two writers of one stream: one lock, the one a reader's delete takes too
    first, second = writer(), writer()
    assert first._lock is second._lock
    assert run_log.stream_lock(first.key) is first._lock

    # Another run kind, and another owner's stream of the same name: locks of their own
    assert writer(kind='deploy')._lock is not first._lock
    assert writer(owner='=user/user-2')._lock is not first._lock


def test_a_writer_made_outside_any_loop_holds_the_lock_a_delete_on_its_loop_takes(istore, spool_root):
    """The stream's lock is the one of the loop the writer runs on, whatever was running where it was made."""
    stamp, raise_floor, _ = make_stamp()
    # Made with no event loop running
    writer = RunLogWriter(
        make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor, spool_root=spool_root
    )

    async def on_its_loop() -> bool:
        """Whether the writer's lock is the one a reader's delete of the stream takes on this loop."""
        return writer._lock is run_log.stream_lock(writer.key)

    assert asyncio.run(on_its_loop()) is True


@pytest.mark.asyncio
async def test_a_segment_evicted_while_its_upload_is_in_flight_leaves_no_object_in_the_store(
    istore, spool_root, monkeypatch
):
    """Retention evicts a segment whose upload is awaited: the object that lands after it is deleted, as no catalog lists it."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('evicted in flight')))
    writer._seal_active()
    seg_id = writer._upload_queue[0]
    real_put = writer._store.put_bytes

    async def put_while_retention_runs(path, data):
        """The segment's upload: retention evicts the segment (still spooled) before the store answers."""
        if path == writer._segment_path(seg_id):
            entry = next(seg for seg in writer._control['segments'] if seg['id'] == seg_id)
            entry['endTime'] -= CONST_LOG_HISTORY_SECONDS + 1000
            writer._apply_retention()
        return await real_put(path, data)

    monkeypatch.setattr(writer._store, 'put_bytes', put_while_retention_runs)
    assert await writer._drain_uploads() is True

    # No catalog lists it, and the store holds nothing of it
    assert seg_id not in [seg['id'] for seg in writer._control['segments']]
    with pytest.raises(StorageNotFoundError):
        await istore.read_file(STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, seg_id))
    await writer.end_run('ok')


# =============================================================================
# RETENTION BY BYTES AND AGE
# =============================================================================


@pytest.mark.asyncio
async def test_two_hundred_small_runs_keep_every_one_of_their_segments(istore, spool_root, monkeypatch):
    """Every run end seals a segment: a stream of many small runs is far under the byte budget and keeps them all."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = None
    for index in range(200):
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event(f'run-{index}')))
        assert await writer.end_run('ok') is True

    assert [seg['id'] for seg in writer._control['segments']] == list(range(200))
    assert int(writer._control['horizonSeq']) == 0
    assert 'run-0' in await stored_segment_text(istore, 0)


def _store_deletes(monkeypatch, writer) -> list:
    """
    One future per store delete the writer's retention starts, done when that delete has ended.

    Retention deletes an evicted segment's store object in a task of its own and waits for none of them.
    A test awaits these futures where it would otherwise sleep and hope the deletes had run.
    """
    ended: list = []
    real = writer._delete_store_segment

    def tracked(seg_id):
        done = asyncio.get_running_loop().create_future()
        ended.append(done)

        async def delete():
            try:
                return await real(seg_id)
            finally:
                done.set_result(None)

        return delete()

    monkeypatch.setattr(writer, '_delete_store_segment', tracked)
    return ended


@pytest.mark.asyncio
async def test_a_stream_over_its_byte_budget_evicts_its_oldest_segments_first(istore, spool_root, monkeypatch):
    """The budget is the stored size of the sealed segments: the oldest go until the rest fit, the newest stay."""
    budget = 8192
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1024)
    monkeypatch.setattr(run_log, 'CONST_LOG_RETAINED_BYTES', budget, raising=False)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    deletes = _store_deletes(monkeypatch, writer)
    listed = {}
    for _ in range(200):
        writer.append(stamp(narration_event('b' * 64)))
        await writer._drain_uploads()
        listed.update((seg['id'], seg.get('bytes')) for seg in writer._control['segments'])
    assert deletes, 'nothing was evicted'
    await asyncio.gather(*deletes)
    sealed = int(writer._control['nextSegmentId'])
    assert sealed > 16

    # The retained ones are the newest, a contiguous run of ids up to the last sealed one
    retained = [seg['id'] for seg in writer._control['segments']]
    assert retained and retained == list(range(sealed - len(retained), sealed))
    assert retained[0] > 0

    # What the store holds for them fits the budget, and with the last evicted one it would not. Its own size
    # counts: an event's time has more or fewer digits, so one segment holds five events and the next six.
    sizes = {seg_id: len((await stored_segment_text(istore, seg_id)).encode('utf-8')) for seg_id in retained}
    assert sum(sizes.values()) <= budget
    assert sum(sizes.values()) + listed[retained[0] - 1] > budget
    assert [seg.get('bytes') for seg in writer._control['segments']] == [sizes[seg_id] for seg_id in retained]

    # The evicted ones are gone from the store
    files = [path.rsplit('/', 1)[-1] for path in await istore.list_files(f'{STORE_PREFIX}.logs/{PROJECT}')]
    assert segment_store_path(PROJECT, SOURCE, KIND, 0).rsplit('/', 1)[-1] not in files
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_a_segment_listed_without_its_size_is_measured_at_the_next_open(istore, spool_root, monkeypatch):
    """A catalog entry written before sizes were recorded gets its stored object's size, never a guess."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    for index in range(3):
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('s' * (100 * (index + 1)))))
        assert await writer.end_run('ok') is True

    # The catalog as an earlier server wrote it: no entry carries a size
    control_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    control = stored_control(await istore.read_file(control_path))
    for seg in control['segments']:
        seg.pop('bytes', None)
    await istore.write_file(control_path, json.dumps(control))

    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    measured = {seg['id']: seg.get('bytes') for seg in writer._control['segments']}
    for seg_id in range(3):
        assert measured[seg_id] == len((await stored_segment_text(istore, seg_id)).encode('utf-8'))
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_one_run_over_the_byte_budget_keeps_its_newest_segments_and_stays_readable(
    istore, spool_root, monkeypatch
):
    """A run larger than the budget loses its oldest segments only: its chapter, its newest events and each kept segment's keyframe stay."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1024)
    monkeypatch.setattr(run_log, 'CONST_LOG_RETAINED_BYTES', 8192, raising=False)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    deletes = _store_deletes(monkeypatch, writer)
    begin_seq = writer.chapter_begin_seq
    for index in range(200):
        writer.append(stamp(narration_event(f'line-{index:03d} ' + 'k' * 64)))
        await writer._drain_uploads()
    assert await writer.end_run('ok') is True
    assert deletes, 'nothing was evicted'
    await asyncio.gather(*deletes)

    # The run's chapter is still listed, though its first segments are gone
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    listing = await reader.chapters()
    assert [chapter['beginSeq'] for chapter in listing['chapters']] == [begin_seq]
    first_kept = listing['segments'][0]
    assert first_kept['id'] > 0 and first_kept['chapterStart'] is False

    # The first kept segment opens with a keyframe that names the run it belongs to
    keyframe = json.loads((await stored_segment_text(istore, first_kept['id'])).splitlines()[0])
    assert keyframe['type'] == 'keyframe' and keyframe['chapter']['beginSeq'] == begin_seq

    # A read from the run's begin says where the kept events start, and returns them through the run's end
    page = await reader.read(from_seq=begin_seq)
    assert page['truncatedAtSeq'] == first_kept['seq'] == listing['horizonSeq']
    assert page['events'][0]['body']['logSeq'] == first_kept['seq']
    assert 'line-199' in json.dumps(page['events'])
    assert page['events'][-1]['body']['action'] == 'run-end'


# =============================================================================
# A SERVER'S SPOOL IS ITS OWN
# =============================================================================


def dead_pid() -> int:
    """The pid of a process that has ended."""
    import subprocess
    import sys

    process = subprocess.Popen([sys.executable, '-c', 'pass'])
    process.wait()
    return process.pid


def test_a_starting_server_sweeps_only_the_spool_of_a_server_that_is_gone(tmp_path):
    """Another server on the machine keeps what it spooled: only a folder whose server process is gone is removed."""
    root = str(tmp_path)
    segment = f'{SCOPE_ID}.{STREAM}.000003.jsonl'

    # A server that is gone, one that runs (another live process: this one's parent), and a file another server's
    # flat spool may hold open
    gone = os.path.join(root, f'rocketride-log-spool-{dead_pid()}-abcd1234')
    running = os.path.join(root, f'rocketride-log-spool-{os.getppid()}-abcd1234')
    for folder in (gone, running):
        os.makedirs(folder)
        with open(os.path.join(folder, segment), 'w', encoding='utf-8') as f:
            f.write('{}\n')
    flat = os.path.join(root, segment)
    with open(flat, 'w', encoding='utf-8') as f:
        f.write('{}\n')

    sweep_spool_root(root)
    assert os.path.exists(os.path.join(running, segment)), 'a running server lost its spooled segment'
    assert os.path.exists(flat), 'a flat spool file written a moment ago may belong to a running server'
    assert not os.path.exists(gone)


@pytest.mark.asyncio
async def test_a_server_spools_under_a_folder_of_its_own_that_its_reader_reads(istore, tmp_path, monkeypatch):
    """Writer and reader of one process resolve one folder under the spool root, named with the process's pid."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setenv('RR_LOG_SPOOL_ROOT', str(tmp_path))
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor)
    await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    writer.append(stamp(output_event('spooled')))

    # The active segment is in this server's folder, not beside other servers' files in the root
    folder = os.path.dirname(writer._spool_path(0))
    assert os.path.dirname(folder) == extended_length_path(str(tmp_path))
    assert os.path.basename(folder).startswith(f'rocketride-log-spool-{os.getpid()}-')
    assert os.listdir(folder) == [f'{SCOPE_ID}.{STREAM}.000000.jsonl']

    # A sweep by a server starting now leaves it, and the reader of this process reads it
    sweep_spool_root(str(tmp_path))
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND)
    assert reader._spool_path(0) == writer._spool_path(0)
    assert 'spooled' in json.dumps((await reader.read())['events'])
    await writer.end_run('ok')


def test_a_restarted_server_that_got_its_predecessors_pid_sweeps_the_predecessors_spool(tmp_path, monkeypatch):
    """A restarted container usually gets the same pid and keeps its temp dir: the folder of the process before it goes, its own stays."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    root = str(tmp_path)
    segment = f'{SCOPE_ID}.{STREAM}.000003.jsonl'

    # The incarnation before this one spooled under this same pid; this process has a folder of its own
    predecessor = os.path.join(root, f'rocketride-log-spool-{os.getpid()}-before01')
    own = run_log.process_spool_dir(root)
    for folder in (predecessor, own):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, segment), 'w', encoding='utf-8') as f:
            f.write('{}\n')

    sweep_spool_root(root)
    assert not os.path.exists(predecessor), "a dead predecessor's spool with this process's pid was kept"
    assert os.path.exists(os.path.join(own, segment)), 'this process lost its own spooled segment'


@pytest.mark.asyncio
async def test_recover_spool_root_salvages_sealed_and_active_segments_and_drops_partial_line(
    istore, tmp_path, monkeypatch
):
    """After a hard kill, startup recovery uploads sealed + active segments (minus truncated tail) and lifts lastSeq."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 300)
    monkeypatch.setenv('RR_LOG_SPOOL_ROOT', str(tmp_path))

    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor)
    await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    # Pause worker so neither sealed segments nor updated control reach the store before the simulated kill -9
    writer._worker.cancel()
    try:
        await writer._worker
    except asyncio.CancelledError:
        pass
    for i in range(5):
        writer.append(stamp(output_event(f'ev-{i}-' + 'x' * 60)))
    # Keep the last event in an unsealed active segment alongside the sealed segment(s)
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 100_000)
    writer.append(stamp(output_event('ev-5-active')))
    last_written_seq = writer.last_seq
    active_path = writer._active_path
    assert len(writer._control['segments']) >= 1
    assert active_path is not None
    # Simulate mid-line truncation from kill -9 on the active segment and drop in-memory process state
    writer._active_file.write('{"event":"output","body":{"logSeq":999999')
    writer._active_file.flush()
    writer._close_spool_handle()
    dead_folder = os.path.dirname(writer._spool_path(0))
    run_log.WRITERS.clear()
    run_log._PROCESS_SPOOL_DIRS.clear()

    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: make_file_store(istore))
    assert not os.path.exists(dead_folder)

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND)
    events = (await reader.read(from_seq=0))['events']
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert len(outputs) == 6
    assert 999999 not in [e['body']['logSeq'] for e in events]

    # Next run resumes strictly above the recovered lastSeq (no seq reuse)
    stamp2, raise_floor2, state2 = make_stamp()
    writer2 = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp2, raise_floor2)
    await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    assert state2['floor_calls'] and state2['floor_calls'][0] == last_written_seq + 1
    await writer2.end_run('ok')


@pytest.mark.asyncio
async def test_recover_spool_root_skips_another_stores_dead_folder(istore, tmp_path, monkeypatch):
    """A dead folder tagged for a different store on a shared temp dir is kept until stale and not uploaded."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    other_tag = '0' * 12 if run_log._store_tag() != '0' * 12 else 'f' * 12
    foreign = os.path.join(str(tmp_path), f'rocketride-log-spool-{dead_pid()}-s{other_tag}-abcd1234')
    os.makedirs(foreign)
    seg_file = os.path.join(foreign, f'{SCOPE_ID}.{STREAM}.000000.jsonl')
    with open(seg_file, 'w', encoding='utf-8') as f:
        f.write('{"event":"output","body":{"logSeq":2,"eventTime":1.0,"output":"other"}}\n')

    called = []
    await run_log.recover_spool_root(
        str(tmp_path), store_factory=lambda cid: called.append(cid) or make_file_store(istore)
    )
    assert os.path.exists(seg_file)
    assert called == []


def test_scan_spool_segment_decodes_delta_event_time_from_keyframe(tmp_path):
    """A sole delta-encoded status update inherits eventTime from the segment keyframe instead of 0.0."""
    seg = tmp_path / 'seg.jsonl'
    keyframe = {'type': 'keyframe', 'status': {'eventTime': 1700000123.5, 'state': 'running'}}
    delta = {'event': 'apaevt_status_update', 'body': {run_log.DELTA_KEY: {'logSeq': 7, 'state': 'busy'}}}
    seg.write_text(json.dumps(keyframe) + '\n' + json.dumps(delta) + '\n', encoding='utf-8')

    scanned = run_log._scan_spool_segment(str(seg))
    assert scanned is not None
    _data, first_seq, last_seq, start_time, end_time, _has_chapter = scanned
    assert (first_seq, last_seq) == (7, 7)
    assert (start_time, end_time) == (1700000123.5, 1700000123.5)


@pytest.mark.asyncio
async def test_recover_spool_root_uses_newest_entry_mtime_for_staleness(tmp_path, monkeypatch):
    """An old dead folder containing a recently modified file is not treated as stale."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stale = time.time() - run_log._FLAT_SPOOL_STALE_SECONDS - 3600

    other_tag = '0' * 12 if run_log._store_tag() != '0' * 12 else 'f' * 12
    foreign = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{other_tag}-abcd1234'
    nested = foreign / 'sub'
    nested.mkdir(parents=True)
    fresh_foreign = nested / 'seg.jsonl'
    fresh_foreign.write_text('{}\n', encoding='utf-8')
    os.utime(nested, (stale, stale))
    os.utime(foreign, (stale, stale))

    own_tag = run_log._store_tag()
    own = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{own_tag}-ef567890'
    own.mkdir()
    fresh_own = own / f'{SCOPE_ID}.{STREAM}.000000.jsonl'
    fresh_own.write_text('{"event":"output","body":{"logSeq":1,"eventTime":1.0,"output":"x"}}\n', encoding='utf-8')
    os.utime(own, (stale, stale))

    class _FailingStore:
        async def read(self, _path):
            raise RuntimeError('transient')

    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: _FailingStore())
    assert fresh_foreign.exists()
    assert fresh_own.exists()


class _Stub:
    """A stand-in for the module's long-lived services at a stop: each step it is asked to take does nothing."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        pass

    def read_outbound_setting(self) -> None:
        pass

    def stop_listener_restarts(self) -> None:
        pass

    def stop_starts(self) -> list:
        return []

    async def listen(self, *args, **kwargs) -> None:
        pass

    async def shutdown(self, *args, **kwargs) -> None:
        pass


def _task_module_stop(tmp_path, monkeypatch, on_stopping=lambda callback: None):
    """The task module initialized on a stand-in server, its spool root ``tmp_path``; returns the server's stop hook."""
    import types

    import ai.account.app_build as app_build
    import ai.modules.task as task_module

    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setenv('RR_LOG_SPOOL_ROOT', str(tmp_path))
    for name in ('TaskServer', 'TaskScheduler'):
        monkeypatch.setattr(task_module, name, _Stub)
    monkeypatch.setattr(task_module, 'start_task_home_sweep', lambda: None)
    monkeypatch.setattr(app_build, 'init_worker', lambda server: _Stub())
    server = types.SimpleNamespace(
        app=types.SimpleNamespace(state=types.SimpleNamespace()),
        add_socket=lambda *args, **kwargs: None,
        add_route=lambda *args, **kwargs: None,
        on_stopping=on_stopping,
    )
    task_module.initModule(server, {})
    return server._user_shutdown


@pytest.mark.asyncio
async def test_the_task_module_stops_the_starts_when_the_servers_stop_begins(tmp_path, monkeypatch):
    """The hook waits for the open calls first, so the starts they wait for are stopped before it (#4532).

    The hook stops them too: a server that never began to serve runs the hook alone.
    """
    calls, begun, registered = [], [object()], []
    monkeypatch.setattr(_Stub, 'stop_starts', lambda self: calls.append('stop_starts') or begun)
    stop = _task_module_stop(tmp_path, monkeypatch, on_stopping=registered.append)
    (stopping,) = registered
    assert stopping() is begun and calls == ['stop_starts']
    await stop()
    assert calls == ['stop_starts'] * 2


@pytest.mark.asyncio
async def test_a_clean_stop_removes_the_servers_spool_folder_when_nothing_in_it_is_unsent(tmp_path, monkeypatch):
    """Every run's tail went to the store: the folder this process spooled in is not left behind for the next start."""
    stop = _task_module_stop(tmp_path, monkeypatch)
    own = run_log.process_spool_dir(str(tmp_path))
    await stop()
    assert not os.path.exists(own), 'a clean stop left its empty spool folder behind'


@pytest.mark.asyncio
async def test_a_clean_stop_keeps_the_servers_spool_folder_when_a_segment_in_it_is_unsent(tmp_path, monkeypatch):
    """A tail the store refused stays where it is: the next start's sweep, not the stop, decides about it."""
    stop = _task_module_stop(tmp_path, monkeypatch)
    own = run_log.process_spool_dir(str(tmp_path))
    unsent = os.path.join(own, f'{SCOPE_ID}.{STREAM}.000007.jsonl')
    with open(unsent, 'w', encoding='utf-8') as f:
        f.write('{}\n')
    await stop()
    assert os.path.exists(unsent)


@pytest.mark.asyncio
async def test_shutdown_hook_warns_when_end_live_runs_raises(tmp_path, monkeypatch):
    """The lifespan shutdown hook logs a warning instead of swallowing end_live_runs errors."""
    import rocketlib

    warnings: list[str] = []
    monkeypatch.setattr(rocketlib, 'warning', warnings.append)

    async def boom(**_kwargs):
        raise RuntimeError('store vanished')

    monkeypatch.setattr(run_log, 'end_live_runs', boom)
    stop = _task_module_stop(tmp_path, monkeypatch)
    await stop()
    assert any('store vanished' in msg for msg in warnings)


@pytest.mark.asyncio
async def test_a_delete_before_a_time_moves_the_horizon_to_the_first_seq_still_held(istore, spool_root, monkeypatch):
    """A read that starts inside the dropped range is told where the kept events begin, as after retention."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    for index in range(3):
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for line in range(3):
            writer.append(stamp(output_event(f'run-{index}-{line}')))
        assert await writer.end_run('ok') is True

    # The first two runs' segments ended long ago, the third's just now
    control_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    control = stored_control(await istore.read_file(control_path))
    assert [seg['id'] for seg in control['segments']] == [0, 1, 2]
    control['segments'][0]['endTime'], control['segments'][1]['endTime'] = 100.0, 200.0
    await istore.write_file(control_path, json.dumps(control))
    dropped_last, kept_first = control['segments'][1], control['segments'][2]

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    assert (await reader.delete(before_time=250.0))['deletedSegments'] == 2

    # From inside the last dropped segment: answered from the first kept seq, and told so
    page = await reader.read(from_seq=int(dropped_last['seq']) + 1)
    assert page.get('truncatedAtSeq') == int(kept_first['seq'])
    assert (await reader.chapters())['horizonSeq'] == int(kept_first['seq'])


@pytest.mark.asyncio
async def test_delete_before_time_dropping_all_segments_advances_horizon_past_dropped(istore, spool_root, monkeypatch):
    """Dropping every sealed segment via before_time advances horizonSeq past the dropped events (R14-C03-08-b1)."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    for index in range(2):
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for line in range(3):
            writer.append(stamp(output_event(f'run-{index}-{line}')))
        assert await writer.end_run('ok') is True

    control_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    control = stored_control(await istore.read_file(control_path))
    last_seq = int(control['lastSeq'])
    dropped_last_start = int(control['segments'][-1]['seq'])
    assert last_seq > dropped_last_start

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    assert (await reader.delete(before_time=time.time() + 60.0))['deletedSegments'] == 2

    # Reading any seq inside the last dropped segment (including its final event) reports truncation.
    listing = await reader.chapters()
    assert listing['horizonSeq'] == last_seq + 1
    page = await reader.read(from_seq=last_seq)
    assert page['events'] == []
    assert page.get('truncatedAtSeq') == last_seq + 1

    # With a live writer holding an active segment, dropping all prior sealed segments sets horizonSeq to active start.
    live_writer = await open_writer(istore, spool_root, stamp, raise_floor)
    live_writer.append(stamp(output_event('in-active-seg')))
    active_start = int(live_writer._active_start_seq)
    # Seal one segment then append to a fresh active segment.
    live_writer._seal_active()
    await live_writer._drain_uploads()
    live_writer.append(stamp(output_event('after-seal-active')))
    new_active_start = int(live_writer._active_start_seq)
    assert new_active_start > active_start

    assert (await reader.delete(before_time=time.time() + 60.0))['deletedSegments'] == 1
    assert (await reader.chapters())['horizonSeq'] == new_active_start
    dropped_page = await reader.read(from_seq=active_start + 1)
    assert dropped_page.get('truncatedAtSeq') == new_active_start
    active_page = await reader.read(from_seq=new_active_start)
    assert active_page.get('truncatedAtSeq') is None

    # Live writer immediately after _seal_active() with no open active file advances to lastSeq + 1.
    live_writer._seal_active()
    await live_writer._drain_uploads()
    assert live_writer._active_file is None
    sealed_last = int(live_writer._control['lastSeq'])
    assert (await reader.delete(before_time=time.time() + 60.0))['deletedSegments'] == 1
    assert (await reader.chapters())['horizonSeq'] == sealed_last + 1

    # Age eviction via _apply_retention() dropping all sealed segments also advances horizonSeq.
    live_writer.append(stamp(output_event('pre-age-evict')))
    live_writer._seal_active()
    await live_writer._drain_uploads()
    live_writer.append(stamp(output_event('in-active-during-age-evict')))
    active_during_evict = int(live_writer._active_start_seq)
    cutoff_shift = CONST_LOG_HISTORY_SECONDS + 1000
    for seg in live_writer._control['segments']:
        seg['startTime'] -= cutoff_shift
        seg['endTime'] -= cutoff_shift
    live_writer._apply_retention()
    assert live_writer._control['segments'] == []
    assert live_writer._control['horizonSeq'] == active_during_evict

    # Age eviction with no active segment advances to lastSeq + 1.
    live_writer._seal_active()
    await live_writer._drain_uploads()
    age_last = int(live_writer._control['lastSeq'])
    for seg in live_writer._control['segments']:
        seg['startTime'] -= cutoff_shift
        seg['endTime'] -= cutoff_shift
    live_writer._apply_retention()
    assert live_writer._control['segments'] == []
    assert live_writer._control['horizonSeq'] == age_last + 1
    assert await live_writer.end_run('ok') is True


@pytest.mark.asyncio
async def test_delete_before_future_time_keeps_live_open_chapter(istore, spool_root, monkeypatch):
    """delete(before_time=future) during a live run drops older sealed segments without dropping the open chapter (R14-C03-08-b3)."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    # One completed run followed by one live run.
    first = await open_writer(istore, spool_root, stamp, raise_floor)
    first.append(stamp(output_event('first-run')))
    assert await first.end_run('ok') is True

    live = await open_writer(istore, spool_root, stamp, raise_floor)
    live_begin_seq = live.chapter_begin_seq
    live.append(stamp(output_event('live-before-delete')))

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    result = await reader.delete(before_time=time.time() + 60.0)
    assert result['deletedSegments'] == 1

    mid = await reader.chapters()
    assert [ch['beginSeq'] for ch in mid['chapters']] == [live_begin_seq]
    assert mid['chapters'][0]['endTime'] is None

    live.append(stamp(output_event('live-after-delete')))
    assert await live.end_run('ok') is True

    after = await reader.chapters()
    assert [ch['beginSeq'] for ch in after['chapters']] == [live_begin_seq]
    assert after['chapters'][0]['endTime'] is not None
    assert after['chapters'][0]['outcome'] == 'ok'


@pytest.mark.asyncio
async def test_delete_raises_and_warns_when_store_refuses(istore, spool_root, monkeypatch):
    """A store refusal during segment delete or control write raises, warns, and keeps the un-deleted catalog intact."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    warnings: list[str] = []
    monkeypatch.setattr(run_log, '_warn', warnings.append)
    stamp, raise_floor, _ = make_stamp()
    for index in range(2):
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event(f'run-{index}')))
        assert await writer.end_run('ok') is True

    real_delete = istore.delete_file
    real_write = istore.write_object
    control_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)

    async def refused(*args, **kwargs):
        raise StorageError('store read-only')

    monkeypatch.setattr(istore, 'delete_file', refused)
    with pytest.raises(StorageError, match='read-only'):
        await reader.delete(before_time=time.time() + 60)
    with pytest.raises(StorageError, match='read-only'):
        await reader.delete(delete_all=True)
    assert len(warnings) == 2
    assert [s['id'] for s in stored_control(await istore.read_file(control_path))['segments']] == [0, 1]

    # Partial failure: segment 0 deletes, segment 1 refuses -> raises and updates catalog to keep segment 1
    seg1_path = STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, 1)

    async def refuse_seg1(filename, *args, **kwargs):
        if filename == seg1_path:
            raise StorageError('seg1 refused')
        return await real_delete(filename, *args, **kwargs)

    monkeypatch.setattr(istore, 'delete_file', refuse_seg1)
    with pytest.raises(StorageError, match='seg1 refused'):
        await reader.delete(delete_all=True)
    assert [s['id'] for s in stored_control(await istore.read_file(control_path))['segments']] == [1]

    # Control-file write refusal on before_time raises and warns instead of reporting deletedSegments
    monkeypatch.setattr(istore, 'delete_file', real_delete)
    monkeypatch.setattr(istore, 'write_object', refused)
    with pytest.raises(StorageError, match='read-only'):
        await reader.delete(before_time=time.time() + 60)
    assert len(warnings) == 4
    monkeypatch.setattr(istore, 'write_object', real_write)


@pytest.mark.asyncio
async def test_delete_treats_already_missing_store_files_as_idempotent(istore, spool_root, monkeypatch):
    """StorageNotFoundError on an already-removed segment does not fail delete_all."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    for index in range(2):
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event(f'run-{index}')))
        assert await writer.end_run('ok') is True

    await istore.delete_file(STORE_PREFIX + segment_store_path(PROJECT, SOURCE, KIND, 0))
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    assert await reader.delete(delete_all=True) == {'deletedSegments': 2}
    with pytest.raises(StorageNotFoundError):
        await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND))


@pytest.mark.asyncio
async def test_delete_all_refused_keeps_pending_flush_writer_and_spool(istore, spool_root, monkeypatch):
    """When the store refuses delete_all, a pending-flush writer and its unuploaded spool are left intact."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)
    monkeypatch.setattr(run_log, '_warn', lambda _msg: None)

    async def refused(*args, **kwargs):
        raise StorageError('store read-only')

    monkeypatch.setattr(istore, 'write_object', refused)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    try:
        writer.append(stamp(output_event('pending')))
        assert await writer.end_run('ok', '') is False
        assert writer.has_pending_flush is True
        spooled_file = writer._spool_path(0)
        assert os.path.exists(spooled_file)

        monkeypatch.setattr(istore, 'delete_file', refused)
        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        with pytest.raises(StorageError, match='read-only'):
            await reader.delete(delete_all=True)

        assert writer.has_pending_flush is True
        assert list(writer._upload_queue) == [0]
        assert os.path.exists(spooled_file)
        assert run_log.WRITERS
    finally:
        await writer._tear_down()


@pytest.mark.asyncio
async def test_delete_before_time_refused_keeps_spooled_and_concurrent_seal(istore, spool_root, monkeypatch):
    """Control-write refusal on before_time raises, warns, and keeps spooled and mid-await sealed segments."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)
    warnings: list[str] = []
    monkeypatch.setattr(run_log, '_warn', warnings.append)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    try:
        writer.append(stamp(output_event('first')))
        writer._seal_active()
        writer.append(stamp(output_event('second')))
        sealed = False

        async def refuse_and_seal(*args, **kwargs):
            nonlocal sealed
            if not sealed:
                sealed = True
                writer._seal_active()
            raise StorageError('store read-only')

        monkeypatch.setattr(istore, 'write_object', refuse_and_seal)
        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        with pytest.raises(StorageError, match='read-only'):
            await reader.delete(before_time=time.time() + 60)

        assert warnings
        assert [s['id'] for s in writer._control['segments']] == [0, 1]
        assert list(writer._upload_queue) == [0, 1]
        assert os.path.exists(writer._spool_path(0)) and os.path.exists(writer._spool_path(1))
    finally:
        await writer._tear_down()


# =============================================================================
# EVERY STORED LINE IS BOUNDED, WHATEVER CARRIES ITS SIZE
# =============================================================================

_BIG = 'x' * 900_000

# Events whose size sits in a field no named carrier covers: a trace already replaced by its capped marker (a preview,
# no data), a trace with no data key, node narration and user notes
_UNNAMED_CARRIERS = {
    'trace capped marker': {
        'event': 'apaevt_trace',
        'body': {'op': 'enter', 'pipeId': 3, 'trace': {'truncated': True, 'originalBytes': 2_000_000, 'preview': _BIG}},
    },
    'trace without data': {'event': 'apaevt_trace', 'body': {'op': 'enter', 'pipeId': 3, 'trace': {'text': _BIG}}},
    'flow capped marker': {
        'event': 'apaevt_flow',
        'body': {
            'id': 3,
            'op': 'enter',
            'component': 'parse',
            'pipes': ['base', 'parse'],
            'trace': {'truncated': True, 'originalBytes': 2_000_000, 'preview': _BIG},
        },
    },
    'sse': {'event': 'apaevt_sse', 'body': {'pipeId': 3, 'type': 'x', 'data': {'blob': _BIG}}},
    'status_user notes': {'event': 'apaevt_status_user', 'body': {'notes': [_BIG]}},
}


@pytest.mark.parametrize('carrier', sorted(_UNNAMED_CARRIERS))
def test_an_event_whose_size_is_in_no_named_carrier_is_cut_to_its_identity_within_the_cap(carrier):
    """The fallback keeps what a reader orders and pairs events by, and says the body was cut and how large it was."""
    import copy

    msg = copy.deepcopy(_UNNAMED_CARRIERS[carrier])
    msg['type'] = 'event'
    msg['body'].update(eventTime=123.5, logSeq=SEED)

    clipped = truncate_event(msg)
    assert len(json.dumps(clipped, separators=(',', ':'))) <= run_log.CONST_LOG_EVENT_PAYLOAD_BYTES
    body = clipped['body']
    assert clipped['__truncated'] is True and body['__truncated'] is True and body['__originalBytes'] > 900_000
    assert (body['eventTime'], body['logSeq']) == (123.5, SEED)
    for name in ('op', 'pipeId', 'id', 'component', 'pipes'):
        assert body.get(name) == msg['body'].get(name)
    # The original is never changed
    assert len(json.dumps(msg)) > 900_000


@pytest.mark.asyncio
@pytest.mark.parametrize('carrier', sorted(_UNNAMED_CARRIERS))
async def test_no_stored_line_exceeds_the_event_cap_whatever_carries_its_size(istore, spool_root, monkeypatch, carrier):
    """Through the writer: the line in the segment is bounded, and the run around it is still recorded and readable."""
    import copy

    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    msg = copy.deepcopy(_UNNAMED_CARRIERS[carrier])
    msg['type'] = 'event'
    writer.append(stamp(msg))
    writer.append(stamp(output_event('after it')))

    # A line is the capped event plus its codec and seal fields
    ceiling = run_log.CONST_LOG_EVENT_PAYLOAD_BYTES + 1024
    lines = []
    for name in os.listdir(spool_root):
        with open(os.path.join(spool_root, name), encoding='utf-8') as f:
            lines.extend(f)
    assert lines and max(len(line) for line in lines) <= ceiling
    assert await writer.end_run('ok') is True
    events = [line['event'] for line in await read_stream_lines(istore, spool_root)]
    assert msg['event'] in events and 'output' in events


# =============================================================================
# A STATUS LINE IS BOUNDED
# =============================================================================


def test_a_status_with_long_errors_is_cut_to_the_event_cap_and_says_so():
    """A status carries every error of the run: its line is bounded, the newest messages kept, each cut marked."""
    errors = [f'error {index}: ' + 'e' * 20_000 for index in range(1000)]
    warnings = [f'warning {index}: ' + 'w' * 300 for index in range(1000)]
    msg = status_event(errors=errors, warnings=warnings, status='s' * 500_000, state=3)
    msg['body']['eventTime'] = 123.456
    msg['body']['logSeq'] = SEED

    clipped = truncate_event(msg)
    assert len(json.dumps(clipped, separators=(',', ':'))) <= run_log.CONST_LOG_EVENT_PAYLOAD_BYTES
    assert clipped['__truncated'] is True
    body = clipped['body']
    assert (body['eventTime'], body['logSeq'], body['state']) == (123.456, SEED, 3)

    # The newest messages are the ones kept, every entry a real message; a cut message ends with the marker, and the
    # body counts the dropped ones beside the lists, so a consumer counting errors counts no marker
    assert body['errors'][-1].startswith('error 999: ') and body['errors'][-1].endswith('…[truncated]')
    assert body['errors'][0].startswith('error ')
    assert body['warnings'][-1] == warnings[-1]
    assert body['warnings'][0].startswith('warning ')
    dropped = {'errors': 1000 - len(body['errors']), 'warnings': 1000 - len(body['warnings'])}
    assert body.get('__truncatedCount') == dropped
    assert body['status'].endswith('…[truncated]') and len(body['status']) < 2000
    # The original is never changed
    assert len(msg['body']['errors']) == 1000 and len(msg['body']['errors'][0]) > 20_000


@pytest.mark.asyncio
async def test_no_stored_line_of_a_run_with_long_errors_exceeds_the_event_cap(istore, spool_root, monkeypatch):
    """Status lines and the keyframes that carry the last status stay under the cap, whatever the run's errors hold."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0.0)
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256 * 1024)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    errors = []
    for index in range(40):
        errors.append(f'error {index}: ' + 'e' * 50_000)
        writer.append(stamp(status_event(errors=list(errors), state=3)))
    assert int(writer._control['nextSegmentId']) >= 2

    # A line is the capped event plus its codec and seal fields
    ceiling = run_log.CONST_LOG_EVENT_PAYLOAD_BYTES + 1024
    longest = 0
    for name in os.listdir(spool_root):
        with open(os.path.join(spool_root, name), encoding='utf-8') as f:
            longest = max([longest, *(len(line) for line in f)])
    assert 0 < longest <= ceiling
    await writer.end_run('ok')


def _oversized_status(**fields):
    """A status update whose size is in its notes, a list no named carrier bounds, with its counts and one error."""
    msg = status_event(
        notes=[_BIG],
        errors=['the one real error'],
        completedCount=7,
        failedCount=2,
        totalCount=10,
        status='Running',
        state=3,
        tokens={'cpu': 1.5},
        **fields,
    )
    msg['type'] = 'event'
    return msg


def test_a_status_too_large_after_its_messages_are_cut_keeps_its_counts_and_drops_only_lists():
    """A reader takes the last status for the whole snapshot: a cut one never loses its counts or its state."""
    msg = _oversized_status()
    msg['body'].update(eventTime=123.5, logSeq=SEED)

    clipped = truncate_event(msg)
    assert len(json.dumps(clipped, separators=(',', ':'))) <= run_log.CONST_LOG_EVENT_PAYLOAD_BYTES
    body = clipped['body']
    assert clipped['__truncated'] is True

    # Every scalar of the snapshot is kept, its small map too; only the list that held the size is emptied and counted
    for name in ('completedCount', 'failedCount', 'totalCount', 'status', 'state', 'eventTime', 'logSeq'):
        assert body.get(name) == msg['body'][name], name
    assert body.get('tokens') == {'cpu': 1.5}
    assert body.get('errors') == ['the one real error']
    assert body.get('notes') == [] and body.get('__truncatedCount') == {'notes': 1}


@pytest.mark.asyncio
async def test_a_keyframe_after_an_oversized_status_carries_that_statuss_counts(istore, spool_root, monkeypatch):
    """The next segment's keyframe seeds a reader's status: it holds the cut status with its counts, never a stub."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0.0)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(_oversized_status()))

    # A new segment opens with the keyframe of the state so far
    writer._seal_active()
    writer.append(stamp(output_event('next segment')))

    keyframes = [line for line in read_spool_lines(spool_root, keep_keyframes=True) if line.get('type') == 'keyframe']
    status = keyframes[-1]['status']
    assert (status.get('completedCount'), status.get('failedCount'), status.get('state')) == (7, 2, 3)
    assert status.get('errors') == ['the one real error']
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_cancelled_filesystem_catalog_write_cannot_overwrite_successor_catalog(tmp_path, spool_root, monkeypatch):
    """A cancelled FilesystemStore catalog write worker thread cannot overwrite a successor's newer catalog."""
    import threading
    from ai.account.store_providers.filesystem import filesystem as fs_module
    from ai.account.store_providers.filesystem.filesystem import FilesystemStore

    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_UNPERSISTED_CONTROLS', {})
    fs_store = FilesystemStore(f'filesystem://{tmp_path / "store"}')

    stamp1, floor1, _ = make_stamp()
    writer1 = await open_writer(fs_store, spool_root, stamp1, floor1)
    writer1.append(stamp1(output_event('predecessor-line')))

    orig_replace_whole = fs_module._replace_whole
    control_name = os.path.basename(control_store_path(PROJECT, SOURCE, KIND))
    catalog_entered = threading.Event()
    release_old_worker = threading.Event()
    old_worker_exited = threading.Event()
    blocked_once = {'done': False}

    def gated_replace_whole(target, data, *args, **kwargs):
        if target.name == control_name and not blocked_once['done']:
            blocked_once['done'] = True
            catalog_entered.set()
            try:
                release_old_worker.wait(timeout=5.0)
                return orig_replace_whole(target, data, *args, **kwargs)
            finally:
                old_worker_exited.set()
        return orig_replace_whole(target, data, *args, **kwargs)

    monkeypatch.setattr(fs_module, '_replace_whole', gated_replace_whole)

    # Time out writer1's end_run while its FilesystemStore catalog worker thread is still running
    end_task = asyncio.create_task(writer1.end_run('cancelled', '', reason='restart'))
    assert await asyncio.to_thread(catalog_entered.wait, 5.0)
    end_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await end_task
    assert writer1.is_live is False

    # The successor's open is fenced while the old worker thread is still blocked
    stamp2, floor2, _ = make_stamp(start=writer1.last_offered_seq + 1)
    assert run_log.has_inflight_storage_writes(writer1.key)
    with pytest.raises(run_log.StreamStorageFencedError):
        await open_writer(fs_store, spool_root, stamp2, floor2)

    # Release the old cancelled worker thread; the fence lets go once its write has landed
    release_old_worker.set()
    assert await asyncio.to_thread(old_worker_exited.wait, 5.0)
    for _ in range(200):
        if not run_log.has_inflight_storage_writes(writer1.key):
            break
        await asyncio.sleep(0.01)
    assert not run_log.has_inflight_storage_writes(writer1.key)

    # Successor opens and persists its own chapter 2 catalog after the old write
    writer2 = await open_writer(fs_store, spool_root, stamp2, floor2)
    writer2.append(stamp2(output_event('successor-line')))

    # The catalog on disk must belong to writer2 (2 chapters), never clobbered by writer1
    stored = json.loads(await fs_store.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert len(stored['chapters']) == 2
    assert stored['chapters'][0]['outcome'] == 'cancelled'
    assert stored['chapters'][0].get('reason') == 'restart'
    assert stored['chapters'][1]['endTime'] is None
    await writer2.end_run('ok')


def thread_backed_store(root) -> 'tuple[FilesystemStore, SimpleNamespace]':
    """
    A FilesystemStore that writes the stream's catalog the way S3 and Azure do: the whole write inside asyncio.to_thread.

    Once the returned gates' ``armed`` is set, the next catalog write blocks in its thread until ``release`` is set:
    ``entered`` is set when that thread starts, ``exited`` when it returns. Every other write is the plain one.

    Args:
        root: The store's folder.

    Returns:
        The store and its gates (``armed``, ``entered``, ``release``, ``exited``).
    """
    import threading

    control_name = os.path.basename(control_store_path(PROJECT, SOURCE, KIND))
    gates = SimpleNamespace(
        armed=False, done=False, entered=threading.Event(), release=threading.Event(), exited=threading.Event()
    )

    class ThreadBackedStore(FilesystemStore):
        async def write_object(self, filename, data):
            if os.path.basename(filename) == control_name and gates.armed and not gates.done:
                gates.done = True
                target = self._get_full_path(filename)

                def put_object():
                    gates.entered.set()
                    try:
                        gates.release.wait(timeout=5.0)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(data)
                    finally:
                        gates.exited.set()

                await asyncio.to_thread(put_object)
                return
            await super().write_object(filename, data)

    return ThreadBackedStore(f'filesystem://{root}'), gates


@pytest.mark.asyncio
async def test_cancelled_thread_backed_catalog_write_keeps_the_fence_until_the_thread_returns(
    tmp_path, spool_root, monkeypatch
):
    """A store that writes in asyncio.to_thread (S3, Azure) keeps the stream fenced after its caller is cancelled.

    A cancel does not stop the thread, so the fence must hold until the backend call returns: a successor
    opened meanwhile is refused (and deferred by its caller), and the old catalog PUT cannot land over the
    successor's catalog.
    """
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_UNPERSISTED_CONTROLS', {})
    store, put = thread_backed_store(tmp_path / 'store')
    entered, release, exited = put.entered, put.release, put.exited
    stamp1, floor1, _ = make_stamp()
    writer1 = await open_writer(store, spool_root, stamp1, floor1)
    writer1.append(stamp1(output_event('predecessor-line')))
    put.armed = True

    # Cancel writer1's end_run while its catalog PUT is in the backend thread
    end_task = asyncio.create_task(writer1.end_run('cancelled', '', reason='restart'))
    assert await asyncio.to_thread(entered.wait, 5.0)
    end_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await end_task

    # The fence holds while the thread is still writing, and a successor open is refused
    await asyncio.sleep(0.05)
    assert run_log.has_inflight_storage_writes(writer1.key)
    stamp2, floor2, _ = make_stamp(start=writer1.last_offered_seq + 1)
    with pytest.raises(run_log.StreamStorageFencedError):
        await open_writer(store, spool_root, stamp2, floor2)
    assert not exited.is_set()

    # Released, the thread's write lands and only then does the fence let go
    release.set()
    assert await asyncio.to_thread(exited.wait, 5.0)
    for _ in range(200):
        if not run_log.has_inflight_storage_writes(writer1.key):
            break
        await asyncio.sleep(0.01)
    assert not run_log.has_inflight_storage_writes(writer1.key)

    # The successor now opens over the old catalog, and its own catalog is the one stored
    writer2 = await open_writer(store, spool_root, stamp2, floor2)
    writer2.append(stamp2(output_event('successor-line')))
    stored = json.loads(await store.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert len(stored['chapters']) == 2
    assert stored['chapters'][0]['outcome'] == 'cancelled'
    assert stored['chapters'][1]['endTime'] is None
    await writer2.end_run('ok')


@pytest.mark.asyncio
async def test_a_delete_is_refused_while_a_cancelled_writers_thread_backed_catalog_write_is_in_flight(
    tmp_path, spool_root, monkeypatch
):
    """A reader's delete is fenced like a successor's open: the old catalog PUT cannot land over what it removed.

    On S3 and Azure the PUT runs in a backend thread that a cancel does not stop. A delete that went ahead while it
    was in flight would be undone when it lands; it is refused instead, and once the write returns it goes through.
    """
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_UNPERSISTED_CONTROLS', {})
    store, put = thread_backed_store(tmp_path / 'store')
    entered, release, exited = put.entered, put.release, put.exited
    stamp1, floor1, _ = make_stamp()
    writer1 = await open_writer(store, spool_root, stamp1, floor1)
    writer1.append(stamp1(output_event('predecessor-line')))
    put.armed = True

    # Cancel writer1's end_run while its catalog PUT is in the backend thread
    end_task = asyncio.create_task(writer1.end_run('cancelled', '', reason='restart'))
    assert await asyncio.to_thread(entered.wait, 5.0)
    end_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await end_task
    assert run_log.has_inflight_storage_writes(writer1.key)

    # Both kinds of delete are refused while the write is in flight, and delete nothing
    control_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    reader = run_log.RunLogReader(make_file_store(store), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    with pytest.raises(run_log.StreamStorageFencedError):
        await reader.delete(delete_all=True)
    with pytest.raises(run_log.StreamStorageFencedError):
        await reader.delete(before_time=time.time() + 3600.0)
    assert not exited.is_set()
    assert await store.read_file(control_path)

    # Released, the old write lands and the fence lets go
    release.set()
    assert await asyncio.to_thread(exited.wait, 5.0)
    for _ in range(200):
        if not run_log.has_inflight_storage_writes(writer1.key):
            break
        await asyncio.sleep(0.01)
    assert not run_log.has_inflight_storage_writes(writer1.key)

    # The retried delete goes through, and nothing the old write stored comes back after it
    deleted = await reader.delete(delete_all=True)
    assert deleted['deletedSegments'] >= 1
    with pytest.raises(StorageNotFoundError):
        await store.read_file(control_path)


@pytest.mark.asyncio
async def test_same_process_successor_recovers_non_durable_restart_close_and_spooled_tail(
    istore, spool_root, monkeypatch
):
    """When restart end_run fails to persist its catalog, a same-process successor recovers the chapter and tail."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_UNPERSISTED_CONTROLS', {})
    stamp1, floor1, _ = make_stamp()
    writer1 = await open_writer(istore, spool_root, stamp1, floor1)
    writer1.append(stamp1(output_event('final-tail-before-restart')))

    # Simulate transient storage outage during restart close
    async def store_down(path, data):
        raise StorageError('transient outage')

    monkeypatch.setattr(writer1._store, 'put_bytes', store_down)
    durable = await writer1.end_run('cancelled', '', reason='restart')
    assert durable is False

    # Storage recovers; same-process successor opens with spool intact and recovers both chapter outcome and tail
    stamp2, floor2, _ = make_stamp(start=writer1.last_offered_seq + 1)
    writer2 = await open_writer(istore, spool_root, stamp2, floor2)
    writer2.append(stamp2(output_event('successor-line')))
    assert await writer2.end_run('ok') is True

    stored = json.loads(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert len(stored['chapters']) == 2
    assert (stored['chapters'][0]['outcome'], stored['chapters'][0].get('reason')) == ('cancelled', 'restart')
    assert stored['chapters'][1]['outcome'] == 'ok'

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    result = await reader.read(from_seq=0, types=['output'])
    outputs = [e['body']['output'] for e in result['events']]
    assert 'final-tail-before-restart' in outputs
    assert 'successor-line' in outputs


@pytest.mark.asyncio
async def test_partial_delete_updates_pending_unpersisted_control_without_resurrecting_deleted_history(
    istore, spool_root, monkeypatch
):
    """delete(before_time=...) reconciles _UNPERSISTED_CONTROLS so adopting it preserves deletions and surviving tail."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_UNPERSISTED_CONTROLS', {})

    now = time.time()
    t_old = now - 3600.0
    cutoff = now - 1800.0
    t_new = now - 60.0

    # Run 1: old segment + chapter persisted durably around t_old
    stamp1, floor1, _ = make_stamp()
    writer1 = await open_writer(istore, spool_root, stamp1, floor1)
    old_ev = stamp1(output_event('old-chapter-line'))
    old_ev['body']['eventTime'] = t_old
    writer1.append(old_ev)
    assert await writer1.end_run('ok') is True
    # Stamp explicit old timestamps on seg 0 and ch 0 in the stored catalog
    ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    ctrl = json.loads(await istore.read_file(ctrl_path))
    ctrl['segments'][0]['startTime'] = t_old
    ctrl['segments'][0]['endTime'] = t_old + 10.0
    ctrl['chapters'][0]['beginTime'] = t_old
    ctrl['chapters'][0]['endTime'] = t_old + 10.0
    ctrl['startTime'] = t_old
    ctrl['endTime'] = t_old + 10.0
    await istore.write_object(ctrl_path, json.dumps(ctrl, separators=(',', ':')).encode('utf-8'))
    old_seg_id = int(ctrl['segments'][0]['id'])

    # Run 2: newer segment + chapter around t_new; restart close fails to persist catalog -> _UNPERSISTED_CONTROLS
    stamp2, floor2, _ = make_stamp(start=int(ctrl['lastSeq']) + 1)
    writer2 = await open_writer(istore, spool_root, stamp2, floor2)
    new_ev = stamp2(output_event('surviving-tail-line'))
    new_ev['body']['eventTime'] = t_new
    writer2.append(new_ev)

    async def store_down(path, data):
        raise StorageError('transient outage')

    monkeypatch.setattr(writer2._store, 'put_bytes', store_down)
    # Its worker already gone (a bounded stop cancels it): the writer is torn down at its end, not kept to retry
    # its flush (has_pending_flush), so its catalog waits in _UNPERSISTED_CONTROLS for the next open
    writer2._worker.cancel()
    durable = await writer2.end_run('cancelled', '', reason='restart')
    assert durable is False
    assert writer2.key in run_log._UNPERSISTED_CONTROLS
    pending_ctrl, pending_seg_id, _ = run_log._UNPERSISTED_CONTROLS[writer2.key]
    pending_ctrl['segments'][-1]['startTime'] = t_new
    pending_ctrl['segments'][-1]['endTime'] = t_new + 10.0
    pending_ctrl['chapters'][-1]['beginTime'] = t_new
    pending_ctrl['chapters'][-1]['endTime'] = t_new + 10.0

    # Partial delete drops seg 0 / ch 0 (before cutoff) while preserving seg 1 / ch 1 (at t_new)
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    deleted = await reader.delete(before_time=cutoff)
    assert deleted['deletedSegments'] == 1
    assert writer2.key in run_log._UNPERSISTED_CONTROLS

    # Successor opens: adopts reconciled pending control without resurrecting deleted seg 0, ch 0, or earlier horizon
    stamp3, floor3, _ = make_stamp(start=writer2.last_offered_seq + 1)
    writer3 = await open_writer(istore, spool_root, stamp3, floor3)
    writer3.append(stamp3(output_event('post-delete-line')))
    assert await writer3.end_run('ok') is True

    stored = json.loads(await istore.read_file(ctrl_path))
    seg_ids = [int(s['id']) for s in stored['segments']]
    assert old_seg_id not in seg_ids
    assert pending_seg_id in seg_ids
    assert stored['horizonSeq'] >= int(pending_ctrl['segments'][0]['seq'])
    assert len(stored['chapters']) == 2
    assert (stored['chapters'][0]['outcome'], stored['chapters'][0].get('reason')) == ('cancelled', 'restart')
    assert stored['chapters'][1]['outcome'] == 'ok'

    result = await reader.read(from_seq=0, types=['output'])
    outputs = [e['body']['output'] for e in result['events']]
    assert 'old-chapter-line' not in outputs
    assert 'surviving-tail-line' in outputs
    assert 'post-delete-line' in outputs

    # Also verify a partial delete past the pending tail drops the pending spool and clears _UNPERSISTED_CONTROLS
    stamp4, floor4, _ = make_stamp(start=writer3.last_offered_seq + 1)
    writer4 = await open_writer(istore, spool_root, stamp4, floor4)
    tail_ev = stamp4(output_event('expired-pending-tail'))
    tail_ev['body']['eventTime'] = now
    writer4.append(tail_ev)
    monkeypatch.setattr(writer4._store, 'put_bytes', store_down)
    writer4._worker.cancel()
    assert await writer4.end_run('cancelled', '', reason='restart') is False
    assert writer4.key in run_log._UNPERSISTED_CONTROLS
    pending_ctrl2, pending_seg_id2, _ = run_log._UNPERSISTED_CONTROLS[writer4.key]
    pending_ctrl2['segments'][-1]['endTime'] = now + 10.0
    pending_ctrl2['chapters'][-1]['endTime'] = now + 10.0

    await reader.delete(before_time=now + 60.0)
    assert writer4.key not in run_log._UNPERSISTED_CONTROLS
    assert not os.path.exists(writer4._spool_path(pending_seg_id2))


async def test_read_advances_paging_with_small_max_bytes_and_negative_limits(istore, spool_root, monkeypatch):
    """A max_bytes smaller than the next event, or negative max_events/max_bytes, still emits >=1 event per page."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('small')))
    writer.append(stamp(output_event('X' * 4096)))
    writer.append(stamp(output_event('tail')))
    await writer.end_run('ok')

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    full = (await reader.read())['events']
    expected_seqs = [e['body']['logSeq'] for e in full]
    assert len(expected_seqs) >= 4

    # 1. max_bytes smaller than the oversized event must still walk every event to completion
    for limit in (500, 1, -1):
        seen = []
        cursor = None
        for _ in range(len(expected_seqs) + 2):
            page = await reader.read(cursor=cursor, max_bytes=limit)
            assert page['events'], f'stalled with empty page for max_bytes={limit} cursor={cursor}'
            seen.extend(e['body']['logSeq'] for e in page['events'])
            nxt = page.get('nextSeq')
            if nxt is None:
                break
            assert nxt != cursor
            cursor = nxt
        else:
            pytest.fail(f'paging did not terminate for max_bytes={limit}')
        assert seen == expected_seqs

    # 2. negative max_events floors to 1 and advances one event per page
    page1 = await reader.read(max_events=-5)
    assert len(page1['events']) == 1
    assert page1['nextSeq'] == expected_seqs[1]
    page2 = await reader.read(cursor=page1['nextSeq'], max_events=-5)
    assert len(page2['events']) == 1
    assert page2['events'][0]['body']['logSeq'] == expected_seqs[1]
    assert page2['nextSeq'] == expected_seqs[2]


@pytest.mark.asyncio
async def test_writer_stores_non_ascii_as_utf8_within_cap_and_reader_counts_utf8_bytes(istore, spool_root, monkeypatch):
    """Stored JSONL uses UTF-8 matching truncate_event's byte cap; _active_bytes and read() count UTF-8 bytes."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)

    # 12,000 CJK chars = 36 KB UTF-8 (under 64 KB cap; ASCII-escaped would exceed 72 KB)
    cjk_event = stamp(flow_event(data={'text': '日' * 12_000}))
    writer.append(cjk_event)
    assert writer._active_path is not None
    assert writer._active_bytes == os.path.getsize(writer._active_path)

    raw_lines = open(writer._active_path, 'rb').read().splitlines()
    cjk_line = next(line for line in raw_lines if b'\xe6\x97\xa5' in line)
    assert len(cjk_line) <= run_log.CONST_LOG_EVENT_PAYLOAD_BYTES
    parsed = json.loads(cjk_line.decode('utf-8'))
    assert parsed.get('__truncated') is not True
    assert parsed['body']['trace']['data'] == {'text': '日' * 12_000}

    # Lone surrogate falls back to ASCII escaping instead of raising UnicodeEncodeError on write
    writer.append(stamp(output_event('bad-\ud800-surrogate')))
    assert writer._active_bytes == os.path.getsize(writer._active_path)

    # Reader byte budgeting counts UTF-8 bytes, not characters: two 1,000-char CJK lines (~3 KB UTF-8 each)
    # cannot share a 4,000-byte page.
    e1 = stamp(output_event('日' * 1_000))
    e2 = stamp(output_event('日' * 1_000))
    writer.append(e1)
    writer.append(e2)
    await writer.end_run('ok')

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    page = await reader.read(from_seq=e1['body']['logSeq'], max_bytes=4_000)
    assert [e['body']['logSeq'] for e in page['events']] == [e1['body']['logSeq']]
    assert page['nextSeq'] == e2['body']['logSeq']


@pytest.mark.asyncio
async def test_writer_and_reader_preserve_unicode_line_separators_across_store_reads(istore, spool_root, monkeypatch):
    """U+2028, U+2029, and U+0085 stay escaped on disk and round-trip intact through store-backed read()."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)

    payloads = [
        'first\u2028second',
        'para\u2029break',
        'nel\u0085next',
        'ordinary-日本語-text',
    ]
    for text in payloads:
        writer.append(stamp(output_event(text)))
    assert writer._active_path is not None
    assert writer._active_bytes == os.path.getsize(writer._active_path)

    raw_text = open(writer._active_path, encoding='utf-8').read()
    for sep in ('\u2028', '\u2029', '\u0085'):
        assert sep not in raw_text
    assert '日本語' in raw_text

    await writer.end_run('ok')
    await writer._drain_uploads()

    for name in os.listdir(spool_root):
        os.remove(os.path.join(spool_root, name))

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    events = (await reader.read())['events']
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert outputs == payloads


def test_truncate_event_measures_unstamped_escape_expansion_without_double_escaping_sealed():
    """Unstamped records whose seal-escaped form exceeds the cap are truncated; already-sealed records are not."""
    from ai.modules.task.run_log_seal import ESCAPE, escape_record

    # 20,000 U+E002 chars = 60,000 raw UTF-8 bytes (< 64 KiB), but escape_record doubles them to 120,000 bytes (> 64 KiB).
    unstamped = output_event(ESCAPE * 20_000)
    clipped = truncate_event(unstamped)
    assert clipped is not unstamped
    assert clipped['__truncated'] is True
    assert len(run_log._dumps_jsonl(escape_record(clipped)).encode('utf-8')) <= run_log.CONST_LOG_EVENT_PAYLOAD_BYTES

    # Already-sealed record of 20,000 U+E002 chars (~60 KB) must not be escaped a second time.
    already_sealed = {**output_event(ESCAPE * 20_000), 'seal': 1}
    assert truncate_event(already_sealed) is already_sealed


def test_trim_chapters_keeps_chapter_overlapping_resumed_segment_and_drops_wholly_evicted():
    """A chapter straddling into a resumed segment survives even when endTime == horizon_time and chapterStart is True."""
    # Chapter A (seq 1..10) overlaps retained segment (starts at seq 10, resumed with B's run-begin at seq 11).
    chapters = [
        {'beginSeq': 1, 'beginTime': 90.0, 'endTime': 100.0, 'outcome': 'ok'},
        {'beginSeq': 11, 'beginTime': 100.0, 'endTime': 105.0, 'outcome': 'ok'},
    ]
    kept = run_log._trim_chapters(chapters, first_kept_seq=10, first_is_continuation=False, horizon_time=100.0)
    assert [ch['beginSeq'] for ch in kept] == [1, 11]

    # When chapter B begins right at first_kept_seq (seq 10), chapter A is wholly evicted and dropped.
    chapters_exact = [
        {'beginSeq': 1, 'beginTime': 90.0, 'endTime': 100.0, 'outcome': 'ok'},
        {'beginSeq': 10, 'beginTime': 100.0, 'endTime': 105.0, 'outcome': 'ok'},
    ]
    kept_exact = run_log._trim_chapters(
        chapters_exact, first_kept_seq=10, first_is_continuation=False, horizon_time=100.0
    )
    assert [ch['beginSeq'] for ch in kept_exact] == [10]


@pytest.mark.asyncio
async def test_store_write_failures_emit_server_warnings(istore, spool_root, monkeypatch):
    """Segment upload and catalog write failures emit rocketlib.warning() at default log level (R14-C05-04-b2)."""
    import rocketlib

    monkeypatch.setattr(run_log, 'WRITERS', {})
    warnings: list[str] = []
    monkeypatch.setattr(rocketlib, 'warning', lambda msg, *a, **kw: warnings.append(str(msg)))

    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('hello')))

    async def refuse_put(_path, _data):
        raise PermissionError('read-only store')

    monkeypatch.setattr(writer._store, 'put_bytes', refuse_put)
    await writer.end_run('ok')

    assert any('upload of segment' in w and 'read-only store' in w for w in warnings)
    assert any('control write failed' in w and 'read-only store' in w for w in warnings)


@pytest.mark.asyncio
async def test_run_log_drops_status_metrics_and_samples_status_counts(istore, spool_root, monkeypatch):
    """Regression R14-C07-03-b1: apaevt_status_metrics is never persisted and
    apaevt_status_counts obeys CONST_LOG_STATUS_SAMPLE_SECONDS.
    """
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 5.0)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)

    # Internal billing metrics are never recorded in the run log
    for i in range(5):
        writer.append(stamp({'event': 'apaevt_status_metrics', 'body': {'metrics': {'traces': {f't{i}': {}}}}}))

    # Counts events within the 5s sampling window are throttled; events >= 5s apart land
    for ts in (1000.0, 1002.5, 1004.9, 1005.1, 1007.6, 1010.2):
        msg = stamp({'event': 'apaevt_status_counts', 'body': {'totalCount': int(ts)}})
        msg['body']['eventTime'] = ts
        writer.append(msg)

    lines = read_spool_lines(spool_root)
    assert [ln for ln in lines if ln.get('event') == 'apaevt_status_metrics'] == []
    counts = [ln for ln in lines if ln.get('event') == 'apaevt_status_counts']
    assert [ln['body']['eventTime'] for ln in counts] == [1000.0, 1005.1, 1010.2]
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_segment_bytes_releases_lease_when_cancelled(istore, spool_root, monkeypatch):
    """Regression R14-C07-05-b2: cancelling _segment_bytes mid-read still releases
    its spool lease after the worker thread closes the file handle.
    """
    import builtins
    import threading

    monkeypatch.setattr(run_log, 'WRITERS', {})
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    writer.append(stamp(output_event('hello')))
    local_path = writer._spool_path(0)
    assert os.path.exists(local_path)

    entered = threading.Event()
    proceed = threading.Event()
    real_open = builtins.open

    def gated_open(file, *args, **kwargs):
        if file == local_path:
            entered.set()
            proceed.wait(timeout=5.0)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', gated_open)

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    task = asyncio.create_task(reader._segment_bytes(0))
    try:
        for _ in range(200):
            if entered.is_set():
                break
            await asyncio.sleep(0.005)
        assert entered.is_set(), 'worker never entered local spool open()'
        assert run_log.LEASES._leases.get(local_path, 0) == 1

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Lease stays held while the worker thread still has the file open
        assert run_log.LEASES._leases.get(local_path, 0) == 1
    finally:
        proceed.set()

    # Allow the shielded worker's call_soon_threadsafe(LEASES.release) to drain
    for _ in range(200):
        if run_log.LEASES._leases.get(local_path, 0) == 0:
            break
        await asyncio.sleep(0.005)
    assert run_log.LEASES._leases.get(local_path, 0) == 0
    await writer.end_run('ok')


@pytest.mark.asyncio
async def test_a_keyframe_bounds_folded_status_and_aligns_delta_base(istore, spool_root, monkeypatch):
    """Accumulated status delta events folded into a keyframe stay bounded and match the next segment's delta base."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0.0)
    monkeypatch.setattr(run_log, 'CONST_LOG_EVENT_PAYLOAD_BYTES', 4096)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)

    writer.append(stamp(status_event(errors=[], warnings=[], completedCount=1, failedCount=0, state=3)))
    for i in range(25):
        writer.append(
            stamp({'type': 'event', 'event': 'apaevt_status_error', 'body': {'message': f'err-{i:02d}-' + 'x' * 500}})
        )

    # Roll into a new segment: its keyframe status must be bounded and equal _kf_prev_status
    writer._seal_active()
    writer.append(stamp(status_event(errors=['after-rollover'], warnings=[], completedCount=2, failedCount=1, state=3)))

    keyframes = [line for line in read_spool_lines(spool_root, keep_keyframes=True) if line.get('type') == 'keyframe']
    kf_status = keyframes[-1]['status']
    assert len(json.dumps(kf_status, separators=(',', ':'))) <= run_log.CONST_LOG_EVENT_PAYLOAD_BYTES
    assert kf_status.get('__truncatedCount', {}).get('errors', 0) > 0
    assert kf_status['errors'][-1].startswith('err-24-')

    # Decoding the new segment from its own keyframe reproduces the post-rollover status exactly
    seg_lines = []
    for name in sorted(os.listdir(spool_root)):
        if name.endswith('.jsonl'):
            with open(os.path.join(spool_root, name), encoding='utf-8') as f:
                seg_lines.append([json.loads(line) for line in f if line.strip()])
    decoder = run_log.SegmentDecoder()
    decoded_statuses = []
    for rec in seg_lines[-1]:
        if rec.get('type') == 'keyframe':
            decoder.seed(rec)
            continue
        dec = decoder.decode(rec)
        if dec.get('event') == 'apaevt_status_update':
            decoded_statuses.append(dec['body'])
    assert decoded_statuses[-1]['errors'] == ['after-rollover']
    assert decoded_statuses[-1]['completedCount'] == 2
    await writer.end_run('ok')


async def test_recover_spool_root_preserves_stale_folder_when_salvage_fails(tmp_path, monkeypatch):
    """A stale spool folder whose salvage returned False is kept instead of swept by the 24h rmtree."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    stale_dir = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-aabbccdd'
    stale_dir.mkdir()
    seg = stale_dir / f'{SCOPE_ID}.{STREAM}.000000.jsonl'
    seg.write_text('{"event":"output","body":{"logSeq":1,"eventTime":1.0,"output":"x"}}\n', encoding='utf-8')
    old = time.time() - run_log._FLAT_SPOOL_STALE_SECONDS - 3600
    os.utime(seg, (old, old))
    os.utime(stale_dir, (old, old))

    class _CorruptControlStore:
        async def read(self, _path):
            return b'{corrupt json'

    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: _CorruptControlStore())
    assert seg.exists()


@pytest.mark.asyncio
async def test_recover_spool_root_logs_why_a_spool_is_kept_and_drops_it_past_the_age_limit(
    istore, tmp_path, monkeypatch, caplog
):
    """A kept spool says why at each start; past _PRESERVED_SPOOL_MAX_SECONDS it is logged and removed."""
    import logging

    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    kept_dir = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-aabbccdd'
    kept_dir.mkdir()
    # Segment 1 with no control in the store: no first run to rebuild from, so salvage keeps it
    seg = kept_dir / f'{SCOPE_ID}.{STREAM}.000001.jsonl'
    seg.write_text('{"event":"output","body":{"logSeq":1,"eventTime":1.0,"output":"x"}}\n', encoding='utf-8')
    factory = lambda _cid: make_file_store(istore)  # noqa: E731

    old = time.time() - run_log._FLAT_SPOOL_STALE_SECONDS - 3600
    os.utime(seg, (old, old))
    with caplog.at_level(logging.WARNING, logger=run_log.__name__):
        await run_log.recover_spool_root(str(tmp_path), store_factory=factory)
    assert seg.exists()
    assert any('no first run' in r.getMessage() for r in caplog.records)

    caplog.clear()
    # The limit counts from when salvage first kept the folder: its marker
    ancient = time.time() - run_log._PRESERVED_SPOOL_MAX_SECONDS - 3600
    marker = kept_dir / run_log._KEPT_MARKER
    assert marker.exists()
    os.utime(marker, (ancient, ancient))
    with caplog.at_level(logging.WARNING, logger=run_log.__name__):
        await run_log.recover_spool_root(str(tmp_path), store_factory=factory)
    assert not kept_dir.exists()
    assert any(str(kept_dir) in r.getMessage() and 'removing' in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_recover_spool_root_keeps_a_long_dead_servers_spool_on_its_first_failed_salvage(tmp_path, monkeypatch):
    """A server down past the limit whose first start cannot salvage keeps its spool: the limit counts from then."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_UNSALVAGED', {})
    kept_dir = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-aabbccdd'
    kept_dir.mkdir()
    seg = kept_dir / f'{SCOPE_ID}.{STREAM}.000000.jsonl'
    seg.write_text(
        json.dumps({'event': 'output', 'body': {'logSeq': 1, 'eventTime': 1.0, 'output': 'x'}}) + '\n',
        encoding='utf-8',
    )
    # Its server's last write was 8 days ago, past the limit
    long_ago = time.time() - 8 * 24 * 60 * 60
    os.utime(seg, (long_ago, long_ago))
    os.utime(kept_dir, (long_ago, long_ago))
    assert 8 * 24 * 60 * 60 > run_log._PRESERVED_SPOOL_MAX_SECONDS

    class _DownStore:
        """The store, not reachable yet."""

        async def read(self, _path):
            raise StorageError('store is down')

    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: _DownStore())
    assert seg.exists()
    marker = kept_dir / run_log._KEPT_MARKER
    assert marker.exists() and time.time() - marker.stat().st_mtime < 3600

    # A later pass that still fails keeps it, and leaves the marker's time as it was
    first_kept = marker.stat().st_mtime
    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: _DownStore())
    assert seg.exists() and marker.stat().st_mtime == first_kept


class _BreakableStore:
    """A FileStore whose writes fail while ``broken`` is set (a store that is down at startup)."""

    def __init__(self, inner, switch):
        self._inner = inner
        self._switch = switch

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def put_bytes(self, path, data):
        if self._switch['broken']:
            raise StorageError('store is down')
        return await self._inner.put_bytes(path, data)


async def _kill_writer_mid_segment(istore, tmp_path, monkeypatch):
    """Open a writer, spool three events in active segment 0 without storing them, then drop the process."""
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setenv('RR_LOG_SPOOL_ROOT', str(tmp_path))
    stamp, raise_floor, _ = make_stamp()
    writer = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor)
    await writer.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    writer._worker.cancel()
    try:
        await writer._worker
    except asyncio.CancelledError:
        pass
    for i in range(3):
        writer.append(stamp(output_event(f'first-run-{i}')))
    last_seq = writer.last_seq
    writer._close_spool_handle()
    run_log.WRITERS.clear()
    run_log._PROCESS_SPOOL_DIRS.clear()
    return last_seq


@pytest.mark.asyncio
async def test_a_new_writer_does_not_reuse_the_ids_of_a_spool_whose_salvage_failed(istore, tmp_path, monkeypatch):
    """Salvage fails at startup; a new run of the stream starts past the kept segment, which a later start uploads."""
    first_last_seq = await _kill_writer_mid_segment(istore, tmp_path, monkeypatch)
    switch = {'broken': True}
    factory = lambda _cid: _BreakableStore(make_file_store(istore), switch)  # noqa: E731
    await run_log.recover_spool_root(str(tmp_path), store_factory=factory)
    assert run_log._UNSALVAGED, 'the failed salvage was not remembered for the stream'

    # The store still refuses the salvage's writes when the next run opens: the run keeps clear of segment 0
    stamp2, raise_floor2, state2 = make_stamp()
    writer2 = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp2, raise_floor2)
    await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    assert state2['floor_calls'][0] == first_last_seq + 1
    assert int(writer2._control['nextSegmentId']) >= 1
    assert writer2._control['salvagePending'] == [0]
    writer2.append(stamp2(output_event('second-run')))
    await writer2.end_run('ok')
    run_log.WRITERS.clear()
    run_log._PROCESS_SPOOL_DIRS.clear()

    # The store recovers; the next start uploads the kept segment instead of discarding it as stored
    switch['broken'] = False
    await run_log.recover_spool_root(str(tmp_path), store_factory=factory)
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND)
    events = (await reader.read(from_seq=0))['events']
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert outputs == ['first-run-0', 'first-run-1', 'first-run-2', 'second-run']
    seqs = [e['body']['logSeq'] for e in events]
    assert len(seqs) == len(set(seqs)), 'two stored events share a logSeq'


@pytest.mark.asyncio
async def test_a_new_writer_retries_a_failed_salvage_before_it_reads_the_catalog(istore, tmp_path, monkeypatch):
    """When the store is writable again by the next run's open, that open finishes the salvage first."""
    await _kill_writer_mid_segment(istore, tmp_path, monkeypatch)
    switch = {'broken': True}
    factory = lambda _cid: _BreakableStore(make_file_store(istore), switch)  # noqa: E731
    await run_log.recover_spool_root(str(tmp_path), store_factory=factory)

    switch['broken'] = False
    stamp2, raise_floor2, _ = make_stamp()
    writer2 = RunLogWriter(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp2, raise_floor2)
    await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='abc123', trace_level='summary')
    assert not run_log._UNSALVAGED
    assert 'salvagePending' not in writer2._control
    writer2.append(stamp2(output_event('second-run')))
    await writer2.end_run('ok')

    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND)
    events = (await reader.read(from_seq=0))['events']
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert outputs == ['first-run-0', 'first-run-1', 'first-run-2', 'second-run']


def test_store_tag_follows_an_s3_endpoint_set_in_the_aws_profile(monkeypatch, tmp_path):
    """With no endpoint in the store's credentials or the environment, the tag follows the AWS profile's endpoint_url."""
    pytest.importorskip('boto3')
    config = tmp_path / 'aws-config'
    monkeypatch.setenv('AWS_CONFIG_FILE', str(config))
    monkeypatch.setenv('AWS_SHARED_CREDENTIALS_FILE', str(tmp_path / 'aws-credentials'))
    monkeypatch.delenv('AWS_PROFILE', raising=False)
    monkeypatch.delenv('AWS_DEFAULT_PROFILE', raising=False)
    for name in ('AWS_ENDPOINT_URL', 'AWS_ENDPOINT_URL_S3', 'AWS_IGNORE_CONFIGURED_ENDPOINT_URLS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('RR_STORE_URL', 's3://shared-bucket/logs')
    monkeypatch.delenv('RR_STORE_SECRET_KEY', raising=False)

    config.write_text('[default]\nregion = us-east-1\n', encoding='utf-8')
    aws_tag = run_log._store_tag()
    config.write_text('[default]\nendpoint_url = https://minio-a.internal:9000\n', encoding='utf-8')
    tag_a = run_log._store_tag()
    config.write_text('[default]\nendpoint_url = https://minio-b.internal:9000\n', encoding='utf-8')
    tag_b = run_log._store_tag()

    assert len({aws_tag, tag_a, tag_b}) == 3


def test_store_tag_includes_backend_endpoint_and_ignores_credential_rotation(monkeypatch):
    """Distinct S3/Azure endpoints yield distinct spool tags, while rotating secrets keeps the tag stable."""
    monkeypatch.setenv('RR_STORE_URL', 's3://shared-bucket/logs')
    monkeypatch.delenv('AWS_ENDPOINT_URL', raising=False)
    monkeypatch.delenv('AWS_ENDPOINT_URL_S3', raising=False)
    monkeypatch.delenv('AWS_REGION', raising=False)
    monkeypatch.delenv('AWS_DEFAULT_REGION', raising=False)

    monkeypatch.setenv(
        'RR_STORE_SECRET_KEY',
        json.dumps(
            {
                'endpoint': 'https://minio-a.internal:9000/',
                'region': 'us-east-1',
                'access_key_id': 'AKIA_OLD',
                'secret_access_key': 'SECRET_OLD',
            }
        ),
    )
    tag_minio_a_old = run_log._store_tag()

    monkeypatch.setenv(
        'RR_STORE_SECRET_KEY',
        json.dumps(
            {
                'endpoint': 'https://minio-a.internal:9000',
                'region': 'us-east-1',
                'access_key_id': 'AKIA_NEW',
                'secret_access_key': 'SECRET_NEW',
            }
        ),
    )
    tag_minio_a_rotated = run_log._store_tag()
    assert tag_minio_a_rotated == tag_minio_a_old

    monkeypatch.setenv(
        'RR_STORE_SECRET_KEY',
        json.dumps(
            {
                'endpoint': 'https://minio-b.internal:9000',
                'region': 'us-east-1',
                'access_key_id': 'AKIA_NEW',
                'secret_access_key': 'SECRET_NEW',
            }
        ),
    )
    assert run_log._store_tag() != tag_minio_a_old

    monkeypatch.setenv('RR_STORE_URL', 'azureblob://shared-container/logs')
    monkeypatch.setenv(
        'RR_STORE_SECRET_KEY',
        json.dumps(
            {
                'connection_string': (
                    'DefaultEndpointsProtocol=https;AccountName=acctone;'
                    'AccountKey=KEY_OLD;EndpointSuffix=core.windows.net'
                )
            }
        ),
    )
    tag_az_one_old = run_log._store_tag()
    monkeypatch.setenv(
        'RR_STORE_SECRET_KEY',
        json.dumps(
            {
                'connection_string': (
                    'DefaultEndpointsProtocol=https;AccountName=acctone;'
                    'AccountKey=KEY_ROTATED;EndpointSuffix=core.windows.net'
                )
            }
        ),
    )
    assert run_log._store_tag() == tag_az_one_old

    monkeypatch.setenv(
        'RR_STORE_SECRET_KEY',
        json.dumps(
            {
                'connection_string': (
                    'DefaultEndpointsProtocol=https;AccountName=accttwo;'
                    'AccountKey=KEY_ROTATED;EndpointSuffix=core.windows.net'
                )
            }
        ),
    )
    assert run_log._store_tag() != tag_az_one_old


@pytest.mark.asyncio
async def test_salvage_missing_control_recovers_uncommitted_first_run_and_preserves_ambiguous(
    istore, tmp_path, monkeypatch
):
    """Missing control without a delete tombstone recovers uncommitted first-run spools and preserves ambiguous ones."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)
    real_write = istore.write_object

    async def refused(*args, **kwargs):
        raise StorageError('store unavailable')

    monkeypatch.setattr(istore, 'write_object', refused)
    spool_dir = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-first001'
    spool_dir.mkdir()
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, str(spool_dir), stamp, raise_floor)
    writer.append(stamp(output_event('first-run-data')))
    assert await writer.end_run('ok', '') is False
    await writer._tear_down()

    # Control file was never persisted to the store.
    ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    with pytest.raises(StorageNotFoundError):
        await istore.read_file(ctrl_path)

    # Store comes back: startup recovery reconstructs the first-run catalog instead of deleting the spool.
    monkeypatch.setattr(istore, 'write_object', real_write)
    run_log.WRITERS.clear()
    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: make_file_store(istore))

    assert not spool_dir.exists()
    control = stored_control(await istore.read_file(ctrl_path))
    assert len(control['segments']) == 1 and control['segments'][0]['state'] == 'uploaded'
    assert len(control['chapters']) == 1 and control['chapters'][0]['outcome'] == 'ok'
    assert control['completed'] is True
    events = await read_stream_lines(istore, str(tmp_path))
    assert [e['body']['output'] for e in events if e.get('event') == 'output'] == ['first-run-data']

    # Ambiguous spool (segment > 0 without run-begin, no control, no tombstone) is preserved, never discarded.
    ambiguous_dir = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-ambig002'
    ambiguous_dir.mkdir()
    ambiguous_seg = ambiguous_dir / f'{SCOPE_ID}.{PROJECT}.other_src.{KIND}.000002.jsonl'
    ambiguous_seg.write_text('{"event":"output","body":{"logSeq":5,"eventTime":2.0,"output":"keep"}}\n')
    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: make_file_store(istore))
    assert ambiguous_seg.exists()


@pytest.mark.asyncio
async def test_salvage_never_attaches_deleted_predecessor_spool_to_new_stream_incarnation(
    istore, tmp_path, monkeypatch
):
    """A stale predecessor spool from before delete-all cannot publish bytes or close chapters on a new stream."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)

    # Pod A runs incarnation #1, closes when store writes fail, leaving a dead local spool for seg 0.
    pod_a_spool = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-poda0001'
    pod_a_spool.mkdir()
    stamp_a, raise_a, _ = make_stamp()
    writer_a = await open_writer(istore, str(pod_a_spool), stamp_a, raise_a)
    writer_a.append(stamp_a(output_event('deleted-predecessor-data')))
    real_write = istore.write_object

    async def refused(*args, **kwargs):
        raise StorageError('pod A isolated')

    monkeypatch.setattr(istore, 'write_object', refused)
    assert await writer_a.end_run('ok', '') is False
    await writer_a._tear_down()
    monkeypatch.setattr(istore, 'write_object', real_write)
    assert (pod_a_spool / f'{SCOPE_ID}.{STREAM}.000000.jsonl').exists()

    # Peer deletes the stream (writing tombstone) and starts incarnation #2 (at nextSegmentId=0, open chapter).
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=str(tmp_path))
    await reader.delete(delete_all=True)

    pod_b_spool = tmp_path / 'pod-b-live'
    pod_b_spool.mkdir()
    stamp_b, raise_b, _ = make_stamp()
    writer_b = await open_writer(istore, str(pod_b_spool), stamp_b, raise_b)
    writer_b.append(stamp_b(output_event('new-stream-live')))
    # Simulate Pod A recovering against the shared store while Pod B's seg 0 has not uploaded yet
    # (clear local WRITERS to model Pod A being a separate process).
    saved_writers = dict(run_log.WRITERS)
    run_log.WRITERS.clear()
    try:
        await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: make_file_store(istore))
    finally:
        run_log.WRITERS.update(saved_writers)

    # Pod A's deleted predecessor spool was discarded; incarnation #2's catalog is untouched and still open.
    assert not pod_a_spool.exists()
    ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    ctrl_after = stored_control(await istore.read_file(ctrl_path))
    assert ctrl_after['streamId'] == writer_b._control['streamId']
    assert ctrl_after['segments'] == []
    assert len(ctrl_after['chapters']) == 1
    assert ctrl_after['chapters'][0]['endTime'] is None
    assert ctrl_after['completed'] is False

    await writer_b.end_run('ok', '')
    events = await read_stream_lines(istore, str(pod_b_spool))
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert outputs == ['new-stream-live']


@pytest.mark.asyncio
async def test_salvage_restores_missing_chapters_from_recovered_lifecycle_events(istore, tmp_path, monkeypatch):
    """Recovery adds chapters for recovered run-begin events and applies run-end without duplicating stored chapters."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_PROCESS_SPOOL_DIRS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)

    # Run A completes and persists cleanly.
    live_spool = tmp_path / 'live-a'
    live_spool.mkdir()
    stamp, raise_floor, _ = make_stamp()
    writer_a = await open_writer(istore, str(live_spool), stamp, raise_floor)
    writer_a.append(stamp(output_event('run-a')))
    assert await writer_a.end_run('ok', '') is True

    # Run B opens and runs while control/segment writes fail; its run-begin and run-end stay in seg 1 spool.
    dead_spool = tmp_path / f'rocketride-log-spool-{dead_pid()}-s{run_log._store_tag()}-runb0001'
    dead_spool.mkdir()
    real_write = istore.write_object

    async def refused(*args, **kwargs):
        raise StorageError('store down during run B')

    monkeypatch.setattr(istore, 'write_object', refused)
    writer_b = await open_writer(istore, str(dead_spool), stamp, raise_floor)
    writer_b.append(stamp(output_event('run-b')))
    assert await writer_b.end_run('ok', '') is False
    await writer_b._tear_down()

    ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    before = stored_control(await istore.read_file(ctrl_path))
    assert len(before['chapters']) == 1

    # Store recovers; salvage uploads seg 1 and restores Run B's chapter alongside Run A without duplicating Run A.
    monkeypatch.setattr(istore, 'write_object', real_write)
    run_log.WRITERS.clear()
    await run_log.recover_spool_root(str(tmp_path), store_factory=lambda _cid: make_file_store(istore))

    after = stored_control(await istore.read_file(ctrl_path))
    assert [s['id'] for s in after['segments']] == [0, 1]
    assert len(after['chapters']) == 2
    assert after['chapters'][0]['beginSeq'] == before['chapters'][0]['beginSeq']
    assert after['chapters'][1]['beginSeq'] > after['chapters'][0]['beginSeq']
    assert after['chapters'][1]['outcome'] == 'ok'
    assert after['chapters'][1]['endTime'] is not None
    assert after['completed'] is True


@pytest.mark.asyncio
async def test_delete_all_invalidates_pending_predecessor_behind_opening_replacement(istore, spool_root, monkeypatch):
    """delete_all running ahead of an opening replacement writer must purge the pending predecessor so it cannot resurrect."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)
    real_write = istore.write_object

    # Writer A opens (persisting initial control with active seg 0), then store writes fail before close.
    stamp, raise_floor, _ = make_stamp()
    writer_a = await open_writer(istore, spool_root, stamp, raise_floor)
    writer_a.append(stamp(output_event('doomed-run-a')))

    async def refused(*args, **kwargs):
        raise StorageError('transient outage')

    monkeypatch.setattr(istore, 'write_object', refused)

    # Hold the stream lock during Writer A's close long enough for both delete_all and Writer B to queue.
    close_entered = asyncio.Event()
    release_close = asyncio.Event()
    orig_close_run = writer_a._close_run

    async def paused_close_run(*args, **kwargs):
        close_entered.set()
        await release_close.wait()
        try:
            return await orig_close_run(*args, **kwargs)
        finally:
            # Restore store writes while Writer A still holds stream_lock so delete_all
            # (queued next on the lock) deterministically sees a healthy store.
            monkeypatch.setattr(istore, 'write_object', real_write)

    monkeypatch.setattr(writer_a, '_close_run', paused_close_run)
    close_task = asyncio.create_task(writer_a.end_run('ok', ''))
    await close_entered.wait()

    # Queue delete_all on stream_lock first, then start Writer B's open (which overwrites WRITERS[key] before locking).
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    delete_task = asyncio.create_task(reader.delete(delete_all=True))
    await asyncio.sleep(0.01)

    writer_b = run_log.RunLogWriter(
        store=make_file_store(istore),
        owner=OWNER,
        project_id=PROJECT,
        source=SOURCE,
        run_kind=KIND,
        stamp=stamp,
        raise_seq_floor=raise_floor,
        spool_root=spool_root,
    )
    open_b_task = asyncio.create_task(
        writer_b.open(trigger='manual', user='tester', pipeline_hash='h2', trace_level='none')
    )
    await asyncio.sleep(0.01)

    release_close.set()
    assert await close_task is False

    await delete_task
    await open_b_task
    try:
        writer_b.append(stamp(output_event('fresh-run-b')))
        assert await writer_b.end_run('ok', '') is True
    finally:
        await writer_b._tear_down()

    events = await read_stream_lines(istore, spool_root)
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert outputs == ['fresh-run-b']
    assert 'doomed-run-a' not in outputs
    ctrl_path = STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)
    final_ctrl = stored_control(await istore.read_file(ctrl_path))
    assert len(final_ctrl['chapters']) == 1


def test_canonical_store_namespace_preserves_leading_prefix_slashes():
    """Leading slashes in S3/Azure prefixes address distinct keys and must yield distinct store namespaces."""
    assert run_log._canonical_store_namespace('s3://bucket/logs') != run_log._canonical_store_namespace(
        's3://bucket//logs'
    )
    assert run_log._canonical_store_namespace('azure://container/logs') != run_log._canonical_store_namespace(
        'azure://container//logs'
    )


@pytest.mark.asyncio
async def test_delete_all_resets_live_active_segment_so_subsequent_appends_upload(istore, spool_root, monkeypatch):
    """delete_all on a live writer with an open active file resets it so later appends open a fresh segment and upload."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    monkeypatch.setattr(run_log, '_WORKER_INTERVAL_SECONDS', 10.0)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    try:
        old_stream_id = writer._control['streamId']
        writer.append(stamp(output_event('before-delete')))
        assert writer._active_file is not None

        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        await reader.delete(delete_all=True)

        assert writer._active_file is None
        assert writer._control['streamId'] != old_stream_id

        # Appending after delete_all must open a brand-new segment on disk and upload cleanly on end_run.
        writer.append(stamp(output_event('after-delete')))
        assert writer._active_file is not None
        assert await writer.end_run('ok', '') is True
    finally:
        await writer._tear_down()

    events = await read_stream_lines(istore, spool_root)
    outputs = [e['body']['output'] for e in events if e.get('event') == 'output']
    assert outputs == ['after-delete']


@pytest.mark.asyncio
async def test_delete_tombstone_retains_more_than_64_retired_stream_ids(istore, spool_root, monkeypatch):
    """Deleting more than 64 stream incarnations retains earlier deleted streamIds in order."""
    monkeypatch.setattr(run_log, 'WRITERS', {})
    fs = make_file_store(istore)
    reader = run_log.RunLogReader(fs, OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    tombstone_path = reader._scope_prefix + run_log.delete_tombstone_path(PROJECT, SOURCE, KIND)
    initial_ids = [f'stream-{i:03d}' for i in range(70)]
    await fs.put_bytes(
        tombstone_path,
        run_log.dumps_json({'deletedStreamIds': initial_ids, 'deletedAt': 100.0}, separators=(',', ':')).encode(
            'utf-8'
        ),
    )

    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    new_sid = writer._control['streamId']
    try:
        await reader.delete(delete_all=True)
    finally:
        await writer._tear_down()

    retained_ids, _ = await run_log._read_delete_tombstone(fs, tombstone_path)
    assert len(retained_ids) == 71
    assert retained_ids[0] == 'stream-000'
    assert retained_ids[-1] == new_sid


@pytest.mark.asyncio
async def test_a_version_move_is_one_restart_marker_in_the_chapter_it_happens_in(istore, spool_root):
    """R01-C11-03-b1. The marker comes after everything offered, names ids and versions only, and starts no chapter."""
    from types import SimpleNamespace

    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    chapter = writer.chapter_begin_seq
    writer.append({'type': 'event', 'event': 'output', 'body': {'eventTime': 1000.0, 'logSeq': 500, 'output': 'x'}})
    # A status the log samples away went to clients under its number all the same
    for seq in (501, 502):
        writer.append({'type': 'event', 'event': 'apaevt_status_update', 'body': {'eventTime': 5000.0, 'logSeq': seq}})
    assert (writer.last_seq, writer.last_offered_seq) == (501, 502)
    move = {'user': 'user-1', 'controlId': '=control/1', 'fromVersion': 1, 'toVersion': 2}
    control = SimpleNamespace(unlogged_moves=[move])

    run_log.record_moves(control, writer)
    run_log.record_moves(control, writer)

    markers = [e['body'] for e in read_spool_lines(spool_root) if e['body'].get('action') == 'restart']
    assert [{k: v for k, v in m.items() if k not in ('eventTime', 'logSeq')} for m in markers] == [
        {'action': 'restart', **move}
    ]
    assert markers[0]['logSeq'] == writer.last_seq == 503 and writer.chapter_begin_seq == chapter
    assert await writer.end_run('ok') is True
    control_file = stored_control(await istore.read_file(STORE_PREFIX + control_store_path(PROJECT, SOURCE, KIND)))
    assert len(control_file['chapters']) == 1 and control.unlogged_moves == []
