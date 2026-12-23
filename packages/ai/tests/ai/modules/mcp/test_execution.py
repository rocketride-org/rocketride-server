# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the execution tools (`tools/execution.py`):
`run_pipeline`, `run_dropper_pipe`, `send_data`, `terminate`, `send_files`.
"""

import asyncio

import pytest

from ai.modules.mcp.registry import TaskRegistry
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import execution
from ai.modules.mcp.tools import register_all

from .conftest import FAKE_ADDRESS, FAKE_SOURCE_PROVIDER


# Minimal inline pipeline used everywhere a definition is required — the
# tools are inline-only (no server-side filepath reads by design).
PIPE = {'schema': 2, 'source': 'a', 'components': []}
MCP_ORIGIN = 'http://mcp.test:5565'


@pytest.fixture(autouse=True)
def _bound_mcp_origin():
    """`handle_mcp` binds the server's own origin for every request; the handlers
    under test run outside it, so bind one here (run_dropper_pipe needs it).
    """
    from ai.modules.mcp import identity

    token = identity.MCP_ORIGIN.set(MCP_ORIGIN)
    try:
        yield
    finally:
        identity.MCP_ORIGIN.reset(token)


# --- registration -----------------------------------------------------------


def test_register_all_registers_all_execution_tools():
    registry = ToolRegistry(local_engine=True)

    register_all(registry)

    names = set(registry.names())
    assert {'run_pipeline', 'run_dropper_pipe', 'send_data', 'terminate', 'send_files'} <= names


def test_execution_register_binds_handlers_directly():
    registry = ToolRegistry(local_engine=True)

    execution.register(registry)

    for name in ('run_pipeline', 'run_dropper_pipe', 'send_data', 'terminate', 'send_files'):
        assert registry.handler(name) is not None


def test_the_start_tools_take_a_fractional_ttl():
    """The task server keeps a fractional ttl as a timeout of that length, so the tools declare it a number."""
    registry = ToolRegistry()
    execution.register(registry)
    schemas = {tool.name: tool.input_schema for tool in registry.tools()}

    # A client that enforces the schema must be able to send 0.5
    for name in ('run_pipeline', 'run_dropper_pipe'):
        assert schemas[name]['properties']['ttl']['type'] == 'number', name


# --- run_pipeline ------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_pipeline_requires_pipeline(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.used == []


@pytest.mark.asyncio
async def test_run_pipeline_returns_token_and_registers_it(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE})

    assert result == {
        'ok': True,
        'address': fake_engine._token,
        'reused': False,
        'projectId': 'proj-fake',
        'source': 'src-fake',
    }
    assert fake_engine.used == [{'pipeline': PIPE, 'pipelineTraceLevel': 'summary'}]
    registered = tasks.get(fake_engine._token)
    assert registered is not None
    assert registered['pipeline_ref'] == '<inline>'


@pytest.mark.asyncio
async def test_run_pipeline_with_inline_pipeline_registers_inline_ref(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    pipeline = {'schema': 2, 'source': 'x', 'components': []}

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': pipeline})

    assert result['ok'] is True
    registered = tasks.get(fake_engine._token)
    assert registered['pipeline_ref'] == '<inline>'
    assert fake_engine.used == [{'pipeline': pipeline, 'pipelineTraceLevel': 'summary'}]


@pytest.mark.asyncio
async def test_run_pipeline_forwards_optional_kwargs(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_pipeline')(
        fake_engine,
        tasks,
        {'pipeline': PIPE, 'ttl': 30, 'use_existing': True, 'source': 'src', 'threads': 4},
    )

    assert fake_engine.used == [
        {
            'pipeline': PIPE,
            'ttl': 30,
            'use_existing': True,
            'source': 'src',
            'threads': 4,
            'pipelineTraceLevel': 'summary',
        }
    ]


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_also_sends_and_returns_result(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE, 'inputs': 'hello world'})

    assert result['ok'] is True
    assert result['address'] == fake_engine._token
    assert result['result'] == fake_engine._result
    assert result['projectId'] == 'proj-fake'
    assert result['source'] == 'src-fake'
    assert fake_engine.sent == [{'token': fake_engine._token, 'data': 'hello world', 'objinfo': None, 'mimetype': None}]
    # One-shot run completed synchronously -- the token must not leak in the registry (#1).
    assert tasks.get(fake_engine._token) is None
    # The run it started is terminated: its address would otherwise stay occupied until its ttl.
    assert fake_engine.terminated == [fake_engine._token]
    assert result['terminated'] is True


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_leaves_a_reused_run_running(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    async def reused_use(**kwargs):
        fake_engine.used.append(kwargs)
        return {
            'token': fake_engine._token,
            'address': FAKE_ADDRESS,
            'projectId': 'proj-fake',
            'source': 'src-fake',
            'reused': True,
        }

    fake_engine.use = reused_use

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': PIPE, 'inputs': 'hello world', 'use_existing': True}
    )

    # A run attached with use_existing belongs to whoever started it: never terminated here.
    assert result['result'] == fake_engine._result
    assert fake_engine.terminated == []
    assert 'terminated' not in result


def _shared_use(token, project_id, on_use=None):
    uses = 0

    async def _use(**kwargs):
        nonlocal uses
        uses += 1
        if on_use is not None:
            await on_use(uses, kwargs)
        return {
            'token': token,
            'address': FAKE_ADDRESS,
            'projectId': project_id,
            'source': 'src-fake',
            'provider': FAKE_SOURCE_PROVIDER,
            'reused': uses > 1,
        }

    return _use


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_waits_for_overlapping_caller_before_terminating(fake_engine):
    """When two one-shot calls share a control, the first to finish leaves it alive until the last finishes."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'shared-proj'}
    b_entered_send = asyncio.Event()
    release_b_send = asyncio.Event()

    async def staged_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            await b_entered_send.wait()
        else:
            b_entered_send.set()
            await release_b_send.wait()
        return {'echo': data}

    fake_engine.use = _shared_use(fake_engine._token, 'shared-proj')
    fake_engine.send = staged_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'}))

    res_a = await task_a
    assert res_a['ok'] is True
    assert res_a['result'] == {'echo': 'a'}
    assert 'terminated' not in res_a
    assert fake_engine.terminated == []
    assert tasks.get(fake_engine._token) is not None

    release_b_send.set()
    res_b = await task_b
    assert res_b['ok'] is True
    assert res_b['result'] == {'echo': 'b'}
    assert res_b['terminated'] is True
    assert fake_engine.terminated == [fake_engine._token]
    assert tasks.get(fake_engine._token) is None


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_serializes_terminate_against_inflight_use(fake_engine):
    """A finishing one-shot call waits for an in-flight use() on the same project_id before terminating."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'race-proj'}
    a_in_send = asyncio.Event()
    a_send_done = asyncio.Event()
    b_in_use = asyncio.Event()
    release_b_use = asyncio.Event()
    release_a_send = asyncio.Event()

    async def gate_second_use(uses, _kwargs):
        if uses == 2:
            b_in_use.set()
            await release_b_use.wait()

    async def gated_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            a_in_send.set()
            await release_a_send.wait()
            a_send_done.set()
        return {'echo': data}

    fake_engine.use = _shared_use(fake_engine._token, 'race-proj', on_use=gate_second_use)
    fake_engine.send = gated_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    await a_in_send.wait()
    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'}))
    await b_in_use.wait()

    # A finishes send() while B is still inside use(); A must not terminate yet.
    release_a_send.set()
    await a_send_done.wait()
    assert not task_a.done()
    assert fake_engine.terminated == []

    release_b_use.set()
    res_a, res_b = await asyncio.gather(task_a, task_b)
    assert res_a['ok'] is True and 'terminated' not in res_a
    assert res_b['ok'] is True and res_b['terminated'] is True
    assert fake_engine.terminated == [fake_engine._token]


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_keeps_control_when_long_lived_caller_attaches(fake_engine):
    """A long-lived run_pipeline (no inputs) attaching to a one-shot control prevents termination."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'keep-proj'}
    a_in_send = asyncio.Event()
    release_send = asyncio.Event()

    async def slow_send(token, data, objinfo=None, mimetype=None):
        a_in_send.set()
        await release_send.wait()
        return {'echo': data}

    fake_engine.use = _shared_use(fake_engine._token, 'keep-proj')
    fake_engine.send = slow_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    await a_in_send.wait()
    res_b = await handler(fake_engine, tasks, {'pipeline': pipe})
    assert res_b['ok'] is True and res_b['reused'] is True

    release_send.set()
    res_a = await task_a
    assert res_a['ok'] is True and 'terminated' not in res_a
    assert fake_engine.terminated == []
    assert tasks.get(fake_engine._token) is not None


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_releases_hold_on_starter_send_error(fake_engine):
    """When the starter's send raises while a peer is active, the peer still terminates once done."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'err-proj'}
    b_in_send = asyncio.Event()
    release_b = asyncio.Event()

    async def err_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            await b_in_send.wait()
            raise RuntimeError('boom')
        b_in_send.set()
        await release_b.wait()
        return {'echo': data}

    fake_engine.use = _shared_use('ctrl-err', 'err-proj')
    fake_engine.send = err_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'}))
    with pytest.raises(RuntimeError, match='boom'):
        await task_a
    assert fake_engine.terminated == []

    release_b.set()
    res_b = await task_b
    assert res_b['terminated'] is True
    assert fake_engine.terminated == ['ctrl-err']
    assert tasks.get('ctrl-err') is None


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_terminates_when_last_peer_send_raises(fake_engine):
    """When the starter succeeds first and the last active peer raises in send, the control is terminated."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'last-err-proj'}
    b_in_send = asyncio.Event()
    release_b = asyncio.Event()

    async def err_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            await b_in_send.wait()
            return {'echo': data}
        b_in_send.set()
        await release_b.wait()
        raise RuntimeError('boom')

    fake_engine.use = _shared_use('ctrl-last-err', 'last-err-proj')
    fake_engine.send = err_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'}))
    res_a = await task_a
    assert res_a['ok'] is True and 'terminated' not in res_a
    assert fake_engine.terminated == []

    release_b.set()
    with pytest.raises(RuntimeError, match='boom'):
        await task_b
    assert fake_engine.terminated == ['ctrl-last-err']
    assert tasks.get('ctrl-last-err') is None


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_keeps_control_on_send_timeout(fake_engine):
    """A timed-out send leaves the control alive for the peer and for subsequent one-shot callers."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'to-proj'}
    b_in_send = asyncio.Event()
    release_b = asyncio.Event()

    async def to_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            await b_in_send.wait()
            raise asyncio.TimeoutError
        if data == 'b':
            b_in_send.set()
            await release_b.wait()
        return {'echo': data}

    fake_engine.use = _shared_use('ctrl-to', 'to-proj')
    fake_engine.send = to_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'}))
    res_a = await task_a
    assert res_a['ok'] is False and res_a['error_type'] == 'Timeout'

    release_b.set()
    res_b = await task_b
    assert res_b['ok'] is True and 'terminated' not in res_b

    res_c = await handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'c'})
    assert res_c['ok'] is True and 'terminated' not in res_c
    assert fake_engine.terminated == []
    assert tasks.get('ctrl-to') is not None


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_terminates_owned_run_when_cancelled_in_anyio_scope(fake_engine):
    """Cancellation inside an anyio task group (HTTP disconnect) terminates the run and untracks it."""
    import anyio

    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    in_send = asyncio.Event()
    never = asyncio.Event()
    raised = False

    async def slow_send(token, data, objinfo=None, mimetype=None):
        in_send.set()
        await never.wait()

    async def run():
        nonlocal raised
        try:
            await handler(fake_engine, tasks, {'pipeline': {**PIPE, 'project_id': 'cancel-proj'}, 'inputs': 'hi'})
        except asyncio.CancelledError:
            raised = True
            raise

    fake_engine.use = _shared_use('ctrl-cancel', 'cancel-proj')
    fake_engine.send = slow_send

    async with anyio.create_task_group() as tg:
        tg.start_soon(run)
        await in_send.wait()
        tg.cancel_scope.cancel()

    assert raised is True
    assert fake_engine.terminated == ['ctrl-cancel']
    assert tasks.get('ctrl-cancel') is None
    assert execution._one_shot_runs(tasks).active == {}
    assert execution._one_shot_runs(tasks).owned == set()


@pytest.mark.asyncio
async def test_run_pipeline_with_inputs_cancel_keeps_shared_run_alive_for_peer(fake_engine):
    """Cancelling the starter while an overlapping peer is active leaves the control for the peer to terminate."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'cancel-peer-proj'}
    a_in_send = asyncio.Event()
    b_in_send = asyncio.Event()
    release_b = asyncio.Event()

    async def staged_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            a_in_send.set()
            await asyncio.Event().wait()
        b_in_send.set()
        await release_b.wait()
        return {'echo': data}

    fake_engine.use = _shared_use('ctrl-cancel-peer', 'cancel-peer-proj')
    fake_engine.send = staged_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'}))
    await a_in_send.wait()
    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'}))
    await b_in_send.wait()

    task_a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_a
    assert fake_engine.terminated == []
    assert tasks.get('ctrl-cancel-peer') is not None

    release_b.set()
    res_b = await task_b
    assert res_b['terminated'] is True
    assert fake_engine.terminated == ['ctrl-cancel-peer']
    assert tasks.get('ctrl-cancel-peer') is None


