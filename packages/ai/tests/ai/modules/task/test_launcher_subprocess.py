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
Unit tests for the subprocess runtime (``ai.modules.task.launcher.subprocess``).

The runtime is the launch block ``TaskEngine.start_task`` used to hold, so these pin
what it does: the 0600 task file, the port from the pool, the python shim for
VS Code debugging, and what cleanup and a failed start give back.
``create_subprocess_exec`` is stubbed; no process starts.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import stat
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.constants import CONST_SUBPROCESS_BUFFER_LIMIT
from ai.modules.task.launcher import LaunchSpec, SubprocessLauncher
from ai.modules.task.launcher import subprocess as spawn
from ai.modules.task.launcher.subprocess import file_checksum
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import TaskError

from .test_task_engine import _fields_of_a_start_the_server_cut, _stop_while_starting


def _spec(**overrides) -> LaunchSpec:
    """A LaunchSpec for one start, overridable per test."""
    values = dict(
        task_id='task-1',
        task_file=b'{"type": "pipeline"}\n\n',
        token_sha256='a' * 64,
        env={'PATH': '/usr/bin'},
    )
    values.update(overrides)
    return LaunchSpec(**values)


def _server() -> SimpleNamespace:
    """A stand-in for TaskServer's port pool."""
    return SimpleNamespace(assign_port=MagicMock(return_value=20007), release_port=MagicMock())


class _Process:
    """Just enough of asyncio.subprocess.Process."""

    def __init__(self, pid: int = 4242) -> None:
        """A running process with this pid."""
        self.pid = pid
        self.returncode = None


@pytest.fixture
def launches(monkeypatch, tmp_path):
    """Record create_subprocess_exec calls and hand back a fake process."""
    calls = []

    async def fake_exec(*argv, **kwargs):
        """Record the call; no process starts."""
        calls.append((argv, kwargs))
        return _Process()

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)
    if hasattr(spawn.os, 'killpg'):
        monkeypatch.setattr(spawn.os, 'killpg', MagicMock())
    # The task files go to the test's own directory, not the system temp directory
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    # start() creates the task data directory: one that exists, not the one next to the interpreter
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))
    return calls


# ---------------------------------------------------------------------------
# start / cleanup
# ---------------------------------------------------------------------------


async def test_start_writes_a_private_task_file_and_takes_a_port(launches):
    """The task file is 0600 with the spec's bytes; the port is the pool's; the env is the spec's."""
    server = _server()
    launch = await SubprocessLauncher(server).start(_spec())
    try:
        ((argv, kwargs),) = launches
        taskpath = argv[2]
        with open(taskpath, 'rb') as f:
            assert f.read() == b'{"type": "pipeline"}\n\n'
        if os.name != 'nt':
            assert stat.S_IMODE(os.stat(taskpath).st_mode) == 0o600
        assert argv[0] == sys.executable
        assert kwargs['env'] == {'PATH': '/usr/bin'}
        assert kwargs['cwd'] == os.path.dirname(sys.executable)
        assert kwargs['limit'] == CONST_SUBPROCESS_BUFFER_LIMIT
        assert kwargs['start_new_session'] == (os.name != 'nt')
        for stream in ('stdin', 'stdout', 'stderr'):
            assert kwargs[stream] == asyncio.subprocess.PIPE
        assert launch.address == '127.0.0.1:20007'
    finally:
        await launch.cleanup()


async def test_cleanup_removes_the_file_and_gives_the_port_back_once(launches):
    """Cleanup releases the port and the file; a second call does nothing."""
    server = _server()
    launch = await SubprocessLauncher(server).start(_spec())
    taskpath = launches[0][0][2]

    await launch.cleanup()
    await launch.cleanup()

    assert not os.path.exists(taskpath)
    server.release_port.assert_called_once_with(20007)


# ---------------------------------------------------------------------------
# The launch's own folder
# ---------------------------------------------------------------------------


