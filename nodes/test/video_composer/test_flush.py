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
every node after it. ffmpeg is a stand-in: each "video" is its frames joined.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

from rocketlib import AVI_ACTION


def _composer(monkeypatch):
    """An opened composer whose encoder joins its frames; returns it, the frame lists encoded and the videos written."""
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

    # The binding's engine side, and the per-object state beginInstance and open set
    inst.instance = SimpleNamespace(writeVideo=write_video, sendSSE=lambda *args, **kwargs: None)
    inst._frames, inst._image_buf, inst._image_mime = [], bytearray(), 'image/png'
    inst.open(SimpleNamespace(hasName=True, name='clip.mp4'))
    return inst, encoded, videos


def _frame(inst, data: bytes) -> None:
    """One whole image stream on the image lane."""
    # BEGIN, the frame's bytes, END: the node keeps the frame at END
    inst.writeImage(AVI_ACTION.BEGIN, 'image/png', b'')
    inst.writeImage(AVI_ACTION.WRITE, 'image/png', data)
    inst.writeImage(AVI_ACTION.END, 'image/png', b'')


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
