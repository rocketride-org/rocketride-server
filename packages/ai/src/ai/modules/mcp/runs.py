# Copyright 2026 Aparavi Software AG. MIT License.
"""Pipe runs: the background runner, the MCP tasks extension and the 45-second answer.

An execute tool hands a pipe run here once it has checked the pipe's permission and parameters
(``tools/execute.py``). The runner works in the engine process, as the caller, on an engine client
of its own that outlives the MCP request. It starts the run on the rung and version
``interfaces()`` named (``submit`` of that target with no data, which starts or joins the run and
returns its token), sends each input as one request carrying the call's ``params`` (the text, then
each store file, streamed through ``pipe()``), writes what the pipe answered to the caller's store
and keeps a run record (``TaskRegistry``). A run with no token after ``START_SECONDS`` is given up.

What the app gets back:

- An app that declares the MCP tasks extension (``io.modelcontextprotocol/tasks``, 2026-07-28) on
  the call gets a task at once. ``tasks/get`` answers from the run record and ``tasks/cancel``
  cancels this run's request only. Task ids are random, and only the caller who started a run can
  read or cancel it.
- Any other app gets the pipe's answer when the run finishes within ``ANSWER_SECONDS``, else
  "still running" with the run's token and the store path its output goes to. The run goes on:
  ``monitor`` waits for the runner's signal, then ``fs_read`` reads the output.

A finished run's record is kept ``RUN_KEEP_SECONDS``. Records live in memory: a restart loses them.
"""

import asyncio
import contextlib
import hashlib
import json
import mimetypes
import posixpath
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

import mcp.types as types
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from rocketride.core.constants import STREAM_CHUNK

from ai.common.close_body import object_failed

from . import identity
from .answers import Held, answer_failure, failure_text, linked_result, store_held
from .errors import HardError, ToolError, normalize_error
from .functions import encode, run_signals
from .registry import RUN_KEEP_SECONDS, TaskRegistry
from .tooling import Outcome

TASKS_EXTENSION = 'io.modelcontextprotocol/tasks'

# How long an app without tasks waits for a pipe's answer before it gets "still running".
ANSWER_SECONDS = 45.0

# How long a run may take to start and name its token; then the runner gives it up and frees its slot.
START_SECONDS = 2 * ANSWER_SECONDS

# How many pipe runs one caller may have working at once; each holds an engine client of its own.
MAX_WORKING_RUNS = 16

POLL_INTERVAL_MS = 5000
OUTPUT_DIR = 'mcp-runs'
_CHUNK = 4 * 1024 * 1024


class TaskParams(types.RequestParams):
    """``tasks/get`` and ``tasks/cancel``: the task they name."""

    task_id: str


@dataclass(eq=False)
class Run:
    """One pipe run, as its task, its 45-second answer and its store output report it.

    Attributes:
        id: The random run id, which is also the MCP task id.
        owner: Who started it (``owner_of``); only they can read or cancel it.
        target: What runs: ``<root>/<address>[:<version>]``, as ``interfaces()`` resolved it, or the
            inline run ``send_files`` feeds (``inline run <token>``).
        output_path: Where in the caller's store the runner writes what the pipe answered.
        status: The task status: ``working``, ``completed``, ``failed`` or ``cancelled``. A pipe
            that answered with an error is ``completed`` with an error result; ``failed`` is a lost
            connection or sign-in.
        message: What the run is doing, or how it ended.
        token: The run's token (control id) once it started.
        outcome: The tool result once it finished.
        error: The JSON-RPC error of a ``failed`` run.
        started: Set once the token is known or the run is over.
        worker: The runner.
    """

    id: str
    owner: str
    target: str
    output_path: str
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    status: str = 'working'
    message: str = 'Starting the run.'
    token: Optional[str] = None
    outcome: Optional[Outcome] = None
    error: Optional[Dict[str, Any]] = None
    started: asyncio.Event = field(default_factory=asyncio.Event)
    worker: Optional['asyncio.Task[None]'] = None

    @property
    def finished_at(self) -> Optional[float]:
        """When the run ended, or ``None`` while it works."""
        return None if self.status == 'working' else self.updated

    def note(self, status: str, message: str, **ended: Any) -> None:
        """Record a new status, with the ``outcome`` or ``error`` it ended with."""
        self.status, self.message, self.updated = status, message, time.time()
        for key, value in ended.items():
            setattr(self, key, value)
        if status != 'working':
            self.started.set()

    def task(self) -> Dict[str, Any]:
        """The extension's ``Task``: unlimited while working, then kept ``RUN_KEEP_SECONDS`` after it ends."""
        ended = self.finished_at
        return {
            'taskId': self.id,
            'status': self.status,
            'statusMessage': self.message,
            'createdAt': _iso(self.created),
            'lastUpdatedAt': _iso(self.updated),
            'ttlMs': None if ended is None else round((ended - self.created + RUN_KEEP_SECONDS) * 1000),
            'pollIntervalMs': POLL_INTERVAL_MS,
        }