async def test_a_launch_gets_its_own_folder_and_looks_for_its_nodes_there(launches, monkeypatch, tmp_path):
    """A server with no node sources: RR_ENV_DIR names the folder, --nodes= its nodes folder, made before the start."""
    monkeypatch.setattr(spawn, 'nodesSourceDir', lambda: '')
    env_dir = str(tmp_path / 'envs' / '7')
    nodes_dir = os.path.join(env_dir, 'nodes')
    seen = []
    recorded = spawn.asyncio.create_subprocess_exec

    async def fake_exec(*argv, **kwargs):
        """Whether the nodes folder is there when the process is started."""
        seen.append(os.path.isdir(nodes_dir))
        return await recorded(*argv, **kwargs)

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', fake_exec)
    # A value of the engine's own environment never names the folder
    spec = _spec(env_dir=env_dir, env={'PATH': '/usr/bin', 'RR_ENV_DIR': '/somewhere/else'}, args=['--nodes=/pipe'])

    launch = await SubprocessLauncher(_server()).start(spec)
    try:
        ((argv, kwargs),) = launches
        assert seen == [True]
        assert kwargs['env'] == {'PATH': '/usr/bin', 'RR_ENV_DIR': env_dir}
        # Ahead of the pipeline's own arguments: the first --nodes= is the one the engine takes
        assert [a for a in argv if a.startswith('--nodes=')] == [f'--nodes={nodes_dir}', '--nodes=/pipe']
        # The spec's own environment is not written to
        assert spec.env == {'PATH': '/usr/bin', 'RR_ENV_DIR': '/somewhere/else'}
    finally:
        await launch.cleanup()


async def test_a_server_with_node_sources_passes_them_and_still_names_the_launchs_folder(
    launches, monkeypatch, tmp_path
):
    """The task looks for its nodes in the server's sources, as before; its folder is made and named all the same."""
    monkeypatch.setattr(spawn, 'nodesSourceDir', lambda: '/repo/nodes/src/nodes')
    env_dir = str(tmp_path / 'envs' / '8')

    launch = await SubprocessLauncher(_server()).start(_spec(env_dir=env_dir))
    try:
        ((argv, kwargs),) = launches
        assert [a for a in argv if a.startswith('--nodes=')] == ['--nodes=/repo/nodes/src/nodes']
        assert kwargs['env']['RR_ENV_DIR'] == env_dir
        assert os.path.isdir(os.path.join(env_dir, 'nodes'))
    finally:
        await launch.cleanup()


async def test_a_launchs_folder_is_removed_once_its_process_has_ended_and_never_before(launches, monkeypatch, tmp_path):
    """The cleanup of a launch whose process still runs leaves the folder it reads; the one after its end removes it."""
    monkeypatch.setattr(spawn, 'nodesSourceDir', lambda: '')
    env_dir = tmp_path / 'envs' / '9'
    other = tmp_path / 'envs' / '10' / 'nodes'
    other.mkdir(parents=True)
    launch = await SubprocessLauncher(_server()).start(_spec(env_dir=str(env_dir)))
    # What a run leaves in its folder: installed packages, unpacked nodes
    (env_dir / 'nodes' / 'acme__echo').mkdir()
    (env_dir / 'nodes' / 'acme__echo' / 'IGlobal.py').write_text('x')

    # The process is alive
    await launch.cleanup()
    assert (env_dir / 'nodes' / 'acme__echo' / 'IGlobal.py').is_file()

    # It has ended, and the folder cannot be removed yet (a file in it is still held): the launch keeps
    # its path and says so, and the next cleanup tries again
    launch.process.returncode = 0
    said = []
    monkeypatch.setattr(spawn, 'warning', said.append)
    real_rmtree = spawn.shutil.rmtree
    monkeypatch.setattr(spawn.shutil, 'rmtree', lambda *args, **kwargs: None)
    await launch.cleanup()
    assert env_dir.exists() and said == [f'The launch folder {env_dir} could not be removed completely']

    monkeypatch.setattr(spawn.shutil, 'rmtree', real_rmtree)
    await launch.cleanup()
    assert not env_dir.exists()
    # Only that launch's folder: another launch's stays
    assert other.is_dir()


