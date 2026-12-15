# Copyright 2026 Aparavi Software AG. MIT License.
"""The three execute tools: ``execute_read``, ``execute_write`` and ``execute_destructive``.

Each takes ``{kind, name, args}`` and runs one RocketRide function from the function table
(``functions.py``), as the caller, through the Python SDK. A tool runs only the functions of its
own kind (``TOOL_FOR_KIND``); any other gets an error naming the right tool.

Before running, the server asks the user first, through MCP's round-trip question (2026-07-28
``input_required`` with an elicitation), when the function deletes (``kind: delete``) or when the
change it makes reaches ``@org`` or ``@public`` (its row's ``target``). Declining stops the call.
A client that cannot show the question runs the call if the account allows it (Dylan, 12-07):
the destructive tool's marks still make apps ask on their own.

A call that gets no answer from the engine within ``CALL_SECONDS`` returns a ``Timeout`` error.

``kind: "pipe"`` runs a published pipe by its address. The server first reads the pipe's
``interfaces()`` as the caller: the version that would run, its permission (the most permissive of
its nodes') and its parameters. It refuses the wrong tool with the same error a function gets, and
any parameter the pipe does not let a model set (``tool: false``), and asks first when the pipe is
destructive. Then the runner (``runs.py``) runs that rung and version, so the check and the run see
the same pipe; the 45-second answer, or an MCP task, takes the place of ``CALL_SECONDS`` there.
The functions in ``_ADDRESS_ARGS`` (``submit``, the ones that feed a run, ``tool``, ``database.*``
and ``restart``) take an inline pipeline or the run token of one, never a pipe's address or a
published pipe's run, so none of them runs a published pipe or reaches its run past that check.
``deploy.run``, which starts a deployed pipe's source now, gets the same check (its row's
``starts_pipe``): the version its deployment points at, read as the caller, decides its tool and
whether it asks.
No function here takes an app's own pipe (``app``), and those take no run of one either: running
published apps isn't part of this server.

``send_files`` takes paths in the caller's store, never on the engine's disk. Once the run token
passes the same check, it goes through the pipe path's file code: each path must be a file the
caller can read, and the runner reads it as the caller and sends it as one input, with the same
45-second answer or MCP task.
"""

import asyncio
import contextlib
import hashlib
import json
from typing import Any, AsyncIterator, Dict, List, Literal, NamedTuple, Optional

import mcp.types as types
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .. import identity
from ..errors import ToolError, declined, invalid_arguments, unknown_function, wrong_tool
from ..functions import APP_PIPE_PARAM, Function, encode
from ..runs import owner_of, wants_task
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry

TOOL_FOR_KIND = {'read': 'execute_read', 'write': 'execute_write', 'delete': 'execute_destructive'}

# A pipe's permission, the most any of its nodes can do, names its tool the way a function's kind does.
TOOL_FOR_PERMISSION = {'read': 'execute_read', 'write': 'execute_write', 'destructive': 'execute_destructive'}

# Arguments through which a function would run a published pipe or reach its run: by its address, or
# by a run's token. submit's name is only ever an address here; the others also take a run's token.
_ADDRESS_ARGS = {
    'submit': ('name',),
    'send': ('token',),
    'chat': ('token',),
    'send_files': ('token',),
    'tool': ('address', 'token'),
    'database.query': ('token',),
    'database.transaction': ('token',),
    'database.dialect': ('token',),
    'restart': ('token',),
}

# The function that sends store files into an inline run, through the runner as a pipe run's files.
_STORE_FILES = 'send_files'

# The most one call waits on the engine; monitor and wait_for_app_build wait at most 45 seconds.
CALL_SECONDS = 120

_CONFIRM = 'confirm'
_PROMPT_ARGS_CHARS = 600
_PAGING_ARGS = ('page', 'page_size', 'offset', 'length', 'max_events', 'max_bytes', 'cursor', 'from_seq', 'n', 'limit')

