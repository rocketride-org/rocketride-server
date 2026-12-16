# Copyright 2026 Aparavi Software AG. MIT License.
"""Token-based execution tools: `run_pipeline`, `run_dropper_pipe`, `send_data`,
`terminate`, `send_files`.

Token-based execution, no sessions: `use()` returns a task token -- the
single run identity -- and the server-owned `TaskRegistry` (`registry.py`)
tracks `{token -> metadata}` since the SDK keeps none of its own. One-shot
runs let the token expire via `ttl`; long-lived runs keep the token and call
`send_data` repeatedly (`use_existing`). `terminate` tears the task down and
is also the stop-runaway-task path.

Server-imposed timeout: neither the SDK's `use()` nor `send()` has a
wall-clock timeout unless the client itself is built with a
`request_timeout` -- a slow/wedged engine connection would otherwise hang a
tool call indefinitely. Every blocking seam call in this module is wrapped
in `asyncio.wait_for(..., timeout=DEFAULT_TIMEOUT_SECONDS)`. A bare
`asyncio.TimeoutError` is caught locally rather than left to propagate to
`errors.normalize_error`: that normalizer treats the `TimeoutError` type name
as a hard, non-self-correctable failure (`HARD_EXC_NAMES`) and raises
`HardError`, which surfaces as an MCP tool error -- appropriate for a lost
connection, but not for "this one call happened to run long." Timing out a
single `send`/`use` doesn't mean the task itself is dead (it may still be
running engine-side), so we report it as a structured, self-correctable
`{ok: False, error_type: 'Timeout', ...}` result instead, using a distinct
error_type ('Timeout', not 'TimeoutError') so it never collides with the
normalizer's hard-failure set.
"""

import asyncio
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from ..apps import DROPPER_URI
from ..errors import _bad, _timeout
from ..tooling import ToolHints, ToolRegistry

# Default wall-clock budget for a single blocking `use`/`send`/`terminate`/
# `send_files` seam call. Chosen as a generous-but-bounded default for
# document-processing pipelines; not user-configurable in v1.
DEFAULT_TIMEOUT_SECONDS = 120

# Reading a running task's pipeline to route its input: short, as the input waits on it
_LANES_LOOKUP_TIMEOUT_SECONDS = 10

_OPTIONAL_USE_KWARGS = ('ttl', 'use_existing', 'source', 'threads', 'pipelineTraceLevel')

# The MIME type that routes an input to the source's ``questions`` lane, as
# ``client.chat()`` sends it. Plain text sent without it lands on the raw
# lane, which a chat pipeline never reads.
QUESTION_MIMETYPE = 'application/rocketride-question'

_INPUT_TYPE_SCHEMA = {
    'type': 'string',
    'enum': ['auto', 'question', 'data'],
    'description': (
        'How to send the input. "question" wraps the text as a chat question (the questions lane, as a chat '
        'source feeds it); "data" sends it as raw data. "auto" (default) sends a question when the questions '
        'lane is the only lane the pipeline reads from its source, and data otherwise'
    ),
}

_RUN_PIPELINE_SCHEMA = {
    'type': 'object',
    'properties': {
        'pipeline': {'type': 'object', 'description': 'Inline pipeline definition'},
        'inputs': {
            'type': 'string',
            'description': 'Data to send to the pipeline immediately after starting it. For a chat pipeline '
            '(a chat source feeding an LLM), the question text, e.g. "What is RocketRide?"',
        },
        'input_type': _INPUT_TYPE_SCHEMA,
        'ttl': {'type': 'integer', 'description': 'Task time-to-live in seconds; 0 = no timeout'},
        'use_existing': {'type': 'boolean', 'description': 'Reuse an existing task instead of starting a new one'},
        'source': {'type': 'string', 'description': 'Optional source label forwarded to use()'},
        'threads': {'type': 'integer', 'description': 'Optional thread count forwarded to use()'},
        'pipelineTraceLevel': {
            'type': 'string',
            'enum': ['none', 'metadata', 'summary', 'full'],
            'description': 'Capture the per-node trace stream at this detail level (default "summary" — required for log_traces/log_trace to have content; pass "none" to disable)',
        },
    },
    'required': ['pipeline'],
}

