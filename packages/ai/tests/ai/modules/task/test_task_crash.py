"""A real eaas.py runs a pipeline whose Python node ends its task process, or that eaas.py stops on request.

The node is `test_crash` (`nodes/src/nodes/test_crash`): a real node that ends
its task process the way the text it receives asks, hidden from the catalog
and refused on a hosted server. The builder places it with the other nodes,
so the test writes nothing into the source tree.
"""

import asyncio
import contextlib
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Optional
from unittest import mock

import pytest

from ai.account.store import Store
from ai.constants import CONST_TASK_DATA_PATH
from rocketride import TASK_STATE, RocketRideClient

_SERVER_DIR = Path(sys.executable).resolve().parent
_PROVIDER = 'test_crash'
_APIKEY = 'MYAPIKEY'

pytestmark = pytest.mark.skipif(
    not (_SERVER_DIR / 'ai' / 'eaas.py').is_file(), reason='needs the built server next to the engine'
)


def _pipeline(provider: str) -> dict:
    """A pipeline of its own: a run under the same identity would reuse the last test's dormant control (R240).

    A crash after RUNNING leaves its control dormant, and the next ``use()``
    of the same spec restarts that crashed engine under its key instead of
    starting the run the test is about.
    """
    return {
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'webhook',
                'name': 'Webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
            },
            {
                'id': 'crash_probe_1',
                'provider': provider,
                'config': {},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
        ],
        'source': 'webhook_1',
        'project_id': str(uuid.uuid4()),
    }


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _no_core_file() -> None:
    """
    Keep a crashing task from leaving a core dump, in a file or through a piped core_pattern.

    The limit is 1, not 0: when the host's core_pattern is a pipe (systemd-coredump,
    apport, WSL's wsl-capture-crash) the kernel ignores RLIMIT_CORE, except that 1
    stops the dump. A dump through the pipe holds the dying engine for as long as
    the whole of its memory takes to stream (seconds), which is longer than the
    server gives a process from its exit line to its exit, so the crash's own
    report would be refused. For a file one byte is below any core, so none is written.
    """
    import resource

    # A hard limit of 0 inherited from the runner cannot be raised to 1 by an
    # unprivileged process: it stays 0 (no file core; a piped pattern is then
    # the host's, and the engine is not dumpable anyway since R348)
    _, hard = resource.getrlimit(resource.RLIMIT_CORE)
    limit = 0 if hard == 0 else 1
    resource.setrlimit(resource.RLIMIT_CORE, (limit, limit))