_SHARED = (
    'Pass {kind: "function", name, args}: search gives the name and the schema args must match. '
    'To run a published pipe, pass {kind: "pipe", name: "<developerId>.<pipelineId>", args: {text, files, '
    'params}}: text is one input, files are paths in your store (each one input), and params sets the '
    'parameters the pipe lets a model set. A function or pipe of another kind returns an error naming the '
    'tool that runs it. A pipe still running after 45 seconds answers status "running" with its token and '
    'output_path and keeps going: call monitor with the token until it is done, then fs_read output_path. '
    'The result is {ok: true, result}; a failure is {ok: false, error_type, message, hint}. '
    'RocketRide API docs: https://docs.rocketride.ai'
)

DESCRIPTIONS = {
    'execute_read': (
        'Run a RocketRide function that only reads: list and describe components, check runs, read '
        'logs, traces and files in your store, and look up deployments, connections, account and '
        'billing. Also runs published pipes whose nodes only read; those runs still spend credits. ' + _SHARED
    ),
    'execute_write': (
        'Run a RocketRide function that changes something: start, feed, restart or stop pipeline '
        'runs, save templates and files, deploy, schedule and publish pipelines and apps. Runs spend '
        "credits, and a pipeline's nodes can call outside services. A change aimed at @org or @public "
        'asks the user first in apps that can show the question; if they decline, the call stops with '
        'error_type Declined. To publish a '
        'pipe, deploy.create_pipe makes its folder; write the pipeline into the .pipe file it returns and a '
        'real README.md beside it, then deploy it with deploy.add_pipe. Also runs published pipes whose nodes '
        'change something. ' + _SHARED
    ),
    'execute_destructive': (
        "Run a RocketRide function that deletes something or can't be undone: delete files, folders, "
        'templates, logs, deployments or connections, run raw database statements, call a node tool '
        'directly, reply to a store reviewer, or run a published pipe with a node that can delete or cannot '
        'be undone. The server asks the user before every call in apps that can show the question; if they '
        'decline, the call stops with error_type Declined, and you should not retry unless the user '
        'asks. ' + _SHARED
    ),
}

HINTS = {
    'execute_read': ToolHints(
        read_only=True,
        destructive=False,
        open_world=True,
        reason='Runs only functions marked read, which change nothing. Open world because read pipes, once '
        'they run here, can reach outside services.',
    ),
    'execute_write': ToolHints(
        read_only=False,
        destructive=True,
        open_world=True,
        reason='Runs functions that change state, including overwrites (fs_write, schedules, profile), and '
        'starts billable runs whose nodes can reach any service the pipeline names.',
    ),
    'execute_destructive': ToolHints(
        read_only=False,
        destructive=True,
        open_world=True,
        reason='Runs only functions that delete or cannot be undone: deletes, raw database statements, direct '
        'node tool calls and messages to store reviewers. The server asks before each call.',
    ),
}


class ExecuteArgs(BaseModel):
    """The arguments every execute tool takes."""

    model_config = ConfigDict(extra='forbid')

    kind: Literal['function', 'pipe'] = Field(
        description='"function" for a RocketRide function, or "pipe" for a published pipe by its address.'
    )
    name: str = Field(
        min_length=1,
        description="The function name from search, such as fs_read or deploy.list, or the pipe's address, such "
        'as acme.summarize.',
    )
    args: Dict[str, Any] = Field(
        default_factory=dict,
        description="The function's arguments, matching the schema search returned. For a pipe: text, files "
        '(paths in your store) and params (by name).',
    )


class PipeArgs(BaseModel):
    """What a pipe run takes: one input of text, one input per store file, and its parameters."""

    model_config = ConfigDict(extra='forbid')

    text: Optional[str] = Field(default=None, description='Text to send the pipe as one input.')
    files: List[str] = Field(
        default_factory=list, description='Paths of files in your store; each is sent to the pipe as one input.'
    )
    params: Dict[str, Any] = Field(
        default_factory=dict, description='Values for the parameters the pipe lets a model set, by name.'
    )

    @model_validator(mode='after')
    def _some_input(self) -> 'PipeArgs':
        if self.text is None and not self.files:
            raise ValueError('give the pipe text, files or both')
        return self


