# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Node-behavior test: frame_grabber numbers frames within the object (#1963).

One object can carry several video streams, and each video's frame positions start at
zero. Naming frames by that position made the second video repeat the first one's chunk
ids and names — and when both videos share a parent, the derived stems match too, so
nothing told them apart.

Drives ``_frame_callback`` directly: that is where a decoded frame enters the node, and
it keeps the test clear of ffmpeg. The extractor's own side of #1963 — a restart handing
over stale frame info — is covered in ``packages/ai/tests/ai/common/avi/test_frame.py``.
"""

import json
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib import AVI_ACTION
from rocketlib import engine as rocketlib_engine
from ai.common.avi.descriptor import description_to_payload

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

import frame_grabber.IInstance as frame_grabber_module  # noqa: E402
from frame_grabber.IInstance import IInstance  # noqa: E402


def _png(width=2, height=1):
    """A structurally valid PNG, so the node's best-effort dimension read succeeds."""

    def chunk(tag, payload):
        body = tag + payload
        return struct.pack('>I', len(payload)) + body + struct.pack('>I', zlib.crc32(body))

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    raw = b''.join(b'\x00' + b'\x00' * 3 * width for _ in range(height))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


class _Obj:
    """Minimal currentObject: what DocMetadata reads off the instance context."""

    objectId = 'v1'
    parent = '/inbox/clip.mp4'
    # the real currentObject's own attribute, and what names a derived frame now that
    # no descriptor carries the object's path
    path = '/inbox/clip.mp4'
    permissionId = 0
    componentId = 'comp-test'
    hasName = False
    name = None
    path = '/inbox/clip.mp4'


class _Capture:
    """Stand-in for the engine binding (``self.instance``)."""

    def __init__(self, listeners=('documents', 'image')):
        self.docs = []
        self.images = []
        self.tables = []
        self._listeners = listeners
        self.currentObject = _Obj()

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        return lane in self._listeners

    def writeDocuments(self, documents):  # noqa: N802 (engine method name)
        self.docs.extend(documents)

    def writeImage(self, action, mime, buffer=None):  # noqa: N802 (engine method name)
        self.images.append((action, mime, buffer))

    def writeTable(self, table):  # noqa: N802 (engine method name)
        self.tables.append(table)


class _Endpoint:
    """Stand-in for ``IEndpoint``: DocMetadata reads the node id off jobConfig."""

    def __init__(self):
        self.endpoint = SimpleNamespace(jobConfig={'nodeId': 'test-node'})


def _descriptor():
    """A video descriptor whose stem is the same for every stream of this object."""
    return description_to_payload(
        source_mime='video/mp4',
        size=1024,
        stream_index=0,
    )


def _instance(listeners=('documents', 'image')):
    """A frame_grabber node wired to capture what it emits."""
    inst = IInstance()
    inst.instance = _Capture(listeners)
    inst.IEndpoint = _Endpoint()
    inst._watermark = False
    inst._source_descriptor = _descriptor()
    inst.open(None)
    return inst


def _begin_names(inst):
    """The `name` each image BEGIN enrichment carries, in order."""
    names = []
    for action, _mime, buffer in inst.instance.images:
        if action == AVI_ACTION.BEGIN and buffer:
            # the name sits in the descriptor's metadata, which the producer now sends whole
            names.append(json.loads(bytes(buffer).decode('utf-8')).get('name'))
    return names


def test_two_videos_in_one_object_do_not_repeat_chunk_ids():
    """Both videos report frames 0 and 1; the object must still see four chunks."""
    inst = _instance()

    for frame_number in (0, 1):  # first video
        inst._frame_callback(_png(), frame_number, frame_number / 30.0)
    for frame_number in (0, 1):  # second video, positions start again
        inst._frame_callback(_png(), frame_number, frame_number / 30.0)

    assert [doc.metadata.chunkId for doc in inst.instance.docs] == [0, 1, 2, 3]


