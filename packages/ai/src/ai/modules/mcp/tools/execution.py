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
from typing import Any, Dict

from .. import identity
from ..apps import DROPPER_URI, upload_url
from ..errors import _bad, _timeout
from ..registry import UploadLinksFull
from ..tooling import ToolHints, ToolRegistry

# Default wall-clock budget for a single blocking `use`/`send`/`terminate`/
# `send_files` seam call. Chosen as a generous-but-bounded default for
# document-processing pipelines; not user-configurable in v1.
DEFAULT_TIMEOUT_SECONDS = 120

_OPTIONAL_USE_KWARGS = ('ttl', 'use_existing', 'source', 'threads', 'pipelineTraceLevel')

_RUN_PIPELINE_SCHEMA = {
    'type': 'object',
    'properties': {
        'pipeline': {'type': 'object', 'description': 'Inline pipeline definition'},
        'inputs': {'type': 'string', 'description': 'Data to send to the pipeline immediately after starting it'},
        'ttl': {'type': 'number', 'description': 'Idle time-to-live in seconds, fractions allowed; 0 = no timeout'},
        'use_existing': {
            'type': 'boolean',
            'description': 'Validate and resolve the pipeline, then attach to your live run of its (project_id, source) '
            'as it runs, rather than putting this pipeline on it; refused when that run has a different '
            'configuration (pipeline or roots)',
        },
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
        'ttl': {'type': 'number', 'description': 'Idle time-to-live in seconds, fractions allowed; 0 = no timeout'},
        'use_existing': {
            'type': 'boolean',
            'description': 'Validate and resolve the pipeline, then attach to your live run of its (project_id, source) '
            'as it runs, rather than putting this pipeline on it; refused when that run has a different '
            'configuration (pipeline or roots)',
        },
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
        'address': {
            'type': 'string',
            'description': 'The task address returned by run_pipeline (developerId.pipelineId.source)',
        },
        'input': {'type': 'string', 'description': 'Data to send to the running task'},
    },
    'required': ['address', 'input'],
}

_TERMINATE_SCHEMA = {
    'type': 'object',
    'properties': {
        'address': {
            'type': 'string',
            'description': 'The task address returned by run_pipeline (developerId.pipelineId.source)',
        },
    },
    'required': ['address'],
}

_SEND_FILES_SCHEMA = {
    'type': 'object',
    'properties': {
        'address': {
            'type': 'string',
            'description': 'The task address returned by run_pipeline (developerId.pipelineId.source)',
        },
        'files': {
            'type': 'array',
            'items': {'type': 'string'},
            'minItems': 1,
            'description': "Paths on the engine host's local filesystem to upload to the running task",
        },
    },
    'required': ['address', 'files'],
}


