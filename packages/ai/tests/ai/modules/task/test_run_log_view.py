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
What a served run-log record carries for the user reading it (F74, run_log_view).

The proof for the ``segment`` path is differential: segments written by the
real writer (several users' status records interleaved, deltas that do and
do not touch userId / advisoryUsage / tokens, keyframes whose status is
another user's) are fetched chunk by chunk through ``segment_raw`` with the
view, following the stored offsets as both clients do, and the SERVED chunks
decoded with the clients' own rule must equal ``reader_view`` applied to the
decoded stored segment, record for record. A segment with no other user's
stamp is served as stored, byte for byte, with nothing decoded.
"""

import asyncio
import json
import pathlib
import random
import shutil
import tempfile

import pytest

import ai.modules.task.run_log as run_log
import ai.modules.task.run_log_view as view_mod
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory import MemoryStore
from ai.modules.task.run_log_view import (
    SHARED_COUNT_FIELDS,
    VIEW_FULL,
    VIEW_OWN_LINES,
    reader_view,
    reader_view_body,
    reader_view_segment,
    visible_line,
)
from rocketride._log_codec import DELTA_KEY, SegmentDecoder, shallow_delta

from .test_run_log import (
    KIND,
    OWNER,
    PROJECT,
    SOURCE,
    flow_op,
    make_file_store,
    make_stamp,
    open_writer,
    output_event,
    status_event,
)

USERS = ('alice', 'bob', 'carol')

#: Every reader a test serves: each user, and a request with no user
READERS = (*USERS, '')


# =============================================================================
# FIXTURES AND HELPERS
# =============================================================================


@pytest.fixture
def istore():
    # In memory: on disk the store took most of the generated cases' time, and what is tested is the view of a
    # segment's bytes, not where they are stored (TestSegmentAsStored keeps the store on disk)
    return MemoryStore()


@pytest.fixture
def spool_root():
    temp_path = tempfile.mkdtemp()
    yield temp_path
    shutil.rmtree(temp_path, ignore_errors=True)


class ClientCopy:
    """One client's copy of one segment, fed chunk by chunk with the clients' own decode rule (log_stream._read_segment)."""

    def __init__(self) -> None:
        self.decoder = SegmentDecoder()
        self.keyframe = None
        self.events = []

    def feed(self, data: str) -> None:
        for line in data.split('\n'):
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get('type') == 'keyframe':
                self.keyframe = msg
                self.decoder.seed(msg)
                continue
            self.events.append(self.decoder.decode(msg))


def decode_stored(raw: bytes) -> ClientCopy:
    """The stored segment decoded whole (what ``read`` and the server hold)."""
    copy = ClientCopy()
    copy.feed(raw.decode('utf-8'))
    return copy


def figures(rng: random.Random) -> dict:
    """A control's own figures: measured usage, tokens and some counts."""
    body = {
        'advisoryUsage': {
            f'model-{n}': {'in': rng.randint(0, 900), 'out': rng.randint(0, 900)} for n in range(rng.randint(1, 3))
        },
        'tokens': {'input': rng.randint(0, 5000), 'output': rng.randint(0, 5000)},
    }
    for name in rng.sample(SHARED_COUNT_FIELDS, rng.randint(1, 5)):
        body[name] = rng.randint(0, 100)
    return body


def next_status(rng: random.Random, prev: dict, shared_mode: str) -> dict:
    """The next status a continuum records: a new control's copy, or the previous one with a few fields changed."""
    roll = rng.random()
    if not prev or roll < 0.35:
        # Another control's copy: maybe another user, maybe nobody (a run with no caller)
        owner = rng.choice([*USERS, None])
        body = {'state': rng.randint(0, 5), 'pipelineId': 'p1', **figures(rng)}
        if owner is not None:
            body['userId'] = owner
        if shared_mode == 'always' or (shared_mode == 'mixed' and rng.random() < 0.5):
            body['shared'] = True
        return body
    body = dict(prev)
    if roll < 0.55:
        # A delta that touches none of the per-control figures
        body['state'] = rng.randint(0, 5)
    elif roll < 0.7:
        body['advisoryUsage'] = figures(rng)['advisoryUsage']
    elif roll < 0.8:
        body['tokens'] = dict(body.get('tokens') or {}, output=rng.randint(0, 5000))
    elif roll < 0.88:
        # The user changes while the figures stay (a delta of userId alone)
        owner = rng.choice([*USERS, None])
        if owner is None:
            body.pop('userId', None)
        else:
            body['userId'] = owner
    elif roll < 0.94:
        body.pop(rng.choice(['advisoryUsage', 'tokens', 'state']), None)
    else:
        body['shared'] = True
    return body


async def write_case(istore, spool_root, monkeypatch, seed: int):
    """One generated stream written by the real writer; returns (reader, segment ids)."""
    rng = random.Random(seed)
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', rng.choice([400, 900, 2000, 6000]))
    monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0)
    shared_mode = rng.choice(['never', 'always', 'mixed'])
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    status: dict = {}
    pid = 0
    open_pids = []
    for _ in range(rng.randint(10, 60)):
        roll = rng.random()
        if roll < 0.55:
            status = next_status(rng, status, shared_mode)
            writer.append(stamp(status_event(**status)))
        elif roll < 0.8:
            # Trace frames, so leave deltas live in the segments too
            if open_pids and rng.random() < 0.5:
                closing = open_pids.pop()
                writer.append(
                    stamp(flow_op('leave', pid=closing, data={'k': rng.randint(0, 9), 'v': 'x' * rng.randint(0, 30)}))
                )
                writer.append(stamp(flow_op('end', pid=closing)))
            else:
                pid += 1
                open_pids.append(pid)
                writer.append(stamp(flow_op('begin', pid=pid)))
                writer.append(
                    stamp(flow_op('enter', pid=pid, data={'k': rng.randint(0, 9), 'v': 'y' * rng.randint(0, 30)}))
                )
        else:
            writer.append(stamp(output_event('line-' + 'z' * rng.randint(0, 80))))
    await writer._drain_uploads()
    await writer.end_run('ok')
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    seg_ids = [seg['id'] for seg in (await reader.chapters())['segments']]
    # Each segment read from the store once; every chunk request then slices the same stored bytes
    stored = {seg_id: await reader._segment_bytes(seg_id) for seg_id in seg_ids}

    async def stored_segment(seg_id):
        return stored[seg_id]

    reader._segment_bytes = stored_segment
    return reader, seg_ids, rng


