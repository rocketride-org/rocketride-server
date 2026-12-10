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
The video composer's encoder is the server's RR_MEDIA_FFMPEG, else imageio-ffmpeg's bundled binary, else ``ffmpeg``.

``IMAGEIO_FFMPEG_EXE`` from the engine's environment never chooses the binary. Each test runs the node's
own ``_encode_video`` with only the process start replaced: the command it would start is recorded.
"""

from __future__ import annotations

import importlib
import os
import subprocess
from types import SimpleNamespace

import pytest


def _bundled_path() -> str:
    """The bundled binary imageio-ffmpeg ships, from the private names the lookup relies on (pinned here)."""
    from imageio_ffmpeg._definitions import FNAME_PER_PLATFORM, get_platform
    from imageio_ffmpeg._utils import _get_bin_dir

    path = os.path.join(_get_bin_dir(), FNAME_PER_PLATFORM[get_platform()])
    assert os.path.isfile(path), 'the engine ships imageio-ffmpeg with its bundled binary'
    return path


def _encoder_started(monkeypatch) -> str:
    """Run the node's encode over one frame and return the executable it started."""
    module = importlib.import_module('nodes.video_composer.IInstance')
    started = []

    class _Proc:
        """A finished encoder: no output, exit 0."""

        returncode = 0

        def communicate(self, input=None, timeout=None):
            """The encoder's output and error streams."""
            return b'', b''

    def popen(cmd, **_kwargs):
        """The process API's start, recording the command."""
        started.append(cmd)
        return _Proc()

    monkeypatch.setattr(module.IInstance, 'process', SimpleNamespace(popen=popen))
    inst = module.IInstance()
    inst._codec = sorted(module.IInstance._ALLOWED_CODECS)[0]
    inst._crf, inst._fps, inst._image_mime = 23, 24, 'image/png'
    assert inst._encode_video([b'frame']) == b''
    (cmd,) = started
    return cmd[0]


def test_imageio_ffmpeg_exe_never_chooses_the_encoder(monkeypatch):
    """With no server setting, the bundled binary is started, never the one IMAGEIO_FFMPEG_EXE names."""
    module = importlib.import_module('nodes.video_composer.IInstance')
    monkeypatch.setattr(module, 'media_ffmpeg', lambda: None, raising=False)
    monkeypatch.setenv('IMAGEIO_FFMPEG_EXE', '/from/the/environment/ffmpeg')
    assert _encoder_started(monkeypatch) == _bundled_path()


def test_the_server_setting_chooses_the_encoder(monkeypatch):
    """The server's RR_MEDIA_FFMPEG (--media-ffmpeg) is started, whatever IMAGEIO_FFMPEG_EXE says."""
    module = importlib.import_module('nodes.video_composer.IInstance')
    monkeypatch.setattr(module, 'media_ffmpeg', lambda: '/opt/ffmpeg/bin/ffmpeg', raising=False)
    monkeypatch.setenv('IMAGEIO_FFMPEG_EXE', '/from/the/environment/ffmpeg')
    assert _encoder_started(monkeypatch) == '/opt/ffmpeg/bin/ffmpeg'


def test_with_no_bundled_binary_the_encoder_is_the_bare_name(monkeypatch, tmp_path):
    """No bundled binary: the bare name, resolved on PATH when the process starts; no probe is started to find one."""
    import imageio_ffmpeg._utils as imageio_utils

    module = importlib.import_module('nodes.video_composer.IInstance')
    monkeypatch.setattr(module, 'media_ffmpeg', lambda: None, raising=False)
    monkeypatch.setattr(imageio_utils, '_get_bin_dir', lambda: str(tmp_path))
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: pytest.fail('the lookup started a process'))
    assert _encoder_started(monkeypatch) == 'ffmpeg'


def test_with_no_binaries_package_the_encoder_is_the_bare_name(monkeypatch):
    """imageio-ffmpeg without its binaries package: the bare name, as before, not an error."""
    import imageio_ffmpeg._utils as imageio_utils

    module = importlib.import_module('nodes.video_composer.IInstance')
    monkeypatch.setattr(module, 'media_ffmpeg', lambda: None, raising=False)

    def no_binaries():
        raise ModuleNotFoundError("No module named 'imageio_ffmpeg.binaries'")

    monkeypatch.setattr(imageio_utils, '_get_bin_dir', no_binaries)
    assert _encoder_started(monkeypatch) == 'ffmpeg'
