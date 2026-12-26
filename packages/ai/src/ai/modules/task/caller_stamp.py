# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
CallerStamp: the ONE mint point of the per-binding caller context (plan 5.3).

Every data request (pipe open/write/close, tool) that EaaS forwards to an
engine carries ``_caller``: who is calling, through which control (its
``controlId`` and ``globalKey`` on every subcommand; on the frame that STARTS
a binding, the OPEN and a standalone ``tool`` call naming no pipe, its
resolved ``config`` by stack index, from which the engine builds the IGlobal
of THAT CALLER - its key is the control, the caller's org and user, and the
fingerprint, so one caller's IGlobal is never another's), with
which per-call parameters, trace level and request id. Nodes
read it through ``self.settings`` and nothing else, so it is the whole trust
boundary between a client and the engine (plan 0 S2, 5.3). Its
``traceLevel`` is what the engine binds the pipe at (``getPipe(level)``,
plan 7.4) for the whole transaction, open to close: the level the OPEN
asked for (``pipelineTraceLevel``), else the control's own, else ``none``.
An engine may serve several controls (every caller of a publication, or
one owner's runs of one shape), so the level is the pipe's, never the
engine's.

- STRIP first: every reserved key a client sent (``_caller``, ``_ctx``,
  ``config``, ``controlId``, ``globalKey``) is deleted from the request's ``arguments``, at
  the top level AND inside the object info, on EVERY subcommand. The engine
  cannot tell a server-set key from a client-set one, so nothing
  identity-shaped is ever read from client arguments; a merge
  (``setdefault``) would let the client win.
- Then INJECT: ``_caller`` is set from the request's ``AccountInfo`` and the
  resolved ``TaskControl``, never from the request.

The ONE pass-through is a connection the server itself made
(``RequestContext.internal()``, a ``conn_id`` prefixed ``internal:``): it may
forward a context it already stamped. The test is the CONNECTION KIND, never
the ``internal`` permission bit, because the OSS ``local`` identity carries
that bit and a client connection must be stripped on every install (ALB seam 6
narrowed, 2026-11-12).

``cmd_data`` (the DAP door) and ``cmd_submit`` (the in-process door) both call
``prepare``; a second front end later calls the same function.
"""

import copy
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional, Tuple

from .types import TaskError

if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from .task_control import TaskControl

# ==== Constants ===============================================================

#: The argument keys only the server may set (plan 5.3): the context, the
#: forwarded context, the control's config, its id and its global key.
RESERVED_KEYS = ('_caller', '_ctx', 'config', 'controlId', 'globalKey')

#: The subcommands that may start a binding: their ``_caller`` carries the
#: control's config (the ``tool`` one only when it names no pipe).
OPEN_SUBCOMMAND = 'open'
TOOL_SUBCOMMAND = 'tool'
#: A whole small request in one frame (open, write and close): a binding of its own, as an open is
PROCESS_SUBCOMMAND = 'process'

#: The open argument naming the pipe's trace level: the name ``use()`` and
#: ``submit()`` take it under
TRACE_LEVEL_ARGUMENT = 'pipelineTraceLevel'

#: The trace levels a binding may ask for (the engine's ``PIPELINE_TRACE_LEVEL``)
TRACE_LEVELS = ('none', 'metadata', 'summary', 'full')


def carries_config(subcommand: Optional[str], pipe_id: Any) -> bool:
    """
    Whether a frame starts a binding and so carries the control's config (plan 5.3, C.22).

    The OPEN does, and so does a one-frame ``process``, which is an open, a
    write and a close in one; a standalone ``tool`` call (no ``pipeId``) is its own
    binding and is the control's first frame on the engine as often as not,
    so it does too; write/close/cancel and a ``tool`` call on an open pipe
    carry the rest of the stamp (the control id and the global key among
    it) without the config.

    Args:
        subcommand: The frame kind.
        pipe_id: The slot the frame names, or None.

    Returns:
        True for an open, a one-frame process or a standalone tool call.
    """
    return subcommand in (OPEN_SUBCOMMAND, PROCESS_SUBCOMMAND) or (subcommand == TOOL_SUBCOMMAND and pipe_id is None)


#: The ``conn_id`` prefix of a connection the server itself made.
INTERNAL_CONN_PREFIX = 'internal:'


# ==== The caller =================================================================


def caller_identity(account_info: Any) -> Tuple[str, str, str]:
    """
    Who a data frame is from, as an open pipe compares it: the ACCOUNT, never the connection.

    A pipe answers only the caller who opened it (``OpenPipe.opener``), and
    "the same caller" is this value, read from the frame's authenticated
    account and from nothing the client sent:

    - a person: their user id and the org they act in. A person who
      reconnects (a new socket, signed in again as the same user in the same
      org) is the same caller, and their pipe answers the new connection; the
      same user acting in another org is another caller;
    - a principal with no user (the unattended identity a schedule or a
      run-now runs under, ``task_server_facade``): the org and the team the
      identity carries, its only fields;
    - a server subsystem (``RequestContext.internal``): its ``internal:<name>``
      user id, so one subsystem is never another.

    A key or token is not part of it: an API key and a session of the same
    user in the same org are the same caller, and a refreshed token is too.

    Args:
        account_info: The frame's account (the handler's session snapshot).

    Returns:
        ``(userId, orgId, team)``: the team is the account's home team for a
        principal with no user, and ``''`` for a person (whose home team may
        change between sign-ins without making them anyone else).
    """
    from ai.account.models import home_team

    # Step 1: the user and the org the account acts in, each '' when absent
    user = str(getattr(account_info, 'userId', '') or '')
    organization = getattr(account_info, 'organization', None) or {}
    if isinstance(organization, dict):
        org = str(organization.get('id') or '')
    else:
        org = str(getattr(organization, 'id', '') or '')
    # Step 2: a principal with no user is told apart by the team it runs for
    team = '' if user or account_info is None else str(home_team(account_info) or '')
    return (user, org, team)


# ==== The stamp ==================================================================


def is_internal(conn: Any) -> bool:
    """
    Whether ``conn`` is a connection the server itself made (``RequestContext.internal()``).

    Args:
        conn: A command connection (``request_context()``).

    Returns:
        True for an ``internal:`` connection id; False for every client connection.
    """
    # Step 1: a connection without a request context is a client (test
    # stand-ins and bare DAP connections included): never trusted
    context = getattr(conn, 'request_context', None)
    if context is None:
        return False
    # Step 2: the connection KIND is the test, never the permission bit (the
    # OSS local identity carries 'internal' and is still a client)
    conn_id = str(getattr(context(), 'conn_id', '') or '')
    return conn_id.startswith(INTERNAL_CONN_PREFIX)


def strip_reserved(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A deep copy of ``arguments`` with every reserved key removed, at the top level and inside the object info.

    Args:
        arguments: The request's ``arguments`` as the client sent them.

    Returns:
        The stripped copy; the input is never modified.
    """
    # Step 1: a deep copy, so the inbound request (logged, echoed) keeps what
    # the client sent and the engine sees only what the server allows
    stripped: Dict[str, Any] = copy.deepcopy(dict(arguments))
    # Step 2: the top level, on every subcommand (open/write/close/tool alike)
    for key in RESERVED_KEYS:
        stripped.pop(key, None)
    # Step 3: inside the object info too. It is 100% client-written and nodes
    # copy it into chunks and stored documents, so a smuggled context there
    # would persist identity into a vector store
    for holder in ('object', 'objinfo'):
        obj = stripped.get(holder)
        if isinstance(obj, dict):
            for key in RESERVED_KEYS:
                obj.pop(key, None)
    return stripped


