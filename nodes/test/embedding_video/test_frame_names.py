# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Node-behavior test: embedding_video names frames within the object (#1965).

One object can carry several video streams, and each video's frame positions start at
zero. Naming a frame by that position made the second video repeat the first one's
names — and when both streams share a parent the derived stems match too, so nothing
told the two sets apart.

Drives the real ``writeVideo`` BEGIN/WRITE/END with OpenCV and the embedding model
stubbed: the frames' pixels and the vector they produce are irrelevant here, only the
labelling is. Both are reached through ``from ... import`` inside ``_process_video``, so
patching the module attribute is what the node actually resolves at call time.
"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import ai.common.image
import ai.common.opencv
import pytest
from rocketlib import AVI_ACTION
from ai.common.avi.descriptor import description_to_payload

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from embedding_video.IInstance import IInstance  # noqa: E402

FRAMES_PER_VIDEO = 2


class _FakeCapture:
    """A VideoCapture that yields a fixed number of frames and nothing more."""

    def __init__(self, frames):
        self._frames = frames
        self._pos = 0

    def isOpened(self):  # noqa: N802 (OpenCV method name)
        return True

    def get(self, prop):
        return {_FakeCv2.CAP_PROP_FPS: 1.0, _FakeCv2.CAP_PROP_FRAME_COUNT: float(self._frames)}.get(prop, 0.0)

    def set(self, prop, value):
        if prop == _FakeCv2.CAP_PROP_POS_FRAMES:
            self._pos = int(value)

    def read(self):
        if self._pos >= self._frames:
            return False, None
        self._pos += 1
        return True, object()  # an opaque "frame"; nothing here inspects pixels

    def grab(self):
        return self.read()[0]

    def retrieve(self):
        return True, object()

    def release(self):
        pass


class _FakeBuffer:
    def tobytes(self):
        return b'\x89PNG-frame'


class _FakeCv2:
    """Only the surface `_process_video` touches."""

    CAP_PROP_FPS = 5
    CAP_PROP_FRAME_COUNT = 7
    CAP_PROP_POS_FRAMES = 1
    CAP_PROP_POS_MSEC = 0

    @staticmethod
    def VideoCapture(path):  # noqa: N802 (OpenCV factory name)
        return _FakeCapture(FRAMES_PER_VIDEO)

    @staticmethod
    def imencode(ext, frame):
        return True, _FakeBuffer()


class _FakeImageProcessor:
    @staticmethod
    def load_image_from_bytes(data):
        return object()

    @staticmethod
    def get_base64(image):
        return 'YmFzZTY0'


class _Obj:
    """Minimal currentObject: what DocMetadata reads off the instance context."""

    objectId = 'v1'
    parent = '/inbox/clip.mp4'
    permissionId = 0
    componentId = 'comp-test'
    hasName = False
    name = None
    path = '/inbox/clip.mp4'


class _Capture:
    """Stand-in for the engine binding (``self.instance``)."""

    def __init__(self):
        self.docs = []
        self.currentObject = _Obj()

    def writeDocuments(self, documents):  # noqa: N802 (engine method name)
        self.docs.extend(documents)


class _Endpoint:
    """Stand-in for ``IEndpoint``: DocMetadata reads the node id off jobConfig."""

    def __init__(self):
        self.endpoint = SimpleNamespace(jobConfig={'nodeId': 'test-node'})


class _FakeGlobal:
    """The embedding model and device lock `_process_video` uses."""

    def __init__(self):
        self.device_lock = threading.Lock()
        self.embedding = SimpleNamespace(
            create_image_embedding=lambda image: [0.1, 0.2],
            model_name='test-model',
        )


def _descriptor_payload():
    """A video descriptor whose stem is the same for every stream of this object."""
    doc = description_to_payload(
        source_mime='video/mp4',
        size=1024,
        stream_index=0,
    )
    return doc


@pytest.fixture
def node(monkeypatch):
    """An embedding_video node with OpenCV and the embedding model stubbed."""
    monkeypatch.setattr(ai.common.opencv, 'cv2', _FakeCv2)
    monkeypatch.setattr(ai.common.image, 'ImageProcessor', _FakeImageProcessor)

    inst = IInstance()
    inst.instance = _Capture()
    inst.IEndpoint = _Endpoint()
    inst.IGlobal = _FakeGlobal()
    # The extraction settings are the call's
    inst._settings = SimpleNamespace(start_time=0.0, duration=0.0, interval=1.0, max_frames=0, maxVideoSizeMB=10)
    inst.open(None)

    return inst


def _video(inst, payload=None):
    """One complete video stream through the node."""
    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', _descriptor_payload() if payload is None else payload)
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'fake-video-bytes')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')


def test_two_videos_in_one_object_do_not_repeat_frame_names(node):
    """The case #1965 reports: both videos yield frames 0 and 1 at the same stem."""
    _video(node)
    _video(node)

    names = [doc.metadata.name for doc in node.instance.docs]
    assert names == ['clip.frame0', 'clip.frame1', 'clip.frame2', 'clip.frame3']
    assert len(set(names)) == 4, 'a name identifies one frame of the object'