async def walk(
    reader, seg_id: int, reader_user: str, max_bytes: int, copy: ClientCopy, offset: int = 0, view: str = VIEW_FULL
):
    """Fetch a segment from ``offset`` as both clients do (offset = nextOffset until final); returns the offsets."""
    offsets = []
    while True:
        chunk = await reader.segment_raw(
            seg_id,
            offset=offset,
            max_bytes=max_bytes,
            view=lambda raw, start, end: reader_view_segment(raw, start, end, reader_user, view=view),
        )
        offsets.append((chunk['offset'], chunk['nextOffset']))
        if chunk['data']:
            copy.feed(chunk['data'])
        if chunk['final'] or chunk['nextOffset'] is None:
            return offsets, chunk['size']
        offset = chunk['nextOffset']


async def stored_offsets(reader, seg_id: int, max_bytes: int):
    """The offsets a walk with no view follows."""
    offsets = []
    offset = 0
    while True:
        chunk = await reader.segment_raw(seg_id, offset=offset, max_bytes=max_bytes)
        offsets.append((chunk['offset'], chunk['nextOffset']))
        if chunk['final'] or chunk['nextOffset'] is None:
            return offsets
        offset = chunk['nextOffset']


def stored_line_ends(raw: bytes):
    """Every line boundary in a stored segment (a size the active segment could have had)."""
    return [i + 1 for i, byte in enumerate(raw) if byte == 0x0A]


# =============================================================================
# THE BODY RULE
# =============================================================================


