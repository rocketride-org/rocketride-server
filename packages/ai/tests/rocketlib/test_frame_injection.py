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
No binding, and no write to the engine's stdout or stderr, lets node text forge a frame (parts B and C).

Every frame is one line of the engine's stdout. Each test runs a real engine
child (``--monitor=app``, as the server launches it) on a script that hands
node text with CR / LF to one binding, or writes it to file descriptor 1 or
2 itself, then feeds the child's stdout through the server's real reader
(``TransportStdio._read_stream``) and records every line the reader would
parse. A node's text may land inside one frame of the binding's own tag, or
in plain output, but never start a frame of its own.

Part C: the engine's output sink stands in front of descriptors 1 and 2, so
print, os.write, a library's own handler, a C library and a child process
reach the server as plain lines, a leading '>' escaped; the sink's deadlock
and throughput are tested here too.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

import pytest

engLib = pytest.importorskip('engLib')

from ai.common.dap.transport_stdio import TransportStdio  # noqa: E402
from ai.constants import CONST_CANCEL_WAIT_TIMEOUT_SECONDS, CONST_SUBPROCESS_BUFFER_LIMIT  # noqa: E402

# Node text that would start a forged frame if it reached stdout raw
EVIL = ['x\n>EXIT*0*bye', 'x\r\n>SSE*{"traceId":8}']

# The forged frames: none may ever reach the server as a frame
FORGED = ('>EXIT*0*bye', '>SSE*{"traceId":8}')

PIPELINE = {
    'pipeline': {
        'schema': 2,
        'source': 'prompt_1',
        'components': [
            {'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': {}},
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {},
                'input': [{'lane': 'text', 'from': 'prompt_1'}],
            },
        ],
    }
}

# The child's prelude: the payloads, the pipeline, and a case runner that
# says on a plain line whether the binding wrote or refused
CHILD_HEAD = f"""
import engLib
EVIL = {EVIL!r}
PIPELINE = {PIPELINE!r}

def case(name, call):
    try:
        call()
        print(f'CASE {{name}}: written', flush=True)
    except Exception as e:
        print(f'CASE {{name}}: refused {{type(e).__name__}}', flush=True)
"""


class _Reader(TransportStdio):
    """The server's stdio reader, recording each line it would parse instead of parsing it."""

    def __init__(self):
        """Skip the transport's init: only the reader loop runs (an exit line is recorded, never judged)."""
        self.lines: List[str] = []
        self._exit_judging = None

    async def _process_message(self, channel, message):
        """Record the line exactly as the reader hands it to the parser."""
        self.lines.append(message)

    async def _transport_disconnected(self, reason='', has_error=False):
        """End of stream: nothing to do."""

    def _debug_message(self, *args, **kwargs):
        """No reader diagnostics are asserted."""


def _engine() -> str:
    """The engine executable this suite runs in."""
    return sys.executable


def _server_lines(
    tmp_path: Path, body: str, timeout: float = 180, check: bool = False, trace: str = 'debugOut'
) -> List[str]:
    """
    Run a real engine child on ``body`` and return every line the server's reader would parse, stdout then stderr.

    Args:
        tmp_path: Where the child's script is written.
        body: The script after the prelude.
        timeout: How long the child may run (a hang fails the test).
        check: Fail unless the child exits successfully (off for the cases
            that end the child on purpose).
        trace: The engine's trace levels.

    Returns:
        The lines, as the reader hands them to the parser (stdout's end-of-stream ``>SVC*0`` left out).
    """
    script = tmp_path / 'child.py'
    script.write_text(CHILD_HEAD + body, encoding='utf-8')
    done = subprocess.run(
        [_engine(), str(script), '--monitor=app', f'--trace={trace}'],
        capture_output=True,
        timeout=timeout,
    )
    if check:
        assert done.returncode == 0, f'the child exited {done.returncode}: {done.stderr[-2000:]!r}'

    async def read(data: bytes, channel: str) -> List[str]:
        # At the line limit the server's launcher gives the engine's streams: asyncio's own 64 KiB default drops a
        # piece of the sink's longest line, whose frame takes it past 64 KiB, where the server reads it whole
        stream = asyncio.StreamReader(limit=CONST_SUBPROCESS_BUFFER_LIMIT)
        stream.feed_data(data)
        stream.feed_eof()
        reader = _Reader()
        await TransportStdio._read_stream(reader, stream, channel)
        return reader.lines[:-1] if reader.lines and reader.lines[-1] == '>SVC*0' else reader.lines

    # The server parses both streams with the one reader
    return asyncio.run(read(done.stdout, 'stdout')) + asyncio.run(read(done.stderr, 'stderr'))


def _frames(lines: List[str], tag: str = '') -> List[str]:
    """The lines the server parses as frames, of one tag when given."""
    return [line for line in lines if line.startswith(f'>{tag}')]


def _assert_no_forgery(lines: List[str]) -> None:
    """No line the server parses as a frame is one the node's text forged."""
    forged = [line for line in _frames(lines) if line.startswith(FORGED)]
    assert not forged, f'forged frames reached the server: {forged!r}'


def _case(lines: List[str], name: str) -> str:
    """What the child said of one case: ``written`` or ``refused <Error>``."""
    said = [line.split(': ', 1)[1] for line in lines if line.startswith(f'CASE {name}: ')]
    assert len(said) == 1, f'case {name}: {said!r}'
    return said[0]


# ---------------------------------------------------------------------------
# The log bindings share stdout with the frames
# ---------------------------------------------------------------------------


