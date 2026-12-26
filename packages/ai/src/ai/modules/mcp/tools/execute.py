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
``starts_pipe: now``): the version its deployment points at, read as the caller, decides its tool and
whether it asks. The calls that arm a deployed pipe's schedule (``starts_pipe: later``: setting or
resuming one, enabling or deploying to a deployment that has one) run through the more permissive of
their kind's tool and the pipe's, and ask when it is destructive. ``deploy.add`` and
``deploy.add_pipe`` can't check a version before it exists, so they refuse ``deploy_to`` onto a
deployment with a schedule. Anything armed that isn't the version checked is paused or disabled after.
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
from typing import Any, AsyncIterator, Dict, List, Literal, NamedTuple, Optional, Tuple

import mcp.types as types
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from rocketride.core.exceptions import CommandException

from .. import identity
from ..answers import ANSWERING, TRACING, Held, answered, store_held, traced
from ..errors import ToolError, declined, invalid_arguments, unknown_function, wrong_tool
from ..functions import APP_PIPE_PARAM, Function, encode, read_pipe
from ..runs import owner_of, send_once, wants_task
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry

TOOL_FOR_KIND = {'read': 'execute_read', 'write': 'execute_write', 'delete': 'execute_destructive'}

# A pipe's permission, the most any of its nodes can do, names its tool the way a function's kind does.
TOOL_FOR_PERMISSION = {'read': 'execute_read', 'write': 'execute_write', 'destructive': 'execute_destructive'}

# Arguments through which a function would run a published pipe or reach its run: by its address, or
# by a run's token. submit's name is only ever an address here; its token, like the others, also takes a run's.
_ADDRESS_ARGS = {
    'submit': ('name', 'token'),
    'send': ('token',),
    'chat': ('token',),
    'send_files': ('token',),
    'tool': ('address', 'token'),
    'database.query': ('token',),
    'database.transaction': ('token',),
    'database.dialect': ('token',),
    'restart': ('token',),
}

# The functions that start an inline pipeline (``pipeline``): each is checked as a pipe run is, by its nodes.
_INLINE_STARTS = frozenset({'submit', 'use', 'restart'})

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
        'be undone, now or on a schedule. The server asks the user before every call in apps that can show the question; if they '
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
        inline = fn.name in _INLINE_STARTS and args.args.get('pipeline') is not None
        if right != tool and not fn.starts_pipe and not inline:
            raise wrong_tool(fn.name, right)
        if APP_PIPE_PARAM in args.args:
            raise _no_app_pipes(fn.name, f"{APP_PIPE_PARAM}, an app's own pipe")
        try:
            kwargs = fn.check(args.args)
        except ValidationError as exc:
            raise invalid_arguments(exc, fn.schema, 'args') from None
        if inline:
            kwargs['pipeline'] = _unwrapped(kwargs['pipeline'])
        owner, payload, stored = None, None, ()
        async with _deadline(fn.name):
            await _refuse_published_pipe(fn.name, kwargs, call.engine)
            asked, question = fn.name, await _question(fn, kwargs, call.engine)
            deployed = await _deployed_pipe(fn, tool, kwargs, call.engine) if fn.starts_pipe else None
            if deployed:
                asked, question = f'{fn.name} {deployed.target}', deployed.question or question
            elif inline:
                question = await _inline_pipe(fn, tool, kwargs, call.engine) or question
            elif right != tool:
                raise wrong_tool(fn.name, right)
            if question:
                answer = _answer(call, tool, asked, kwargs)
                if answer is None and _can_ask(call.request):
                    return _ask(call, tool, asked, kwargs, question)
                if answer is False:
                    raise declined(fn.name)
            if fn.name == _STORE_FILES:
                await _refuse_missing(call.engine, kwargs['files'])
                owner = await owner_of(call.engine)
            elif inline and fn.name != 'restart':
                result = await _started_inline(fn, call, kwargs)
            else:
                result = await fn.run(call.engine, call.tasks, kwargs)
            if fn.starts_pipe == 'now':
                await _started_as_checked(call.engine, deployed, result)
            elif fn.starts_pipe:
                await _armed_as_checked(fn, call.engine, kwargs, deployed, result)
            if not owner and (fn.name in ANSWERING or fn.name in TRACING):
                # A pipeline's result carries its answers as items and all its media by link, as a trace does its
                # steps' media: media that came by value is stored in the caller's .tmp first, within this call's
                # time. An answer's error fails the call.
                held: Held = []
                payload = (
                    answered(encode(result), held)
                    if fn.name in ANSWERING
                    else {'ok': True, 'result': traced(encode(result), held)}
                )
                if held:
                    stored = tuple(await call.engine.with_sdk(lambda sdk: store_held(sdk, held)))
        if owner:
            token, files, params = kwargs['token'], kwargs['files'], kwargs.get('params') or {}
            return await _handed(call, call.runs.start(owner, f'inline run {token}', None, files, params, token=token))
        if payload is None:
            payload = {'ok': True, 'result': encode(result)}
        return Outcome(payload, untrusted=fn.untrusted, more=_more(fn), stored=stored)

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
    a send to it passes, with the rung and the registry version serving it, and with ``app`` on a run
    of an app's own pipe. ``runKind`` is ``dev`` for a pipeline the caller sent and ``deploy`` for a
    publication's run; the version can't tell them apart, since a run-now has none. Only a ``dev``
    run without ``app`` takes input here.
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
        if run.get('runKind') != 'dev':
            address = _pinned(run.get('address', ''), run)
            raise _use_pipe(name, f'{value}, a run of the published pipe {address}', address)