def test_names_and_chunk_ids_agree(node):
    """Both label the same frame, so they must not drift apart."""
    _video(node)
    _video(node)

    for doc in node.instance.docs:
        assert doc.metadata.name == f'clip.frame{doc.metadata.chunkId}'


def test_the_true_position_in_the_video_is_kept(node):
    """Renaming must not lose where the frame actually came from."""
    _video(node)
    _video(node)

    # fps 1.0 and a 1s interval, so each video contributes positions 0 and 1.
    assert [doc.metadata.frame_number for doc in node.instance.docs] == [0, 1, 0, 1]


def test_the_counter_restarts_for_the_next_object(node):
    """Frames are numbered within their own object, so a pooled instance starts again.

    The ordinal outlives one object otherwise, and which value the next object opens on
    depends on the instance the pipe pool handed it — the same input would then label
    its frames differently from run to run.
    """
    _video(node)

    node.open(None)  # the engine opens the next object
    _video(node)

    assert [doc.metadata.name for doc in node.instance.docs] == [
        'clip.frame0',
        'clip.frame1',
        'clip.frame0',
        'clip.frame1',
    ]
    assert [doc.metadata.chunkId for doc in node.instance.docs] == [0, 1, 0, 1]


def test_a_single_video_is_unchanged(node):
    """The ordinary one-video object still numbers from zero."""
    _video(node)

    assert [doc.metadata.name for doc in node.instance.docs] == ['clip.frame0', 'clip.frame1']


def test_the_frame_limit_warns_when_it_cuts_the_video(node, monkeypatch):
    """`max_frames` stopping before the end says where it stopped (#4315)."""
    import embedding_video.IInstance as mod

    messages = []
    monkeypatch.setattr(mod, 'warning', messages.append)
    monkeypatch.setattr(_FakeCv2, 'VideoCapture', staticmethod(lambda path: _FakeCapture(5)))
    node._settings.max_frames = 2

    _video(node)
    assert len(node.instance.docs) == 2
    assert len(messages) == 1 and '2-frame limit at 2.0s' in messages[0]


def test_the_frame_limit_is_silent_when_the_duration_ends_there(node, monkeypatch):
    """The limit reached at the end of `duration` cut nothing that was asked for."""
    import embedding_video.IInstance as mod

    messages = []
    monkeypatch.setattr(mod, 'warning', messages.append)
    monkeypatch.setattr(_FakeCv2, 'VideoCapture', staticmethod(lambda path: _FakeCapture(5)))
    node._settings.max_frames = 2
    node._settings.duration = 2.0

    _video(node)
    assert len(node.instance.docs) == 2
    assert messages == []


def test_a_video_without_a_descriptor_emits_no_name(node):
    """Nothing to derive a stem from, so `attach_name` stays a no-op."""
    _video(node, payload=b'')

    assert node.instance.docs, 'frames are still embedded without a descriptor'
    assert all(getattr(doc.metadata, 'name', None) is None for doc in node.instance.docs)


class _NoCountCapture(_FakeCapture):
    """A container that plays but reports no frame count, as browser-recorded WebM does.

    As OpenCV does for such a file: the fps is the timebase (1000), a frame is 1 s apart on the stream's clock, and a
    seek after the first read leaves the position where it was and ends the stream.
    """

    def __init__(self, frames):
        super().__init__(frames)
        self._broken = False

    def get(self, prop):
        if prop == _FakeCv2.CAP_PROP_POS_MSEC:
            return (self._pos - 1) * 1000.0
        return 1000.0 if prop == _FakeCv2.CAP_PROP_FPS else 0.0

    def set(self, prop, value):
        if self._pos > 0:
            self._broken = True
        return True

    def read(self):
        return (False, None) if self._broken else super().read()


def _uncounted(monkeypatch, frames):
    """Make the next videos uncounted ones of ``frames`` frames; returns the warnings list."""
    import embedding_video.IInstance as mod

    messages = []
    monkeypatch.setattr(mod, 'warning', messages.append)
    monkeypatch.setattr(_FakeCv2, 'VideoCapture', staticmethod(lambda path: _NoCountCapture(frames)))
    return messages


def _frames(node):
    return [(doc.metadata.frame_number, doc.metadata.time_stamp) for doc in node.instance.docs]


def test_a_video_reporting_no_frame_count_is_read_to_the_end(node, monkeypatch):
    """A video without a frame count cannot seek, so it is read forward, one frame per interval (#4324)."""
    messages = _uncounted(monkeypatch, 5)
    node._settings.interval = 2.0

    _video(node)
    assert _frames(node) == [(0, 0.0), (2, 2.0), (4, 4.0)]
    assert messages == []


def test_an_uncounted_video_starts_at_start_time(node, monkeypatch):
    """The first frame is the one at `start_time`, and its time is that frame's own."""
    _uncounted(monkeypatch, 5)
    node._settings.interval = 2.0
    node._settings.start_time = 1.0

    _video(node)
    assert _frames(node) == [(1, 1.0), (3, 3.0)]