@pytest.fixture(scope='module', params=[False, True], ids=['no-dumps', 'dumps'])
def server(request, tmp_path_factory):
    """A real server, without and with --dumps; its pipelines name the test_crash node."""
    dumps = request.param
    workspace = tmp_path_factory.mktemp('crash-node')

    port = _free_port()
    # Task ports too, apart from those of the builder's test servers, which start at 20000
    args = [sys.executable, 'ai/eaas.py', f'--port={port}', f'--base_port={_free_port()}']
    if dumps:
        args.append('--dumps')

    # Its own crash database, so no other engine's dump reaches the test task, and its
    # own store: without RR_STORE_URL a server keeps everything under the user's home
    # (~/.rocketlib/store), the developer's own. A value the runner set is replaced too,
    # so two servers of this module never share one
    store = workspace / 'store'
    env = dict(
        os.environ,
        RR_APIKEY=_APIKEY,
        ROCKETRIDE_CRASHDB_DIR=str(workspace / 'crashdb'),
        RR_STORE_URL=f'filesystem://{store}',
    )
    # Checked as the server will open it: the URL after its own expansion (%VAR%, ${VAR},
    # a leading ~) in the environment the server is given, so a workspace path holding
    # one of those can never send the store somewhere else unnoticed
    with mock.patch.dict(os.environ, env, clear=True):
        opened = Store._expand_url_path(env['RR_STORE_URL'])
    assert Path(opened.split('://', 1)[1]).resolve().is_relative_to(workspace.resolve()), (
        f"the server's store is not inside the test's workspace {workspace}: {opened}"
    )
    # A developer's opt-out would keep the engine dumpable (R348); the tests read the flag
    env.pop('RR_DUMPABLE', None)
    with open(workspace / 'server.log', 'wb') as log:
        proc = subprocess.Popen(
            args,
            cwd=_SERVER_DIR,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            preexec_fn=None if os.name == 'nt' else _no_core_file,
        )
        try:
            yield {
                'uri': f'http://127.0.0.1:{port}',
                'provider': _PROVIDER,
                'dumps': dumps,
                'log': workspace / 'server.log',
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


async def _connect(uri: str, on_event) -> RocketRideClient:
    deadline = time.monotonic() + 120
    while True:
        client = RocketRideClient(auth=_APIKEY, uri=uri, on_event=on_event)
        try:
            await client.connect()
            return client
        except Exception:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(1)


async def _until_running(client, token):
    # The state is the progress: a start moves through its states, and a start that has stopped
    # moving is stuck whatever the machine is doing
    watch = _Watchdog('the task did not start')
    while (status := await client.get_task_status(token))['state'] != TASK_STATE.RUNNING.value:
        watch.check(status.get('state'), status)
        await asyncio.sleep(0.5)


class _Lines(list):
    """The run's console lines; ``times`` holds when each arrived (time.monotonic())."""

    def __init__(self):
        super().__init__()
        self.times = []


#: How long nothing may change before a wait gives up, and the ceiling whatever happens.
#:
#: The budget is IDLE time, not elapsed time, and that is the whole of R319. A loaded machine
#: makes every step of a run slower without making any step stuck, and an absolute budget cannot
#: tell those apart: this file passed alone and on a quiet tip, and failed twice beside other
#: sessions' builds with "the task did not end" -- a run that was still moving when the clock ran
#: out. Waiting on progress instead fails a genuine stall in 45 s rather than 120, and does not
#: fail a run that is merely slow.
#:
#: The ceiling is below pytest's own 600 s timeout so that a run which really never moves fails
#: here, with this file's console and server log in the message, instead of being killed without
#: one.
_IDLE_BUDGET_SECONDS = 45.0
_RUN_CEILING_SECONDS = 420.0


class _Watchdog:
    """Fails a wait when nothing has changed for a while, rather than because it is slow."""

    def __init__(self, what: str, *, idle: float = _IDLE_BUDGET_SECONDS, ceiling: float = _RUN_CEILING_SECONDS):
        self._what = what
        self._idle = idle
        self._ceiling = ceiling
        self._started = time.monotonic()
        self._moved = self._started
        self._seen: object = object()  # nothing compares equal to this, so the first check counts as movement

    def check(self, progress: object, detail: object) -> None:
        """Note where the wait has reached, and assert it is still reaching somewhere.

        Args:
            progress: anything comparable that changes when the run moves -- a status, a count of
                console lines. It is compared, not interpreted, so a caller can pass a tuple of
                whatever it can see.
            detail: what to put in the message when the wait fails.
        """
        now = time.monotonic()
        if progress != self._seen:
            self._seen = progress
            self._moved = now
        waited = now - self._started
        assert waited < self._ceiling, f'{self._what} after {waited:.0f}s, the ceiling: {detail}'
        idle = now - self._moved
        assert idle < self._idle, (
            f'{self._what}: nothing has changed for {idle:.1f}s of the {waited:.1f}s waited '
            f'(a stall, not a slow machine); last seen {detail}'
        )


def _log_tail(path: Path, count: int = 60) -> str:
    """The last lines of the server's log, for a failure's message."""
    try:
        return '\n'.join(path.read_text(encoding='utf-8', errors='replace').splitlines()[-count:])
    except OSError as e:
        return f'(the server log could not be read: {e})'


async def _run(server, text: Optional[str], restart: bool = False):
    """
    Send the text to the crash node (none: stop the running task); return the final status and the console lines.

    A run that does not start or end in time fails with the server's log tail
    and the run's console in the message (R319): the timeouts seen on a loaded
    machine left nothing to read once the temporary directory was reused.
    """
    started_at = time.monotonic()
    console = _Lines()
    try:
        return await _run_once(server, text, restart, console)
    except AssertionError as e:
        raise AssertionError(
            f'{e}\n--- after {time.monotonic() - started_at:.1f} s; the run console ---\n'
            + '\n'.join(line.rstrip() for line in console[-40:])
            + f'\n--- the server log, last lines ({server["log"]}) ---\n'
            + _log_tail(server['log'])
        ) from e


async def _run_once(server, text: Optional[str], restart: bool, lines: _Lines):
    """One run for :func:`_run`; ``lines`` collects the console, and when each line came, as it arrives."""
    statuses = []

    async def on_event(message):
        if message.get('event') == 'output':
            lines.append(message.get('body', {}).get('output', ''))
            lines.times.append(time.monotonic())
        elif message.get('event') == 'apaevt_status_update':
            statuses.append(message.get('body') or {})

    client = await _connect(server['uri'], on_event)
    try:
        # Its own run on its own engine, never an earlier test's control. use()
        # answers once the run confirmed running, so the text below always
        # reaches a running task (R240)
        pipeline = _pipeline(server['provider'])
        started = await client.use(pipeline=pipeline)
        assert started['converged'] == 'started', started
        token = started['token']
        await client.add_monitor({'token': token}, ['output'])
        ended = [TASK_STATE.COMPLETED.value, TASK_STATE.CANCELLED.value]

        if text is None:
            await _until_running(client, token)
            if restart:
                await client.restart(
                    project_id=pipeline['project_id'], source=pipeline['source'], pipeline=pipeline, token=token
                )
                # A restart keeps the control and its id: the lookup finds the same one, and its monitors stay
                assert await client.get_task_token(pipeline['project_id'], pipeline['source']) == token
                await _until_running(client, token)
            # A terminated control is removed at once and its id is dead, so the run's last status
            # cannot be asked for afterwards: it is read from the summary events the run sends as it stops
            await client.add_monitor({'token': token}, ['output', 'summary'])
            del statuses[:]
            await client.terminate(token)
            # Progress is a summary event arriving or a console line: either says the run is still
            # stopping rather than wedged
            watch = _Watchdog('the task did not end')
            while not (statuses and statuses[-1].get('state') in ended):
                watch.check((len(statuses), statuses[-1].get('state') if statuses else None, len(lines)), statuses[-1:])
                await asyncio.sleep(0.5)
            return token, statuses[-1], lines

        # The task dies while it handles the text, so the send itself may fail
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.send(token, text, {}, 'text/plain'), 60)

        watch = _Watchdog('the task did not end')
        while (status := await client.get_task_status(token))['state'] not in ended:
            watch.check((status.get('state'), len(lines)), status)
            await asyncio.sleep(0.5)
        return token, status, lines
    finally:
        await client.disconnect()


