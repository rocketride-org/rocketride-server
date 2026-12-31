# =============================================================================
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
An engine that exits with a pipeline still loaded stops its idle sweep before Python shuts down.

The sweep is an engine thread that ends idle node globals, so it calls into
Python. A sweep that falls into the shutdown needs a 15 minute idle pipeline,
which no test can wait for, so these tests read the order of the engine's own
log lines from a real engine child. The wait for a sweep inside a node is
covered in C++ (engine-lib/test/store/tests/controls.cpp).
"""

from __future__ import annotations

import sys
from typing import List

import pytest

pytest.importorskip('engLib')

from tests.rocketlib.test_frame_injection import _server_lines  # noqa: E402

# The child leaves the pipeline loaded: nothing calls endLoad
LEFT_LOADED = """
import atexit

loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
atexit.register(engLib.debug, 'ATEXIT HANDLER')
"""

STOPPED = 'The IGlobal sweep thread is stopped'
GAVE_UP = 'The IGlobal sweep did not end within'


def _run(tmp_path, body: str = '') -> List[str]:
    """The lines of a real engine child that runs ``body`` and exits with a pipeline loaded."""
    return _server_lines(tmp_path, LEFT_LOADED + body, check=True, trace='debugOut,python')


def _only(lines: List[str], text: str) -> int:
    """The index of the one line that holds ``text``."""
    found = [index for index, line in enumerate(lines) if text in line]
    assert len(found) == 1, f'{text!r} is in {len(found)} lines, expected one'
    return found[0]


def test_the_sweep_is_stopped_before_the_atexit_handlers(tmp_path):
    """The sweep thread is gone when the exit goes on past the script's own threads."""
    lines = _run(tmp_path)
    assert _only(lines, STOPPED) < _only(lines, 'ATEXIT HANDLER')


def test_the_sweep_is_stopped_when_pythons_own_step_raises(tmp_path):
    """The stop follows threading._shutdown, and runs also when that raises."""
    lines = _run(
        tmp_path,
        """
import threading

def boom():
    raise RuntimeError('SHUTDOWN STEP RAISES')

threading._register_atexit(boom)
""",
    )
    assert [line for line in lines if 'SHUTDOWN STEP RAISES' in line]
    assert _only(lines, STOPPED) < _only(lines, 'ATEXIT HANDLER')


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='forks a child of a process with threads')
def test_a_forked_child_does_not_wait_for_a_sweep_it_does_not_have(tmp_path):
    """A forked child runs threading._shutdown too, but the sweep thread stayed in its parent."""
    lines = _run(
        tmp_path,
        """
import multiprocessing

child = multiprocessing.get_context('fork').Process(target=print, args=('FORKED CHILD',), kwargs={'flush': True})
child.start()
child.join()
assert child.exitcode == 0, child.exitcode
""",
    )
    _only(lines, 'FORKED CHILD')
    assert not [line for line in lines if GAVE_UP in line]
    _only(lines, STOPPED)