@pytest.mark.asyncio
@pytest.mark.parametrize('reused', [False, True])
async def test_run_pipeline_with_inputs_cancel_during_use_terminates_only_if_owned(fake_engine, reused):
    """Cancellation while use() is in flight terminates the run once use() finishes iff this call started it."""
    import anyio

    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    in_use = asyncio.Event()
    finish_use = asyncio.Event()
    cancelled = False

    async def slow_use(**kwargs):
        in_use.set()
        await finish_use.wait()
        return {
            'token': f'ctrl-use-{reused}',
            'address': FAKE_ADDRESS,
            'projectId': 'use-cancel-proj',
            'source': 'src-fake',
            'provider': FAKE_SOURCE_PROVIDER,
            'reused': reused,
        }

    async def run():
        nonlocal cancelled
        try:
            await handler(fake_engine, tasks, {'pipeline': {**PIPE, 'project_id': 'use-cancel-proj'}, 'inputs': 'hi'})
        except asyncio.CancelledError:
            cancelled = True
            raise

    fake_engine.use = slow_use
    finish_task = None
    async with anyio.create_task_group() as tg:
        tg.start_soon(run)
        await in_use.wait()
        tg.cancel_scope.cancel()
        finish_task = asyncio.get_running_loop().call_soon(finish_use.set)
    assert finish_task is not None
    assert cancelled is True
    assert fake_engine.terminated == ([] if reused else [f'ctrl-use-{reused}'])
    assert tasks.get(f'ctrl-use-{reused}') is None