def _dumps_of(lines):
    """The dump files the run's console named. A dump carries its engine's key, which the client never holds."""
    named = {line.rstrip()[len('Crash dump: ') :] for line in lines if line.startswith('Crash dump: ')}
    return [p for p in Path(CONST_TASK_DATA_PATH).rglob('*') if p.name in named and p.suffix in ('.dmp', '.mdmp')]


def _crash_lines(lines):
    return [line.rstrip() for line in lines if line.startswith('Unexpected termination: ')]


def _dump_lines(lines):
    return [line.rstrip() for line in lines if line.startswith('Crash dump: ')]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'text, windows, elsewhere',
    [
        (
            'segv',
            ['Application caught unhandled SEH exception: 0xc0000005'],
            ['Application received system signal: SIGSEGV: Invalid access to storage (11)'],
        ),
        # abort: on Windows the engine's abort handler reports it itself. Elsewhere abort() raises SIGABRT
        # again once the handler returns, racing the engine's signal listener thread that writes >EXIT:
        # Linux raises it at once, so the server reads the signal; macOS waits 10 ms, so the engine mostly wins
        (
            'abort',
            ['Application received system signal: SIGABRT: Abnormal termination triggered by abort call (22)'],
            ['Application received system signal: SIGABRT: Abnormal termination (6)', 'SIGABRT (code 6)'],
        ),
        # R348: an engine holding 1.5 GiB still reports its crash line. A core dump of it (a dumpable
        # engine, a piped core_pattern) held the process for seconds after the line, past the bound the
        # server gives a process from its exit line to its exit, so the server reported SIGABRT instead
        pytest.param(
            'segv-1536m',
            [],
            ['Application received system signal: SIGSEGV: Invalid access to storage (11)'],
            marks=pytest.mark.skipif(not sys.platform.startswith('linux'), reason='core dumps are Linux'),
        ),
    ],
    ids=['segv', 'abort', 'segv-1536m'],
)
async def test_a_node_that_crashes_stops_its_task_unexpectedly(server, text, windows, elsewhere):
    token, status, lines = await _run(server, text)
    dumps = _dumps_of(lines)
    try:
        assert status['status'] == 'Stopped unexpectedly', server['log'].read_text(errors='replace')
        assert status['exitMessage'] == 'Stopped unexpectedly'

        expected = windows if os.name == 'nt' else elsewhere
        assert _crash_lines(lines) in [[f'Unexpected termination: {e}'] for e in expected], lines
        if text == 'segv-1536m':
            # The engine is not dumpable (R348, apLib/plat/lin/init.cpp closeDumpable): the flag as the engine
            # itself reads it. The outcome below cannot show it: the server's RLIMIT_CORE of 1 (_no_core_file)
            # already stops a dump through a piped core_pattern, so it passed with the fix removed
            assert [line.strip() for line in lines if line.startswith('DUMPABLE ')] == ['DUMPABLE 0'], lines
            # The crash's text reaches the caller, then its exit, without a dump holding the process between
            started = next(t for line, t in zip(lines, lines.times) if 'Application received system signal' in line)
            ended = next(t for line, t in zip(lines, lines.times) if line.startswith('Unexpected termination: '))
            assert ended - started < 2.0, f'the exit came {ended - started:.2f} s after the crash text'
        if server['dumps']:
            assert len(dumps) == 1
            assert _dump_lines(lines) == [f'Crash dump: {dumps[0].name}'], lines
        else:
            assert dumps == []
            assert _dump_lines(lines) == [], lines
    finally:
        for dump in dumps:
            dump.unlink()


