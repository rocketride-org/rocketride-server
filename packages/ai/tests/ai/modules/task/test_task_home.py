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

"""A launch's own home on a hosted or shared-host engine (R455).

The operator's HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA, LOCALAPPDATA
and XDG_* values never reach such a task, by default or by any opt-in; the
engine makes a fresh, empty home folder for the launch, points the home names
at it, and removes it when the launch ends, however it ends. A self-hosted
engine's task keeps the operator's home.

The environment is built by the real ``TaskEngine._build_subprocess_env`` on an
engine whose ``__init__`` is bypassed (``test_task_engine._task``); the start
that makes and ends a launch is the egress tests' harness
(``test_egress_wiring._launchable``), whose runtime is a stand-in.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import ai.modules.task.task_engine as engine
import ai.modules.task.task_home as task_home
from ai.modules.task.task_engine import TaskEngine, filter_subprocess_env
from ai.modules.task.task_home import make_task_home, remove_task_home, task_home_env

from . import test_task_engine as engine_tests
from .test_egress_wiring import _LaunchStop, _launchable, _server

#: The operator's home, as the engine process was started with it: distinctive values no other variable holds
_OPERATOR_HOME = {
    'HOME': '/home/operator-r455',
    'USERPROFILE': r'C:\Users\operator-r455',
    'HOMEDRIVE': 'Q:',
    'HOMEPATH': r'\Users\operator-r455',
    'APPDATA': r'C:\Users\operator-r455\AppData\Roaming',
    'LOCALAPPDATA': r'C:\Users\operator-r455\AppData\Local',
    'XDG_CONFIG_HOME': '/home/operator-r455/.config',
    'XDG_DATA_HOME': '/home/operator-r455/.local/share',
    'XDG_CACHE_HOME': '/home/operator-r455/.cache',
    'XDG_STATE_HOME': '/home/operator-r455/.local/state',
    'XDG_RUNTIME_DIR': '/run/user/operator-r455',
    'XDG_SESSION_TYPE': 'operator-r455-session',
}

#: The XDG names a launch's own home sets, and no other
_LAUNCH_XDG = {'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'}

#: (hosted, on the engine's host): each way an engine takes the hosted rules
_HOSTED_OR_SHARED_HOST = [(True, True), (True, False), (False, True)]


@pytest.fixture(autouse=True)
def homes_root(monkeypatch, tmp_path):
    """
    Launch homes are made under the test's own folder, never the system temp folder.

    Returns:
        The folder they are made under.
    """
    root = tmp_path / 'launch-homes'
    root.mkdir()
    monkeypatch.setattr(task_home, 'task_home_root', lambda: str(root))
    return root


@pytest.fixture
def operator_home(monkeypatch):
    """The engine process's environment holds the operator's home, and no opt-in."""
    for name, value in _OPERATOR_HOME.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    return _OPERATOR_HOME


def _engine(monkeypatch, *, saas: bool, shared_host: bool):
    """
    An engine whose environment build takes the hosted rules or not.

    Args:
        monkeypatch: The test's monkeypatch.
        saas: The engine is hosted.
        shared_host: Its task shares the engine's host.

    Returns:
        The engine, ``__init__`` bypassed, with what an end consults.
    """
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: saas)
    t = engine_tests._task()
    t._shares_host = lambda: shared_host
    t._terminated_called = False
    t._teardown_done = asyncio.Event()
    t._teardown = AsyncMock()
    return t


def _files_under(home: str):
    """Every file (not folder) under ``home``, as paths relative to it."""
    return [os.path.relpath(os.path.join(folder, name), home) for folder, _, names in os.walk(home) for name in names]


# ---------------------------------------------------------------------------
# The environment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(('saas', 'shared_host'), _HOSTED_OR_SHARED_HOST)
async def test_a_hosted_or_shared_host_launch_gets_its_own_home_and_none_of_the_operators(
    monkeypatch, operator_home, homes_root, saas, shared_host
):
    """The home names all point into a fresh, empty folder of the launch's, and no operator's value is left."""
    t = _engine(monkeypatch, saas=saas, shared_host=shared_host)

    env = await TaskEngine._build_subprocess_env(t)

    # Step 1: the launch's home, under the server's root, recorded for the end to remove
    home = t._task_home
    assert home and os.path.isdir(home)
    assert os.path.dirname(home) == str(homes_root)
    assert os.path.basename(home).startswith(f'task-home-{t.id}-')
    assert env['HOME'] == env['USERPROFILE'] == home

    # Step 2: the XDG base folders, and on Windows the application-data ones, inside it; nothing else of XDG
    assert {name for name in env if name.upper().startswith('XDG_')} == _LAUNCH_XDG
    assert env['XDG_CONFIG_HOME'] == os.path.join(home, '.config')
    assert env['XDG_DATA_HOME'] == os.path.join(home, '.local', 'share')
    assert env['XDG_CACHE_HOME'] == os.path.join(home, '.cache')
    assert env['XDG_STATE_HOME'] == os.path.join(home, '.local', 'state')
    for name in _LAUNCH_XDG:
        assert os.path.isdir(env[name])
    if os.name == 'nt':
        assert env['APPDATA'] == os.path.join(home, 'AppData', 'Roaming') and os.path.isdir(env['APPDATA'])
        assert env['LOCALAPPDATA'] == os.path.join(home, 'AppData', 'Local') and os.path.isdir(env['LOCALAPPDATA'])
        assert env['HOMEDRIVE'] + env['HOMEPATH'] == home
    else:
        assert not {'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE', 'HOMEPATH'} & {name.upper() for name in env}

    # Step 3: fresh and empty, and none of the operator's values anywhere in the environment
    assert _files_under(home) == []
    assert not [value for value in env.values() if 'operator-r455' in value]


@pytest.mark.asyncio
async def test_a_self_hosted_launch_keeps_the_operators_home(monkeypatch, operator_home, homes_root):
    """Neither hosted nor on the engine's host: the operator's values pass as before, and no folder is made."""
    t = _engine(monkeypatch, saas=False, shared_host=False)

    env = await TaskEngine._build_subprocess_env(t)

    assert {name: env[name] for name in operator_home} == operator_home
    assert t._task_home is None
    assert os.listdir(homes_root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'opt_in',
    [
        'HOME',
        'HOME,USERPROFILE,HOMEDRIVE,HOMEPATH,APPDATA,LOCALAPPDATA',
        'home userprofile',
        'XDG_*',
        'XDG_RUNTIME_DIR,XDG_CONFIG_HOME',
    ],
)
@pytest.mark.parametrize(('saas', 'shared_host'), _HOSTED_OR_SHARED_HOST)
async def test_an_opt_in_naming_the_home_does_not_bring_the_operators_back(
    monkeypatch, operator_home, opt_in, saas, shared_host
):
    """RR_SUBPROCESS_ENV naming a home name, by name or by prefix, still gets the launch's own home there."""
    monkeypatch.setenv('RR_SUBPROCESS_ENV', opt_in)
    t = _engine(monkeypatch, saas=saas, shared_host=shared_host)

    env = await TaskEngine._build_subprocess_env(t)

    assert env['HOME'] == env['USERPROFILE'] == t._task_home
    assert 'XDG_RUNTIME_DIR' not in {name.upper() for name in env}
    assert not [value for value in env.values() if 'operator-r455' in value]


