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

"""The DAP ``rrext_submit`` command (plan section 3, section 14 Step 3 "submit").

One-of validation; name calls walk the rungs and start a published rung from
its artifact, ignoring server-controlled arguments into ``ignored`` (an
isolated call keeps its threads and args); spec calls address the caller's
own control of the pipe (a ``project_id`` is required; the same configuration
reuses it, another configuration restarts it in place, another user gets a
control of their own); the token slot carries the control id; inline delivery runs
open/write/close in process with a server-minted ``correlationId``; the
server adds no deadline; the probe advertises ``submit``.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import AsyncMock

import pytest

from ai.constants import CONST_DEFAULT_MAX_THREADS
from ai.modules.task.commands import cmd_submit
from ai.modules.task.run_log import stream_name
from ai.modules.task.task_control import is_control_id
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError

from .. import test_task_engine_sharing as sharing
from ..test_task_engine_sharing import ADDRESS, _attach, _caller, _pipeline, _server, frame_written
from .test_cmd_data import ENGINE_SEND_DATA, DialingLock

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving


# =============================================================================
# HELPERS
# =============================================================================


@pytest.fixture
def data_path(monkeypatch):
    """
    The engine's data path, in memory: every frame is logged.

    A process frame (the whole request: open, write and close) is answered as
    the engine answers it: the close body, the tree under the number the
    server's ``_caller`` named, in the wire form ``_send_data`` returns.
    """
    calls: List[tuple] = []

    async def send(self, request: Dict[str, Any], *, on_send: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        frame_written(on_send)
        arguments = request['arguments']
        calls.append((self, arguments['subcommand'], dict(arguments)))
        if arguments['subcommand'] == 'process':
            tree = self.trace_ref(arguments['_caller']['traceId'])
            return {'body': {'objects': 1, 'answer': 'ok', 'traceId': tree}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    return calls


def _conn(ts, account) -> _InProcessConn:
    """An authenticated connection of ``account`` on ``ts``."""
    conn = _InProcessConn(ts)
    conn._account_info = account
    conn._authenticated = True
    return conn


async def _submit(conn, **arguments) -> Dict[str, Any]:
    """Run ``submit`` and return the response body."""
    response = await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments))
    return response['body']


# =============================================================================
# VALIDATION
# =============================================================================


@pytest.mark.asyncio
async def test_exactly_one_of_name_or_pipeline(catalog, engines, deployments):
    """Neither, or both, is invalid_argument naming the field."""
    conn = _conn(_server(), _caller())
    for arguments in ({}, {'name': ADDRESS, 'pipeline': _pipeline()}):
        with pytest.raises(TaskError) as err:
            await _submit(conn, **arguments)
        assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'name'


@pytest.mark.asyncio
async def test_inline_data_over_the_limit_is_refused(catalog, engines, deployments, monkeypatch):
    """Inline data is capped; the SDK streams anything larger."""
    monkeypatch.setattr(cmd_submit, 'CONST_SUBMIT_INLINE_MAX', 4)
    with pytest.raises(TaskError) as err:
        await _submit(_conn(_server(), _caller()), name=ADDRESS, data=b'12345')
    assert err.value.code == TaskError.PAYLOAD_TOO_LARGE and err.value.limit == 4


# =============================================================================
# NAME CALLS
# =============================================================================


@pytest.mark.asyncio
async def test_a_name_call_starts_the_publication_and_ignores_server_controlled_args(
    catalog, engines, deployments, data_path
):
    """threads=4 on a name call: ignored and stamped, the engine keeps the policy shape."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())

    body = await _submit(conn, name=ADDRESS, data=b'hello', threads=4, ttl=5, objinfo={'name': 'q'})

    assert body['answer'] == 'ok'
    control = await _attach(ts, ADDRESS, _caller(), 'task.data')
    assert body['token'] == control.control_id and is_control_id(body['token'])
    assert body['address'] == ADDRESS
    assert (body['resolved'], body['team'], body['version']) == ('@team', 'team-1', 1)
    assert body['converged'] == 'started'
    assert body['ignored'] == ['threads', 'ttl']
    assert body['engineKey'] == control.task.engine_key
    assert control.task._threads == CONST_DEFAULT_MAX_THREADS

    # One process frame (open, write and close on the engine), with a server-minted correlationId
    assert [sub for _, sub, _ in data_path] == ['process']
    assert data_path[0][2]['data'] == b'hello'
    assert data_path[0][2]['correlationId'] and data_path[0][2]['object'] == {'name': 'q', 'size': 5}

    # The hold stays: the next call attaches
    again = await _submit(conn, name=ADDRESS, data=b'again')
    assert again['converged'] == 'none' and again['ignored'] == []


@pytest.mark.asyncio
async def test_an_isolated_name_call_keeps_its_threads_and_args_and_ignores_the_rest(
    catalog, engines, deployments, data_path
):
    """``--isolated``: the publication starts on an engine of the caller's with the call's threads and args."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())

    body = await _submit(conn, name=ADDRESS, threads=4, args=['--isolated'], ttl=5, env={'A': 'b'}, appId='store.x')

    control = ts._task_control[body['token']]
    assert body['converged'] == 'started' and body['ignored'] == ['env', 'ttl', 'appId']
    assert control.isolated and control.task._threads == 4 and control.task._launch_args['args'] == ['--isolated']


@pytest.mark.asyncio
@pytest.mark.parametrize('threads', [True, 1.0, '1', 0])
async def test_an_isolated_name_call_refuses_a_thread_count_a_start_refuses(
    catalog, engines, deployments, data_path, threads
):
    """``true`` or ``1.0`` is no thread count: refused as a start refuses it, not matched to a 1-thread control."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    first = await _submit(conn, name=ADDRESS, threads=1, args=['--isolated'])
    control = ts._task_control[first['token']]
    assert control.isolated and control.task._threads == 1

    with pytest.raises(TaskError) as err:
        await _submit(conn, name=ADDRESS, threads=threads, args=['--isolated'])
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'threads'

    # The same call naming 1 answers with the control as it runs
    again = await _submit(conn, name=ADDRESS, threads=1, args=['--isolated'])
    assert again['token'] == first['token'] and again['converged'] == 'none'


@pytest.mark.asyncio
async def test_a_name_call_lists_the_app_it_says_it_was_sent_from_as_ignored(catalog, engines, deployments, data_path):
    """``sentFrom`` marks a pipeline the caller sends; a name call sends none, so the mark is applied to nothing."""
    ts = _server()
    deployments.deploy('=team/team-1')

    body = await _submit(_conn(ts, _caller()), name=ADDRESS, sentFrom='store.viewer')

    assert body['converged'] == 'started' and body['ignored'] == ['sentFrom']
    assert ts._task_control[body['token']].sent_from is None