def wants_task(request: Any) -> bool:
    """Whether the app declared the tasks extension on this 2026-07-28 call, so it may get a task."""
    if getattr(request, 'protocol_version', None) not in MODERN_PROTOCOL_VERSIONS:
        return False
    capabilities = getattr(getattr(request, 'session', None), 'client_capabilities', None)
    return TASKS_EXTENSION in (getattr(capabilities, 'extensions', None) or {})


async def owner_of(engine: Any) -> str:
    """Who is calling, by account: their user, org and key scope, so a refreshed sign-in is still them."""

    async def who(sdk: Any) -> List[Any]:
        info = sdk.get_account_info() or {}
        return [info.get('userId'), (info.get('organization') or {}).get('id'), info.get('endpoints')]

    caller = await engine.with_sdk(who)
    if caller[0] is None:
        caller = ['credential', identity.CALLER_AUTH.get()]
    return hashlib.sha256(json.dumps(caller, sort_keys=True, default=str).encode('utf-8')).hexdigest()


class Runs:
    """The pipe runs the execute tools started, and the tasks extension that reports them."""

    def __init__(
        self,
        engine_factory: Callable[[], Any],
        registry: TaskRegistry,
        shape: Callable[[Outcome], types.CallToolResult],
    ) -> None:
        """Run as the caller ``engine_factory`` builds a client for, keep records in ``registry``.

        ``shape`` turns an outcome into the tool result an app gets (``handlers._result``), for a
        finished task's ``result``.
        """
        self._factory = engine_factory
        self._registry = registry
        self._shape = shape

    def install(self, server: Any) -> None:
        """Serve ``tasks/get`` and ``tasks/cancel`` and advertise the extension."""
        server.add_request_handler('tasks/get', TaskParams, self._on_get)
        server.add_request_handler('tasks/cancel', TaskParams, self._on_cancel)
        server.extensions[TASKS_EXTENSION] = {}

    def start(
        self,
        owner: str,
        target: str,
        text: Optional[str],
        files: List[str],
        params: Dict[str, Any],
        token: Optional[str] = None,
    ) -> Run:
        """Start running ``target`` in the background, as the caller of this request.

        With ``token`` (``send_files``), the input goes to that run, an inline pipeline the caller
        started and the execute tool checked, and nothing new starts.
        """
        if self._registry.working_runs(owner) >= MAX_WORKING_RUNS:
            raise ToolError(
                'TooManyRuns',
                f'You already have {MAX_WORKING_RUNS} pipe runs going.',
                'Wait for one to finish (execute_read monitor with its token) or stop one (execute_write terminate).',
            )
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        run = Run(
            id=secrets.token_urlsafe(24),
            owner=owner,
            target=target,
            output_path=f'{OUTPUT_DIR}/{stamp}-{secrets.token_hex(4)}.json',
            token=token,
        )
        self._registry.add_run(run)
        run.worker = asyncio.create_task(self._work(run, text, files, params))
        return run

    def created(self, run: Run) -> Dict[str, Any]:
        """The ``tools/call`` answer that hands the app a task."""
        return {'resultType': 'task', **run.task()}

    async def answer(self, run: Run) -> Outcome:
        """What an app without tasks gets: the pipe's answer, or "still running" after ``ANSWER_SECONDS``."""
        try:
            await asyncio.wait_for(asyncio.shield(run.worker), ANSWER_SECONDS)
        except TimeoutError:
            # The runner names the token, or gives the run up, within START_SECONDS
            await run.started.wait()
        if run.status == 'failed':
            raise HardError((run.error or {}).get('message', run.message))
        if run.outcome is not None:
            return run.outcome
        return Outcome(
            {
                'ok': True,
                'result': {
                    'status': 'running',
                    'pipe': run.target,
                    'token': run.token,
                    'output_path': run.output_path,
                    'next': 'The run keeps going. Call execute_read monitor with this token until it answers done, '
                    'then read output_path with execute_read fs_read. execute_write terminate with the token stops it.',
                },
            }
        )

    # ==== The runner ===============================================================================

    async def _work(self, run: Run, text: Optional[str], files: List[str], params: Dict[str, Any]) -> None:
        # This client outlives the request that started the run, so it stays out of the request's
        # clients, which close when the request ends; the runner closes it here
        identity.REQUEST_CLIENTS.set(None)
        own = identity.CALLER_AUTH.get() is not None
        engine = self._factory()
        try:
            started = await _start(engine, run)
            payload, stored = await engine.with_sdk(lambda sdk: self._drive(sdk, run, started, text, files, params))
            more = (
                f'The whole answer is in your store at {run.output_path}: read it with execute_read fs_read, '
                'which takes offset and length.'
            )
            run.note(
                'completed',
                'Finished.' if payload.get('ok') else payload.get('message', 'Failed.'),
                outcome=Outcome(payload, untrusted=True, more=more, stored=stored),
            )
        except asyncio.CancelledError:
            run.note('cancelled', 'Cancelled. Work a node finished before the cancel stays done.')
        except ToolError as exc:
            envelope = exc.envelope()
            run.note('completed', envelope['message'], outcome=Outcome(envelope))
        except Exception as exc:  # noqa: BLE001 - every way a run ends is recorded
            try:
                if isinstance(exc, HardError):
                    raise exc
                envelope = normalize_error(exc)
            except HardError as hard:
                run.note('failed', hard.message, error={'code': types.INTERNAL_ERROR, 'message': hard.message})
            else:
                run.note('completed', envelope['message'], outcome=Outcome(envelope))
        finally:
            if run.token:
                run_signals.finished(run.token)
            if own:
                try:
                    await engine.close()
                except Exception:  # noqa: BLE001 - the run is already recorded
                    pass

    async def _drive(
        self,
        sdk: Any,
        run: Run,
        started: Dict[str, Any],
        text: Optional[str],
        files: List[str],
        params: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], Tuple[str, ...]]:
        """Send each input to the started run, save what the pipe answered to the store, and return it.

        Each input's result holds its answers as items and all its media by link, never by bytes
        (``answers.linked_result``; media that came by value is stored in the caller's ``.tmp`` first,
        ``answers.store_held``), in the store as in the tool result. An input whose close carries an
        error, or whose answer does, fails the run. The media of the inputs that answered is stored
        whether or not a later one failed.

        Returns:
            The payload, and the paths of the files stored for it (``Outcome.stored``).
        """
        outputs: List[Dict[str, Any]] = []
        held: Held = []
        result = {
            'pipe': run.target,
            'address': started.get('address'),
            'version': started.get('version'),
            'token': run.token,
            'output_path': run.output_path,
            'outputs': outputs,
        }
        error: Optional[Exception] = None
        try:
            if text is not None:
                data = text.encode('utf-8')
                answer = await send_once(sdk, run.token, data, None, 'text/plain', params)
                outputs.append({'input': 'text', 'result': linked_result(answer, held)})
            for path in files:
                answer = await _send_file(sdk, run.token, path, params)
                outputs.append({'input': path, 'result': linked_result(answer, held)})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a lost connection is raised by normalize_error
            error = exc
        # The media of every input that answered, a later input's failure or not (bounded as every result's is)
        stored = tuple(await store_held(sdk, held))
        if error is not None:
            refusal = error.envelope() if isinstance(error, ToolError) else normalize_error(error)
            payload = {**refusal, **encode(result)}
        else:
            failed = next(
                (out for out in outputs if object_failed(out['result']) or answer_failure(out['result'])), None
            )
            if failed is None:
                payload = {'ok': True, 'result': encode({'status': 'completed', **result})}
            else:
                payload = {**_pipeline_failed(failed), 'result': encode({'status': 'failed', **result})}
        await _save(sdk, run.output_path, payload)
        return payload, stored

    # ==== The tasks extension ======================================================================

    async def _owned(self, task_id: str) -> Run:
        run = self._registry.run(task_id)
        if run is None or run.owner != await owner_of(self._factory()):
            raise MCPError(types.INVALID_PARAMS, f'There is no task {task_id}: it is unknown, expired, or not yours.')
        return run

    async def _on_get(self, ctx: Any, params: TaskParams) -> Dict[str, Any]:
        run = await self._owned(params.task_id)
        task = run.task()
        if run.status == 'completed' and run.outcome is not None:
            task['result'] = self._shape(run.outcome).model_dump(by_alias=True, mode='json', exclude_none=True)
        elif run.status == 'failed':
            task['error'] = run.error
        return task

    async def _on_cancel(self, ctx: Any, params: TaskParams) -> Dict[str, Any]:
        run = await self._owned(params.task_id)
        if run.status == 'working' and run.worker is not None and not run.worker.cancelling():
            run.worker.cancel()
        return {}


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')