@pytest.mark.parametrize('opt_in', ['', 'HOME,XDG_RUNTIME_DIR', 'XDG_*'])
def test_the_filter_passes_no_home_name_on_a_hosted_engine_in_any_spelling(opt_in):
    """The filter itself holds them back on a hosted or shared-host engine, matched case-insensitively; a
    self-hosted one passes them as before.
    """
    environ = {
        'PATH': '/usr/bin',
        'Home': '/home/operator',
        'userprofile': r'C:\Users\operator',
        'AppData': r'C:\Users\operator\AppData\Roaming',
        'xdg_config_home': '/home/operator/.config',
        'XDG_RUNTIME_DIR': '/run/user/1000',
        'RR_SUBPROCESS_ENV': opt_in,
    }

    assert filter_subprocess_env(environ, hosted_or_shared_host=True) == {'PATH': '/usr/bin'}
    assert filter_subprocess_env(environ, hosted_or_shared_host=False) == {
        name: value for name, value in environ.items() if name != 'RR_SUBPROCESS_ENV'
    }


# ---------------------------------------------------------------------------
# The folder's life: one per launch, gone at the launch's end
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_launches_get_different_homes(monkeypatch, operator_home, homes_root):
    """Two engines, and one engine launched again after its end, each get a folder of their own."""
    first = _engine(monkeypatch, saas=True, shared_host=True)
    second = _engine(monkeypatch, saas=True, shared_host=True)

    first_env = await TaskEngine._build_subprocess_env(first)
    second_env = await TaskEngine._build_subprocess_env(second)
    assert first_env['HOME'] != second_env['HOME']
    assert os.path.isdir(first_env['HOME']) and os.path.isdir(second_env['HOME'])

    # The first engine ends and launches again: a new folder, the old one gone
    await TaskEngine._terminated(first)
    first._terminated_called = False
    first._teardown_done = asyncio.Event()
    again = await TaskEngine._build_subprocess_env(first)
    assert again['HOME'] not in (first_env['HOME'], second_env['HOME'])
    assert not os.path.exists(first_env['HOME'])
    assert sorted(os.listdir(homes_root)) == sorted(os.path.basename(env['HOME']) for env in (second_env, again))


