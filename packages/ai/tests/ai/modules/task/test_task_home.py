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

"""A launch's own home on a hosted or shared-host engine.

The operator's HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA, LOCALAPPDATA
and XDG_* values never reach such a task, by default or by any opt-in; the
engine makes a fresh, empty home folder for the launch, points the home names
at it, and removes it when the launch ends, however it ends; a container or
pod launch makes none and keeps its image's home. A self-hosted
engine's task keeps the operator's home. The model caches (EasyOCR, DocTR,
nltk, Hugging Face, torch) and uv's and pip's wheel caches keep the folders a
task found before: the
operator's own variable as given, else its library's default under the
operator's home.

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
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import ai.modules.task.task_engine as engine
import ai.modules.task.task_home as task_home
from ai.modules.task.task_engine import TaskEngine, filter_subprocess_env
from ai.modules.task.task_home import (
    CONST_MODEL_CACHE_NAMES,
    make_task_home,
    model_cache_env,
    remove_task_home,
    task_home_env,
)

from . import test_task_engine as engine_tests
from .test_egress_wiring import _LaunchStop, _launchable, _server

#: The operator's home folder's name: a distinctive string no other variable holds
_OPERATOR = 'operator-home-x7'

#: The XDG names a launch's own home sets, and no other
_LAUNCH_XDG = {'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'}

#: (hosted, on the engine's host): each way the condition ``_is_saas_engine() or self._shares_host()`` holds. Today
#: ``_shares_host()`` answers ``_is_saas_engine()``, so only a hosted server meets it; the stub that splits them
#: checks the condition as written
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
def operator_home(monkeypatch, tmp_path):
    """
    The engine process's environment holds the operator's home (under the test's folder), no model-cache
    variable and no opt-in.

    Returns:
        The operator's home variables, as set.
    """
    home = os.path.join(str(tmp_path), _OPERATOR)
    values = {
        'HOME': home,
        'USERPROFILE': home,
        'HOMEDRIVE': 'Q:',
        'HOMEPATH': os.path.splitdrive(home)[1],
        'APPDATA': os.path.join(home, 'AppData', 'Roaming'),
        'LOCALAPPDATA': os.path.join(home, 'AppData', 'Local'),
        'XDG_CONFIG_HOME': os.path.join(home, '.config'),
        'XDG_DATA_HOME': os.path.join(home, '.local', 'share'),
        'XDG_CACHE_HOME': os.path.join(home, 'xdg-cache'),
        'XDG_STATE_HOME': os.path.join(home, '.local', 'state'),
        'XDG_RUNTIME_DIR': f'/run/user/{_OPERATOR}',
        'XDG_SESSION_TYPE': f'{_OPERATOR}-session',
        # The engine's temporary folder, which other launches and the server itself write to
        'TMPDIR': os.path.join(str(tmp_path), f'{_OPERATOR}-temp'),
        'TMP': os.path.join(str(tmp_path), f'{_OPERATOR}-temp'),
        'TEMP': os.path.join(str(tmp_path), f'{_OPERATOR}-temp'),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    for name in CONST_MODEL_CACHE_NAMES + ('MODULE_PATH', 'RR_SUBPROCESS_ENV'):
        monkeypatch.delenv(name, raising=False)
    return values


def _operator_values_in(env):
    """The names in ``env`` whose value names the operator's home, but for the model caches."""
    return [name for name, value in env.items() if _OPERATOR in value and name not in CONST_MODEL_CACHE_NAMES]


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
    # The temporary folder every platform's tools read (Python's tempfile reads all three), inside it too
    for name in ('TMPDIR', 'TMP', 'TEMP'):
        assert env[name] == os.path.join(home, 'tmp') and os.path.isdir(env[name])
    if os.name == 'nt':
        assert env['APPDATA'] == os.path.join(home, 'AppData', 'Roaming') and os.path.isdir(env['APPDATA'])
        assert env['LOCALAPPDATA'] == os.path.join(home, 'AppData', 'Local') and os.path.isdir(env['LOCALAPPDATA'])
        assert env['HOMEDRIVE'] + env['HOMEPATH'] == home
    else:
        assert not {'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE', 'HOMEPATH'} & {name.upper() for name in env}

    # Step 3: fresh and empty, and none of the operator's values anywhere in the environment but the model caches,
    # which are all set (their own cases are below)
    assert _files_under(home) == []
    assert _operator_values_in(env) == []
    assert set(CONST_MODEL_CACHE_NAMES) <= set(env)


@pytest.mark.asyncio
async def test_a_self_hosted_launch_keeps_the_operators_home(monkeypatch, operator_home, homes_root):
    """Neither hosted nor on the engine's host: the operator's values pass as before, no folder is made, and no
    model-cache variable the operator left unset is set (the libraries find their defaults in that same home).
    """
    t = _engine(monkeypatch, saas=False, shared_host=False)

    env = await TaskEngine._build_subprocess_env(t)

    assert {name: env[name] for name in operator_home} == operator_home
    assert t._task_home is None
    assert os.listdir(homes_root) == []
    assert not set(CONST_MODEL_CACHE_NAMES) & set(env)
    assert not os.path.exists(os.path.join(operator_home['HOME'], 'nltk_data'))


@pytest.mark.asyncio
@pytest.mark.parametrize(('saas', 'shared_host'), _HOSTED_OR_SHARED_HOST)
async def test_a_container_or_pod_launch_makes_no_home_and_still_gets_none_of_the_operators(
    monkeypatch, operator_home, homes_root, saas, shared_host
):
    """An isolated runtime (docker, k8s) keeps its image's own home: no folder is made, no home name and no
    model-cache default is set, the operator's values are still held back, and the end has nothing to remove.
    """
    t = _engine(monkeypatch, saas=saas, shared_host=shared_host)
    t._launcher = SimpleNamespace(isolated=True)

    env = await TaskEngine._build_subprocess_env(t)

    assert t._task_home is None
    assert os.listdir(homes_root) == []
    homes = {'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA'}
    assert [name for name in env if name.upper() in homes or name.upper().startswith('XDG_')] == []
    assert not set(CONST_MODEL_CACHE_NAMES) & set(env)
    assert not os.path.exists(os.path.join(operator_home['HOME'], 'nltk_data'))
    assert _operator_values_in(env) == []

    await TaskEngine._terminated(t)
    assert t._teardown_done.is_set()
    assert t._task_home is None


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
    assert _operator_values_in(env) == []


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
# The model caches: the folders a task found before its launch had a home of its own
# ---------------------------------------------------------------------------


#: Each library's default, pinned as a literal path per platform: (platform, the server's environment, expected).
#: The sources: easyocr/config.py (~/.EasyOCR); doctr/utils/data.py (~/.cache/doctr, not XDG); nltk.data.path and
#: its downloader (~/nltk_data; on Windows %APPDATA%\nltk_data unless ~\nltk_data exists); huggingface_hub and
#: torch.hub ($XDG_CACHE_HOME or ~/.cache, on every platform); uv ($XDG_CACHE_HOME/uv or ~/.cache/uv, on macOS
#: too; %LOCALAPPDATA%\uv\cache on Windows); pip via platformdirs ($XDG_CACHE_HOME/pip or ~/.cache/pip on Linux,
#: ~/Library/Caches/pip on macOS, %LOCALAPPDATA%\pip\Cache on Windows)
_LITERAL_DEFAULTS = [
    pytest.param(
        'linux',
        {'HOME': '/home/op'},
        {
            'EASYOCR_MODULE_PATH': '/home/op/.EasyOCR',
            'DOCTR_CACHE_DIR': '/home/op/.cache/doctr',
            'NLTK_DATA': '/home/op/nltk_data',
            'HF_HOME': '/home/op/.cache/huggingface',
            'TORCH_HOME': '/home/op/.cache/torch',
            'UV_CACHE_DIR': '/home/op/.cache/uv',
            'PIP_CACHE_DIR': '/home/op/.cache/pip',
        },
        id='linux',
    ),
    pytest.param(
        'linux',
        {'HOME': '/home/op', 'XDG_CACHE_HOME': '/var/cache/op'},
        {
            'EASYOCR_MODULE_PATH': '/home/op/.EasyOCR',
            'DOCTR_CACHE_DIR': '/home/op/.cache/doctr',
            'NLTK_DATA': '/home/op/nltk_data',
            'HF_HOME': '/var/cache/op/huggingface',
            'TORCH_HOME': '/var/cache/op/torch',
            'UV_CACHE_DIR': '/var/cache/op/uv',
            'PIP_CACHE_DIR': '/var/cache/op/pip',
        },
        id='linux-xdg',
    ),
    pytest.param(
        'macos',
        {'HOME': '/Users/op'},
        {
            'EASYOCR_MODULE_PATH': '/Users/op/.EasyOCR',
            'DOCTR_CACHE_DIR': '/Users/op/.cache/doctr',
            'NLTK_DATA': '/Users/op/nltk_data',
            'HF_HOME': '/Users/op/.cache/huggingface',
            'TORCH_HOME': '/Users/op/.cache/torch',
            'UV_CACHE_DIR': '/Users/op/.cache/uv',
            'PIP_CACHE_DIR': '/Users/op/Library/Caches/pip',
        },
        id='macos',
    ),
    pytest.param(
        'windows',
        {
            'USERPROFILE': r'C:\Users\op-absent',
            'APPDATA': r'C:\Users\op-absent\AppData\Roaming',
            'LOCALAPPDATA': r'D:\Local',
            'HOME': '/elsewhere',
        },
        {
            'EASYOCR_MODULE_PATH': r'C:\Users\op-absent\.EasyOCR',
            'DOCTR_CACHE_DIR': r'C:\Users\op-absent\.cache\doctr',
            'NLTK_DATA': r'C:\Users\op-absent\AppData\Roaming\nltk_data',
            'HF_HOME': r'C:\Users\op-absent\.cache\huggingface',
            'TORCH_HOME': r'C:\Users\op-absent\.cache\torch',
            'UV_CACHE_DIR': r'D:\Local\uv\cache',
            'PIP_CACHE_DIR': r'D:\Local\pip\Cache',
        },
        id='windows',
    ),
    pytest.param(
        'windows',
        {'USERPROFILE': r'C:\Users\op-absent', 'XDG_CACHE_HOME': r'X:\xdg'},
        {
            'EASYOCR_MODULE_PATH': r'C:\Users\op-absent\.EasyOCR',
            'DOCTR_CACHE_DIR': r'C:\Users\op-absent\.cache\doctr',
            'NLTK_DATA': r'C:\Users\op-absent\nltk_data',
            'HF_HOME': r'X:\xdg\huggingface',
            'TORCH_HOME': r'X:\xdg\torch',
            'UV_CACHE_DIR': r'C:\Users\op-absent\AppData\Local\uv\cache',
            'PIP_CACHE_DIR': r'C:\Users\op-absent\AppData\Local\pip\Cache',
        },
        id='windows-xdg-no-appdata',
    ),
]


@pytest.mark.parametrize(('platform', 'environ', 'expected'), _LITERAL_DEFAULTS)
def test_each_default_is_the_folder_its_library_uses(platform, environ, expected):
    """Each library's default under the operator's home, as a literal path per platform (no folder is made)."""
    defaults = task_home.model_cache_defaults(environ, windows=platform == 'windows', macos=platform == 'macos')

    assert defaults == expected


@pytest.mark.skipif(os.name != 'nt', reason='nltk prefers an existing ~\\nltk_data on Windows')
def test_on_windows_nltk_keeps_an_existing_home_nltk_data(tmp_path):
    """On Windows nltk searches ~\\nltk_data before %APPDATA%\\nltk_data and downloads to the first that exists."""
    home = tmp_path / 'op'
    (home / 'nltk_data').mkdir(parents=True)
    environ = {'USERPROFILE': str(home), 'APPDATA': str(home / 'AppData' / 'Roaming')}

    assert task_home.model_cache_defaults(environ, windows=True)['NLTK_DATA'] == str(home / 'nltk_data')


def test_a_set_value_passes_as_given_but_a_tilde_its_tool_expands_names_the_operators_home():
    """
    Relative, absolute and literal-tilde values pass as given (not returned); empty counts as unset; a leading ~ for
    huggingface_hub, torch.hub or pip, which expand it themselves, is expanded against the operator's home.
    """
    environ = {
        'HOME': '/home/op',
        'HF_HOME': '~/hf',
        'TORCH_HOME': '~',
        'PIP_CACHE_DIR': '~/caches/pip',
        'UV_CACHE_DIR': '~/uv',
        'NLTK_DATA': '~/nltk',
        'EASYOCR_MODULE_PATH': 'models/easyocr',
        'DOCTR_CACHE_DIR': '/srv/doctr',
    }

    assert model_cache_env(environ, windows=False, macos=False) == {
        'HF_HOME': '/home/op/hf',
        'TORCH_HOME': '/home/op',
        'PIP_CACHE_DIR': '/home/op/caches/pip',
    }
    assert model_cache_env({'USERPROFILE': r'C:\Users\op', 'HF_HOME': r'~\hf', 'NLTK_DATA': 'x'}, windows=True)[
        'HF_HOME'
    ] == (r'C:\Users\op\hf')


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['models/hf', '', '~/hf'])
async def test_a_relative_empty_or_tilde_value_reaches_the_task_as_decided(monkeypatch, operator_home, value):
    """Through the build: relative passes as given, empty gets the default, ~ is the operator's home, never the launch's."""
    monkeypatch.setenv('HF_HOME', value)
    t = _engine(monkeypatch, saas=True, shared_host=True)

    env = await TaskEngine._build_subprocess_env(t)

    expected = {
        'models/hf': 'models/hf',
        '': task_home.model_cache_defaults()['HF_HOME'],
        '~/hf': os.path.join(operator_home['USERPROFILE' if os.name == 'nt' else 'HOME'], 'hf'),
    }[value]
    assert env['HF_HOME'] == expected
    assert env['HOME'] == t._task_home


