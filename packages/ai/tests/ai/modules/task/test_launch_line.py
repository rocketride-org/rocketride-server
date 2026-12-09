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

"""
The launch line, the server's half (R293, R294).

A launch's secrets, the egress token and a private engine's env values, never
enter the task file on disk: ``TaskEngine._build_task`` puts them on a
``LaunchLine``, the task says ``launchLine: 1``, and the subprocess runtime
writes the line to the engine's stdin from a task of its own after spawn,
with ``--launch-line`` on the command line. A runtime that cannot deliver
the line, or a line over its cap, refuses the start before anything is
taken. ``create_subprocess_exec`` is stubbed; no process starts (the engine's
half is ``tests/rocketlib/test_launch_line.py``).
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.constants import CONST_LAUNCH_LINE_MAX_BYTES
from ai.modules.task.launcher import LaunchSpec, SubprocessLauncher
from ai.modules.task.launcher import subprocess as spawn
from ai.modules.task.launcher.base import (
    CONST_LAUNCH_LINE_FLAG,
    LaunchLine,
    check_launch_line,
    is_secret_egress_key,
    task_argv,
)
from ai.modules.task.task_engine import TaskEngine

from . import test_task_engine as engine_tests

#: This launch's egress token: on the line, never on disk.
TOKEN = 'per-launch-token-7f3c-never-on-disk'

#: The proxy's addresses: they stay in the task file.
ADDRESSES = {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}}

#: The egress block as ``TaskServer.egress_admit`` returns it.
EGRESS = {**ADDRESSES, 'token': TOKEN}

#: A private engine's default env: every value on the line, none on disk.
ENV = {
    'ROCKETRIDE_OPENAI_KEY': 'sk-env-value-91ad-never-on-disk',
    'ROCKETRIDE_PROMPT': 'a prompt value 5e2b never on disk',
}

#: A spec whose configs reference the env, as the engine runs it.
SPEC = {
    'schema': 2,
    'source': 'c',
    'components': [
        {
            'id': 'c',
            'provider': 'prompt',
            # old shape on purpose: which placeholders reach the launch line; never started
            'config': {'instructions': '${ROCKETRIDE_PROMPT}', 'apikey': '${ROCKETRIDE_OPENAI_KEY}'},
        }
    ],
}


def _engine(shared: bool = False) -> TaskEngine:
    """A request source's engine, private (its owner's env) or shared (no env)."""
    return TaskEngine(
        server=MagicMock(),
        id='t',
        project_id='p',
        source='c',
        engine_key='hash' if shared else 'hash:user-a',
        address='acme.p.s',
        pipeline={},
        shared=shared,
        env_source=AsyncMock(return_value=dict(ENV)),
    )


def _secrets_in(data: bytes) -> list:
    """Every secret of this launch that ``data`` holds."""
    return [secret for secret in (TOKEN, *ENV.values()) if secret.encode('utf-8') in data]


# ---------------------------------------------------------------------------
# _build_task: the secrets go on the line, the task says one is due
# ---------------------------------------------------------------------------


async def test_a_private_engines_task_holds_no_token_and_no_env_value_and_the_line_holds_both():
    """The task keeps the addresses, an empty env and ``launchLine: 1``; the line has the whole block and the env.

    Today: ``_build_task`` takes no ``line`` (TypeError), and the task it
    builds carries the token in ``egress`` and the values in ``config.env``.
    """
    line = LaunchLine()
    task = _engine()._build_task(SPEC, dict(ENV), egress=dict(EGRESS), line=line)

    assert _secrets_in(json.dumps(task).encode('utf-8')) == []
    assert task['config']['env'] == {}
    assert task['egress'] == ADDRESSES
    assert task['launchLine'] == 1
    assert line.due and line.egress == EGRESS and line.env == ENV


async def test_a_shared_engine_has_no_env_but_its_token_still_rides_a_line():
    """A shared engine's file had an empty env already; its token moves to the line all the same.

    Today: the token is in the task's ``egress`` section.
    """
    line = LaunchLine()
    task = _engine(shared=True)._build_task(SPEC, dict(ENV), egress=dict(EGRESS), line=line)

    assert _secrets_in(json.dumps(task).encode('utf-8')) == []
    assert task['launchLine'] == 1 and task['egress'] == ADDRESSES
    assert line.egress == EGRESS and line.env == {}


async def test_no_proxy_and_no_env_means_no_line():
    """Nothing secret to carry: the task names no line and none is due (today's file for such a launch)."""
    line = LaunchLine()
    task = _engine()._build_task(SPEC, {}, egress=None, line=line)

    assert 'launchLine' not in task and 'egress' not in task
    assert not line.due


def test_the_secret_members_are_the_ones_egress_cpp_masks():
    """Token, secret or key in the name, in any case (egress.cpp's isSecretKey); the addresses are not."""
    assert all(is_secret_egress_key(name) for name in ('token', 'Token', 'apiKey', 'client_secret'))
    assert not any(is_secret_egress_key(name) for name in ('runtime', 'host', 'ports', 'ca'))


def test_the_line_is_one_compact_json_line_and_its_repr_holds_nothing():
    """``{"v":1,"env":{...},"egress":{...}}`` and one newline, a value's own newline escaped; no field in the repr.

    Today: ``LaunchLine`` does not exist (ImportError).
    """
    line = LaunchLine(
        egress=dict(EGRESS), env={**ENV, 'ROCKETRIDE_PEM': '-----BEGIN-----\nAB\n-----END-----', 'ROCKETRIDE_U': 'é'}
    )
    data = line.encode()

    assert data.endswith(b'\n') and data.count(b'\n') == 1
    assert data.startswith(b'{"v":1,"env":{')
    assert json.loads(data) == {'v': 1, 'env': line.env, 'egress': EGRESS}
    assert data.isascii()
    assert _secrets_in(repr(line).encode('utf-8')) == []
    # No egress block: the member is left out
    assert json.loads(LaunchLine(env={'ROCKETRIDE_A': 'a'}).encode()) == {'v': 1, 'env': {'ROCKETRIDE_A': 'a'}}


# ---------------------------------------------------------------------------
# The command line and the refusals
# ---------------------------------------------------------------------------


def _spec(**overrides) -> LaunchSpec:
    """A LaunchSpec for one start, overridable per test."""
    values = dict(
        task_id='task-1', task_file=b'{"type": "pipeline"}\n\n', token_sha256='a' * 64, env={'PATH': '/usr/bin'}
    )
    values.update(overrides)
    return LaunchSpec(**values)


def test_the_flag_is_on_the_command_line_exactly_when_a_line_is_due_and_the_line_never_is():
    """``--launch-line`` with a line, none without; no byte of the line in argv or in the spec's repr.

    Today: ``LaunchSpec`` takes no ``launch_line`` (TypeError).
    """
    line = LaunchLine(egress=dict(EGRESS), env=dict(ENV)).encode()
    with_line = task_argv(_spec(launch_line=line), 'node.py', 'task.json', 5, '127.0.0.1', None)
    without = task_argv(_spec(), 'node.py', 'task.json', 5, '127.0.0.1', None)

    assert with_line.count(CONST_LAUNCH_LINE_FLAG) == 1 and CONST_LAUNCH_LINE_FLAG not in without
    assert _secrets_in(' '.join(with_line).encode('utf-8')) == []
    assert _secrets_in(repr(_spec(launch_line=line)).encode('utf-8')) == []


def test_the_specs_repr_holds_neither_the_task_file_nor_the_line():
    """A self-driven engine's task file holds its component configs, env placeholders filled (R286): no repr shows it.

    Today: ``task_file`` is in the repr, so a log line of the spec prints
    the configs, the credential value among them.
    """
    task_file = json.dumps(
        {'config': {'pipeline': {'schema': 2, 'components': [{'config': {'apikey': ENV['ROCKETRIDE_OPENAI_KEY']}}]}}}
    )
    line = LaunchLine(egress=dict(EGRESS), env=dict(ENV)).encode()
    shown = repr(_spec(task_file=task_file.encode('utf-8'), launch_line=line))

    assert 'task_file' not in shown and 'launch_line' not in shown
    assert _secrets_in(shown.encode('utf-8')) == []
    assert 'task-1' in shown


def test_a_runtime_that_does_not_say_it_delivers_the_line_is_refused_and_no_line_needs_nothing():
    """No fallback: a line the runtime cannot deliver refuses the start, naming the runtime; no line, no check."""
    docker = SimpleNamespace(name='docker')
    with pytest.raises(RuntimeError, match='the docker runtime cannot deliver the launch line'):
        check_launch_line(docker, b'{"v":1}\n')
    check_launch_line(docker, None)


def test_a_line_over_the_cap_is_refused_naming_the_size_and_the_cap_never_a_value():
    """The cap counts the JSON text without its newline; the message names the numbers alone."""
    at_cap = b'x' * CONST_LAUNCH_LINE_MAX_BYTES + b'\n'
    check_launch_line(SubprocessLauncher(MagicMock()), at_cap)

    over = b'{"v":1,"env":{"ROCKETRIDE_X":"' + b'secret' * (CONST_LAUNCH_LINE_MAX_BYTES // 6) + b'"}}\n'
    with pytest.raises(RuntimeError) as refused:
        check_launch_line(SubprocessLauncher(MagicMock()), over)
    assert str(refused.value) == (
        f'Refusing to run: the launch line is {len(over) - 1} bytes, over its cap of {CONST_LAUNCH_LINE_MAX_BYTES}'
    )
    assert 'secret' not in str(refused.value)


# ---------------------------------------------------------------------------
# The subprocess runtime writes the line
# ---------------------------------------------------------------------------


class _Stdin:
    """The child's stdin pipe: records writes; ``drain`` waits on ``gate`` when one is given."""

    def __init__(self, gate: asyncio.Event = None, fail: BaseException = None) -> None:
        """A pipe that takes everything, waits on a gate, or fails its drain."""
        self.written = []
        self.drained = 0
        self.closed = False
        self._gate = gate
        self._fail = fail

    def write(self, data: bytes) -> None:
        """Record what goes into the pipe."""
        self.written.append(bytes(data))

    async def drain(self) -> None:
        """Wait for the gate (a full pipe), or fail (an engine that ended)."""
        if self._gate is not None:
            await self._gate.wait()
        if self._fail is not None:
            raise self._fail
        self.drained += 1

    def close(self) -> None:
        """Closing stdin would end an --autoterm engine: never done here."""
        self.closed = True


@pytest.fixture
def launches(monkeypatch, tmp_path):
    """Record create_subprocess_exec calls; the fake process's stdin is ``launches.stdin``."""
    calls = SimpleNamespace(calls=[], stdin=_Stdin())

    async def fake_exec(*argv, **kwargs):
        """Record the call; no process starts."""
        calls.calls.append((argv, kwargs))
        return SimpleNamespace(pid=4242, returncode=None, stdin=calls.stdin)

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))
    return calls


