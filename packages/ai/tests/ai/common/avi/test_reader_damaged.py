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

"""An input that was cut short or damaged is not answered as if it were whole.

ffmpeg decodes what it can of such a file, says so on stderr and exits 0, so its exit code
alone calls the stream good. ``AVIReader.stop()`` then leaves one warning, and fails the
stream when nothing came out of it.

No real ffmpeg: ``subprocess.Popen`` is replaced by a process that has already exited, with
the output and stderr the test chooses. The lines are the ones ffmpeg 9.0 printed for real
files cut short, and the older prefix of ffmpeg 7.
"""

import io
import re

import pytest
from rocketlib import AVI_ACTION

from ai.common.avi import reader as R
from ai.common.avi.audio import AudioReader
from ai.common.avi.frame import VideoFrameExtractor

_MP4 = b'\x00\x00\x00\x20ftypisom' + b'\x00' * 64
_TS = (b'\x47' + b'\x00' * 187) * 6

_PARTIAL = b'[in#0/mov,mp4,m4a,3gp,3g2,mj2 @ 0x12fe1ad60] stream 0, offset 0x1f3a: partial file\n'
_CORRUPT = b'[in#0/avi @ 0x155e1aed0] corrupt input packet in stream 0\n'
DAMAGED = [
    pytest.param(_PARTIAL, 'partial file', id='mp4'),
    pytest.param(b'[mov,mp4,m4a,3gp,3g2,mj2 @ 0x5581e0] stream 1, offset 0x30: partial file\n', 'partial file', id='7'),
    pytest.param(b'[mov,mp4 @ 000001f2a0b0] stream 1, offset 0x30: partial file\r\n', 'partial file', id='windows'),
    pytest.param(b'[in#0/matroska,webm @ 0x142e] File ended prematurely\n', 'File ended prematurely', id='mkv'),
    pytest.param(_CORRUPT, 'corrupt input packet', id='avi'),
    pytest.param(
        b'[in#0/flv @ 0x142e] Packet corrupt (stream = 0, dts = 966).\n',
        r'Packet corrupt \(stream = 0, dts = 966\)\)',
        id='flv',
    ),
    pytest.param(b'frame=    3 fps=0.0 q=-0.0 size=N/A\r' + _PARTIAL, 'partial file', id='after-progress'),
]

#: Lines of whole files: a decoder that started in the middle of a recording, and names that hold the words.
HARMLESS = [
    pytest.param(b'[h264 @ 0x142e] error while decoding MB 19 13, bytestream -10\n', id='decoder'),
    pytest.param(b'[vist#0:0/h264 @ 0x142e] [dec:h264 @ 0x142f] corrupt decoded frame\n', id='decoded-frame'),
    pytest.param(b'    title           : File ended prematurely\n', id='title'),
    pytest.param(b'    title           : [in#0 @ 0x1] File ended prematurely\n', id='title-like-a-line'),
    pytest.param(b"Input #0, avi, from 'partial file.avi':\n", id='file-name'),
]


class _Exited:
    """An ffmpeg that has exited with ``code``, having written ``out`` and ``said``."""

    def __init__(self, code, out, said):
        self.returncode = code
        self.stdin, self.stdout, self.stderr = io.BytesIO(), io.BytesIO(out), io.BytesIO(said)

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        pass


@pytest.fixture
def ffmpeg(monkeypatch):
    """What every ffmpeg the reader starts writes, says and exits with; ``warnings`` are the run's."""
    plan = {'code': 0, 'out': b'', 'said': b'', 'warnings': []}
    monkeypatch.setattr(R.ffmpeg, 'get_ffmpeg_exe', lambda: 'ffmpeg')
    monkeypatch.setattr(R.subprocess, 'Popen', lambda args, **kw: _Exited(plan['code'], plan['out'], plan['said']))
    monkeypatch.setattr(R, 'warning', plan['warnings'].append)
    monkeypatch.setattr(R, 'rocketlib_error', lambda message: None)
    return plan


class _Sound(AudioReader):
    """A sound consumer that keeps what it is given."""

    def __init__(self, **kwargs):
        super().__init__('Sound', format='pcm', **kwargs)
        self.got = []

    def onData(self, data):
        self.got.append(data)


def _frames(**config):
    return VideoFrameExtractor(lambda *frame: None, name='FrameGrabber', config={'type': 'interval', **config})