async def _start_task(client, args: Dict[str, Any], tool_name: str):
    """Shared start path for `run_pipeline` / `run_dropper_pipe`: input check,
    use() kwargs (incl. the `pipelineTraceLevel: 'summary'` default), and the
    wait_for-wrapped engine call — keeping the default trace level, the
    timeout contract and the use_existing refusal in one place so a change
    can't land in one copy only.

    Args:
        client: The engine client to start the run on.
        args: The tool call's arguments.
        tool_name: The calling tool's name, for the messages.

    Returns:
        ``(started, None)`` with the ``use()`` answer, or ``(None, envelope)``:
        ``BadRequest`` for a missing pipeline, or when the caller's run that
        answered runs another configuration (a use_existing attach, or a debug
        run answering as it runs), ``Timeout`` when the start ran past its budget.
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
            'the task may still be starting; call monitor once an address is known, or retry',
        )
    started = started or {}

    # The server names the pipeline in ``ignored`` when the caller's run that
    # answered kept another spec (pipeline or roots): the caller's pipeline
    # did not run as passed. That is a use_existing attach, or the caller's
    # debug run (as the builder's Play starts), which answers every call of
    # theirs for the pipeline as it runs until it is stopped. Refused; the
    # answer took no hold, so nothing is left to end
    if 'pipeline' in (started.get('ignored') or ()):
        live = f'{started.get("address")} (address {started.get("token")})'
        if args.get('use_existing'):
            return None, _bad(
                f'your run already live at {live} has a different configuration (pipeline or roots); use_existing '
                'attached to it, so the pipeline you passed did not run',
                f'call {tool_name} without use_existing to put your pipeline on that run in place; if that run is '
                "a debug run (as the builder's Play starts), it keeps answering as it runs until you terminate it",
            )
        return None, _bad(
            f"your debug run at {live} (as the builder's Play starts) runs a different configuration and answers "
            'every call of yours for this pipeline as it runs, so the pipeline you passed did not run',
            f'terminate that run first, then call {tool_name} again',
        )
    return started, None


def _tracked_ttl(args: Dict[str, Any], started: Dict[str, Any]) -> Dict[str, Any]:
    """The ``ttl`` metadata to track a run with: the idle ttl this call started it with.

    The registry bounds how long a run's upload link holds a slot by that
    ttl when it is shorter than the link window. A run attached to (reused)
    was started by an earlier call with its own ttl, which the registry
    keeps; this call's ``ttl`` did not apply to it.

    Args:
        args: The tool call's arguments.
        started: The ``use()`` answer.

    Returns:
        ``{'ttl': seconds}`` for a run this call started with a ttl, else ``{}``.
    """
    if started.get('reused') or args.get('ttl') is None:
        return {}
    return {'ttl': args['ttl']}


async def _no_data_ingress(client, started: Dict[str, Any]) -> Any:
    """The refusal for a run whose entry source takes no uploaded data, or None when it takes some.

    An upload reaches a run only through a source its callers send data to:
    a ``request`` source entered as data (``interfaces.takes_data``). A
    source that drives itself (a scan, a listener) or one entered by tool
    calls never takes the files, so a dropper link to it could never work.

    Args:
        client: The engine client the run was started on.
        started: The ``use()`` answer; ``provider`` is the entry source's provider.

    Returns:
        A ``BadRequest`` envelope, or None when the source takes data or its
        service could not be read (the run is not refused on a lookup that failed).
    """
    # Deferred: importing ai.modules.task runs its package __init__, which loads
    # the task server; importing this tool module must not pull that in
    from ai.modules.task.interfaces import takes_data

    # The provider the server resolved the entry source to; with none there is nothing to judge
    provider = started.get('provider')
    if not provider:
        return None

    # Its service definition, as the engine serves it; a lookup that fails refuses nothing
    try:
        definition = await asyncio.wait_for(client.get_service(provider), timeout=DEFAULT_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - the check only refuses what the catalog says
        return None
    if takes_data(definition):
        return None

    return _bad(
        f'the pipeline\'s source "{started.get("source")}" ({provider}) takes no uploaded files: it is not a '
        'source callers send data to',
        'give the pipeline a data source such as a dropper or webhook source, or use run_pipeline for a '
        'pipeline that runs by itself',
    )


async def _run_pipeline(client, tasks, args: Dict[str, Any]) -> dict:
    started, err = await _start_task(client, args, 'run_pipeline')
    if err:
        return err

    # The token slot carries the control id of THIS run (plan section 1); the
    # address beside it is stable across runs. The registry keys on the
    # address and tracks the run by its control id, so a use_existing attach
    # (same control id) refreshes the entry and a fresh launch replaces it
    token = started.get('token')
    address = started.get('address')
    if not token or not address:
        return _bad(
            'engine did not return a task address and control id',
            'the pipeline may have failed to start, or the engine response was malformed',
        )
    tasks.add(address, instance=token, pipeline_ref='<inline>', **_tracked_ttl(args, started))

    # ``reused`` says whether this call started the run or the server answered
    # with the caller's live run of the same pipeline (or, with use_existing,
    # of the same project_id)
    result_payload: Dict[str, Any] = {'ok': True, 'address': token, 'reused': bool(started.get('reused'))}
    result_payload['projectId'] = started.get('projectId')
    result_payload['source'] = started.get('source')

    inputs = args.get('inputs')
    if inputs is not None:
        try:
            result = await asyncio.wait_for(
                client.send(token, inputs),
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            return _timeout(
                'run_pipeline started the task but timed out waiting for the initial send() result',
                f'the address is {token}; call monitor or send_data to check on it',
            )
        result_payload['result'] = result
        # One-shot run: inputs were sent and a result came back synchronously,
        # so this task is done -- drop it rather than leak it in the
        # registry for the life of the process (see registry.py).
        tasks.remove(token)

        # A run this call started is terminated here: its address stays
        # occupied until it ends, so leaving it to its idle ttl would make the
        # next run_pipeline of the same pipe fail as already running. A run
        # attached with use_existing (reused) belongs to whoever started it.
        if not started.get('reused'):
            try:
                await asyncio.wait_for(client.terminate(token), timeout=DEFAULT_TIMEOUT_SECONDS)
                result_payload['terminated'] = True
            except Exception as e:
                result_payload['terminated'] = False
                result_payload['terminate_error'] = f'the task {token} is still running and ends on its ttl: {e}'

    return result_payload


async def _run_dropper_pipe(client, tasks, args: Dict[str, Any]) -> dict:
    """Start a pipeline and return its address, a one-time upload URL and the dropper deep link.

    Bytes cannot ride the MCP tool call (transport payload limits), so this
    tool returns the HTTP endpoint an out-of-band uploader POSTs files to:
    the MCP module's own ``/mcp/upload/{nonce}`` route (plan 3.7). The nonce
    is minted here, bound in the session's task tracker to the task just
    started AND to the credential this call runs under, and dies with
    either; the route redeems it once and forwards the bytes into the task
    as this caller. No key is minted and no credential ever rides a URL
    (query strings land in access logs, browser history and ``Referer``
    headers) -- the nonce authorizes one upload into one task the caller
    already started. ``dropper_url`` is the Playground's deep link (plan 3.6),
    credential-free. Unlike ``run_pipeline`` there is no inline-send path.
    """
    started, err = await _start_task(client, args, 'run_dropper_pipe')
    if err:
        return err

    token = started.get('token')
    address = started.get('address')
    if not token or not address:
        return _bad(
            'engine did not return a task address and control id for the dropper URL',
            'the pipeline may have failed to start, or the engine response was malformed',
        )

    # A run whose source takes no uploaded data could never use the links
    # below: refused, and the run this call started is ended rather than left
    # running to its ttl. A run attached to (reused) belongs to whoever started it
    refusal = await _no_data_ingress(client, started)
    if refusal:
        if not started.get('reused'):
            try:
                await asyncio.wait_for(client.terminate(token), timeout=DEFAULT_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - best-effort cleanup on an already-refused call
                refusal['hint'] += f'; the run {token} could not be terminated and ends on its ttl'
        return refusal

    # The run is tracked at its address by its control id: a fresh launch is
    # a new instance and the earlier run's nonces die with it; a use_existing
    # attach (same control id) keeps them. Its ttl bounds its link's hold on a slot
    tasks.add(address, instance=token, pipeline_ref='<inline>', **_tracked_ttl(args, started))

    # The nonce binds this run (its control id) to the caller identity the
    # route will forward as (None on the shared-client path, where the route
    # uses that client too). With every link slot taken, or the caller's own
    # share of them, the call is refused (the error reaches the caller), and the run this call started is ended
    # and untracked rather than left running to its ttl with no link to feed
    # it. A run attached to (reused) belongs to whoever started it
    try:
        nonce = tasks.issue_upload_nonce(address, identity.CALLER_AUTH.get())
    except UploadLinksFull as refused:
        if started.get('reused'):
            raise
        tasks.remove(token)
        try:
            await asyncio.wait_for(client.terminate(token), timeout=DEFAULT_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 - best-effort cleanup on an already-refused call
            raise UploadLinksFull(
                f'{refused}; the run {token} could not be terminated and ends on its ttl'
            ) from refused
        raise

    # upload_url points at THIS MCP server -- the only place that holds the
    # nonce -- never at the engine the tools talk to, which may be another
    # origin; dropper_url is the engine's Playground app
    mcp_origin = identity.MCP_ORIGIN.get()
    if not mcp_origin:
        raise RuntimeError('MCP origin is not bound: run_dropper_pipe runs only under handle_mcp')
    base_url = str(client.base_url).rstrip('/')
    # `address` in the result is what send_data/terminate/monitor take -- the
    # control id, as for run_pipeline; the dropper deep link names the pipe
    result_payload: Dict[str, Any] = {
        'ok': True,
        'address': token,
        'reused': bool(started.get('reused')),
        'upload_url': upload_url(mcp_origin, nonce),
        'dropper_url': f'{base_url}/?appid=rocketride.playground&pipe={address}',
        'projectId': started.get('projectId'),
        'source': started.get('source'),
    }

    return result_payload


async def _send_data(client, tasks, args: Dict[str, Any]) -> dict:
    # data alias: the SDK validates only the request envelope, not per-tool
    # inputSchema, so alias-only calls from lenient hosts do land here. The
    # schema stays strict as the advertised contract.
    token = args.get('address')
    data = args.get('input')
    if data is None:
        data = args.get('data')

    if not token:
        return _bad('address is required', 'call run_pipeline first to obtain the task address')
    if data is None:
        return _bad('input is required', 'pass the data to send to the running task')

    try:
        result = await asyncio.wait_for(
            client.send(token, data),
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        return _timeout(
            'send_data timed out waiting for the pipeline result',
            'the task may still be processing; retry send_data or call monitor',
        )

    return {'ok': True, 'result': result}


async def _terminate(client, tasks, args: Dict[str, Any]) -> dict:
    token = args.get('address')
    if not token:
        return _bad('address is required', 'pass the address returned by run_pipeline')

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
    token = args.get('address')
    files = args.get('files')
    if not token:
        return _bad('address is required', 'pass the address returned by run_pipeline')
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

    return {'ok': True, 'result': result, **_upload_failure(result)}


def _upload_failure(rows: Any) -> Dict[str, Any]:
    """The envelope fields that turn a ``send_files`` result into a failure when a file was not uploaded.

    ``RocketRideClient.send_files`` never raises for one file: a file the
    server refused (a run that is gone, an address it does not serve) comes
    back as its row with ``action: 'error'`` and the reason in ``error``.

    Args:
        rows: What ``send_files`` answered: one row per file.

    Returns:
        ``{}`` when every file was uploaded, else ``ok: False`` with
        ``error_type: 'UploadFailed'`` and a message naming each refused file
        with the server's reason, to merge over the result (which keeps the rows).
    """
    # The rows the client marked as failed; any other answer carries no per-file outcome
    failed = []
    if isinstance(rows, list):
        failed = [row for row in rows if isinstance(row, dict) and row.get('action') == 'error']
    if not failed:
        return {}

    # Each refused file with the reason the server gave for it
    reasons = '; '.join(f'{row.get("filepath")}: {row.get("error") or "not uploaded"}' for row in failed)
    noun = 'file was' if len(failed) == 1 else 'files were'
    return {
        'ok': False,
        'error_type': 'UploadFailed',
        'message': f'{len(failed)} of {len(rows)} {noun} not uploaded: {reasons}',
        'hint': 'result has a row per file; check the address is a running task (monitor), then send the refused '
        'files again',
    }


def register(registry: ToolRegistry) -> None:
    """Register the 5 address-based execution tools against ``registry``.

    ``send_files`` is ``local_engine_only``: a deployed engine's registry
    neither lists nor runs it.
    """
    registry.register(
        'run_pipeline',
        'Start a RocketRide pipeline from an inline definition, returning the task address. '
        'Pass inputs to also send data immediately and get a result back in the same call; '
        'that one-shot run is terminated once the result is back (unless reused: true, a run already running). '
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
        'Start a RocketRide pipeline and return two URLs for getting files in over a separate HTTP data '
        'channel (file bytes cannot ride the MCP tool call): upload_url, a credential-free one-time link '
        'for a multipart POST into the task (one POST per link; the response carries the next link), and '
        'dropper_url for a human to drag-drop files in a browser. '
        'Same inputs as run_pipeline, minus the inline-send path. '
        'Result includes projectId and source for use with log_traces/log_trace.',
        _RUN_DROPPER_PIPE_SCHEMA,
        ui_resource_uri=DROPPER_URI,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=True,
            reason='Starts a billable task and returns a one-time upload link billed to the caller; the '
            "pipeline's nodes can reach any external service it names.",
        ),
    )(_run_dropper_pipe)

    registry.register(
        'send_data',
        'Send data to a running pipeline task (by address) and return its result.',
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
        'Terminate a running pipeline task by address -- also the stop-runaway-task path.',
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
        "Upload files from the engine host's local filesystem to a running pipeline task by address. "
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