class TestReaderViewBody:
    def test_the_owner_is_served_its_record_as_it_is(self):
        body = {'userId': 'alice', 'shared': True, 'advisoryUsage': {'m': 1}, 'tokens': {'input': 3}, 'totalCount': 2}
        assert reader_view_body(body, 'alice') is body

    def test_another_users_record_loses_its_measured_usage_always(self):
        body = {'userId': 'alice', 'advisoryUsage': {'m': 1}, 'tokens': {'input': 3}, 'totalCount': 2, 'state': 1}
        assert reader_view_body(body, 'bob') == {'userId': 'alice', 'tokens': {'input': 3}, 'totalCount': 2, 'state': 1}

    def test_a_shared_engines_record_loses_its_counts_and_tokens_too(self):
        body = {'userId': 'alice', 'shared': True, 'advisoryUsage': {'m': 1}, 'tokens': {'input': 3}, 'state': 1}
        body.update({name: 1 for name in SHARED_COUNT_FIELDS})
        assert reader_view_body(body, 'bob') == {'userId': 'alice', 'shared': True, 'state': 1}

    def test_an_old_record_without_the_stamp_keeps_its_counts_and_tokens(self):
        # Written before the additive ``shared`` stamp: nothing tells a shared engine's counts from a run's own
        body = {'userId': 'alice', 'tokens': {'input': 3}, 'totalCount': 2, 'completedCount': 1}
        assert reader_view_body(body, 'bob') is body

    def test_a_record_with_no_stamped_user_passes(self):
        body = {'advisoryUsage': {'m': 1}, 'shared': True, 'tokens': {'input': 3}}
        assert reader_view_body(body, 'bob') is body

    def test_a_request_with_no_user_gets_no_users_figures(self):
        body = {'userId': 'alice', 'advisoryUsage': {'m': 1}}
        assert reader_view_body(body, '') == {'userId': 'alice'}

    def test_only_a_status_event_is_viewed(self):
        other = {'event': 'output', 'body': {'userId': 'alice', 'advisoryUsage': {'m': 1}}}
        assert reader_view(other, 'bob', view=VIEW_FULL) is other
        status = {'event': 'apaevt_status_update', 'body': {'userId': 'alice', 'advisoryUsage': {'m': 1}}}
        assert reader_view(status, 'bob', view=VIEW_FULL) == {
            'event': 'apaevt_status_update',
            'body': {'userId': 'alice'},
        }
        assert reader_view(status, 'alice', view=VIEW_FULL) is status


# =============================================================================
# THE SEGMENT PATH: DIFFERENTIAL
# =============================================================================


class TestSegmentDifferential:
    @pytest.mark.asyncio
    @pytest.mark.parametrize('seed', range(300))
    async def test_served_chunks_decode_to_the_viewed_records(self, istore, spool_root, monkeypatch, seed):
        reader, seg_ids, rng = await write_case(istore, spool_root, monkeypatch, seed)
        assert seg_ids
        for seg_id in seg_ids:
            raw = await reader._segment_bytes(seg_id)
            stored = decode_stored(raw)
            for reader_user in READERS:
                max_bytes = rng.choice([64, 150, 400, 1200, 0])
                served = ClientCopy()
                offsets, _ = await walk(reader, seg_id, reader_user, max_bytes, served)

                # Record for record: what the client decodes from the served chunks is the viewed stored record
                assert len(served.events) == len(stored.events)
                assert served.events == [reader_view(event, reader_user, view=VIEW_FULL) for event in stored.events]
                assert (served.keyframe or {}).get('status') == reader_view_body(
                    (stored.keyframe or {}).get('status'), reader_user
                )
                # The client follows the stored offsets
                assert offsets == await stored_offsets(reader, seg_id, max_bytes)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('seed', range(0, 300, 5))
    async def test_a_growing_segment_read_in_two_requests_decodes_the_same(self, istore, spool_root, monkeypatch, seed):
        # The active segment is served up to its current length; the client resumes from that size later with
        # the same decoder. Model it: the first read sees the stored segment cut at a line boundary.
        reader, seg_ids, rng = await write_case(istore, spool_root, monkeypatch, seed)
        seg_id = seg_ids[-1]
        raw = await reader._segment_bytes(seg_id)
        stored = decode_stored(raw)
        cut = rng.choice(stored_line_ends(raw))
        real = reader._segment_bytes
        for reader_user in READERS:
            served = ClientCopy()

            async def grown_so_far(_seg_id):
                return raw[:cut]

            reader._segment_bytes = grown_so_far
            _, size = await walk(reader, seg_id, reader_user, 200, served)
            assert size == cut
            reader._segment_bytes = real
            await walk(reader, seg_id, reader_user, 200, served, offset=size)
            assert served.events == [reader_view(event, reader_user, view=VIEW_FULL) for event in stored.events]

    @pytest.mark.asyncio
    async def test_a_multi_chunk_segment_walks_to_the_same_record_count(self, istore, spool_root, monkeypatch):
        # The offset arithmetic both clients follow (nextOffset until final), over many chunks of one segment
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 1 << 20)
        monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for i in range(120):
            user = USERS[i % 3]
            writer.append(
                stamp(status_event(userId=user, shared=True, state=i, advisoryUsage={'m': i}, tokens={'input': i}))
            )
            writer.append(stamp(output_event(f'line-{i}')))
        await writer._drain_uploads()
        await writer.end_run('ok')
        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        raw = await reader._segment_bytes(0)
        stored = decode_stored(raw)
        served = ClientCopy()
        offsets, _ = await walk(reader, 0, 'bob', 300, served)
        assert len(offsets) > 20
        assert len(served.events) == len(stored.events) == len(raw.splitlines()) - 1
        bobs = [e['body'] for e in served.events if e.get('event') == 'apaevt_status_update']
        assert all(('advisoryUsage' in b) == (b['userId'] == 'bob') for b in bobs)
        assert all(('tokens' in b) == (b['userId'] == 'bob') for b in bobs)