async def test_a_start_that_fails_leaves_no_launch_folder(monkeypatch, tmp_path):
    """No process runs in it, so the folder made for the launch goes with the task file and the port."""

    async def failing_exec(*argv, **kwargs):
        """A process that cannot start."""
        raise OSError('no engine')

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', failing_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))
    env_dir = tmp_path / 'envs' / '11'

    with pytest.raises(OSError, match='no engine'):
        await SubprocessLauncher(_server()).start(_spec(env_dir=str(env_dir)))

    assert not env_dir.exists()


async def test_a_launch_without_a_folder_is_started_as_before(launches, monkeypatch):
    """No env_dir: no RR_ENV_DIR, and no --nodes= on a server with no node sources."""
    monkeypatch.setattr(spawn, 'nodesSourceDir', lambda: '')
    launch = await SubprocessLauncher(_server()).start(_spec())
    try:
        ((argv, kwargs),) = launches
        assert kwargs['env'] == {'PATH': '/usr/bin'}
        assert not [a for a in argv if a.startswith('--nodes=')]
    finally:
        await launch.cleanup()


async def test_the_server_start_removes_the_launch_folders_no_live_server_owns(monkeypatch, tmp_path):
    """Several servers run from one engine folder: a start removes its own leftovers and a dead server's, no live one's."""
    import psutil

    engine = tmp_path / 'engine' / 'engine.exe'
    envs = engine.parent / 'envs'
    own, alive, gone = str(os.getpid()), '424242', '434343'
    for left in (f'{own}/3/nodes/acme__echo', f'{own}/12', f'{alive}/1/site-libs', f'{gone}/1', 'not-a-server'):
        (envs / left).mkdir(parents=True)
    (envs / own / '3' / 'nodes' / 'acme__echo' / 'IGlobal.py').write_text('x')
    (engine.parent / 'nodes').mkdir()
    # The folder under the engine executable's, as the runtime itself names it
    monkeypatch.undo()
    monkeypatch.setattr(spawn.sys, 'executable', str(engine))
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(psutil, 'pid_exists', lambda pid: pid == int(alive))
    assert spawn.envs_root() == str(envs / own)

    await SubprocessLauncher(_server()).prepare()

    # Another server that is still running keeps its launches' folders
    assert sorted(os.listdir(envs)) == [alive]
    assert (envs / alive / '1' / 'site-libs').is_dir()
    # Nothing else beside the engine is touched
    assert (engine.parent / 'nodes').is_dir()
    shutil.rmtree(envs)
    # A server that never launched has no such folder, and its start is no error
    await SubprocessLauncher(_server()).prepare()


async def test_failed_task_file_and_sweep_removals_log_warnings(monkeypatch, tmp_path):
    """A task file or swept launch folder that cannot be removed is named via warning(), not debug()."""
    warned: list[str] = []
    monkeypatch.setattr(spawn, 'warning', warned.append)

    # _release logs warning naming the task file when os.remove fails
    tf = tmp_path / 'task-locked.json'
    tf.write_text('{}')
    monkeypatch.setattr(spawn.os, 'remove', lambda _p: (_ for _ in ()).throw(PermissionError('locked')))
    spawn._release(_server(), str(tf), None)
    assert any(str(tf) in msg for msg in warned)

    # _sweep_envs logs warning naming the leftover folder when rmtree leaves it behind
    warned.clear()
    engine = tmp_path / 'engine' / 'engine.exe'
    leftover = engine.parent / 'envs' / '999999'
    leftover.mkdir(parents=True)
    monkeypatch.setattr(spawn.sys, 'executable', str(engine))
    import psutil

    monkeypatch.setattr(psutil, 'pid_exists', lambda _pid: False)
    monkeypatch.setattr(spawn.shutil, 'rmtree', lambda *args, **kwargs: None)
    spawn._sweep_envs()
    assert warned == [f'The launch folder {leftover} could not be removed completely']


