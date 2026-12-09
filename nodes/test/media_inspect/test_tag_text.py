# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A title tag that is not UTF-8 never fails a levels or probe request (#3869)."""

import os
import subprocess
from types import SimpleNamespace

import pytest

from media_inspect import measure
from media_inspect._support.media import ffmpeg_exe, probe

# The node's process.run takes subprocess.run's arguments
PROCESS = SimpleNamespace(run=subprocess.run)


@pytest.fixture(scope='module')
def tagged(tmp_path_factory):
    """A 1 s MKV with a tone, a picture and a title whose bytes are not UTF-8."""
    path = tmp_path_factory.mktemp('tags') / 'clip.mkv'
    args = [
        ffmpeg_exe(),
        '-hide_banner',
        '-nostdin',
        '-y',
        '-f',
        'lavfi',
        '-i',
        'sine=frequency=440:duration=1',
        '-f',
        'lavfi',
        '-i',
        'testsrc=size=64x64:rate=10:duration=1',
        '-metadata',
        b'title=clip \xff\xfe end',
        str(path),
    ]
    subprocess.run([os.fsencode(a) for a in args], check=True, capture_output=True)
    return path


def test_rms_level_reads_a_file_whose_title_is_not_utf8(tagged):
    assert measure.rms_level(tagged, 200, process=PROCESS) is not None


def test_detect_scenes_reads_a_file_whose_title_is_not_utf8(tagged):
    assert isinstance(measure.detect_scenes(tagged, process=PROCESS), list)


def test_probe_reads_a_file_whose_title_is_not_utf8(tagged):
    assert probe(tagged, process=PROCESS)['duration_ms'] > 0