# =============================================================================
# THE SEGMENT PATH: STORED BYTES WHEN NOTHING IS ANOTHER USER'S
# =============================================================================


class TestSegmentAsStored:
    @pytest.fixture
    def istore(self, tmp_path):
        """The store on disk, for this class only."""
        return FilesystemStore(f'filesystem://{tmp_path}')

    async def _stream(self, istore, spool_root, monkeypatch, user_id):
        monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 700)
        monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        for i in range(40):
            fields = {'state': i % 3, 'advisoryUsage': {'m': i}, 'tokens': {'input': i}, 'totalCount': i}
            if user_id is not None:
                fields['userId'] = user_id
            writer.append(stamp(status_event(**fields)))
            writer.append(stamp(output_event(f'line-{i}')))
        await writer._drain_uploads()
        await writer.end_run('ok')
        return run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'user_id', ['alice', None, ''], ids=['the-readers-own', 'no-stamped-user', 'an-empty-stamp-with-no-caller']
    )
    async def test_the_stored_bytes_are_served_with_nothing_decoded(self, istore, spool_root, monkeypatch, user_id):
        reader = await self._stream(istore, spool_root, monkeypatch, user_id)

        class NoDecode:
            def __init__(self):
                raise AssertionError('a segment with no other user in it must not be decoded')

        monkeypatch.setattr(view_mod, 'SegmentDecoder', NoDecode)
        seg_ids = [seg['id'] for seg in (await reader.chapters())['segments']]
        assert len(seg_ids) > 1
        for seg_id in seg_ids:
            raw = await reader._segment_bytes(seg_id)
            offset = 0
            served = b''
            while True:
                chunk = await reader.segment_raw(
                    seg_id,
                    offset=offset,
                    max_bytes=180,
                    view=lambda r, s, e: reader_view_segment(r, s, e, 'alice', view=VIEW_FULL),
                )
                assert chunk['data'].encode('utf-8') == raw[offset : chunk['nextOffset'] or len(raw)]
                served += chunk['data'].encode('utf-8')
                if chunk['final']:
                    break
                offset = chunk['nextOffset']
            assert served == raw

    @pytest.mark.asyncio
    async def test_the_decoded_path_serves_the_same_bytes_for_the_readers_own_records(
        self, istore, spool_root, monkeypatch
    ):
        # A growing segment can be read once as stored and later through the decode; the two must agree on
        # what the client already holds, so the decode serves a reader's own records byte for byte too
        reader = await self._stream(istore, spool_root, monkeypatch, 'alice')
        raw = await reader._segment_bytes(0)
        monkeypatch.setattr(view_mod, '_stamped_users', lambda data: {'someone-else'})
        assert reader_view_segment(raw, 0, len(raw), 'alice', view=VIEW_FULL) == raw.decode('utf-8')


