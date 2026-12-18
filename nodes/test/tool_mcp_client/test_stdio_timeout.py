# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The stdio MCP client enforces ``timeout_s`` when a server stops answering, and stops the process."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_stdio_client import McpStdioClient  # noqa: E402

_SILENT = 'import time; time.sleep(60)'
_PARTIAL_LINE = 'import sys, time; sys.stdout.write(\'{"jsonrpc":\'); sys.stdout.flush(); time.sleep(60)'
_NOISE_THEN_SILENT = 'import sys, time; sys.stdout.write("not json\\n"); sys.stdout.flush(); time.sleep(60)'
_IGNORES_SIGTERM = 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'
_HANGS_ON_CALL = """
import json, sys, time
req = json.loads(sys.stdin.readline())
res = {'protocolVersion': '2024-11-05', 'capabilities': {}, 'serverInfo': {'name': 's', 'version': '1'}}
sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': res}) + '\\n')
sys.stdout.flush()
time.sleep(60)
"""
_NOTIFICATION_AND_RESPONSE = """
import json, sys
req = json.loads(sys.stdin.readline())
notif = json.dumps({'jsonrpc': '2.0', 'method': 'notifications/message', 'params': {'data': 'hi'}})
res = json.dumps({
    'jsonrpc': '2.0',
    'id': req['id'],
    'result': {'protocolVersion': '2024-11-05', 'capabilities': {}, 'serverInfo': {'name': 's', 'version': '1'}},
})
sys.stdout.write(notif + '\\n' + res + '\\n')
sys.stdout.flush()
for _ in sys.stdin:
    pass
"""


_SPAWNS_GRANDCHILD = """
import pathlib, subprocess, sys
grand = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL)
pathlib.Path({pid_file}).write_text(str(grand.pid), encoding='utf-8')
for _ in sys.stdin:
    pass
"""


def _make_client(script: str, *, timeout_s: float = 0.3):
    """Build a client driving ``script`` and also return a list that captures the spawned ``Popen``."""
    procs: list[subprocess.Popen] = []

    def popen(*args, **kwargs):
        proc = subprocess.Popen(*args, **kwargs)
        procs.append(proc)
        return proc

    def thread(fn, *args, name=None, daemon=True, **kwargs):
        started = threading.Thread(target=fn, args=args, kwargs=kwargs, name=name, daemon=daemon)
        started.start()
        return started

    client = McpStdioClient(
        process=types.SimpleNamespace(popen=popen, thread=thread),
        command=sys.executable,
        args=['-c', script],
        timeout_s=timeout_s,
    )
    return client, procs


@pytest.mark.parametrize(
    'script',
    [_SILENT, _PARTIAL_LINE, _NOISE_THEN_SILENT],
    ids=['silent', 'partial-line', 'noise-then-silent'],
)
def test_initialize_times_out_and_stops_hung_server(script):
    client, procs = _make_client(script, timeout_s=0.3)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match='MCP request 1 timed out waiting for response'):
        client.start()
    elapsed = time.monotonic() - started
    assert elapsed < 10.0
    assert len(procs) == 1 and procs[0].poll() is not None
    assert client._proc is None
    client.stop()


def test_call_tool_times_out_and_stops_hung_server():
    client, procs = _make_client(_HANGS_ON_CALL, timeout_s=0.3)
    client.start()
    started = time.monotonic()
    with pytest.raises(TimeoutError, match='MCP request 2 timed out waiting for response'):
        client.call_tool(name='ping', arguments={})
    elapsed = time.monotonic() - started
    assert elapsed < 10.0
    assert procs[0].poll() is not None
    assert client._proc is None
    client.stop()


@pytest.mark.skipif(sys.platform == 'win32', reason='SIGTERM is POSIX-only')
def test_timeout_kills_and_reaps_server_ignoring_sigterm():
    client, procs = _make_client(_IGNORES_SIGTERM, timeout_s=0.3)
    with pytest.raises(TimeoutError, match='MCP request 1 timed out waiting for response'):
        client.start()
    assert len(procs) == 1 and procs[0].poll() is not None


def test_notification_and_response_in_single_write_succeeds():
    client, procs = _make_client(_NOTIFICATION_AND_RESPONSE, timeout_s=5.0)
    try:
        client.start()
    finally:
        client.stop()
    assert len(procs) == 1 and procs[0].poll() is not None


def test_stdout_queue_is_bounded_and_stop_does_not_hang_when_full(monkeypatch):
    """Unread notifications are bounded and stop() unblocks a reader waiting on a full queue."""
    import mcp_stdio_client

    script = """
import json, sys, time
req = json.loads(sys.stdin.readline())
res = {'protocolVersion': '2024-11-05', 'capabilities': {}, 'serverInfo': {'name': 's', 'version': '1'}}
sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': res}) + '\\n')
for i in range(50):
    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'method': 'notifications/message', 'params': {'i': i}}) + '\\n')
sys.stdout.flush()
time.sleep(60)
"""
    monkeypatch.setattr(mcp_stdio_client, '_MAX_STDOUT_QUEUE', 4)
    client, procs = _make_client(script, timeout_s=5.0)
    client.start()
    try:
        lines = client._lines
        assert lines is not None and lines.maxsize == 4
        deadline = time.monotonic() + 2.0
        while not lines.full() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert lines.full()
        assert lines.qsize() == 4
    finally:
        started = time.monotonic()
        client.stop()
        assert time.monotonic() - started < 5.0
    assert client._proc is None
    assert len(procs) == 1 and procs[0].poll() is not None


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX-only inherited-pipe grandchild and os.kill(pid, 0) check')
def test_stop_does_not_block_when_grandchild_holds_stdout_open(tmp_path):
    pid_file = tmp_path / 'grandchild.pid'
    client, procs = _make_client(_SPAWNS_GRANDCHILD.format(pid_file=repr(str(pid_file))), timeout_s=1.0)
    grand_pid = None
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError, match='MCP request 1 timed out waiting for response'):
            client.start()
        assert time.monotonic() - started < 10.0
        assert len(procs) == 1 and procs[0].poll() is not None
        assert client._proc is None
        grand_pid = int(pid_file.read_text(encoding='utf-8'))
        os.kill(grand_pid, 0)
    finally:
        if grand_pid is None and pid_file.exists():
            grand_pid = int(pid_file.read_text(encoding='utf-8'))
        if grand_pid is not None:
            try:
                os.kill(grand_pid, getattr(signal, 'SIGKILL', signal.SIGTERM))
            except OSError:
                pass