def requested_trace_level(arguments: Mapping[str, Any]) -> Optional[str]:
    """
    The trace level an open asks its pipe to run at, or None when it names none.

    Read from the OPEN only: the engine binds the pipe at it there, and it
    holds for the whole transaction (open, writes, close), so no later frame
    can change it.

    Args:
        arguments: The request's ``arguments`` as the client sent them.

    Returns:
        ``none``, ``metadata``, ``summary`` or ``full``; None for any other
        frame, or an open that names no level (the control's own applies).

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for an open naming a level the
            engine has not: refused, never dropped.
    """
    # Step 1: only the frame that takes the pipe sets its level: the open, or a one-frame process
    if arguments.get('subcommand') not in (OPEN_SUBCOMMAND, PROCESS_SUBCOMMAND):
        return None
    level = arguments.get(TRACE_LEVEL_ARGUMENT)
    if level is None:
        return None
    # Step 2: one of the engine's levels
    if level not in TRACE_LEVELS:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'{TRACE_LEVEL_ARGUMENT} must be one of {"|".join(TRACE_LEVELS)}, got {level!r}',
            field=TRACE_LEVEL_ARGUMENT,
        )
    return level


def level_of(arguments: Mapping[str, Any], control: 'TaskControl') -> str:
    """
    The trace level a request runs at: the one it names, else its control's own, as ``mint`` stamps it.

    Never raises: a level the engine has not is refused where the frame is stamped (``requested_trace_level``).
    """
    asked = arguments.get(TRACE_LEVEL_ARGUMENT)
    if arguments.get('subcommand') in (OPEN_SUBCOMMAND, PROCESS_SUBCOMMAND) and asked in TRACE_LEVELS:
        return asked
    return control.trace_level or 'none'