# =============================================================================
# WHICH LINES ARE SERVED: THE READER'S VIEW (visibility first)
# =============================================================================


def own_lines(events, reader_user):
    """The stored records an own-lines reader is served: those stamped with their user id, as reader_view serves them."""
    served = (reader_view(event, reader_user, view=VIEW_OWN_LINES) for event in events)
    return [event for event in served if event is not None]


async def write_mixed_case(istore, spool_root, monkeypatch, seed: int):
    """A team stream several callers write: status, trace frames and console lines, some with no user stamped.

    Trace slots are drawn from a small set, so two callers' frames share a slot and a leave's stored delta can
    be against another caller's enter (what an own-lines reader never holds).
    """
    rng = random.Random(seed)
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', rng.choice([500, 1200, 4000]))
    monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0)
    stamp, raise_floor, _ = make_stamp()
    writer = await open_writer(istore, spool_root, stamp, raise_floor)
    status: dict = {}
    open_frames = []
    for _ in range(rng.randint(20, 70)):
        roll = rng.random()
        user = rng.choice([*USERS, None])
        if roll < 0.4:
            status = next_status(rng, status, 'mixed')
            writer.append(stamp(status_event(**status)))
        elif roll < 0.8:
            if open_frames and rng.random() < 0.5:
                pid, owner = open_frames.pop(rng.randrange(len(open_frames)))
                event = flow_op('leave', pid=pid, data={'k': rng.randint(0, 9), 'v': 'x' * rng.randint(0, 20)})
            else:
                pid, owner = rng.randint(1, 3), user
                open_frames.append((pid, owner))
                event = flow_op('enter', pid=pid, data={'k': rng.randint(0, 9), 'v': 'y' * rng.randint(0, 20)})
            if owner is not None:
                event['body']['userId'] = owner
            writer.append(stamp(event))
        else:
            event = output_event('line-' + 'z' * rng.randint(0, 40))
            if user is not None:
                event['body']['userId'] = user
            writer.append(stamp(event))
    await writer._drain_uploads()
    await writer.end_run('ok')
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
    seg_ids = [seg['id'] for seg in (await reader.chapters())['segments']]
    return reader, seg_ids, rng


class TestVisibleLine:
    def test_the_full_view_sees_every_line(self):
        for record in ({'event': 'output', 'body': {'userId': 'alice'}}, {'type': 'keyframe'}, None, {}):
            assert visible_line(record, 'bob', VIEW_FULL)

    def test_an_own_lines_reader_sees_only_lines_stamped_with_their_user(self):
        assert visible_line({'event': 'output', 'body': {'userId': 'bob'}}, 'bob', VIEW_OWN_LINES)
        assert not visible_line({'event': 'output', 'body': {'userId': 'alice'}}, 'bob', VIEW_OWN_LINES)

    def test_a_line_without_a_user_is_never_served_to_an_own_lines_reader(self):
        for record in ({'event': 'output', 'body': {}}, {'event': 'output', 'body': {'userId': ''}}, None):
            assert not visible_line(record, 'bob', VIEW_OWN_LINES)
        # A keyframe carries no user of its own: the other callers' console and frames ride it
        assert not visible_line({'type': 'keyframe', 'status': {'userId': 'bob'}}, 'bob', VIEW_OWN_LINES)
        # A request with no user is no one's own
        assert not visible_line({'event': 'output', 'body': {'userId': ''}}, '', VIEW_OWN_LINES)

    def test_the_read_path_drops_what_the_reader_may_not_see_before_anything_else(self):
        mine = {'event': 'apaevt_status_update', 'body': {'userId': 'bob', 'advisoryUsage': {'m': 1}}}
        theirs = {'event': 'apaevt_status_update', 'body': {'userId': 'alice', 'advisoryUsage': {'m': 2}}}
        unstamped = {'event': 'output', 'body': {'output': 'old line'}}
        assert reader_view(mine, 'bob', view=VIEW_OWN_LINES) is mine
        assert reader_view(theirs, 'bob', view=VIEW_OWN_LINES) is None
        assert reader_view(unstamped, 'bob', view=VIEW_OWN_LINES) is None
        # The full view keeps every record, another user's figures removed as before
        assert reader_view(theirs, 'bob', view=VIEW_FULL) == {
            'event': 'apaevt_status_update',
            'body': {'userId': 'alice'},
        }
        assert reader_view(unstamped, 'bob', view=VIEW_FULL) is unstamped