async def test_failed_task_file_removal_is_retried_and_swept_on_start(monkeypatch, launches, tmp_path):
    """A task file whose first removal fails stays queued for retry (cleanup + launcher) and startup sweep."""
    import psutil

    server = _server()
    launcher = SubprocessLauncher(server)
    launch = await launcher.start(_spec())
    taskpath = launches[0][0][2]
    assert os.path.exists(taskpath)

    # First cleanup fails to remove the file: port is released once, path stays on launch + launcher
    real_remove = os.remove
    monkeypatch.setattr(spawn.os, 'remove', _refuse)
    await launch.cleanup()
    assert os.path.exists(taskpath)
    assert launch._taskpath == taskpath
    assert taskpath in launcher._leftover_taskfiles
    server.release_port.assert_called_once_with(20007)

    # A second launch.cleanup() retries removal without double-releasing the port
    monkeypatch.setattr(spawn.os, 'remove', real_remove)
    await launch.cleanup()
    assert not os.path.exists(taskpath)
    assert launch._taskpath is None
    assert taskpath not in launcher._leftover_taskfiles
    server.release_port.assert_called_once_with(20007)

    # launcher.start() automatically retries leftover task files queued on the launcher
    stale = tmp_path / 'task-stale-p1-aaa111.json'
    stale.write_text('{}')
    launcher._leftover_taskfiles.add(str(stale))
    launch2 = await launcher.start(_spec())
    try:
        assert not stale.exists()
        assert str(stale) not in launcher._leftover_taskfiles
    finally:
        await launch2.cleanup()

    # Startup sweep removes task files from dead servers or own PID, never another live server's,
    # skips directories, survives out-of-range PIDs, and queues failed sweep removals for retry
    own = os.getpid()
    alive_pid, dead_pid = own + 11111, own + 22222
    own_file = tmp_path / f'task-proj.src-p{own}-abc123.json'
    dead_file = tmp_path / f'task-proj.src-p{dead_pid}-def456.json'
    alive_file = tmp_path / f'task-proj.src-p{alive_pid}-ghi789.json'
    huge_pid_file = tmp_path / 'task-proj.src-p99999999999999999999-jkl012.json'
    dir_entry = tmp_path / f'task-proj.src-p{dead_pid}-dir123.json'
    other_file = tmp_path / 'unrelated.json'
    for f in (own_file, dead_file, alive_file, huge_pid_file, other_file):
        f.write_text('{}')
    dir_entry.mkdir()

    def fake_pid_exists(pid):
        if pid > 2**31 - 1:
            raise OverflowError('pid too large')
        return pid == alive_pid

    monkeypatch.setattr(psutil, 'pid_exists', fake_pid_exists)
    monkeypatch.setattr(spawn, '_sweep_envs', lambda: None)

    await launcher.prepare()

    assert not own_file.exists()
    assert not dead_file.exists()
    assert alive_file.exists()
    assert huge_pid_file.exists()
    assert dir_entry.is_dir()
    assert other_file.exists()

    # Failed removal during startup sweep is queued into _leftover_taskfiles for later retry
    locked_dead = tmp_path / f'task-proj.src-p{dead_pid}-lck123.json'
    locked_dead.write_text('{}')
    monkeypatch.setattr(spawn.os, 'remove', _refuse)
    await launcher.prepare()
    assert str(locked_dead) in launcher._leftover_taskfiles
    monkeypatch.setattr(spawn.os, 'remove', real_remove)
    launcher.cleanup_leftovers()
    assert not locked_dead.exists()