#: One case per library: its model-cache variable
_LIBRARIES = [
    pytest.param('EASYOCR_MODULE_PATH', id='easyocr'),
    pytest.param('DOCTR_CACHE_DIR', id='doctr'),
    pytest.param('NLTK_DATA', id='nltk'),
    pytest.param('HF_HOME', id='huggingface'),
    pytest.param('TORCH_HOME', id='torch'),
    pytest.param('UV_CACHE_DIR', id='uv'),
    pytest.param('PIP_CACHE_DIR', id='pip'),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('xdg', [True, False])
@pytest.mark.parametrize('name', _LIBRARIES)
@pytest.mark.parametrize(('saas', 'shared_host'), _HOSTED_OR_SHARED_HOST)
async def test_an_unset_model_cache_names_the_operators_default_folder(
    monkeypatch, operator_home, name, xdg, saas, shared_host
):
    """The operator sets none: the task sees its library's default (pinned per platform in
    test_each_default_is_the_folder_its_library_uses) under the OPERATOR's home, the folder it read and filled
    before, while HOME in the same environment is the launch's fresh one.
    """
    if not xdg:
        monkeypatch.delenv('XDG_CACHE_HOME')
    t = _engine(monkeypatch, saas=saas, shared_host=shared_host)

    env = await TaskEngine._build_subprocess_env(t)

    operator = operator_home['USERPROFILE' if os.name == 'nt' else 'HOME']
    assert env[name] == task_home.model_cache_defaults()[name]
    assert os.path.commonpath([operator, env[name]]) == operator
    assert os.path.commonpath([t._task_home, env[name]]) != t._task_home
    assert env['HOME'] == env['USERPROFILE'] == t._task_home
    # nltk skips a search folder that does not exist, so the launch makes its default; the others make their own
    assert os.path.isdir(env[name]) is (name == 'NLTK_DATA')


@pytest.mark.asyncio
@pytest.mark.parametrize('name', _LIBRARIES)
@pytest.mark.parametrize(('saas', 'shared_host'), _HOSTED_OR_SHARED_HOST)
async def test_a_model_cache_the_operator_sets_passes_as_given(
    monkeypatch, operator_home, tmp_path, name, saas, shared_host
):
    """The operator sets one: the task sees that value unchanged (no opt-in needed), nothing is made for it, and
    HOME in the same environment is still the launch's fresh one.
    """
    shared = os.path.join(str(tmp_path), 'shared-models', name.lower())
    monkeypatch.setenv(name, shared)
    t = _engine(monkeypatch, saas=saas, shared_host=shared_host)

    env = await TaskEngine._build_subprocess_env(t)

    assert env[name] == shared
    assert not os.path.exists(shared)
    assert env['HOME'] == env['USERPROFILE'] == t._task_home


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'opt_in',
    [
        'HOME,EASYOCR_MODULE_PATH,DOCTR_CACHE_DIR,NLTK_DATA,HF_HOME,TORCH_HOME,UV_CACHE_DIR,PIP_CACHE_DIR',
        'EASYOCR_*,DOCTR_*,NLTK_*,TORCH_*,HOME',
        'USERPROFILE,XDG_CACHE_HOME,HF_HOME',
    ],
)
async def test_an_opt_in_cannot_bring_the_operators_home_back_through_the_model_caches(
    monkeypatch, operator_home, opt_in
):
    """Opting in the model caches, beside a home name, changes nothing: the caches are as without the opt-in, HOME,
    USERPROFILE and XDG_CACHE_HOME stay the launch's, and EasyOCR's generic MODULE_PATH is not passed by default.
    """
    monkeypatch.setenv('MODULE_PATH', os.path.join(operator_home['HOME'], 'easyocr-generic'))
    t = _engine(monkeypatch, saas=True, shared_host=True)
    without = await TaskEngine._build_subprocess_env(t)
    monkeypatch.setenv('RR_SUBPROCESS_ENV', opt_in)

    env = await TaskEngine._build_subprocess_env(t)

    assert {name: env[name] for name in CONST_MODEL_CACHE_NAMES} == {
        name: without[name] for name in CONST_MODEL_CACHE_NAMES
    }
    assert env['HOME'] == env['USERPROFILE'] == t._task_home
    assert env['XDG_CACHE_HOME'] == os.path.join(t._task_home, '.cache')
    assert _operator_values_in(env) == []
    assert 'MODULE_PATH' not in without and 'MODULE_PATH' not in env


