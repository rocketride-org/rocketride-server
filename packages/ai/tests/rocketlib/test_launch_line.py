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
The launch line, the engine's half: a real engine child started with ``--launch-line``.

The engine reads one line from its stdin in ``engine::init``, before the
monitor, Python, the stdin monitor or any node: bounded in size and in time,
parsed, version checked, and held in memory. A line that does not come, or
comes wrong, refuses the run with the cause on the ``>EXIT`` frame and never
a value. A child process a node starts inherits a stdin that holds nothing
of the line. Each test runs the engine executable this suite runs in on a
small script, as the server launches it (``--monitor=app``).
"""

from __future__ import annotations


import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

import pytest

engLib = pytest.importorskip('engLib')

#: A value only the line carries: it must never reach the output or a child.
MARKER = 'launch-line-marker-4c1e-never-seen'

#: The token the line's egress section carries.
TOKEN = 'per-launch-token-9d2a-never-seen'

#: The line, as the server writes it.
LINE = (
    '{"v":1,"env":{"ROCKETRIDE_SECRET":"' + MARKER + '"},'
    '"egress":{"runtime":"spawn","host":"127.0.0.1","ports":{"http":7480},"token":"' + TOKEN + '"}}\n'
).encode('ascii')

#: The script the engine runs once the line is read; never reached when it is refused.
RAN = 'print("SCRIPT RAN", flush=True)\n'


#: The engine's one read from stdin takes at most this many bytes (launch.cpp's ChunkBytes).
CHUNK_BYTES = 64 * 1024


def _run(
    tmp_path: Path,
    body: str,
    line: Optional[bytes],
    close: bool = True,
    timeout: float = 120,
    from_file: bool = False,
) -> Tuple[List[str], float]:
    """
    Run a real engine child with ``--launch-line`` on ``body``, feeding ``line`` on its stdin.

    Args:
        tmp_path: Where the script and the captured output go.
        body: The script the engine runs.
        line: What is written to the engine's stdin; None writes nothing.
        close: Close stdin once written. False keeps it open and empty until
            the engine ends, as a server that never writes the line would.
        timeout: How long the child may run, the delivery of ``line``
            included (a hang fails the test).
        from_file: stdin is a regular file holding ``line`` instead of a pipe,
            so each read takes all it asks for and what is left stays unread.

    Returns:
        ``(lines, seconds)``: the engine's stdout and stderr lines, and how
        long it ran.
    """
    script = tmp_path / 'child.py'
    script.write_text(body, encoding='utf-8')
    out_path, err_path = tmp_path / 'stdout.txt', tmp_path / 'stderr.txt'
    in_path = tmp_path / 'stdin.bin'
    if from_file:
        in_path.write_bytes(line or b'')
    with open(out_path, 'wb') as out, open(err_path, 'wb') as err:
        source = open(in_path, 'rb') if from_file else subprocess.PIPE
        started = time.monotonic()
        try:
            child = subprocess.Popen(
                [sys.executable, str(script), '--monitor=app', '--trace=debugOut', '--launch-line'],
                stdin=source,
                stdout=out,
                stderr=err,
            )
        finally:
            if from_file:
                # The child holds its own handle on the file
                source.close()
        try:
            if from_file:
                child.wait(timeout=timeout)
            elif close:
                # Written and closed by a thread of its own, and waited for under
                # one timeout, so an engine that stops reading cannot block the
                # write past it on any platform (communicate() writes stdin
                # synchronously on Windows); a broken pipe (the engine refused
                # the line and ended) is ignored
                def deliver() -> None:
                    try:
                        if line is not None:
                            child.stdin.write(line)
                            child.stdin.flush()
                    except OSError:
                        pass
                    finally:
                        try:
                            child.stdin.close()
                        except OSError:
                            pass

                writer = threading.Thread(target=deliver, daemon=True)
                writer.start()
                child.wait(timeout=timeout)
                writer.join(max(0.0, timeout - (time.monotonic() - started)))
            else:
                if line is not None:
                    try:
                        child.stdin.write(line)
                        child.stdin.flush()
                    except OSError:
                        # The engine refused the line and ended before taking all of it
                        pass
                child.wait(timeout=timeout)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            if child.stdin is not None and not child.stdin.closed:
                try:
                    child.stdin.close()
                except OSError:
                    pass
        seconds = time.monotonic() - started
    text = out_path.read_bytes() + b'\n' + err_path.read_bytes()
    return text.decode('utf-8', errors='replace').splitlines(), seconds


def _exit_frame(lines: List[str]) -> str:
    """The engine's one ``>EXIT`` frame."""
    frames = [line for line in lines if line.startswith('>EXIT')]
    assert len(frames) == 1, f'exit frames: {frames!r}'
    return frames[0]


def _assert_refused(lines: List[str], cause: str) -> None:
    """The run was refused with ``cause`` on its exit frame, the script never ran, and no value got out."""
    assert cause in _exit_frame(lines)
    assert not any('SCRIPT RAN' in line for line in lines)
    assert not any(MARKER in line or TOKEN in line for line in lines)


@pytest.mark.full
def test_a_line_that_never_comes_refuses_the_run_after_the_timeout(tmp_path):
    """An open, empty stdin: the engine waits its 10 s, then exits with the cause; the script never runs.

    Today: the engine does not know ``--launch-line``; it never reads stdin
    and runs the script, so there is no such cause on the exit frame.
    """
    lines, seconds = _run(tmp_path, RAN, None, close=False)

    _assert_refused(lines, 'no launch line on stdin within 10 s')
    assert 9.0 <= seconds < 60, seconds


