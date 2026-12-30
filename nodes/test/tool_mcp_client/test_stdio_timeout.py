"""The stdio MCP client's timeout holds on a quiet server, and a server's stderr never blocks it (#3857).

Real child processes: a server that reads its input and never answers, and one
that writes 1 MB to stderr (far past a pipe's buffer) before each answer. Each
call runs on a watchdog thread, so a client that hangs fails the test instead of
hanging the run; the server is killed afterwards either way.
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
import types

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_stdio_client import McpStdioClient  # noqa: E402

_QUIET_SERVER = 'import sys, time\nsys.stdin.readline()\ntime.sleep(60)\n'

_NOISY_SERVER = """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    sys.stderr.write('x' * 1_000_000 + '\\n')
    sys.stderr.flush()
    result = {'protocolVersion': '2024-11-05'} if msg['method'] == 'initialize' else {'content': []}
    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}), flush=True)
"""


def _thread(fn, *args, name=None, daemon=True):
    started = threading.Thread(target=fn, args=args, name=name, daemon=daemon)
    started.start()
    return started


_PROCESS = types.SimpleNamespace(popen=subprocess.Popen, thread=_thread)


def _run_with_watchdog(client, fn, limit_s):
    """Run ``fn``; return (outcome, seconds). A hang past ``limit_s`` kills the server and returns 'hung'."""
    out = {}

    def target():
        try:
            out['value'] = fn()
        except BaseException as e:  # noqa: BLE001 - the outcome is what is checked
            out['error'] = e

    began = time.monotonic()
    started = client._proc
    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(limit_s)
    elapsed = time.monotonic() - began
    if worker.is_alive():
        (client._proc or started).kill()
        worker.join(5)
        return 'hung', elapsed
    return out, elapsed


def test_a_server_that_never_answers_times_out():
    client = McpStdioClient(command=sys.executable, args=['-c', _QUIET_SERVER], timeout_s=1.0, process=_PROCESS)
    try:
        outcome, elapsed = _run_with_watchdog(client, client.start, limit_s=5.0)
        assert outcome != 'hung', 'start() blocked past its timeout'
        assert isinstance(outcome.get('error'), TimeoutError)
        assert elapsed < 3.0
    finally:
        client.stop()


def test_a_server_writing_past_the_stderr_pipe_buffer_still_answers():
    client = McpStdioClient(command=sys.executable, args=['-c', _NOISY_SERVER], timeout_s=5.0, process=_PROCESS)
    try:
        outcome, _ = _run_with_watchdog(client, client.start, limit_s=10.0)
        assert outcome != 'hung', 'start() blocked on the server stderr'
        assert 'error' not in outcome, outcome.get('error')

        outcome, _ = _run_with_watchdog(client, lambda: client.call_tool(name='echo', arguments={}), limit_s=10.0)
        assert outcome != 'hung', 'call_tool() blocked on the server stderr'
        assert outcome.get('value') == {'content': []}
    finally:
        client.stop()


_FORKING_SERVER = """
import json, subprocess, sys
# A descendant that inherits the pipes and outlives the server, as an npx-launched server's child can
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4)'])
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' in msg:
        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': '2024-11-05'}}), flush=True)
"""

_CHATTY_SERVER = """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    if msg['method'] == 'initialize':
        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': '2024-11-05'}}), flush=True)
        # Unread output between calls: a log line per line, far more than the client keeps
        for i in range(20000):
            print(f'log {i}', flush=True)
        continue
    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'content': []}}), flush=True)
"""

_DYING_SERVER = """
import sys
sys.stdin.readline()
sys.stderr.write('y' * 1_000_000 + '\\nfatal: bad token')
sys.stderr.flush()
sys.exit(3)
"""


def _readers():
    return [t for t in threading.enumerate() if t.name.startswith('McpStdio')]


def test_stop_returns_while_a_descendant_holds_the_pipes_and_the_readers_end_with_it():
    client = McpStdioClient(command=sys.executable, args=['-c', _FORKING_SERVER], timeout_s=5.0, process=_PROCESS)
    before = set(_readers())
    client.start()
    began = time.monotonic()
    client.stop()
    assert time.monotonic() - began < 2.0, 'stop() waited on the readers of a pipe a descendant holds'

    # The readers end once the last holder of the pipes exits
    deadline = time.monotonic() + 10.0
    while set(_readers()) - before and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not set(_readers()) - before


def test_unread_server_output_is_bounded_and_the_next_call_still_answers():
    client = McpStdioClient(command=sys.executable, args=['-c', _CHATTY_SERVER], timeout_s=5.0, process=_PROCESS)
    try:
        client.start()
        time.sleep(1.0)
        assert client._stdout_lines.qsize() <= 1000

        outcome, _ = _run_with_watchdog(client, lambda: client.call_tool(name='echo', arguments={}), limit_s=10.0)
        assert outcome != 'hung'
        assert outcome.get('value') == {'content': []}
    finally:
        client.stop()


def test_a_server_that_exits_is_reported_without_quoting_its_stderr():
    client = McpStdioClient(command=sys.executable, args=['-c', _DYING_SERVER], timeout_s=5.0, process=_PROCESS)
    try:
        outcome, _ = _run_with_watchdog(client, client.start, limit_s=10.0)
        assert outcome != 'hung'
        error = outcome.get('error')
        assert isinstance(error, RuntimeError) and 'server exited' in str(error)
        assert 'bad token' not in str(error)
    finally:
        client.stop()


_NOT_UTF8_SERVER = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    sys.stdout.buffer.write(b'log caf\xe9\n')
    sys.stdout.flush()
    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': '2024-11-05'}}), flush=True)
"""


