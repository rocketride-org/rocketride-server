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

"""A media_inspect object whose work failed fails; it never completes with nothing in it.

No real ffmpeg: each case hands the node a failing stand-in for the one dependency
it exercises (the probe's process runner, the still cutter).
"""

import importlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from .test_streams import NODE, node

#: A minimal JPEG: the start and end markers are all the still path checks.
_JPEG = b'\xff\xd8\xff\xd9'


def _ffmpeg_cannot_read(cmd, **kwargs):
    """``ffmpeg -i`` on input it cannot parse: exit 1, no ``Input #0`` header, the reason on stderr."""
    return subprocess.CompletedProcess(
        cmd, 1, stdout='', stderr=f'{cmd[-1]}: Invalid data found when processing input\n'
    )


def test_a_probe_of_input_ffmpeg_cannot_read_fails(tmp_path):
    """Without PyAV the probe reads ``ffmpeg -i``; input it cannot open is an error, not an empty recording."""
    module = importlib.import_module(NODE + '._support.media')
    broken = tmp_path / 'broken.mp4'
    broken.write_bytes(b'not a recording')
    with pytest.raises(RuntimeError, match='Invalid data found'):
        module._probe_ffmpeg(broken, process=SimpleNamespace(run=_ffmpeg_cannot_read))


def _stills(monkeypatch, tmp_path, cut, stills):
    """Run the stills operation of a fresh instance with ``cut`` as the still cutter; return the instance and result."""
    module = importlib.import_module(NODE + '.media')
    monkeypatch.setattr(module, 'cut_still', cut)
    instance = node({'mode': 'stills', 'stills': stills})
    # The request's values reach the operation as text, a list as its JSON (flush builds this context)
    ctx = {'stills': json.dumps(stills)}
    try:
        result = instance._stills(
            ctx, 'source.mp4', tmp_path / 'source.mp4', {'has_video': True, 'width': 320, 'height': 180}
        )
    finally:
        instance.close()
    return instance, result


def test_stills_fail_when_no_still_could_be_cut(monkeypatch, tmp_path):
    """No ffmpeg: every still fails, so the object fails with each reason rather than completing empty."""

    def no_ffmpeg(*args, **kwargs):
        raise FileNotFoundError(2, 'No such file or directory', 'ffmpeg')

    stills = [{'id': 'poster', 't_ms': 500}, {'id': 'thumb', 't_ms': 900}]
    with pytest.raises(RuntimeError, match=r'no still could be cut.*poster.*No such file.*thumb'):
        _stills(monkeypatch, tmp_path, no_ffmpeg, stills)


def test_stills_that_partly_fail_still_answer_with_the_rest(monkeypatch, tmp_path):
    """One still failing does not discard the others: the result lists it under ``failed``."""

    def cut(src, at_ms, *args, **kwargs):
        if at_ms == 900:
            raise RuntimeError('no frame at 900 ms')
        return _JPEG

    stills = [{'id': 'poster', 't_ms': 500}, {'id': 'thumb', 't_ms': 900}]
    instance, result = _stills(monkeypatch, tmp_path, cut, stills)

    assert result['streamed'] == ['poster'] and result['failed'] == ['thumb']
    assert instance.instance.files['poster.jpg'] == bytearray(_JPEG)
