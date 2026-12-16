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


# Minimal inline pipeline used everywhere a definition is required — the
# tools are inline-only (no server-side filepath reads by design).
PIPE = {'source': 'a', 'components': []}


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

    assert result == {'ok': True, 'task_token': fake_engine._token, 'projectId': 'proj-fake', 'source': 'src-fake'}
    assert fake_engine.used == [{'pipeline': PIPE, 'pipelineTraceLevel': 'summary'}]
    registered = tasks.get(fake_engine._token)
    assert registered is not None
    assert registered['pipeline_ref'] == '<inline>'


@pytest.mark.asyncio
async def test_run_pipeline_with_inline_pipeline_registers_inline_ref(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    pipeline = {'source': 'x', 'components': []}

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
    assert result['task_token'] == fake_engine._token
    assert result['result'] == fake_engine._result
    assert result['projectId'] == 'proj-fake'
    assert result['source'] == 'src-fake'
    assert fake_engine.sent == [{'token': fake_engine._token, 'data': 'hello world', 'objinfo': None, 'mimetype': None}]
    # One-shot run completed synchronously -- the token must not leak in the registry (#1).
    assert tasks.get(fake_engine._token) is None


@pytest.mark.asyncio
async def test_run_pipeline_without_inputs_does_not_call_send(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': PIPE})

    assert 'result' not in result
    assert fake_engine.sent == []
    # No inputs -> long-lived run -- the token stays registered for later monitor/send_data/terminate calls.
    assert tasks.get(fake_engine._token) is not None


# --- chat pipelines: the input goes to the questions lane (#3934) ----------

# A chat pipeline: the chat source's questions lane feeds the LLM, the only lane read from the source
CHAT_PIPE = {
    'source': 'chat_1',
    'components': [
        {'id': 'chat_1', 'provider': 'chat'},
        {'id': 'llm_1', 'provider': 'llm_openai', 'input': [{'lane': 'questions', 'from': 'chat_1'}]},
        {'id': 'response_1', 'provider': 'response', 'input': [{'lane': 'answers', 'from': 'llm_1'}]},
    ],
}

# A webhook source feeds text and questions: which one a plain input is meant for is the caller's call
MIXED_PIPE = {
    'source': 'webhook_1',
    'components': [
        {'id': 'webhook_1', 'provider': 'webhook'},
        {'id': 'parse_1', 'provider': 'parse', 'input': [{'lane': 'text', 'from': 'webhook_1'}]},
        {'id': 'llm_1', 'provider': 'llm_openai', 'input': [{'lane': 'questions', 'from': 'webhook_1'}]},
    ],
}


def _sent_question(sent):
    """The question text of a send, checked to be a Question on the questions lane."""
    import json

    assert sent['mimetype'] == execution.QUESTION_MIMETYPE
    body = json.loads(sent['data'])
    return [q['text'] for q in body['questions']]


@pytest.mark.asyncio
async def test_run_pipeline_sends_a_chat_pipelines_input_as_a_question(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': CHAT_PIPE, 'inputs': 'What is RocketRide?'}
    )

    assert result['ok'] is True
    assert result['input_type'] == 'question'
    assert len(fake_engine.sent) == 1
    assert _sent_question(fake_engine.sent[0]) == ['What is RocketRide?']


@pytest.mark.asyncio
async def test_run_pipeline_sends_raw_data_when_the_source_feeds_other_lanes_too(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': MIXED_PIPE, 'inputs': 'hi'})

    assert result['input_type'] == 'data'
    assert fake_engine.sent == [{'token': fake_engine._token, 'data': 'hi', 'objinfo': None, 'mimetype': None}]


@pytest.mark.asyncio
@pytest.mark.parametrize('pipeline', [MIXED_PIPE, PIPE])
async def test_run_pipeline_input_type_question_wins(fake_engine, pipeline):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': pipeline, 'inputs': 'ask', 'input_type': 'question'}
    )

    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[0]) == ['ask']


@pytest.mark.asyncio
async def test_run_pipeline_input_type_data_sends_a_chat_pipelines_input_raw(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': CHAT_PIPE, 'inputs': 'raw', 'input_type': 'data'}
    )

    assert result['input_type'] == 'data'
    assert fake_engine.sent[0]['mimetype'] is None


@pytest.mark.asyncio
async def test_run_pipeline_refuses_a_bad_input_type_before_starting_a_task(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': CHAT_PIPE, 'inputs': 'x', 'input_type': 'chat'}
    )

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.used == [] and fake_engine.sent == []


@pytest.mark.asyncio
async def test_send_data_to_a_chat_task_sends_a_question(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    started = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': CHAT_PIPE})

    result = await registry.handler('send_data')(
        fake_engine, tasks, {'task_token': started['task_token'], 'input': 'And then?'}
    )

    assert result['ok'] is True
    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[0]) == ['And then?']


@pytest.mark.asyncio
async def test_send_data_to_an_unknown_task_sends_data_unless_asked(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    handler = registry.handler('send_data')

    assert (await handler(fake_engine, tasks, {'task_token': 'other', 'input': 'a'}))['input_type'] == 'data'
    assert fake_engine.sent[0]['mimetype'] is None

    result = await handler(fake_engine, tasks, {'task_token': 'other', 'input': 'b', 'input_type': 'question'})
    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[1]) == ['b']


@pytest.mark.asyncio
async def test_no_output_says_a_chat_question_was_sent_as_data(fake_engine):
    # The reason sits in the reply, not only in the server log
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    fake_engine._result = {'name': 'x', 'objectId': 'o'}

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': CHAT_PIPE, 'inputs': 'q', 'input_type': 'data'}
    )

    assert 'no output' in result['note']
    assert 'input_type "question"' in result['note']