def _send(reader, head=_MP4):
    """One whole stream through the reader."""
    reader.writeAVI(AVI_ACTION.BEGIN, 'video/mp4', b'')
    reader.writeAVI(AVI_ACTION.WRITE, 'video/mp4', head)
    reader.writeAVI(AVI_ACTION.END, 'video/mp4', b'')
    return reader


@pytest.mark.parametrize('head', [_MP4, _TS], ids=['cached-file', 'piped-stdin'])
@pytest.mark.parametrize('said, reason', DAMAGED)
def test_a_damaged_input_leaves_one_warning_and_what_came_out(ffmpeg, said, reason, head):
    ffmpeg.update(out=b'sound', said=said * 3 + b'the last line\n')

    sound = _send(_Sound(), head)

    assert sound.got == [b'sound', None]
    [warned] = ffmpeg['warnings']
    assert 'Sound' in warned and 'cut short or damaged' in warned and re.search(reason, warned)


@pytest.mark.parametrize('said, reason', DAMAGED)
def test_a_damaged_input_with_nothing_in_it_fails_with_the_reason(ffmpeg, said, reason):
    ffmpeg.update(said=said)

    with pytest.raises(RuntimeError, match=reason) as failed:
        _send(_frames())

    assert 'nothing could be read' in str(failed.value)
    assert ffmpeg['warnings'] == []


@pytest.mark.parametrize('out', [b'sound', b''], ids=['with-output', 'empty'])
@pytest.mark.parametrize('said', HARMLESS)
def test_other_lines_of_ffmpeg_change_nothing(ffmpeg, said, out):
    ffmpeg.update(out=out, said=said)

    _send(_Sound())

    assert ffmpeg['warnings'] == []


@pytest.mark.parametrize(
    'reader',
    [
        lambda: _frames(type='transition'),
        lambda: _frames(type='frames', frames=[900]),
        lambda: _frames(start_time=90.0),
        lambda: _Sound(start_time=90.0),
    ],
    ids=['no-scene-change', 'frame-past-the-end', 'start-past-the-end', 'sound-start-past-the-end'],
)
def test_no_output_is_no_failure_where_a_whole_file_may_have_none(ffmpeg, reader):
    """A camera's file with one damaged packet and no change of scene: no picture is the right answer."""
    ffmpeg.update(said=_CORRUPT)

    _send(reader())

    assert len(ffmpeg['warnings']) == 1


@pytest.mark.parametrize('kind', ['interval', 'key'])
def test_no_output_is_a_failure_where_a_whole_file_has_some(ffmpeg, kind):
    ffmpeg.update(said=_PARTIAL)

    with pytest.raises(RuntimeError, match='nothing could be read'):
        _send(_frames(type=kind))


def test_an_error_exit_is_reported_as_before(ffmpeg):
    """A refused input is reported with the exit code and the last line, and no warning beside them."""
    ffmpeg.update(code=183, said=_PARTIAL + b'Invalid data found when processing input\n')

    with pytest.raises(RuntimeError, match=r'exit code 183: Invalid data found'):
        _send(_frames())

    assert ffmpeg['warnings'] == []


def test_the_consumers_own_error_comes_first(ffmpeg):
    ffmpeg.update(out=b'sound', said=_PARTIAL)
    sound = _Sound()

    def broken(data):
        raise ValueError('the next node failed')

    sound.onData = lambda data: broken(data) if data else None

    with pytest.raises(ValueError, match='the next node failed'):
        _send(sound)

    assert ffmpeg['warnings'] == []


def test_a_consumer_that_has_all_it_wants_is_told_nothing(ffmpeg):
    """end_decoding() ends ffmpeg early: what the rest of the file holds is not its concern."""
    ffmpeg.update(said=_PARTIAL)
    frames = _frames()
    frames.writeAVI(AVI_ACTION.BEGIN, 'video/mp4', b'')
    frames.writeAVI(AVI_ACTION.WRITE, 'video/mp4', _TS)
    frames._ended_by_consumer = True

    frames.writeAVI(AVI_ACTION.END, 'video/mp4', b'')

    assert ffmpeg['warnings'] == []


def test_the_next_stream_starts_clean(ffmpeg):
    """One reader serves many files: a whole one after a damaged one leaves no warning."""
    ffmpeg.update(out=b'sound', said=_PARTIAL)
    sound = _send(_Sound())
    ffmpeg.update(out=b'sound', said=b'')

    _send(sound)

    assert len(ffmpeg['warnings']) == 1