@pytest.mark.asyncio
async def test_a_second_build_replaces_the_home_it_still_holds(monkeypatch, operator_home, homes_root):
    """An engine never holds two homes: one still recorded is removed before the next is made."""
    t = _engine(monkeypatch, saas=True, shared_host=False)

    first = (await TaskEngine._build_subprocess_env(t))['HOME']
    second = (await TaskEngine._build_subprocess_env(t))['HOME']

    assert first != second
    assert not os.path.exists(first)
    assert os.listdir(homes_root) == [os.path.basename(second)]


@pytest.mark.asyncio
@pytest.mark.parametrize('end', ['exit', 'crash', 'teardown raised'])
async def test_the_launch_home_is_removed_however_the_run_ends(monkeypatch, operator_home, homes_root, end):
    """
    The end every run comes through (``_terminated``) removes the folder: a clean exit and a crash both close
    the engine's output (the stdio reader's ``on_disconnected``), and a teardown step that raised still removes it.
    """
    t = _engine(monkeypatch, saas=True, shared_host=True)
    env = await TaskEngine._build_subprocess_env(t)
    home = env['HOME']
    # The task wrote into its home while it ran
    with open(os.path.join(home, '.cache', 'weights.bin'), 'wb') as handle:
        handle.write(b'x' * 1024)

    if end == 'teardown raised':
        t._teardown = AsyncMock(side_effect=RuntimeError('a teardown step failed'))
        with pytest.raises(RuntimeError, match='teardown step'):
            await TaskEngine._terminated(t)
    else:
        reader = SimpleNamespace(_parent_task=t, connecting=False)
        crashed = end == 'crash'
        await TaskEngine.TaskDbgStdio.on_disconnected(reader, 'SIGSEGV' if crashed else None, crashed)

    assert not os.path.exists(home)
    assert t._task_home is None
    assert t._teardown_done.is_set()
    assert os.listdir(homes_root) == []

    # A second end removes nothing more and raises nothing
    await TaskEngine._remove_task_home(t)


@pytest.mark.asyncio
async def test_the_home_exists_at_launch_and_is_gone_after_the_start_ends(monkeypatch, operator_home, homes_root):
    """Through start_task: the runtime is handed an environment whose home is there, empty; the start then fails
    (the stand-in runtime raises), and the end that follows removes the folder.
    """
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    t, launches = _launchable(_server())
    # The real environment build, on a task that shares the engine's host
    del t._build_subprocess_env
    t._shares_host = lambda: True
    seen = {}

    async def start(spec):
        launches.append(spec)
        home = spec.env['HOME']
        seen['home'] = home
        seen['there'] = os.path.isdir(home)
        seen['files'] = _files_under(home)
        raise _LaunchStop()

    t._launcher.start = start

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    assert len(launches) == 1
    assert seen['there'] is True and seen['files'] == []
    assert seen['home'] == launches[0].env['USERPROFILE']
    assert not os.path.exists(seen['home'])
    assert t._task_home is None
    assert os.listdir(homes_root) == []