def _server() -> SimpleNamespace:
    """A stand-in for TaskServer's port pool."""
    return SimpleNamespace(assign_port=MagicMock(return_value=20007), release_port=MagicMock())


async def test_the_runtime_writes_exactly_the_one_line_and_keeps_stdin_open(launches):
    """One write of the line, drained; stdin stays open for --autoterm; the flag is on the command line.

    Today: ``LaunchSpec`` takes no ``launch_line``, and nothing is ever
    written to the child's stdin.
    """
    line = LaunchLine(egress=dict(EGRESS), env=dict(ENV)).encode()
    launch = await SubprocessLauncher(_server()).start(_spec(launch_line=line))
    try:
        await launch._delivery
        assert launches.stdin.written == [line] and launches.stdin.drained == 1
        assert not launches.stdin.closed
        ((argv, _),) = launches.calls
        assert CONST_LAUNCH_LINE_FLAG in argv
    finally:
        await launch.cleanup()


async def test_a_launch_without_a_line_writes_nothing(launches):
    """No line: no flag and no write (the runtime's behaviour before R293)."""
    launch = await SubprocessLauncher(_server()).start(_spec())
    try:
        assert launch._delivery is None and launches.stdin.written == []
        assert CONST_LAUNCH_LINE_FLAG not in launches.calls[0][0]
    finally:
        await launch.cleanup()