def register(registry: ToolRegistry, table: Dict[str, Function], *, local_engine: bool) -> None:
    """Register the three execute tools over ``table``; self-hosted-only rows only on a local engine."""
    offered = {name: fn for name, fn in table.items() if local_engine or not fn.local_engine_only}
    for kind, tool in TOOL_FOR_KIND.items():
        registry.register(tool, DESCRIPTIONS[tool], ExecuteArgs, hints=HINTS[tool], always_load=True)(
            _executor(tool, offered)
        )


def _executor(tool: str, table: Dict[str, Function]):
    async def execute(call: ToolCall) -> Any:
        args: ExecuteArgs = call.args
        if args.kind == 'pipe':
            return await _run_pipe(call, tool, args)
        fn = table.get(args.name)
        if fn is None:
            raise unknown_function(args.name)
        call.function = fn.name
        right = TOOL_FOR_KIND[fn.kind]
        if right != tool and not fn.starts_pipe:
            raise wrong_tool(fn.name, right)
        if APP_PIPE_PARAM in args.args:
            raise _no_app_pipes(fn.name, f"{APP_PIPE_PARAM}, an app's own pipe")
        try:
            kwargs = fn.check(args.args)
        except ValidationError as exc:
            raise invalid_arguments(exc, fn.schema, 'args') from None
        owner = None
        async with _deadline(fn.name):
            await _refuse_published_pipe(fn.name, kwargs, call.engine)
            asked, question = fn.name, await _question(fn, kwargs, call.engine)
            deployed = await _deployed_pipe(tool, kwargs, call.engine) if fn.starts_pipe else None
            if deployed:
                asked, question = deployed.target, deployed.question or question
            if question:
                answer = _answer(call, tool, asked, kwargs)
                if answer is None and _can_ask(call.request):
                    return _ask(call, tool, asked, kwargs, question)
                if answer is False:
                    raise declined(fn.name)
            if fn.name == _STORE_FILES:
                await _refuse_missing(call.engine, kwargs['files'])
                owner = await owner_of(call.engine)
            else:
                result = await fn.run(call.engine, call.tasks, kwargs)
            if deployed:
                await _started_as_checked(call.engine, deployed, result)
        if owner:
            token, files, params = kwargs['token'], kwargs['files'], kwargs.get('params') or {}
            return await _handed(call, call.runs.start(owner, f'inline run {token}', None, files, params, token=token))
        return Outcome({'ok': True, 'result': encode(result)}, untrusted=fn.untrusted, more=_more(fn))

    return execute


@contextlib.asynccontextmanager
async def _deadline(what: str) -> AsyncIterator[None]:
    """At most ``CALL_SECONDS`` waiting on the engine, then a ``Timeout`` error with a hint."""
    timeout = asyncio.timeout(CALL_SECONDS)
    try:
        async with timeout:
            yield
    except TimeoutError:
        if not timeout.expired():
            raise
        raise ToolError(
            'Timeout',
            f'{what} got no answer from the engine within {CALL_SECONDS} seconds. It may still finish.',
            'Check whether it took effect (get_task_status, deploy.list or fs_stat) before calling it again: '
            'a change sent twice can apply twice.',
        ) from None