@pytest.mark.asyncio
async def test_startup_sweep_skips_taskfile_symlinks(tmp_path, launches, monkeypatch):
    """Startup sweep leaves symlink entries untouched; skips on hosts without symlink privileges."""
    import psutil

    launcher = SubprocessLauncher(_server())
    dead_pid = os.getpid() + 22222
    symlink_target = tmp_path / 'target.txt'
    symlink_target.write_text('{}')
    symlink_entry = tmp_path / f'task-proj.src-p{dead_pid}-sym123.json'
    try:
        symlink_entry.symlink_to(symlink_target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'symlinks unavailable on this system: {exc}')

    monkeypatch.setattr(psutil, 'pid_exists', lambda _pid: False)
    monkeypatch.setattr(spawn, '_sweep_envs', lambda: None)

    await launcher.prepare()

    assert symlink_entry.is_symlink() and symlink_target.exists()


# ---------------------------------------------------------------------------
# The server's settings a task needs, as flags
# ---------------------------------------------------------------------------

_SETTING_FLAGS = ('--oauth-broker=', '--media-ffmpeg=', '--media-ffmpeg-timeout=')


async def test_the_server_settings_ride_the_command_line_before_the_pipelines_args(launches):
    """Each setting the spec carries is its own flag, value as given, ahead of the pipeline's own arguments."""
    spec = _spec(
        oauth_broker='https://broker.corp.example',
        media_ffmpeg='/opt/ffmpeg/bin/ffmpeg',
        media_ffmpeg_timeout='12.5',
        args=['--oauth-broker=https://pipeline.example'],
    )
    launch = await SubprocessLauncher(_server()).start(spec)
    try:
        ((argv, kwargs),) = launches
        flags = [a for a in argv if a.startswith(_SETTING_FLAGS)]
        assert flags == [
            '--oauth-broker=https://broker.corp.example',
            '--media-ffmpeg=/opt/ffmpeg/bin/ffmpeg',
            '--media-ffmpeg-timeout=12.5',
            '--oauth-broker=https://pipeline.example',
        ]
        # None of them is in the task's environment
        assert kwargs['env'] == {'PATH': '/usr/bin'}
    finally:
        await launch.cleanup()


@pytest.mark.parametrize(
    ('field', 'flag'),
    [
        ('oauth_broker', '--oauth-broker='),
        ('media_ffmpeg', '--media-ffmpeg='),
        ('media_ffmpeg_timeout', '--media-ffmpeg-timeout='),
    ],
)
@pytest.mark.parametrize('unset', [None, ''])
async def test_a_server_setting_left_unset_puts_no_flag(launches, field, flag, unset):
    """A setting the operator did not set adds nothing; the others still ride."""
    values = {'oauth_broker': 'https://b', 'media_ffmpeg': '/opt/ffmpeg', 'media_ffmpeg_timeout': '30'}
    values[field] = unset
    launch = await SubprocessLauncher(_server()).start(_spec(**values))
    try:
        ((argv, _),) = launches
        flags = [a for a in argv if a.startswith(_SETTING_FLAGS)]
        assert not any(a.startswith(flag) for a in flags)
        assert len(flags) == 2
    finally:
        await launch.cleanup()


async def test_no_server_setting_puts_no_flag(launches):
    """A spec that carries none (the defaults) gets none of the three flags."""
    launch = await SubprocessLauncher(_server()).start(_spec())
    try:
        ((argv, _),) = launches
        assert [a for a in argv if a.startswith(_SETTING_FLAGS)] == []
    finally:
        await launch.cleanup()


