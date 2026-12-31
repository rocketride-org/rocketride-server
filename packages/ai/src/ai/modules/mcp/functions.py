# Copyright 2026 Aparavi Software AG. MIT License.
"""The function table: every RocketRide function the MCP execute tools reach.

``operations.yaml`` (``packages/client-common``; ``ai:sync`` copies it beside this module) names
each function by its Python SDK method path on the client (``deploy.add``, ``fs_list_dir``), with
a description, a group and a kind. :func:`load_functions` turns each entry into a
:class:`Function`: its input schema, built from the SDK method's signature and docstring, and
how to run it with the caller's own SDK client.

Some functions are ours rather than the SDK's, kept here under the same names (``HELPERS``):

- ``monitor``, which waits on the engine's events for a run and on our runner's signal;
- the filestore versions of the SDK's five local-disk deploy helpers (``deploy.add_pipe``,
  ``deploy.add_app``, ``deploy.create_pipe``, ``deploy.create_app``, ``deploy.verify_app``),
  which read and write the caller's store in the browser's workspace layout;
- one-call ``fs_read``, ``fs_write`` and ``database.transaction``, whose SDK versions need a
  handle that outlives one MCP call;
- ``wait_for_app_build``, the SDK's wait with its time limit capped;
- ``fs_list_dir``, the SDK's listing a page at a time, since a folder such as ``mcp-runs/`` grows
  without end;
- ``get_services`` and ``credentials.types``, the SDK's catalogs a page at a time, since each is
  longer than one result;
- ``get_tasks``, the SDK's without each task's pipeline, whose node settings can hold secrets;
- ``get_task_status``, the SDK's with its errors cleaned of credentials as ``monitor``'s are;
- ``send_files``, which takes paths in the caller's store rather than on the engine's disk, and
  runs through the pipe runner;
- ``list_components``, ``describe_component``, ``scaffold_node``, ``log_traces`` and ``log_trace``,
  which the SDK has no single call for.

:func:`encode` turns what a function returns into JSON (bytes as base64, dataclasses and models
as objects), since every result travels as JSON.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import collections.abc
import dataclasses
import inspect
import io
import json
import re
import types
import typing
import uuid
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PydanticSchemaGenerationError,
    TypeAdapter,
    ValidationError,
    create_model,
)

from ai.common.function_table import LOCAL_ENGINE_ONLY, table_path

from .redact import clean_strings
from .scaffold import scaffold_node

Kind = Literal['read', 'write', 'delete']
KINDS: Tuple[str, ...] = typing.get_args(Kind)

GROUPS: Dict[str, str] = {
    'building': 'Building pipelines: components, configuration, validation and templates.',
    'running': 'Running pipelines: start, feed, chat with, restart and stop runs.',
    'watching': 'Watching runs: status, waiting for a run, run logs and traces.',
    'deploying': 'Deploying: pipeline and app versions, deployments, schedules, publishing and store review.',
    'files': 'Files in your store: list, read, write, rename and delete.',
    'database': 'Database: statements and transactions on database nodes, and reachability checks.',
    'connections': 'Your saved connections (keys and sign-ins), and which agents and apps may use them.',
    'account': 'Account and billing: profile, org, teams, keys, usage, credits and promo codes.',
}


# Parameters that mean something only on the machine running the SDK (a local file, a callback).
_LOCAL_PARAMS = frozenset({'filepath', 'on_sse', 'on_progress', 'on_status', 'on_event'})

# An app's own pipe by reference (use, submit, validate). Not offered: running published apps isn't part
# of this server, and such a run would skip the pipe's permission check. The execute tools refuse it.
APP_PIPE_PARAM = 'app'

# The app whose code sent a run (use, submit, restart), which the shell alone marks: no app sends a run from here.
_SHELL_PARAMS = frozenset({'sent_from'})

# What a function takes from the server rather than from the model: a helper's run tracker, and an SDK
# method's cancel signal, which the server sets when the MCP call running it is cancelled (``_signalled``).
_SERVER_PARAMS = frozenset({'tasks', 'signal'})

# Arguments the SDK documents as taking a pipe's address, which the execute tools refuse
# (``execute._ADDRESS_ARGS``): here they take only the run token of an inline pipeline.
_INLINE_RUN = "The run token (a use or submit result's token) of an inline pipeline you started."
_MCP_ARG_DOCS: Dict[str, Dict[str, str]] = {
    'submit': {
        'name': 'Not taken here: run a published pipe with kind "pipe" and its address instead.',
        'token': _INLINE_RUN,
    },
    'send': {'token': _INLINE_RUN},
    'chat': {'token': _INLINE_RUN},
    'tool': {'address': _INLINE_RUN, 'token': 'Deprecated spelling of address.'},
    'restart': {'token': _INLINE_RUN, 'team_id': 'Not used here.'},
    # What the server refuses (``interfaces.schedule_refusal``), said before a model meets the refusal
    'deploy.set_schedule': {
        'source_id': 'Id of the source the schedule fires, in the deployed version: one that runs by itself, never a '
        "request source (webhook, chat), a listener only with ttl. To clear ('manual'), any component of that version.",
        'ttl': 'Optional run window in seconds; omit to run each task until the pipeline finishes. Required to set '
        "one on a listener source, which never finishes by itself; not needed to clear ('manual').",
    },
}


# ==== The table ====================================================================================


@dataclass(frozen=True)
class Function:
    """One row of the function table.

    Attributes:
        name: The Python SDK method path on the client, which is also the name the model calls.
        description: One line for the model and for search.
        group: A key of :data:`GROUPS`.
        kind: ``read``, ``write`` or ``delete``: which execute tool runs it.
        schema: The JSON Schema of its arguments.
        local_engine_only: Offered only on a self-hosted engine.
        targets: The arguments that say whose a change is, for the ask before ``@org`` and ``@public``.
        untrusted: Its result carries text someone else may have written.
        starts_pipe: ``now`` when it starts a deployed pipe (the pipe's permission names its tool, not
            ``kind``), ``later`` when it can arm one's schedule (the more permissive of the two names it),
            else ``None``.
        check: ``check(args)`` returns the call's keyword arguments, or raises ``ValidationError``.
        run: ``await run(engine, tasks, kwargs)`` calls the function with checked arguments as the
            caller; ``engine`` is the request's ``EngineClient``.
    """

    name: str
    description: str
    group: str
    kind: Kind
    schema: Dict[str, Any]
    local_engine_only: bool
    targets: Tuple[str, ...]
    untrusted: bool
    starts_pipe: Optional[str]
    check: Callable[[Dict[str, Any]], Dict[str, Any]]
    run: Callable[[Any, Any, Dict[str, Any]], Awaitable[Any]]


def load_functions(path: Optional[Path] = None) -> Dict[str, Function]:
    """Load the function table, one :class:`Function` per entry, in file order.

    Raises:
        ValueError: An entry with an unknown group or kind, a ``target`` that is not among its
            arguments, or a name that is neither an SDK method nor one of ``HELPERS``.
    """
    entries = yaml.safe_load((path or table_path()).read_text(encoding='utf-8'))
    table: Dict[str, Function] = {}
    for name, entry in entries.items():
        if entry.get('group') not in GROUPS:
            raise ValueError(f'{name}: unknown group {entry.get("group")!r}')
        if entry.get('kind') not in KINDS:
            raise ValueError(f'{name}: unknown kind {entry.get("kind")!r}')
        schema, check, run = _sdk_or_helper(name)
        target = entry.get('target') or []
        targets = tuple(target if isinstance(target, list) else [target])
        unknown = [arg for arg in targets if not isinstance(arg, str) or arg not in (schema.get('properties') or {})]
        if unknown:
            raise ValueError(f'{name}: target {unknown!r} is not one of its arguments')
        if entry.get('starts_pipe') not in (None, 'now', 'later'):
            raise ValueError(f'{name}: starts_pipe is now or later, not {entry["starts_pipe"]!r}')
        table[name] = Function(
            name=name,
            description=str(entry.get('description') or ''),
            group=entry['group'],
            kind=entry['kind'],
            schema=schema,
            local_engine_only=name in LOCAL_ENGINE_ONLY,
            targets=targets,
            untrusted=entry.get('untrusted') is True,
            starts_pipe=entry.get('starts_pipe'),
            check=check,
            run=run,
        )
    return table


def _sdk_or_helper(name: str) -> Tuple[Dict[str, Any], Callable, Callable]:
    helper = HELPERS.get(name)
    target = helper or _sdk_method(name)
    params, takes_any = _params_model(name, target)
    takes = inspect.signature(target).parameters
    takes_tasks = helper is not None and 'tasks' in takes
    takes_signal = helper is None and 'signal' in takes

    def check(args: Dict[str, Any]) -> Dict[str, Any]:
        args = args or {}
        unknown = [key for key in args if key not in params.model_fields]
        if unknown and not takes_any:
            raise ValidationError.from_exception_data(
                params.__name__, [{'type': 'extra_forbidden', 'loc': (key,), 'input': args[key]} for key in unknown]
            )
        parsed = params.model_validate(args)
        kwargs = {field: getattr(parsed, field) for field in parsed.model_fields_set}
        kwargs.update(parsed.model_extra or {})
        return kwargs

    async def run(engine: Any, tasks: Any, kwargs: Dict[str, Any]) -> Any:
        async def call(sdk: Any) -> Any:
            if helper:
                result = helper(sdk, **kwargs, tasks=tasks) if takes_tasks else helper(sdk, **kwargs)
            elif takes_signal:
                return await _signalled(lambda signal: _bound(sdk, name)(**kwargs, signal=signal))
            else:
                result = _bound(sdk, name)(**kwargs)
            return await result if inspect.isawaitable(result) else result

        return await engine.with_sdk(call)

    return params.model_json_schema(), check, run


def _sdk_method(name: str) -> Callable:
    """The unbound SDK function a method path names, found on the classes, with no client built."""
    from rocketride import RocketRideClient

    owner: Any = RocketRideClient
    *namespaces, method = name.split('.')
    for namespace in namespaces:
        accessor = getattr(owner, namespace, None)
        func = getattr(accessor, 'func', None)
        if func is None:
            raise ValueError(f'{name}: the SDK client has no namespace {namespace!r}')
        owner = typing.get_type_hints(func)['return']
    target = getattr(owner, method, None)
    if not callable(target):
        raise ValueError(f'{name}: not a Python SDK method or a helper here')
    return target


#: Seconds a cancelled call waits for its request's answer after setting its signal. The engine stops a
#: request at the next node, so a node blocked in a provider call answers late or never: past this the
#: cancel goes on and the SDK's call is stopped.
CANCEL_WAIT_SECONDS = 10.0


def _bound(sdk: Any, name: str) -> Callable:
    target = sdk
    for part in name.split('.'):
        target = getattr(target, part)
    return target


async def _signalled(start: Callable[[asyncio.Event], Awaitable[Any]]) -> Any:
    """Await the SDK call ``start(signal)`` makes; cancelled meanwhile, set its signal and wait for its end.

    The SDK stops a one-frame request (``send``, ``chat``, ``submit``) only through its ``signal``:
    a cancelled await alone stops waiting and leaves the request running in the engine. So when the
    MCP call is cancelled (the app cancels it, or ``CALL_SECONDS`` runs out), the signal is set and
    the SDK call's end awaited before the cancel goes on, as the pipe runner waits for a pipe's
    cancel and close (``runs._send``). The SDK call ends when the server answers its cancel, or with
    the request's own result when the cancel came too late. A server that does not answer the cancel
    is not waited for longer than ``CANCEL_WAIT_SECONDS``: then the SDK's call is stopped (its cancel
    frame has gone) and the cancel goes on. A second cancel during the wait ends it early, and the
    SDK's call is stopped the same way.
    """
    signal = asyncio.Event()
    pending = asyncio.ensure_future(start(signal))
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        signal.set()
        # Its outcome is retrieved, whenever it ends, so nothing is left unobserved
        pending.add_done_callback(lambda ended: ended.cancelled() or ended.exception())
        try:
            # The answer is TASK_CANCELLED, or the result when the cancel came too late; the cancel goes on either way
            await asyncio.wait({pending}, timeout=CANCEL_WAIT_SECONDS)
        finally:
            # Unanswered within the wait, or the wait itself cancelled (a second cancel): the SDK's call is stopped
            if not pending.done():
                pending.cancel()
        raise


# ==== Input schemas from signatures ================================================================


def _params_model(name: str, target: Callable) -> Tuple[type[BaseModel], bool]:
    """The arguments model of ``target`` (its parameters after ``self``, or a helper's client), and whether it takes ``**kwargs``.

    Parameters with no JSON form (a callback, raw bytes), local-machine ones, ``sent_from`` and
    ``app`` are left out, so the SDK default applies, as are the ones the server gives (``_SERVER_PARAMS``).
    Descriptions come from the docstring's ``Args:`` section, or
    ``_MCP_ARG_DOCS`` where the execute tools take less than the SDK does. The model
    allows extra keys because that setting reaches the SDK's nested TypedDicts, which do not list
    every key a real value carries (``PipelineConfig`` has no ``name``); unknown top-level
    arguments are refused by the caller instead.

    Raises:
        ValueError: A parameter kept in has a type pydantic has no schema for (a live object such
            as an ``asyncio.Event``), naming the function and the parameter, so a new SDK parameter
            no model can pass is left out here by name rather than breaking the import unexplained.
    """
    hints = typing.get_type_hints(target, include_extras=True)
    docs = {**_arg_docs(inspect.getdoc(target) or ''), **_MCP_ARG_DOCS.get(name, {})}
    fields: Dict[str, Any] = {}
    var_keyword = None
    for param in list(inspect.signature(target).parameters.values())[1:]:
        if param.kind is param.VAR_KEYWORD:
            var_keyword = param.name
            continue
        annotation = hints.get(param.name, Any)
        if (
            param.kind is param.VAR_POSITIONAL
            or param.name in _LOCAL_PARAMS
            or param.name in _SHELL_PARAMS
            or param.name == APP_PIPE_PARAM
            or param.name in _SERVER_PARAMS
            or not _has_json_form(annotation)
        ):
            continue
        default = ... if param.default is param.empty else param.default
        if default is not ... and not _json_value(default):
            default = None
        fields[param.name] = (annotation, Field(default, description=docs.get(param.name)))
    if var_keyword:
        top = {'additionalProperties': True, 'description': docs.get(var_keyword, '')}
    else:
        top = {'additionalProperties': False}
    config = ConfigDict(extra='allow', json_schema_extra=top)
    try:
        model = create_model(re.sub(r'\W', '_', name), __config__=config, **fields)
    except PydanticSchemaGenerationError:
        for field, (annotation, _) in fields.items():
            try:
                TypeAdapter(annotation)
            except PydanticSchemaGenerationError as exc:
                raise ValueError(
                    f'{name}: parameter {field!r} ({annotation}) has no JSON schema, so no model can pass it: '
                    'leave it out by name, in _LOCAL_PARAMS, or in _SERVER_PARAMS when the server gives it'
                ) from exc
        raise
    return model, var_keyword is not None


def _has_json_form(annotation: Any) -> bool:
    origin = typing.get_origin(annotation)
    if origin is Annotated:
        return _has_json_form(typing.get_args(annotation)[0])
    if origin in (typing.Union, types.UnionType):
        return any(_has_json_form(arg) for arg in typing.get_args(annotation) if arg is not type(None))
    return annotation not in (bytes, bytearray) and collections.abc.Callable not in (annotation, origin)


def _json_value(value: Any) -> bool:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _arg_docs(doc: str) -> Dict[str, str]:
    """Each parameter's description from a Google-style ``Args:`` section."""
    docs: Dict[str, List[str]] = {}
    current: Optional[str] = None
    indent = None
    in_args = False
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped in ('Args:', 'Arguments:', 'Parameters:'):
            in_args, current, indent = True, None, None
            continue
        if not in_args:
            continue
        if stripped and not line.startswith(' ') and stripped.endswith(':'):
            break
        if not stripped:
            current = None
            continue
        depth = len(line) - len(line.lstrip())
        match = re.match(r'\**(\w+)(?:\s*\([^)]*\))?:\s*(.*)', stripped)
        if match and (indent is None or depth <= indent):
            indent = depth
            current = match.group(1)
            docs[current] = [match.group(2)]
        elif current is not None:
            docs[current].append(stripped)
    return {key: ' '.join(part for part in parts if part) for key, parts in docs.items()}


# ==== monitor ======================================================================================

MONITOR_DEFAULT_SECONDS = 30.0
MONITOR_MAX_SECONDS = 45.0

_STATE_LABELS = {
    0: 'none',
    1: 'starting',
    2: 'initializing',
    3: 'running',
    4: 'stopping',
    5: 'completed',
    6: 'cancelled',
}
_STATUS_KEYS = (
    'name',
    'state',
    'completed',
    'status',
    'totalCount',
    'completedCount',
    'failedCount',
    'inFlightCount',
    'errors',
    'warnings',
    'exitCode',
    'exitMessage',
)


class RunSignals:
    """Our runner's pipe runs, by run token: how many are open, and a signal once none is.

    Two runs can share one token (the same caller running the same pipe twice), so the signal is
    set only when the last of them finishes. Bounded: the oldest idle tokens are forgotten first.
    """

    def __init__(self, cap: int = 1024) -> None:
        """Hold up to ``cap`` tokens."""
        self._events: 'OrderedDict[str, asyncio.Event]' = OrderedDict()
        self._open: Dict[str, int] = {}
        self._cap = cap

    def event(self, token: str) -> asyncio.Event:
        """The token's signal, made on first use: set once a run of ours finished there and none is open."""
        event = self._events.get(token)
        if event is None:
            event = self._events[token] = asyncio.Event()
            for old in [old for old in self._events if old not in self._open][: max(0, len(self._events) - self._cap)]:
                self._events.pop(old)
        return event

    def open(self, token: str) -> int:
        """How many of our runs on ``token`` are still going."""
        return self._open.get(token, 0)

    def started(self, token: str) -> None:
        """Signal that the runner started a run on ``token``."""
        self._open[token] = self.open(token) + 1
        self.event(token).clear()

    def finished(self, token: str) -> None:
        """Signal that one of the runner's runs on ``token`` finished, its output written."""
        left = self.open(token) - 1
        if left > 0:
            self._open[token] = left
            return
        self._open.pop(token, None)
        self.event(token).set()


run_signals = RunSignals()


def _finished_requests(status: Dict[str, Any]) -> int:
    return int(status.get('completedCount') or 0) + int(status.get('failedCount') or 0)


def _verdict(token: str, status: Dict[str, Any], ended: bool) -> str:
    """Why the run is done now, or '' while it is not."""
    if ended or status.get('state') in (5, 6) or status.get('completed'):
        return 'ended'
    if run_signals.open(token):
        # Our runner writes the output to the store after the last request: wait for its signal
        return ''
    if int(status.get('inFlightCount') or 0) == 0:
        if run_signals.event(token).is_set():
            return 'finished'
        if _finished_requests(status) > 0:
            return 'idle'
    return ''


def _monitor_answer(token: str, done: bool, reason: str, status: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    status = status or {}
    return {
        'token': token,
        'done': done,
        'reason': reason,
        'state': _STATE_LABELS.get(status.get('state'), 'unknown'),
        # The run's errors can echo a node's connection string, so they are cleaned like any error.
        'status': clean_strings({key: status[key] for key in _STATUS_KEYS if key in status}),
    }


async def get_task_status(client: Any, token: str) -> Dict[str, Any]:
    """Get the current status of a running pipeline: its state, counts, errors and warnings.

    Args:
        token: The run's token, from use, submit or a "still running" answer.

    Returns:
        The run's status. Its errors and warnings are cleaned of credentials a node may echo.
    """
    return clean_strings(encode(await client.get_task_status(token)))


async def monitor(
    client: Any,
    token: str,
    timeout: Annotated[float, Field(ge=0, le=MONITOR_MAX_SECONDS)] = MONITOR_DEFAULT_SECONDS,
) -> Dict[str, Any]:
    """Wait until a run is done, or until ``timeout`` seconds pass, and return its status.

    A run is done when it ends (completed or cancelled), when the engine no longer has it, or when
    nothing is in progress: none of its requests is open and at least one has finished. A pipe run
    an execute tool started is done once its output is in your store. The wait is on the engine's
    events for this run and on the runner's signal, never a polling loop.

    Args:
        token: The run's token, from use, submit or a "still running" answer.
        timeout: Seconds to wait before answering with the run's current status (default 30, at most 45).

    Returns:
        ``done``; ``reason`` (``ended``, ``finished``, ``idle``, ``gone`` or ``timeout``); the run's
        ``state``; and its last ``status``.
    """
    from rocketride.core.exceptions import CommandException

    runner = run_signals.event(token)
    changed = asyncio.Event()
    heard: Dict[str, Any] = {}

    def hear(message: Dict[str, Any]) -> None:
        body = message.get('body') or {}
        if body.get('controlId') != token:
            return
        if message.get('event') == 'apaevt_status_update':
            heard['status'] = body
            changed.set()
        elif message.get('event') == 'apaevt_task' and body.get('action') == 'end':
            heard['end'] = True
            changed.set()

    stop_hearing = client.subscribe_events(hear)
    key = {'token': token}
    subscribed = False
    try:
        try:
            await client.add_monitor(key, ['summary', 'task'])
            subscribed = True
            status = await client.get_task_status(token) or {}
        except CommandException:
            return _monitor_answer(token, True, 'gone', None)

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            reason = _verdict(token, status, bool(heard.get('end')))
            if reason:
                return _monitor_answer(token, True, reason, status)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return _monitor_answer(token, False, 'timeout', status)
            ours = run_signals.open(token) > 0
            waits = [asyncio.ensure_future(changed.wait())] + ([asyncio.ensure_future(runner.wait())] if ours else [])
            try:
                await asyncio.wait(waits, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for wait in waits:
                    wait.cancel()
            if ours and runner.is_set():
                try:
                    status = await client.get_task_status(token) or status
                except CommandException:
                    pass
                return _monitor_answer(token, True, 'finished', status)
            changed.clear()
            status = heard.get('status', status)
    finally:
        stop_hearing()
        if subscribed:
            try:
                await client.remove_monitor(key, ['summary', 'task'])
            except Exception:  # noqa: BLE001 - the subscription closes with the connection anyway
                pass


# ==== Files and database, one call each ============================================================

FS_READ_DEFAULT_BYTES = 40_000
FS_IO_MAX_BYTES = 1_000_000
Encoding = Literal['text', 'base64']


async def fs_read(
    client: Any,
    path: str,
    offset: Annotated[int, Field(ge=0)] = 0,
    length: Annotated[int, Field(ge=4, le=FS_IO_MAX_BYTES)] = FS_READ_DEFAULT_BYTES,
    encoding: Encoding = 'text',
) -> Dict[str, Any]:
    """Read part of a file in your store in one call.

    Args:
        path: The file's path in your store.
        offset: Byte offset to start at (default 0). Pass the last answer's ``next_offset`` to read on.
        length: Most bytes to read (default 40,000, at most 1,000,000).
        encoding: ``text`` for UTF-8 text, or ``base64`` for any file.

    Returns:
        ``content``, ``encoding``, ``offset``, ``next_offset``, ``size`` and ``eof``.
    """
    opened = await client.fs_open(path, 'r')
    handle = opened['handle']
    try:
        data = await client.fs_read(handle, offset, length)
    finally:
        await client.fs_close(handle, 'r')
    size = opened.get('size')
    eof = len(data) < length or (isinstance(size, int) and offset + len(data) >= size)
    if encoding == 'base64':
        content, used = base64.b64encode(data).decode('ascii'), len(data)
    else:
        decoder = codecs.getincrementaldecoder('utf-8')()
        try:
            content = decoder.decode(data, final=eof)
        except UnicodeDecodeError as exc:
            raise ValueError(
                f'{path} is not UTF-8 text at byte {offset + exc.start}: read it with encoding base64'
            ) from None
        used = len(data) - len(decoder.getstate()[0])
    return {
        'path': path,
        'content': content,
        'encoding': encoding,
        'offset': offset,
        'next_offset': offset + used,
        'size': size,
        'eof': eof,
    }


FS_LIST_DEFAULT = 200
FS_LIST_MAX = 500


def _page(items: List[Any], offset: int, limit: int) -> Dict[str, Any]:
    """One page of ``items``: ``total``, ``offset`` and ``next_offset`` (null on the last page)."""
    end = offset + limit
    return {'total': len(items), 'offset': offset, 'next_offset': end if end < len(items) else None}


async def fs_list_dir(
    client: Any,
    path: str = '',
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=FS_LIST_MAX)] = FS_LIST_DEFAULT,
) -> Dict[str, Any]:
    """List a folder in your store, a page at a time.

    Args:
        path: The folder's path in your store; empty for your store's root.
        offset: How many entries to skip (default 0). Pass the last answer's ``next_offset`` to list on.
        limit: Most entries to return (default 200, at most 500).

    Returns:
        ``entries`` (``name``, ``type``, and ``size`` and ``modified`` for a file), ``count`` (entries
        on this page), ``total``, ``offset`` and ``next_offset`` (null when this is the last page).
    """
    entries = ((await client.fs_list_dir(path)) or {}).get('entries') or []
    page = entries[offset : offset + limit]
    return {'entries': page, 'count': len(page), **_page(entries, offset, limit)}


async def fs_write(client: Any, path: str, content: str, encoding: Encoding = 'text') -> Dict[str, Any]:
    """Write a whole file to your store in one call, replacing any file at ``path``.

    Args:
        path: The file's path in your store.
        content: The whole file, as text or base64.
        encoding: ``text`` to write ``content`` as UTF-8, or ``base64`` to write its decoded bytes.

    Returns:
        ``path`` and the ``bytes`` written.
    """
    try:
        data = base64.b64decode(content, validate=True) if encoding == 'base64' else content.encode('utf-8')
    except binascii.Error as exc:
        raise ValueError(f'content is not valid base64: {exc}') from None
    if len(data) > FS_IO_MAX_BYTES:
        raise ValueError(f'{len(data)} bytes is over the 1 MB fs_write limit: send bigger files with upload_file')
    opened = await client.fs_open(path, 'w')
    handle = opened['handle']
    try:
        written = await client.fs_write(handle, data)
    except BaseException:
        try:
            await client.fs_close(handle, 'w')
        except Exception:  # noqa: BLE001 - the write's own error is the one to report
            pass
        raise
    await client.fs_close(handle, 'w')
    return {'path': path, 'bytes': written}


class Statement(BaseModel):
    """One statement of a transaction."""

    model_config = ConfigDict(extra='forbid')

    sql: str = Field(description='The SQL or Cypher statement.')
    params: Optional[List[Any]] = Field(None, description='Positional parameters for the statement.')


async def database_transaction(
    client: Any,
    token: str,
    statements: Annotated[List[Statement], Field(min_length=1)],
    node_id: str = '',
) -> Dict[str, Any]:
    """Run statements on a database node as one transaction: all are committed, or none.

    A rollback undoes only what the database can roll back: DDL on MySQL and MariaDB, and tables
    without transactions, stay changed.

    Args:
        token: The run token of an inline pipeline you started (from use).
        statements: The statements, run in order.
        node_id: The database node; empty lets the pipeline's first database node take it.

    Returns:
        ``committed`` and each statement's ``results``, in order.
    """
    results = []
    transaction = await client.database.transaction(token=token, node_id=node_id)
    async with transaction:
        for number, statement in enumerate(statements, start=1):
            try:
                results.append(await transaction.query(sql=statement.sql, params=statement.params))
            except Exception as exc:
                raise RuntimeError(f'statement {number} failed, so the transaction was rolled back: {exc}') from exc
    return {'committed': True, 'results': results}


# ==== send_files ===================================================================================


async def send_files(
    client: Any,
    token: Annotated[str, Field(min_length=1)],
    files: Annotated[List[str], Field(min_length=1)],
    params: Optional[Dict[str, Any]] = None,
) -> Any:
    """Send files from your store into an inline pipeline you started, each file as one input.

    The execute tool hands this call to the pipe runner (``tools/execute.py``, ``runs.py``), which
    reads each file as the caller and feeds it the way a published pipe's ``args.files`` are fed.
    This body only gives the call its schema.

    Args:
        token: The run token (a use or submit result's token) of an inline pipeline you started.
        files: Paths of files in your store, such as ones upload_file saved; each is sent as one input.
        params: Per-call parameter values by public name (the pipeline's parameters map).
    """
    raise RuntimeError('send_files runs through the pipe runner, not on its own')


APP_BUILD_MAX_WAIT_SECONDS = MONITOR_MAX_SECONDS


async def wait_for_app_build(
    client: Any,
    app_id: str,
    registry_version: int,
    timeout: Annotated[float, Field(ge=0, le=APP_BUILD_MAX_WAIT_SECONDS)] = MONITOR_DEFAULT_SECONDS,
) -> Optional[Dict[str, Any]]:
    """Wait for one app version's server build to finish, up to ``timeout`` seconds.

    Args:
        app_id: The app.
        registry_version: The version whose build to wait for.
        timeout: Seconds to wait (default 30, at most 45). Call again if the build is still going.

    Returns:
        The version's entry in the app's version list: ``buildStatus`` is ``ok`` once built, or
        still ``queued`` or ``building`` when the time ran out. A failed build raises.
    """
    try:
        return await asyncio.wait_for(client.wait_for_app_build(app_id, registry_version), timeout)
    except asyncio.TimeoutError:
        rows = await client.list_deployments(app_id)
        return next((row for row in rows if row.get('registryVersion') == registry_version), None)


# ==== Deploying from the store =====================================================================
# The browser's workspace layout (apps/rocket-ui/src/surfaces/workspace/vfs/workspace.ts): pipelines
# under .projects/, apps under .projects/.appdev/<slug>-ui, both in the user's dev team's folder
# while that team is in their org, else in their own tree.

_PIPELINES_DIR = '.projects'
_APPS_DIR = '.projects/.appdev'
_SKIPPED_DIRS = frozenset({'node_modules', 'dist', 'build', '.git'})
_SAFE_TEAM_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
_READ_MANY_PATHS = 256
_READ_MANY_BYTES = 32 * 1024 * 1024


def _workspace(client: Any) -> str:
    """The store prefix the browser roots the caller's workspace at."""
    info = client.get_account_info() or {}
    team = info.get('devTeam') or ''
    teams = (info.get('organization') or {}).get('teams') or []
    in_org = any(isinstance(t, dict) and t.get('id') == team for t in teams)
    return f'=team/{team}/' if team and _SAFE_TEAM_ID.match(team) and in_org else ''


def _store_path(path: str) -> str:
    clean = path.replace('\\', '/').strip('/')
    if not clean or '..' in clean.split('/'):
        raise ValueError(f'"{path}" is not a path in your store')
    return clean


async def _names(client: Any, folder: str) -> set:
    """The lower-cased names in a store folder, empty when it does not exist."""
    if not (await client.fs_stat(folder)).get('exists'):
        return set()
    return {entry['name'].lower() for entry in (await client.fs_list_dir(folder)).get('entries') or []}


async def _walk(client: Any, root: str) -> Dict[str, int]:
    """Every file under ``root`` (relative path to size), skipping the folders the browser's packer skips."""
    from ai.account.app_deploy import _ZIP_MAX_FILES

    found: Dict[str, int] = {}
    pending = ['']
    while pending:
        rel = pending.pop()
        listing = await client.fs_list_dir(f'{root}/{rel}' if rel else root)
        for entry in listing.get('entries') or []:
            name = entry['name']
            child = f'{rel}/{name}' if rel else name
            if entry.get('type') == 'dir':
                if name not in _SKIPPED_DIRS:
                    pending.append(child)
            elif name != '.dirmarker':
                found[child] = int(entry.get('size') or 0)
        if len(found) > _ZIP_MAX_FILES:
            raise ValueError(f'"{root}" holds more than {_ZIP_MAX_FILES} files, more than an app deploy takes')
    return found


async def _read(client: Any, root: str, sizes: Dict[str, int]) -> Dict[str, bytes]:
    """Read files under ``root`` with ``fs_read_many``, in batches inside its path and byte limits."""
    batches: List[List[str]] = []
    used = 0
    for rel in sorted(sizes):
        if not batches or len(batches[-1]) == _READ_MANY_PATHS or used + sizes[rel] > _READ_MANY_BYTES:
            batches.append([])
            used = 0
        batches[-1].append(rel)
        used += sizes[rel]
    contents: Dict[str, bytes] = {}
    for batch in batches:
        for rel, result in zip(batch, await client.fs_read_many([f'{root}/{rel}' for rel in batch])):
            if not result.get('ok'):
                raise ValueError(f'{root}/{rel} could not be read: {result.get("error")}')
            contents[rel] = result['data']
    return contents


async def _read_beside(client: Any, folder: str, rel: str, cap: int) -> bytes:
    """One file a pipe declares or its README references, under its cap, never above the pipe's folder."""
    from rocketride._pipe_bundle import normalize_posix_path

    rel = normalize_posix_path(rel)
    if not rel or rel.split('/')[0] == '..':
        raise ValueError(f"{rel or '(empty)'} resolves outside the pipe file's folder")
    [result] = await client.fs_read_many([f'{folder}/{rel}' if folder else rel])
    if not result.get('ok'):
        raise ValueError(f'{rel} does not exist beside the pipe')
    if len(result['data']) > cap:
        raise ValueError(f'{rel} exceeds {cap} bytes')
    return result['data']


def _zip(entries: List[Tuple[str, bytes]]) -> bytes:
    """A deploy zip: entries in the given order, with the SDK's fixed timestamp and mode."""
    from rocketride._pipe_bundle import ZIP_ENTRY_DATE_TIME

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for rel, data in entries:
            info = zipfile.ZipInfo(rel, date_time=ZIP_ENTRY_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


async def read_pipe(client: Any, pipe_path: str) -> Tuple[str, Dict[str, Any], bytes]:
    """The ``.pipe`` file at ``pipe_path`` in the caller's store: its store path, its pipeline and its bytes."""
    from rocketride._json_numbers import parse_finite_float, reject_json_constant

    path = _store_path(pipe_path)
    base = path.rpartition('/')[2]
    if not base.endswith('.pipe'):
        raise ValueError(f'{pipe_path} is not a .pipe file')
    [read] = await client.fs_read_many([path])
    if not read.get('ok'):
        raise ValueError(f'{pipe_path} does not exist')
    pipe_bytes = read['data']
    try:
        pipe = json.loads(
            pipe_bytes.decode('utf-8'), parse_float=parse_finite_float, parse_constant=reject_json_constant
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f'{base} is not valid JSON: {exc}') from exc
    if not isinstance(pipe, dict):
        raise ValueError(f'{base} must hold a JSON object')
    return path, pipe, pipe_bytes


async def deploy_add_pipe(
    client: Any, pipe_path: str, comment: Optional[str] = None, deploy_to: Optional[str] = None
) -> Any:
    """Pack one pipeline from your store, with its README, icon and README images, and deploy it.

    The pipe's ``store`` block names its README and icon, at paths beside the ``.pipe`` file. A
    pipe without one gets the default block. The new version is the next one in the registry.

    Args:
        pipe_path: The ``.pipe`` file's path in your store (``create_pipe`` returns it).
        comment: What changed, kept with the version.
        deploy_to: A target to deploy the new version to at once: ``@me``, ``@<team>``,
            ``=team/<id>`` or ``@public``.

    Returns:
        ``artifact``, plus ``deployment`` when ``deploy_to`` was given.
    """
    from rocketride._app_pack import MAX_ZIP_BYTES
    from rocketride._pipe_bundle import (
        MAX_ICON_BYTES,
        MAX_PIPE_README_BYTES,
        MAX_README_IMAGE_BYTES,
        default_store_block,
        normalize_posix_path,
        pipe_store_files,
        validate_store_block,
    )

    path, pipe, pipe_bytes = await read_pipe(client, pipe_path)
    folder, _, base = path.rpartition('/')

    if 'store' in pipe:
        packed_pipe, packed_bytes = pipe, pipe_bytes
    else:
        block = default_store_block()
        if block.get('readme'):
            readme_path = f'{folder}/{normalize_posix_path(block["readme"])}' if folder else block['readme']
            if not (await client.fs_stat(readme_path)).get('exists'):
                del block['readme']
        packed_pipe = {**pipe, 'store': block}
        packed_bytes = (json.dumps(packed_pipe, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
    store = validate_store_block(packed_pipe['store'])
    pipeline = {**packed_pipe, 'name': str(pipe.get('name') or base[: -len('.pipe')])}

    entries: Dict[str, bytes] = {}
    readme_rel = normalize_posix_path(store['readme']) if store.get('readme') else None
    readme_text = None
    if readme_rel:
        entries[readme_rel] = await _read_beside(client, folder, readme_rel, MAX_PIPE_README_BYTES)
        readme_text = entries[readme_rel].decode('utf-8', errors='replace')
    if store.get('icon'):
        icon_rel = normalize_posix_path(store['icon'])
        entries[icon_rel] = await _read_beside(client, folder, icon_rel, MAX_ICON_BYTES)
    for rel in pipe_store_files(store, readme_text, readme_rel)['referenced']:
        if rel in entries or rel == base:
            continue
        if rel.endswith('.pipe') and '/' not in rel:
            raise ValueError(f'{rel} is another pipeline at the root: a README may not reference a sibling .pipe')
        entries[rel] = await _read_beside(client, folder, rel, MAX_README_IMAGE_BYTES)

    data = _zip([(base, packed_bytes), *sorted(entries.items())])
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError(f'The pipe zips to {len(data)} bytes, over the {MAX_ZIP_BYTES} byte upload cap')
    return await client.deploy.add(pipeline, kind='pipe', data=data, comment=comment, deploy_to=deploy_to)


def _app_manifest(package_json: Optional[bytes]) -> Tuple[Optional[Dict[str, Any]], str]:
    """``appManifest`` from package.json bytes, or None and why not."""
    if package_json is None:
        return None, 'package.json is missing'
    try:
        package = json.loads(package_json.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as exc:
        return None, f'package.json is not valid JSON: {exc}'
    manifest = package.get('appManifest') if isinstance(package, dict) else None
    return (manifest, '') if isinstance(manifest, dict) else (None, 'package.json has no appManifest block')


def _include_refusal(manifest: Dict[str, Any]) -> str:
    include = manifest.get('include')
    if not include:
        return ''
    return (
        'appManifest.include names folders outside the app, which a deploy from the store does not carry: '
        'move them into the app folder or deploy from the CLI'
    )


async def deploy_add_app(
    client: Any, app_root: str, comment: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None
) -> Any:
    """Pack an app folder's source from your store and deploy it as the app's next version.

    Packs what the App Builder packs: every file in the folder except ``node_modules``, ``dist``,
    ``build`` and ``.git``, with ``package.json`` at the zip's root. A ``.env`` file, or an
    ``.npmrc`` holding a registry token, refuses the deploy. The server builds the app.

    Args:
        app_root: The app folder's path in your store (``create_app`` returns it).
        comment: What changed, kept with the version.
        metadata: Extra deploy metadata; the app's ``projectId`` is added when it has one.

    Returns:
        ``artifact``: the new version.
    """
    from ai.account.app_deploy import _ZIP_MAX_UNPACKED
    from rocketride._app_pack import MAX_ZIP_BYTES, env_file_refusal, is_env_file, is_npmrc_file, npmrc_holds_token
    from rocketride._app_pack import npmrc_token_refusal

    root = _store_path(app_root)
    sizes = await _walk(client, root)
    if not sizes:
        raise ValueError(f'Nothing to pack under "{root}": the folder is empty or missing')
    env_file = next((rel for rel in sorted(sizes) if is_env_file(rel)), None)
    if env_file is not None:
        raise ValueError(env_file_refusal(env_file))
    if sum(sizes.values()) > _ZIP_MAX_UNPACKED:
        raise ValueError(f'"{root}" holds more than {_ZIP_MAX_UNPACKED} bytes, more than an app deploy takes')
    contents = await _read(client, root, sizes)
    token_file = next(
        (rel for rel in sorted(contents) if is_npmrc_file(rel) and npmrc_holds_token(contents[rel])), None
    )
    if token_file is not None:
        raise ValueError(npmrc_token_refusal(token_file))
    manifest, why = _app_manifest(contents.get('package.json'))
    if manifest is None:
        raise ValueError(why)
    if _include_refusal(manifest):
        raise ValueError(_include_refusal(manifest))

    data = _zip(sorted(contents.items()))
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError(f'The app zips to {len(data)} bytes, over the {MAX_ZIP_BYTES} byte upload cap')
    project_id = manifest.get('projectId')
    if not (isinstance(project_id, str) and project_id):
        slug = str(manifest.get('id') or '').rsplit('.', 1)[-1]
        try:
            project_id = json.loads(contents.get(f'{slug}.rrapp', b'{}')).get('projectId')
        except (ValueError, AttributeError):
            project_id = None
    merged = {**({'projectId': project_id} if isinstance(project_id, str) and project_id else {}), **(metadata or {})}
    return await client.deploy.add(kind='app', data=data, metadata=merged or None, comment=comment)


async def deploy_create_pipe(client: Any, pipe_id: str, name: Optional[str] = None) -> Dict[str, Any]:
    """Create a pipeline folder in your store, where the browser's Pipelines view keeps it.

    Writes ``<pipe_id>.pipe`` with the default ``store`` block, a starter ``README.md`` and an
    empty ``assets`` folder. Write a real README before deploying it to anyone.

    Args:
        pipe_id: The pipeline id: letters, digits, ``_`` or ``-``.
        name: Display name (default: the id).

    Returns:
        ``folder``, ``pipePath`` and ``files``, as store paths.
    """
    from rocketride._pipe_bundle import _PIPE_ID_RE, default_store_block, pipe_readme_stub
    from rocketride.types.pipeline import PIPELINE_FORMAT_SCHEMA

    if not _PIPE_ID_RE.match(pipe_id):
        raise ValueError(f'Pipeline id "{pipe_id}" is invalid: one dot-free segment of letters, digits, _ or -')
    parent = f'{_workspace(client)}{_PIPELINES_DIR}'
    if pipe_id.lower() in await _names(client, parent):
        raise ValueError(f'"{parent}/{pipe_id}" already exists: pick another id')
    folder = f'{parent}/{pipe_id}'
    display = name or pipe_id
    pipe = {
        'components': [],
        'schema': PIPELINE_FORMAT_SCHEMA,
        'project_id': pipe_id,
        'name': display,
        'description': '',
        'store': default_store_block(),
    }
    files = [
        (f'{folder}/{pipe_id}.pipe', json.dumps(pipe, indent=2) + '\n'),
        (f'{folder}/README.md', pipe_readme_stub(display)),
    ]
    for path, text in files:
        await client.fs_write_string(path, text)
    await client.fs_mkdir(f'{folder}/assets')
    return {'folder': folder, 'pipePath': files[0][0], 'files': [path for path, _ in files]}


async def deploy_create_app(
    client: Any,
    slug: str,
    template: str = 'Blank',
    display_name: Optional[str] = None,
    sidebar: bool = False,
    status_footer: bool = True,
    doc_tabs: bool = False,
) -> Dict[str, Any]:
    """Create an app folder in your store from a template, where the App Builder keeps it.

    Renders the App Builder's own templates into ``<slug>-ui``. The server installs and builds
    the app when it is deployed.

    Args:
        slug: The app's slug: a lowercase letter, then letters, digits, ``-`` or ``_``.
        template: ``Blank`` or ``Dashboard``.
        display_name: Display name (default: the slug, title-cased).
        sidebar: A navigation sidebar on the left.
        status_footer: A status bar across the bottom.
        doc_tabs: A document tab strip across the content area.

    Returns:
        ``appId``, ``folder`` and ``files``, as store paths.
    """
    from rocketride._app_scaffold import _SLUG_RE, TEMPLATE_NAMES, FrameOptions, TemplateVars, render_template

    if not _SLUG_RE.match(slug):
        raise ValueError(f'App slug "{slug}" is invalid: a lowercase letter, then letters, digits, - or _')
    if template not in TEMPLATE_NAMES:
        raise ValueError(f'Unknown template "{template}": use one of {", ".join(TEMPLATE_NAMES)}')
    parent = f'{_workspace(client)}{_APPS_DIR}'
    if f'{slug}-ui'.lower() in await _names(client, parent):
        raise ValueError(f'"{parent}/{slug}-ui" already exists: pick another slug')
    folder = f'{parent}/{slug}-ui'
    name = (
        display_name
        if display_name is not None
        else re.sub(r'\b[a-z]', lambda m: m.group(0).upper(), re.sub(r'[-_]+', ' ', slug))
    )
    rendered = dict(
        render_template(
            template,
            TemplateVars(
                app_id=slug,
                app_name=name,
                module_id=re.sub(r'[.-]', '_', slug),
                port=3011,
                preview_url=f'/?appid={slug}&rrdev=1',
            ),
            FrameOptions(sidebar=sidebar, status_footer=status_footer, doc_tabs=doc_tabs),
        )
    )
    package = json.loads(rendered['package.json'])
    package['appManifest']['projectId'] = str(uuid.uuid4())
    rendered['package.json'] = json.dumps(package, indent=2, ensure_ascii=False) + '\n'
    for rel, text in rendered.items():
        await client.fs_write_string(f'{folder}/{rel}', text)
    return {'appId': slug, 'folder': folder, 'files': [f'{folder}/{rel}' for rel in rendered]}


def _asset_problem(declared: str, files: Dict[str, int]) -> str:
    """Why a manifest asset path would not reach the server (the SDK's ``app_asset_file`` rules), or ''."""
    from rocketride._app_pack import SERVER_ASSET_CHARS

    spelled = declared.replace('\\', '/').strip()
    segments = [part for part in spelled.split('/') if part not in ('', '.')]
    if spelled.startswith('/') or ':' in spelled:
        return 'is an absolute path, and the server carries only a path inside the app folder'
    if '..' in segments:
        return 'has a ".." segment, which the server refuses, so the asset would be dropped'
    if not SERVER_ASSET_CHARS.match(spelled):
        return 'uses a character the server refuses in an asset path'
    carried = '/'.join(segments)
    if carried in files:
        return ''
    if any(part in _SKIPPED_DIRS for part in segments[:-1]):
        return 'is in a folder the pack leaves out'
    return 'does not exist in the app folder'


async def deploy_verify_app(client: Any, app_root: str) -> Any:
    """Check an app folder in your store for everything deploying it needs, without deploying.

    Args:
        app_root: The app folder's path in your store.

    Returns:
        ``ok``, the ``checks`` (``id``, ``ok``, ``note``), ``file_count`` and ``uncompressed_bytes``.
    """
    from ai.account.app_deploy import _ZIP_MAX_UNPACKED
    from rocketride._app_pack import _APP_SLUG_RE, app_slug_of, env_file_refusal, is_env_file, is_npmrc_file
    from rocketride._app_pack import npmrc_holds_token, npmrc_token_refusal
    from rocketride.types.deploy import AppVerifyCheck, AppVerifyReport

    root = _store_path(app_root)
    sizes = await _walk(client, root)
    checks: List[AppVerifyCheck] = []
    read_now = {rel: size for rel, size in sizes.items() if rel == 'package.json' or is_npmrc_file(rel)}
    contents = await _read(client, root, read_now)
    manifest, why = _app_manifest(contents.get('package.json'))
    checks.append(AppVerifyCheck('manifest', manifest is not None, why or 'appManifest present'))
    if manifest is not None:
        app_id = manifest.get('id') if isinstance(manifest.get('id'), str) else ''
        ok_id = bool(app_id) and bool(_APP_SLUG_RE.match(app_slug_of(app_id)))
        checks.append(
            AppVerifyCheck(
                'id',
                ok_id,
                f'slug "{app_slug_of(app_id)}"' if ok_id else f'appManifest.id "{app_id}" is not an app slug',
            )
        )
        name = manifest.get('name') if isinstance(manifest.get('name'), str) else ''
        checks.append(
            AppVerifyCheck(
                'name',
                bool(name.strip()),
                f'display name "{name}"' if name.strip() else 'appManifest.name is missing or empty',
            )
        )
        for key in ('icon', 'readme'):
            declared = manifest.get(key) if isinstance(manifest.get(key), str) else ''
            problem = _asset_problem(declared, sizes) if declared else ''
            checks.append(
                AppVerifyCheck(
                    key,
                    not problem,
                    f'{key} "{declared}" {problem}' if problem else f'{key} {"ok" if declared else "not declared"}',
                )
            )
        refusal = _include_refusal(manifest)
        checks.append(AppVerifyCheck('include', not refusal, refusal or 'no include entries'))
    env_file = next((rel for rel in sorted(sizes) if is_env_file(rel)), None)
    token_file = next(
        (rel for rel in sorted(contents) if is_npmrc_file(rel) and npmrc_holds_token(contents[rel])), None
    )
    if env_file is not None or token_file is not None:
        checks.append(
            AppVerifyCheck(
                'env-files', False, env_file_refusal(env_file) if env_file else npmrc_token_refusal(token_file)
            )
        )
    total = sum(sizes.values())
    pack_ok = 0 < len(sizes) and total <= _ZIP_MAX_UNPACKED
    checks.append(
        AppVerifyCheck(
            'pack',
            pack_ok,
            f'{len(sizes)} files, {total} bytes'
            + ('' if pack_ok else f' (needs at least 1 file and at most {_ZIP_MAX_UNPACKED} bytes)'),
        )
    )
    return AppVerifyReport(
        ok=all(check.ok for check in checks), checks=checks, file_count=len(sizes), uncompressed_bytes=total
    )


# ==== Components and traces ========================================================================


COMPONENTS_DEFAULT = 50
COMPONENTS_MAX = 100


async def list_components(
    client: Any,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=COMPONENTS_MAX)] = COMPONENTS_DEFAULT,
) -> Dict[str, Any]:
    """List the components ready to use now, with your connections, a page at a time.

    Ready means a component needs no connection, takes its secret in its own settings, or runs on
    a connection whose default name (``connectionName``) finds an active one for you. A
    component that runs on a connection names it in its config: write ``"connection": "<name>"``
    there, with ``connectionName`` or another connection of ``connectionType``.

    Args:
        offset: How many components to skip (default 0). Pass the last answer's ``next_offset`` to list on.
        limit: Most components to return (default 50, at most 100).

    Returns:
        ``components`` (``name``, ``category``, ``summary``, and ``connectionType`` and
        ``connectionName`` for one that runs on a connection), ``total``, ``offset`` and
        ``next_offset`` (null when this is the last page), and a ``note`` when some components
        still need a connection.
    """
    from . import credentials as credentials_mod

    summaries = ((await client.get_services()) or {}).get('services') or {}
    catalog = credentials_mod.catalog_from_summaries(summaries)
    kinds = credentials_mod.connection_kinds(list(catalog.values()))
    connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None
    components: List[Dict[str, Any]] = []
    waiting = 0
    for name, summary in summaries.items():
        if not isinstance(summary, dict):
            continue
        entry = {'name': name, 'category': summary.get('classType'), 'summary': summary.get('description')}
        spec = catalog.get(name)
        if spec is not None and spec.connection is not None:
            state = credentials_mod.evaluate(spec, connections)
            if state['status'] != credentials_mod.CONNECTED:
                waiting += 1
                continue
            entry['connectionType'] = spec.connection
            entry['connectionName'] = state['connectionName']
        components.append(entry)
    result: Dict[str, Any] = {'components': components[offset : offset + limit], **_page(components, offset, limit)}
    if waiting:
        result['note'] = (
            f'{waiting} more components need a connection first: get_services lists every component, '
            "and describe_component gives one's setup steps."
        )
    return result


# A catalog page stops before its rows pass this many characters (a longer row comes alone), so with its keys
# it stays under handlers.RESULT_CHARS
CATALOG_PAGE_CHARS = 30_000


def _fitting(rows: List[Any], offset: int, limit: int) -> int:
    """How many of ``rows`` from ``offset`` one page holds.

    At most ``limit``, and as many as fit in ``CATALOG_PAGE_CHARS`` characters of JSON, measured as
    the result is, but at least one.
    """
    count, chars = 0, 0
    for row in rows[offset : offset + limit]:
        chars += len(json.dumps(row, default=str))
        if count and chars > CATALOG_PAGE_CHARS:
            break
        count += 1
    return count


async def get_services(
    client: Any,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=COMPONENTS_MAX)] = COMPONENTS_DEFAULT,
) -> Dict[str, Any]:
    """List every component served to you, whether or not its connection is set up, a page at a time.

    Args:
        offset: How many components to skip (default 0). Pass the last answer's ``next_offset`` to list on.
        limit: Most components to return (default 50, at most 100). A page stops sooner at 30,000 characters.

    Returns:
        ``services`` (each component's summary by name, without ``icon``: the icon table it points
        into is not sent), ``total``, ``offset`` and ``next_offset`` (null when this is the last page).
    """
    summaries = ((await client.get_services()) or {}).get('services') or {}
    rows = [
        (name, {key: value for key, value in summary.items() if key != 'icon'}) for name, summary in summaries.items()
    ]
    count = _fitting(rows, offset, limit)
    return {'services': dict(rows[offset : offset + count]), **_page(rows, offset, count)}


async def credentials_types(
    client: Any,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=COMPONENTS_MAX)] = COMPONENTS_DEFAULT,
) -> Dict[str, Any]:
    """List the kinds of connection there are, each with its standard name, a page at a time.

    Args:
        offset: How many kinds to skip (default 0). Pass the last answer's ``next_offset`` to list on.
        limit: Most kinds to return (default 50, at most 100). A page stops sooner at 30,000 characters.

    Returns:
        ``types`` (each with its label, standard name, description and fields), ``total``, ``offset``
        and ``next_offset`` (null when this is the last page).
    """
    types = await client.credentials.types()
    count = _fitting(types, offset, limit)
    return {'types': types[offset : offset + count], **_page(types, offset, count)}