@pytest.mark.asyncio
@pytest.mark.parametrize(('saas', 'shared_host'), _HOSTED_OR_SHARED_HOST)
async def test_an_opted_in_module_path_is_the_folder_easyocr_reads(
    monkeypatch, operator_home, tmp_path, saas, shared_host
):
    """EasyOCR reads EASYOCR_MODULE_PATH before MODULE_PATH: an opted-in MODULE_PATH with EASYOCR_MODULE_PATH unset
    gives EASYOCR_MODULE_PATH its value, so the default never hides the folder the operator chose.
    """
    chosen = os.path.join(str(tmp_path), 'models', 'easyocr')
    monkeypatch.setenv('MODULE_PATH', chosen)
    monkeypatch.delenv('EASYOCR_MODULE_PATH', raising=False)
    monkeypatch.setenv('RR_SUBPROCESS_ENV', 'MODULE_PATH')
    t = _engine(monkeypatch, saas=saas, shared_host=shared_host)

    env = await TaskEngine._build_subprocess_env(t)

    assert env['MODULE_PATH'] == env['EASYOCR_MODULE_PATH'] == chosen


def test_module_path_stands_in_only_for_an_unset_easyocr_module_path():
    """Passed MODULE_PATH: taken for an unset or empty EASYOCR_MODULE_PATH, by any spelling; a set one passes as given
    (not returned); an empty or unpassed MODULE_PATH leaves the default.
    """
    environ = {'HOME': '/home/op', 'NLTK_DATA': 'set'}  # set, so no nltk folder is made
    default = '/home/op/.EasyOCR'

    def easyocr(environ, passed):
        return model_cache_env(environ, passed=passed, windows=False, macos=False).get('EASYOCR_MODULE_PATH')

    assert easyocr(environ, {'MODULE_PATH': '/srv/easyocr'}) == '/srv/easyocr'
    assert easyocr(environ, {'module_path': 'models/easyocr'}) == 'models/easyocr'
    assert easyocr({**environ, 'EASYOCR_MODULE_PATH': ''}, {'MODULE_PATH': '/srv/easyocr'}) == '/srv/easyocr'
    assert easyocr({**environ, 'EASYOCR_MODULE_PATH': '/srv/own'}, {'MODULE_PATH': '/srv/easyocr'}) is None
    assert easyocr(environ, {'MODULE_PATH': ''}) == default
    assert easyocr(environ, {}) == default
    assert easyocr(environ, None) == default


