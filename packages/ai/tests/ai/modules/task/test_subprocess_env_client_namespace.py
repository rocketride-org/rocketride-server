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
``ROCKETRIDE_*`` is the clients' namespace: no task subprocess gets a name of it, and no pipeline reads one.

No pipeline takes a ``${...}`` placeholder (``pipeline.validate_placeholders``), so a ``ROCKETRIDE_*`` value has
no road into a run: an engine takes no values to fill one with, and a pipeline holding one is refused. None of
them reaches the task's process environment either: not from the server's own environment (where the account's
set_env writes them on a self-hosted server), not by any operator opt-in, on any engine. The account's stored
variables and the commands that read and write them stay. The server's ``RR_*`` settings reach a task as they did,
the engine's crash-reporting overrides among them.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import ai.modules.task.task_engine as engine
from ai.account.base import ENV_MASK, AccountBase
from ai.account.oss import Account as OssAccount
from ai.modules.task.pipeline import ENV_PLACEHOLDER_REFUSED, validate_placeholders
from ai.modules.task.task_engine import TaskEngine, filter_subprocess_env

#: A client's value, as the server's environment holds it once a client has written it
REQUEST_NAME = 'ROCKETRIDE_TONE'
REQUEST_VALUE = 'dry-from-the-request'


def _engine() -> TaskEngine:
    """An engine for one run: it is given no values for placeholders."""
    return TaskEngine(
        server=MagicMock(),
        id='t-ns',
        project_id='p-ns',
        source='s-ns',
        engine_key='enginehash:u-1',
        address='acme.p-ns.s-ns',
        pipeline={},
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
async def test_no_client_value_reaches_the_child_and_a_placeholder_is_refused(monkeypatch, hosted):
    """The engine has no values to fill a placeholder with, the child gets none, and a pipeline holding one is refused."""
    # Only this test's inputs: a runner's own variables (a credentialed index URL, a crash-reporting override)
    # would decide the result instead
    _only(monkeypatch, **{REQUEST_NAME: REQUEST_VALUE, 'ROCKETRIDE_URI': 'http://client.example', 'PATH': '/usr/bin'})
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: hosted)
    task = _engine()
    monkeypatch.setattr(task, '_remove_task_home', _nothing)
    monkeypatch.setattr(engine, 'make_task_home', lambda task_id: '/tmp/task-home')

    # The engine takes no values and keeps nothing to fill a placeholder with
    assert not hasattr(task, '_env_source') and not hasattr(task, '_resolve_pipeline')

    # The child's environment holds no name of the namespace, and no client value under any name
    env = await task._build_subprocess_env()
    assert not [name for name in env if name.upper().startswith('ROCKETRIDE_')]
    assert REQUEST_VALUE not in env.values()
    assert env['PATH'] == '/usr/bin'

    # A pipeline holding the placeholder is refused, naming the field and the placeholder, never a value
    pipeline = {
        'schema': 2,
        'components': [{'id': 'c', 'provider': 'prompt', 'config': {'instructions': ['${' + REQUEST_NAME + '}']}}],
    }
    assert validate_placeholders(pipeline) == [
        {'id': 'c', 'message': ENV_PLACEHOLDER_REFUSED.format(where='c: config.instructions[0]', name=REQUEST_NAME)}
    ]


async def _nothing() -> None:
    """A launch home removal with nothing to remove."""


class _Conn:
    """A connection that hands back what the account command answers."""

    def build_response(self, request, body=None):
        """The answer's body."""
        return {'ok': True, 'body': body or {}}

    def build_error(self, request, message):
        """The refusal's text."""
        return {'ok': False, 'message': message}


@pytest.mark.asyncio
async def test_the_oss_account_merges_no_environment_and_its_env_commands_remain(monkeypatch):
    """
    The OSS account has no ``get_merged_env``: nothing builds an environment for a pipeline. ``get_env`` and ``set_env`` stay.

    ``get_env`` lists the stored names, every value masked; ``set_env`` is still answered (here refusing a value
    holding ``${``, so nothing is written). ``test_oss_env_write_only.py`` covers both in full.
    """
    monkeypatch.setenv(REQUEST_NAME, REQUEST_VALUE)
    monkeypatch.setenv('NOT_THE_NAMESPACE', 'ignored')

    assert not hasattr(AccountBase, 'get_merged_env')
    assert not hasattr(OssAccount, 'get_merged_env')

    account = OssAccount.__new__(OssAccount)  # the constructor needs a server; the commands do not

    def request(sub, **args):
        return {'command': 'rrext_account_me', 'arguments': {'subcommand': sub, **args}}

    listed = await account.handle_account(_Conn(), request('get_env'))
    assert listed['ok'] and listed['body']['env'].get(REQUEST_NAME) == ENV_MASK
    assert 'NOT_THE_NAMESPACE' not in listed['body']['env'] and REQUEST_VALUE not in repr(listed)

    refused = await account.handle_account(_Conn(), request('set_env', env={REQUEST_NAME: '${HOME}'}))
    assert refused['ok'] is False and 'nothing was saved' in refused['message']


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
        'RR_TASK_SETTING': 'on',
    }


#: The engine's crash-reporting overrides, under the names the engine reads
CRASH_NAMES = {'RR_CRASHPAD_HANDLER': '/opt/rr/crashpad_handler', 'RR_CRASHDB_DIR': '/var/rr/crashdb'}


@pytest.mark.parametrize('hosted', [False, True])
def test_the_engines_crash_reporting_overrides_reach_a_task_under_their_rr_names_and_the_old_names_do_not(hosted):
    """A task's engine reads its crash handler's path and crash database folder itself: RR_* names, by name."""
    environ = {
        'PATH': '/usr/bin',
        **CRASH_NAMES,
        # The names they had: the clients' namespace, which no task gets
        'ROCKETRIDE_CRASHPAD_HANDLER': '/opt/old/crashpad_handler',
        'ROCKETRIDE_CRASHDB_DIR': '/var/old/crashdb',
    }
    env = filter_subprocess_env(environ, hosted_or_shared_host=hosted)
    assert {name: env[name] for name in CRASH_NAMES} == CRASH_NAMES
    assert not [name for name in env if name.upper().startswith('ROCKETRIDE_')]
    # The list names no name of the clients' namespace
    assert not [name for name in engine.CONST_SUBPROCESS_ENV_NAMES if name.startswith('ROCKETRIDE_')]
