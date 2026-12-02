# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The video composer encodes in flush, which may run more than once per object, and never from close.

Each flush encodes the frames that arrived since the previous one as one
video and starts gathering again; a flush with no new frame encodes and
writes nothing. ``close`` writes nothing: a cancelled request skips the flush
pass, and a write from ``close`` would be refused and stop the close pass of
every node after it. An image stream that has every byte it declared but no
END is ended by the base before the flush, so its frame is in that video; one
still short of its size is left for the close, which reports it. ffmpeg is a
stand-in: each "video" is its frames joined.
"""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest
from rocketlib import AVI_ACTION, engine


def _composer(monkeypatch, *, failed=False):
    """An opened composer whose encoder joins its frames; returns it, the frame lists encoded and the videos written.

    Args:
        monkeypatch: pytest's ``monkeypatch`` fixture.
        failed: Whether the object the composer is working on has failed.
    """
    # The real node with its encode replaced: the frames each encode was given are recorded
    module = importlib.import_module('nodes.video_composer.IInstance')
    encoded, videos, current = [], [], bytearray()
    inst = module.IInstance()
    monkeypatch.setattr(inst, '_encode_video', lambda frames: encoded.append(list(frames)) or b''.join(frames))

    def write_video(action, mime, data):
        """The engine side of the video lane: one finished video per END."""
        if action == AVI_ACTION.WRITE:
            current.extend(data)
        elif action == AVI_ACTION.END:
            videos.append(bytes(current))
            current.clear()

    # The binding's engine side with its current object, and the per-object state beginInstance and open set
    current_object = SimpleNamespace(hasName=True, name='clip.mp4', objectId='o1', objectFailed=failed)
    inst.instance = SimpleNamespace(
        writeVideo=write_video, sendSSE=lambda *args, **kwargs: None, currentObject=current_object
    )
    inst._frames, inst._image_buf, inst._image_mime = [], bytearray(), 'image/png'
    inst._fps = 1.0  # the schema's default frame rate
    inst.open(SimpleNamespace(hasName=True, name='clip.mp4'))
    return inst, encoded, videos


def _frame(inst, data: bytes) -> None:
    """One whole image stream on the image lane."""
    # BEGIN, the frame's bytes, END: the node keeps the frame at END
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', data)
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')


def _unended(inst, data: bytes, size: int) -> None:
    """An image stream declaring ``size`` bytes that carries ``data`` and whose producer sends no END."""
    # The BEGIN carries the stream descriptor with its declared size, as the engine delivers it
    descriptor = json.dumps({'type': 'ImageStream', 'metadata': {'objectId': 'o1', 'size': size}}).encode('utf-8')
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', descriptor)
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', data)


@pytest.fixture
def warned(monkeypatch):
    """Every warning written: the base's (through rocketlib.engine) and the node's own, in order."""
    # The base imports its warning per call from rocketlib.engine; the node imported its own by name
    seen = []
    monkeypatch.setattr(engine, 'warning', seen.append)
    monkeypatch.setattr(importlib.import_module('nodes.video_composer.IInstance'), 'warning', seen.append)
    return seen


def test_each_flush_encodes_only_the_frames_since_the_previous_one(monkeypatch):
    """Two flushes in a row encode once; frames after them make a second video of their own."""
    inst, encoded, videos = _composer(monkeypatch)

    # The first flush encodes both frames; the second has nothing new
    _frame(inst, b'a')
    _frame(inst, b'b')
    inst.flush()
    inst.flush()
    assert (encoded, videos) == ([[b'a', b'b']], [b'ab'])

    # A later frame is a video of its own
    _frame(inst, b'c')
    inst.flush()
    assert (encoded, videos) == ([[b'a', b'b'], [b'c']], [b'ab', b'c'])


def test_a_flush_with_no_frame_encodes_nothing(monkeypatch):
    """An object that sent no frame starts no encoder and writes nothing, however often it is flushed."""
    # Two flushes of an object with no frame
    inst, encoded, videos = _composer(monkeypatch)
    inst.flush()
    inst.flush()
    assert (encoded, videos) == ([], [])


def test_close_encodes_and_writes_nothing(monkeypatch):
    """A close releases: after a flush nothing is left, and a cancelled object's frames are dropped unencoded."""
    inst, encoded, videos = _composer(monkeypatch)

    # A flushed object: close has nothing left to write
    _frame(inst, b'a')
    inst.flush()
    inst.close()
    assert (encoded, videos) == ([[b'a']], [b'a'])

    # A cancelled object skips the flush pass: close lets its frames go
    _frame(inst, b'b')
    inst.close()
    assert (encoded, videos) == ([[b'a']], [b'a'])
    assert inst._frames == []