def test_model_cache_env_reads_the_servers_own_environment_and_sets_only_the_unset(tmp_path):
    """Given the server's environment, the defaults hang off its home, an empty value counts as unset, and a set
    one is left to pass through the filter; only the defaulted NLTK_DATA folder is made.
    """
    home = os.path.join(str(tmp_path), _OPERATOR)
    environ = {'HOME': home, 'USERPROFILE': home, 'HF_HOME': '/models/hf', 'TORCH_HOME': ''}

    env = model_cache_env(environ, windows=os.name == 'nt', macos=False)

    defaults = task_home.model_cache_defaults(environ, windows=os.name == 'nt', macos=False)
    assert env == {name: folder for name, folder in defaults.items() if name != 'HF_HOME'}
    assert os.path.isdir(env['NLTK_DATA'])
    assert not [name for name, folder in env.items() if name != 'NLTK_DATA' and os.path.exists(folder)]


def test_a_model_cache_folder_that_cannot_be_made_is_logged_and_the_launch_goes_on(monkeypatch, tmp_path):
    """The NLTK_DATA folder is made best effort: a failure is logged, naming the folder, and the variable is set."""
    logged = []

    def refuse(*args, **kwargs):
        raise PermissionError('read-only home')

    monkeypatch.setattr(task_home.os, 'makedirs', refuse)
    monkeypatch.setattr(task_home, 'warning', logged.append)
    home = os.path.join(str(tmp_path), _OPERATOR)

    env = model_cache_env({'HOME': home, 'USERPROFILE': home}, windows=False, macos=False)

    assert env['NLTK_DATA'] == home + '/nltk_data'
    assert len(logged) == 1 and env['NLTK_DATA'] in logged[0] and 'PermissionError' in logged[0]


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
    assert env['TMPDIR'] == env['TMP'] == env['TEMP'] == os.path.join(home, 'tmp')
    assert os.path.isdir(env['TMPDIR'])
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
    """A task that swapped its home for a link to another folder: the link goes, the folder it names stays whole.

    On Windows the link is a junction, which needs no privilege, so the case runs on every account.
    """
    target = tmp_path / 'elsewhere'
    target.mkdir()
    (target / 'keep.txt').write_text('keep')
    home = make_task_home('task-x')
    shutil.rmtree(home)
    if os.name == 'nt':
        import _winapi

        _winapi.CreateJunction(str(target), home)
    else:
        os.symlink(str(target), home, target_is_directory=True)

    assert remove_task_home(home) is True
    assert not os.path.lexists(home)
    assert (target / 'keep.txt').read_text() == 'keep'