@pytest.mark.asyncio
async def test_run_pipeline_second_cancel_during_use_cleanup_cancels_use_task(fake_engine):
    """A second native cancel during shielded use() teardown cancels the in-flight use() task."""
    in_use = asyncio.Event()
    use_cancelled = False

    async def slow_use(**kwargs):
        nonlocal use_cancelled
        in_use.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            use_cancelled = True
            raise

    fake_engine.use = slow_use
    runs = execution._one_shot_runs(TaskRegistry())
    task = asyncio.create_task(
        execution._start_or_cleanup_on_cancel(fake_engine, {'pipeline': PIPE, 'inputs': 'hi'}, runs)
    )
    await in_use.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert use_cancelled is False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert use_cancelled is True


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['claimed', 'shared'])
async def test_run_pipeline_cancel_claims_per_request_client_and_leaves_shared_open(fake_engine, mode):
    """One-shot calls claim a per-request client up front and close it after terminate; shared clients stay open."""
    from ai.modules.mcp import identity

    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    in_send = asyncio.Event()
    events = []

    async def slow_send(token, data, objinfo=None, mimetype=None):
        in_send.set()
        await asyncio.Event().wait()

    async def rec_terminate(token):
        events.append(('terminate', token))
        fake_engine.terminated.append(token)

    async def rec_close():
        events.append(('close',))
        fake_engine.close_calls += 1

    fake_engine.use = _shared_use(f'ctrl-{mode}', f'proj-{mode}')
    fake_engine.send = slow_send
    fake_engine.terminate = rec_terminate
    fake_engine.close = rec_close

    bucket = [fake_engine] if mode == 'claimed' else []
    tok = identity.REQUEST_CLIENTS.set(bucket)
    try:
        task = asyncio.create_task(
            handler(fake_engine, tasks, {'pipeline': {**PIPE, 'project_id': f'proj-{mode}'}, 'inputs': 'x'})
        )
        await in_send.wait()
        assert bucket == []
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        identity.REQUEST_CLIENTS.reset(tok)

    assert fake_engine.terminated == [f'ctrl-{mode}']
    if mode == 'claimed':
        assert events == [('terminate', f'ctrl-{mode}'), ('close',)]
    else:
        assert events == [('terminate', f'ctrl-{mode}')]


@pytest.mark.asyncio
async def test_run_pipeline_cancel_bounds_hung_terminate_and_closes_client(fake_engine, monkeypatch):
    """A stalled terminate during cancel cleanup times out, releases the hold, and still closes a claimed client."""
    from ai.modules.mcp import identity

    monkeypatch.setattr(execution, 'CANCEL_CLEANUP_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr(execution, 'CANCEL_CLOSE_TIMEOUT_SECONDS', 1.0)
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    in_send = asyncio.Event()
    in_terminate = asyncio.Event()

    async def slow_send(token, data, objinfo=None, mimetype=None):
        in_send.set()
        await asyncio.Event().wait()

    async def hung_terminate(token):
        in_terminate.set()
        await asyncio.Event().wait()

    fake_engine.use = _shared_use('ctrl-hung', 'proj-hung')
    fake_engine.send = slow_send
    fake_engine.terminate = hung_terminate

    bucket = [fake_engine]
    tok = identity.REQUEST_CLIENTS.set(bucket)
    try:
        task = asyncio.create_task(
            handler(fake_engine, tasks, {'pipeline': {**PIPE, 'project_id': 'proj-hung'}, 'inputs': 'x'})
        )
        await in_send.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)
    finally:
        identity.REQUEST_CLIENTS.reset(tok)

    assert in_terminate.is_set()
    assert bucket == []
    assert fake_engine.close_calls == 1
    assert execution._one_shot_runs(tasks).active == {}


@pytest.mark.asyncio
async def test_cancelled_dropper_terminates_last_held_owned_run(fake_engine, monkeypatch):
    """A cancelled run_dropper_pipe releasing the last hold terminates an owned run and removes it."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    pipe = {**PIPE, 'project_id': 'drop-cancel-proj'}
    a_in_send = asyncio.Event()
    release_a = asyncio.Event()
    drop_in_check = asyncio.Event()

    async def slow_send(token, data, objinfo=None, mimetype=None):
        a_in_send.set()
        await release_a.wait()
        return {'echo': data}

    async def slow_ingress(client, started):
        drop_in_check.set()
        await asyncio.sleep(60)
        return None

    fake_engine.use = _shared_use('ctrl-drop-cancel', 'drop-cancel-proj')
    fake_engine.send = slow_send
    monkeypatch.setattr(execution, '_no_data_ingress', slow_ingress)

    task_a = asyncio.create_task(
        registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'})
    )
    await a_in_send.wait()

    drop_task = asyncio.create_task(registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': pipe}))
    await drop_in_check.wait()

    release_a.set()
    res_a = await task_a
    assert res_a['ok'] is True and 'terminated' not in res_a
    assert fake_engine.terminated == []

    drop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drop_task

    assert fake_engine.terminated == ['ctrl-drop-cancel']
    assert tasks.get('ctrl-drop-cancel') is None


@pytest.mark.asyncio
async def test_run_pipeline_shares_lock_across_flat_and_wrapped_pipeline_forms(fake_engine):
    """Flat and {'pipeline': ...} inputs for the same project_id take the same lifecycle lock."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    flat = {**PIPE, 'project_id': 'shared-wrap-proj'}
    wrapped = {'pipeline': flat}
    assert execution._pipeline_lock_key({'pipeline': flat}) == execution._pipeline_lock_key({'pipeline': wrapped})

    a_in_send = asyncio.Event()
    release_a_send = asyncio.Event()
    b_entered_use = asyncio.Event()
    release_b_use = asyncio.Event()
    use_calls = 0

    async def scripted_use(**kwargs):
        nonlocal use_calls
        use_calls += 1
        reused = use_calls > 1
        if reused:
            b_entered_use.set()
            await release_b_use.wait()
        return {
            'token': 'ctrl-wrap',
            'address': FAKE_ADDRESS,
            'projectId': 'shared-wrap-proj',
            'source': 'src-fake',
            'provider': FAKE_SOURCE_PROVIDER,
            'reused': reused,
        }

    async def scripted_send(token, data, objinfo=None, mimetype=None):
        if data == 'a':
            a_in_send.set()
            await release_a_send.wait()
        return {'echo': data}

    fake_engine.use = scripted_use
    fake_engine.send = scripted_send

    task_a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': flat, 'inputs': 'a'}))
    await a_in_send.wait()

    task_b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': wrapped, 'inputs': 'b'}))
    await b_entered_use.wait()

    release_a_send.set()
    await asyncio.sleep(0.02)
    assert fake_engine.terminated == []

    release_b_use.set()
    res_a, res_b = await asyncio.gather(task_a, task_b)
    assert res_a['ok'] is True and 'terminated' not in res_a
    assert res_b['ok'] is True and res_b['terminated'] is True
    assert fake_engine.terminated == ['ctrl-wrap']