async def _start(engine: Any, run: Run) -> Dict[str, Any]:
    """Start or join the run of ``run.target`` within ``START_SECONDS``, record its token, and return the start.

    ``submit`` of the target with no data starts the run, or joins one already going. A cancel while
    it starts waits for that answer and stops the run if this start made it, so no run is left going
    whose token nobody holds. A run that already has its token (``send_files``) starts nothing.
    """
    if run.token is not None:
        started = {'token': run.token}
    else:
        started = await _submit(engine, run)
        await _refuse_unchecked(engine, run, started)
    run.token = started['token']
    run_signals.started(run.token)
    run.note('working', 'Running.')
    run.started.set()
    return started


async def _refuse_unchecked(engine: Any, run: Run, started: Dict[str, Any]) -> None:
    """Refuse a start that answered with another version than the target names, before any input goes to it.

    A target with no version is the caller's live run of a pipeline they sent. If that run ended since the
    check, the address falls to a published version nobody checked. A run this start made is stopped.
    """
    from ai.modules.task.address import parse_target

    if started.get('version') == parse_target(run.target).version:
        return
    if started.get('converged') == 'started':
        await engine.with_sdk(lambda sdk: sdk.terminate(started['token']))
    raise ToolError(
        'Changed',
        f'What answers {run.target} changed after it was checked, so nothing was sent to it.',
        'Call again: it checks what the address runs now.',
    )