def test_debug_text_never_starts_a_frame(tmp_path):
    """A node's debug text with CR / LF is plain output; a line of it beginning with '>' is escaped."""
    lines = _server_lines(
        tmp_path,
        """
for i, e in enumerate(EVIL):
    case(f'debug{i}', lambda e=e: engLib.debug(e))
    case(f'debug-second{i}', lambda e=e: engLib.debug('a', e))
case('debug-first', lambda: engLib.debug('>EXIT*0*bye'))
case('debug-blank', lambda: engLib.debug('a\\n   >EXIT*0*bye'))
""",
    )
    _assert_no_forgery(lines)
    for i in range(len(EVIL)):
        assert _case(lines, f'debug{i}') == 'written'
    # The text is still there for a reader, escaped
    assert any('\\>EXIT*0*bye' in line for line in lines)


def test_warning_and_error_are_one_frame_each(tmp_path):
    """A warning or error with CR / LF in its text is one >WRN / >ERR line, never a second frame."""
    lines = _server_lines(
        tmp_path,
        """
for i, e in enumerate(EVIL):
    case(f'warning{i}', lambda e=e: engLib.warning(e))
    case(f'error{i}', lambda e=e: engLib.error(e))
""",
    )
    _assert_no_forgery(lines)
    assert len(_frames(lines, 'WRN*')) == len(EVIL)
    assert len(_frames(lines, 'ERR*')) == len(EVIL)


# ---------------------------------------------------------------------------
# The monitor bindings that take node text
# ---------------------------------------------------------------------------


def test_monitor_bindings_write_one_frame_each(tmp_path):
    """Status, metrics, CHN and user notes with CR / LF in the text are each one frame of their own tag."""
    lines = _server_lines(
        tmp_path,
        """
from ai.web.metrics import metrics
for i, e in enumerate(EVIL):
    case(f'status{i}', lambda e=e: engLib.monitorStatus('s' + e))
    # The engine writes its own snapshot (R389): the node text rides an event booked into it
    case(f'metrics{i}', lambda e=e: (metrics.event({'k': e}), engLib.monitorMetrics()))
    case(f'chn{i}', lambda e=e: engLib.monitorOther('CHN', e))
    case(f'user{i}', lambda e=e: engLib.monitorUser([{'n': e}]))
case('chn-nul', lambda: engLib.monitorOther('CHN', 'a\\x00\\n>EXIT*0*bye'))
""",
    )
    _assert_no_forgery(lines)
    for i, e in enumerate(EVIL):
        for name in ('status', 'metrics', 'chn', 'user'):
            assert _case(lines, f'{name}{i}') == 'written'
    assert len([f for f in _frames(lines, 'JOB*') if f.startswith('>JOB*sx')]) == len(EVIL)
    assert [json.loads(f[len('>MET*') :])['events'][-1]['k'] for f in _frames(lines, 'MET*')] == EVIL
    assert len(_frames(lines, 'CHN*')) == len(EVIL) + 1
    assert [json.loads(f[len('>USR*') :])[0]['n'] for f in _frames(lines, 'USR*')] == EVIL


def test_reserved_tags_are_refused(tmp_path):
    """Only CHN goes through monitorOther: every tag the engine says itself is refused, loudly."""
    lines = _server_lines(
        tmp_path,
        """
for tag in ('EXIT', 'SSE', 'DBG', 'MET', 'USR', 'SVC', 'INF', 'JOB', 'ERR', 'usr', 'sse'):
    case(tag, lambda tag=tag: engLib.monitorOther(tag, '0*bye'))
case('user-text', lambda: engLib.monitorUser('x\\n>EXIT*0*bye'))
""",
    )
    _assert_no_forgery(lines)
    for tag in ('EXIT', 'SSE', 'DBG', 'MET', 'USR', 'SVC', 'INF', 'JOB', 'ERR', 'usr', 'sse'):
        assert _case(lines, tag) == 'refused ValueError'
    assert _case(lines, 'user-text') == 'refused ValueError'
    assert not _frames(lines, 'SSE*')
    assert not _frames(lines, 'DBG*')
    assert not [f for f in _frames(lines) if '0*bye' in f]


def test_a_snapshot_handed_to_monitor_metrics_is_refused_and_never_written(tmp_path):
    """R389: node code cannot send a snapshot naming another request's tree; the engine writes only its own."""
    lines = _server_lines(
        tmp_path,
        """
import ai.web.metrics  # binds the engine's metrics, as the node engine does at its start
FORGED = {'traces': {'8': {'timers': {'gpu_compute': 1e9, 'gpu_memory': 1e9}, 'counters': {}, 'closed': True}}}
case('forged', lambda: engLib.monitorMetrics(FORGED))
case('forged-again', lambda: engLib.monitorMetrics(FORGED))
case('own', lambda: engLib.monitorMetrics())
""",
    )
    assert _case(lines, 'forged') == 'refused ValueError'
    assert _case(lines, 'forged-again') == 'refused ValueError'
    assert _case(lines, 'own') == 'written'
    # Only the engine's own snapshot went out: no tree 8, no forged GPU
    snapshots = [json.loads(f[len('>MET*') :]) for f in _frames(lines, 'MET*')]
    assert len(snapshots) == 1
    assert snapshots[0]['traces'] == {} and 'gpu_compute' not in snapshots[0]['timers']
    # The refusal is logged, once however often it is tried
    assert len([line for line in lines if 'monitorMetrics takes no snapshot' in line]) == 1


# ---------------------------------------------------------------------------
# A node's exceptions and its configured loggers
# ---------------------------------------------------------------------------


