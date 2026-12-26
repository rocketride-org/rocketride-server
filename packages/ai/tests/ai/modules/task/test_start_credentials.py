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

"""The start reply names the connection each credentialed node of the caller's own run resolved.

The reply of ``use`` (``execute``) and of ``submit`` carries ``credentials``, ``{node id: {id, name, level}}``, whenever
the control that answers is the caller's own: a new control, one used as it is (identical, ``useExisting``), one
restarted in place (named for its new pipeline), one moved from a publication, and the caller's isolated run
answering a call that is not isolated. A run whose caller is someone else (or nobody) never carries it, and a run
with no credentialed node carries no field at all.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

from ai.modules.task import task_server
from ai.modules.task.task_credentials import NodeCredential
from ai.modules.task.task_engine import TaskEngine

from . import test_request_rules as rules
from .commands import test_cmd_submit as submit_tests
from .test_request_rules import BRIEF, _published, _send
from .test_task_engine_sharing import _pipeline, _server, frame_written

catalog = rules.catalog
engines = rules.engines
deployments = rules.deployments
serving = rules.serving


@pytest.fixture
def credentialed(monkeypatch):
    """The prompt node is credentialed: it resolves a connection named after the instructions the pipeline writes."""

    async def resolve_credentials(control, told=None):
        prompt = next(c for c in control.pipeline['components'] if c['id'] == 'prompt_1')
        instructions = (prompt.get('config') or {}).get('instructions') or ['none']
        account = SimpleNamespace(row_id=f'row-{instructions[0]}', name=f'Docs {instructions[0]}', scope='team')
        control.credentials = {'prompt_1': NodeCredential(account, None, {})}

    monkeypatch.setattr(task_server, 'resolve_credentials', resolve_credentials)


#: The connection the stand-in resolves for the test pipeline, and for it with the brief instructions
PLAIN = {'prompt_1': {'id': 'row-none', 'name': 'Docs none', 'level': 'team'}}
BRIEFED = {'prompt_1': {'id': f'row-{BRIEF[0]}', 'name': f'Docs {BRIEF[0]}', 'level': 'team'}}


async def _submit_spec(ts, pipeline, *, user: str = 'user-a', **arguments) -> Dict[str, Any]:
    """Send ``pipeline`` through ``submit`` as ``user``, with no data; the stamps."""
    conn = submit_tests._conn(ts, rules._account(user))
    return await submit_tests._submit(conn, pipeline=pipeline, **arguments)


# =============================================================================
# THE CALLER'S OWN CONTROL
# =============================================================================


@pytest.mark.asyncio
async def test_a_new_control_names_its_connections(catalog, engines, deployments, credentialed):
    reply = await _send(ts := _server(), _pipeline())
    assert reply['converged'] == 'started' and reply.get('credentials') == PLAIN
    assert rules._of(ts, reply).connections() == PLAIN


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments', [{}, {'useExisting': True}], ids=['identical', 'use-existing'])
async def test_a_control_used_as_it_is_names_its_connections(catalog, engines, deployments, credentialed, arguments):
    ts = _server()
    first = await _send(ts, _pipeline())
    again = await _send(ts, _pipeline(), **arguments)
    assert again['token'] == first['token'] and again.get('credentials') == PLAIN


@pytest.mark.asyncio
async def test_a_restart_in_place_names_the_connections_of_its_new_pipeline(
    catalog, engines, deployments, credentialed
):
    ts = _server()
    first = await _send(ts, _pipeline())
    again = await _send(ts, _pipeline(instructions=BRIEF))
    assert again['token'] == first['token'] and again.get('credentials') == BRIEFED


@pytest.mark.asyncio
async def test_a_moved_publication_control_names_its_connections(catalog, engines, deployments, credentialed):
    ts = _server()
    published = await _published(ts, deployments)
    reply = await _send(ts, _pipeline(instructions=BRIEF))
    assert reply['token'] == published.control_id and published.deployment is None
    assert reply.get('credentials') == BRIEFED


@pytest.mark.asyncio
async def test_my_isolated_run_answering_a_call_that_is_not_isolated_names_its_connections(
    catalog, engines, deployments, credentialed
):
    ts = _server()
    first = await _send(ts, _pipeline(), args=['--isolated'])
    reply = await _send(ts, _pipeline(instructions=BRIEF))
    assert reply['token'] == first['token'] and 'pipeline' in reply['ignored'] and reply.get('credentials') == PLAIN


@pytest.mark.asyncio
async def test_submit_by_spec_and_by_name_name_the_connections(catalog, engines, deployments, credentialed):
    ts = _server()
    by_spec = await _submit_spec(ts, _pipeline())
    assert by_spec.get('credentials') == PLAIN

    deployments.deploy('=team/team-2')
    other = _server()
    by_name = await rules._call(other)
    assert by_name['converged'] == 'started' and by_name.get('credentials') == PLAIN


@pytest.mark.asyncio
async def test_a_submit_names_the_connections_its_frame_ran_on_after_a_restart_in_place_while_it_waited(
    catalog, engines, deployments, credentialed, monkeypatch
):
    """A submit resolves my control on PLAIN and waits for its engine; my restart in place puts BRIEFED on it,
    on the same engine, meanwhile. The frame then runs on BRIEFED, and the reply names BRIEFED.
    """
    ts = _server()
    control = rules._of(ts, await _send(ts, _pipeline()))
    engine = control.task
    waiting, release = asyncio.Event(), asyncio.Event()
    frames = []

    async def wait_for_running(self, *_args, **_kwargs) -> None:
        # The submit's wait is held; every later one (the restart's own) passes
        if not waiting.is_set():
            waiting.set()
            await release.wait()

    async def send_data(self, request, *, on_send=None) -> Dict[str, Any]:
        frame_written(on_send)
        # The submit's frame, and the connections its config carries as it goes out
        if request['arguments'].get('subcommand') == 'process':
            frames.append(control.connections())
        return {'body': {'objects': 1}}

    monkeypatch.setattr(TaskEngine, 'wait_for_running', wait_for_running)
    monkeypatch.setattr(TaskEngine, '_send_data', send_data)

    conn = submit_tests._conn(ts, rules._account('user-a'))
    submit = asyncio.create_task(submit_tests._submit(conn, name=control.control_id, data=b'x'))
    await asyncio.wait_for(waiting.wait(), 5)
    restarted = await asyncio.wait_for(_send(ts, _pipeline(instructions=BRIEF)), 5)
    assert restarted['token'] == control.control_id and control.task is engine and not control.moved
    release.set()
    reply = await asyncio.wait_for(submit, 5)

    assert frames == [BRIEFED]
    assert reply.get('credentials') == BRIEFED


# =============================================================================
# ANOTHER CALLER'S, OR NOBODY'S, RUN; A RUN WITH NO CREDENTIALED NODE
# =============================================================================


@pytest.mark.asyncio
async def test_a_run_with_no_caller_never_names_its_connections(catalog, engines, deployments, credentialed):
    """A publication's run with no caller (a schedule's) answers its start, and a caller's submit by its id, without it."""
    ts = _server()
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline()}}
    reply = await ts.start_task(
        request,
        MagicMock(),
        client_id='',
        user_id='',
        team_id='team-2',
        org_id='org-1',
        owner_kind='team',
        developer_id='acme',
        deployment=rules.DEPLOYMENT,
        rung='team',
    )
    assert reply['converged'] == 'started' and 'credentials' not in reply
    control = rules._of(ts, reply)
    assert control.connections() == PLAIN

    by_id = await rules._call(ts, name=control.control_id)
    assert by_id['token'] == control.control_id and 'credentials' not in by_id


@pytest.mark.asyncio
async def test_a_run_with_no_credentialed_node_carries_no_field(catalog, engines, deployments):
    ts = _server()
    reply = await _send(ts, _pipeline())
    by_spec = await _submit_spec(ts, _pipeline())
    assert 'credentials' not in reply and 'credentials' not in by_spec