async def describe_component(client: Any, name: str) -> Dict[str, Any]:
    """Describe one component: its settings schema, lanes and whether its connection is ready.

    Args:
        name: The component's name, from list_components or get_services.

    Returns:
        The component's definition, plus ``credentials``, its connection readiness and setup
        steps, for one that runs on a connection. Its config names the connection: write
        ``"connection": "<name>"`` there (``credentials.connectionName`` is its default name).
    """
    from . import credentials as credentials_mod
    from .errors import ToolError

    service = await client.get_service(name)
    if service is None:
        raise ToolError('NotFound', f'There is no component named {name}.', 'Call list_components for the names.')
    result = dict(service)
    spec = credentials_mod.catalog_from_definitions({name: service}).get(name)
    if spec is not None:
        kinds = credentials_mod.connection_kinds([spec])
        connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None
        result['credentials'] = credentials_mod.describe_state(spec, credentials_mod.evaluate(spec, connections))
    return result


_TRACES_GONE = 'Runs are kept 30 days, or less under the log caps. Run the pipeline again for a fresh trace.'


async def log_traces(
    client: Any,
    project_id: str,
    source: str,
    team_id: str = '',
    n: Annotated[int, Field(ge=1, le=50)] = 20,
    chapter_begin_seq: Optional[int] = None,
) -> Dict[str, Any]:
    """List summaries of a run's traces: one per file or document that went through the pipeline.

    Args:
        project_id: The pipeline's project id.
        source: The source component id.
        team_id: A published run's scope: the ``teamId`` of its ``deploy.list`` row, unchanged
            (``=user/<your id>`` for your ``@me`` publication). Empty only for a pipeline you sent inline.
        n: Most traces to return (default 20, at most 50).
        chapter_begin_seq: A past run's ``beginSeq`` from ``log.chapters``; empty for the latest run.

    Returns:
        ``traces`` (finished) and ``open`` (still running), each with the ``beginSeq`` that
        ``log_trace`` takes.
    """
    from .errors import ToolError

    session = client.log.open_event_stream(project_id, source, team_id=team_id)
    try:
        if chapter_begin_seq is None:
            await session.seek('live')
        else:
            chapters = ((await client.log.chapters(project_id, source, team_id=team_id)) or {}).get('chapters') or []
            chapter = next((c for c in chapters if c.get('beginSeq') == chapter_begin_seq), None)
            if chapter is None:
                raise ToolError('NotFound', f'Run {chapter_begin_seq} was not found or has expired.', _TRACES_GONE)
            await session.seek(chapter.get('endTime') or 'live')
        found = (await session.get_traces(n)) or {}
    finally:
        session.close_event_stream()
    result = {'traces': found.get('closed') or [], 'open': found.get('open') or []}
    if not result['traces'] and not result['open']:
        result['note'] = "No traces were recorded. The run may have used pipelineTraceLevel 'none'."
    return result