@pytest.mark.asyncio
async def test_a_refused_environment_makes_no_home(monkeypatch, operator_home, homes_root):
    """An opt-in the hosted engine refuses fails the build before any folder is made."""
    monkeypatch.setenv('RR_SUBPROCESS_ENV', '*')
    t = _engine(monkeypatch, saas=True, shared_host=True)

    with pytest.raises(ValueError, match="RR_SUBPROCESS_ENV names '\\*'"):
        await TaskEngine._build_subprocess_env(t)

    assert t._task_home is None
    assert os.listdir(homes_root) == []


# ---------------------------------------------------------------------------
# task_home: the folder's layout and its removal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('windows', [False, True])
def test_a_home_is_laid_out_for_its_platform(homes_root, windows):
    """XDG folders on every platform; the Windows application-data folders and drive split only for Windows."""
    home = make_task_home('task-x', windows=windows)
    env = task_home_env(home, windows=windows)

    assert env['HOME'] == env['USERPROFILE'] == home
    for name in _LAUNCH_XDG:
        assert os.path.isdir(env[name]) and os.path.commonpath([home, env[name]]) == home
    if windows:
        assert os.path.isdir(env['APPDATA']) and os.path.isdir(env['LOCALAPPDATA'])
        assert env['HOMEDRIVE'] + env['HOMEPATH'] == home
    else:
        assert not {'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE', 'HOMEPATH'} & set(env)
        assert not os.path.exists(os.path.join(home, 'AppData'))
    assert _files_under(home) == []


def test_a_home_that_cannot_be_laid_out_is_not_left_behind(monkeypatch, homes_root):
    """A folder inside it that cannot be made fails the make, and the half-made home is removed."""

    def refuse(*args, **kwargs):
        raise PermissionError('no room')

    monkeypatch.setattr(task_home.os, 'makedirs', refuse)

    with pytest.raises(PermissionError):
        make_task_home('task-x')
    assert os.listdir(homes_root) == []


def test_removal_takes_read_only_files_and_a_missing_home(homes_root):
    """A read-only file (which Windows refuses to delete as is) goes with its folder; a home already gone counts."""
    home = make_task_home('task-x')
    locked = os.path.join(home, '.config', 'locked')
    with open(locked, 'w') as handle:
        handle.write('x')
    os.chmod(locked, stat.S_IREAD)

    assert remove_task_home(home) is True
    assert not os.path.exists(home)
    assert remove_task_home(home) is True


def test_a_home_replaced_by_a_link_is_removed_as_the_link(tmp_path, homes_root):
    """A task that swapped its home for a link to another folder: the link goes, the folder it names stays whole."""
    target = tmp_path / 'elsewhere'
    target.mkdir()
    (target / 'keep.txt').write_text('keep')
    home = make_task_home('task-x')
    shutil.rmtree(home)
    try:
        os.symlink(str(target), home, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('this platform or account cannot make a symbolic link')

    assert remove_task_home(home) is True
    assert not os.path.lexists(home)
    assert (target / 'keep.txt').read_text() == 'keep'


def test_a_failed_removal_is_logged_and_never_raises(monkeypatch, homes_root):
    """The removal never raises: a failure is logged, naming the folder, and the folder is left."""
    home = make_task_home('task-x')
    logged = []

    def refuse(*args, **kwargs):
        raise PermissionError('in use')

    monkeypatch.setattr(task_home.shutil, 'rmtree', refuse)
    monkeypatch.setattr(task_home, 'warning', logged.append)

    assert remove_task_home(home) is False
    assert os.path.isdir(home)
    assert len(logged) == 1 and home in logged[0] and 'PermissionError' in logged[0]
