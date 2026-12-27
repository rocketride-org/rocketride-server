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

"""``runKind`` on the wire: ``'deploy'`` exactly when the run serves a publication, ``'dev'`` for a sent pipeline.

A control's ``run_kind`` is read from where its pipeline came from (a
deployment or none); nothing sets it, and no start takes it. Every surface a
client reads it from carries the same value it always did: task events, the
running snapshot, task rows, the run-log continuum and the monitor keys; and
``rrext_monitor`` and ``rrext_log`` still accept and check it.
"""

from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE

from ai.modules.task import task_engine
from ai.modules.task.commands.cmd_log import LogCommands
from ai.modules.task.commands.cmd_monitor import MonitorCommands, control_monitor_keys
from ai.modules.task.commands.cmd_task import TaskCommands
from ai.modules.task.task_control import DeploymentRef, TaskControl
from ai.modules.task.task_server import TaskServer

from . import test_task_engine_sharing as sharing
from .commands import test_cmd_monitor as monitor_tests
from .commands import test_cmd_task as task_tests
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _resolve, _start

catalog = sharing.catalog
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving


# =============================================================================
# HELPERS
# =============================================================================


async def _sent_and_published(deployments):
    """One server with user-a's sent run and user-b's run of a team publication, both of ``ADDRESS``."""
    ts = sharing._server()
    sent = await _start(ts, _pipeline(), user='user-a')
    deployments.deploy('=team/team-1', billing='team-1')
    published = await _resolve(ts, ADDRESS, _caller('user-b'), 'task.data')
    assert sent.deployment is None and published.deployment is not None
    return ts, sent, published


async def _running_rows(ts, account):
    """The running snapshot one connection of ``account`` is sent, by control id."""
    conn = monitor_tests._make_conn(account_info=account, server=ts)
    conn._may_monitor = lambda control=None: True
    await MonitorCommands._send_running_snapshot(conn)
    body = conn.send_event.await_args.kwargs['body']
    return {row['controlId']: row for row in body['tasks']}


async def _task_rows(ts, account):
    """The task list ``account`` reads, by control id."""
    conn = task_tests._make_conn(account_info=account, server=ts)
    response = await TaskCommands.on_rrext_get_tasks(conn, {})
    return {row['controlId']: row for row in response['body']['tasks']}


# =============================================================================
# THE CONTROL: DERIVED, NEVER SET
# =============================================================================


def test_run_kind_follows_the_deployment_and_nothing_sets_it():
    """``'dev'`` with no deployment, ``'deploy'`` with one; assigning it is refused."""
    control = TaskControl()
    assert control.run_kind == 'dev'
    control.deployment = DeploymentRef('org-1', '=team/team-1', 'acme.docBrain')
    assert control.run_kind == 'deploy'
    with pytest.raises(AttributeError):
        control.run_kind = 'dev'


def test_no_start_takes_a_run_kind():
    """The start reads the run kind from the deployment it is given: no caller passes one."""
    assert 'run_kind' not in inspect.signature(TaskServer.start_task).parameters


# =============================================================================
# EVERY SURFACE CARRIES THE SAME VALUE AS BEFORE
# =============================================================================


@pytest.mark.asyncio
async def test_task_events_say_dev_for_a_sent_run_and_deploy_for_a_publication(catalog, engines, deployments):
    """The identity every task event of a control carries."""
    _ts, sent, published = await _sent_and_published(deployments)

    assert TaskServer._control_identity(sent)['runKind'] == 'dev'
    assert TaskServer._control_identity(published)['runKind'] == 'deploy'


@pytest.mark.asyncio
async def test_running_rows_and_task_rows_carry_the_same_kinds(catalog, engines, deployments):
    """The running snapshot and the task list: the sent run's row is dev, the publication's deploy."""
    ts, sent, published = await _sent_and_published(deployments)

    running = {**await _running_rows(ts, _caller('user-a')), **await _running_rows(ts, _caller('user-b'))}
    assert running[sent.control_id]['runKind'] == 'dev' and running[sent.control_id]['teamId'] == ''
    assert running[published.control_id]['runKind'] == 'deploy'
    assert running[published.control_id]['teamId'] == 'team-1'

    rows = {**await _task_rows(ts, _caller('user-a')), **await _task_rows(ts, _caller('user-b'))}
    assert rows[sent.control_id]['runKind'] == 'dev'
    assert rows[published.control_id]['runKind'] == 'deploy'


@pytest.mark.asyncio
async def test_the_monitor_keys_name_the_same_continuum(catalog, engines, deployments):
    """A run's monitor key names its kind: ``p.dev.<user>...`` for a sent run, ``p.deploy.<team>...`` for a team's."""
    _ts, sent, published = await _sent_and_published(deployments)

    assert control_monitor_keys(sent)[0] == 'p.dev.user-a.docBrain.webhook_1'
    assert control_monitor_keys(published)[0] == 'p.deploy.team-1.docBrain.webhook_1'


@pytest.mark.asyncio
async def test_the_run_log_continuum_is_the_same_stream(catalog, engines, deployments, monkeypatch):
    """The engine opens a sent run's log on its dev stream and a publication's on its deploy stream."""
    from ai.account import Store

    _ts, sent, published = await _sent_and_published(deployments)
    opened = {}

    class _Writer:
        """Records the stream a run's log is opened on."""

        def __init__(self, _files, owner, project_id, source, run_kind, *args, **kwargs):
            opened[owner] = run_kind

        async def open(self, **kwargs):
            return None

    monkeypatch.setattr(task_engine, 'RunLogWriter', _Writer)
    monkeypatch.setattr(Store, 'file_store', MagicMock())

    await sent.task._open_run_log(sent.key)
    await published.task._open_run_log(published.key)

    assert opened == {'=user/user-a': 'dev', '=team/team-1': 'deploy'}


# =============================================================================
# THE VERBS THAT TAKE runKind STILL ACCEPT AND CHECK IT
# =============================================================================


@pytest.mark.asyncio
async def test_rrext_monitor_still_takes_run_kind_and_refuses_another_word():
    """``runKind`` picks the caller's continuum; a word other than dev or deploy is refused."""
    conn = monitor_tests._make_conn(account_info=_caller('user-a'), server=MagicMock())
    conn._server.resolve_target = AsyncMock(side_effect=LookupError('not running'))
    conn._server.broadcast_server_event = AsyncMock()

    subscribe = {'project_id': 'docBrain', 'source': 'webhook_1', 'type': EVENT_TYPE.SUMMARY}
    with pytest.raises(ValueError, match='runKind'):
        await MonitorCommands.set_monitor(conn, run_kind='Deploy', **subscribe)

    await MonitorCommands.set_monitor(conn, run_kind='deploy', **subscribe)
    await MonitorCommands.set_monitor(conn, run_kind='dev', **subscribe)
    assert {'p.deploy.user-a.docBrain.webhook_1', 'p.dev.user-a.docBrain.webhook_1'} <= set(conn._monitors)


def test_rrext_log_still_takes_run_kind_and_refuses_another_word():
    """The log verbs read ``runKind``; a delete naming another word is refused."""
    assert LogCommands._delete_arguments({'runKind': 'deploy', 'all': True}) == (None, True)
    assert LogCommands._delete_arguments({'runKind': 'dev', 'all': True}) == (None, True)
    with pytest.raises(ValueError, match='runKind'):
        LogCommands._delete_arguments({'runKind': 'spec', 'all': True})