@pytest.mark.asyncio
async def test_an_isolated_name_call_that_reaches_another_callers_control_names_its_threads_and_args_ignored(
    catalog, engines, deployments, data_path
):
    """A name (here a control id) that resolves to another caller's control answers with it as it runs.

    Isolation puts only the caller's own control on an engine of theirs, so the
    call's threads and args are applied to nothing, and the reply says so.
    """
    ts = _server()
    deployments.deploy('=team/team-1')
    theirs = await _submit(_conn(ts, _caller('user-b')), name=ADDRESS)

    body = await _submit(
        _conn(ts, _caller('user-a')), name=theirs['token'], threads=4, args=['--isolated'], data=b'hello'
    )

    control = ts._task_control[body['token']]
    assert body['token'] == theirs['token'] and control.caller_id == 'user-b' and not control.isolated
    assert body['converged'] == 'none' and body['ignored'] == ['threads', 'args']


@pytest.mark.asyncio
async def test_an_inline_submit_claims_its_request_tree_for_the_control(catalog, engines, deployments, data_path):
    """The round trip's tree is the submitting control's, this connection first, and counts in its stats (plan 7.5)."""
    ts = _server()
    deployments.deploy('=team/team-1')
    # The caller's home team (team-0) is not the team whose publication
    # serves (team-1), so the billing assertion tells the two apart
    caller = _caller(dev_team='team-0', teams=('team-0', 'team-1'))
    caller.teamOrder = ['team-0', 'team-1']
    conn = _conn(ts, caller)
    claims: List[tuple] = []
    real_claim = ts.trace_owners.claim

    def claim(trace_id, control_key, conn_id, **attribution):
        claims.append((trace_id, control_key, conn_id))
        real_claim(trace_id, control_key, conn_id, **attribution)

    ts.trace_owners.claim = claim
    await _submit(conn, name=ADDRESS, data=b'hello')
    control = await _attach(ts, ADDRESS, caller, 'task.data')
    # Claimed once, under the number the server gave the tree before the frame went out
    engine, _subcommand, opened = data_path[0]
    tree = engine.trace_ref(opened['_caller']['traceId'])
    assert claims == [(tree, control.key, conn._connection_id)]
    # Released at the close: the owner lingers for the grace, stamped late
    owner = ts.trace_owners.owner(tree)
    assert owner is not None and owner.control_key == control.key and owner.late is True
    # The tree is paid by the CALLER's control (plan 8.3): their org and user, and the team whose publication served
    assert (owner.billing.org_id, owner.billing.user_id, owner.billing.team_id) == ('org-1', 'user-a', 'team-1')
    assert owner.address == ADDRESS
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.completedSize) == (1, 1, 5)


@pytest.mark.asyncio
async def test_a_close_that_carries_the_objects_error_counts_the_binding_failed(
    catalog, engines, deployments, monkeypatch
):
    """The pipeline failed the object: the frame answers normally with its error, and the control counts a failure."""

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        return {'body': {'objects': 1, 'error': 'the parser refused it'}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    ts = _server()
    deployments.deploy('=team/team-1')
    body = await _submit(_conn(ts, _caller()), name=ADDRESS, data=b'hello')
    assert body['error'] == 'the parser refused it'
    control = await _attach(ts, ADDRESS, _caller(), 'task.data')
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.failedCount) == (1, 0, 1)
    assert control.stats.failedSize == 5


@pytest.mark.asyncio
async def test_a_submits_round_trip_is_in_flight_from_its_open_to_its_close(catalog, engines, deployments, monkeypatch):
    """R190: billing's busy is a request in flight: an inline submit is in flight on its engine while its frame runs.

    On the code before, nothing bracketed it (busy meant a binding open).
    """
    in_flight: List[str] = []
    sent: List[tuple] = []

    @contextlib.contextmanager
    def bracket(self, control_key):
        in_flight.append(control_key)
        try:
            yield
        finally:
            in_flight.remove(control_key)

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        sent.append((request['arguments']['subcommand'], list(in_flight)))
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, 'request_in_flight', bracket)
    monkeypatch.setattr(TaskEngine, '_send_data', send)
    ts = _server()
    deployments.deploy('=team/team-1')
    await _submit(_conn(ts, _caller()), name=ADDRESS, data=b'hello')
    control = await _attach(ts, ADDRESS, _caller(), 'task.data')

    assert sent == [('process', [control.key])]
    assert in_flight == []


@pytest.mark.asyncio
async def test_a_submits_tree_is_bound_to_its_binding(catalog, engines, deployments, data_path, monkeypatch):
    """R327: the round trip's tree is its binding's on the engine, so the binding's end makes it final.

    On the code before, the server kept no binding-to-tree map.
    """
    bound: List[tuple] = []
    monkeypatch.setattr(
        TaskEngine, 'bind_tree', lambda self, correlation_id, trace_ref: bound.append((correlation_id, trace_ref))
    )
    ts = _server()
    deployments.deploy('=team/team-1')
    await _submit(_conn(ts, _caller()), name=ADDRESS, data=b'hello')

    # Bound once, before the frame goes out, under the number the server gave the tree
    engine, _subcommand, opened = data_path[0]
    assert bound == [(opened['correlationId'], engine.trace_ref(opened['_caller']['traceId']))]


@pytest.mark.asyncio
async def test_without_data_the_call_returns_the_control_id_for_streaming(catalog, engines, deployments, data_path):
    """No inline data (on_sse, or a large payload): stamps and the control id, nothing delivered."""
    ts = _server()
    deployments.deploy('=team/team-1')

    body = await _submit(_conn(ts, _caller()), name='acme.docBrain')

    control = await _attach(ts, ADDRESS, _caller(), 'task.data')
    assert body['token'] == control.control_id and body['address'] == ADDRESS and body['resolved'] == '@team'
    assert data_path == []


@pytest.mark.asyncio
async def test_rung_order_and_the_rungs_tried(catalog, engines, deployments):
    """Nothing anywhere: not_found lists every rung walked."""
    with pytest.raises(TaskError) as err:
        await _submit(_conn(_server(), _caller()), name=ADDRESS)
    assert err.value.code == TaskError.NOT_REGISTERED
    assert err.value.rungsTried == ['@me', '@team', '@org', '@public']