async def _refuse_published_pipe(name: str, kwargs: Dict[str, Any], engine: Any) -> None:
    """Refuse a call that names a published pipe's address, or the token of a published pipe's run.

    The engine says whose run a token is: ``interfaces()`` of a token answers, under the same check
    a send to it passes, with the rung serving it, and with ``app`` on a run of an app's own pipe,
    which is a ``spec`` run too. Only ``spec`` without ``app``, an inline pipeline the caller
    started, takes input here.
    """
    from ai.modules.task.task_control import is_control_id

    for arg in _ADDRESS_ARGS.get(name, ()):
        value = kwargs.get(arg)
        if not isinstance(value, str) or not value:
            continue
        if arg == 'name' or not is_control_id(value):
            raise _use_pipe(name, f'the address {value}', value)
        run = await engine.with_sdk(lambda sdk: sdk.interfaces(value))
        app = run.get('app')
        if app:
            raise _no_app_pipes(name, f"{value}, a run of the app {app.get('appId')}'s own pipe")
        if run.get('rung') != 'spec':
            address = _pinned(run.get('address', ''), run)
            raise _use_pipe(name, f'{value}, a run of the published pipe {address}', address)


def _use_pipe(name: str, given: str, address: str) -> ToolError:
    takes = 'an inline pipeline' if name == 'submit' else 'the run token of an inline pipeline you started'
    first = 'Stop the run with execute_write terminate, then call' if name == 'restart' else 'Call'
    return ToolError(
        'UsePipe',
        f'{name} takes {takes} here, not {given}: a published pipe runs through the execute tool for its '
        'permission, which checks it first.',
        f'{first} the execute tool for the pipe with {{kind: "pipe", name: "{address}", args: {{text, files, '
        'params}}}, which joins its run if one is going. The wrong tool answers with the right one.',
    )


def _no_app_pipes(name: str, given: str) -> ToolError:
    return ToolError(
        'NotAvailable',
        f"{name} can't take {given}: running a published app's pipes isn't available through MCP.",
        'Open the app in RocketRide to run it. A pipe published on its own runs with {kind: "pipe"}, which '
        'checks its permission first.',
    )


# ==== Pipes ========================================================================================


async def _run_pipe(call: ToolCall, tool: str, args: ExecuteArgs) -> Any:
    """Check the pipe as the caller (tool, parameters, files, asking first), then hand it to the runner."""
    call.function = f'pipe {args.name}'
    try:
        pipe = PipeArgs.model_validate(args.args)
    except ValidationError as exc:
        raise invalid_arguments(exc, PipeArgs.model_json_schema(), 'args') from None
    async with _deadline(f'The pipe {args.name}'):
        found = await call.engine.with_sdk(lambda sdk: sdk.interfaces(args.name))
        right = TOOL_FOR_PERMISSION.get(found.get('permission'), 'execute_destructive')
        if right != tool:
            raise wrong_tool(f'The pipe {args.name}', right)
        settable = sorted(p['name'] for p in found.get('parameters') or [] if p.get('tool') is True)
        refused = sorted(set(pipe.params) - set(settable))
        if refused:
            raise ToolError(
                'InvalidArguments',
                f'The pipe {args.name} does not let a model set {", ".join(refused)}.',
                'Leave those out: the pipe keeps its own value. '
                + (f'You may set: {", ".join(settable)}.' if settable else 'It has no parameters a model may set.'),
                parameters=settable,
            )
        await _refuse_missing(call.engine, pipe.files)
        target = _pinned(args.name, found)
        if right == 'execute_destructive':
            answer = _answer(call, tool, target, args.args)
            if answer is None and _can_ask(call.request):
                shown = _shown(args.args)
                return _ask(
                    call,
                    tool,
                    target,
                    args.args,
                    f'Allow RocketRide to run the pipe {target}? One of its nodes can delete or change things that '
                    f'cannot be undone. Input: {shown}',
                )
            if answer is False:
                raise declined(f'the pipe {args.name}')
        owner = await owner_of(call.engine)
    return await _handed(call, call.runs.start(owner, target, pipe.text, pipe.files, pipe.params))


async def _handed(call: ToolCall, run: Any) -> Any:
    """The answer for a run handed to the runner: a task for an app that takes one, else the 45-second answer."""
    if wants_task(call.request):
        return call.runs.created(run)
    return await call.runs.answer(run)