@pytest.mark.asyncio
@pytest.mark.parametrize('failure_mode', ['cancel', 'send_error'])
async def test_failed_auto_stop_retains_ownership_for_next_one_shot_and_clears_for_long_lived(
    fake_engine, failure_mode
):
    """A failed auto-stop keeps ownership and registry tracking so a later one-shot reuse still terminates."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': f'retry-stop-{failure_mode}'}
    token = f'ctrl-retry-{failure_mode}'

    in_send = asyncio.Event()
    fail_terminate = {'on': True}
    fail_send = {'on': failure_mode == 'send_error'}

    async def scripted_send(tok, data, objinfo=None, mimetype=None):
        in_send.set()
        if fail_send['on']:
            raise RuntimeError('send boom')
        if data == 'first':
            await asyncio.Event().wait()
        return {'echo': data}

    async def scripted_terminate(tok):
        if fail_terminate['on']:
            raise ConnectionError('transport dropped')
        fake_engine.terminated.append(tok)

    fake_engine.use = _shared_use(token, pipe['project_id'])
    fake_engine.send = scripted_send
    fake_engine.terminate = scripted_terminate

    first = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'first', 'ttl': 0}))
    await in_send.wait()
    if failure_mode == 'cancel':
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    else:
        with pytest.raises(RuntimeError, match='send boom'):
            await first

    assert fake_engine.terminated == []
    assert tasks.get(token) is not None
    assert token in execution._one_shot_runs(tasks).owned

    fail_send['on'] = False
    fail_terminate['on'] = False
    second = await handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'second', 'ttl': 0})
    assert second['ok'] is True
    assert second['reused'] is True
    assert second['terminated'] is True
    assert fake_engine.terminated == [token]
    assert tasks.get(token) is None
    assert token not in execution._one_shot_runs(tasks).owned


@pytest.mark.asyncio
async def test_failed_auto_stop_ownership_clears_when_long_lived_caller_reuses(fake_engine):
    """A long-lived attachment after a failed auto-stop clears pending one-shot ownership."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'adopt-after-fail'}
    token = 'ctrl-adopt-after-fail'

    fail_terminate = {'on': True}

    async def scripted_terminate(tok):
        if fail_terminate['on']:
            raise ConnectionError('transport dropped')
        fake_engine.terminated.append(tok)

    fake_engine.use = _shared_use(token, pipe['project_id'])
    fake_engine.terminate = scripted_terminate

    first = await handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a', 'ttl': 0})
    assert first['terminated'] is False
    assert token in execution._one_shot_runs(tasks).owned
    assert tasks.get(token) is not None

    fail_terminate['on'] = False
    attached = await handler(fake_engine, tasks, {'pipeline': pipe})
    assert attached['ok'] is True and attached['reused'] is True
    assert token not in execution._one_shot_runs(tasks).owned

    later = await handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'})
    assert later['ok'] is True and 'terminated' not in later
    assert fake_engine.terminated == []


@pytest.mark.asyncio
async def test_failed_auto_stop_ownership_ends_when_a_new_run_takes_the_address(fake_engine):
    """A run whose auto-stop failed stops being owned once a new control id runs at its address."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'owned-bound'}
    fail_terminate = {'on': True}
    current = {'token': 'ctrl-old'}

    async def scripted_terminate(tok):
        if fail_terminate['on']:
            raise ConnectionError('transport dropped')
        fake_engine.terminated.append(tok)

    async def fresh_use(**kwargs):
        return {
            'token': current['token'],
            'address': FAKE_ADDRESS,
            'projectId': 'owned-bound',
            'source': 'src-fake',
            'provider': FAKE_SOURCE_PROVIDER,
            'reused': False,
        }

    fake_engine.use = fresh_use
    fake_engine.terminate = scripted_terminate
    runs = execution._one_shot_runs(tasks)

    first = await handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a', 'ttl': 0})
    assert first['terminated'] is False
    assert runs.owned == {'ctrl-old'}

    # The old run expired on its own; the engine starts a new control at the same address
    current['token'] = 'ctrl-new'
    fail_terminate['on'] = False
    second = await handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b', 'ttl': 0})
    assert second['terminated'] is True
    assert fake_engine.terminated == ['ctrl-new']
    assert runs.owned == set()
    assert runs._owned_at == {} and runs._address_of == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('b_attaches', [False, True])
async def test_cancel_cleanup_past_the_lock_budget_still_settles_the_owned_run(fake_engine, monkeypatch, b_attaches):
    """A cancelled owner that cannot get the lock in time hands its hold off instead of dropping its termination.

    B holds the project lock in a slow use() when A is cancelled. If B's start fails,
    the run A started is terminated once B lets go of the lock, and A's claimed client
    is closed only after that. If B attaches, the run stays up for B, and B's own
    one-shot call ends it.
    """
    from ai.modules.mcp import identity

    monkeypatch.setattr(execution, 'CANCEL_CLEANUP_TIMEOUT_SECONDS', 0.05)
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    pipe = {**PIPE, 'project_id': 'deferred-cleanup'}
    token = 'ctrl-deferred'
    a_in_send = asyncio.Event()
    b_in_use = asyncio.Event()
    release_b = asyncio.Event()
    events = []

    async def on_use(uses, kwargs):
        if uses == 2:
            b_in_use.set()
            await release_b.wait()
            if not b_attaches:
                raise RuntimeError('B could not start')

    async def scripted_send(tok, data, objinfo=None, mimetype=None):
        if data == 'a':
            a_in_send.set()
            await asyncio.Event().wait()
        return {'echo': data}

    async def rec_terminate(tok):
        events.append(('terminate', tok))
        fake_engine.terminated.append(tok)

    async def rec_close():
        events.append(('close',))
        fake_engine.close_calls += 1

    fake_engine.use = _shared_use(token, pipe['project_id'], on_use=on_use)
    fake_engine.send = scripted_send
    fake_engine.terminate = rec_terminate
    fake_engine.close = rec_close
    runs = execution._one_shot_runs(tasks)

    bucket = [fake_engine]
    tok = identity.REQUEST_CLIENTS.set(bucket)
    try:
        a = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a', 'ttl': 0}))
        await a_in_send.wait()
    finally:
        identity.REQUEST_CLIENTS.reset(tok)
    # B runs on the shared client (nothing to claim)
    b = asyncio.create_task(handler(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b', 'ttl': 0}))
    await b_in_use.wait()

    a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(a, timeout=2.0)
    # A gave up on the lock, but its hold and its claimed client went to the deferred cleanup
    assert fake_engine.terminated == []
    assert fake_engine.close_calls == 0
    assert runs.active == {token: 1}

    release_b.set()
    if b_attaches:
        result = await asyncio.wait_for(b, timeout=2.0)
        assert result['reused'] is True and result['terminated'] is True
    else:
        with pytest.raises(RuntimeError, match='B could not start'):
            await asyncio.wait_for(b, timeout=2.0)
    for _ in range(50):
        if not execution._DEFERRED_CLEANUPS:
            break
        await asyncio.sleep(0.01)

    assert not execution._DEFERRED_CLEANUPS
    assert fake_engine.terminated == [token]
    if b_attaches:
        # B's own last release ends the run; A's client closes when its hand-off settles
        assert sorted(events) == [('close',), ('terminate', token)]
    else:
        # The deferred cleanup terminates on A's client, then closes it
        assert events == [('terminate', token), ('close',)]
    assert runs.active == {} and runs.owned == set()
    assert tasks.get(token) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('reused', [False, True])
async def test_run_dropper_pipe_cancel_during_use_terminates_only_if_owned(fake_engine, reused):
    """Cancelling run_dropper_pipe while use() is in flight terminates a newly started run only."""
    import anyio

    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_dropper_pipe')
    in_use = asyncio.Event()
    finish_use = asyncio.Event()
    cancelled = False

    async def slow_use(**kwargs):
        in_use.set()
        await finish_use.wait()
        return {
            'token': f'ctrl-drop-use-{reused}',
            'address': FAKE_ADDRESS,
            'projectId': 'drop-use-cancel',
            'source': 'src-fake',
            'provider': FAKE_SOURCE_PROVIDER,
            'reused': reused,
        }

    async def run():
        nonlocal cancelled
        try:
            await handler(fake_engine, tasks, {'pipeline': {**PIPE, 'project_id': 'drop-use-cancel'}})
        except asyncio.CancelledError:
            cancelled = True
            raise

    fake_engine.use = slow_use
    async with anyio.create_task_group() as tg:
        tg.start_soon(run)
        await in_use.wait()
        tg.cancel_scope.cancel()
        asyncio.get_running_loop().call_soon(finish_use.set)

    assert cancelled is True
    assert fake_engine.terminated == ([] if reused else [f'ctrl-drop-use-{reused}'])
    assert tasks.get(f'ctrl-drop-use-{reused}') is None


@pytest.mark.asyncio
@pytest.mark.parametrize('stalled_logout', [False, True])
async def test_claim_request_client_initiates_detach_when_logout_stalls_past_close_timeout(monkeypatch, stalled_logout):
    """Claimed WsEngineClient.close() initiates transport detach for both prompt and stalled deauth."""
    from ai.modules.mcp import identity
    from ai.modules.mcp.engine import WsEngineClient
    from rocketride.mixins.connection import ConnectionMixin

    monkeypatch.setattr(execution, 'CANCEL_CLOSE_TIMEOUT_SECONDS', 0.05)

    class _FakeTransport:
        def __init__(self):
            self.connected = True
            self.disconnect_calls = 0
            self.drained = asyncio.Event()
            self._drain_task = None

        def is_connected(self):
            return self.connected

        def disconnect(self):
            self.disconnect_calls += 1

            async def _drain():
                await asyncio.sleep(0)
                self.connected = False
                self.drained.set()

            if self._drain_task is None or self._drain_task.done():
                self._drain_task = asyncio.create_task(_drain())
            return self._drain_task

    class _FakeSDK(ConnectionMixin):
        def __init__(self, transport):
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = {'ok': True}
            self._reconnect_timer = None
            self._detach_requests = 0

        def _next_seq(self):
            return 1

        async def request(self, req, timeout=None):
            if stalled_logout:
                await asyncio.Event().wait()
            return {'success': True}

    transport = _FakeTransport()
    sdk = _FakeSDK(transport)
    ws_client = WsEngineClient(uri='http://localhost:5565', auth='key')
    ws_client._client = sdk
    ws_client._connected = True

    bucket = [ws_client]
    tok = identity.REQUEST_CLIENTS.set(bucket)
    try:
        async with execution._claim_request_client(ws_client):
            assert bucket == []
    finally:
        identity.REQUEST_CLIENTS.reset(tok)

    assert ws_client._connected is False
    assert transport.disconnect_calls == 1
    assert sdk._desired_state == 'detached'
    await asyncio.wait_for(transport.drained.wait(), timeout=1.0)
    assert transport.connected is False


@pytest.mark.asyncio
async def test_run_dropper_pipe_attaching_to_one_shot_keeps_control_and_nonce(fake_engine):
    """A run_dropper_pipe attaching while a one-shot call is sending keeps the control and upload nonce alive."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    pipe = {**PIPE, 'project_id': 'drop-proj'}
    a_in_send = asyncio.Event()
    release_a = asyncio.Event()

    async def slow_send(token, data, objinfo=None, mimetype=None):
        a_in_send.set()
        await release_a.wait()
        return {'echo': data}

    fake_engine.use = _shared_use('ctrl-drop', 'drop-proj')
    fake_engine.send = slow_send

    task_a = asyncio.create_task(
        registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'a'})
    )
    await a_in_send.wait()

    drop_res = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': pipe})
    assert drop_res['ok'] is True and drop_res['reused'] is True
    nonce = drop_res['upload_url'].rsplit('/', 1)[1]

    release_a.set()
    res_a = await task_a
    assert res_a['ok'] is True and 'terminated' not in res_a
    assert fake_engine.terminated == []
    assert tasks.get('ctrl-drop') is not None
    assert tasks.consume_upload_nonce(nonce) is not None