def test_output_that_is_not_utf8_is_reported_as_unreadable_not_as_an_exit():
    client = McpStdioClient(command=sys.executable, args=['-c', _NOT_UTF8_SERVER], timeout_s=5.0, process=_PROCESS)
    try:
        outcome, _ = _run_with_watchdog(client, client.start, limit_s=10.0)
        assert outcome != 'hung'
        error = outcome.get('error')
        assert isinstance(error, RuntimeError) and 'could not be read' in str(error)
        assert isinstance(error.__cause__, UnicodeDecodeError)
    finally:
        client.stop()


_DEAF_SERVER = """
import json, sys, time
msg = json.loads(sys.stdin.readline())
print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': '2024-11-05'}}), flush=True)
# Busy for good: it never reads its stdin again, so a large message fills the pipe
time.sleep(3600)
"""


def _writers():
    return [t for t in threading.enumerate() if t.name == 'McpStdioStdin']


def test_a_server_that_stops_reading_its_stdin_times_out_the_call_and_the_stop():
    client = McpStdioClient(command=sys.executable, args=['-c', _DEAF_SERVER], timeout_s=1.0, process=_PROCESS)
    before = set(_writers())
    client.start()
    # Far past any pipe buffer (64 KB on Linux and macOS, a few KB on Windows)
    big = {'text': 'x' * 4_000_000}
    outcome, _ = _run_with_watchdog(client, lambda: client.call_tool(name='echo', arguments=big), limit_s=20.0)
    assert outcome != 'hung', 'the call blocked writing to a server that does not read'
    assert isinstance(outcome.get('error'), TimeoutError)

    outcome, _ = _run_with_watchdog(client, client.stop, limit_s=20.0)
    assert outcome != 'hung', 'stop() blocked behind the write'
    # The killed server breaks the pipe: the writer's write fails and the writer ends
    deadline = time.monotonic() + 20.0
    while set(_writers()) - before and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not set(_writers()) - before


def test_a_call_behind_one_that_holds_the_server_times_out_on_its_own_deadline():
    client = McpStdioClient(command='server', args=[], timeout_s=0.5, process=_PROCESS)
    client._proc = types.SimpleNamespace(kill=lambda: None, stdin=None)
    # An earlier call that never ends holds the server
    client._request_lock.acquire()
    outcome, _ = _run_with_watchdog(client, lambda: client.call_tool(name='echo', arguments={}), limit_s=20.0)
    assert outcome != 'hung', 'the call waited for the earlier one past its own timeout'
    assert isinstance(outcome.get('error'), TimeoutError)
    assert 'earlier request' in str(outcome['error'])


class _NeverQuiet(queue.Queue):
    """Stdout of a server that never answers but never goes quiet: a line is always waiting."""

    def get(self, block=True, timeout=None):
        return 'log\n'


def test_a_server_that_keeps_writing_but_never_answers_times_out():
    client = McpStdioClient(command='server', args=[], timeout_s=1.0, process=_PROCESS)
    client._proc = types.SimpleNamespace(kill=lambda: None)
    client._stdout_lines = _NeverQuiet()
    outcome, elapsed = _run_with_watchdog(client, lambda: client._recv_response(req_id=1), limit_s=5.0)
    assert outcome != 'hung', 'the call kept reading past its timeout'
    assert isinstance(outcome.get('error'), TimeoutError)
    assert elapsed < 3.0


def test_a_full_line_queue_holds_the_reader_and_keeps_the_answer():
    client = McpStdioClient(command='server', args=[], timeout_s=5.0, process=_PROCESS)
    client._proc = types.SimpleNamespace()
    client._stdout_lines = queue.Queue(maxsize=2)
    answer = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'ok': True}}) + '\n'
    reader = _thread(client._read_stdout, iter([answer, 'log 1\n', 'log 2\n', 'log 3\n']))
    try:
        # The answer is read first; the lines after it fill the queue before the call reads
        deadline = time.monotonic() + 2.0
        while not client._stdout_lines.full() and time.monotonic() < deadline:
            time.sleep(0.01)
        # Longer than the reader waits on a full queue before it looks again
        time.sleep(1.0)
        assert client._recv_response(req_id=1) == {'ok': True}
    finally:
        client._proc = None
        reader.join(5)