@pytest.mark.asyncio
async def test_an_answer_carries_no_note(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    fake_engine._result = {'answers': ['RocketRide is ...'], 'result_types': {'answers': 'answers'}}

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': CHAT_PIPE, 'inputs': 'q'})

    assert result['result']['answers'] == ['RocketRide is ...']
    assert 'note' not in result


@pytest.mark.asyncio
async def test_run_pipeline_reads_the_lanes_of_the_source_the_caller_selects(fake_engine):
    # The SDK writes the source argument over the definition's: the lanes are the selected source's
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    pipe = {
        'source': 'chat_1',
        'components': CHAT_PIPE['components'] + MIXED_PIPE['components'],
    }

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': pipe, 'source': 'webhook_1', 'inputs': 'raw text'}
    )

    assert result['input_type'] == 'data'
    assert fake_engine.sent[0]['data'] == 'raw text' and fake_engine.sent[0]['mimetype'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', ['run_pipeline', 'send_data'])
@pytest.mark.parametrize('value', ['', None])
async def test_an_empty_or_null_input_type_is_refused_not_taken_as_auto(fake_engine, tool, value):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    args = {'pipeline': CHAT_PIPE, 'inputs': 'x'} if tool == 'run_pipeline' else {'task_token': 't', 'input': 'x'}

    result = await registry.handler(tool)(fake_engine, tasks, {**args, 'input_type': value})

    assert result['ok'] is False and result['error_type'] == 'BadRequest'
    assert fake_engine.used == [] and fake_engine.sent == [] and fake_engine.get_task_pipeline_calls == []


@pytest.mark.asyncio
async def test_send_data_keeps_asking_questions_after_the_tasks_entry_is_evicted(fake_engine, monkeypatch):
    from ai.modules.mcp import registry as registry_mod

    monkeypatch.setattr(registry_mod, 'MAX_TASKS', 2)
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    started = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': CHAT_PIPE})
    token = started['task_token']
    tasks.add('later-1', pipeline_ref='<inline>')
    tasks.add('later-2', pipeline_ref='<inline>')
    assert tasks.get(token) is None  # evicted

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': token, 'input': 'Still there?'})

    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[0]) == ['Still there?']


@pytest.mark.asyncio
async def test_send_data_after_a_one_shot_run_still_asks_questions(fake_engine):
    # run_pipeline drops a one-shot run's entry, but the engine task can still take input
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    started = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': CHAT_PIPE, 'inputs': 'first'})
    token = started['task_token']
    assert tasks.get(token) is None

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': token, 'input': 'second'})

    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[1]) == ['second']


@pytest.mark.asyncio
async def test_a_reused_task_is_routed_by_the_pipeline_it_runs_not_the_one_passed(fake_engine):
    # The engine hands back a running task and ignores the submitted definition
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    fake_engine.reuse = True
    fake_engine.task_pipelines[fake_engine._token] = MIXED_PIPE

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': CHAT_PIPE, 'use_existing': True, 'inputs': 'hello'}
    )

    assert result['input_type'] == 'data'
    assert fake_engine.sent[0]['mimetype'] is None
    assert tasks.source_lanes(result['task_token']) == ['questions', 'text']


@pytest.mark.asyncio
async def test_a_reused_task_keeps_the_lanes_recorded_when_it_started(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': CHAT_PIPE})
    fake_engine.reuse = True

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': MIXED_PIPE, 'use_existing': True, 'inputs': 'again'}
    )

    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[0]) == ['again']
    assert fake_engine.get_task_pipeline_calls == []  # recorded: no engine lookup


@pytest.mark.asyncio
async def test_use_existing_that_starts_a_new_task_is_routed_by_the_definition(fake_engine):
    # No task was running: the engine launched the submitted pipeline and says reused=False
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_pipeline')(
        fake_engine, tasks, {'pipeline': CHAT_PIPE, 'use_existing': True, 'inputs': 'hello'}
    )

    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[0]) == ['hello']
    assert fake_engine.get_task_pipeline_calls == []