class TestSegmentOwnLines:
    @pytest.mark.asyncio
    @pytest.mark.parametrize('seed', range(120))
    async def test_served_chunks_decode_to_the_readers_own_records(self, istore, spool_root, monkeypatch, seed):
        """Differential: an own-lines reader's chunks decode, with the clients' rule, to exactly their records."""
        reader, seg_ids, rng = await write_mixed_case(istore, spool_root, monkeypatch, seed)
        for seg_id in seg_ids:
            raw = await reader._segment_bytes(seg_id)
            stored = decode_stored(raw)
            for reader_user in USERS:
                max_bytes = rng.choice([64, 150, 400, 1200, 0])
                served = ClientCopy()
                offsets, _ = await walk(reader, seg_id, reader_user, max_bytes, served, view=VIEW_OWN_LINES)

                assert served.events == own_lines(stored.events, reader_user)
                assert all(event['body'].get('userId') == reader_user for event in served.events)
                # No keyframe (the other callers' console and frames ride it) and the stored offsets followed
                assert served.keyframe is None
                assert offsets == await stored_offsets(reader, seg_id, max_bytes)

    @pytest.mark.asyncio
    async def test_a_leave_whose_delta_base_was_left_out_is_served_whole(self, istore, spool_root, monkeypatch):
        """Two callers' frames on one slot: bob's leave is stored as a delta against alice's enter, bob gets it whole."""
        monkeypatch.setattr(run_log, 'CONST_LOG_STATUS_SAMPLE_SECONDS', 0)
        stamp, raise_floor, _ = make_stamp()
        writer = await open_writer(istore, spool_root, stamp, raise_floor)
        # Bob's enter holds a field his leave drops; the leave's stored delta is against alice's enter, which
        # never held it, so bob's client would keep it from his own enter
        frames = (
            ('bob', 'enter', {'v': 'b', 'gone': 1}),
            ('alice', 'enter', {'v': 'a'}),
            ('bob', 'leave', {'v': 'b2'}),
        )
        for user, op, data in frames:
            event = flow_op(op, pid=1, data=data)
            event['body']['userId'] = user
            writer.append(stamp(event))
        await writer._drain_uploads()
        await writer.end_run('ok')
        reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)
        raw = await reader._segment_bytes(0)
        stored = decode_stored(raw)
        lines = [json.loads(line) for line in raw.decode('utf-8').splitlines()]
        (leave,) = [line for line in lines if (line.get('body') or {}).get('op') == 'leave']
        assert DELTA_KEY in leave['body']['trace']['data']

        served = ClientCopy()
        await walk(reader, 0, 'bob', 0, served, view=VIEW_OWN_LINES)

        assert served.events == own_lines(stored.events, 'bob')
        assert [event['body']['trace']['data'] for event in served.events] == [{'v': 'b', 'gone': 1}, {'v': 'b2'}]

    @pytest.mark.asyncio
    async def test_the_stored_bytes_path_never_serves_an_unstamped_line_to_an_own_lines_reader(
        self, istore, spool_root, monkeypatch
    ):
        """Every stamp is the reader's, but the console lines carry none: they and the keyframe are left out."""
        reader = await TestSegmentAsStored()._stream(istore, spool_root, monkeypatch, 'alice')
        for seg in (await reader.chapters())['segments']:
            raw = await reader._segment_bytes(seg['id'])
            stored = decode_stored(raw)
            served = ClientCopy()
            await walk(reader, seg['id'], 'alice', 180, served, view=VIEW_OWN_LINES)

            assert served.keyframe is None
            assert served.events == [event for event in stored.events if event.get('event') == 'apaevt_status_update']
            assert all(event['body'].get('userId') == 'alice' for event in served.events)
            # The full view of the same reader is still the stored bytes
            assert reader_view_segment(raw, 0, len(raw), 'alice', view=VIEW_FULL) == raw.decode('utf-8')

    @pytest.mark.asyncio
    async def test_a_reader_with_no_line_in_the_segment_is_served_nothing(self, istore, spool_root, monkeypatch):
        reader = await TestSegmentAsStored()._stream(istore, spool_root, monkeypatch, 'alice')
        raw = await reader._segment_bytes(0)
        assert reader_view_segment(raw, 0, len(raw), 'bob', view=VIEW_OWN_LINES) == ''