def _use_pipe(name: str, given: str, address: str) -> ToolError:
    takes = 'the run token of an inline pipeline you started'
    if name == 'submit':
        takes = f'an inline pipeline, or {takes},'
    first = 'Stop the run with execute_write terminate, then call' if name == 'restart' else 'Call'
    return ToolError(
        'UsePipe',
        f'{name} takes {takes} here, not {given}: a published pipe runs through the execute tool for its '
        'permission, which checks it first.',
        f'{first} the execute tool for the pipe with {{kind: "pipe", name: "{address}", args: {{text, files, '
        'params}}}, which joins the run of it you started that way, if one is going. The wrong tool answers with the right one.',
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
    from ai.account.audience import parse_audience
    from ai.modules.task.address import Target, format_target, parse_target

    parsed = parse_target(name)
    if parsed.address is None:
        raise ToolError('InvalidArguments', 'A pipe is named by its address, not a run token.', 'Pass the address.')
    rung = found.get('rung')
    team = rung == 'team'
    # teamId is the team's audience, =team/<id>, as a deployment row carries it; the root takes the bare id
    ref = parse_audience(found['teamId']).id if team else ''
    return format_target(Target(rung, ref, team, parsed.address, found.get('version')))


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
    """The deployed pipe a call starts or arms: ``<rung>/<address>:<version>``, and its question if destructive."""

    target: str
    version: Any
    question: str


# A call that arms a schedule runs through the more permissive of its kind's tool and the pipe's.
_TOOL_RANK = list(TOOL_FOR_PERMISSION.values())

# The arming calls that arm one source's schedule, and those that deploy a version they add.
_ONE_SCHEDULE = ('deploy.set_schedule', 'deploy.resume_schedule')
_ADDS = ('deploy.add', 'deploy.add_pipe')


async def _deployed_pipe(fn: Function, tool: str, kwargs: Dict[str, Any], engine: Any) -> Optional[_Deployed]:
    """Check what a call starts or arms as ``{kind: "pipe"}`` checks a pipe, as the caller; None if it arms nothing.

    The deployment names the version a run-now starts or a schedule runs (``deploy.deploy``: the one it
    deploys), and that version's permission, read as the caller, names the tool: the pipe's own for
    ``deploy.run``, the more permissive of it and the call's kind's for a call that arms a schedule.
    The wrong tool is refused, naming the right one.
    """
    if fn.starts_pipe == 'now':
        team = kwargs['team_id']
        deployment = await engine.with_sdk(lambda sdk: sdk.deploy.get(kwargs['project_id'], team))
    else:
        team, deployment = await _scheduled(fn, kwargs, engine)
        if deployment is None:
            return None
    version = kwargs['version'] if fn.name == 'deploy.deploy' else deployment['version']
    # A personal deployment's own audience, =user/<uid>, is no task root; @me reads the same row
    root = '@me' if deployment.get('rung') == 'me' else team
    target = f'{root}/{deployment["projectId"]}:{version}'
    pipe = TOOL_FOR_PERMISSION.get(await _permission(fn, engine, target, deployment['projectId'], version))
    pipe = pipe or 'execute_destructive'
    right = pipe if fn.starts_pipe == 'now' else max(pipe, TOOL_FOR_KIND[fn.kind], key=_TOOL_RANK.index)
    if right != tool:
        raise wrong_tool(f'{fn.name} of the pipe {target}', right)
    if pipe != 'execute_destructive':
        return _Deployed(target, version, '')
    if fn.starts_pipe == 'now':
        does = f'run the deployed pipe {target} now?'
    else:
        does = f'run {fn.name} for the deployed pipe {target}? Its schedule will then run it unattended.'
    question = (
        f'Allow RocketRide to {does} One of its nodes can delete or change things that cannot be undone. '
        f'Arguments: {_shown(kwargs)}'
    )
    return _Deployed(target, version, question)


async def _scheduled(fn: Function, kwargs: Dict[str, Any], engine: Any) -> Tuple[str, Optional[Dict[str, Any]]]:
    """The deployment whose schedule the call would arm, with its target; None when it arms none.

    Setting a schedule (not clearing it) and resuming one always arm it. Enabling, deploying and
    ``deploy_to`` arm the schedules a deployment already has that aren't paused; a target with no
    deployment has none. ``deploy.add`` and ``deploy.add_pipe`` can't check a version before it
    exists, so they refuse such a target.
    """
    if fn.name == 'deploy.set_schedule' and kwargs.get('schedule') in (None, 'manual'):
        return '', None
    team = kwargs.get('team_id') or kwargs.get('deploy_to')
    if fn.name in _ONE_SCHEDULE:
        return team, await engine.with_sdk(lambda sdk: sdk.deploy.get(kwargs['project_id'], team))
    if not team:
        return '', None
    if fn.name == 'deploy.add_pipe':
        _, pipe, _ = await engine.with_sdk(lambda sdk: read_pipe(sdk, kwargs['pipe_path']))
    else:
        pipe = kwargs.get('pipeline') or {}
    project = kwargs.get('project_id') or pipe.get('project_id')
    try:
        deployment = await engine.with_sdk(lambda sdk: sdk.deploy.get(project, team)) if project else None
    except CommandException:
        # No deployment there yet: deploying makes one with no schedule.
        deployment = None
    if not deployment or not _arms(deployment, state=None):
        return team, None
    if fn.name in _ADDS:
        raise ToolError(
            'Scheduled',
            f'{team} has a schedule for {deployment["projectId"]} that would run the new version before its '
            'permission is checked.',
            f'Call {fn.name} without deploy_to, then deploy.deploy with the new version: it checks the '
            "version's permission and asks first when the pipe is destructive.",
        )
    return team, deployment


def _arms(deployment: Dict[str, Any], *, state: Optional[str] = 'enabled', source: Optional[str] = None) -> bool:
    """Whether the deployment has a schedule that fires (``source``'s alone if given), in ``state`` if given."""
    if state and deployment.get('state') != state:
        return False
    schedules = deployment.get('schedules') or {}
    return any(
        (one or {}).get('cron') and not (one or {}).get('paused')
        for name, one in schedules.items()
        if source in (None, name)
    )


async def _permission(fn: Function, engine: Any, target: str, project: str, version: Any) -> Optional[str]:
    """A deployed version's permission, read as the caller; None (counted as destructive) when it can't be read.

    ``interfaces()`` of it on its rung, as a pipe run reads it. A deployment that is not enabled
    answers no ``interfaces()``; for a call that arms a schedule, the version's pipeline from the
    registry is then judged by the same rule (``pipe_permission``) over the components the engine
    serves the caller. A caller the registry won't show it gets None.
    """
    try:
        return (await engine.with_sdk(lambda sdk: sdk.interfaces(target))).get('permission')
    except CommandException:
        if fn.starts_pipe == 'now':
            raise
    try:
        pipeline = await engine.with_sdk(lambda sdk: sdk.deploy.artifact(project, version))
    except CommandException:
        return None
    return await _spec_permission(engine, pipeline or {})


async def _spec_permission(engine: Any, pipeline: Dict[str, Any]) -> str:
    """A pipeline spec's permission (``pipe_permission``) over the components the engine serves the caller.

    The catalog leaves out the engine's internal nodes (``rocketride.response``), which a pipeline may
    still use, so a node it doesn't list is asked for by name; one the engine refuses counts as
    destructive.
    """
    from ai.modules.task.interfaces import pipe_permission

    services = dict((await engine.with_sdk(lambda sdk: sdk.get_services())).get('services') or {})

    async def lookup(provider: str) -> Optional[Dict[str, Any]]:
        if provider not in services:
            try:
                services[provider] = await engine.with_sdk(lambda sdk: sdk.get_service(provider))
            except CommandException:
                services[provider] = None
        return services[provider]

    return await pipe_permission(pipeline, lookup)


def _unwrapped(pipeline: Any) -> Dict[str, Any]:
    """The spec itself, out of the one ``{"pipeline": {...}}`` a ``.pipe`` file or a caller may wrap it in.

    The call sends what this returns, and the SDK's ``use`` and ``submit`` take a wrapper off what they are
    given. So the spec may hold no ``pipeline`` of its own: the SDK would run that one, unchecked.
    """
    if isinstance(pipeline, dict) and 'pipeline' in pipeline:
        pipeline = pipeline['pipeline']
    if not isinstance(pipeline, dict):
        raise ToolError(
            'InvalidArguments', 'args.pipeline holds no pipeline object.', 'Pass the pipeline JSON itself as pipeline.'
        )
    if 'pipeline' in pipeline:
        raise ToolError(
            'InvalidArguments',
            'args.pipeline holds a pipeline inside another pipeline.',
            'Pass the pipeline JSON itself as pipeline.',
        )
    return pipeline


async def _inline_pipe(fn: Function, tool: str, kwargs: Dict[str, Any], engine: Any) -> str:
    """Check an inline pipeline a call starts as ``{kind: "pipe"}`` checks a pipe; its question if destructive.

    The pipeline's nodes name its permission, as a published pipe's do. The call runs through the
    more permissive of that permission's tool and the call's kind's, and the wrong tool is refused,
    naming the right one. A destructive pipeline asks first.
    """
    permission = await _spec_permission(engine, kwargs.get('pipeline') or {})
    pipe = TOOL_FOR_PERMISSION.get(permission, 'execute_destructive')
    right = max(pipe, TOOL_FOR_KIND[fn.kind], key=_TOOL_RANK.index)
    if right != tool:
        raise wrong_tool(f'{fn.name} of this pipeline', right)
    if pipe != 'execute_destructive':
        return ''
    return (
        f'Allow RocketRide to run {fn.name} with this inline pipeline? One of its nodes can delete or change '
        f'things that cannot be undone. Arguments: {_shown(kwargs)}'
    )


async def _started_inline(fn: Function, call: ToolCall, kwargs: Dict[str, Any]) -> Any:
    """Start the inline pipeline just checked, then send ``submit``'s data only if that pipeline is what runs.

    The caller's live run of the same ``project_id`` can answer in its place and keep its own pipeline: a
    ``use_existing`` attach, or a debug run (as the builder's Play starts), which answers every call as it
    runs. The engine then names ``pipeline`` in ``ignored``. That run was not checked and may be a published
    pipe's, so the call is refused before anything is sent to it.
    """
    start = {key: value for key, value in kwargs.items() if key != 'data'}
    started = await fn.run(call.engine, call.tasks, start) or {}
    if 'pipeline' in (started.get('ignored') or ()):
        token = started.get('token')
        if kwargs.get('use_existing'):
            fix = (
                f'Call {fn.name} without use_existing to put your pipeline on that run. If it is a debug run, it '
                'keeps answering as it runs until you stop it with execute_write terminate.'
            )
        else:
            fix = f'Stop that run with execute_write terminate and its token, then call {fn.name} again.'
        raise ToolError(
            'OtherPipeline',
            f'Your live run of {started.get("address")} ({token}) runs a different pipeline and answered in its '
            'place, so the pipeline you passed did not run.',
            fix,
            token=token,
        )
    data = kwargs.get('data')
    if data is None:
        return started
    raw = data.encode('utf-8') if isinstance(data, str) else data
    kind = kwargs.get('mimetype') or ('text/plain' if isinstance(data, str) else 'application/octet-stream')
    answer = await call.engine.with_sdk(
        lambda sdk: send_once(
            sdk,
            started['token'],
            raw,
            kwargs.get('objinfo'),
            kind,
            kwargs.get('params'),
            trace_level=kwargs.get('pipeline_trace_level'),
        )
    )
    return {**(answer or {}), **started}


async def _armed_as_checked(
    fn: Function, engine: Any, kwargs: Dict[str, Any], deployed: Optional[_Deployed], result: Any
) -> None:
    """Pause or disable a schedule the call armed on another version than it checked: the deployment moved meanwhile."""
    deployment = (result or {}).get('deployment') if fn.name in _ADDS else result
    source = kwargs.get('source_id') if fn.name in _ONE_SCHEDULE else None
    if not isinstance(deployment, dict) or not _arms(deployment, source=source):
        return
    if deployed and deployment.get('version') == deployed.version:
        return
    project = kwargs.get('project_id') or deployment.get('projectId')
    team = kwargs.get('team_id') or kwargs.get('deploy_to')
    if source:
        await engine.with_sdk(lambda sdk: sdk.deploy.pause_schedule(project, source, team))
        undone, again = f'its schedule for {source} was paused', 'deploy.resume_schedule'
    else:
        await engine.with_sdk(lambda sdk: sdk.deploy.disable(project, team))
        undone, again = 'the deployment was disabled', 'deploy.enable'
    if deployed:
        what = f'moved to version {deployment.get("version")} while {fn.name} checked {deployed.target}'
    else:
        what = f'has a schedule for version {deployment.get("version")}, which {fn.name} saw none of and did not check'
    raise ToolError(
        'Changed',
        f'The deployment at {team} {what}, so {undone}.',
        f'Call {again}: it checks the version the deployment points at now.',
    )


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