_POSIX_ONLY = pytest.mark.skipif(os.name == 'nt', reason='POSIX permission bits and symlinks')


@_POSIX_ONLY
def test_a_link_in_a_locked_folder_to_a_file_outside_leaves_that_files_mode_alone(tmp_path, homes_root):
    """
    The task's ``mkdir ~/d; ln -s <a file the server's account owns> ~/d/l; chmod 500 ~/d``: the home goes, the
    link with it, and the file it names keeps its mode and its content (nothing is chmodded through a link).
    """
    outside = tmp_path / 'outside.txt'
    outside.write_text('the server account owns this')
    os.chmod(outside, 0o640)
    home = make_task_home('task-x')
    locked = os.path.join(home, 'd')
    os.mkdir(locked)
    os.symlink(str(outside), os.path.join(locked, 'l'))
    os.chmod(locked, 0o500)

    assert remove_task_home(home) is True
    assert not os.path.lexists(home)
    assert stat.S_IMODE(os.stat(outside).st_mode) == 0o640
    assert outside.read_text() == 'the server account owns this'


@_POSIX_ONLY
def test_the_retry_opens_up_the_parent_and_never_chmods_through_the_link(tmp_path):
    """
    The error handler itself, on an unlink a locked folder refused: it opens up the PARENT folder and retries;
    the file the link names keeps its mode.
    """
    outside = tmp_path / 'outside.txt'
    outside.write_text('x')
    os.chmod(outside, 0o640)
    folder = tmp_path / 'home' / 'd'
    folder.mkdir(parents=True)
    link = folder / 'l'
    os.symlink(str(outside), str(link))
    os.chmod(folder, 0o500)

    task_home._retry_removal(os.unlink, str(link), PermissionError(13, 'Permission denied'))

    assert not os.path.lexists(link)
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(outside).st_mode) == 0o640