async def _submit(engine: Any, run: Run) -> Dict[str, Any]:
    submit = asyncio.ensure_future(
        asyncio.wait_for(engine.with_sdk(lambda sdk: sdk.submit(name=run.target)), START_SECONDS)
    )
    try:
        return await asyncio.shield(submit)
    except TimeoutError:
        raise ToolError(
            'Timeout',
            f'The pipe {run.target} did not start within {START_SECONDS:g} seconds, so the run was given up.',
            'It may still start: check execute_read get_tasks before running it again.',
        ) from None
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            made = await submit
            if made.get('converged') == 'started':
                await engine.with_sdk(lambda sdk: sdk.terminate(made['token']))
        raise


async def send_once(
    sdk: Any,
    token: str,
    data: bytes,
    objinfo: Optional[Dict[str, Any]],
    mimetype: str,
    params: Optional[Dict[str, Any]],
    *,
    trace_level: Optional[str] = None,
) -> Any:
    """One request carrying ``data`` whole; its object info's size is the payload's."""
    info = {**(objinfo or {}), 'size': max(len(data), 1)}
    return await _send(sdk, token, _once(data), info, mimetype, params, trace_level=trace_level)


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _pipeline_failed(output: Dict[str, Any]) -> Dict[str, Any]:
    """The failure for an input the pipe failed: the engine answers its close normally, with the error on it.

    The close's own error comes first; otherwise the error of the answer that has one.
    """
    if object_failed(output['result']):
        error = output['result']['error']
        message = error.get('message') if isinstance(error, dict) else error
    else:
        message = failure_text(answer_failure(output['result']))
    where = 'the text' if output['input'] == 'text' else output['input']
    return {
        'ok': False,
        'error_type': 'PipelineFailed',
        'message': f'The pipe failed {where}: {message or "no reason given"}',
        'hint': 'The run is saved at output_path: the result.error of each output, or the error of an answer '
        'in its result.answers, names the cause. '
        'execute_read log_traces shows the node that raised it when the run was traced.',
    }