@pytest.mark.asyncio
async def test_run_dropper_pipe_refusal_keeps_control_when_one_shot_attached(fake_engine):
    """Refusing run_dropper_pipe does not terminate a control an overlapping one-shot caller attached to."""
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    pipe = {**PIPE, 'project_id': 'drop-refuse-proj'}
    in_get_service = asyncio.Event()
    release_get_service = asyncio.Event()
    b_in_send = asyncio.Event()
    release_b = asyncio.Event()
    base_use = _shared_use('ctrl-drop-ref', 'drop-refuse-proj')

    async def non_data_use(**kwargs):
        return {**(await base_use(**kwargs)), 'provider': 'rocketride.ocr'}

    orig_get_service = fake_engine.get_service

    async def gated_get_service(provider):
        in_get_service.set()
        await release_get_service.wait()
        return await orig_get_service(provider)

    async def slow_send(token, data, objinfo=None, mimetype=None):
        b_in_send.set()
        await release_b.wait()
        return {'echo': data}

    fake_engine.use = non_data_use
    fake_engine.get_service = gated_get_service
    fake_engine.send = slow_send

    drop_task = asyncio.create_task(registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': pipe}))
    await in_get_service.wait()

    one_shot = asyncio.create_task(
        registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': pipe, 'inputs': 'b'})
    )
    await b_in_send.wait()

    release_get_service.set()
    drop_res = await drop_task
    assert drop_res['ok'] is False and drop_res['error_type'] == 'BadRequest'
    assert fake_engine.terminated == []

    release_b.set()
    res_b = await one_shot
    assert res_b['terminated'] is True
    assert fake_engine.terminated == ['ctrl-drop-ref']
    assert tasks.get('ctrl-drop-ref') is None


@pytest.mark.asyncio
async def test_run_pipeline_isolates_locks_by_caller_and_rejects_missing_pipeline_early(fake_engine):
    """Distinct callers do not serialize on the same project_id, and missing pipeline returns without locking."""
    from ai.modules.mcp import identity

    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('run_pipeline')
    a_in_use = asyncio.Event()
    release_a = asyncio.Event()

    async def per_caller_use(**kwargs):
        caller = identity.CALLER_AUTH.get()
        if caller == 'caller-a':
            a_in_use.set()
            await release_a.wait()
        return {
            'token': f'ctrl-{caller}',
            'address': f'addr-{caller}',
            'projectId': 'proj-fake',
            'source': 'src-fake',
            'reused': False,
        }

    async def _call_as(caller, args):
        tok = identity.CALLER_AUTH.set(caller)
        try:
            return await handler(fake_engine, tasks, args)
        finally:
            identity.CALLER_AUTH.reset(tok)

    fake_engine.use = per_caller_use

    task_a = asyncio.create_task(_call_as('caller-a', {'pipeline': PIPE}))
    await a_in_use.wait()

    res_b = await _call_as('caller-b', {'pipeline': PIPE})
    assert res_b['ok'] is True and res_b['address'] == 'ctrl-caller-b'

    res_bad = await _call_as('caller-a', {})
    assert res_bad['ok'] is False and res_bad['error_type'] == 'BadRequest'

    release_a.set()
    res_a = await task_a
    assert res_a['ok'] is True and res_a['address'] == 'ctrl-caller-a'


@pytest.mark.asyncio
async def test_run_pipeline_without_inputs_does_not_call_send(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE})

    assert 'result' not in result
    assert fake_engine.sent == []
    assert fake_engine.terminated == []
    # No inputs -> long-lived run -- the token stays registered for later monitor/send_data/terminate calls.
    assert tasks.get(fake_engine._token) is not None


# --- send_data ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_data_requires_token(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_data')(fake_engine, tasks, {'input': 'x'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.sent == []


