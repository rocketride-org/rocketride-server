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
Unit tests for RunLogReader — the rrext_log one-code-path over the continuum.

Covers: chapters shape (begin/end date-time + starting seq + outcome per
track, activity-bar segment spans), ranged reads by seq/time with type
filtering, cursor paging that terminates and reproduces the unpaged result,
retention-horizon truncation flags, spool-preferred/store-fallback segment
resolution, delete beforeTime + delete all against both locations, and the
live-writer control preference (fresh in-memory control while a run is
active, spooled-only segments still readable).
"""

import json
import os
import shutil
import tempfile

import pytest

import ai.modules.task.run_log as run_log
from ai.account.store_providers.filesystem import FilesystemStore

# Shared helpers from the writer test module.
from .test_run_log import (
    CLIENT,
    OWNER,
    SCOPE_ID,
    KIND,
    PROJECT,
    SEED,
    SOURCE,
    STORE_PREFIX,
    STREAM,
    make_file_store,
    make_stamp,
    open_writer,
    output_event,
)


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


async def seed_stream(istore, spool_root, monkeypatch, events=30):
    """Two completed runs with sealed + uploaded segments; returns a reader."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 512)
    stamp, raise_floor, state = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    for i in range(events):
        writer.append(stamp(output_event(f'run1-{i:03d}-' + 'x' * 40)))
    await writer._drain_uploads()
    await writer.end_run('ok')

    writer2 = run_log.RunLogWriter(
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
    for i in range(5):
        writer2.append(stamp(output_event(f'run2-{i:03d}')))
    await writer2._drain_uploads()
    await writer2.end_run('error', 'boom')

    return run_log.RunLogReader(
        make_file_store(istore),
        OWNER,
        PROJECT,
        SOURCE,
        KIND,
        spool_root=spool_root,
    )


# =============================================================================
# CHAPTERS
# =============================================================================


class TestChapters:
    @pytest.mark.asyncio
    async def test_chapters_shape(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        body = await reader.chapters()
        assert len(body['chapters']) == 2
        first, second = body['chapters']
        assert first['outcome'] == 'ok' and second['outcome'] == 'error'
        assert first['beginSeq'] < second['beginSeq']
        assert first['beginTime'] <= first['endTime']
        assert body['completed'] is True
        assert body['segments'] and all('startTime' in s for s in body['segments'])

    @pytest.mark.asyncio
    async def test_missing_stream_raises(self, istore, spool_root):
        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            'nope',
            SOURCE,
            KIND,
            spool_root=spool_root,
        )
        with pytest.raises(FileNotFoundError):
            await reader.chapters()


# =============================================================================
# RAW SEGMENT FETCH
# =============================================================================


class TestSegmentRaw:
    @pytest.mark.asyncio
    async def test_whole_segment_matches_stored_lines(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        body = await reader.chapters()
        seg_id = 0
        # Fetch every chunk and reassemble
        text = ''
        offset = 0
        while True:
            chunk = await reader.segment_raw(seg_id, offset=offset)
            assert chunk['segment'] == seg_id
            text += chunk['data']
            if chunk['final']:
                assert chunk['nextOffset'] is None
                break
            offset = chunk['nextOffset']
        # Reassembly equals the raw stored object BYTE-exactly (segments are
        # platform-stable: the writer pins newline='\n')
        raw = await istore.read_bytes(f'{STORE_PREFIX}.logs/{PROJECT}/{SOURCE}.{KIND}.{seg_id:06d}.jsonl')
        assert text.encode('utf-8') == raw
        assert body['segments']  # sanity: the timeline knows this segment

    @pytest.mark.asyncio
    async def test_chunks_are_line_aligned(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        offset = 0
        while True:
            # Tiny ceiling forces multiple chunks; every chunk must end on \n
            chunk = await reader.segment_raw(0, offset=offset, max_bytes=200)
            if chunk['data']:
                assert chunk['data'].endswith('\n')
                for line in chunk['data'].splitlines():
                    json.loads(line)  # every chunk parses standalone
            if chunk['final']:
                break
            offset = chunk['nextOffset']

    @pytest.mark.asyncio
    async def test_jumbo_line_ships_whole(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1 << 20)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('big-' + 'y' * 5000)))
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
        # Ceiling smaller than the line: the line must still arrive whole
        chunk = await reader.segment_raw(0, offset=0, max_bytes=64)
        first_line = chunk['data'].splitlines()[0]
        json.loads(first_line)
        assert len(first_line) > 64

    @pytest.mark.asyncio
    async def test_store_fallback_when_spool_gone(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        # Wipe the spool: uploaded segments must still serve from the store
        for name in os.listdir(spool_root):
            os.remove(os.path.join(spool_root, name))
        chunk = await reader.segment_raw(0, offset=0)
        assert chunk['size'] > 0 and chunk['data']

    @pytest.mark.asyncio
    async def test_missing_segment_raises(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        with pytest.raises(FileNotFoundError):
            await reader.segment_raw(9999)


# =============================================================================
# RANGED READS
# =============================================================================


class TestRead:
    @pytest.mark.asyncio
    async def test_full_range_ordered_and_complete(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        body = await reader.read(from_seq=0)
        seqs = [e['body']['logSeq'] for e in body['events']]
        assert seqs == sorted(seqs)
        outputs = [e for e in body['events'] if e['event'] == 'output']
        assert any('run1-000' in e['body']['output'] for e in outputs)
        assert any('run2-004' in e['body']['output'] for e in outputs)

    @pytest.mark.asyncio
    async def test_seq_range_and_types_filter(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        run2_begin = (await reader.chapters())['chapters'][1]['beginSeq']
        body = await reader.read(from_seq=run2_begin, types=['output'])
        assert body['events']
        assert all(e['event'] == 'output' for e in body['events'])
        assert all(e['body']['logSeq'] >= run2_begin for e in body['events'])
        assert all('run2-' in e['body']['output'] for e in body['events'])

    @pytest.mark.asyncio
    async def test_time_range_covers_track(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        run2 = (await reader.chapters())['chapters'][1]
        body = await reader.read(from_time=run2['beginTime'], to_time=run2['endTime'])
        actions = [e['body']['action'] for e in body['events'] if e['event'] == 'apaevt_log_lifecycle']
        assert 'run-begin' in actions and 'run-end' in actions

    @pytest.mark.asyncio
    async def test_cursor_paging_terminates_and_matches_unpaged(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        collected, cursor, pages = [], None, 0
        while True:
            body = await reader.read(from_seq=0, cursor=cursor, max_events=7)
            collected.extend(body['events'])
            pages += 1
            cursor = body.get('nextSeq')
            if cursor is None:
                break
            assert pages < 50, 'paging must terminate'
        assert pages > 1
        full = await reader.read(from_seq=0)
        assert [e['body']['logSeq'] for e in collected] == [e['body']['logSeq'] for e in full['events']]

    @pytest.mark.asyncio
    async def test_below_horizon_flags_truncation(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        # Evict history through a tiny ring in a third run.
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENTS', 1)
        stamp, raise_floor, _ = make_stamp(start=SEED + 10**9)
        writer = run_log.RunLogWriter(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            stamp,
            raise_floor,
            spool_root=spool_root,
        )
        await writer.open(trigger='manual', user=CLIENT, pipeline_hash='h3', trace_level=None)
        for _ in range(30):
            writer.append(stamp(output_event('evict-' + 'y' * 60)))
        await writer.end_run('ok')

        body = await reader.read(from_seq=1)
        assert body.get('truncatedAtSeq', 0) > 0

    @pytest.mark.asyncio
    async def test_store_fallback_when_spool_gone(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        for name in os.listdir(spool_root):
            if name.startswith(f'{SCOPE_ID}.{STREAM}.'):
                os.remove(os.path.join(spool_root, name))
        body = await reader.read(from_seq=0)
        assert body['events'], 'store fallback must serve the full range'

    @pytest.mark.asyncio
    async def test_unreadable_segment_raises_and_warns_instead_of_silent_gap(self, istore, spool_root, monkeypatch):
        """R14-C11-04-b3: store read errors and missing catalogued segments fail explicitly and log a warning."""
        from ai.account.store import StorageError, StorageNotFoundError

        reader = await seed_stream(istore, spool_root, monkeypatch)
        # Clear spool so reads must hit the store
        for name in os.listdir(spool_root):
            if name.startswith(f'{SCOPE_ID}.{STREAM}.'):
                os.remove(os.path.join(spool_root, name))

        chapters = await reader.chapters()
        seg_id = int(chapters['segments'][1]['id'])
        target_path = reader._segment_path(seg_id)
        real_read = reader._store.read
        warnings_logged = []
        monkeypatch.setattr(run_log, 'warning', lambda msg: warnings_logged.append(msg))

        # 1. Transient/permission store failure raises on both read() and segment_raw()
        async def deny_segment(path, *args, **kwargs):
            if path == target_path:
                raise StorageError('permission denied')
            return await real_read(path, *args, **kwargs)

        monkeypatch.setattr(reader._store, 'read', deny_segment)
        with pytest.raises(StorageError, match='permission denied'):
            await reader.read(from_seq=0)
        with pytest.raises(StorageError, match='permission denied'):
            await reader.segment_raw(seg_id)
        assert len(warnings_logged) == 2

        # 2. Catalogued segment missing from store raises StorageNotFoundError on read()
        warnings_logged.clear()

        async def missing_segment(path, *args, **kwargs):
            if path == target_path:
                raise StorageNotFoundError(path)
            return await real_read(path, *args, **kwargs)

        monkeypatch.setattr(reader._store, 'read', missing_segment)
        with pytest.raises(StorageNotFoundError):
            await reader.read(from_seq=0)
        assert len(warnings_logged) == 1
        # segment_raw preserves FileNotFoundError without warning for missing/evicted segments
        warnings_logged.clear()
        with pytest.raises(FileNotFoundError):
            await reader.segment_raw(seg_id)
        assert warnings_logged == []

    @pytest.mark.asyncio
    async def test_dead_spool_active_segment_does_not_break_reading_uploaded_history(
        self, istore, spool_root, monkeypatch
    ):
        """R14-C11-04-b3: an un-uploaded crashed-process active/spooled entry with missing spool stays readable."""
        reader = await seed_stream(istore, spool_root, monkeypatch)
        ctrl_path = reader._control_path()
        ctrl = json.loads((await reader._store.read(ctrl_path)).decode('utf-8'))
        next_id = int(ctrl.get('nextSegmentId', 99))
        ctrl['segments'].append({'id': next_id, 'seq': 99990, 'startTime': 1.0, 'endTime': 2.0, 'state': 'spooled'})
        ctrl['active'] = {'id': next_id + 1, 'seq': 99995, 'startTime': 2.0}
        await reader._store.put_bytes(ctrl_path, json.dumps(ctrl).encode('utf-8'))

        body = await reader.read(from_seq=0)
        assert body['events'], 'prior uploaded segments remain readable despite lost ephemeral spool'

    @pytest.mark.asyncio
    async def test_unreadable_local_spool_without_store_copy_raises_spool_error(self, istore, spool_root, monkeypatch):
        """R14-C11-04-b3: unreadable local spool file with no store copy re-raises OSError instead of silent empty."""
        import builtins

        reader = await seed_stream(istore, spool_root, monkeypatch)
        ctrl_path = reader._control_path()
        ctrl = json.loads((await reader._store.read(ctrl_path)).decode('utf-8'))
        seg_id = int(ctrl.get('nextSegmentId', 99))
        ctrl['active'] = {'id': seg_id, 'seq': 99995, 'startTime': 2.0}
        await reader._store.put_bytes(ctrl_path, json.dumps(ctrl).encode('utf-8'))

        local_path = reader._spool_path(seg_id)
        with open(local_path, 'w', encoding='utf-8') as f:
            f.write('{"event":"output","body":{"logSeq":99995,"eventTime":2.0,"output":"hi"}}\n')

        real_open = builtins.open

        def deny_spool(file, *args, **kwargs):
            if os.fspath(file) == local_path:
                raise PermissionError('permission denied')
            return real_open(file, *args, **kwargs)

        warnings_logged = []
        monkeypatch.setattr(builtins, 'open', deny_spool)
        monkeypatch.setattr(run_log, 'warning', lambda msg: warnings_logged.append(msg))
        with pytest.raises(PermissionError):
            await reader.read(from_seq=0)
        with pytest.raises(PermissionError):
            await reader.segment_raw(seg_id)
        assert len(warnings_logged) == 2

    @pytest.mark.asyncio
    async def test_corrupt_jsonl_line_skips_warns_and_reports_gap(self, istore, spool_root, monkeypatch):
        """A torn/corrupt JSONL line is skipped with a warning and surfaced via corruptLines so the run stays readable."""
        reader = await seed_stream(istore, spool_root, monkeypatch)
        baseline = await reader.read(from_seq=0)
        for name in os.listdir(spool_root):
            if name.startswith(f'{SCOPE_ID}.{STREAM}.'):
                os.remove(os.path.join(spool_root, name))

        seg_id = int((await reader.chapters())['segments'][0]['id'])
        seg_path = reader._segment_path(seg_id)
        existing = await reader._store.read(seg_path)
        lines = existing.splitlines(keepends=True)
        # Insert a corrupt mid-segment fragment (simulating ENOSPC followed by another append)
        mid = len(lines) // 2
        corrupted = b''.join(lines[:mid]) + b'{not valid json\n' + b''.join(lines[mid:])
        await reader._store.put_bytes(seg_path, corrupted)

        warnings_logged = []
        monkeypatch.setattr(run_log, 'warning', lambda msg: warnings_logged.append(msg))
        page = await reader.read(from_seq=0)
        assert len(page['events']) == len(baseline['events'])
        assert page['corruptLines'] == 1
        assert len(warnings_logged) == 1

    @pytest.mark.asyncio
    async def test_truncated_last_line_in_spool_segment_stays_readable(self, istore, spool_root, monkeypatch):
        """A spool segment whose last line is cut mid-JSON (OOM/SIGKILL) still returns prior events and reports the gap."""
        reader = await seed_stream(istore, spool_root, monkeypatch)
        baseline = await reader.read(from_seq=0)
        ctrl_path = reader._control_path()
        ctrl = json.loads((await reader._store.read(ctrl_path)).decode('utf-8'))
        seg_id = int(ctrl.get('nextSegmentId', 99))
        base_seq = int(ctrl.get('lastSeq', 100)) + 1
        ctrl['active'] = {'id': seg_id, 'seq': base_seq, 'startTime': 10.0}
        await reader._store.put_bytes(ctrl_path, json.dumps(ctrl).encode('utf-8'))

        local_path = reader._spool_path(seg_id)
        good_1 = json.dumps({'event': 'output', 'body': {'logSeq': base_seq, 'eventTime': 10.0, 'output': 'before-1'}})
        good_2 = json.dumps(
            {'event': 'output', 'body': {'logSeq': base_seq + 1, 'eventTime': 10.1, 'output': 'before-2'}}
        )
        full_3 = json.dumps(
            {'event': 'output', 'body': {'logSeq': base_seq + 2, 'eventTime': 10.2, 'output': 'cut-mid-write'}}
        )
        cut_last = full_3[: len(full_3) // 2]
        with open(local_path, 'w', encoding='utf-8') as f:
            f.write(f'{good_1}\n{good_2}\n{cut_last}')

        warnings_logged = []
        monkeypatch.setattr(run_log, 'warning', lambda msg: warnings_logged.append(msg))
        page = await reader.read(from_seq=0)
        assert len(page['events']) == len(baseline['events']) + 2
        assert [e['body']['output'] for e in page['events'][-2:]] == ['before-1', 'before-2']
        assert page['corruptLines'] == 1
        assert len(warnings_logged) == 1


# =============================================================================
# DELETE
# =============================================================================


class TestDelete:
    @pytest.mark.asyncio
    async def test_delete_before_time(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        before = [e for e in (await reader.read(from_seq=0))['events'] if e['event'] == 'output']
        run1_before = sum(1 for e in before if 'run1-' in e['body']['output'])

        cutoff = (await reader.chapters())['chapters'][1]['beginTime']
        result = await reader.delete(before_time=cutoff)
        assert result['deletedSegments'] >= 1
        after = await reader.chapters()
        assert all((ch.get('endTime') or cutoff) >= cutoff for ch in after['chapters'])

        # Deletion is SEGMENT-granular (drop segments wholly older than
        # the cutoff). Runs seal at end_run, so run1's segments all predate
        # the cutoff and drop; run2 stays intact.
        outputs = [e for e in (await reader.read(from_seq=0))['events'] if e['event'] == 'output']
        run1_after = sum(1 for e in outputs if 'run1-' in e['body']['output'])
        assert run1_after < run1_before
        assert sum(1 for e in outputs if 'run2-' in e['body']['output']) == 5

    @pytest.mark.asyncio
    async def test_delete_all_removes_everything(self, istore, spool_root, monkeypatch):
        reader = await seed_stream(istore, spool_root, monkeypatch)
        result = await reader.delete(delete_all=True)
        assert result['deletedSegments'] >= 1
        files = await istore.list_files(f'{STORE_PREFIX}.logs/{PROJECT}')
        # Ignore the filesystem backend's dot-prefixed lock files.
        leftovers = [f for f in files if not f.rsplit('/', 1)[-1].startswith('.') and f'{SOURCE}.{KIND}' in f]
        assert leftovers == []
        with pytest.raises(FileNotFoundError):
            await reader.chapters()


# =============================================================================
# LIVE-WRITER COORDINATION
# =============================================================================


class TestLiveCoordination:
    @pytest.mark.asyncio
    async def test_reader_prefers_live_writer_control(self, istore, spool_root, monkeypatch):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 256)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for _ in range(10):
            writer.append(stamp(output_event('live-' + 'z' * 40)))
        # No drain, no end_run: sealed segments exist only as spool copies and
        # the freshest control lives on the writer, not in the store.
        reader = run_log.RunLogReader(
            make_file_store(istore),
            OWNER,
            PROJECT,
            SOURCE,
            KIND,
            spool_root=spool_root,
        )
        chapters = await reader.chapters()
        assert chapters['completed'] is False
        body = await reader.read(from_seq=0)
        assert any(e['event'] == 'output' and 'live-' in e['body']['output'] for e in body['events'])
        await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_size_seal_refreshes_active_segment_immediately(self, istore, spool_root, monkeypatch):
        """After a mid-run size seal, chapters() lists unique segment ids and read() sees post-seal events."""
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1024)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        try:
            # open_writer() must leave segment 0 active so the seal happens mid-run without _write_control().
            assert not writer._control.get('segments')
            i = 0
            while not writer._control.get('segments'):
                writer.append(stamp(output_event(f'before-{i}-' + 'x' * 120)))
                i += 1
            assert i > 0

            reader = run_log.RunLogReader(
                make_file_store(istore),
                OWNER,
                PROJECT,
                SOURCE,
                KIND,
                spool_root=spool_root,
            )

            # Right after seal (before any post-seal event): no duplicate id 0.
            ch_sealed = await reader.chapters()
            ids_sealed = [s['id'] for s in ch_sealed['segments']]
            assert ids_sealed == [0]

            # Append post-seal event: new active segment id 1 is immediately visible and readable.
            writer.append(stamp(output_event('AFTERSEAL-marker')))
            ch_after = await reader.chapters()
            ids_after = [s['id'] for s in ch_after['segments']]
            assert ids_after == [0, 1]

            page = await reader.read(from_seq=0)
            outputs = [e['body']['output'] for e in page['events'] if e['event'] == 'output']
            assert any('AFTERSEAL-marker' in o for o in outputs)
        finally:
            await writer.end_run('ok')

    @pytest.mark.asyncio
    async def test_dangling_chapter_closed_without_live_writer_and_on_reopen(self, istore, spool_root, monkeypatch):
        """A run whose process died without end_run is reported interrupted immediately and keeps its last activity time on reopen."""
        monkeypatch.setattr(run_log, 'WRITERS', {})
        clock = [1000.0]

        def make_clocked_stamp(start=SEED):
            seq = [start]

            def stamp(msg):
                seq[0] += 1
                msg.setdefault('body', {})
                msg['body']['logSeq'] = seq[0]
                msg['body']['eventTime'] = clock[0]
                return msg

            def raise_floor(n):
                if n > seq[0]:
                    seq[0] = n - 1

            return stamp, raise_floor

        stamp1, raise_floor1 = make_clocked_stamp()
        writer1 = await open_writer(istore, spool_root, stamp1, raise_floor1)
        clock[0] = 1005.0
        writer1.append(stamp1(output_event('before-crash')))
        await writer1._write_control()
        # Simulate kill -9: drop writer from registry without calling end_run.
        writer1._open = False
        writer1._close_spool_handle()
        if writer1._worker is not None:
            writer1._worker.cancel()
        run_log.WRITERS.clear()

        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        after_crash = await reader.chapters()
        assert after_crash['completed'] is True
        assert len(after_crash['chapters']) == 1
        assert after_crash['chapters'][0]['outcome'] == 'interrupted'
        assert after_crash['chapters'][0]['endTime'] == 1005.0

        # Reopen 60s later: healed endTime must stay at 1005.0, not jump to 1065.0.
        clock[0] = 1065.0
        stamp2, raise_floor2 = make_clocked_stamp()
        writer2 = run_log.RunLogWriter(
            make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp2, raise_floor2, spool_root=spool_root
        )
        await writer2.open(trigger='manual', user=CLIENT, pipeline_hash='h2', trace_level=None)
        try:
            reopened = await reader.chapters()
            assert reopened['completed'] is False
            assert len(reopened['chapters']) == 2
            assert reopened['chapters'][0]['outcome'] == 'interrupted'
            assert reopened['chapters'][0]['endTime'] == 1005.0
            assert reopened['chapters'][1]['beginTime'] == 1065.0
            assert reopened['chapters'][1]['endTime'] is None
        finally:
            await writer2.end_run('ok')

    @pytest.mark.asyncio
    async def test_chapters_respects_closing_and_concurrently_opening_writer(self, istore, spool_root, monkeypatch):
        """chapters() does not synthesize interrupted while a writer is finishing end_run or opens mid-read."""
        import asyncio

        monkeypatch.setattr(run_log, 'WRITERS', {})
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        writer.append(stamp(output_event('closing-ok')))

        # Pause end_run mid-upload (after _open=False, before _write_control()).
        upload_started = asyncio.Event()
        release_upload = asyncio.Event()
        orig_drain = writer._drain_uploads

        async def paused_drain():
            upload_started.set()
            await release_upload.wait()
            return await orig_drain()

        writer._drain_uploads = paused_drain
        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)

        end_task = asyncio.create_task(writer.end_run('ok'))
        await upload_started.wait()
        try:
            during_close = await reader.chapters()
            assert during_close['completed'] is True
            assert during_close['chapters'][-1]['outcome'] == 'ok'
        finally:
            release_upload.set()
            await end_task

        # Concurrent open-and-close while chapters() reads the store must serialize via stream_lock,
        # never producing a torn snapshot that falsely synthesizes outcome='interrupted' for an ok run.
        writer2 = run_log.RunLogWriter(
            make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, stamp, raise_floor, spool_root=spool_root
        )
        read_started = asyncio.Event()
        release_read = asyncio.Event()
        orig_read = reader._store.read

        async def paused_read(path):
            read_started.set()
            await release_read.wait()
            return await orig_read(path)

        reader._store.read = paused_read
        chapters_task = asyncio.create_task(reader.chapters())
        await read_started.wait()
        open_and_close_task = asyncio.create_task(
            writer2.open(trigger='manual', user=CLIENT, pipeline_hash='h2', trace_level=None)
        )
        await asyncio.sleep(0)
        # stream_lock serializes writer2.open behind the in-flight fallback read.
        assert not open_and_close_task.done()
        release_read.set()
        before_open = await chapters_task
        assert before_open['completed'] is True
        assert all(ch['outcome'] == 'ok' for ch in before_open['chapters'])

        await open_and_close_task
        try:
            during_open = await reader.chapters()
            assert during_open['completed'] is False
            assert during_open['chapters'][-1]['endTime'] is None
            assert during_open['chapters'][-1]['outcome'] is None
        finally:
            await writer2.end_run('ok')

        after_close = await reader.chapters()
        assert after_close['completed'] is True
        assert after_close['chapters'][-1]['outcome'] == 'ok'