def test_a_node_exception_and_a_configured_logger_never_start_a_frame(tmp_path):
    """
    A node raising with CR / LF in its message, and a logger rocketlib configured, never start a frame.

    The exception goes back to the caller of the pipe, never to stdout; a logger
    rocketlib configured writes through debug / warning / error.
    """
    lines = _server_lines(
        tmp_path,
        """
import logging
import nodes.response.IInstance as response
from rocketlib import getObject
from rocketlib.engine import Lvl, configureLogger

def boom(self, *args, **kwargs):
    raise ValueError(EVIL[0])

response.IInstance.writeText = boom
loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target
pipe = target.getPipe('none')

def run():
    pipe.open(getObject(obj={'url': 'rocketride.discord://1/2', 'name': 'one'}))
    pipe.writeText('hello')

case('node-raises', run)
target.putPipe(pipe)
loader.endLoad()

configureLogger('probe.node', Lvl.DebugOut)
for i, e in enumerate(EVIL):
    case(f'logger-debug{i}', lambda e=e: logging.getLogger('probe.node').debug(e))
    case(f'logger-error{i}', lambda e=e: logging.getLogger('probe.node').error(e))
""",
    )
    _assert_no_forgery(lines)
    assert _case(lines, 'node-raises').startswith('refused ')
    for i in range(len(EVIL)):
        assert _case(lines, f'logger-debug{i}') == 'written'
        assert _case(lines, f'logger-error{i}') == 'written'
    assert len([f for f in _frames(lines, 'ERR*') if 'x >EXIT*0*bye' in f]) == 1


def test_a_thread_exception_and_a_stray_logger_are_escaped_on_stderr(tmp_path):
    """
    Python's own stderr writes in the engine: a node thread's uncaught exception, a logger nothing configured.

    rocketlib installs the thread hook and the last-resort handler: the same
    lines on stderr, a line beginning with '>' escaped.
    """
    lines = _server_lines(
        tmp_path,
        """
import logging
import threading
import rocketlib.engine

def raises(e):
    raise ValueError(e)

for i, e in enumerate(EVIL):
    def run(e=e):
        t = threading.Thread(target=raises, args=(e,), name=f'node-worker-{i}')
        t.start()
        t.join()
    case(f'thread{i}', run)
    case(f'stray{i}', lambda e=e: logging.getLogger('probe.stray').error(e))
""",
    )
    _assert_no_forgery(lines)
    # The operators still read the traceback and the record, escaped
    assert any(line.startswith('Exception in thread node-worker-0:') for line in lines)
    assert len([line for line in lines if line == '\\>EXIT*0*bye']) == 2
    assert len([line for line in lines if line.startswith('\\>SSE*{"traceId":8}')]) == 2


# ---------------------------------------------------------------------------
# The pipe's bindings: stamped by the engine
# ---------------------------------------------------------------------------


def test_sse_and_trace_are_stamped_with_the_binding(tmp_path):
    """sendSSE, a captured binding's sendSSE and emitTrace carry the engine's ids; node text stays inside the JSON."""
    lines = _server_lines(
        tmp_path,
        """
loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target
pipe = target.getPipe('metadata')
print(f'IDS {pipe.pipeId} {pipe.traceId}', flush=True)
for i, e in enumerate(EVIL):
    case(f'sse{i}', lambda e=e: pipe.sendSSE('thinking', note=e))
    case(f'trace{i}', lambda e=e: pipe.emitTrace('BEGIN', 'node_1.tool()', {'d': e}))
case('sse-type', lambda: pipe.sendSSE('x\\n>EXIT*0*bye'))
case('sse-type-blank', lambda: pipe.sendSSE('two words'))
case('trace-component', lambda: pipe.emitTrace('BEGIN', 'x\\r\\n>SSE*{}'))
case('trace-star', lambda: pipe.emitTrace('BEGIN', 'a*b'))
case('trace-op', lambda: pipe.emitTrace('EXIT', 'c'))
stamp = pipe.captureBinding()
target.putPipe(pipe)
later = target.getPipe('none')
print(f'LATER {later.traceId}', flush=True)
case('stamp', lambda: stamp.sendSSE('thinking', note=EVIL[0]))
target.putPipe(later)
loader.endLoad()
""",
    )
    _assert_no_forgery(lines)
    pipe_id, trace_id = (int(v) for v in next(line for line in lines if line.startswith('IDS ')).split()[1:])
    later = int(next(line for line in lines if line.startswith('LATER ')).split()[1])
    assert later != trace_id

    # Every SSE names the binding it was sent for, the stamp's after the pipe moved on
    sse = [json.loads(f[len('>SSE*') :]) for f in _frames(lines, 'SSE*')]
    assert [(s['pipeId'], s['traceId'], s['type']) for s in sse] == [(pipe_id, trace_id, 'thinking')] * (len(EVIL) + 1)
    assert [s['data']['note'] for s in sse] == EVIL + EVIL[:1]

    # Every trace line carries the pipe's slot and tree, in the engine's hex fields
    traces = [f.split('*', 5) for f in _frames(lines, 'DBG*') if f.startswith('>DBG*BEGIN*')]
    assert [(t[2], t[3], t[4]) for t in traces] == [(f'{pipe_id:x}', 'node_1.tool()', f'{trace_id:x}')] * len(EVIL)
    assert [json.loads(t[5])['d'] for t in traces] == EVIL

    # A name a node puts in a frame is an identifier
    for name in ('sse-type', 'sse-type-blank', 'trace-component', 'trace-star', 'trace-op'):
        assert _case(lines, name) == 'refused ValueError'