def test_two_videos_in_one_object_do_not_repeat_names():
    """The stems match when both streams share a parent, so the index has to differ."""
    inst = _instance()

    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)
    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)

    names = [doc.metadata.name for doc in inst.instance.docs]
    assert names == ['clip.frame0.png', 'clip.frame1.png', 'clip.frame2.png', 'clip.frame3.png']
    assert len(set(names)) == 4, 'a name identifies one frame of the object'


def test_the_image_lane_is_named_the_same_way():
    """Both lanes label the frame, and they must agree."""
    inst = _instance()

    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)
    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)

    assert _begin_names(inst) == [doc.metadata.name for doc in inst.instance.docs]


def test_the_table_lane_numbers_frames_the_same_way():
    """One table covers the whole object, so its Frame column must too.

    Per-video positions put a row 0 and a row 1 in the table twice over, and the table
    is the one output a person reads directly — the duplicate rows are visible and
    nothing in them says which video they came from.
    """
    # Two videos of one object, each reporting positions 0 and 1
    inst = _instance(listeners=('table',))

    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)
    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)

    assert [row[0] for row in inst._start_times] == [0, 1, 2, 3]

    # The object's flush tables them once
    inst.flush()
    assert len(inst.instance.tables) == 1, 'the table is emitted once, as the object is flushed'


def _frames(table: str) -> list:
    """The Frame column of a markdown table the node wrote."""
    return [line.split('|')[1].strip() for line in table.splitlines()[2:]]


def test_each_flush_tables_only_the_frames_since_the_previous_one():
    """Two flushes in a row write one table; frames after them make a second, their numbers running on."""
    inst = _instance(listeners=('table',))

    # The first flush tables the first two frames; the second has nothing new
    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)
    inst.flush()
    inst.flush()
    assert len(inst.instance.tables) == 1

    # A later frame is its own table, its number following the first table's
    inst._frame_callback(_png(), 2, 0.0)
    inst.flush()
    assert [_frames(table) for table in inst.instance.tables] == [['0', '1'], ['2']]


def test_close_writes_no_table():
    """A close releases: after a flush nothing is left, and frames that came after the flush are reported, not tabled."""
    # A flushed object: close has nothing left to write
    inst = _instance(listeners=('table',))
    inst._frame_callback(_png(), 0, 0.0)
    inst.flush()
    inst.close()
    assert len(inst.instance.tables) == 1

    # A frame extracted after the last flush (its stream ended only in close) is dropped from the table
    inst.open(None)
    inst._frame_callback(_png(), 0, 0.0)
    inst.close()
    assert len(inst.instance.tables) == 1 and inst._start_times == []


class _Reader:
    """Stand-in for the frame extractor: a video stream yields its one frame when it ends, as ffmpeg's does."""

    def __init__(self, inst):
        """Feed frames back to ``inst``, as the extractor's callback does.

        Args:
            inst: The frame_grabber node.
        """
        self._inst = inst

    def writeAVI(self, action, mime, buffer):  # noqa: N802 (extractor method name)
        """Hand back one frame when the stream ends; take everything else silently.

        Args:
            action: The AVI action.
            mime: The stream's MIME type.
            buffer: The payload.
        """
        # ffmpeg sees end of input at END and flushes the frame it decoded
        if action == AVI_ACTION.END:
            self._inst._frame_callback(_png(), 0, 0.0)


def _unended_video(inst, data: bytes, size: int) -> None:
    """A video stream declaring ``size`` bytes that carries ``data`` and whose producer sends no END.

    Args:
        inst: The frame_grabber node.
        data: The bytes the stream carries.
        size: The byte count its BEGIN declares.
    """
    # The BEGIN carries the engine's stream descriptor with the declared size; then the bytes, and no END
    descriptor = description_to_payload(
        source_mime='video/mp4',
        size=size,
        stream_index=0,
    )
    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', descriptor)
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', data)