async def test_a_failed_start_gives_back_what_it_took(monkeypatch, tmp_path):
    """When the process cannot start, the task file is removed and the port released."""
    written = []
    real_write = spawn.write_task_file

    async def recording_write(task_id, data):
        """Write the task file as the runtime does, and remember where."""
        path = await real_write(task_id, data)
        written.append(path)
        return path

    async def failing_exec(*argv, **kwargs):
        """A process that cannot start."""
        raise OSError('no engine')

    monkeypatch.setattr(spawn, 'write_task_file', recording_write)
    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', failing_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))
    server = _server()

    with pytest.raises(OSError, match='no engine'):
        await SubprocessLauncher(server).start(_spec())

    assert written and not os.path.exists(written[0])
    server.release_port.assert_called_once_with(20007)


async def test_a_stop_while_the_child_starts_cancels_the_start_and_gives_back_what_it_took(monkeypatch, tmp_path):
    """The engine's start cancels the runtime's on a stop, whichever runtime it is (#3503)."""
    reached = asyncio.Event()

    async def held_exec(*argv, **kwargs):
        """A child that is still being created when the stop comes."""
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(spawn.asyncio, 'create_subprocess_exec', held_exec)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))
    server = _server()

    await _stop_while_starting(SubprocessLauncher(server), reached, monkeypatch)

    # The task file is gone, and so is the launch's own folder (under the envs/ the conftest puts in tmp_path)
    assert os.listdir(tmp_path) == ['envs']
    assert os.listdir(tmp_path / 'envs') == []
    server.release_port.assert_called_once_with(20007)


@pytest.mark.parametrize('at, fields', [('write_task_file', {}), ('create_subprocess_exec', {'mayHaveRun': True})])
async def test_a_start_the_server_cut_says_whether_the_child_was_made(at, fields, monkeypatch, tmp_path):
    """The child runs before the call that makes it comes back (#4532)."""
    reached = asyncio.Event()

    async def held(*args, **kwargs):
        """The step the stop comes in."""
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(spawn if at == 'write_task_file' else spawn.asyncio, at, held)
    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(SubprocessLauncher, 'task_data_path', str(tmp_path))
    assert await _fields_of_a_start_the_server_cut(SubprocessLauncher(_server()), reached, monkeypatch) == fields


async def test_a_task_file_that_cannot_be_written_is_removed(monkeypatch, tmp_path):
    """A failed write leaves no file behind: part of the resolved secrets may be in it."""

    async def full_disk(func, *args):
        """The write fails as on a full disk."""
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(spawn.asyncio, 'to_thread', full_disk)

    with pytest.raises(OSError, match='No space left'):
        await spawn.write_task_file('task-1', b'{"secret": "x"}')

    assert os.listdir(tmp_path) == []


def _refuse(path):
    """A removal the system refuses, as Windows does while another handle holds the file."""
    raise PermissionError(13, 'Permission denied', path)


@pytest.mark.parametrize('refused', [True, False], ids=['refused', 'already-gone'])
async def test_a_task_file_left_on_disk_is_named_in_the_log(monkeypatch, launches, refused):
    """It holds the run's resolved secrets: a refused removal is logged, a file already gone is not; the port goes back."""
    said = []
    monkeypatch.setattr(spawn, 'warning', said.append)
    server = _server()
    launch = await SubprocessLauncher(server).start(_spec())
    taskpath = launches[0][0][2]
    if refused:
        monkeypatch.setattr(spawn.os, 'remove', _refuse)
    else:
        os.remove(taskpath)

    await launch.cleanup()

    server.release_port.assert_called_once_with(20007)
    logged = [line for line in said if taskpath in line]
    assert len(logged) == (1 if refused else 0)
    assert all('Permission denied' in line for line in logged)


def _gone(path):
    """A removal of a file something else removed first, as a temp cleaner may while the write is pending."""
    raise FileNotFoundError(2, 'No such file or directory', path)