@_POSIX_ONLY
@pytest.mark.parametrize('mode', [0o500, 0o000, 0o300])
def test_a_locked_folder_with_a_file_in_it_is_removed(homes_root, mode):
    """A folder the task made read-only, unreadable or unlistable, with a file and a folder in it: all removed."""
    home = make_task_home('task-x')
    locked = os.path.join(home, '.cache', 'locked')
    os.makedirs(os.path.join(locked, 'inner'))
    with open(os.path.join(locked, 'inner', 'file.bin'), 'wb') as handle:
        handle.write(b'x')
    os.chmod(os.path.join(locked, 'inner'), mode)
    os.chmod(locked, mode)

    assert remove_task_home(home) is True
    assert not os.path.lexists(home)


def test_the_retry_raises_what_it_does_not_retry_and_ignores_what_is_gone(tmp_path):
    """Only a refused unlink or rmdir is retried: any other failure is raised as it was; an entry gone is fine."""
    path = str(tmp_path / 'entry')

    with pytest.raises(OSError, match='disk'):
        task_home._retry_removal(os.unlink, path, OSError(5, 'disk'))
    with pytest.raises(PermissionError):
        task_home._retry_removal(os.scandir, path, PermissionError(13, 'Permission denied'))
    task_home._retry_removal(os.unlink, path, FileNotFoundError(2, 'gone'))
    # As onerror hands it before Python 3.12: sys.exc_info()
    task_home._retry_removal(os.unlink, path, (FileNotFoundError, FileNotFoundError(2, 'gone'), None))