async def test_spawn_never_waits_for_the_engine_to_read_a_long_line(monkeypatch, tmp_path):
    """A line over the pipe's buffer is written by a task of its own: start returns while the drain still waits.

    Today: no line is written, so there is no write to run apart (the spec
    cannot even carry one).
    """
    gate = asyncio.Event()
    stdin = _Stdin(gate=gate)

    async def fake_exec(*argv, **kwargs):
        return SimpleNamespace(pid=4242, returncode=None, stdin=stdin)

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))

    line = LaunchLine(env={'ROCKETRIDE_PROMPT': 'p' * (512 * 1024)}).encode()
    launch = await asyncio.wait_for(SubprocessLauncher(_server()).start(_spec(launch_line=line)), timeout=5)
    try:
        await asyncio.sleep(0)
        assert not launch._delivery.done() and stdin.drained == 0
        gate.set()
        await asyncio.wait_for(launch._delivery, timeout=5)
        assert stdin.written == [line] and stdin.drained == 1
    finally:
        await launch.cleanup()


async def test_an_engine_that_ends_before_reading_the_line_is_logged_by_the_error_type_only(monkeypatch, tmp_path):
    """The failed write is logged with its type, never the line; nothing is raised into the event loop."""
    stdin = _Stdin(fail=BrokenPipeError(32, 'Broken pipe'))

    async def fake_exec(*argv, **kwargs):
        return SimpleNamespace(pid=4242, returncode=None, stdin=stdin)

    logged = []
    monkeypatch.setattr(spawn, 'debug', lambda *args: logged.append(' '.join(map(str, args))))
    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))

    launch = await SubprocessLauncher(_server()).start(
        _spec(launch_line=LaunchLine(egress=dict(EGRESS), env=dict(ENV)).encode())
    )
    try:
        await launch._delivery
        assert logged == ['The launch line was not delivered to the engine: BrokenPipeError']
    finally:
        await launch.cleanup()