@pytest.mark.parametrize('remove', [_refuse, _gone], ids=['refused', 'already-gone'])
async def test_a_half_written_task_file_left_on_disk_is_named_in_the_log(monkeypatch, tmp_path, remove):
    """The write fails: a refused removal names the file in the log, one already gone does not; the write's error is raised."""
    said = []
    monkeypatch.setattr(spawn, 'warning', said.append)

    async def full_disk(func, *args):
        """The write fails as on a full disk."""
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(spawn.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(spawn.asyncio, 'to_thread', full_disk)
    monkeypatch.setattr(spawn.os, 'remove', remove)

    with pytest.raises(OSError, match='No space left'):
        await spawn.write_task_file('task-1', b'{"secret": "x"}')

    if remove is _gone:
        assert said == []
    else:
        (left,) = os.listdir(tmp_path)
        assert len(said) == 1 and left in said[0] and 'Permission denied' in said[0]


# ---------------------------------------------------------------------------
# VS Code subprocess debugging
# ---------------------------------------------------------------------------


async def test_debug_attach_runs_through_the_python_shim(monkeypatch, launches):
    """With the debugger attached, the child starts from the shim next to the engine."""
    monkeypatch.setattr(spawn, '_python_shim', lambda: '/opt/engine/python')
    launch = await SubprocessLauncher(_server()).start(_spec(debug_attach=True))
    try:
        ((argv, kwargs),) = launches
        assert argv[0] == '/opt/engine/python'
        assert kwargs['cwd'] == '/opt/engine'
    finally:
        await launch.cleanup()


def test_python_shim_is_copied_once_per_process(monkeypatch, tmp_path):
    """The engine is copied to python next to it, once per process."""
    engine = tmp_path / 'engine'
    engine.write_bytes(b'engine-binary')
    monkeypatch.setattr(spawn.sys, 'executable', str(engine))
    monkeypatch.setattr(spawn, 'copied_python_shim', False)

    shim = spawn._python_shim()
    assert shim == str(tmp_path / 'python')
    assert (tmp_path / 'python').read_bytes() == b'engine-binary'

    # Once copied, the flag stops a second copy even if the engine changes
    engine.write_bytes(b'engine-binary-v2')
    spawn._python_shim()
    assert (tmp_path / 'python').read_bytes() == b'engine-binary'


# ---------------------------------------------------------------------------
# file_checksum (moved from TaskEngine._file_checksum)
# ---------------------------------------------------------------------------


def test_file_checksum_matches_sha256_of_file_contents(tmp_path):
    """The function returns the SHA-256 hex digest of the file body."""
    p = tmp_path / 'sample.bin'
    body = b'hello world\n' * 1024  # spans multiple 8 KiB reads
    p.write_bytes(body)
    assert file_checksum(str(p)) == hashlib.sha256(body).hexdigest()


def test_file_checksum_empty_file_yields_empty_sha256(tmp_path):
    """SHA-256 of an empty file is the canonical e3b0...b855."""
    p = tmp_path / 'empty.bin'
    p.write_bytes(b'')
    assert file_checksum(str(p)) == hashlib.sha256(b'').hexdigest()


# ---------------------------------------------------------------------------
# Which runtime a run gets
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'main, setting, hosted, expected',
    [
        ('spawn', 'docker', True, 'docker'),
        ('spawn', 'k8s', True, 'k8s'),
        ('spawn', 'docker', False, 'docker'),
        ('docker', '', True, 'docker'),
        ('spawn', '', False, 'spawn'),
        ('spawn', '', True, None),
        ('spawn', 'spawn', True, None),
        ('spawn', 'podman', False, None),
    ],
)
async def test_only_a_run_with_a_published_node_leaves_the_main_runtime(monkeypatch, main, setting, hosted, expected):
    """Such a run gets a container or, but for a self-hosted engine that names no runtime, is refused."""
    from ai.modules.task import task_server

    monkeypatch.setenv('RR_CUSTOM_NODE_RUNTIME', setting)
    monkeypatch.setattr(task_server, '_is_saas_engine', lambda: hosted)
    server = task_server.TaskServer.__new__(task_server.TaskServer)
    server._config = {'runtime': main}
    server._launcher = server._custom_node_launcher = None

    def engine(nodes) -> TaskEngine:
        """An engine of this server that runs these published nodes."""
        return TaskEngine(
            server=server,
            id='t',
            project_id='p',
            source='c',
            engine_key='hash',
            address='acme.p.c',
            pipeline={},
            nodes=nodes,
        )

    assert engine({})._launcher.name == main
    assert server.custom_nodes_available() is (expected is not None)
    nodes = {'acme.echo': {'version': 1}}
    if expected is None:
        with pytest.raises(TaskError) as refused:
            engine(nodes)
        assert refused.value.code == TaskError.ENGINE_UNAVAILABLE
        assert refused.value.reason == 'custom_nodes_unavailable'
    else:
        assert engine(nodes)._launcher.name == expected
        assert engine(nodes)._launcher is engine(nodes)._launcher