@pytest.mark.skipif(os.name != 'nt', reason='a Windows junction')
def test_a_junction_inside_the_home_is_removed_as_the_link_and_its_target_is_untouched(tmp_path, homes_root):
    """A junction (which needs no privilege to make) to a folder outside: it goes as the link, the folder stays."""
    import _winapi

    target = tmp_path / 'elsewhere'
    target.mkdir()
    (target / 'keep.txt').write_text('keep')
    os.chmod(target / 'keep.txt', stat.S_IREAD)
    home = make_task_home('task-x')
    _winapi.CreateJunction(str(target), os.path.join(home, '.cache', 'junction'))

    assert remove_task_home(home) is True
    assert not os.path.lexists(home)
    assert (target / 'keep.txt').read_text() == 'keep'
    # Its read-only attribute was not cleared through the junction
    assert not os.access(target / 'keep.txt', os.W_OK)


# ---------------------------------------------------------------------------
# The start-up sweep: the homes a previous server left behind
# ---------------------------------------------------------------------------

#: A pid the sweep's tests treat as a server that is gone (``psutil.pid_exists`` is patched per test)
_GONE_PID = 4_000_001
_DAY = 24 * 3600


def _left_home(root, name, *, age, deep_age=None):
    """
    A launch home a previous server left: a file two folders down, every entry last changed ``age`` seconds ago.

    Args:
        root: The folder it is made in.
        name: Its folder name.
        age: How long ago everything in it changed.
        deep_age: When given, how long ago the file deep inside changed instead (the folders keep ``age``).

    Returns:
        Its path.
    """
    home = os.path.join(str(root), name)
    deep = os.path.join(home, '.cache', 'deep')
    os.makedirs(deep)
    with open(os.path.join(deep, 'file.bin'), 'wb') as handle:
        handle.write(b'x')
    now = time.time()
    for folder, _, names in os.walk(home, topdown=False):
        for entry in names:
            path = os.path.join(folder, entry)
            when = now - (deep_age if deep_age is not None else age)
            os.utime(path, (when, when))
        os.utime(folder, (now - age, now - age))
    return home


@pytest.fixture
def servers_gone(monkeypatch):
    """Every pid but this process's reads as no running process, unless a test says otherwise."""
    import psutil

    running = set()
    monkeypatch.setattr(psutil, 'pid_exists', lambda pid: pid in running)
    return running