@pytest.mark.asyncio
async def test_a_team_root_answers_from_that_team_for_one_call(catalog, engines, deployments, data_path):
    """A rooted name answers from its team; the order answers the next bare call; source= still applies."""
    ts = _server()
    deployments.deploy('=team/team-1', billing='team-1')
    deployments.deploy('=team/team-2', billing='team-2', version=2)
    account = _caller(teams=('team-1', 'team-2'))
    conn = _conn(ts, account)

    assert (await _submit(conn, name=f'=team/team-2/{ADDRESS}'))['team'] == 'team-2'
    assert (await _submit(conn, name=ADDRESS))['team'] == 'team-1'
    rooted = await _submit(conn, name='@team-2/acme.docBrain', source='webhook_1')
    assert (rooted['team'], rooted['address']) == ('team-2', ADDRESS)


@pytest.mark.asyncio
async def test_the_retired_team_option_is_refused(catalog, engines, deployments, data_path):
    """team= is gone (plan 11.1 B44): an old client is told to write a root, never routed elsewhere."""
    ts = _server()
    deployments.deploy('=team/team-1', billing='team-1')
    conn = _conn(ts, _caller(teams=('team-1', 'team-2')))
    with pytest.raises(TaskError) as err:
        await _submit(conn, name=ADDRESS, team='team-2')
    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'team')
    assert 'write a rooted address' in str(err.value)
    assert list(ts._task_control) == []


@pytest.mark.asyncio
async def test_a_rooted_name_never_falls_through(catalog, engines, deployments, data_path):
    """Nothing on the named rung is TASK_NOT_REGISTERED naming that one rung, whatever the others serve."""
    ts = _server()
    deployments.deploy('=team/team-1', billing='team-1')
    conn = _conn(ts, _caller(teams=('team-1', 'team-2')))
    for root in ('@me', '@public', '=team/team-2', '@Team-2'):
        with pytest.raises(TaskError) as err:
            await _submit(conn, name=f'{root}/{ADDRESS}')
        assert err.value.code == TaskError.NOT_REGISTERED, root
        assert err.value.rungsTried == [root], root
    # The retired @spec root is a grammar refusal, naming where a sent pipeline runs
    with pytest.raises(TaskError) as err:
        await _submit(conn, name=f'@spec/{ADDRESS}')
    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'token') and '@me' in str(err.value)
    assert list(ts._task_control) == []


@pytest.mark.asyncio
async def test_a_version_is_served_on_the_rung_the_ladder_picks(catalog, engines, deployments, data_path):
    """:<version> is checked and served on its rung (C.36): the published version on a control of its own."""
    ts = _server()
    deployments.deploy('=team/team-1', billing='team-1')
    conn = _conn(ts, _caller())

    # The published version on the rung the ladder picks: an ordinary call, answered by the version's own control
    body = await _submit(conn, name=f'{ADDRESS}:1', data=b'hello')
    assert (body['resolved'], body['version']) == ('@team', 1)
    control = await _attach(ts, f'{ADDRESS}:1', _caller(), 'task.data')
    assert (control.version, control.pinned) == (1, True) and body['token'] == control.control_id

    # A rung with nothing published is not registered
    with pytest.raises(TaskError) as err:
        await _submit(conn, name=f'@me/{ADDRESS}:1')
    assert err.value.code == TaskError.NOT_REGISTERED and err.value.rungsTried == ['@me']

    # Bad version forms are grammar errors
    for bad in (':', ':0', ':01', ':-1', ':v2', ':1.5', ':1:2'):
        with pytest.raises(TaskError) as err:
            await _submit(conn, name=f'{ADDRESS}{bad}')
        assert err.value.code == TaskError.INVALID_ARGUMENT, bad
    assert list(ts._task_control) == [control.key]


@pytest.mark.asyncio
async def test_a_request_the_engine_refuses_is_what_the_caller_sees_and_counts_failed(
    catalog, engines, deployments, monkeypatch
):
    """The server adds no deadline: a request fails only when the engine says so.

    The engine has put its own pipe back (DataConn._process), so the server sends nothing after it: the failure
    propagates, the binding counts failed and ends, and its tree is released.
    """
    ts = _server()
    deployments.deploy('=team/team-1')
    sent: List[str] = []
    seen = {}

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        arguments = request['arguments']
        sent.append(arguments['subcommand'])
        seen['engine'], seen['cid'] = self, arguments['_caller']['correlationId']
        seen['tree'] = self.trace_ref(arguments['_caller']['traceId'])
        raise TaskError(TaskError.CANCELLED, 'the request was cancelled')

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    with pytest.raises(TaskError) as err:
        await _submit(_conn(ts, _caller()), name=ADDRESS, data=b'x')
    assert err.value.code == TaskError.CANCELLED
    assert sent == ['process']
    control = await _attach(ts, ADDRESS, _caller(), 'task.data')
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.failedCount) == (1, 0, 1)
    assert seen['engine'].binding_control(seen['cid']) is None
    assert ts.trace_owners.owner(seen['tree']).late is True