# =============================================================================
# COST
# =============================================================================


class TestSegmentCost:
    def test_a_request_decodes_its_own_segment_up_to_its_chunk_and_no_further(self, monkeypatch):
        lines = [json.dumps({'type': 'keyframe', 'status': {}}) + '\n']
        for i in range(50):
            body = {'userId': USERS[i % 2], 'advisoryUsage': {'m': i}, 'logSeq': i}
            lines.append(json.dumps({'event': 'apaevt_status_update', 'body': body}, separators=(',', ':')) + '\n')
        raw = ''.join(lines).encode('utf-8')
        end = sum(len(line) for line in lines[:20])
        decoded = []

        class Counting(SegmentDecoder):
            def seed(self, keyframe):
                decoded.append(keyframe)
                return super().seed(keyframe)

            def decode(self, msg):
                decoded.append(msg)
                return super().decode(msg)

        monkeypatch.setattr(view_mod, 'SegmentDecoder', Counting)
        reader_view_segment(raw, sum(len(line) for line in lines[:10]), end, 'bob', view=VIEW_FULL)
        # One pass over the segment from its start to the chunk's end: each line decoded once, nothing after
        assert len(decoded) == 20


# =============================================================================
# THE SAME THROUGH THE TYPESCRIPT CLIENT'S DECODER
# =============================================================================

#: Read by the TypeScript client's test (tests/log-segment-view.test.ts), which decodes the served chunks with the
#: real SegmentDecoder; pinned here to what the view serves today
CLIENT_FIXTURE = pathlib.Path(__file__).parents[5] / 'client-typescript' / 'tests' / 'fixtures' / 'segment-view.json'


def fixture_segment(rng: random.Random) -> bytes:
    """One stored segment encoded as the writer encodes it (keyframe base, status deltas against the previous status)."""
    # The keyframe's base is a stamped user's status (an empty one is the writer-based differential's)
    keyframe_status = {**next_status(rng, {}, 'mixed'), 'userId': rng.choice(USERS)}
    lines = [{'type': 'keyframe', 'ver': 2, 'status': keyframe_status, 'openFrames': [], 'closedRecent': []}]
    prev = keyframe_status or None
    for seq in range(1, rng.randint(10, 15)):
        stamps = {'logSeq': seq, 'eventTime': float(seq)}
        if rng.random() < 0.7:
            body = {
                **next_status(rng, {key: value for key, value in (prev or {}).items() if key not in stamps}, 'mixed'),
                **stamps,
            }
            written = body if prev is None else {DELTA_KEY: shallow_delta(prev, body)}
            prev = body
            lines.append({'type': 'event', 'event': 'apaevt_status_update', 'body': written})
        else:
            lines.append(
                {'type': 'event', 'event': 'output', 'body': {'category': 'console', 'output': f'line-{seq}', **stamps}}
            )
    return b''.join(json.dumps(line, separators=(',', ':')).encode('utf-8') + b'\n' for line in lines)