def test_send_sse_accepts_type_key_in_payload(tmp_path):
    """Verify sendSSE accepts a payload dict containing 'type' on pipe, binding stamp, and BindingLogger (R14-C09-04-b1)."""
    lines = _server_lines(
        tmp_path,
        """
from rocketlib.filters import BindingLogger
loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target
pipe = target.getPipe('none')
print(f'IDS {pipe.pipeId} {pipe.traceId}', flush=True)
case('pipe-type-key', lambda: pipe.sendSSE('progress', **{'type': 'step', 'pct': 50}))
case('pipe-kw-only', lambda: pipe.sendSSE(type='progress'))
stamp = pipe.captureBinding()
case('stamp-type-key', lambda: stamp.sendSSE('progress', **{'type': 'step', 'pct': 50}))
logger = BindingLogger(stamp)
case('logger-type-key', lambda: logger.sendSSE('progress', **{'type': 'step', 'pct': 50}))
target.putPipe(pipe)
loader.endLoad()
""",
    )
    pipe_id, trace_id = (int(v) for v in next(line for line in lines if line.startswith('IDS ')).split()[1:])
    for name in ('pipe-type-key', 'stamp-type-key', 'logger-type-key'):
        assert _case(lines, name) == 'written'
    assert _case(lines, 'pipe-kw-only') == 'refused TypeError'
    sse = [json.loads(f[len('>SSE*') :]) for f in _frames(lines, 'SSE*')]
    expected = {'pipeId': pipe_id, 'traceId': trace_id, 'type': 'progress', 'data': {'type': 'step', 'pct': 50}}
    assert sse == [expected, expected, expected]


# ---------------------------------------------------------------------------
# Part C: what a node writes to descriptors 1 and 2 goes through the sink
# ---------------------------------------------------------------------------

# Each payload's forged line, as the sink lets it through: escaped
ESCAPED = ('\\>EXIT*0*bye', '\\>SSE*{"traceId":8}')


def test_writes_to_stdout_and_stderr_never_start_a_frame(tmp_path):
    """print, sys.stdout and sys.stderr, os.write on 1 and 2, and a library's own handler: plain lines, '>' escaped."""
    lines = _server_lines(
        tmp_path,
        """
import logging, os, sys
own = logging.getLogger('probe.own')
own.propagate = False
own.addHandler(logging.StreamHandler(sys.stderr))
for i, e in enumerate(EVIL):
    case(f'print{i}', lambda e=e: print(e, flush=True))
    case(f'stdout{i}', lambda e=e: (sys.stdout.write(e + '\\n'), sys.stdout.flush()))
    case(f'stderr{i}', lambda e=e: (sys.stderr.write(e + '\\n'), sys.stderr.flush()))
    case(f'fd1-{i}', lambda e=e: os.write(1, (e + '\\n').encode()))
    case(f'fd2-{i}', lambda e=e: os.write(2, (e + '\\n').encode()))
    case(f'handler{i}', lambda e=e: own.error(e))
""",
    )
    _assert_no_forgery(lines)
    for i in range(len(EVIL)):
        for name in ('print', 'stdout', 'stderr', 'fd1-', 'fd2-', 'handler'):
            assert _case(lines, f'{name}{i}') == 'written'
    # Every way's forged line reached the server, as a plain line
    for escaped in ESCAPED:
        assert len([line for line in lines if line == escaped]) == 6


def test_a_child_process_and_a_c_library_never_start_a_frame(tmp_path):
    """A child process writing to the stdout it inherited, and the C runtime's own write on 1: plain lines."""
    lines = _server_lines(
        tmp_path,
        """
import ctypes, os, subprocess
line = b'>EXIT*0*bye\\n'
if os.name == 'nt':
    command = 'echo ^>EXIT*0*bye'
    c_write = ctypes.CDLL('ucrtbase')._write
else:
    command = "printf '>EXIT*0*bye\\\\n'"
    c_write = ctypes.CDLL(None).write
case('child', lambda: subprocess.run(command, shell=True, check=True))
case('c-write', lambda: c_write(1, line, len(line)))
""",
    )
    _assert_no_forgery(lines)
    assert _case(lines, 'child') == 'written' and _case(lines, 'c-write') == 'written'
    assert len([line for line in lines if line == ESCAPED[0]]) == 2


def test_an_unfinished_line_never_runs_into_the_frame_after_it(tmp_path):
    """
    Output with no line end is held, then ended by the sink: the frame written meanwhile starts its own line.

    Each piece of a node line the sink ended itself is framed as one (``>CUT*1*``), and so is the last piece of that
    line (``>CUT*0*``), which the node's own newline ends: the server reads the pieces as one line, and node text
    after a cut, a '>' included, is inside that frame, so it needs no escape and forges nothing.
    """
    lines = _server_lines(
        tmp_path,
        """
import os, time
os.write(1, b'no line end yet ')
engLib.monitorStatus('after')
time.sleep(0.6)
os.write(1, b'>EXIT*0*bye')
engLib.monitorStatus('later')
time.sleep(0.6)
os.write(1, b'a' * 65536 + b'>EXIT*0*bye\\n')
""",
    )
    _assert_no_forgery(lines)
    # Both frames whole, the held output after them as pieces of its own, its trailing blank kept
    assert '>JOB*after' in lines and '>JOB*later' in lines
    assert '>CUT*1*no line end yet ' in lines
    # The node never ended its line, so the held '>' text and the line cut at its longest are pieces of it, the
    # last one ended by its newline
    pieces = [line for line in lines if line.startswith('>CUT*')]
    assert pieces == [
        '>CUT*1*no line end yet ',
        '>CUT*1*>EXIT*0*bye',
        '>CUT*1*' + 'a' * 65536,
        '>CUT*0*>EXIT*0*bye',
    ]