@pytest.mark.skipif(os.name == 'nt', reason='POSIX process groups')
async def test_start_wires_process_group_and_cleanup_reaps_once(launches, monkeypatch):
    """SubprocessLauncher.start enables process_group; cleanup signals the group once after exit."""
    import signal

    killpg = MagicMock()
    monkeypatch.setattr(spawn.os, 'killpg', killpg)
    launch = await SubprocessLauncher(_server()).start(_spec())
    assert launch._process_group is True

    # While alive, cleanup does not signal the process group
    await launch.cleanup()
    killpg.assert_not_called()

    # Once exited, cleanup signals the group once and disarms further calls
    launch.process.returncode = 0
    await launch.cleanup()
    await launch.cleanup()
    killpg.assert_called_once_with(launch.process.pid, signal.SIGKILL)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX process groups')
@pytest.mark.parametrize('mode', ['graceful', 'forced-kill', 'crash'])
async def test_descendant_holding_stdout_ends_with_launch(mode):
    """R08-C05-04-b1: a descendant that inherits stdout dies and releases stdout EOF on stop, kill, or crash."""
    import signal

    from ai.modules.task.launcher.subprocess import SubprocessLaunch

    # Descendant intentionally inherits stdout (no redirection) so stdout EOF proves it died too.
    proc = await asyncio.create_subprocess_exec(
        '/bin/sh',
        '-c',
        '/bin/sleep 60 & echo $!; exec /bin/sleep 60',
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    launch = SubprocessLaunch(proc, 0, None, _server(), process_group=True)
    helper_pid = None
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=10)
        helper_pid = int(line.decode().strip())
        os.kill(helper_pid, 0)  # alive

        if mode == 'forced-kill':
            launch.kill()
            await asyncio.wait_for(launch.wait(), timeout=5)
        elif mode == 'graceful':
            launch.terminate()
            await asyncio.wait_for(launch.wait(), timeout=5)
        else:
            # Unexpected leader crash without wait() or cleanup() being called first
            os.kill(proc.pid, signal.SIGKILL)

        # stdout must hit EOF (proving the descendant holding it open was reaped)
        assert await asyncio.wait_for(proc.stdout.read(), timeout=5) == b''
        import psutil

        # The kernel closes a killed process's files (the EOF above) before it turns zombie,
        # so the descendant may still read as running for a moment: wait, bounded, for it to end.
        deadline = time.monotonic() + 5
        while True:
            try:
                status = psutil.Process(helper_pid).status()
            except psutil.NoSuchProcess:
                break
            if status in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
                break
            assert time.monotonic() < deadline, f'descendant {helper_pid} still {status} after the launch ended'
            await asyncio.sleep(0.02)
    finally:
        if proc.returncode is None:
            launch.kill()
            await proc.wait()
        await launch.cleanup()
        if helper_pid is not None:
            try:
                os.kill(helper_pid, 9)
            except ProcessLookupError:
                pass