_RUN_DROPPER_PIPE_SCHEMA = {
    'type': 'object',
    'properties': {
        'pipeline': {'type': 'object', 'description': 'Inline pipeline definition'},
        'ttl': {'type': 'integer', 'description': 'Task time-to-live in seconds; 0 = no timeout'},
        'use_existing': {'type': 'boolean', 'description': 'Reuse an existing task instead of starting a new one'},
        'source': {'type': 'string', 'description': 'Optional source label forwarded to use()'},
        'threads': {'type': 'integer', 'description': 'Optional thread count forwarded to use()'},
        'pipelineTraceLevel': {
            'type': 'string',
            'enum': ['none', 'metadata', 'summary', 'full'],
            'description': 'Capture the per-node trace stream at this detail level (default "summary" — required for log_traces/log_trace to have content; pass "none" to disable)',
        },
    },
    'required': ['pipeline'],
}

_SEND_DATA_SCHEMA = {
    'type': 'object',
    'properties': {
        'task_token': {'type': 'string', 'description': 'Task token returned by run_pipeline'},
        'input': {'type': 'string', 'description': 'Data to send to the running task'},
        'input_type': _INPUT_TYPE_SCHEMA,
    },
    'required': ['task_token', 'input'],
}

_TERMINATE_SCHEMA = {
    'type': 'object',
    'properties': {
        'task_token': {'type': 'string', 'description': 'Task token returned by run_pipeline'},
    },
    'required': ['task_token'],
}

_SEND_FILES_SCHEMA = {
    'type': 'object',
    'properties': {
        'task_token': {'type': 'string', 'description': 'Task token returned by run_pipeline'},
        'files': {
            'type': 'array',
            'items': {'type': 'string'},
            'minItems': 1,
            'description': "Paths on the engine host's local filesystem to upload to the running task",
        },
    },
    'required': ['task_token', 'files'],
}


def _source_lanes(pipeline: Any, source: Any, selected: Any = None) -> Optional[List[str]]:
    """The lanes the pipeline's components read from its source component, sorted.

    Read from the inline definition: each component's ``input`` entries name
    a ``lane`` and the component it comes ``from``. The source is the one the
    task runs: ``selected`` (the caller's ``source`` argument, which the SDK
    writes over the definition's), else the definition's, else ``source``
    (the engine's). Returns None when the definition does not say (no source
    id, no components that read it), so the caller can tell "unknown" from
    "reads nothing".
    """
    # The SDK accepts a definition wrapped as {'pipeline': {...}} and runs the inner one
    if isinstance(pipeline, dict) and isinstance(pipeline.get('pipeline'), dict):
        pipeline = pipeline['pipeline']
    if not isinstance(pipeline, dict):
        return None
    source = selected or pipeline.get('source') or source
    components = pipeline.get('components')
    if not isinstance(source, str) or not isinstance(components, list):
        return None
    lanes = set()
    for component in components:
        inputs = component.get('input') if isinstance(component, dict) else None
        for entry in inputs if isinstance(inputs, list) else ():
            if isinstance(entry, dict) and entry.get('from') == source and isinstance(entry.get('lane'), str):
                lanes.add(entry['lane'])
    return sorted(lanes) or None


def _input_type(args: Dict[str, Any], source_lanes: Optional[List[str]]) -> Any:
    """Resolve ``input_type`` to ``'question'`` or ``'data'``, or return an error envelope for a bad value."""
    # Only an absent input_type defaults: an empty, null or other unknown value is refused
    requested = args.get('input_type', 'auto')
    if requested not in ('auto', 'question', 'data'):
        return _bad(f'input_type must be auto, question or data, not {requested!r}', 'omit it to choose automatically')
    if requested != 'auto':
        return requested
    return 'question' if source_lanes == ['questions'] else 'data'


