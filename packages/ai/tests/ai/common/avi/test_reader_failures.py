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

"""A decoder that fails fails the stream: ``AVIReader.stop()`` raises on ffmpeg's own error exit.

The frame grabber (and every other ``AVIReader``) ends a stream with ``writeAVI(END)``,
which calls ``stop()``. ffmpeg rejecting the input (an unreadable or unsupported file)
exits nonzero having written nothing, so the stream produces no frames; unless ``stop()``
reports that exit, the object completes with no output and no error.

No real ffmpeg: ``subprocess.Popen`` is replaced by a process that has already exited
with the code and stderr the test chooses.
"""

import io
import subprocess
import threading

import pytest
from rocketlib import AVI_ACTION

from ai.common.avi import reader as R
from ai.common.avi.frame import VideoFrameExtractor

#: What ffmpeg prints as its last stderr line for input it cannot parse.
_FFMPEG_ERROR = b'pipe:0: Invalid data found when processing input\n'

#: The head of an MP4 (cached to a file before decoding) and of an MPEG-TS (piped to stdin).
_MP4 = b'\x00\x00\x00\x20ftypisom' + b'\x00' * 64
_TS = (b'\x47' + b'\x00' * 187) * 6


class _ExitedProcess:
    """An ffmpeg that wrote nothing to stdout and has exited with ``code``, after printing ``stderr``."""

    def __init__(self, code, stderr):
        """Hold the exit code and the pipes the reader reads."""
        self.returncode = code
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(b'')
        self.stderr = io.BytesIO(stderr)

    def wait(self, timeout=None):
        """The process has already exited."""
        return self.returncode

    def poll(self):
        """The process has already exited."""
        return self.returncode

    def kill(self):
        """Nothing is running."""


class _RunningProcess(_ExitedProcess):
    """An ffmpeg that keeps running until it is killed, then exits with ``code`` (a kill's nonzero exit)."""

    def __init__(self, code, stderr):
        """Hold the exit code the kill ends it with, and the event the kill sets."""
        super().__init__(code, stderr)
        self._killed = threading.Event()

    def wait(self, timeout=None):
        """Block until killed, as a running process does; past ``timeout`` raise as ``Popen.wait`` does."""
        if not self._killed.wait(timeout):
            raise subprocess.TimeoutExpired('ffmpeg', timeout)
        return self.returncode

    def poll(self):
        """None while running; the exit code once killed."""
        return self.returncode if self._killed.is_set() else None

    def kill(self):
        """End the process: every wait returns its exit code."""
        self._killed.set()


@pytest.fixture
def ffmpeg_exit(monkeypatch):
    """Every ffmpeg the reader starts exits as ``ffmpeg_exit['code']`` says (1 by default) having decoded nothing.

    With ``ffmpeg_exit['running']`` set, it runs instead until it is killed, then exits with that code.
    """
    outcome = {'code': 1, 'stderr': _FFMPEG_ERROR, 'started': 0, 'running': False, 'processes': []}

    def popen(args, **kwargs):
        outcome['started'] += 1
        process = (_RunningProcess if outcome['running'] else _ExitedProcess)(outcome['code'], outcome['stderr'])
        outcome['processes'].append(process)
        return process

    monkeypatch.setattr(R.ffmpeg, 'get_ffmpeg_exe', lambda: 'ffmpeg')
    monkeypatch.setattr(R.subprocess, 'Popen', popen)
    return outcome


def _stream(head):
    """Begin one stream whose bytes start with ``head`` on a fresh extractor; return (extractor, callback images)."""
    calls = []
    extractor = VideoFrameExtractor(
        lambda image, number, ts: calls.append(image), name='FrameGrabber', config={'type': 'interval', 'fps': 1.0}
    )
    extractor.writeAVI(AVI_ACTION.BEGIN, 'video/mp4', b'')
    extractor.writeAVI(AVI_ACTION.WRITE, 'video/mp4', head)
    return extractor, calls


@pytest.mark.parametrize('head', [_MP4, _TS], ids=['cached-file', 'piped-stdin'])
def test_a_decoder_that_exits_with_an_error_fails_the_stream(ffmpeg_exit, head):
    """An ffmpeg that exits 1 on input it cannot read: the END raises with its exit code and its message."""
    extractor, calls = _stream(head)

    with pytest.raises(RuntimeError, match=r'exit code 1.*Invalid data found'):
        extractor.writeAVI(AVI_ACTION.END, 'video/mp4', b'')

    # The decoder ran and produced nothing: only the end-of-stream signal reached the callback
    assert ffmpeg_exit['started'] == 1
    assert calls == [None]


def test_a_decoder_its_consumer_ended_is_not_a_failure(ffmpeg_exit):
    """end_decoding() kills ffmpeg on purpose; that nonzero exit ends the stream normally."""
    # A decoder still running when its consumer has all it wants
    ffmpeg_exit['running'] = True
    extractor, _calls = _stream(_TS)
    [process] = ffmpeg_exit['processes']
    assert process.poll() is None

    # The consumer ends it, through the real path: ffmpeg is killed and exits nonzero
    extractor.end_decoding()
    assert process.poll() == 1

    # The end of the stream is then a normal end, not a decode failure
    extractor.writeAVI(AVI_ACTION.END, 'video/mp4', b'')


@pytest.mark.parametrize('head', [_MP4, _TS], ids=['cached-file', 'piped-stdin'])
def test_a_decoder_that_exits_cleanly_with_no_frames_is_not_a_failure(ffmpeg_exit, head):
    """A video with no frame at the requested interval: ffmpeg exits 0 with no output, and that is a success."""
    ffmpeg_exit.update(code=0, stderr=b'')
    extractor, calls = _stream(head)

    extractor.writeAVI(AVI_ACTION.END, 'video/mp4', b'')

    assert calls == [None]