def test_an_uncounted_video_ends_at_start_time_plus_duration(node, monkeypatch):
    """`duration` still bounds a video that has no end of its own."""
    _uncounted(monkeypatch, 10)
    node._settings.interval = 2.0
    node._settings.start_time = 1.0
    node._settings.duration = 4.0

    _video(node)
    assert _frames(node) == [(1, 1.0), (3, 3.0)]


def test_the_frame_limit_warns_when_it_cuts_an_uncounted_video(node, monkeypatch):
    """A frame due after the limit is a cut, and the warning says when."""
    messages = _uncounted(monkeypatch, 5)
    node._settings.interval = 2.0
    node._settings.max_frames = 2

    _video(node)
    assert _frames(node) == [(0, 0.0), (2, 2.0)]
    assert len(messages) == 1 and '2-frame limit at 4.0s' in messages[0]


def test_a_frame_limit_on_the_last_frame_of_an_uncounted_video_is_silent(node, monkeypatch):
    """No frame count means no end time, so only a frame left unread is a cut."""
    messages = _uncounted(monkeypatch, 2)
    node._settings.max_frames = 2

    _video(node)
    assert len(node.instance.docs) == 2
    assert messages == []


class _TimedCapture(_NoCountCapture):
    """An uncounted video whose frames carry the given stream times, in seconds; counts its grabs."""

    def __init__(self, times):
        super().__init__(len(times))
        self._times = times
        self.grabs = 0

    def get(self, prop):
        if prop == _FakeCv2.CAP_PROP_POS_MSEC:
            return self._times[self._pos - 1] * 1000.0
        return super().get(prop)

    def grab(self):
        self.grabs += 1
        return super().grab()


def _timed(monkeypatch, times):
    capture = _TimedCapture(times)
    monkeypatch.setattr(_FakeCv2, 'VideoCapture', staticmethod(lambda path: capture))
    return capture


def test_a_frame_stamped_far_ahead_ends_the_read_at_once(node, monkeypatch):
    """The next due time was counted up one interval at a time, so a frame at 10^12 s kept the worker busy for hours."""
    _timed(monkeypatch, [0.0, 1.0, 1e12])

    reader = threading.Thread(target=_video, args=(node,), daemon=True)
    reader.start()
    reader.join(timeout=10)
    assert not reader.is_alive(), 'the read did not finish'
    assert _frames(node) == [(0, 0.0), (1, 1.0), (2, 1e12)]


def test_a_fractional_interval_keeps_every_due_frame(node, monkeypatch):
    """10 fps read every 0.1 s: float rounding put the next due time just past the frame at 0.3 s."""
    _timed(monkeypatch, [0.0, 0.1, 0.2, 0.3, 0.4])
    node._settings.interval = 0.1

    _video(node)
    assert [number for number, _ in _frames(node)] == [0, 1, 2, 3, 4]


def test_duration_stops_the_read_between_due_frames(node, monkeypatch):
    """With an interval longer than the duration, the read went on to the next due frame or the end of the video."""
    capture = _timed(monkeypatch, [float(second) for second in range(100)])
    node._settings.interval = 3600.0
    node._settings.duration = 2.0

    _video(node)
    assert _frames(node) == [(0, 0.0)]
    assert capture.grabs == 3


@pytest.mark.parametrize(
    'start_time, expected',
    [(0.0, [(0, 0.0), (10, 5.0), (20, 10.0)]), (3.0, [(6, 3.0), (16, 8.0)])],
)
def test_a_real_webm_without_a_duration_gives_a_frame_per_interval(node, monkeypatch, start_time, expected):
    """The real OpenCV on a WebM muxed live (no duration, no cues): 12 s at 2 fps, read at the default 5 s interval."""
    monkeypatch.undo()  # back to the real OpenCV, so the fake cannot drift from it here
    monkeypatch.setattr(ai.common.image, 'ImageProcessor', _FakeImageProcessor)
    from ai.common.opencv import cv2

    fixture = Path(__file__).parent / 'data' / 'no_frame_count.webm'
    capture = cv2.VideoCapture(str(fixture))
    assert capture.get(cv2.CAP_PROP_FRAME_COUNT) <= 0, 'the fixture must report no frame count'
    capture.release()
    node._settings.interval = 5.0
    node._settings.start_time = start_time
    data = fixture.read_bytes()

    node.writeVideo(AVI_ACTION.BEGIN, 'video/webm', _descriptor_payload())
    node.writeVideo(AVI_ACTION.WRITE, 'video/webm', data)
    node.writeVideo(AVI_ACTION.END, 'video/webm', b'')
    assert _frames(node) == expected


def test_a_video_with_no_frames_warns(node, monkeypatch):
    """Nothing to write used to end the video without a word."""
    import embedding_video.IInstance as mod

    messages = []
    monkeypatch.setattr(mod, 'warning', messages.append)
    monkeypatch.setattr(_FakeCv2, 'VideoCapture', staticmethod(lambda path: _NoCountCapture(0)))

    _video(node)
    assert node.instance.docs == []
    assert messages == ['Video yielded no frames, nothing was embedded']
