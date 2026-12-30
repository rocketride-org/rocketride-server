# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The stdio MCP client's call timeout holds whatever the server does with its pipes (#3857).

Real child processes: a server that never answers, one that writes lines but never the answer, one that
stops reading its stdin, one whose descendant keeps the pipes open. Each call runs on a watchdog thread,
a hang guard far above the call's timeout, so a client that hangs fails the test instead of the run; the
tests decide by which error ends the call, never by elapsed time. stderr is covered by
test_no_endpoint_in_errors.py (it goes to the null device).
"""

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import types

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_stdio_client import McpStdioClient  # noqa: E402

#: How long a watched call may take before the test calls it hung: far above every timeout below
_HANG_GUARD_S = 20.0


def _thread(fn, *args, name=None, daemon=True):
    started = threading.Thread(target=fn, args=args, name=name, daemon=daemon)
    started.start()
    return started


_PROCESS = types.SimpleNamespace(popen=subprocess.Popen, thread=_thread)


def _client(script, *args, timeout_s):
    return McpStdioClient(command=sys.executable, args=['-c', script, *args], timeout_s=timeout_s, process=_PROCESS)


def _watched(client, fn):
    """Run ``fn``; return its outcome (``value`` or ``error``), or 'hung' after killing the server."""
    out = {}

    def target():
        try:
            out['value'] = fn()
        except BaseException as e:  # noqa: BLE001 - the outcome is what is checked
            out['error'] = e

    started = client._proc
    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(_HANG_GUARD_S)
    if worker.is_alive():
        (client._proc or started).kill()
        worker.join(5)
        return 'hung'
    return out


def _threads(prefix):
    return {t for t in threading.enumerate() if t.name.startswith(prefix)}


def _wait_gone(threads):
    """True once none of ``threads`` is alive (hang guard)."""
    deadline = time.monotonic() + _HANG_GUARD_S
    while any(t.is_alive() for t in threads) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not any(t.is_alive() for t in threads)


_ANSWER_INIT = (
    "print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': '2024-11-05'}}), flush=True)"
)

_QUIET_SERVER = 'import sys, time\nsys.stdin.readline()\ntime.sleep(3600)\n'


def test_a_server_that_never_answers_times_out():
    client = _client(_QUIET_SERVER, timeout_s=0.5)
    try:
        outcome = _watched(client, client.start)
        assert outcome != 'hung', 'start() blocked past its timeout'
        assert isinstance(outcome.get('error'), TimeoutError)
    finally:
        client.stop()


_WRITES_BUT_NEVER_ANSWERS = f"""
import json, sys
msg = json.loads(sys.stdin.readline())
{_ANSWER_INIT}
sys.stdin.readline()
sys.stdin.readline()
# The call's request: log lines without end, never its answer
while True:
    print('log', flush=True)
"""


def test_a_server_that_keeps_writing_but_never_answers_times_out():
    client = _client(_WRITES_BUT_NEVER_ANSWERS, timeout_s=0.5)
    try:
        client.start()
        outcome = _watched(client, lambda: client.call_tool(name='echo', arguments={}))
        assert outcome != 'hung', 'the call kept reading past its timeout'
        assert isinstance(outcome.get('error'), TimeoutError)
    finally:
        client.stop()


_DEAF_SERVER = f"""
import json, sys, time
msg = json.loads(sys.stdin.readline())
{_ANSWER_INIT}
# Busy for good: it never reads its stdin again, so a large message fills the pipe
time.sleep(3600)
"""


def test_a_server_that_stops_reading_its_stdin_times_out_the_call_and_the_stop():
    client = _client(_DEAF_SERVER, timeout_s=0.5)
    before = _threads('McpStdioStdin')
    client.start()
    writers = _threads('McpStdioStdin') - before
    # Far past any pipe buffer (64 KB on Linux and macOS, a few KB on Windows)
    big = {'text': 'x' * 4_000_000}
    outcome = _watched(client, lambda: client.call_tool(name='echo', arguments=big))
    assert outcome != 'hung', 'the call blocked writing to a server that does not read'
    assert isinstance(outcome.get('error'), TimeoutError)

    assert _watched(client, client.stop) != 'hung', 'stop() blocked behind the write'
    # The stopped server breaks the pipe: the write fails and the writer ends
    assert writers and _wait_gone(writers)


def test_a_call_behind_one_that_holds_the_server_times_out_on_its_own_deadline():
    client = McpStdioClient(command='server', args=[], timeout_s=0.5, process=_PROCESS)
    client._proc = types.SimpleNamespace(kill=lambda: None, stdin=None)
    # An earlier call that never ends holds the server
    client._request_lock.acquire()
    outcome = _watched(client, lambda: client.call_tool(name='echo', arguments={}))
    assert outcome != 'hung', 'the call waited for the earlier one past its own timeout'
    assert isinstance(outcome.get('error'), TimeoutError)
    assert 'earlier request' in str(outcome['error'])


_FORKING_SERVER = f"""
import json, subprocess, sys
# A descendant that inherits the pipes and outlives the server, as an npx-launched server's child can
held = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3600)'])
open(sys.argv[1], 'w').write(str(held.pid))
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' in msg:
        {_ANSWER_INIT}
"""


def test_stop_returns_while_a_descendant_holds_the_pipes_and_the_threads_end_with_it(tmp_path):
    pid_file = tmp_path / 'descendant.pid'
    client = _client(_FORKING_SERVER, str(pid_file), timeout_s=5.0)
    before = _threads('McpStdio')
    client.start()
    pipes = _threads('McpStdio') - before
    try:
        assert _watched(client, client.stop) != 'hung', 'stop() waited on a pipe a descendant holds'
    finally:
        os.kill(int(pid_file.read_text()), signal.SIGTERM)
    # The reader and the writer end once the last holder of the pipes exits
    assert pipes and _wait_gone(pipes)


_FLOODS_AFTER_INIT = f"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    if msg['method'] == 'initialize':
        {_ANSWER_INIT}
        # Unread output between calls: a log line per line, far more than the client keeps
        for i in range(20000):
            print(f'log {{i}}', flush=True)
        continue
    print(json.dumps({{'jsonrpc': '2.0', 'id': msg['id'], 'result': {{'content': []}}}}), flush=True)
"""


def test_unread_server_output_is_bounded_and_the_next_call_still_answers():
    client = _client(_FLOODS_AFTER_INIT, timeout_s=5.0)
    try:
        client.start()
        time.sleep(1.0)
        assert client._stdout_lines.qsize() <= 1000

        outcome = _watched(client, lambda: client.call_tool(name='echo', arguments={}))
        assert outcome != 'hung'
        assert outcome.get('value') == {'content': []}
    finally:
        client.stop()


_NOT_UTF8_SERVER = f"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    sys.stdout.buffer.write(b'log caf\\xe9\\n')
    sys.stdout.flush()
    {_ANSWER_INIT}
"""


def test_output_that_is_not_utf8_is_reported_as_unreadable_not_as_an_exit():
    client = _client(_NOT_UTF8_SERVER, timeout_s=5.0)
    try:
        outcome = _watched(client, client.start)
        assert outcome != 'hung'
        error = outcome.get('error')
        assert isinstance(error, RuntimeError) and 'could not be read' in str(error)
        assert isinstance(error.__cause__, UnicodeDecodeError)
    finally:
        client.stop()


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