async def _send(
    sdk: Any,
    token: str,
    chunks: AsyncIterator[bytes],
    objinfo: Dict[str, Any],
    mimetype: str,
    params: Optional[Dict[str, Any]],
    *,
    trace_level: Optional[str] = None,
) -> Any:
    """One request: a pipe opened on the run with the call's ``params``, the chunks written, its answer."""
    traced = {'pipeline_trace_level': trace_level} if trace_level else {}
    pipe = await sdk.pipe(token, objinfo, mimetype, params=params or None, **traced)
    await pipe.open()
    try:
        async for chunk in chunks:
            await pipe.write(chunk)
        return await pipe.close()
    except BaseException as exc:
        try:
            if isinstance(exc, asyncio.CancelledError):
                await pipe.cancel()
            await pipe.close()
        except Exception:  # noqa: BLE001 - the request's own failure is the one to report
            pass
        raise


def _file_mimetype(path: str) -> str:
    """The type a store file is sent as: its extension's, unless it is compressed (``a.json.gz``)."""
    guessed, encoding = mimetypes.guess_type(path)
    return guessed if guessed and encoding is None else 'application/octet-stream'


async def _send_file(sdk: Any, token: str, path: str, params: Dict[str, Any]) -> Any:
    """One request carrying a file from the caller's store, streamed a chunk at a time.

    A ``.json`` file is one value: the engine's json lane parses each write on its own, so it goes
    in one write (a stream of frames on a server that takes them), as the SDK's ``send_files``
    sends it, and one over the transport's limit is refused before its pipe opens.
    """
    opened = await sdk.fs_open(path, 'r')
    handle = opened['handle']

    async def chunks() -> AsyncIterator[bytes]:
        offset = 0
        while data := await sdk.fs_read(handle, offset, _CHUNK):
            yield data
            offset += len(data)

    try:
        objinfo = {'name': posixpath.basename(path), 'size': max(int(opened.get('size') or 0), 1)}
        mimetype = _file_mimetype(path)
        if mimetype != 'application/json':
            return await _send(sdk, token, chunks(), objinfo, mimetype, params)
        limit = sdk._max_json_upload_bytes(token)
        data = bytearray()
        # At most one byte past the limit, so a file over it is never read whole
        while len(data) <= limit and (
            chunk := await sdk.fs_read(handle, len(data), min(_CHUNK, limit + 1 - len(data)))
        ):
            data += chunk
        if len(data) > limit:
            raise ToolError(
                'TooLarge',
                f'JSON file "{path}" is over {limit} bytes, the most one JSON input can be.',
                'A JSON file is sent as one value: split it into smaller files, or send it as JSON lines (.jsonl).',
            )
        return await _send_whole(sdk, token, bytes(data), {**objinfo, 'size': max(len(data), 1)}, mimetype, params)
    finally:
        await sdk.fs_close(handle, 'r')


async def _send_whole(
    sdk: Any, token: str, data: bytes, objinfo: Dict[str, Any], mimetype: str, params: Dict[str, Any]
) -> Any:
    """One request carrying ``data`` in one write, streamed as frames when the server takes them."""
    pipe = await sdk.pipe(token, objinfo, mimetype, params=params or None)
    await pipe.open()
    try:
        if sdk._streams() and len(data) > STREAM_CHUNK:
            await pipe.write_streamed(data)
        elif data:
            await pipe.write(data)
        return await pipe.close()
    except BaseException as exc:
        try:
            if isinstance(exc, asyncio.CancelledError):
                await pipe.cancel()
            await pipe.close()
        except Exception:  # noqa: BLE001 - the request's own failure is the one to report
            pass
        raise


async def _save(sdk: Any, path: str, payload: Dict[str, Any]) -> None:
    """Write ``payload`` as JSON to ``path`` in the caller's store."""
    data = json.dumps(payload, default=str).encode('utf-8')
    handle = (await sdk.fs_open(path, 'w'))['handle']
    try:
        for start in range(0, len(data), _CHUNK):
            await sdk.fs_write(handle, data[start : start + _CHUNK])
    finally:
        await sdk.fs_close(handle, 'w')