async def _task_lanes(client, tasks, token: str) -> Optional[List[str]]:
    """The lanes a running task reads from its source: as recorded, else read from the pipeline it runs.

    The engine keeps each task's pipeline, so a task this process never
    recorded (one reused through ``use_existing``, one whose routing was
    dropped at ``MAX_ROUTES``, one started elsewhere) is routed by the
    pipeline it actually runs. A lookup that fails (no ``task.monitor``
    permission, an unknown token, a slow engine) leaves the lanes unknown,
    so ``auto`` sends raw data, as it did before lanes were tracked.
    """
    lanes = tasks.source_lanes(token)
    if lanes is not None:
        return lanes
    try:
        pipeline = await asyncio.wait_for(client.get_task_pipeline(token), timeout=_LANES_LOOKUP_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - routing falls back to raw data; the send itself reports a real failure
        return None
    lanes = _source_lanes(pipeline, None)
    if lanes is not None:
        tasks.remember_source_lanes(token, lanes)
    return lanes


async def _send_input(client, token: str, text: Any, input_type: str):
    """Send one input to a running task: a question on the questions lane, or raw data."""
    if input_type != 'question':
        return await client.send(token, text)
    if not isinstance(text, str):
        raise ValueError('a question must be text')
    from rocketride.schema import Question  # deferred import; SDK on the engine env

    question = Question()
    question.addQuestion(text)
    return await client.send(
        token,
        question.model_dump_json(),
        objinfo={'name': 'Question'},
        mimetype=QUESTION_MIMETYPE,
    )


def _no_output_note(result: Any, input_type: str, source_lanes: Optional[List[str]]) -> Optional[str]:
    """A sentence for the reply when the pipeline gave nothing back, saying why when the lanes tell.

    The engine adds ``result_types`` when any lane returned data for the
    input; without it the caller would see only an empty result, and the
    reason (a chat question sent as raw data) only in the server log.
    """
    if not isinstance(result, dict) or result.get('result_types'):
        return None
    note = 'The pipeline returned no output for this input.'
    if input_type == 'data' and source_lanes and 'questions' in source_lanes:
        note += (
            ' It was sent as raw data, and the pipeline reads the questions lane from its source: '
            'pass input_type "question" to send it as a chat question.'
        )
    elif source_lanes:
        note += f' The pipeline reads these lanes from its source: {", ".join(source_lanes)}.'
    return note


async def _start_task(client, args: Dict[str, Any], tool_name: str):
    """Shared start path for `run_pipeline` / `run_dropper_pipe`: input check,
    use() kwargs (incl. the `pipelineTraceLevel: 'summary'` default), and the
    wait_for-wrapped engine call. Returns ``(started, None)`` on success or
    ``(None, error_envelope)`` — keeping the default trace level and the
    timeout contract in one place so a change can't land in one copy only.
    """
    # Inline-only by design: a server-side filepath read would let any MCP
    # caller read files off the server's disk. Pipelines are small JSON — the
    # MCP client reads local files itself and sends the definition inline.
    pipeline = args.get('pipeline')
    if not pipeline:
        return None, _bad('pipeline is required', 'pass an inline pipeline object')

    kwargs: Dict[str, Any] = {'pipeline': pipeline}
    for key in _OPTIONAL_USE_KWARGS:
        if args.get(key) is not None:
            kwargs[key] = args[key]

    kwargs.setdefault('pipelineTraceLevel', 'summary')

    try:
        started = await asyncio.wait_for(client.use(**kwargs), timeout=DEFAULT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return None, _timeout(
            f'{tool_name} timed out waiting for the engine to start the task',
            'the task may still be starting; call monitor once a task_token is known, or retry',
        )
    return started or {}, None


async def _run_pipeline(client, tasks, args: Dict[str, Any]) -> dict:
    # Refuse a bad input_type before the task starts, so it is not left running
    bad = _input_type(args, None)
    if isinstance(bad, dict):
        return bad

    started, err = await _start_task(client, args, 'run_pipeline')
    if err:
        return err

    token = started.get('token')
    if not token:
        return _bad(
            'engine did not return a task token',
            'the pipeline may have failed to start, or the engine response was malformed',
        )
    # The lanes it reads from its source, so send_data can pick the same input type later.
    # A task the engine reused runs its own pipeline, not this definition: read its lanes from
    # that. A use_existing call the engine answered with a new task runs this definition.
    if args.get('use_existing') and started.get('reused'):
        source_lanes = await _task_lanes(client, tasks, token)
    else:
        source_lanes = _source_lanes(args.get('pipeline'), started.get('source'), args.get('source'))
    tasks.add(token, pipeline_ref='<inline>', source_lanes=source_lanes)

    result_payload: Dict[str, Any] = {'ok': True, 'task_token': token}
    result_payload['projectId'] = started.get('projectId')
    result_payload['source'] = started.get('source')

    inputs = args.get('inputs')
    if inputs is not None:
        input_type = _input_type(args, source_lanes)
        if isinstance(input_type, dict):
            return input_type
        try:
            result = await asyncio.wait_for(
                _send_input(client, token, inputs, input_type),
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            return _timeout(
                'run_pipeline started the task but timed out waiting for the initial send() result',
                f'the task_token is {token}; call monitor or send_data to check on it',
            )
        result_payload['input_type'] = input_type
        result_payload['result'] = result
        note = _no_output_note(result, input_type, source_lanes)
        if note:
            result_payload['note'] = note
        # One-shot run: inputs were sent and a result came back synchronously,
        # so this token is done -- drop it rather than leak it in the
        # registry for the life of the process (see registry.py). The engine
        # task still runs, so its routing stays for a later send_data.
        tasks.remove(token, keep_routing=True)

    return result_payload


async def _run_dropper_pipe(client, tasks, args: Dict[str, Any]) -> dict:
    """Start a pipeline and return a self-contained upload URL.

    Bytes cannot ride the MCP tool call (transport payload limits), so this
    tool returns an HTTP endpoint an out-of-band uploader POSTs files to. The
    URL embeds only the task's public auth key (``pk_``) — ``/task/data``
    resolves the task from it, so it needs no ``Authorization`` header and no
    routing token. The ``tk_`` control token deliberately never appears in a
    URL: query strings land in access logs, browser history, and ``Referer``
    headers. Unlike ``run_pipeline`` there is no inline-send path.
    """
    started, err = await _start_task(client, args, 'run_dropper_pipe')
    if err:
        return err

    token = started.get('token')
    public_token = started.get('publicToken')
    if not token:
        return _bad(
            'engine did not return a task token for the dropper URL',
            'the pipeline may have failed to start, or the engine response was malformed',
        )
    if not public_token:
        # The task is already running engine-side and the caller gets no
        # token back to terminate with -- tear it down rather than orphan it
        # until its ttl expires (or forever, when ttl is 0).
        try:
            await asyncio.wait_for(client.terminate(token), timeout=DEFAULT_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 - best-effort cleanup on an already-failed call
            pass
        return _bad(
            'engine did not return public auth for the dropper URL',
            'the pipeline may lack a data-ingress source, or the engine response was malformed',
        )
    tasks.add(token, pipeline_ref='<inline>')

    base_url = str(client.base_url).rstrip('/')
    result_payload: Dict[str, Any] = {
        'ok': True,
        'task_token': token,
        'upload_url': f'{base_url}/task/data?{urlencode({"auth": public_token})}',
        'dropper_url': f'{base_url}/dropper?{urlencode({"auth": public_token})}',
        'projectId': started.get('projectId'),
        'source': started.get('source'),
    }

    return result_payload


async def _send_data(client, tasks, args: Dict[str, Any]) -> dict:
    # token/data aliases: the SDK validates only the request envelope, not
    # per-tool inputSchema, so alias-only calls from lenient hosts do land
    # here. The schema stays strict as the advertised contract.
    token = args.get('task_token') or args.get('token')
    data = args.get('input')
    if data is None:
        data = args.get('data')

    if not token:
        return _bad('task_token is required', 'call run_pipeline first to obtain a task_token')
    if data is None:
        return _bad('input is required', 'pass the data to send to the running task')

    # Refuse a bad input_type before asking the engine anything
    bad = _input_type(args, None)
    if isinstance(bad, dict):
        return bad
    # The lanes recorded when run_pipeline started the task, else those of the pipeline it runs
    source_lanes = await _task_lanes(client, tasks, token)
    input_type = _input_type(args, source_lanes)
    if isinstance(input_type, dict):
        return input_type

    try:
        result = await asyncio.wait_for(
            _send_input(client, token, data, input_type),
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        return _timeout(
            'send_data timed out waiting for the pipeline result',
            'the task may still be processing; retry send_data or call monitor',
        )

    payload: Dict[str, Any] = {'ok': True, 'input_type': input_type, 'result': result}
    note = _no_output_note(result, input_type, source_lanes)
    if note:
        payload['note'] = note
    return payload


async def _terminate(client, tasks, args: Dict[str, Any]) -> dict:
    token = args.get('task_token')
    if not token:
        return _bad('task_token is required', 'pass the token returned by run_pipeline')

    try:
        await asyncio.wait_for(client.terminate(token), timeout=DEFAULT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return _timeout(
            'terminate timed out waiting for the engine to tear down the task',
            'the task may still be shutting down; retry terminate',
        )

    tasks.remove(token)
    return {'ok': True, 'terminated': token}


async def _send_files(client, tasks, args: Dict[str, Any]) -> dict:
    token = args.get('task_token')
    files = args.get('files')
    if not token:
        return _bad('task_token is required', 'pass the token returned by run_pipeline')
    if not files:
        return _bad('files is required and must be a non-empty array', 'pass one or more file paths to upload')

    try:
        # SDK arg order is (files, token) -- token second, not first.
        result = await asyncio.wait_for(client.send_files(files, token), timeout=DEFAULT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return _timeout(
            'send_files timed out waiting for the upload result',
            'the upload may still be in progress; retry send_files or call monitor',
        )

    return {'ok': True, 'result': result}


def register(registry: ToolRegistry) -> None:
    """Register the 5 token-based execution tools against ``registry``.

    ``send_files`` is ``local_engine_only``: a deployed engine's registry
    neither lists nor runs it.
    """
    registry.register(
        'run_pipeline',
        'Start a RocketRide pipeline from an inline definition, returning a task_token. '
        'Pass inputs to also send data immediately and get a result back in the same call. '
        'For a chat pipeline (a chat source whose questions lane feeds an LLM), pass the question text as inputs: '
        'it is sent as a chat question, and the answer comes back in result.answers. '
        'Result includes projectId and source for use with log_traces/log_trace.',
        _RUN_PIPELINE_SCHEMA,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=True,
            reason='Starts a billable task whose nodes run caller-defined logic that can write, delete or send data '
            'to any service the pipeline names.',
        ),
        always_load=True,
    )(_run_pipeline)

    registry.register(
        'run_dropper_pipe',
        'Start a RocketRide pipeline and return two self-contained URLs for getting files in over a '
        'separate HTTP data channel (file bytes cannot ride the MCP tool call): upload_url for a '
        'programmatic multipart POST, and dropper_url for a human to drag-drop files in a browser. '
        'Same inputs as run_pipeline, minus the inline-send path. '
        'Result includes projectId and source for use with log_traces/log_trace.',
        _RUN_DROPPER_PIPE_SCHEMA,
        ui_resource_uri=DROPPER_URI,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=True,
            reason="Starts a billable task and returns public upload URLs; the pipeline's nodes can reach any "
            'external service it names.',
        ),
    )(_run_dropper_pipe)

    registry.register(
        'send_data',
        'Send data to a running pipeline task (by task_token) and return its result. '
        'For a chat pipeline started with run_pipeline, the input is sent as a chat question; '
        'pass input_type to choose.',
        _SEND_DATA_SCHEMA,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=True,
            reason='Feeds data into a running pipeline; processing can write, delete or send externally as the '
            'pipeline defines.',
        ),
    )(_send_data)

    registry.register(
        'terminate',
        'Terminate a running pipeline task by task_token -- also the stop-runaway-task path.',
        _TERMINATE_SCHEMA,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=False,
            reason='Cancels a running task, which counts as destructive; bounded to the tasks the caller is '
            'authorized to control on this engine.',
        ),
    )(_terminate)

    registry.register(
        'send_files',
        "Upload files from the engine host's local filesystem to a running pipeline task by task_token. "
        'Only available on a local engine (bound to loopback), where that filesystem is your own machine; '
        'otherwise use run_dropper_pipe.',
        _SEND_FILES_SCHEMA,
        # The SDK opens these paths on the machine running this module: on a
        # deployed engine that is our server, so a caller could probe and
        # upload its files.
        local_engine_only=True,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=True,
            reason="Uploads files from the engine host into a running pipeline (local engines only); the pipeline's "
            'effects are open-ended.',
        ),
    )(_send_files)