async def build_client_fixture() -> dict:
    """The fixture: stored segments, and per reader the chunks served (stored offsets, 160-byte ceiling) and the records expected."""
    rng = random.Random(74)
    cases = []
    for _ in range(2):
        raw = fixture_segment(rng)

        class OneSegment:
            async def _segment_bytes(self, seg_id):
                return raw

        stored = decode_stored(raw)
        readers = {}
        for reader_user in READERS:
            served = []
            offset = 0
            while True:
                chunk = await run_log.RunLogReader.segment_raw(
                    OneSegment(),
                    0,
                    offset=offset,
                    max_bytes=160,
                    view=lambda r, s, e, u=reader_user: reader_view_segment(r, s, e, u, view=VIEW_FULL),
                )
                served.append(chunk['data'])
                if chunk['final']:
                    break
                offset = chunk['nextOffset']
            readers[reader_user or '(none)'] = {
                'served': served,
                'keyframeStatus': reader_view_body((stored.keyframe or {}).get('status'), reader_user),
                'events': [reader_view(event, reader_user, view=VIEW_FULL) for event in stored.events],
            }
        cases.append({'stored': raw.decode('utf-8'), 'readers': readers})
    return {'cases': cases}


def test_the_typescript_clients_fixture_is_what_the_view_serves():
    built = asyncio.run(build_client_fixture())
    if not CLIENT_FIXTURE.exists():
        # Regenerate by deleting the file: it is written here, and the run fails until it is committed
        CLIENT_FIXTURE.write_text(
            json.dumps(built, separators=(',', ':'), ensure_ascii=False) + '\n', encoding='utf-8', newline='\n'
        )
        pytest.fail(f'{CLIENT_FIXTURE.name} was missing and has been written; commit it')
    assert json.loads(CLIENT_FIXTURE.read_text(encoding='utf-8')) == built
    # And the served chunks decode, with this client's rule, to the expected records
    for case in built['cases']:
        for expected in case['readers'].values():
            copy = ClientCopy()
            for data in expected['served']:
                copy.feed(data)
            assert copy.events == expected['events']
            assert (copy.keyframe or {}).get('status') == expected['keyframeStatus']


def test_stamped_users_dedups_and_caches_across_chunks(monkeypatch):
    """Regression R14-C07-05-b2: _stamped_users deduplicates repeated userIds before
    json.loads, and reader_view_segment caches the full segment's stamped-user set
    by content digest so multi-chunk single-user reads scan once instead of O(K^2).
    """
    from ai.modules.task import run_log_view as view_mod

    # 1. Deduplication: 500 identical userIds -> 1 json.loads call
    one_line = b'{"type":"event","event":"apaevt_flow","body":{"userId":"alice","x":"' + b'a' * 120 + b'"}}\n'
    raw_single = one_line * 500  # > 64 KiB
    assert len(raw_single) > view_mod._STAMPED_USERS_CACHE_MIN_BYTES

    with view_mod._STAMPED_USERS_LOCK:
        view_mod._STAMPED_USERS_CACHE.clear()

    loads_calls = 0
    real_loads = view_mod.json.loads

    def counting_loads(*args, **kwargs):
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(*args, **kwargs)

    stamped_calls = 0
    real_stamped = view_mod._stamped_users

    def counting_stamped(data: bytes) -> set:
        nonlocal stamped_calls
        stamped_calls += 1
        return real_stamped(data)

    monkeypatch.setattr(view_mod.json, 'loads', counting_loads)
    monkeypatch.setattr(view_mod, '_stamped_users', counting_stamped)

    # Fetch 10 chunks across the single-user segment -> _stamped_users runs ONCE and json.loads runs ONCE
    step = len(one_line) * 50
    for i in range(10):
        start = i * step
        end = start + step
        chunk = reader_view_segment(raw_single, start, end, 'alice', view=VIEW_FULL)
        assert chunk == raw_single[start:end].decode('utf-8')

    assert stamped_calls == 1
    assert loads_calls == 1

    # 2. Multi-user segment: a second user at the end still allows early single-user chunks to fast-path
    #    and still strips/filters once the second user appears.
    bob_status = (
        b'{"type":"event","event":"apaevt_status_update","body":{"userId":"bob","shared":true,"totalCount":5}}\n'
    )
    raw_mixed = one_line * 500 + bob_status
    chunk_early = reader_view_segment(raw_mixed, 0, step, 'alice', view=VIEW_FULL)
    assert chunk_early == raw_mixed[0:step].decode('utf-8')
    chunk_tail = reader_view_segment(raw_mixed, len(one_line) * 500, len(raw_mixed), 'alice', view=VIEW_FULL)
    parsed_tail = real_loads(chunk_tail)
    assert 'totalCount' not in parsed_tail['body']
