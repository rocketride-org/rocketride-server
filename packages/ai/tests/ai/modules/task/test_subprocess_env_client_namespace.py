# =============================================================================
# MIT License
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
``ROCKETRIDE_*`` is the clients' namespace: no task subprocess gets a name of it, and its values still fill placeholders.

A request's ``ROCKETRIDE_*`` values fill the ``${ROCKETRIDE_*}`` placeholders of the caller's own run, which the
server resolves before the engine reads its config. None of them reaches the task's process environment: not from
the server's own environment (where the account's set_env writes them on a self-hosted server), not by any
operator opt-in, on any engine. The server's ``RR_*`` settings reach a task as they did, and so do the engine's two
crash-reporting overrides, which the engine still reads under ``ROCKETRIDE_*`` names, by their exact names only.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import ai.modules.task.task_engine as engine
from ai.account.base import AccountBase
from ai.modules.task.pipeline import resolve_pipeline_env
from ai.modules.task.task_engine import TaskEngine, filter_subprocess_env

#: A request's value, as the server's environment holds it once a client has written it
REQUEST_NAME = 'ROCKETRIDE_TONE'
REQUEST_VALUE = 'dry-from-the-request'


def _engine(env=None) -> TaskEngine:
    """An engine for one run, given the request's values as the server hands them over."""
    return TaskEngine(
        server=MagicMock(),
        id='t-ns',
        project_id='p-ns',
        source='s-ns',
        engine_key='enginehash:u-1',
        address='acme.p-ns.s-ns',
        pipeline={},
        env=env,
    )


#: What the platform itself needs in a process's environment (the home and temporary folders included), kept when a
#: test narrows the environment to its own inputs
_PLATFORM_NAMES = frozenset(
    {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH'}
)


def _only(monkeypatch, **values: str) -> None:
    """The process environment as just the platform's own names and ``values``: nothing of the runner's own."""
    import os

    for name in list(os.environ):
        if name.upper() not in _PLATFORM_NAMES:
            monkeypatch.delenv(name)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


@pytest.mark.asyncio
@pytest.mark.parametrize('hosted', [False, True])
async def test_a_requests_value_fills_its_placeholder_and_never_reaches_the_child(monkeypatch, hosted):
    # Only this test's inputs: a runner's own variables (a credentialed index URL, a crash-reporting override)
    # would decide the result instead
    _only(monkeypatch, **{REQUEST_NAME: REQUEST_VALUE, 'ROCKETRIDE_URI': 'http://client.example', 'PATH': '/usr/bin'})
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: hosted)
    task = _engine(env={REQUEST_NAME: REQUEST_VALUE})
    monkeypatch.setattr(task, '_remove_task_home', _nothing)
    monkeypatch.setattr(engine, 'make_task_home', lambda task_id: '/tmp/task-home')

    # The placeholder is filled from the request's values
    resolved = await task._resolve_pipeline({'config': {'tone': '${' + REQUEST_NAME + '}'}})
    assert resolved['config']['tone'] == REQUEST_VALUE

    # The child's environment holds no name of the namespace, and no request value under any name
    env = await task._build_subprocess_env()
    assert not [name for name in env if name.upper().startswith('ROCKETRIDE_')]
    assert REQUEST_VALUE not in env.values()
    assert env['PATH'] == '/usr/bin'


async def _nothing() -> None:
    """A launch home removal with nothing to remove."""


@pytest.mark.asyncio
async def test_a_placeholder_still_resolves_from_the_servers_own_environment_through_the_chain(monkeypatch):
    """
    A run that takes no request values (a deployment's) fills its placeholders from its environment chain.

    On a self-hosted install that chain is the server's own ROCKETRIDE_* environment, read in the server
    (``AccountBase.get_merged_env``, the OSS default), never in the task: so no task needs the namespace in its
    own environment for a placeholder to resolve.
    """
    monkeypatch.setenv(REQUEST_NAME, REQUEST_VALUE)
    monkeypatch.setenv('NOT_THE_NAMESPACE', 'ignored')

    merged = await AccountBase.get_merged_env(None, user_id='user-a', org_id='org-1', team_id='team-1')

    assert merged.get(REQUEST_NAME) == REQUEST_VALUE and 'NOT_THE_NAMESPACE' not in merged
    resolved = resolve_pipeline_env({'config': {'tone': '${' + REQUEST_NAME + '}'}}, merged)
    assert resolved['config']['tone'] == REQUEST_VALUE