def test_a_whole_frame_whose_end_never_came_is_in_the_flushs_video(monkeypatch, warned):
    """The base ends a byte-complete image stream before the flush, so its frame is encoded with the rest."""
    # One ordinary frame, then one whose producer sent every byte but no END
    inst, encoded, videos = _composer(monkeypatch)
    _frame(inst, b'a')
    _unended(inst, b'bcd', 3)

    # The flush's video holds both, and the close has nothing left to report
    inst.flush()
    inst.close()
    assert (encoded, videos) == ([[b'a', b'bcd']], [b'abcd'])
    assert warned == []


def test_a_second_flush_does_not_end_the_frame_again(monkeypatch, warned):
    """The first flush ends the stream; the second has no new frame, encodes nothing and adds no frame twice."""
    # A whole frame with no END, flushed twice
    inst, encoded, videos = _composer(monkeypatch)
    _unended(inst, b'abc', 3)
    inst.flush()
    inst.flush()

    # One video of that one frame
    assert (encoded, videos) == ([[b'abc']], [b'abc'])
    assert warned == []


def test_a_frame_still_arriving_at_flush_is_left_alone_and_reported_at_close(monkeypatch, warned):
    """Short of its declared size at flush: not ended, not encoded; the close reports the stream, and writes nothing."""
    # A frame whose stream has two of its five bytes when the object is flushed
    inst, encoded, videos = _composer(monkeypatch)
    _unended(inst, b'ab', 5)
    inst.flush()
    assert (encoded, videos, warned) == ([], [], [])

    # The close is the backstop: the base reports the stream as lost, and nothing is encoded
    inst.close()
    assert (encoded, videos) == ([], [])
    assert len(warned) == 1 and 'declared=5' in warned[0] and 'written=2' in warned[0]


def test_a_frame_that_completes_after_the_last_flush_is_reported_by_close(monkeypatch, warned):
    """The case the close guard still covers: a stream whole only after the last flush, ended as the object closes."""
    # A flushed frame, then a stream that is short at the last flush and whole after it
    inst, encoded, videos = _composer(monkeypatch)
    _frame(inst, b'a')
    _unended(inst, b'xy', 4)
    inst.flush()
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', b'zw')

    # The close ends it and reports the frame it could not put in the video
    inst.close()
    assert (encoded, videos) == ([[b'a']], [b'a'])
    assert len(warned) == 1 and 'after the last flush' in warned[0]
    assert inst._frames == []


def test_a_failed_objects_whole_frame_is_not_encoded(monkeypatch, warned):
    """A failed object publishes nothing at flush; the close reports the stream it held back, with that reason."""
    # A whole frame with no END, on an object that failed
    inst, encoded, videos = _composer(monkeypatch, failed=True)
    _unended(inst, b'abc', 3)
    inst.flush()
    assert (encoded, videos, warned) == ([], [], [])

    # The close says why, and still encodes nothing
    inst.close()
    assert (encoded, videos) == ([], [])
    assert len(warned) == 1 and 'its object failed' in warned[0]


def test_each_video_written_is_metered_as_video_seconds(monkeypatch):
    """Its frames at the encode's frame rate, once per video in whole seconds (R190); a flush with nothing new adds none."""
    from ai.web.metrics.metrics import metrics

    metrics.reset()
    inst, _encoded, _videos = _composer(monkeypatch)
    inst._fps = 2.0
    for data in (b'a', b'b', b'c', b'd', b'e'):
        _frame(inst, data)
    inst.flush()  # 5 frames at 2 fps: 2.5 s, metered 2
    inst.flush()
    assert metrics.report()['counters'] == {'video_seconds': 2}

    for data in (b'f', b'g'):
        _frame(inst, data)
    inst.flush()  # a video of its own: 1 s
    assert metrics.report()['counters'] == {'video_seconds': 3}


def test_a_failed_encode_meters_nothing(monkeypatch):
    """No video was written: nothing is metered."""
    from ai.web.metrics.metrics import metrics

    metrics.reset()
    inst, _encoded, videos = _composer(monkeypatch)
    monkeypatch.setattr(inst, '_encode_video', lambda frames: None)
    _frame(inst, b'a')
    inst.flush()
    assert (videos, metrics.report()['counters']) == ([], {})