def test_the_sweep_removes_an_old_home_whose_server_is_gone(homes_root, servers_gone):
    """A day old by everything in it, its server's pid not running: removed, and named in the result."""
    home = _left_home(homes_root, f'task-home-t1-{_GONE_PID}-abcd1234', age=2 * _DAY)

    assert task_home.sweep_stale_task_homes(str(homes_root)) == [home]
    assert not os.path.lexists(home)


@pytest.mark.parametrize(
    'case',
    ['recent', 'changed deep inside lately', 'its server still runs', 'this server', 'not a launch home'],
)
def test_the_sweep_keeps_what_may_still_be_in_use_or_is_not_a_launch_home(homes_root, servers_gone, case):
    """Recent by any entry in it, a running server's (this one's included), or another name: kept."""
    pid = os.getpid() if case == 'this server' else _GONE_PID
    name = f'task-home-t1-{pid}-abcd1234' if case != 'not a launch home' else f'app-build-{_GONE_PID}-x'
    if case == 'its server still runs':
        servers_gone.add(_GONE_PID)
    home = _left_home(
        homes_root,
        name,
        age=60 if case == 'recent' else 2 * _DAY,
        deep_age=60 if case == 'changed deep inside lately' else None,
    )

    assert task_home.sweep_stale_task_homes(str(homes_root)) == []
    assert os.path.isfile(os.path.join(home, '.cache', 'deep', 'file.bin'))


def test_the_sweep_removes_an_old_home_whose_name_carries_no_pid(homes_root, servers_gone):
    """A name without a server's pid has no server to wait for: removed once old."""
    home = _left_home(homes_root, 'task-home-t1-abcd1234', age=2 * _DAY)

    assert task_home.sweep_stale_task_homes(str(homes_root)) == [home]


@pytest.mark.skipif(
    os.name == 'nt', reason="a link's own time is set with utime(follow_symlinks=False), which Windows does not offer"
)
def test_the_sweep_never_follows_a_link(tmp_path, homes_root, servers_gone):
    """A link named as a launch home is left, and a link inside an old home goes as the link: neither target is touched."""
    target = tmp_path / 'elsewhere'
    target.mkdir()
    (target / 'keep.txt').write_text('keep')
    named = os.path.join(str(homes_root), f'task-home-t2-{_GONE_PID}-linklink')
    os.symlink(str(target), named)
    home = _left_home(homes_root, f'task-home-t1-{_GONE_PID}-abcd1234', age=2 * _DAY)
    inner = os.path.join(home, 'link')
    os.symlink(str(target), inner)
    old = time.time() - 2 * _DAY
    os.utime(inner, (old, old), follow_symlinks=False)
    os.utime(home, (old, old))

    assert task_home.sweep_stale_task_homes(str(homes_root)) == [home]
    assert os.path.islink(named)
    assert (target / 'keep.txt').read_text() == 'keep'


def test_the_sweep_never_raises_and_logs_what_it_could_not_remove(monkeypatch, homes_root, servers_gone):
    """A home whose removal fails is logged and left; an unreadable root is logged; neither raises."""
    home = _left_home(homes_root, f'task-home-t1-{_GONE_PID}-abcd1234', age=2 * _DAY)
    logged = []
    monkeypatch.setattr(task_home, 'warning', logged.append)
    monkeypatch.setattr(task_home, 'remove_task_home', lambda path: False)

    assert task_home.sweep_stale_task_homes(str(homes_root)) == []
    assert os.path.isdir(home)

    assert task_home.sweep_stale_task_homes(str(homes_root / 'missing')) == []
    assert any('could not be read' in line for line in logged)


def test_a_launch_home_carries_its_servers_pid(homes_root):
    """The name the sweep reads the server from: task-home-<task id>-<pid>-<random>."""
    home = make_task_home('task-x')

    assert os.path.basename(home).startswith(f'task-home-task-x-{os.getpid()}-')
    assert task_home._owner_pid(os.path.basename(home)) == os.getpid()


def test_the_sweep_runs_once_on_a_daemon_thread_of_its_own(monkeypatch):
    """The server's start does not wait on it."""
    calls = []
    monkeypatch.setattr(task_home, 'sweep_stale_task_homes', lambda: calls.append(threading.current_thread()))

    thread = task_home.start_task_home_sweep()
    thread.join(timeout=5)

    assert thread.daemon and thread.name == 'rr-task-home-sweep'
    assert calls == [thread]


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