@pytest.mark.asyncio
async def test_timeout_is_not_a_server_argument(catalog, engines, deployments, monkeypatch):
    """A ``timeout`` the client sends is not applied: the request runs until the engine answers."""
    ts = _server()
    deployments.deploy('=team/team-1')

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        if request['arguments']['subcommand'] == 'process':
            await asyncio.sleep(0.2)
        return {'body': {'answers': ['late']}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    result = await _submit(_conn(ts, _caller()), name=ADDRESS, data=b'x', timeout=0.01)
    assert result['answers'] == ['late']


@pytest.mark.asyncio
async def test_params_ride_the_inline_frame_and_an_unknown_name_is_refused(catalog, engines, deployments, data_path):
    """Per-call params enter by the frame that takes the pipe (one door); a name the map does not expose is refused."""
    ts = _server()
    exposed = {'tone': 'prompt_1.instructions'}
    deployments.deploy('=team/team-1', pipeline=_pipeline(parameters=exposed))
    conn = _conn(ts, _caller())

    body = await _submit(conn, name=ADDRESS, data=b'x', params={'tone': 'dry'})
    assert body['answer'] == 'ok'
    frames = [arguments for _engine, sub, arguments in data_path if sub == 'process']
    assert [o['_caller']['params'] for o in frames] == [{'prompt_1': {'instructions': 'dry'}}]
    assert all('params' not in o for o in frames)
    # The frame carries its server-minted request id in its _caller and in the clear
    assert [a['_caller']['correlationId'] for _e, _s, a in data_path] == [frames[0]['correlationId']]

    with pytest.raises(TaskError) as err:
        await _submit(conn, name=ADDRESS, data=b'x', params={'tone': 'dry', 'nope': 1})
    assert err.value.code == TaskError.PARAM_REJECTED
    assert err.value.errors == [{'name': 'nope', 'reason': 'not a parameter of this pipeline'}]
    assert len([1 for _engine, sub, _args in data_path if sub == 'process']) == 1, 'nothing reached the engine'


#: The second prompt a restart moves the public name onto
PROMPT_2 = {
    'id': 'prompt_2',
    'provider': 'rocketride.prompt',
    'config': {},
    'input': [{'lane': 'questions', 'from': 'webhook_1'}],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'moved_to, stamped',
    [
        # The new map still exposes the name, on another node: the stamp goes to the new node, as its config does
        ({'tone': 'prompt_2.instructions'}, {'prompt_2': {'instructions': 'dry'}}),
        # The new map no longer exposes it: refused, never sent under the old target
        ({}, None),
    ],
)
async def test_params_are_resolved_against_the_control_the_frame_goes_out_through(
    catalog, engines, deployments, data_path, monkeypatch, moved_to, stamped
):
    """A restart between admission and the frame changes the parameters map: the stamp reads the map it goes out with."""
    ts = _server()
    deployments.deploy('=team/team-1', pipeline=_pipeline(parameters={'tone': 'prompt_1.instructions'}, extra=PROMPT_2))
    conn = _conn(ts, _caller())
    real_engine_for = cmd_submit.engine_for

    async def restarted_meanwhile(conn_, control, *args, **kwargs):
        """The inline submit's first await: a restart in place lands, and the control's map is the new one."""
        engine = await real_engine_for(conn_, control, *args, **kwargs)
        control.pipeline = {**control.pipeline, 'parameters': dict(moved_to)}
        control.setup_declared_parameters()
        return engine

    monkeypatch.setattr(cmd_submit, 'engine_for', restarted_meanwhile)

    if stamped is None:
        with pytest.raises(TaskError) as err:
            await _submit(conn, name=ADDRESS, data=b'x', params={'tone': 'dry'})
        assert err.value.code == TaskError.PARAM_REJECTED
        assert [sub for _engine, sub, _args in data_path] == [], 'nothing reached the engine'
        return

    await _submit(conn, name=ADDRESS, data=b'x', params={'tone': 'dry'})
    frames = [arguments for _engine, sub, arguments in data_path if sub == 'process']
    assert [o['_caller']['params'] for o in frames] == [stamped]


@pytest.mark.asyncio
async def test_the_trace_level_rides_the_inline_frame_of_a_name_call_and_of_a_reused_spec(
    catalog, engines, deployments, data_path
):
    """Submit's pipelineTraceLevel binds the request's pipe, as a pipe open's does: on a published control and on a reused spec."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())

    await _submit(conn, name=ADDRESS, data=b'x', pipelineTraceLevel='full')
    await _submit(conn, pipeline=_pipeline(), data=b'a')
    await _submit(conn, pipeline=_pipeline(), data=b'b', pipelineTraceLevel='summary')
    # A call that names no level keeps the control's own
    await _submit(conn, name=ADDRESS, data=b'y')

    frames = [arguments for _engine, sub, arguments in data_path if sub == 'process']
    # A frame that names no level is bound at its control's own: none, for both controls here
    assert [frame['_caller']['traceLevel'] for frame in frames] == ['full', 'none', 'summary', 'none']
    assert all('pipelineTraceLevel' not in frame for frame in frames)


@pytest.mark.asyncio
async def test_a_data_request_on_a_name_starts_its_publication_like_process(catalog, engines, deployments):
    """send/pipe (and the HTTP door through them) resolve through the same resolver: an artifact start."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())

    control = (await ts.resolve_target(conn._account_info, ADDRESS, 'task.data')).control
    assert (control.rung, control.live, control.trigger) == ('team', True, 'submit')
    assert list(ts._task_control) == [control.key]

    # The next data request attaches; nothing starts twice
    again = (await ts.resolve_target(conn._account_info, ADDRESS, 'task.data')).control
    assert again is control and len(ts._engines) == 1


@pytest.mark.asyncio
async def test_a_start_that_never_confirms_running_is_engine_start_failed(
    catalog, engines, deployments, data_path, monkeypatch
):
    """The liveness detector's bare TimeoutError reaches the caller as the structured error, with the key."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock(side_effect=TimeoutError('silent')))

    with pytest.raises(TaskError) as err:
        await _submit(conn, name=ADDRESS, data=b'x')
    assert err.value.code == TaskError.ENGINE_START_FAILED
    assert isinstance(err.value.engineKey, str) and len(err.value.engineKey.split(':')[0]) == 64, (
        'the key rides the error'
    )
    # A start that never confirmed is not retried and leaves nothing registered (plan 7.2)
    assert ts._task_control == {} and ts._engines == {}


@pytest.mark.asyncio
async def test_a_failed_wait_for_running_ends_its_request_and_the_control_still_expires(
    catalog, engines, deployments, data_path, clock, monkeypatch
):
    """The request a failed wait began is ended with it: the in-flight count goes back and the idle ttl still runs."""
    # A sent pipeline's control with a 60 s idle ttl, after one request that ran
    ts = _server()
    conn = _conn(ts, _caller())
    first = await _submit(conn, pipeline=_pipeline(), data=b'a', ttl=60)
    control = ts._task_control[first['token']]
    assert control.inflight == 0

    # The next request's wait fails: the request is refused, and it is no longer in flight
    monkeypatch.setattr(
        cmd_submit, 'wait_running', AsyncMock(side_effect=TaskError(TaskError.COMPLETED, 'Task has already completed'))
    )
    with pytest.raises(TaskError) as err:
        await _submit(conn, pipeline=_pipeline(), data=b'b')
    assert err.value.code == TaskError.COMPLETED and control.inflight == 0

    # Nothing holds its idle clock: the control expires at its ttl (its engine
    # stops; the ended control is the cleanup pass's to remove)
    engine = control.task
    clock.advance(60)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')] and not control.live


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [TimeoutError('silent'), asyncio.CancelledError()])
async def test_a_failed_wait_for_running_stops_a_control_its_creator_released_meanwhile(
    catalog, engines, deployments, data_path, monkeypatch, failure
):
    """The creator released during the wait; the wait's failure is raised as is and the ttl=0 control still stops."""
    # A sent pipeline's control with no idle expiry (ttl=0), after one request that ran
    ts = _server()
    conn = _conn(ts, _caller())
    first = await _submit(conn, pipeline=_pipeline(), data=b'a', ttl=0)
    control = ts._task_control[first['token']]

    # A name-based request's wait: the creator releases meanwhile (the request
    # in flight keeps the control running), then the wait fails
    async def released_then_failed(task):
        assert await ts.release_task_attachment(control, ts._conn_id_of(conn), created=True) is False
        assert ts._task_control.get(control.key) is control and control.release_on_empty
        raise failure

    monkeypatch.setattr(cmd_submit, 'wait_running', released_then_failed)
    with pytest.raises(type(failure)) as err:
        await _submit(conn, name=ADDRESS, data=b'b')
    assert err.value is failure and control.inflight == 0

    # The ended request was the last one open: the released control stops
    for _ in range(10):
        await asyncio.sleep(0)
    assert control.key not in ts._task_control


# =============================================================================
# SPEC CALLS
# =============================================================================


@pytest.mark.asyncio
async def test_a_spec_call_creates_then_reuses_the_spec_control(catalog, engines, deployments, data_path):
    """submit(spec) creates the caller's control on @me; the same identity answers with the same id."""
    ts = _server()
    conn = _conn(ts, _caller())

    first = await _submit(conn, pipeline=_pipeline(), data=b'a')
    second = await _submit(conn, pipeline=_pipeline(), data=b'b')

    assert (first['resolved'], first['converged']) == ('@me', 'started')
    assert 'version' not in first and is_control_id(first['token']) and first['address'] == ADDRESS
    assert (second['token'], second['converged']) == (first['token'], 'none')
    assert first['engineKey'] == second['engineKey']
    # A name call by the owner attaches to the same control
    named = await _submit(conn, name=ADDRESS)
    assert (named['resolved'], named['token']) == ('@me', first['token'])


@pytest.mark.asyncio
async def test_a_submit_in_flight_when_its_creator_released_stops_the_control_when_it_ends(
    catalog, engines, deployments, monkeypatch
):
    """A creator's release during a submit's round trip defers; the round trip's end stops the control."""
    ts = _server()
    conn = _conn(ts, _caller())
    released: List[bool] = []

    async def send(self, request: Dict[str, Any], *, on_send: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        frame_written(on_send)
        arguments = request['arguments']
        if arguments['subcommand'] == 'process':
            (control,) = list(ts._task_control.values())
            released.append(await ts.release_task_attachment(control, conn.get_connection_id(), created=True))
            tree = self.trace_ref(arguments['_caller']['traceId'])
            return {'body': {'objects': 1, 'answer': 'ok', 'traceId': tree}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)

    body = await _submit(conn, pipeline=_pipeline(), data=b'a', ttl=0)

    assert released == [False]
    assert body['token'] not in ts._task_control


@pytest.mark.asyncio
async def test_inline_data_for_a_run_whose_source_drives_itself_is_refused_at_once(
    catalog, engines, deployments, data_path
):
    """A listener or a scan takes no caller's data: a bad target naming the source, and no frame reaches the engine."""
    # A spec whose entry source drives itself (the prompt declares no source kind, so it reads as a scan)
    conn = _conn(_server(), _caller())

    with pytest.raises(TaskError) as refused:
        await _submit(conn, pipeline=dict(_pipeline(), source='prompt_1'), data=b'a')

    assert refused.value.code == TaskError.INVALID_ARGUMENT and refused.value.field == 'token'
    assert 'prompt_1' in str(refused.value) and 'takes no data' in str(refused.value)
    assert data_path == []


@pytest.mark.asyncio
async def test_five_submits_of_three_configs_are_one_engine_and_three_controls(
    catalog, engines, deployments, data_path
):
    """The Step 3c exit (plan 13, C.22): database1/p1, database2/p2, database1/p1, database2/p2, database3/p3."""
    ts = _server()
    conn = _conn(ts, _caller())
    calls = [('database1', 'p1'), ('database2', 'p2'), ('database1', 'p1'), ('database2', 'p2'), ('database3', 'p3')]

    results = [
        await _submit(conn, pipeline=_pipeline(project_id=project, instructions=[config]), data=b'x')
        for project, config in calls
    ]

    # ONE engine, THREE controls, three ids; calls 3 and 4 answer with the ids of 1 and 2
    assert len(ts._engines) == 1 and len(ts._task_control) == 3
    tokens = [r['token'] for r in results]
    assert (tokens[2], tokens[3]) == (tokens[0], tokens[1]) and len(set(tokens)) == 3
    assert [r['converged'] for r in results] == ['started', 'started', 'none', 'none', 'started']
    assert {r['engineKey'] for r in results} == set(ts._engines)
    controls = [ts._task_control[token] for token in (tokens[0], tokens[1], tokens[4])]
    assert {c.task for c in controls} == set(ts._engines.values())
    assert len({c.config_hash for c in controls}) == 3
    # Each frame carried ITS control's config: three IGlobal sets for the engine to build (plan 5.3)
    opens = [arguments for _engine, sub, arguments in data_path if sub == 'process']
    assert [o['_caller']['controlId'] for o in opens] == [tokens[0], tokens[1], tokens[0], tokens[1], tokens[4]]
    prompt = controls[0].index_map.to_index('prompt_1')
    assert [o['_caller']['config'][prompt]['instructions'] for o in opens] == [['p1'], ['p2'], ['p1'], ['p2'], ['p3']]
    # Three run-log continua, named by the stable identity, never by the control id (plan 15 item 20)
    continua = [stream_name(c.project_id, c.source, c.run_kind) for c in controls]
    assert continua == ['database1.webhook_1.dev', 'database2.webhook_1.dev', 'database3.webhook_1.dev']
    assert all(c.control_id not in name for c in controls for name in continua)


@pytest.mark.asyncio
async def test_a_spec_without_a_project_id_is_refused_naming_the_field(catalog, engines, deployments, data_path):
    """project_id is required on every spec door (plan 2.2): nothing is minted in its place."""
    ts = _server()
    pipeline = _pipeline()
    del pipeline['project_id']

    with pytest.raises(TaskError) as err:
        await _submit(_conn(ts, _caller()), pipeline=pipeline, data=b'x')

    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'project_id')
    assert ts._task_control == {} and ts._engines == {} and data_path == []


@pytest.mark.asyncio
async def test_a_second_users_identical_spec_is_a_second_control_on_the_same_engine(
    catalog, engines, deployments, data_path
):
    """A sent spec shares by shape: another user's identical spec is a control of their own on the one engine."""
    ts = _server()
    mine = await _submit(_conn(ts, _caller('user-a')), pipeline=_pipeline(), data=b'x')
    theirs = await _submit(_conn(ts, _caller('user-b')), pipeline=_pipeline(), data=b'x')

    assert mine['token'] != theirs['token'] and mine['engineKey'] == theirs['engineKey']
    assert len(ts._engines) == 1 and len(ts._task_control) == 2

    # Isolated, each caller's run is on an engine of their own
    isolated = await _submit(_conn(ts, _caller('user-a')), pipeline=_pipeline(), args=['--isolated'], data=b'x')
    assert isolated['engineKey'] != mine['engineKey'] and len(ts._engines) == 2


@pytest.mark.asyncio
async def test_a_differing_configuration_restarts_the_callers_control_on_the_same_engine(
    catalog, engines, deployments, data_path
):
    """One control per caller and pipe: another configuration goes on it in place, on the one engine."""
    ts = _server()
    conn = _conn(ts, _caller())
    old = await _submit(conn, pipeline=_pipeline())
    new = await _submit(conn, pipeline=_pipeline(instructions=['new']))

    assert old['token'] == new['token'] and old['engineKey'] == new['engineKey']
    assert (old['converged'], new['converged']) == ('started', 'none')
    assert len(ts._engines) == 1 and len(ts._task_control) == 1
    control = ts._task_control[new['token']]
    assert control.live and control.pipeline['components'][1]['config']['instructions'] == ['new']
    # A name call answers with it
    assert (await _submit(conn, name=ADDRESS))['token'] == new['token']


# =============================================================================
# THE PROBE
# =============================================================================


@pytest.mark.asyncio
async def test_the_probe_advertises_process():
    """An SDK checks the probe before submit(); an old server lacks the feature."""
    ts = _server()
    ts._server.account.capabilities = ['oss']
    ts._server.account.get_public_apps = AsyncMock(return_value=[])
    conn = _conn(ts, None)

    response = await conn.on_rrext_public_probe(conn.build_request('rrext_public_probe'))

    assert 'submit' in response['body']['features']


# =============================================================================
# R314: A SESSION REPLACED WHILE THE SUBMIT AWAITS
# =============================================================================


def _replace_session(conn) -> None:
    """What a second `auth` on the connection does: TaskConn._end_session bumps the epoch, on_auth installs the next identity."""
    conn._session_epoch += 1
    conn._account_info = _caller('user-b', dev_team='team-9', teams=('team-9',), org='org-2', developer_id='other')


@pytest.mark.asyncio
async def test_a_session_replaced_while_the_name_resolves_reaches_no_engine_under_the_next_session(
    catalog, engines, deployments, data_path, monkeypatch
):
    """The control was resolved for the first session: neither the team re-check nor ensure_engine (which starts a
    dormant engine) runs under the next one, and no frame is sent. The dormant start itself is pinned by
    test_cmd_data's open test.
    """
    from ai.modules.task.types import SessionChanged

    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    await _submit(conn, name=ADDRESS)
    await _attach(ts, ADDRESS, _caller(), 'task.data')

    after = {'checked': [], 'started': []}
    replaced = {'done': False}
    real_resolve, real_ensure, real_verify = ts.resolve_target, ts.ensure_engine, conn.verify_team_permission

    async def resolved_then_replaced(*args, **kwargs):
        resolution = await real_resolve(*args, **kwargs)
        _replace_session(conn)
        replaced['done'] = True
        return resolution

    async def ensure(c):
        if replaced['done']:
            after['started'].append(c)
        return await real_ensure(c)

    def verify(team_id, perm):
        if replaced['done']:
            after['checked'].append(conn._account_info)
        return real_verify(team_id, perm)

    ts.resolve_target, ts.ensure_engine, conn.verify_team_permission = resolved_then_replaced, ensure, verify
    with pytest.raises(SessionChanged, match='session changed.*submit it again'):
        await _submit(conn, name=ADDRESS, data=b'hello')
    assert after == {'checked': [], 'started': []}
    assert data_path == []


@pytest.mark.asyncio
async def test_a_session_replaced_while_the_frame_runs_keeps_its_caller_and_gets_no_answer(
    catalog, engines, deployments, monkeypatch
):
    """The frame carries the snapshot's caller; the answer is not returned to the next session."""
    from ai.modules.task.types import SessionChanged

    ts = _server()
    deployments.deploy('=team/team-1')
    first = _caller()
    conn = _conn(ts, first)
    callers: List[tuple] = []

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        arguments = request['arguments']
        sub = arguments['subcommand']
        callers.append(
            (sub, arguments['_caller']['userId'], self.binding_caller(arguments['_caller']['correlationId']))
        )
        _replace_session(conn)
        return {'body': {'objects': 1}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    with pytest.raises(SessionChanged, match='session changed'):
        await _submit(conn, name=ADDRESS, data=b'hello')
    assert [(sub, user) for sub, user, _ in callers] == [('process', 'user-a')]
    assert all(binding is first for _, _, binding in callers)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['exception', 'body_error'])
async def test_inline_submit_failing_after_control_stopped_mid_flight_reports_task_stopped(
    catalog, engines, deployments, monkeypatch, mode
):
    """Terminating a control mid-flight during inline submit() on a shared engine surfaces TASK_STOPPED (R06-C04-02-b1)."""
    ts = _server()
    a = await sharing._start(ts, _pipeline(), user='user-a')
    conn = _conn(ts, _caller('user-a'))

    async def fail_after_stop(self, request, **kwargs):
        if request.get('arguments', {}).get('subcommand') == 'release':
            return {'body': {}}
        b = next(c for c in ts._task_control.values() if c is not a)
        assert b.task is a.task
        await ts.stop_task(b.key)
        if mode == 'exception':
            raise RuntimeError('Exception: no_binding: this request names no binding the server knows')
        return {'body': {'error': 'Exception: no_binding: this request names no binding the server knows'}}

    monkeypatch.setattr(TaskEngine, '_send_data', fail_after_stop)
    with pytest.raises(TaskError) as err:
        await _submit(conn, pipeline=_pipeline(project_id='docBrainCopy'), data=b'hello')
    assert err.value.code == TaskError.STOPPED
    assert 'no_binding' not in str(err.value)
    assert a.key in a.task.holds


# =============================================================================
# ENDPOINTS-SCOPED API KEYS (R15-C06-04-b2)
# =============================================================================

_SCOPED_DENIED = 'Command not permitted for an API key with an endpoints scope'


@pytest.mark.asyncio
async def test_endpoints_scoped_key_cannot_submit_pipeline_or_app(
    catalog, engines, deployments, data_path, monkeypatch
):
    """A scoped key cannot enter the sent-pipeline or app-pipe execute path via submit(), even with task.control."""
    ts = _server()
    deployments.deploy('=user/user-a', billing='team-1')

    # Owner starts a live run of a pipeline they sent (on @me, no publication behind it) at the key's address
    owner_conn = _conn(ts, _caller())
    spec_res = await _submit(owner_conn, pipeline=_pipeline())
    assert spec_res['resolved'] == '@me'
    controls_before = set(ts._task_control)
    engines_before = set(ts._engines)

    scoped = _caller(endpoints=[ADDRESS])
    scoped_conn = _conn(ts, scoped)
    on_execute_spy = AsyncMock()
    monkeypatch.setattr(scoped_conn, 'on_execute', on_execute_spy)

    # Full-permission scoped key: pipeline, pipeline+useExisting against the live sent run, and app are all refused
    for payload in (
        {'pipeline': _pipeline(), 'data': b'injected'},
        {'pipeline': _pipeline(), 'useExisting': True, 'data': b'injected'},
        {'app': {'appId': 'acme.app', 'pipe': 'p', 'version': '1'}},
    ):
        with pytest.raises(PermissionError, match=f'^{_SCOPED_DENIED}$') as err:
            await _submit(scoped_conn, **payload)
        assert not isinstance(err.value, TaskError)

    # Empty scope is still a scope; data-only key is also refused by the scope gate (not task.control)
    empty_conn = _conn(ts, _caller(endpoints=[]))
    with pytest.raises(PermissionError, match=f'^{_SCOPED_DENIED}$'):
        await _submit(empty_conn, pipeline=_pipeline())

    data_only = _caller(endpoints=[ADDRESS])
    data_only.organization['teams'] = [{'id': 'team-1', 'name': 'Team-1', 'permissions': ['task.data']}]
    data_only_conn = _conn(ts, data_only)
    with pytest.raises(PermissionError, match=f'^{_SCOPED_DENIED}$'):
        await _submit(data_only_conn, pipeline=_pipeline())

    on_execute_spy.assert_not_awaited()
    assert set(ts._task_control) == controls_before
    assert set(ts._engines) == engines_before
    assert data_path == []

    # An in-scope name still works via submit({name}) on @me (#4551: a scoped key's call by name
    # reaches its user's run there like any other credential's)
    name_res = await _submit(scoped_conn, name=ADDRESS, data=b'hello')
    assert name_res['resolved'] == '@me'
    assert name_res['answer'] == 'ok'


# =============================================================================
# CANCEL BY REQUEST: a submit named by the seq it was sent under (the rrext_process cancel of a one-frame request)
# =============================================================================


@pytest.fixture
def held_submit(monkeypatch) -> SimpleNamespace:
    """
    The engine's data path with a submit's process frame held until a cancel reaches the engine.

    Returns:
        ``sent`` (every frame the engine got: engine, subcommand, arguments), ``arrived`` (set once the process
        frame is at the engine) and ``release`` (lets it answer). A cancel releases it, and the process frame then
        answers as the engine answers a cancelled request: TASK_CANCELLED.
    """
    state = SimpleNamespace(sent=[], arrived=asyncio.Event(), release=asyncio.Event(), cancelled=False)

    async def send(self, request: Dict[str, Any], *, on_send: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        arguments = request['arguments']
        frame_written(on_send)
        state.sent.append((self, arguments['subcommand'], dict(arguments)))
        if arguments['subcommand'] == 'process':
            state.arrived.set()
            await state.release.wait()
            if state.cancelled:
                raise TaskError(TaskError.CANCELLED, 'Pipe 1: the request was cancelled', from_engine=True)
            return {'body': {'objects': 1, 'answer': 'ok'}}
        if arguments['subcommand'] == 'cancel':
            state.cancelled = True
            state.release.set()
            return {'body': {'cancelled': True}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    return state


def _submit_request(conn, **arguments) -> Dict[str, Any]:
    """A submit request as the client sends it, numbered by the connection."""
    return conn.build_request('rrext_submit', arguments=arguments)


async def _cancel_request(conn, seq: Any) -> Dict[str, Any]:
    """The client's cancel of the request it sent under ``seq``: the response body."""
    response = await conn.on_rrext_process(
        conn.build_request('rrext_process', arguments={'subcommand': 'cancel', 'requestSeq': seq})
    )
    return response['body']


def _hold_submit(stage: str, monkeypatch, ts, conn) -> SimpleNamespace:
    """
    Hold a submit at one of its waits before its frame is sent, counting the steps taken after it.

    Args:
        stage: ``resolve`` (a name's resolver), ``spec`` (a sent pipeline's execute), ``engine`` (the engine's
            start) or ``running`` (the engine confirming it runs).
        monkeypatch: pytest's monkeypatch.
        ts: The test's server.
        conn: The connection.

    Returns:
        ``arrived``, ``release`` and ``steps`` (the names of the steps reached, in order).
    """
    held = SimpleNamespace(arrived=asyncio.Event(), release=asyncio.Event(), steps=[])

    async def wait_here(step: str):
        """Record the step; hold it when it is the held one."""
        held.steps.append(step)
        if step == stage:
            held.arrived.set()
            await held.release.wait()

    real_resolve, real_execute = ts.resolve_target, conn.on_execute
    real_engine_for, real_wait_running = cmd_submit.engine_for, cmd_submit.wait_running

    async def resolve(*args, **kwargs):
        """The resolver, after the held wait."""
        await wait_here('resolve')
        return await real_resolve(*args, **kwargs)

    async def execute(*args, **kwargs):
        """The sent pipeline's execute, after the held wait."""
        await wait_here('spec')
        return await real_execute(*args, **kwargs)

    async def engine_for(*args, **kwargs):
        """The engine, after the held wait."""
        await wait_here('engine')
        return await real_engine_for(*args, **kwargs)

    async def wait_running(*args, **kwargs):
        """The engine confirming it runs, after the held wait."""
        await wait_here('running')
        return await real_wait_running(*args, **kwargs)

    ts.resolve_target = resolve
    conn.on_execute = execute
    monkeypatch.setattr(cmd_submit, 'engine_for', engine_for)
    monkeypatch.setattr(cmd_submit, 'wait_running', wait_running)
    return held


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stage, form, steps',
    [
        ('resolve', 'name', ['resolve']),
        ('spec', 'pipeline', ['spec']),
        ('engine', 'name', ['resolve', 'engine']),
        ('running', 'name', ['resolve', 'engine', 'running']),
    ],
)
async def test_a_submit_cancelled_before_its_frame_is_sent_ends_cancelled_with_nothing_sent(
    catalog, engines, deployments, held_submit, monkeypatch, stage, form, steps
):
    """
    A cancel while the submit resolves, executes its spec, starts its engine or waits for it is acknowledged at once.

    The submit stops at the end of that wait and takes no later step; no frame reaches the engine; it answers
    TASK_CANCELLED as an engine-side cancel does; nothing it took is held (in-flight count, binding, table entry);
    and a run this call started stays, as it does when a submit fails.
    """
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    held = _hold_submit(stage, monkeypatch, ts, conn)
    target = {'name': ADDRESS} if form == 'name' else {'pipeline': _pipeline()}
    request = _submit_request(conn, data=b'hello', **target)
    running = asyncio.ensure_future(conn.on_rrext_submit(request))
    await asyncio.wait_for(held.arrived.wait(), 10)

    assert await _cancel_request(conn, request['seq']) == {'cancelled': True}
    assert held_submit.sent == []

    held.release.set()
    with pytest.raises(TaskError) as err:
        await asyncio.wait_for(running, 10)

    assert err.value.code == TaskError.CANCELLED
    assert held.steps == steps and held_submit.sent == []
    assert conn._one_frame_requests == {}
    for control in ts._task_control.values():
        assert control.inflight == 0 and control.live
        assert control.stats.totalCount == 0
        assert control.task is None or control.task._bindings == {}

    # The number is free again: a cancel of it now is refused
    with pytest.raises(PermissionError, match='not running on your control'):
        await _cancel_request(conn, request['seq'])


@pytest.mark.asyncio
async def test_a_submit_cancelled_once_its_frame_is_sent_is_cancelled_by_its_engine(
    catalog, engines, deployments, held_submit
):
    """The cancel goes to the engine the frame went to, under the frame's own id; the submit answers TASK_CANCELLED."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    request = _submit_request(conn, name=ADDRESS, data=b'hello')
    running = asyncio.ensure_future(conn.on_rrext_submit(request))
    await asyncio.wait_for(held_submit.arrived.wait(), 10)

    assert await _cancel_request(conn, request['seq']) == {'cancelled': True}
    with pytest.raises(TaskError) as err:
        await asyncio.wait_for(running, 10)

    assert err.value.code == TaskError.CANCELLED
    (engine, _, processed), (cancelled_on, subcommand, cancelled) = held_submit.sent
    assert subcommand == 'cancel' and cancelled_on is engine
    assert cancelled['_caller']['correlationId'] == processed['correlationId']
    assert 'requestSeq' not in cancelled and 'pipeId' not in cancelled and 'config' not in cancelled['_caller']
    control = await _attach(ts, ADDRESS, _caller(), 'task.data')
    assert (control.stats.totalCount, control.stats.failedCount) == (1, 1)
    assert control.inflight == 0 and engine.binding_control(processed['correlationId']) is None
    assert conn._one_frame_requests == {}


@pytest.mark.asyncio
async def test_a_submit_cancelled_while_its_frame_waits_for_the_channel_is_never_written(
    catalog, engines, deployments, monkeypatch
):
    """
    Past its last server wait, the submit's frame waits in the engine's data path for the channel: it is not sent yet.

    The cancel is acknowledged with nothing forwarded; when the channel frees, the submit stops at the write itself
    (InFlightRequest.sending): nothing is written, it answers TASK_CANCELLED and nothing it took is left held.
    """
    # The engine's real data path: the deployments fixture (through serving) answers every frame without one
    monkeypatch.setattr(TaskEngine, '_send_data', ENGINE_SEND_DATA)
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    held = _hold_submit('running', monkeypatch, ts, conn)
    request = _submit_request(conn, name=ADDRESS, data=b'hello')
    running = asyncio.ensure_future(conn.on_rrext_submit(request))
    await asyncio.wait_for(held.arrived.wait(), 10)

    # The engine the submit runs on, its channel open and its lock held by a dial; the real data path writes on it
    (control,) = ts._task_control.values()
    engine = control.task
    client = SimpleNamespace(dap_request=AsyncMock(), did_fail=lambda _r: False)
    engine._data_client, engine._data_lock = client, await DialingLock.held()
    try:
        held.release.set()
        await asyncio.wait_for(engine._data_lock.reached.wait(), 10)
        assert not conn._one_frame_requests[request['seq']].sent

        assert await _cancel_request(conn, request['seq']) == {'cancelled': True}
        engine._data_lock.release()
        with pytest.raises(TaskError) as err:
            await asyncio.wait_for(running, 10)
    finally:
        engine._data_client = None

    assert err.value.code == TaskError.CANCELLED
    client.dap_request.assert_not_awaited()
    assert conn._one_frame_requests == {}
    assert control.inflight == 0 and engine._bindings == {}
    assert (control.stats.totalCount, control.stats.completedCount, control.stats.failedCount) == (1, 0, 1)


@pytest.mark.asyncio
async def test_a_submits_seq_is_refused_on_another_connection_and_to_another_caller(
    catalog, engines, deployments, held_submit
):
    """The number is the connection's own and its sender's: another connection, or another caller, reaches nothing."""
    ts = _server()
    deployments.deploy('=team/team-1')
    mine = _conn(ts, _caller('user-a'))
    other = _conn(ts, _caller('user-a'))
    request = _submit_request(mine, name=ADDRESS, data=b'hello')
    running = asyncio.ensure_future(mine.on_rrext_submit(request))
    await asyncio.wait_for(held_submit.arrived.wait(), 10)
    try:
        with pytest.raises(PermissionError, match='not running on your control'):
            await _cancel_request(other, request['seq'])
        sender = mine._account_info
        mine._account_info = _caller('user-b')
        try:
            with pytest.raises(PermissionError, match='not running on your control'):
                await _cancel_request(mine, request['seq'])
        finally:
            mine._account_info = sender
        assert [sub for _engine, sub, _args in held_submit.sent] == ['process']
    finally:
        held_submit.release.set()
    assert (await running)['body']['answer'] == 'ok'


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', [False, True])
async def test_a_submits_entry_goes_when_it_ends_on_success_and_on_failure(
    catalog, engines, deployments, monkeypatch, fails
):
    """The number is reachable only while its submit runs: once it has answered, or failed, its cancel is refused."""

    async def send(self, request, *, on_send=None):
        frame_written(on_send)
        if fails:
            raise TaskError(TaskError.INVALID_ARGUMENT, 'the pipeline refused it')
        return {'body': {'answer': 'ok'}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    request = _submit_request(conn, name=ADDRESS, data=b'hello')
    if fails:
        with pytest.raises(TaskError):
            await conn.on_rrext_submit(request)
    else:
        await conn.on_rrext_submit(request)

    assert conn._one_frame_requests == {}
    with pytest.raises(PermissionError, match='not running on your control'):
        await _cancel_request(conn, request['seq'])


@pytest.mark.asyncio
async def test_a_streamed_submit_is_cancelled_before_it_answers_too(
    catalog, engines, deployments, data_path, monkeypatch
):
    """A submit with no data (the SDK streams it through a pipe) is reachable while it resolves; its pipe is the rest."""
    ts = _server()
    deployments.deploy('=team/team-1')
    conn = _conn(ts, _caller())
    held = _hold_submit('resolve', monkeypatch, ts, conn)
    request = _submit_request(conn, name=ADDRESS)
    running = asyncio.ensure_future(conn.on_rrext_submit(request))
    await asyncio.wait_for(held.arrived.wait(), 10)

    assert await _cancel_request(conn, request['seq']) == {'cancelled': True}
    held.release.set()
    with pytest.raises(TaskError) as err:
        await asyncio.wait_for(running, 10)
    assert err.value.code == TaskError.CANCELLED and data_path == []