def _pinned(name: str, found: Dict[str, Any]) -> str:
    """The target that runs what ``interfaces()`` answered: its rung's root, the address and its version."""
    from ai.modules.task.address import Target, format_target, parse_target

    parsed = parse_target(name)
    if parsed.address is None:
        raise ToolError('InvalidArguments', 'A pipe is named by its address, not a run token.', 'Pass the address.')
    rung = found.get('rung')
    team = rung == 'team'
    return format_target(
        Target(rung, found.get('teamId', '') if team else '', team, parsed.address, found.get('version'))
    )


async def _refuse_missing(engine: Any, files: List[str]) -> None:
    """Refuse any path that isn't a file the caller can read in their store, asking the store as the caller."""
    missing = [path for path in files if not await _is_file(engine, path)]
    if missing:
        raise ToolError(
            'NotFound',
            f'Not a file in your store: {", ".join(missing)}.',
            'Check the paths with execute_read fs_list_dir, or put the files there with upload_file.',
        )


async def _is_file(engine: Any, path: str) -> bool:
    stat = await engine.with_sdk(lambda sdk: sdk.fs_stat(path))
    return bool(stat and stat.get('exists') and stat.get('type', 'file') == 'file')


class _Deployed(NamedTuple):
    """The deployed pipe ``deploy.run`` would start: ``<rung>/<address>:<version>``, and its question if destructive."""

    target: str
    version: Any
    question: str


async def _deployed_pipe(tool: str, kwargs: Dict[str, Any], engine: Any) -> _Deployed:
    """Check what ``deploy.run`` would start as ``{kind: "pipe"}`` checks a pipe, as the caller.

    The deployment names the version a run-now starts, and ``interfaces()`` of that version on the
    deployment's rung gives its permission. The wrong tool is refused, naming the right one.
    """
    team = kwargs['team_id']
    deployment = await engine.with_sdk(lambda sdk: sdk.deploy.get(kwargs['project_id'], team))
    # A personal deployment's own audience, =user/<uid>, is no task root; @me reads the same row
    root = '@me' if deployment.get('rung') == 'me' else team
    target = f'{root}/{deployment["projectId"]}:{deployment["version"]}'
    found = await engine.with_sdk(lambda sdk: sdk.interfaces(target))
    right = TOOL_FOR_PERMISSION.get(found.get('permission'), 'execute_destructive')
    if right != tool:
        raise wrong_tool(f'deploy.run of the pipe {target}', right)
    question = ''
    if right == 'execute_destructive':
        question = (
            f'Allow RocketRide to run the deployed pipe {target} now? One of its nodes can delete or change '
            f'things that cannot be undone. Arguments: {_shown(kwargs)}'
        )
    return _Deployed(target, deployment['version'], question)


async def _started_as_checked(engine: Any, deployed: _Deployed, started: Any) -> None:
    """Stop a run-now that started another version than the one checked: the deployment moved meanwhile."""
    started = started or {}
    if started.get('version') == deployed.version:
        return
    if started.get('token'):
        await engine.with_sdk(lambda sdk: sdk.terminate(started['token']))
    raise ToolError(
        'Changed',
        f'The deployment moved to version {started.get("version")} while deploy.run checked {deployed.target}, '
        'so the run it started was stopped.',
        'Call deploy.run again: it checks the version the deployment points at now.',
    )


# ==== Asking first =================================================================================


def _shown(kwargs: Dict[str, Any]) -> str:
    """The arguments as a question shows them, cut to a readable length."""
    shown = json.dumps(encode(kwargs), default=str)
    return shown[:_PROMPT_ARGS_CHARS] + '...' if len(shown) > _PROMPT_ARGS_CHARS else shown