@pytest.mark.asyncio
async def test_send_data_requires_input(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_data')(fake_engine, tasks, {'address': 'tok-1'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.sent == []


@pytest.mark.asyncio
async def test_send_data_returns_result(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_data')(fake_engine, tasks, {'address': 'tok-1', 'input': 'payload'})

    assert result == {'ok': True, 'result': fake_engine._result}
    assert fake_engine.sent == [{'token': 'tok-1', 'data': 'payload', 'objinfo': None, 'mimetype': None}]


@pytest.mark.asyncio
async def test_send_data_accepts_the_data_alias(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_data')(fake_engine, tasks, {'address': 'tok-2', 'data': 'payload2'})

    assert result['ok'] is True
    assert fake_engine.sent == [{'token': 'tok-2', 'data': 'payload2', 'objinfo': None, 'mimetype': None}]


@pytest.mark.asyncio
async def test_send_data_times_out(fake_engine, monkeypatch):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    async def _hang(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(fake_engine, 'send', _hang)
    # Shrink the budget so asyncio.wait_for itself produces the timeout —
    # proving the seam call is actually wrapped, not just that a raised
    # TimeoutError is converted.
    monkeypatch.setattr(execution, 'DEFAULT_TIMEOUT_SECONDS', 0.01)

    result = await registry.handler('send_data')(fake_engine, tasks, {'address': 'tok-1', 'input': 'payload'})

    assert result['ok'] is False
    assert result['error_type'] == 'Timeout'


# --- terminate -----------------------------------------------------------


@pytest.mark.asyncio
async def test_terminate_requires_token(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('terminate')(fake_engine, tasks, {})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.terminated == []


@pytest.mark.asyncio
async def test_terminate_calls_seam_and_removes_from_registry(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    tasks.add('tok-1', instance='c1', pipeline_ref='p.pipe')

    result = await registry.handler('terminate')(fake_engine, tasks, {'address': 'tok-1'})

    assert result == {'ok': True, 'terminated': 'tok-1'}
    assert fake_engine.terminated == ['tok-1']
    assert tasks.get('tok-1') is None


# --- send_files ------------------------------------------------------------
# Local-engine-only; the deployed-engine refusal is covered in test_local_engine.py.


@pytest.mark.asyncio
async def test_send_files_requires_token(fake_engine):
    registry = ToolRegistry(local_engine=True)
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_files')(fake_engine, tasks, {'files': ['/tmp/a.pdf']})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.sent_files == []


@pytest.mark.asyncio
async def test_send_files_rejects_empty_files(fake_engine):
    registry = ToolRegistry(local_engine=True)
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_files')(fake_engine, tasks, {'address': 'tok-1', 'files': []})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.sent_files == []


@pytest.mark.asyncio
async def test_send_files_calls_seam_with_files_then_token_order(fake_engine):
    """Footgun: SDK arg order is (files, token) -- token second, not first."""
    registry = ToolRegistry(local_engine=True)
    execution.register(registry)
    tasks = TaskRegistry()
    files = ['/tmp/a.pdf', '/tmp/b.pdf']

    result = await registry.handler('send_files')(fake_engine, tasks, {'address': 'tok-1', 'files': files})

    assert result == {'ok': True, 'result': {'uploaded': 2}}
    assert fake_engine.sent_files == [{'files': files, 'token': 'tok-1'}]


# --- run_dropper_pipe --------------------------------------------------------


def test_register_all_includes_run_dropper_pipe():
    registry = ToolRegistry()
    register_all(registry)
    tool = next(tool for tool in registry.tools() if tool.name == 'run_dropper_pipe')
    assert 'file parts only' in tool.description


@pytest.mark.asyncio
async def test_run_dropper_pipe_requires_pipeline(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.used == []


@pytest.mark.asyncio
async def test_run_dropper_pipe_returns_the_address_and_a_credential_free_upload_url(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['ok'] is True
    assert result['address'] == fake_engine._token
    # The upload door is the MCP module's own route (plan 3.7): the only
    # URL-carried value is a one-time nonce minted in the task tracker and
    # bound to this task. No credential ever rides a URL (access logs,
    # Referer, history) and the address does not ride this one either.
    # ...and the link names THIS MCP server (the only holder of the nonce), not
    # the engine the tool talked to
    prefix = f'{MCP_ORIGIN}/mcp/upload/'
    assert not result['upload_url'].startswith(fake_engine.base_url)
    assert result['upload_url'].startswith(prefix)
    nonce = result['upload_url'][len(prefix) :]
    assert nonce and '/' not in nonce and '?' not in result['upload_url']
    assert tasks.consume_upload_nonce(nonce) == {
        'token': FAKE_ADDRESS,
        'instance': fake_engine._token,
        'caller_auth': None,
    }
    # The dropper UI is the shell app's deep link (plan 3.6): the address, no credential
    # ...and the deep link names the PIPE (the address), not the run
    assert result['dropper_url'] == f'{fake_engine.base_url}/?appid=rocketride.playground&pipe={FAKE_ADDRESS}'
    assert 'auth=' not in result['dropper_url']
    assert result['projectId'] == 'proj-fake'
    assert result['source'] == 'src-fake'
    # address tracked so monitor/terminate work against it
    assert tasks.get(fake_engine._token) is not None


@pytest.mark.asyncio
async def test_run_dropper_pipe_binds_the_nonce_to_the_calling_identity(fake_engine):
    """The nonce carries the credential the tool call ran under (identity.CALLER_AUTH),
    which is what the upload route forwards the bytes with.
    """
    from ai.modules.mcp import identity

    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    token = identity.CALLER_AUTH.set('rr_caller_key')
    try:
        result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})
    finally:
        identity.CALLER_AUTH.reset(token)

    nonce = result['upload_url'].rsplit('/', 1)[1]
    assert tasks.consume_upload_nonce(nonce) == {
        'token': FAKE_ADDRESS,
        'instance': fake_engine._token,
        'caller_auth': 'rr_caller_key',
    }
    # one-time: a second redemption answers nothing
    assert tasks.consume_upload_nonce(nonce) is None


@pytest.mark.asyncio
async def test_run_dropper_pipe_forwards_kwargs_and_never_inline_sends(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_dropper_pipe')(
        fake_engine,
        tasks,
        {'pipeline': PIPE, 'ttl': 30, 'use_existing': True, 'source': 'src', 'threads': 4, 'inputs': 'ignored'},
    )

    # `inputs` is NOT forwarded and NO send() happens -- this tool never inline-sends.
    assert fake_engine.used == [
        {
            'pipeline': PIPE,
            'ttl': 30,
            'use_existing': True,
            'source': 'src',
            'threads': 4,
            'pipelineTraceLevel': 'summary',
        }
    ]
    assert fake_engine.sent == []


# --- pipelineTraceLevel passthrough --------------------------------------


@pytest.mark.asyncio
async def test_run_pipeline_forwards_pipeline_trace_level(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE, 'pipelineTraceLevel': 'full'})

    assert fake_engine.used == [{'pipeline': PIPE, 'pipelineTraceLevel': 'full'}]


@pytest.mark.asyncio
async def test_run_dropper_pipe_forwards_pipeline_trace_level(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE, 'pipelineTraceLevel': 'summary'})

    assert fake_engine.used == [{'pipeline': PIPE, 'pipelineTraceLevel': 'summary'}]


@pytest.mark.asyncio
async def test_run_pipeline_missing_token_is_bad_request(fake_engine, monkeypatch):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    async def _no_token(**kwargs):
        return {}

    monkeypatch.setattr(fake_engine, 'use', _no_token)

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'


# --- projectId/source and trace level defaults ---


@pytest.mark.asyncio
async def test_run_pipeline_returns_project_id_and_source(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['projectId'] == 'proj-fake'
    assert result['source'] == 'src-fake'


@pytest.mark.asyncio
async def test_run_pipeline_defaults_trace_level_to_summary(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE})

    assert fake_engine.used[0]['pipelineTraceLevel'] == 'summary'


@pytest.mark.asyncio
async def test_run_pipeline_explicit_none_wins(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE, 'pipelineTraceLevel': 'none'})

    assert fake_engine.used[0]['pipelineTraceLevel'] == 'none'


@pytest.mark.asyncio
async def test_run_dropper_pipe_returns_project_id_and_source(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['projectId'] == 'proj-fake'
    assert result['source'] == 'src-fake'


@pytest.mark.asyncio
async def test_run_dropper_pipe_defaults_trace_level_to_summary(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert fake_engine.used[0]['pipelineTraceLevel'] == 'summary'


@pytest.mark.asyncio
async def test_run_dropper_pipe_explicit_none_wins(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE, 'pipelineTraceLevel': 'none'})

    assert fake_engine.used[0]['pipelineTraceLevel'] == 'none'


@pytest.mark.asyncio
async def test_run_pipeline_initial_send_timeout_keeps_token_registered(fake_engine, monkeypatch):
    """The initial-send Timeout envelope must carry the token in its hint and
    leave the token registered so the caller can recover the still-running task.
    """
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    async def _hang(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(fake_engine, 'send', _hang)
    monkeypatch.setattr(execution, 'DEFAULT_TIMEOUT_SECONDS', 0.01)

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': {'schema': 2, 'components': []}, 'inputs': 'hello'}
    )

    assert result['ok'] is False
    assert result['error_type'] == 'Timeout'
    assert fake_engine._token in result['hint']
    assert tasks.get(fake_engine._token) is not None


@pytest.mark.asyncio
async def test_run_pipeline_use_timeout_registers_no_token(fake_engine, monkeypatch):
    """The use() timeout branch: distinct envelope, and no token registered
    (unlike the initial-send branch, there is no token to recover yet).
    """
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    async def _hang(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(fake_engine, 'use', _hang)
    monkeypatch.setattr(execution, 'DEFAULT_TIMEOUT_SECONDS', 0.01)

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': {'schema': 2, 'components': []}})

    assert result['ok'] is False
    assert result['error_type'] == 'Timeout'
    assert 'start the task' in result['message']
    assert tasks.list() == []


# --- send_files: a refused upload ------------------------------------------


def _upload_row(filepath, error=None):
    """One per-file row of ``RocketRideClient.send_files``: ``complete``, or ``error`` with the reason."""
    row = {
        'action': 'complete' if error is None else 'error',
        'filepath': filepath,
        'bytes_sent': 0 if error else 3,
        'file_size': 3,
        'upload_time': 0.01,
        'result': None if error else {'objectId': 'obj-1'},
    }
    if error is not None:
        row['error'] = error
    return row


@pytest.mark.asyncio
async def test_send_files_reports_a_refused_upload_as_a_failure(fake_engine):
    """The SDK reports a refused file in its row, not by raising: the call fails with the server's reason."""
    rows = [_upload_row('/tmp/a.pdf', error='Task acme.proj.src is not running')]

    async def _refused(files, token):
        return rows

    fake_engine.send_files = _refused
    registry = ToolRegistry(local_engine=True)
    execution.register(registry)

    result = await registry.handler('send_files')(
        fake_engine, TaskRegistry(), {'address': 'tok-1', 'files': ['/tmp/a.pdf']}
    )

    assert result['ok'] is False
    assert result['error_type'] == 'UploadFailed'
    assert '/tmp/a.pdf: Task acme.proj.src is not running' in result['message']
    # The per-file rows still reach the caller
    assert result['result'] == rows


@pytest.mark.asyncio
async def test_send_files_names_only_the_files_that_were_refused(fake_engine):
    rows = [_upload_row('/tmp/a.pdf'), _upload_row('/tmp/b.pdf', error='refused')]

    async def _partly_refused(files, token):
        return rows

    fake_engine.send_files = _partly_refused
    registry = ToolRegistry(local_engine=True)
    execution.register(registry)

    result = await registry.handler('send_files')(
        fake_engine, TaskRegistry(), {'address': 'tok-1', 'files': ['/tmp/a.pdf', '/tmp/b.pdf']}
    )

    assert result['ok'] is False
    assert '1 of 2' in result['message']
    assert '/tmp/b.pdf: refused' in result['message']
    assert '/tmp/a.pdf' not in result['message']


@pytest.mark.asyncio
async def test_send_files_with_every_file_uploaded_is_ok(fake_engine):
    rows = [_upload_row('/tmp/a.pdf'), _upload_row('/tmp/b.pdf')]

    async def _uploaded(files, token):
        return rows

    fake_engine.send_files = _uploaded
    registry = ToolRegistry(local_engine=True)
    execution.register(registry)

    result = await registry.handler('send_files')(
        fake_engine, TaskRegistry(), {'address': 'tok-1', 'files': ['/tmp/a.pdf', '/tmp/b.pdf']}
    )

    assert result == {'ok': True, 'result': rows}


# --- run_dropper_pipe: a pipeline that takes no data -------------------------


def _answering_use(fake_engine, **answer):
    """Make ``fake_engine.use`` answer the default identity with ``answer`` laid over it."""

    async def _use(**kwargs):
        fake_engine.used.append(kwargs)
        return {
            'token': fake_engine._token,
            'address': FAKE_ADDRESS,
            'projectId': 'proj-fake',
            'source': 'src-fake',
            'provider': FAKE_SOURCE_PROVIDER,
            'reused': False,
            **answer,
        }

    fake_engine.use = _use


@pytest.mark.asyncio
async def test_run_dropper_pipe_refuses_a_source_that_drives_itself_and_ends_the_run(fake_engine):
    """A scan source (the default for a service that declares no sourceKind) never takes an upload."""
    _answering_use(fake_engine, provider='rocketride.ocr')
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert 'ocr' in result['message']
    assert 'upload_url' not in result
    # The run this call started is ended, and nothing is tracked for it
    assert fake_engine.terminated == [fake_engine._token]
    assert tasks.list() == []


@pytest.mark.asyncio
async def test_run_dropper_pipe_refuses_a_source_entered_by_tool_calls(fake_engine):
    """A Tools endpoint transfers no data: its requests are tool calls."""
    fake_engine._service_defs['rocketride.tools'] = {
        'classType': ['source', 'tools'],
        'sourceKind': 'request',
        'invoke': {'tool': {}},
    }
    _answering_use(fake_engine, provider='rocketride.tools')
    registry = ToolRegistry()
    execution.register(registry)

    result = await registry.handler('run_dropper_pipe')(fake_engine, TaskRegistry(), {'pipeline': PIPE})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.terminated == [fake_engine._token]


@pytest.mark.asyncio
async def test_run_dropper_pipe_leaves_a_reused_run_it_refuses_running(fake_engine):
    """A run the call attached to belongs to whoever started it: refused, never terminated here."""
    _answering_use(fake_engine, provider='rocketride.ocr', reused=True)
    registry = ToolRegistry()
    execution.register(registry)

    result = await registry.handler('run_dropper_pipe')(fake_engine, TaskRegistry(), {'pipeline': PIPE})

    assert result['ok'] is False
    assert fake_engine.terminated == []


# --- run_dropper_pipe: every upload-link slot is taken -----------------------


def _full_link_slots(monkeypatch) -> TaskRegistry:
    """A tracker whose one upload-link slot another run already holds live."""
    from ai.modules.mcp import registry as registry_mod

    # One slot, taken by another run's live link, so the next run's link is refused
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 1)
    tasks = TaskRegistry()
    tasks.add('other.proj.src', instance='other-run')
    tasks.issue_upload_nonce('other.proj.src', None)
    return tasks


@pytest.mark.asyncio
async def test_run_dropper_pipe_ends_the_run_it_started_when_no_upload_link_can_be_issued(fake_engine, monkeypatch):
    """The link is refused after the start: the run this call started is ended and untracked, not left to its ttl."""
    from ai.modules.mcp.registry import UploadLinksFull

    tasks = _full_link_slots(monkeypatch)
    registry = ToolRegistry()
    execution.register(registry)

    with pytest.raises(UploadLinksFull):
        await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert fake_engine.terminated == [fake_engine._token]
    assert tasks.get(fake_engine._token) is None
    # The run holding the slot is untouched
    assert tasks.get('other-run') is not None


@pytest.mark.asyncio
async def test_run_dropper_pipe_leaves_a_reused_run_running_when_no_upload_link_can_be_issued(fake_engine, monkeypatch):
    """A run the call attached to belongs to whoever started it: the link is refused, the run is never terminated."""
    from ai.modules.mcp.registry import UploadLinksFull

    _answering_use(fake_engine, reused=True)
    tasks = _full_link_slots(monkeypatch)
    registry = ToolRegistry()
    execution.register(registry)

    with pytest.raises(UploadLinksFull):
        await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert fake_engine.terminated == []
    assert tasks.get(fake_engine._token) is not None


@pytest.mark.asyncio
async def test_run_dropper_pipe_ends_the_run_it_started_when_the_caller_is_at_its_own_link_cap(
    fake_engine, monkeypatch
):
    """One caller past its share of the link slots: refused like a full server, and the run it started is ended."""
    from ai.modules.mcp import identity
    from ai.modules.mcp import registry as registry_mod
    from ai.modules.mcp.registry import UploadLinksFull

    # The caller already holds its one slot on another run; the server has plenty more
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS_PER_CALLER', 1, raising=False)
    tasks = TaskRegistry()
    tasks.add('other.proj.src', instance='other-run')
    tasks.issue_upload_nonce('other.proj.src', 'rr_caller')
    registry = ToolRegistry()
    execution.register(registry)

    # The same caller's next run gets no link
    token = identity.CALLER_AUTH.set('rr_caller')
    try:
        with pytest.raises(UploadLinksFull):
            await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})
    finally:
        identity.CALLER_AUTH.reset(token)

    # The run it started is ended and untracked; the caller's held run is untouched
    assert fake_engine.terminated == [fake_engine._token]
    assert tasks.get(fake_engine._token) is None
    assert tasks.get('other-run') is not None


@pytest.mark.asyncio
async def test_run_dropper_pipe_refuses_a_caller_at_its_share_the_live_link_of_a_run_it_attaches_to(
    fake_engine, monkeypatch
):
    """A caller taking over the live link of a run it attached to (reused) counts it against its own share."""
    from ai.modules.mcp import identity
    from ai.modules.mcp import registry as registry_mod
    from ai.modules.mcp.registry import UploadLinksFull

    # Caller B already holds its one slot on another run; the server has plenty more
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS_PER_CALLER', 1, raising=False)
    tasks = TaskRegistry()
    tasks.add('other.proj.src', instance='other-run')
    tasks.issue_upload_nonce('other.proj.src', 'rr_b')
    registry = ToolRegistry()
    execution.register(registry)

    async def _call_as(caller):
        token = identity.CALLER_AUTH.set(caller)
        try:
            return await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})
        finally:
            identity.CALLER_AUTH.reset(token)

    # Caller A starts a run and holds its link
    _answering_use(fake_engine, token='run-1', address='a.proj.src')
    assert (await _call_as('rr_a'))['ok'] is True

    # Caller B attaches to that live run: its link would be B's second, so it is refused and the run left running
    _answering_use(fake_engine, token='run-1', address='a.proj.src', reused=True)
    with pytest.raises(UploadLinksFull, match='1 runs'):
        await _call_as('rr_b')
    assert fake_engine.terminated == []

    # The run's link is still counted as A's: A's next run is past A's share
    tasks.add('c.proj.src', instance='run-3')
    with pytest.raises(UploadLinksFull):
        tasks.issue_upload_nonce('c.proj.src', 'rr_a')


