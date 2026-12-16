# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the execution tools (`tools/execution.py`):
`run_pipeline`, `run_dropper_pipe`, `send_data`, `terminate`, `send_files`.
"""

import asyncio
import json

import pytest
from mcp.client import Client

from ai.modules.mcp import handlers
from ai.modules.mcp.registry import TaskRegistry
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import execution
from ai.modules.mcp.tools import register_all

from .conftest import FAKE_ADDRESS, FakeEngineClient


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

    assert result == {'ok': True, 'address': fake_engine._token, 'projectId': 'proj-fake', 'source': 'src-fake'}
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
    assert 'run_dropper_pipe' in set(registry.names())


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


# --- a pipeline that fails its object ---------------------------------------

# The close body the engine answers for an object the pipeline failed: a
# normal answer, the object's completion error at the top of the body
FAILED_CLOSE = {
    'objectId': 'obj-1',
    'traceId': 'tr-1',
    'error': {'message': 'node raised: boom', 'code': 5, 'file': 'n.py', 'line': 1, 'function': 'f'},
}


@pytest.mark.asyncio
async def test_run_pipeline_reports_a_failed_object_as_an_error():
    """The run failed inside the pipeline: ok is false and isError is set, and the run is still ended."""
    engine = FakeEngineClient(result=FAILED_CLOSE)
    tasks = TaskRegistry()
    server = handlers.build_mcp_server(lambda: engine, task_registry=tasks)
    async with Client(server) as client:
        reply = await client.call_tool('run_pipeline', {'pipeline': PIPE, 'inputs': 'hello'})

    payload = json.loads(reply.content[0].text)
    assert reply.is_error is True
    assert payload['ok'] is False
    assert payload['error_type'] == 'PipelineFailed'
    assert payload['message'] == 'node raised: boom'
    # Nothing the success shape carries is lost: the address, the close body, the run ended
    assert payload['address'] == engine._token
    assert payload['result'] == FAILED_CLOSE
    assert payload['terminated'] is True
    assert engine.terminated == [engine._token]
    assert tasks.get(engine._token) is None


@pytest.mark.asyncio
async def test_send_data_reports_a_failed_object_as_an_error():
    engine = FakeEngineClient(result={'objectId': 'obj-2', 'error': 'node raised'})
    registry = ToolRegistry()
    execution.register(registry)

    result = await registry.handler('send_data')(engine, TaskRegistry(), {'address': 'tok-1', 'input': 'payload'})

    assert result['ok'] is False
    assert result['error_type'] == 'PipelineFailed'
    assert result['message'] == 'node raised'
    assert result['result'] == {'objectId': 'obj-2', 'error': 'node raised'}


@pytest.mark.asyncio
async def test_an_error_field_inside_the_output_is_data_not_a_failure():
    """Only the close body's own error fails the call; a lane's output may hold a field named error."""
    output = {'objectId': 'obj-3', 'result_types': {'json': 'json'}, 'json': [{'error': 'a value'}]}
    engine = FakeEngineClient(result=output)
    registry = ToolRegistry()
    execution.register(registry)

    result = await registry.handler('send_data')(engine, TaskRegistry(), {'address': 'tok-1', 'input': 'payload'})

    assert result == {'ok': True, 'result': output}