@pytest.mark.asyncio
async def test_send_data_recovers_routing_dropped_at_the_route_limit(fake_engine, monkeypatch):
    from ai.modules.mcp import registry as registry_mod

    monkeypatch.setattr(registry_mod, 'MAX_ROUTES', 1)
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    started = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': CHAT_PIPE})
    token = started['task_token']
    tasks.add('later', source_lanes=['text'])
    assert tasks.source_lanes(token) is None  # dropped at the limit
    fake_engine.task_pipelines[token] = CHAT_PIPE

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': token, 'input': 'Still there?'})

    assert result['input_type'] == 'question'
    assert _sent_question(fake_engine.sent[0]) == ['Still there?']
    assert fake_engine.get_task_pipeline_calls == [token]


@pytest.mark.asyncio
async def test_send_data_sends_data_when_the_pipeline_cannot_be_read(fake_engine):
    # No task.monitor permission, say: routing falls back to raw data and the send still goes
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    fake_engine.task_pipelines['other'] = PermissionError('task.monitor')

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': 'other', 'input': 'x'})

    assert result['ok'] is True and result['input_type'] == 'data'


def test_source_lanes_reads_the_lanes_fed_from_the_source():
    assert execution._source_lanes(CHAT_PIPE, None) == ['questions']
    assert execution._source_lanes(MIXED_PIPE, None) == ['questions', 'text']
    # The engine's source id stands in when the definition names none
    assert execution._source_lanes({'components': CHAT_PIPE['components']}, 'chat_1') == ['questions']
    # Unknown, not "reads nothing"
    assert execution._source_lanes(PIPE, None) is None
    assert execution._source_lanes({'source': 'a', 'components': 'bad'}, None) is None
    # The caller's source wins over the definition's, as the SDK applies it
    assert execution._source_lanes(MIXED_PIPE, 'src-fake', 'chat_1') is None
    assert execution._source_lanes({**MIXED_PIPE, 'source': 'other'}, None, 'webhook_1') == ['questions', 'text']
    # A definition wrapped as {'pipeline': {...}} is read as the SDK runs it
    assert execution._source_lanes({'pipeline': CHAT_PIPE}, None) == ['questions']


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

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': 'tok-1'})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    assert fake_engine.sent == []


@pytest.mark.asyncio
async def test_send_data_returns_result(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': 'tok-1', 'input': 'payload'})

    assert result == {'ok': True, 'input_type': 'data', 'result': fake_engine._result}
    assert fake_engine.sent == [{'token': 'tok-1', 'data': 'payload', 'objinfo': None, 'mimetype': None}]


@pytest.mark.asyncio
async def test_send_data_accepts_token_and_data_aliases(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('send_data')(fake_engine, tasks, {'token': 'tok-2', 'data': 'payload2'})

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

    result = await registry.handler('send_data')(fake_engine, tasks, {'task_token': 'tok-1', 'input': 'payload'})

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
    tasks.add('tok-1', pipeline_ref='p.pipe')

    result = await registry.handler('terminate')(fake_engine, tasks, {'task_token': 'tok-1'})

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

    result = await registry.handler('send_files')(fake_engine, tasks, {'task_token': 'tok-1', 'files': []})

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

    result = await registry.handler('send_files')(fake_engine, tasks, {'task_token': 'tok-1', 'files': files})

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
async def test_run_dropper_pipe_returns_self_contained_upload_url(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()

    result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['ok'] is True
    assert result['task_token'] == fake_engine._token
    # pk_ only: /task/data resolves the task from the public key, and the tk_
    # control token must never ride in a URL (access logs, Referer, history).
    assert result['upload_url'] == (f'{fake_engine.base_url}/task/data?auth={fake_engine._public_token}')
    assert fake_engine._token not in result['upload_url']
    assert result['dropper_url'] == (f'{fake_engine.base_url}/dropper?auth={fake_engine._public_token}')
    assert result['projectId'] == 'proj-fake'
    assert result['source'] == 'src-fake'
    # token tracked so monitor/terminate work against it
    assert tasks.get(fake_engine._token) is not None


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


@pytest.mark.asyncio
async def test_run_dropper_pipe_bad_request_when_engine_omits_public_token(fake_engine):
    registry = ToolRegistry()
    execution.register(registry)
    tasks = TaskRegistry()
    fake_engine._public_token = None  # simulate an engine response missing publicToken

    result = await registry.handler('run_dropper_pipe')(fake_engine, tasks, {'pipeline': PIPE})

    assert result['ok'] is False
    assert result['error_type'] == 'BadRequest'
    # no null-keyed task leaked into the registry
    assert tasks.get(None) is None
    # the already-started task is torn down, not orphaned until its ttl
    assert fake_engine.terminated == ['tok-1']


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
        fake_engine, tasks, {'pipeline': {'components': []}, 'inputs': 'hello'}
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

    result = await registry.handler('run_pipeline')(fake_engine, tasks, {'pipeline': {'components': []}})

    assert result['ok'] is False
    assert result['error_type'] == 'Timeout'
    assert 'start the task' in result['message']
    assert tasks.list() == []