@pytest.fixture
def warned(monkeypatch):
    """Every warning written: the base's (through rocketlib.engine) and the node's own, in order."""
    # The base imports its warning per call from rocketlib.engine; the node imported its own by name
    seen = []
    monkeypatch.setattr(rocketlib_engine, 'warning', seen.append)
    monkeypatch.setattr(frame_grabber_module, 'warning', seen.append)
    return seen


def _table_node():
    """A frame_grabber node with a table listener and the reader stand-in."""
    # Only the table lane is wired: it is the output flush writes
    inst = _instance(listeners=('table',))
    inst._reader = _Reader(inst)
    return inst


def test_a_whole_video_whose_end_never_came_is_in_the_flushs_table(warned):
    """The base ends a byte-complete video stream before the flush, so its frames are in the table."""
    # Every declared byte arrived and the producer sent no END
    inst = _table_node()
    _unended_video(inst, b'ABCD', 4)

    # The flush tables the frame; the close has nothing left to report
    inst.flush()
    inst.close()
    assert [_frames(table) for table in inst.instance.tables] == [['0']]
    assert warned == []


def test_a_second_flush_does_not_end_the_video_again(warned):
    """The first flush ends the stream; the second finds no new frame and writes no second table."""
    # A whole video with no END, flushed twice
    inst = _table_node()
    _unended_video(inst, b'ABCD', 4)
    inst.flush()
    inst.flush()

    # One table of the one frame
    assert [_frames(table) for table in inst.instance.tables] == [['0']]
    assert warned == []


def test_a_video_still_arriving_at_flush_is_left_alone_and_reported_at_close(warned):
    """Short of its declared size at flush: not ended, no table; the close reports the stream and tables nothing."""
    # Four of eight declared bytes when the object is flushed
    inst = _table_node()
    _unended_video(inst, b'ABCD', 8)
    inst.flush()
    assert (inst.instance.tables, warned) == ([], [])

    # The close is the backstop: the base reports the stream as lost, and no frame came of it
    inst.close()
    assert inst.instance.tables == []
    assert len(warned) == 1 and 'declared=8' in warned[0] and 'written=4' in warned[0]


def test_a_video_that_completes_after_the_last_flush_is_reported_by_close(warned):
    """The case the close guard still covers: a stream whole only after the last flush, ended as the object closes."""
    # Short at the last flush, whole after it
    inst = _table_node()
    _unended_video(inst, b'ABCD', 8)
    inst.flush()
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'EFGH')

    # The close ends it; its frame is reported, not tabled
    inst.close()
    assert inst.instance.tables == []
    assert len(warned) == 1 and 'after the last flush' in warned[0]
    assert inst._start_times == []


def test_a_failed_objects_whole_video_is_not_tabled(warned):
    """A failed object publishes nothing at flush; the close reports the stream it held back, with that reason."""
    # A whole video with no END, on an object that failed
    inst = _table_node()
    inst.instance.currentObject.objectFailed = True
    _unended_video(inst, b'ABCD', 4)
    inst.flush()
    assert (inst.instance.tables, warned) == ([], [])

    # The close says why, and still tables nothing
    inst.close()
    assert inst.instance.tables == []
    assert len(warned) == 1 and 'its object failed' in warned[0]


def test_the_true_position_in_the_video_is_kept():
    """Renaming must not lose where the frame actually came from."""
    inst = _instance()

    inst._frame_callback(_png(), 0, 0.0)
    inst._frame_callback(_png(), 30, 1.0)

    assert [doc.metadata.frame_number for doc in inst.instance.docs] == [0, 30]
    assert [doc.metadata.chunkId for doc in inst.instance.docs] == [0, 1]