@pytest.mark.full
def test_stdin_closed_before_the_line_refuses_the_run_at_once(tmp_path):
    """A server that ends before it writes: EOF is the cause, without waiting out the timeout.

    Today: the script runs, and the exit frame says it completed.
    """
    lines, seconds = _run(tmp_path, RAN, None)

    _assert_refused(lines, 'stdin closed before the launch line arrived')
    assert seconds < 9.0, seconds


@pytest.mark.parametrize(
    'line, cause',
    [
        (f'not json {MARKER}\n'.encode('ascii'), 'the launch line is not valid JSON'),
        (f'["{MARKER}"]\n'.encode('ascii'), 'the launch line is not a JSON object'),
        (f'{{"v":2,"env":{{"ROCKETRIDE_A":"{MARKER}"}}}}\n'.encode('ascii'), 'the launch line has an unknown version'),
        (f'{{"v":1,"env":{{"ROCKETRIDE_A":7}},"x":"{MARKER}"}}\n'.encode('ascii'), 'env is not an object of strings'),
        (LINE + b'more\n', 'data follows the launch line on stdin'),
        (
            b'{"v":1,"env":{"ROCKETRIDE_A":"' + MARKER.encode('ascii') + b'x' * (1024 * 1024) + b'"}}\n',
            'the launch line is over its cap of 1048576 bytes',
        ),
        # The whole line is one JSON value: a token or a comment after it is no valid line
        (
            f'{{"v":1,"env":{{"ROCKETRIDE_A":"{MARKER}"}}}}garbage\n'.encode('ascii'),
            'the launch line is not valid JSON',
        ),
        (
            f'{{"v":1,"env":{{"ROCKETRIDE_A":"{MARKER}"}}}} /* x */\n'.encode('ascii'),
            'the launch line is not valid JSON',
        ),
    ],
    ids=[
        'not-json',
        'not-object',
        'unknown-version',
        'env-not-strings',
        'data-after',
        'over-cap',
        'token-after-value',
        'comment-after-value',
    ],
)
def test_a_line_that_comes_wrong_refuses_the_run_naming_the_cause_and_never_a_value(tmp_path, line, cause):
    """Each malformed line is refused on the exit frame; no byte of it reaches the output.

    Today: the engine ignores its stdin, runs the script, and completes.
    """
    lines, _ = _run(tmp_path, RAN, line)

    _assert_refused(lines, cause)


def test_a_valid_line_with_whitespace_after_its_value_runs(tmp_path):
    """Spaces and a tab after the value, then CRLF: still one JSON value, so the line is taken and the script runs.

    The pair of ``token-after-value``: only non-whitespace after the value is refused.
    """
    lines, _ = _run(tmp_path, RAN, LINE[:-1] + b' \t \r\n')

    assert 'SCRIPT RAN' in lines, lines
    assert 'launch line' not in _exit_frame(lines)
    assert not any(MARKER in line or TOKEN in line for line in lines)


def test_data_after_a_line_that_fills_the_first_read_exactly_is_refused(tmp_path):
    """A valid line and its newline fill the engine's first 64 KiB read exactly; the bytes after it are still refused.

    stdin is a regular file, so the first read takes exactly the line and
    ``MORE`` stays unread in the file: only a look past the read's end finds
    it. Before round 1: the read ended on the newline, the engine accepted
    the line and ran the script, and ``MORE`` was left for a later child.
    """
    head = b'{"v":1,"env":{"ROCKETRIDE_A":"' + MARKER.encode('ascii')
    tail = b'"}}'
    text = head + b'x' * (CHUNK_BYTES - 1 - len(head) - len(tail)) + tail
    assert len(text) + 1 == CHUNK_BYTES

    lines, _ = _run(tmp_path, RAN, text + b'\nMORE', from_file=True)

    _assert_refused(lines, 'data follows the launch line on stdin')


def test_the_line_is_held_in_memory_and_a_nodes_child_reads_nothing_of_it(tmp_path):
    """The engine holds the egress section (``engLib.launchEgress``); a child that reads its inherited stdin gets EOF.

    The child reads until EOF (the test closes stdin after the line): it
    finds nothing, because the engine consumed exactly the line at init.
    Today: ``engLib.launchEgress`` does not exist, and the child reads the
    whole line, the marker included.
    """
    body = f"""
import os, subprocess, engLib
section = engLib.launchEgress()
held = section is not None and section.get('token') == {TOKEN!r}
print('EGRESS-HOST', None if section is None else section.get('host'), 'TOKEN-HELD', held, flush=True)
command = 'more' if os.name == 'nt' else 'cat'
seen = subprocess.run(command, shell=True, capture_output=True, timeout=60).stdout
print('CHILD-READ', len(seen.strip()), {MARKER!r}.encode() in seen, flush=True)
"""
    lines, _ = _run(tmp_path, body, LINE)

    assert 'EGRESS-HOST 127.0.0.1 TOKEN-HELD True' in lines, lines
    assert 'CHILD-READ 0 False' in lines, lines
    assert not any(MARKER in line or TOKEN in line for line in lines)
    # The run itself was not refused
    assert 'launch line' not in _exit_frame(lines)