@pytest.mark.asyncio
async def test_run_dropper_pipe_frees_a_runs_link_slot_at_the_runs_own_ttl(fake_engine, monkeypatch):
    """A run started with a short ttl has ended by that ttl: its link slot goes to the next run then, not 15 minutes on."""
    from ai.modules.mcp import registry as registry_mod

    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 1)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    # A run with a 5 second ttl takes the one slot
    _answering_use(fake_engine, token='run-1', address='a.proj.src')
    first = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE, 'ttl': 5})
    assert first['ok'] is True

    # Past that ttl another run gets a link
    clock[0] += 6
    _answering_use(fake_engine, token='run-2', address='b.proj.src')
    try:
        second = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})
    except registry_mod.UploadLinksFull as refused:
        pytest.fail(f'the slot of a run past its ttl was still held: {refused}')
    assert second['ok'] is True


# --- use_existing: the run answering is another pipeline ---------------------


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['run_pipeline', 'run_dropper_pipe'])
async def test_a_start_tool_refuses_an_attach_to_a_different_pipeline(fake_engine, tool):
    """use_existing attached to a live run of another configuration: the caller's pipeline would not run."""
    _answering_use(fake_engine, reused=True, ignored=['pipeline'])
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler(tool)(
        fake_engine, tasks, {'pipeline': PIPE, 'inputs': 'hello', 'use_existing': True}
    )

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert FAKE_ADDRESS in result['message']
    # The server compares the pipeline and its roots, so the message names both
    assert 'different configuration (pipeline or roots)' in result['message']
    assert 'use_existing attached to it' in result['message']
    # Without use_existing the call puts the pipeline on the caller's own run in place: no run beside it
    assert 'without use_existing' in result['hint'] and 'in place' in result['hint']
    assert 'beside' not in result['hint'] and '--isolated' not in result['hint'] + result['message']
    # Nothing is sent into the other pipeline, and the run it attached to keeps running
    assert fake_engine.sent == []
    assert fake_engine.terminated == []
    assert tasks.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['run_pipeline', 'run_dropper_pipe'])