def test_the_ordinal_restarts_for_the_next_object():
    """Chunk ids number an object's own frames, so they begin again with each object."""
    inst = _instance()
    inst._frame_callback(_png(), 0, 0.0)
    inst._frame_callback(_png(), 1, 0.0)

    inst.open(None)  # the engine opens the next object
    inst._frame_callback(_png(), 0, 0.0)

    assert [doc.metadata.chunkId for doc in inst.instance.docs] == [0, 1, 0]


def test_the_end_of_sequence_marker_advances_nothing():
    """`image is None` signals the stream ended; it is not a frame."""
    inst = _instance()

    inst._frame_callback(None, 0, 0.0)
    inst._frame_callback(_png(), 0, 0.0)

    assert [doc.metadata.chunkId for doc in inst.instance.docs] == [0]


def test_frames_are_counted_with_only_the_image_lane_wired():
    """The ordinal advances per frame, not per listener."""
    inst = _instance(listeners=('image',))

    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)
    for frame_number in (0, 1):
        inst._frame_callback(_png(), frame_number, 0.0)

    assert inst.instance.docs == []
    assert _begin_names(inst) == ['clip.frame0.png', 'clip.frame1.png', 'clip.frame2.png', 'clip.frame3.png']


class _FailingCapture(_Capture):
    """A binding whose image END raises for one frame, as a failing downstream node does.

    The engine raises a node's error back through ``writeImage`` (END is where vision
    nodes run inference), after the documents lane has already taken the frame.
    """

    def __init__(self, fail_frame, listeners):
        """Raise on the image END of frame `fail_frame` (0-based, in the order written)."""
        super().__init__(listeners)
        self._fail_frame = fail_frame
        self._begins = 0

    def writeImage(self, action, mime, buffer=None):  # noqa: N802 (engine method name)
        """Record the write; raise on the chosen frame's END."""
        super().writeImage(action, mime, buffer)
        if action == AVI_ACTION.BEGIN:
            self._begins += 1
        if action == AVI_ACTION.END and self._begins - 1 == self._fail_frame:
            raise RuntimeError('downstream node failed the frame')


def test_a_frame_a_downstream_node_failed_keeps_its_ordinal():
    """The frame after a failed one gets the next number, not the failed frame's.

    The ordinal used to advance only after every lane write returned, so a raise from
    a downstream node left it where it was and the next frame reused the failed frame's
    chunk id, name and table row number.
    """
    inst = _instance(listeners=('table', 'documents', 'image'))
    inst.instance = _FailingCapture(fail_frame=1, listeners=('table', 'documents', 'image'))

    inst._frame_callback(_png(), 0, 0.0)
    with pytest.raises(RuntimeError, match='downstream node failed'):
        inst._frame_callback(_png(), 1, 1.0)
    inst._frame_callback(_png(), 2, 2.0)

    assert [row[0] for row in inst._start_times] == [0, 1, 2]
    assert [doc.metadata.chunkId for doc in inst.instance.docs] == [0, 1, 2]
    assert _begin_names(inst) == ['clip.frame0.png', 'clip.frame1.png', 'clip.frame2.png']


# ---------------------------------------------------------------------------
# A frame decoded after the call ended (R325)
# ---------------------------------------------------------------------------


class _Decoder:
    """Stand-in for the extractor: counts the calls that end its decoding."""

    def __init__(self):
        self.ended = 0

    def end_decoding(self):
        self.ended += 1


def test_end_instance_ends_the_decoder_and_a_late_frame_reaches_no_caller():
    """
    A stream whose END never came leaves ffmpeg decoding after the call; endInstance ends it.

    A frame the data thread still delivers afterwards writes nothing: the
    instance's pipe may already serve another caller.
    """
    inst = _instance()
    decoder = _Decoder()
    inst._reader = decoder

    inst.endInstance()
    assert decoder.ended == 1 and inst._reader is None

    inst._frame_callback(_png(), 0, 0.0)
    assert (inst.instance.docs, inst.instance.images, inst.instance.tables) == ([], [], [])
