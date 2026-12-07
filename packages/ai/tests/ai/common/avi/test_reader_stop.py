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

"""AVIReader.stop() ends a piped ffmpeg only when it stalls, and says so (#3851).

A slow consumer keeps ffmpeg blocked writing its output, so a fixed wait killed a
decoder that was still working and the stream ended as a success with its tail
missing. The decoder here is a shell script standing in for ffmpeg.
"""

import subprocess
import sys
import threading
import time

import pytest

from ai.common.avi import reader as R

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='the stand-in decoder is a shell script')

OUTPUT = 64 * 16 * 1024  # 64 reads of the reader's 16 KiB chunk


class _Collector(R.AVIReader):
    """Counts the bytes that reach onData(); ``delay`` holds each callback."""

    def __init__(self, delay=lambda n: 0.0):
        super().__init__([], name='probe')
        self.received = 0
        self.calls = 0
        self.delivering = threading.Event()
        self._delay = delay

    def onData(self, data):
        if data is None:
            return
        self.delivering.set()
        time.sleep(self._delay(self.calls))
        self.calls += 1
        self.received += len(data)

    def onInfo(self, info):
        pass


def _decoder(tmp_path, monkeypatch, body):
    """Make ``body`` the decoder the reader starts; it ignores its stdin."""
    script = tmp_path / 'ffmpeg'
    script.write_text(f'#!/bin/sh\n{body}\n')
    script.chmod(0o755)
    monkeypatch.setattr(R.ffmpeg, 'get_ffmpeg_exe', lambda: str(script))
    monkeypatch.setattr(R.AVIReader, '_detect_media_format_and_stdin_compat', lambda self, data: ('mpegts', True))


def test_a_slow_consumer_gets_the_whole_stream(tmp_path, monkeypatch):
    _decoder(tmp_path, monkeypatch, f'exec head -c {OUTPUT} /dev/zero')
    monkeypatch.setattr(R.AVIReader, 'STALL_TIMEOUT', 0.3)
    # The first callback alone outlasts the timeout; the rest add up past it
    reader = _Collector(delay=lambda n: 0.6 if n == 0 else 0.02)

    reader.start()
    reader.write(b'\x47' * 188)
    # stop() starts inside the first callback, not before the decoder has written anything
    assert reader.delivering.wait(10)
    reader.stop()

    assert reader.received == OUTPUT


def test_a_stalled_decoder_is_ended_and_the_stop_fails(tmp_path, monkeypatch):
    _decoder(tmp_path, monkeypatch, 'exec sleep 30')
    monkeypatch.setattr(R.AVIReader, 'STALL_TIMEOUT', 0.3)
    reader = _Collector()

    reader.start()
    reader.write(b'\x47' * 188)
    process = reader._ffmpeg_process
    started = time.monotonic()
    with pytest.raises(RuntimeError, match='produced no output'):
        reader.stop()

    assert time.monotonic() - started < 5
    assert process.poll() is not None


def test_end_decoding_before_ffmpeg_starts_skips_the_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(R.AVIReader, '_detect_media_format_and_stdin_compat', lambda self, data: (None, False))
    started = threading.Event()
    monkeypatch.setattr(R.AVIReader, '_start_decoder', lambda self: started.set())
    reader = _Collector()

    reader.start()
    reader.write(b'partial')
    reader.end_decoding()
    reader.stop()

    assert not started.is_set()


def test_the_stand_in_decoder_runs(tmp_path, monkeypatch):
    """Guards the two tests above against a decoder that never starts."""
    _decoder(tmp_path, monkeypatch, 'printf ok')
    out = subprocess.run([R.ffmpeg.get_ffmpeg_exe()], input=b'', capture_output=True, timeout=5)
    assert out.stdout == b'ok'