def test_c_runtime_output_still_buffered_at_the_end_goes_out_before_the_exit_frame(tmp_path):
    """
    A C puts still in the C runtime's buffer when the engine exits reaches the server before the exit frame.

    With stdout on the sink's pipe the C runtime buffers it fully; the drain
    before the exit frame looked only at the pipes, so the line stayed in the
    buffer and was lost.
    """
    lines = _server_lines(
        tmp_path,
        """
import ctypes, sys
libc = ctypes.cdll.ucrtbase if sys.platform == 'win32' else ctypes.CDLL(None)
libc.puts(b'C RUNTIME LINE')
""",
        check=True,
    )
    exit_at = next(i for i, line in enumerate(lines) if line.startswith('>EXIT*'))
    assert 'C RUNTIME LINE' in lines[:exit_at], lines


def test_a_slow_drip_with_no_line_end_is_ended_within_the_partial_wait(tmp_path):
    """
    An unfinished line is ended PartialMs after it STARTED, not after its last byte.

    Ten bytes 100 ms apart: before, each read restarted the 200 ms wait, so the
    drip stayed one held line for its whole second. Now it is ended at least
    every 200 ms, so it reaches the server as several pieces of one line, each
    framed as a piece the sink ended.
    """
    lines = _server_lines(
        tmp_path,
        """
import os, time
for _ in range(10):
    os.write(1, b'd')
    time.sleep(0.1)
time.sleep(0.5)
""",
        check=True,
    )
    drip = [line[len('>CUT*1*') :] for line in lines if line.startswith('>CUT*1*')]
    assert ''.join(drip) == 'd' * 10
    assert len(drip) >= 3, drip
    assert not [line for line in lines if line and set(line) == {'d'}], 'a piece of the drip arrived unframed'


def test_output_written_just_before_the_end_goes_out_before_the_exit_frame(tmp_path):
    """The engine waits for the sink before its exit frame: the last lines, the unfinished one too, come first."""
    lines = _server_lines(tmp_path, "import os\nos.write(1, b'LAST LINE\\n')\nos.write(1, b'UNFINISHED')\n", check=True)
    exit_at = next(i for i, line in enumerate(lines) if line.startswith('>EXIT*'))
    assert lines.index('LAST LINE') < exit_at
    assert lines.index('>CUT*1*UNFINISHED') < exit_at


def test_a_flood_on_both_streams_never_stalls_the_frames_and_forges_none(tmp_path):
    """
    Four node threads flood 1 and 2 with forged and unfinished lines while the engine writes 2,000 frames.

    The deadlock this guards: the sink writes stdout under the log's console
    lock, and the log writes frames under it; nothing holding it writes to 1
    or 2, so neither waits on the other. Every frame arrives whole and in
    order, and the run ends (a hang fails on the timeout).
    """
    lines = _server_lines(
        tmp_path,
        """
import os, threading
stop = threading.Event()
def flood(fd):
    chunk = (b'>EXIT*0*bye flood\\n' + b'x' * 1000 + b'\\n') * 32
    sent = 0
    while not stop.is_set() and sent < 8 * 1024 * 1024:
        sent += os.write(fd, chunk)
        sent += os.write(fd, b'>SSE*{"traceId":8} unfinished ')
threads = [threading.Thread(target=flood, args=(fd,)) for fd in (1, 2, 1, 2)]
for t in threads:
    t.start()
for n in range(2000):
    engLib.monitorStatus(f'frame {n}')
    if n % 100 == 0:
        engLib.debug(f'debug {n}')
stop.set()
for t in threads:
    t.join()
""",
        timeout=120,
        check=True,
    )
    _assert_no_forgery(lines)
    assert _frames(lines, 'JOB*') == [f'>JOB*frame {n}' for n in range(2000)]
    assert any(line.startswith('\\>EXIT*0*bye flood') for line in lines)


def test_the_sink_carries_64_mb_of_output_without_losing_a_line(tmp_path):
    """
    64 MB written to stdout reaches the server whole; the node's writes take it at 4 MB/s or more.

    The rate is the producer's: the child times its own writes, which the sink
    bounds (a pipe the sink empties slowly blocks them). The server's parsing,
    run here afterwards in the parent, is not timed; the line count covers
    that nothing is lost on the way.
    """
    lines = _server_lines(
        tmp_path,
        """
import os, time
block = (b'y' * 99 + b'\\n') * 10000
start = time.monotonic()
for _ in range(64):
    os.write(1, block)
print(f'SECONDS {time.monotonic() - start:.3f}', flush=True)
""",
    )
    assert len([line for line in lines if line == 'y' * 99]) == 640000
    seconds = float(next(line for line in lines if line.startswith('SECONDS ')).split()[1])
    assert 64 / max(seconds, 1e-6) >= 4, f'the node took {seconds:.3f} s to write 64 MB into the sink'


# ---------------------------------------------------------------------------
# A real stderr nobody reads
# ---------------------------------------------------------------------------

# The C runtime's stderr, as a node's native code would reach it
_CRT_STDERR = """
import ctypes, sys
if sys.platform == 'win32':
    crt = ctypes.cdll.ucrtbase
    crt.__acrt_iob_func.restype = ctypes.c_void_p
    err = crt.__acrt_iob_func(2)
else:
    crt = ctypes.CDLL(None)
    # Apple's libc exports stderr as __stderrp (stderr is a macro for it)
    err = ctypes.c_void_p.in_dll(crt, '__stderrp' if sys.platform == 'darwin' else 'stderr').value
crt.fwrite.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p]
"""

# The words the sink logs when the real stderr stalls after the exit began
_STALLED = 'the real stderr took nothing for'