async def test_cleanup_stops_a_write_still_waiting_on_the_pipe(monkeypatch, tmp_path):
    """The launch ends while the engine never read: the waiting write is cancelled, not left behind."""
    stdin = _Stdin(gate=asyncio.Event())

    async def fake_exec(*argv, **kwargs):
        return SimpleNamespace(pid=4242, returncode=None, stdin=stdin)

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))

    launch = await SubprocessLauncher(_server()).start(_spec(launch_line=LaunchLine(env=dict(ENV)).encode()))
    delivery = launch._delivery
    await asyncio.sleep(0)
    await launch.cleanup()
    with pytest.raises(asyncio.CancelledError):
        await delivery


async def test_the_runtime_refuses_an_over_cap_line_before_it_takes_anything(launches, tmp_path):
    """Refused before the file, the port and the process: nothing to give back, no file with any secret.

    Today: there is no cap, and the spec cannot carry a line.
    """
    server = _server()
    over = LaunchLine(env={'ROCKETRIDE_PROMPT': 'q' * (CONST_LAUNCH_LINE_MAX_BYTES + 1)}).encode()

    with pytest.raises(RuntimeError, match=f'over its cap of {CONST_LAUNCH_LINE_MAX_BYTES}$'):
        await SubprocessLauncher(server).start(_spec(launch_line=over))

    assert launches.calls == [] and launches.stdin.written == []
    server.assign_port.assert_not_called()
    assert os.listdir(tmp_path) == []


async def test_a_runtime_that_cannot_deliver_the_line_refuses_before_it_takes_anything(launches, tmp_path):
    """``delivers_launch_line`` False: refused naming the runtime; no file, port or process (there is no fallback).

    Today: ``delivers_launch_line`` does not exist, and the line has no
    place to go but the task file.
    """

    class _NoStdin(SubprocessLauncher):
        name = 'nostdin'
        delivers_launch_line = False

    server = _server()
    with pytest.raises(RuntimeError, match='the nostdin runtime cannot deliver the launch line'):
        await _NoStdin(server).start(_spec(launch_line=LaunchLine(egress=dict(EGRESS)).encode()))

    assert launches.calls == []
    server.assign_port.assert_not_called()
    assert os.listdir(tmp_path) == []


# ---------------------------------------------------------------------------
# start_task end to end: the file on disk
# ---------------------------------------------------------------------------


async def test_the_task_file_on_disk_of_a_private_engine_with_env_and_a_proxy_holds_no_secret(monkeypatch):
    """The bytes the runtime wrote to the 0600 file: neither the token nor any env value; the line is due.

    Read at spawn, while the file exists (the stubbed spawn then stops the
    launch, and the runtime removes the file). Today: the file carries the
    token in ``egress`` and every value in ``config.env``.
    """
    t, _ = engine_tests._startable_task(monkeypatch)
    del t._task_file_bytes  # the real writer
    t._default_env = AsyncMock(return_value=dict(ENV))
    t._server.egress_admit = lambda engine, runtime: dict(EGRESS)
    seen = {}

    async def fake_exec(*argv, **kwargs):
        """Read the task file the runtime wrote, then stop before any process starts."""
        with open(argv[2], 'rb') as f:
            seen['file'] = f.read()
        seen['argv'] = argv
        raise engine_tests._LaunchStop()

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)

    with pytest.raises(engine_tests._LaunchStop):
        await TaskEngine.start_task(t)

    data = seen['file']
    assert _secrets_in(data) == []
    task = json.loads(data)
    assert task['launchLine'] == 1 and task['config']['env'] == {} and task['egress'] == ADDRESSES
    assert CONST_LAUNCH_LINE_FLAG in seen['argv']
    assert _secrets_in(' '.join(seen['argv']).encode('utf-8')) == []


async def test_start_task_refuses_a_runtime_that_cannot_deliver_the_line_before_it_launches(monkeypatch):
    """The engine's own check, for every runtime: a line is due and the runtime says it cannot carry it.

    Today: the start launches, the secrets in the task file.
    """
    t, _ = engine_tests._startable_task(monkeypatch)
    del t._task_file_bytes
    t._default_env = AsyncMock(return_value=dict(ENV))
    start = AsyncMock()
    t._launcher = SimpleNamespace(name='docker', task_data_path=t._launcher.task_data_path, start=start)

    with pytest.raises(RuntimeError, match='the docker runtime cannot deliver the launch line'):
        await TaskEngine.start_task(t)

    start.assert_not_awaited()
    assert t._start_failed
    t._terminated.assert_awaited_once()