@pytest.mark.parametrize('hosted', [False, True])
@pytest.mark.parametrize('opt_in', [REQUEST_NAME, 'ROCKETRIDE_*', 'ROCKETRIDE_T*', 'rocketride_tone', '*'])
def test_no_operator_opt_in_passes_a_name_of_the_clients_namespace(opt_in, hosted):
    environ = {REQUEST_NAME: REQUEST_VALUE, 'rocketride_other': 'x', 'PATH': '/usr/bin', 'RR_SUBPROCESS_ENV': opt_in}
    if hosted and opt_in in ('*', 'ROCKETRIDE_*'):
        # A hosted engine refuses, in words, an opt-in that spans a name it never passes, before it filters anything
        with pytest.raises(ValueError, match=r"RR_SUBPROCESS_ENV names '(ROCKETRIDE_)?\*'"):
            filter_subprocess_env(environ, hosted_or_shared_host=True)
        return
    env = filter_subprocess_env(environ, hosted_or_shared_host=hosted)
    assert not [name for name in env if name.upper().startswith('ROCKETRIDE_')]
    assert env['PATH'] == '/usr/bin'


@pytest.mark.parametrize('hosted', [False, True])
def test_the_servers_rr_settings_reach_a_task_as_before(hosted):
    environ = {
        'PATH': '/usr/bin',
        # Handed to every task by name
        'RR_PROC_PRIVATE': '1',
        'RR_MOCK': '/mocks',
        'RR_CORS_ORIGINS': 'https://app.example',
        # The engine's stream-descriptor switch, under its own name now (no longer a ROCKETRIDE_ one)
        'RR_STREAM_DESCRIPTOR': 'off',
        'ROCKETRIDE_STREAM_DESCRIPTOR': '0',
        # Opted in by the operator, by name
        'RR_TASK_SETTING': 'on',
        'RR_SUBPROCESS_ENV': 'RR_TASK_SETTING',
        # The server's own, never
        'RR_STORE_URL': 's3://bucket',
        'RR_APIKEY': 'server-key',
        'RR_MASTER_KEY': 'fernet',
        REQUEST_NAME: REQUEST_VALUE,
    }
    env = filter_subprocess_env(environ, hosted_or_shared_host=hosted)
    assert {name: env[name] for name in env if name.startswith('RR_')} == {
        'RR_PROC_PRIVATE': '1',
        'RR_MOCK': '/mocks',
        'RR_CORS_ORIGINS': 'https://app.example',
        'RR_STREAM_DESCRIPTOR': 'off',
        'RR_TASK_SETTING': 'on',
    }
    assert 'ROCKETRIDE_STREAM_DESCRIPTOR' not in env


#: The engine's crash-reporting overrides, which the engine still reads under these names
CRASH_NAMES = {'ROCKETRIDE_CRASHPAD_HANDLER': '/opt/rr/crashpad_handler', 'ROCKETRIDE_CRASHDB_DIR': '/var/rr/crashdb'}


@pytest.mark.parametrize('hosted', [False, True])
def test_the_engines_crash_reporting_overrides_reach_a_task_by_their_exact_names_only(hosted):
    """A task's engine reads its crash handler's path and crash database folder itself: they pass, nothing beside."""
    environ = {
        'PATH': '/usr/bin',
        **CRASH_NAMES,
        # Names that only begin like them, and a request's value, stay behind
        'ROCKETRIDE_CRASHDB_DIR_OLD': '/var/rr/old',
        'ROCKETRIDE_CRASH': 'x',
        REQUEST_NAME: REQUEST_VALUE,
        'RR_SUBPROCESS_ENV': 'ROCKETRIDE_CRASH*',
    }
    if hosted:
        # A hosted engine refuses an opt-in prefix that spans a name it never passes; without it, the two still pass
        environ.pop('RR_SUBPROCESS_ENV')
    env = filter_subprocess_env(environ, hosted_or_shared_host=hosted)
    assert {name: env[name] for name in env if name.upper().startswith('ROCKETRIDE_')} == CRASH_NAMES
    # They are the only names of the namespace the list holds
    assert {name for name in engine.CONST_SUBPROCESS_ENV_NAMES if name.startswith('ROCKETRIDE_')} == set(CRASH_NAMES)