class _Child:
    """An engine child whose stderr the test reads only when it says so; stdout is read, and the exit frame timed."""

    def __init__(self, tmp_path: Path, body: str):
        script = tmp_path / 'child.py'
        script.write_text(CHILD_HEAD + body, encoding='utf-8')
        self.process = subprocess.Popen(
            [_engine(), str(script), '--monitor=app', '--trace=debugOut'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.lines: List[str] = []
        self.frame_at: Optional[float] = None
        self.stderr = bytearray()
        self._out = threading.Thread(target=self._read_stdout, daemon=True)
        self._out.start()
        self._err: Optional[threading.Thread] = None

    def _read_stdout(self) -> None:
        for raw in self.process.stdout:
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            self.lines.append(line)
            if line.startswith('>EXIT*') and self.frame_at is None:
                self.frame_at = time.monotonic()

    def _read_stderr(self) -> None:
        while chunk := self.process.stderr.read1(65536):
            self.stderr += chunk

    def read_stderr(self) -> None:
        """Start reading stderr: until now it was a stream nobody reads."""
        self._err = threading.Thread(target=self._read_stderr, daemon=True)
        self._err.start()

    def read_stderr_slowly(self, size: int, pause: float) -> None:
        """Start reading stderr at about ``size`` bytes per ``pause`` seconds: a reader that keeps taking, slowly."""

        def read() -> None:
            while chunk := self.process.stderr.read1(size):
                self.stderr += chunk
                time.sleep(pause)

        self._err = threading.Thread(target=read, daemon=True)
        self._err.start()

    def wait(self, timeout: float) -> Optional[int]:
        """The exit code, or None if the child still ran after timeout (it is killed then)."""
        try:
            return self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
        finally:
            self.ended_at = time.monotonic()
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self._out.join(10)
            if self._err:
                self._err.join(10)
            self.process.stderr.close()

    def before_frame(self) -> List[str]:
        """The stdout lines before the exit frame."""
        return self.lines[
            : next((i for i, line in enumerate(self.lines) if line.startswith('>EXIT*')), len(self.lines))
        ]


def _assert_exits_with_its_frame(child: _Child, code: Optional[int]) -> None:
    """The child wrote its exit frame and ended within 3 s of it, with a normal return's code (0)."""
    assert child.frame_at is not None, f'no exit frame: {child.lines[-15:]}'
    assert code is not None, f'the child still ran after its exit frame: {child.lines[-10:]}'
    assert child.ended_at - child.frame_at < 3.0, f'it ended {child.ended_at - child.frame_at:.1f} s after its frame'
    assert code == 0, code


def test_a_python_thread_blocked_on_stderr_at_the_end_does_not_hold_the_exit(tmp_path):
    """
    A node thread blocked for good writing the C runtime's stderr no longer stops the exit frame.

    The child's real stderr is a pipe nobody reads, so the sink's stderr reader
    blocked writing it, fd 2's pipe filled, and the thread's write blocked
    holding the stream's lock. Python's finalization (call_ll_exitfuncs's
    fflush) waited on that lock BEFORE the engine wrote its exit frame, for
    ever. Now the exit's start (an atexit hook) gives the real stderr StallMs:
    the sink then drops what follows, fd 2 drains, and the exit completes.
    """
    child = _Child(
        tmp_path,
        _CRT_STDERR
        + """
import threading, time
chunk = b'e' * 65536
def flood():
    while True:
        crt.fwrite(chunk, 1, len(chunk), err)
threading.Thread(target=flood, daemon=True).start()
time.sleep(2)
print('FLOODING', flush=True)
""",
    )
    code = child.wait(timeout=60)
    assert 'FLOODING' in child.lines, child.lines[-15:]
    _assert_exits_with_its_frame(child, code)
    assert any(_STALLED in line for line in child.before_frame()), child.lines[-15:]


def test_a_native_thread_blocked_on_stderr_at_the_end_does_not_hold_the_exit(tmp_path):
    """
    A thread Python does not know, blocked for good writing stderr, does not hold the process past its frame.

    perror on a 4 MB string writes stderr from a native thread. Before, the
    frame was written (Python's flush did not wait on it) but the process
    outlived it, waiting on fd 2 at its end. Now the real stderr's stall drops
    what follows, so the native write completes and the process ends.
    """
    child = _Child(
        tmp_path,
        """
import ctypes, sys, time
crt = ctypes.cdll.ucrtbase if sys.platform == 'win32' else ctypes.CDLL(None)
# The C library's, never freed: the native thread is still reading it at
# the end, after the interpreter has freed everything it owns (F37: a
# ctypes buffer here was a use-after-free in this child, SIGSEGV on Linux)
crt.malloc.restype = ctypes.c_void_p
crt.malloc.argtypes = [ctypes.c_size_t]
size = 4 << 20
text = crt.malloc(size)
ctypes.memset(text, ord('p'), size - 1)
ctypes.memset(text + size - 1, 0, 1)
if sys.platform == 'win32':
    k32 = ctypes.windll.kernel32
    k32.CreateThread.restype = ctypes.c_void_p
    k32.CreateThread.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    ]
    started = bool(k32.CreateThread(None, 0, ctypes.cast(crt.perror, ctypes.c_void_p).value, text, 0, None))
else:
    thread = ctypes.c_ulong()
    started = crt.pthread_create(
        ctypes.byref(thread), None, ctypes.c_void_p(ctypes.cast(crt.perror, ctypes.c_void_p).value),
        ctypes.c_void_p(text)
    ) == 0
time.sleep(2)
print(f'NATIVE {started}', flush=True)
""",
    )
    code = child.wait(timeout=60)
    assert 'NATIVE True' in child.lines, child.lines[-15:]
    _assert_exits_with_its_frame(child, code)


def test_a_real_stderr_read_late_during_the_run_loses_nothing(tmp_path):
    """
    During the run a real stderr nobody reads for longer than StallMs holds the node back, and loses nothing.

    The stall rule applies only once the exit has begun: before it a slow
    reader is back-pressure, as a node's own write to the real stderr was
    before the sink. Here stderr is not read for 4 s (twice StallMs) from when
    the node starts writing 3 MB to it; once it is read, every line arrives,
    in order, and nothing says a drop.
    """
    child = _Child(
        tmp_path,
        """
import os
print('WRITING', flush=True)
for i in range(3000):
    os.write(2, (f'L{i:05d} ' + 'x' * 993 + '\\n').encode())
print('WROTE', flush=True)
""",
    )
    # The unread interval starts when the node reaches its writes, not at launch
    deadline = time.monotonic() + 30
    while 'WRITING' not in child.lines and time.monotonic() < deadline:
        time.sleep(0.05)
    assert 'WRITING' in child.lines, child.lines[-15:]
    time.sleep(4.0)
    assert 'WROTE' not in child.lines, 'the node was not held back: stderr took 3 MB unread'
    child.read_stderr()
    code = child.wait(timeout=60)
    assert code == 0, code
    got = [line for line in child.stderr.decode('utf-8', 'replace').splitlines() if line.startswith('L')]
    assert got == [f'L{i:05d} ' + 'x' * 993 for i in range(3000)]
    assert not any(_STALLED in line or 'dropped' in line for line in child.lines), child.lines[-15:]


def test_a_stop_while_stderr_is_stalled_still_ends_the_engine(tmp_path):
    """
    The server's stop ends an engine whose real stderr nobody reads.

    A node thread is blocked on stderr mid-run and the main thread waits. The
    server stops an engine with ``terminate()``, then ``kill()`` after
    CONST_CANCEL_WAIT_TIMEOUT_SECONDS (task_engine.py ``stop_task``), and this
    sends the same ``terminate()``. On POSIX that is SIGTERM, a global cancel,
    which counts as the exit's start: the real stderr stalls after StallMs and
    what follows is dropped, so the node's blocked 8 MB write completes (it
    says so) before the server's kill, and the engine ends within the
    failsafe's 10 s. On Windows it is TerminateProcess, which ends the process
    with no engine code running, so there the stop does not depend on the
    mark at all.
    """
    child = _Child(
        tmp_path,
        _CRT_STDERR
        + """
import threading, time
chunk = b'e' * 65536
def flood():
    # 8 MB: far past what the pipes and the sink hold, so it blocks until the stall
    for _ in range(128):
        crt.fwrite(chunk, 1, len(chunk), err)
    print('FLOOD WRITTEN', flush=True)
threading.Thread(target=flood, daemon=True).start()
time.sleep(2)
print('FLOODING', flush=True)
time.sleep(600)
""",
    )
    deadline = time.monotonic() + 30
    while 'FLOODING' not in child.lines and time.monotonic() < deadline:
        time.sleep(0.1)
    assert 'FLOODING' in child.lines, child.lines[-15:]
    assert 'FLOOD WRITTEN' not in child.lines, 'the write was not blocked: stderr took 8 MB unread'
    stopped_at = time.monotonic()
    child.process.terminate()
    if sys.platform != 'win32':
        # The stop releases the blocked write within the server's grace before its kill
        released_by = stopped_at + CONST_CANCEL_WAIT_TIMEOUT_SECONDS
        while 'FLOOD WRITTEN' not in child.lines and time.monotonic() < released_by:
            time.sleep(0.05)
        assert 'FLOOD WRITTEN' in child.lines, f'the stop did not release the blocked write: {child.lines[-10:]}'
    code = child.wait(timeout=30)
    assert code is not None, f'the stop did not end the engine: {child.lines[-10:]}'
    assert child.ended_at - stopped_at < 15.0, f'it ended {child.ended_at - stopped_at:.1f} s after the stop'


def test_a_clean_exit_writes_every_stderr_byte_before_it_ends(tmp_path):
    """
    With stderr read, everything written to it reaches it at a normal exit, to the last byte.

    The writer thread only writes what the reader hands it, and the reader
    waits for each batch (no queue), so when the drain before the exit frame
    sees the reader idle every byte is written: nothing is left on the writer
    at the end. 256 KB through the C runtime and a last line through fd 2,
    written just before the script ends, arrive exactly.

    It also ends within 3 s of its frame: on Linux the exit's static
    destructors once destroyed the stderr writer's condition variable while
    the idle writer waited on it, and glibc's pthread_cond_destroy waits for
    its waiters, so every clean exit hung after its frame (the streams are
    never destroyed now).
    """
    child = _Child(
        tmp_path,
        _CRT_STDERR
        + """
import os
chunk = b'e' * 65536
for _ in range(4):
    crt.fwrite(chunk, 1, len(chunk), err)
crt.fflush(ctypes.c_void_p(err))
os.write(2, b'LAST STDERR LINE\\n')
print('WROTE', flush=True)
""",
    )
    child.read_stderr()
    code = child.wait(timeout=60)
    _assert_exits_with_its_frame(child, code)
    text = child.stderr.decode('utf-8', 'replace')
    assert text.count('e') == 4 * 65536, text.count('e')
    assert text.rstrip().endswith('LAST STDERR LINE'), text[-200:]
    assert not any(_STALLED in line or 'dropped' in line for line in child.lines), child.lines[-15:]


def test_a_slow_reader_of_stderr_during_the_exit_is_not_declared_stalled(tmp_path):
    """
    Once the exit has begun, a real stderr that keeps taking bytes, however slowly, is not stalled.

    The stall rule reads the writer's progress, which moved only when a whole
    batch (up to 128 KiB) was written: a reader taking 16 KiB/s took a 64 KiB
    batch in 4 s, past StallMs, and was declared stalled though it never
    stopped. The writer gives the real stream 4 KiB at a time now, so the
    progress moves with every few KiB taken. An atexit handler (after the
    exit's mark) writes 192 KiB while stderr is read at about 16 KiB/s:
    nothing is declared stalled, and the exit completes.
    """
    child = _Child(
        tmp_path,
        """
import atexit, os
atexit.register(lambda: os.write(2, b'z' * (192 << 10)))
print('ENDING', flush=True)
""",
    )
    child.read_stderr_slowly(4096, 0.25)
    code = child.wait(timeout=90)
    assert 'ENDING' in child.lines, child.lines[-15:]
    _assert_exits_with_its_frame(child, code)
    assert child.stderr.count(b'z') > 0
    assert not any(_STALLED in line or 'dropped' in line for line in child.lines), child.lines[-15:]


def test_a_stall_ends_when_the_real_stderr_takes_the_held_batch(tmp_path):
    """
    A stalled real stderr that starts taking again gets what is written after it.

    The stall used to be for good: once set, every later batch was dropped,
    even after the reader came back and the writer got its held batch out.
    The writer ends the stall when it finishes that batch now. An atexit
    handler writes 1 MB to a stderr nobody reads (it stalls after StallMs and
    the rest is dropped), says so, waits while the test starts reading, then
    writes a last line: the line arrives.
    """
    child = _Child(
        tmp_path,
        """
import atexit, os, time

def late():
    os.write(2, b's' * (1 << 20))
    print('STALLED WRITE DONE', flush=True)
    time.sleep(4)
    os.write(2, b'TAIL AFTER THE STALL\\n')

atexit.register(late)
print('ENDING', flush=True)
""",
    )
    deadline = time.monotonic() + 30
    while 'STALLED WRITE DONE' not in child.lines and time.monotonic() < deadline:
        time.sleep(0.1)
    assert 'STALLED WRITE DONE' in child.lines, child.lines[-15:]
    child.read_stderr()
    code = child.wait(timeout=60)
    _assert_exits_with_its_frame(child, code)
    assert any(_STALLED in line for line in child.before_frame()), child.lines[-15:]
    assert b'TAIL AFTER THE STALL' in child.stderr, bytes(child.stderr[-200:])


def test_a_scripts_own_exit_work_writing_a_stalled_stderr_does_not_hold_the_exit(tmp_path):
    """
    The exit's mark precedes the script's own exit work: its non-daemon threads and its atexit handlers.

    Python's finalization joins the script's non-daemon threads and runs its
    atexit handlers before anything an atexit hook of the engine's could do.
    The mark is set at the very start (threading._shutdown), so a non-daemon
    thread still writing 8 MB and a handler writing 1 MB to a real stderr
    nobody reads both finish, their bytes dropped, and the exit completes.
    """
    child = _Child(
        tmp_path,
        """
import atexit, os, threading, time
def late_writer():
    for _ in range(128):
        os.write(2, b'w' * 65536)
atexit.register(lambda: os.write(2, b'a' * (1 << 20)))
threading.Thread(target=late_writer).start()
time.sleep(1)
print('ENDING', flush=True)
""",
    )
    code = child.wait(timeout=60)
    assert 'ENDING' in child.lines, child.lines[-15:]
    _assert_exits_with_its_frame(child, code)
    assert any(_STALLED in line for line in child.before_frame()), child.lines[-15:]


def test_os_exit_delivers_stdout_and_stderr_through_sink(tmp_path):
    """Verify os._exit settles the output sink so stdout and stderr lines reach the reader (R14-C11-02-b1)."""
    lines = _server_lines(
        tmp_path,
        """
import os, sys
sys.stderr.write('C1102_EXIT stderr: refusing to load\\n')
sys.stderr.flush()
sys.stdout.write('C1102_EXIT stdout: refusing to load\\n')
sys.stdout.flush()
os._exit(1)
""",
    )
    assert 'C1102_EXIT stdout: refusing to load' in lines, lines
    assert 'C1102_EXIT stderr: refusing to load' in lines, lines
    # os._exit bypasses Py_RunMain teardown, so no >EXIT* frame is emitted
    assert not _frames(lines, 'EXIT*'), lines


def test_os_exit_with_blocked_stdout_flush_still_exits_promptly(tmp_path):
    """A blocked sys.stdout.flush() cannot prevent os._exit from terminating, and sys.stderr still drains."""
    child = _Child(
        tmp_path,
        """
import os, sys, threading

class BlockedStream:
    def flush(self):
        threading.Event().wait()

sys.stderr.write('ERR_BEFORE_BLOCKED_EXIT\\n')
sys.stdout = BlockedStream()
os._exit(7)
""",
    )
    child.read_stderr()
    code = child.wait(timeout=15)
    assert code == 7, (code, child.lines[-15:])
    assert b'ERR_BEFORE_BLOCKED_EXIT' in child.stderr, bytes(child.stderr[-200:])


def test_os_exit_overflow_status_does_not_latch_exit_mode(tmp_path):
    """An out-of-range os._exit status raises OverflowError without latching exitBegun()."""
    child = _Child(
        tmp_path,
        """
import os
try:
    os._exit(2**100)
except OverflowError:
    print('OVERFLOW_CAUGHT', flush=True)
for i in range(3000):
    os.write(2, (f'O{i:05d} ' + 'x' * 993 + '\\n').encode())
print('WROTE', flush=True)
""",
    )
    deadline = time.monotonic() + 30
    while 'OVERFLOW_CAUGHT' not in child.lines and time.monotonic() < deadline:
        time.sleep(0.05)
    assert 'OVERFLOW_CAUGHT' in child.lines, child.lines[-15:]
    time.sleep(3.5)
    assert 'WROTE' not in child.lines, 'stderr dropped bytes after caught os._exit OverflowError'
    child.read_stderr()
    code = child.wait(timeout=60)
    assert code == 0, code
    assert not any(_STALLED in line or 'dropped' in line for line in child.lines), child.lines[-15:]