def admit_params(control: 'TaskControl', values: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """
    Admit a request's per-call params up front, by public name and by value (plan 5.4 item 5).

    Both halves run here, so a caller is refused at once for a name the
    pipeline does not expose or a value its leaf refuses, before an engine is
    started or a byte is sent. The per-node form this resolves is NOT kept:
    the stamp resolves it again (:func:`stamp_params`), against the control
    as it is when the frame goes out, so the config and the params one stamp
    carries are one snapshot. A restart that changed the control's parameters
    map in between is met there: a name the new map no longer exposes is
    refused, one it does goes to the new map's target, never the old one's.

    Args:
        control: The control the request resolved to.
        values: The caller's ``params`` (public name -> value), or None.

    Returns:
        The admitted values by public name, what the stamp's ``admitted_params`` takes.

    Raises:
        TaskError: TASK_PARAM_REJECTED for an unknown name or a refused value.
    """
    admitted = control.check_params(values)
    control.resolve_params(admitted)
    return admitted


def stamp_params(control: 'TaskControl', admitted: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    The per-node params a stamp carries: ``admitted`` checked and resolved against the control now.

    The one place the per-node form is made for a frame, so it always follows
    the control's current parameters map and node targets, the same reading
    the stamp's ``config`` and ``globalKey`` take.

    Args:
        control: The control the frame goes out through.
        admitted: The admitted values by public name (:func:`admit_params`), or None.

    Returns:
        ``{nodeId: {path: value}}``; empty when there are none.

    Raises:
        TaskError: TASK_PARAM_REJECTED when the control's map or a leaf no
            longer takes a value admitted before.
    """
    if not admitted:
        return {}
    return control.resolve_params(control.check_params(admitted))


def mint(
    account_info: 'AccountInfo',
    control: 'TaskControl',
    *,
    correlation_id: str,
    admitted_params: Optional[Mapping[str, Any]] = None,
    subcommand: Optional[str] = None,
    pipe_id: Any = None,
    trace_level: Optional[str] = None,
    trace_number: Optional[int] = None,
) -> Dict[str, Any]:
    """
    The ``_caller`` context of one request through ``control`` (plan 5.3 item 1).

    Args:
        account_info: The request's account.
        control: The control the request resolved to.
        correlation_id: The server-minted request id (the open's; its frames reuse it).
        admitted_params: The admitted per-call params by PUBLIC NAME
            (``{name: value}``, :func:`admit_params`). The stamp's ``params``
            (per node, ``{nodeId: {configKey: value}}``) are resolved from
            them HERE (:func:`stamp_params`), against the control as it is
            now, so they match the ``config`` beside them.
        subcommand: The frame kind.
        pipe_id: The slot the frame names, or None for a frame that starts its own binding.
        trace_level: The level the open asked for (``requested_trace_level``),
            or None for the control's own (``none`` when the control has none).
        trace_number: The bare trace id the server numbered the request with
            (``TaskEngine.next_trace``), on a frame that starts a binding; the
            engine starts the request tree under it. None leaves the engine
            to number the tree itself.

    Returns:
        ``{controlId, globalKey, userId, teamId, orgId, address, rung,
        params, traceLevel, correlationId}``, plus ``config`` (the control's
        component config by stack index as the spec stores it, with its
        credentialed nodes' values; the engine resolves it) on the frames that start a
        binding (``carries_config``): the open and a standalone tool call;
        write/close/cancel and an attached tool call carry every other field
        (``controlId`` and ``globalKey`` included), only ``config`` is left
        out.

    Raises:
        TaskError: TASK_PARAM_REJECTED when the control no longer takes an
            admitted value (:func:`stamp_params`).
    """
    organization = getattr(account_info, 'organization', None) or {}
    # The per-node params, read from the control in the same step as its
    # config and fingerprint below: one snapshot, whatever a restart changed
    # since the values were admitted
    params = stamp_params(control, admitted_params)
    stamp: Dict[str, Any] = {
        # Through which control: its handle
        'controlId': control.control_id,
        # The FINGERPRINT of the control's resolved configuration
        # (TaskControl.global_key). The engine keys an IGlobal by control, org,
        # user and this, so a request always runs on one built from its own
        # frame's configuration: a slot still held when the configuration
        # changed cannot serve the new one, and a pipe opened before the change
        # finishes on the old one
        'globalKey': control.global_key,
        # Who: the authenticated account, never a client field
        'userId': getattr(account_info, 'userId', '') or '',
        # The run's team layer (the caller's home team; a run with no caller,
        # the publication's team, plan 6.2); never billing, which rides the
        # control
        'teamId': control.env_team,
        'orgId': str(organization.get('id') or control.orgId or ''),
        # Through which control: the address and the rung that answered
        'address': control.address,
        'rung': control.rung,
        # Per node, by schema path: what IInstanceBase.settings overlays
        'params': {node: dict(values) for node, values in params.items()},
        # The level the engine binds the pipe at: the request's, else the
        # control's, else none. Never left for the engine to fill: its default
        # is the level its first starter asked for, and one owner's runs share
        # a private engine, so a run that asked for no trace would be traced
        'traceLevel': trace_level or control.trace_level or 'none',
        'correlationId': correlation_id,
    }
    # The frame that starts a binding builds the control's IGlobal set: its
    # config rides it
    if carries_config(subcommand, pipe_id):
        stamp['config'] = control.caller_config()
        # ... and starts the request tree, under the id the server numbered
        # it with: the tree's owner is recorded before the request runs
        if trace_number is not None:
            stamp['traceId'] = trace_number
    # Broadcast tool calls (empty nodeId) match the pipeline's component order,
    # translated to the held engine's ids under C.23 engine sharing
    if subcommand == TOOL_SUBCOMMAND:
        components = (control.pipeline or {}).get('components') or []
        unique = dict.fromkeys(str(c['id']) for c in components if isinstance(c, Mapping) and c.get('id'))
        if unique:
            translate = getattr(control, 'engine_targets', None)
            stamp['toolOrder'] = list(translate(unique)) if callable(translate) else list(unique)
    return stamp


def prepare(
    conn: Any,
    control: 'TaskControl',
    arguments: Mapping[str, Any],
    *,
    correlation_id: str,
    admitted_params: Optional[Mapping[str, Any]] = None,
    caller: Any = None,
    trace_number: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Strip-then-inject: the arguments an engine may see for one request through ``control``.

    Args:
        conn: The command connection (``_account_info``, ``request_context()``).
        control: The resolved control.
        arguments: The request's ``arguments``.
        correlation_id: The server-minted request id.
        admitted_params: The admitted per-call params by public name; ``mint``
            resolves their per-node form.
        caller: The account the ``_caller`` is minted from: a handler's
            session snapshot, so every frame of one request carries the
            same session even when a second ``auth`` replaces the
            connection's between frames (R314). None mints from
            ``conn._account_info``.
        trace_number: The bare trace id the server numbered the request with,
            on a frame that starts a binding (``mint``).

    Returns:
        A copy of ``arguments`` with the server's ``_caller`` set and every
        client-sent reserved key removed. An open's requested trace level
        moves into ``_caller.traceLevel``: the engine reads it there only. An
        internal connection's arguments are returned as a plain copy: it
        stamped its own context.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a trace level the engine has not;
            TASK_PARAM_REJECTED when the control no longer takes an admitted
            value (``mint``).
    """
    # Step 1: the one pass-through: a server-made connection forwards the
    # context it stamped itself
    if is_internal(conn):
        return copy.deepcopy(dict(arguments))
    # Step 2: the level an open asks for, checked before anything is sent
    trace_level = requested_trace_level(arguments)
    # Step 3: STRIP what the client sent, THEN set the server's context; the
    # order is the trust boundary (a merge would let the client win)
    prepared = strip_reserved(arguments)
    prepared.pop(TRACE_LEVEL_ARGUMENT, None)
    prepared['_caller'] = mint(
        conn._account_info if caller is None else caller,
        control,
        correlation_id=correlation_id,
        admitted_params=admitted_params,
        subcommand=arguments.get('subcommand'),
        pipe_id=arguments.get('pipeId'),
        trace_level=trace_level,
        trace_number=trace_number,
    )
    return prepared