@pytest.mark.asyncio
async def test_a_crash_past_the_handlers_stops_its_task_unexpectedly(server):
    """The engine reports nothing; only the exit code tells the server."""
    text, crash = (
        ('failfast', 'STATUS_FAIL_FAST_EXCEPTION (code 0xc0000602)')
        if os.name == 'nt'
        else ('sigkill', 'SIGKILL (code 9)')
    )
    token, status, lines = await _run(server, text)
    assert status['status'] == 'Stopped unexpectedly', server['log'].read_text(errors='replace')
    assert _crash_lines(lines) == [f'Unexpected termination: {crash}']
    assert _dump_lines(lines) == []
    assert _dumps_of(lines) == []


@pytest.mark.asyncio
async def test_a_node_that_exits_stops_its_task(server):
    """exit(-1) is no crash, although on Windows its code 0xffffffff looks like an exception's."""
    token, status, lines = await _run(server, 'exit')
    assert status['status'] == 'Stopped', server['log'].read_text(errors='replace')
    assert _crash_lines(lines) == []
    assert _dumps_of(lines) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True], ids=['first-run', 'after-restart'])
async def test_a_stop_by_the_server_is_no_error(server, restart):
    """A stop the server asked for keeps exit code 0 whatever the engine reports.

    On Linux and macOS the engine reports its cancel, which the server does not read for such a stop; on
    Windows it is ended and reports nothing. What the engine reports is checked by the cancel from outside.

    A restart before the stop (the same pipeline, so the same control on the same engine) leaves the
    stop's exit code 0, as a new task's is.
    """
    token, status, lines = await _run(server, None, restart)
    log = server['log'].read_text(errors='replace')
    assert (status['status'], status['exitCode'], status['exitMessage']) == ('Stopped', 0, ''), log
    assert _crash_lines(lines) == []
    assert _dumps_of(lines) == []


@pytest.mark.asyncio
async def test_a_cancel_from_outside_the_server_stops_its_task(server):
    """A SIGTERM the server did not send.

    On Linux and macOS the engine reports its cancel with no text, so the message is empty, not the
    place in the code; on Windows os.kill is TerminateProcess, which tells the engine nothing.
    """
    token, status, lines = await _run(server, 'sigterm')
    log = server['log'].read_text(errors='replace')
    expected = ('Stopped', 15, 'Stopped') if os.name == 'nt' else ('Stopped', 1, '')
    assert (status['status'], status['exitCode'], status['exitMessage']) == expected, log
    assert _crash_lines(lines) == []
    assert _dumps_of(lines) == []
