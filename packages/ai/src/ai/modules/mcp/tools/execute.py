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

``kind: "pipe"`` is accepted by the schema and refused until running pipes by address is built.
"""

import asyncio
import hashlib
import json
from typing import Any, Dict, List, Literal, Optional

import mcp.types as types
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import identity
from ..errors import ToolError, declined, invalid_arguments, unknown_function, wrong_tool
from ..functions import Function, encode
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry

TOOL_FOR_KIND = {'read': 'execute_read', 'write': 'execute_write', 'delete': 'execute_destructive'}

# The most one call waits on the engine; monitor and wait_for_app_build wait at most 45 seconds.
CALL_SECONDS = 120

_CONFIRM = 'confirm'
_PROMPT_ARGS_CHARS = 600
_PAGING_ARGS = ('page', 'page_size', 'offset', 'length', 'max_events', 'max_bytes', 'cursor', 'from_seq', 'n', 'limit')

_SHARED = (
    'Pass {kind: "function", name, args}: search gives the name and the schema args must match. '
    'A function of another kind returns an error naming the tool that runs it. '
    'The result is {ok: true, result}; a failure is {ok: false, error_type, message, hint}. '
    'RocketRide API docs: https://docs.rocketride.ai'
)

DESCRIPTIONS = {
    'execute_read': (
        'Run a RocketRide function that only reads: list and describe components, check runs, read '
        'logs, traces and files in your store, and look up deployments, connections, account and '
        'billing. ' + _SHARED
    ),
    'execute_write': (
        'Run a RocketRide function that changes something: start, feed, restart or stop pipeline '
        'runs, save templates and files, deploy, schedule and publish pipelines and apps. Runs spend '
        "credits, and a pipeline's nodes can call outside services. A change aimed at @org or @public "
        'asks the user first; if they decline, the call stops with error_type Declined. Publishing a '
        'pipe needs a real README: create the pipe with deploy.create_pipe, write README.md beside the '
        '.pipe file, then deploy it with deploy.add_pipe. ' + _SHARED
    ),
    'execute_destructive': (
        "Run a RocketRide function that deletes something or can't be undone: delete files, folders, "
        'templates, logs, deployments or connections, run raw database statements, call a node tool '
        'directly, or reply to a store reviewer. The server asks the user before every call; if they '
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
        description='"function" for a RocketRide function. "pipe" (a published pipe by its address) is not '
        'available on this server yet.'
    )
    name: str = Field(min_length=1, description='The function name from search, such as fs_read or deploy.list.')
    args: Dict[str, Any] = Field(
        default_factory=dict, description="The function's arguments, matching the schema search returned."
    )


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
            raise ToolError(
                'NotAvailable',
                'Running a published pipe by its address is not available on this server yet.',
                'To run a pipeline now, call execute_write with {kind: "function", name: "submit", args: '
                '{pipeline: <the definition>, data: <the input>}}.',
            )
        fn = table.get(args.name)
        if fn is None:
            raise unknown_function(args.name)
        call.function = fn.name
        right = TOOL_FOR_KIND[fn.kind]
        if right != tool:
            raise wrong_tool(fn.name, right)
        try:
            kwargs = fn.check(args.args)
        except ValidationError as exc:
            raise invalid_arguments(exc, fn.schema, 'args') from None
        deadline = asyncio.timeout(CALL_SECONDS)
        try:
            async with deadline:
                question = await _question(fn, kwargs, call.engine)
                if question:
                    answer = _answer(call, tool, fn, kwargs)
                    if answer is None and _can_ask(call.request):
                        return _ask(call, tool, fn, kwargs, question)
                    if answer is False:
                        raise declined(fn.name)
                result = await fn.run(call.engine, call.tasks, kwargs)
        except TimeoutError:
            if not deadline.expired():
                raise
            raise ToolError(
                'Timeout',
                f'{fn.name} got no answer from the engine within {CALL_SECONDS} seconds. It may still finish.',
                'Check whether it took effect (get_task_status, deploy.list or fs_stat) before calling it again: '
                'a change sent twice can apply twice.',
            ) from None
        return Outcome({'ok': True, 'result': encode(result)}, untrusted=fn.untrusted, more=_more(fn))

    return execute


# ==== Asking first =================================================================================


async def _question(fn: Function, kwargs: Dict[str, Any], engine: Any) -> str:
    """What to ask the user before this call, or '' when it runs without asking."""
    shown = json.dumps(encode(kwargs), default=str)
    if len(shown) > _PROMPT_ARGS_CHARS:
        shown = shown[:_PROMPT_ARGS_CHARS] + '...'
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


def _state(tool: str, fn: Function, kwargs: Dict[str, Any]) -> str:
    """What the question was about: this call, by this caller. The library seals it for the round trip."""
    call = json.dumps({'tool': tool, 'name': fn.name, 'args': encode(kwargs)}, sort_keys=True, default=str)
    caller = identity.CALLER_AUTH.get() or ''
    return json.dumps(
        {
            'call': hashlib.sha256(call.encode('utf-8')).hexdigest(),
            'caller': hashlib.sha256(caller.encode('utf-8')).hexdigest(),
        },
        sort_keys=True,
    )


def _answer(call: ToolCall, tool: str, fn: Function, kwargs: Dict[str, Any]) -> Optional[bool]:
    """The user's answer to this exact call's question: True, False, or None when there is none."""
    params = call.params
    response = (params.input_responses or {}).get(_CONFIRM)
    if response is None or params.request_state != _state(tool, fn, kwargs):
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


def _ask(call: ToolCall, tool: str, fn: Function, kwargs: Dict[str, Any], question: str) -> types.InputRequiredResult:
    return types.InputRequiredResult(
        input_requests={
            _CONFIRM: types.ElicitRequest(
                params=types.ElicitRequestFormParams(
                    message=question, requested_schema={'type': 'object', 'properties': {}}
                )
            )
        },
        request_state=_state(tool, fn, kwargs),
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