async def test_a_start_tool_refuses_when_a_debug_run_answers_a_call_without_use_existing(fake_engine, tool):
    """No use_existing: the caller's debug run (the builder's Play) answered as it runs, so the pipeline did not run.

    Such a run answers every call of the caller's for the pipeline until it is
    stopped, so the advice is to stop it, never to call again the same way.
    """
    _answering_use(fake_engine, reused=True, ignored=['pipeline'])
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler(tool)(fake_engine, tasks, {'pipeline': PIPE, 'inputs': 'hello'})

    assert result['ok'] is False and result['error_type'] == 'BadRequest'
    assert FAKE_ADDRESS in result['message'] and 'debug run' in result['message']
    assert 'use_existing' not in result['message'] + result['hint']
    assert 'terminate' in result['hint']
    assert 'beside' not in result['hint'] and '--isolated' not in result['hint'] + result['message']
    assert fake_engine.sent == [] and fake_engine.terminated == [] and tasks.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['run_pipeline', 'run_dropper_pipe'])
@pytest.mark.parametrize('reused', [False, True])
async def test_a_start_tool_says_whether_it_started_or_reused_the_run(fake_engine, tool, reused):
    _answering_use(fake_engine, reused=reused)
    registry = ToolRegistry()
    execution.register(registry)

    result = await registry.handler(tool)(fake_engine, TaskRegistry(), {'pipeline': PIPE})

    assert result['ok'] is True
    assert result.get('reused') is reused