async def _question(fn: Function, kwargs: Dict[str, Any], engine: Any) -> str:
    """What to ask the user before this call, or '' when it runs without asking."""
    shown = _shown(kwargs)
    if fn.kind == 'delete':
        return f'Allow RocketRide to run {fn.name}? {fn.description} This cannot be undone. Arguments: {shown}'
    wide = await _wide_targets(fn, kwargs, engine) if fn.targets else []
    if wide:
        return (
            f'Allow RocketRide to run {fn.name} for {", ".join(sorted(set(wide)))}? {fn.description} '
            f'This reaches everyone there. Arguments: {shown}'
        )
    return ''


async def _wide_targets(fn: Function, kwargs: Dict[str, Any], engine: Any) -> List[str]:
    """The ``@org`` and ``@public`` audiences the change reaches, from the arguments its row names."""
    audiences: List[Any] = []
    for name in fn.targets:
        value = kwargs.get(name)
        if value is None:
            continue
        if name == 'token':
            # A run's audience is where it is served from; only the engine knows it.
            rows = await engine.with_sdk(lambda sdk: sdk.get_tasks())
            audiences += [row.get('audience') for row in rows or [] if value in (row.get('token'), row.get('address'))]
        elif name == 'changes':
            audiences += ['@org' for change in value or [] if ((change or {}).get('level') or {}).get('kind') == 'org']
        else:
            audiences.append(value)
    return [audience for audience in audiences if _is_wide(audience)]


def _is_wide(audience: Any) -> bool:
    from ai.account.roots import KIND_ORG, KIND_PUBLIC, RootError, parse_root

    if not isinstance(audience, str) or not audience:
        return False
    try:
        return parse_root(audience).kind in (KIND_ORG, KIND_PUBLIC)
    except RootError:
        # Not a target the account check accepts, so it refuses the call anyway.
        return False


def _state(tool: str, name: str, kwargs: Dict[str, Any]) -> str:
    """What the question was about: this call, by this caller. The library seals it for the round trip."""
    call = json.dumps({'tool': tool, 'name': name, 'args': encode(kwargs)}, sort_keys=True, default=str)
    caller = identity.CALLER_AUTH.get() or ''
    return json.dumps(
        {
            'call': hashlib.sha256(call.encode('utf-8')).hexdigest(),
            'caller': hashlib.sha256(caller.encode('utf-8')).hexdigest(),
        },
        sort_keys=True,
    )


def _answer(call: ToolCall, tool: str, name: str, kwargs: Dict[str, Any]) -> Optional[bool]:
    """The user's answer to this exact call's question: True, False, or None when there is none."""
    params = call.params
    response = (params.input_responses or {}).get(_CONFIRM)
    if response is None or params.request_state != _state(tool, name, kwargs):
        return None
    action = response.get('action') if isinstance(response, dict) else getattr(response, 'action', None)
    return action == 'accept'


def _can_ask(request: Any) -> bool:
    """Whether the client can show a round-trip question: 2026-07-28 and form elicitation declared."""
    if getattr(request, 'protocol_version', None) not in MODERN_PROTOCOL_VERSIONS:
        return False
    capabilities = getattr(getattr(request, 'session', None), 'client_capabilities', None)
    elicitation = getattr(capabilities, 'elicitation', None)
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def _ask(call: ToolCall, tool: str, name: str, kwargs: Dict[str, Any], question: str) -> types.InputRequiredResult:
    return types.InputRequiredResult(
        input_requests={
            _CONFIRM: types.ElicitRequest(
                params=types.ElicitRequestFormParams(
                    message=question, requested_schema={'type': 'object', 'properties': {}}
                )
            )
        },
        request_state=_state(tool, name, kwargs),
    )


def _more(fn: Function) -> str:
    """How to get the rest of a result too long to send whole."""
    paging = [name for name in _PAGING_ARGS if name in (fn.schema.get('properties') or {})]
    if paging:
        return f'Call {fn.name} again for a smaller part: set {", ".join(paging)} to read it in pieces.'
    return (
        f'{fn.name} has no paging argument. Narrow the call (a filter or a smaller target), or have the '
        'result saved to your store and read it with fs_read, which takes offset and length.'
    )