async def log_trace(client: Any, project_id: str, source: str, begin_seq: int, team_id: str = '') -> Dict[str, Any]:
    """Read one trace: a summary plus every step it took through the pipeline, with lane data.

    Args:
        project_id: The pipeline's project id.
        source: The source component id.
        begin_seq: The trace's ``beginSeq``, from ``log_traces``.
        team_id: A published run's scope: the ``teamId`` of its ``deploy.list`` row, unchanged
            (``=user/<your id>`` for your ``@me`` publication). Empty only for a pipeline you sent inline.

    Returns:
        ``summary`` and ``events``.
    """
    from .errors import ToolError

    session = client.log.open_event_stream(project_id, source, team_id=team_id)
    try:
        await session.seek('live')
        try:
            found = (await session.get_trace(begin_seq)) or {}
        except KeyError:
            raise ToolError('NotFound', f'Trace {begin_seq} was not found or has expired.', _TRACES_GONE) from None
    finally:
        session.close_event_stream()
    return {'summary': found.get('summary'), 'events': found.get('events') or []}


def encode(value: Any) -> Any:
    """``value`` as JSON: bytes as ``{"base64": ...}``, dataclasses and models as objects, anything else as text."""
    if isinstance(value, (bytes, bytearray)):
        return {'base64': base64.b64encode(bytes(value)).decode('ascii')}
    if isinstance(value, BaseModel):
        return encode(value.model_dump(mode='json'))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return encode(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(key): encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [encode(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def get_account_info(client: Any) -> Dict[str, Any]:
    """Who you are signed in as: your profile, org, teams and team order.

    Returns:
        The sign-in identity, without ``userToken``: that is a durable key, and a tool result
        lands in the chat.
    """
    return {key: value for key, value in (client.get_account_info() or {}).items() if key != 'userToken'}


async def get_tasks(client: Any) -> List[Dict[str, Any]]:
    """Your active tasks.

    Returns:
        Each task without its ``pipeline``, whose node settings can hold secrets.
    """
    return [{key: value for key, value in row.items() if key != 'pipeline'} for row in await client.get_tasks() or []]


# The functions that are ours, by the name the model calls. Each takes the caller's SDK client first.
HELPERS: Dict[str, Callable[..., Any]] = {
    'get_account_info': get_account_info,
    'monitor': monitor,
    'fs_read': fs_read,
    'fs_write': fs_write,
    'database.transaction': database_transaction,
    'wait_for_app_build': wait_for_app_build,
    'deploy.add_pipe': deploy_add_pipe,
    'deploy.add_app': deploy_add_app,
    'deploy.create_pipe': deploy_create_pipe,
    'deploy.create_app': deploy_create_app,
    'deploy.verify_app': deploy_verify_app,
    'list_components': list_components,
    'get_services': get_services,
    'credentials.types': credentials_types,
    'describe_component': describe_component,
    'scaffold_node': scaffold_node,
    'log_traces': log_traces,
    'log_trace': log_trace,
    'send_files': send_files,
    'get_tasks': get_tasks,
    'get_task_status': get_task_status,
    'fs_list_dir': fs_list_dir,
}
