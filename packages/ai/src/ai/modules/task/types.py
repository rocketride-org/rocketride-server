"""
Task Management Types: Comprehensive Status Tracking and Event Management System.

This module defines the complete type system for sophisticated task lifecycle management,
real-time status monitoring, and event-driven communication in distributed computational
pipeline systems. It provides structured data models for tracking complex task execution
states, processing statistics, error management, and pipeline flow visualization.

Core Type Categories:
--------------------
- Launch Types: Task creation and execution modes with different debugging capabilities
- Event Types: Sophisticated event filtering and routing for multi-client monitoring
- Task States: Complete lifecycle state management from initialization to cleanup
- Status Models: Comprehensive task status tracking with real-time metrics
- Flow Models: Pipeline component execution tracking and visualization

Key Features:
-------------
- Multi-client event filtering with subscription-based routing
- Comprehensive processing statistics with rates and counters
- Error and warning management with buffer limits and history
- Pipeline flow tracking with component-level execution visibility
- Resource usage monitoring with performance metrics
- Service health tracking with up/down state management
- Exit code tracking with detailed termination information

Integration Points:
------------------
- TaskServer: Central orchestration using these types for state management
- Task: Individual task instances maintaining status using these models
- Monitoring Clients: Event subscription using EVENT_TYPE filtering
- Debug Interfaces: State transitions and status updates
- Pipeline Components: Flow tracking and component execution monitoring

Data Models:
-----------
- TASK_STATUS: Comprehensive task state with processing statistics
- TASK_STATUS_FLOW: Pipeline component execution tracking and visualization
- Enumerations: Type-safe constants for states, events, and launch modes

Type Safety:
-----------
All enumerations provide type-safe constants preventing invalid state transitions
and ensuring consistent event handling across the distributed system.
"""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlencode

from ai.constants import CONST_SHUTDOWN_REASON, CONST_TASK_CANCELLED_CODE

#: The cloud app the link opens, with Settings at the Agent Connections
#: group (a built-in group of the shell's Settings, listed in every app).
CONNECTIONS_APP_ID = 'rocketride.pipeBuilder'

#: The query parameter the cloud shell opens Settings by, at the section it
#: names (``packages/shell/src/util/settingsLink.ts``).
SETTINGS_LINK_PARAM = 'settings'

#: The Agent Connections group's page, the section the link opens.
CONNECTIONS_LANDING_SECTION = 'agent-connections:agents'

#: The reason of a ``TASK_AUTH_REQUIRED`` ``missing`` entry for a use the person starting the run may allow and has
#: not: the connection is theirs, or one of a level they administer (``task_consent``).
CONSENT_NEEDED = 'consent_needed'

#: The reason of a ``missing`` entry for a use only an admin of the connection's level may allow (``task_consent``).
ADMIN_CONSENT_NEEDED = 'admin_consent_needed'


class EngineState(Enum):
    """
    The lifecycle state of a TaskEngine (the process), owned by the engine (plan 7.2).

    One variable answers every "is it safe to attach / stop / roll back to this
    engine" question that was spread over flags before:

    - ``NEW``: built, not yet started.
    - ``STARTING``: launched; the pipeline has not reported its service up.
    - ``RUNNING``: confirmed running; takes requests and holds.
    - ``STOPPING``: a stop was requested; takes no new holds.
    - ``STOPPED``: the process is gone after it had run (a clean exit, the
      inactivity timer, an operator, a crash); a control's next request may
      start the key again.
    - ``FAILED``: the process ended before it ever confirmed running; a start
      that is not retried (``engine_start_failed``).
    """

    NEW = 'new'
    STARTING = 'starting'
    RUNNING = 'running'
    STOPPING = 'stopping'
    STOPPED = 'stopped'
    FAILED = 'failed'


class LAUNCH_TYPE(Enum):
    """
    Task launch type enumeration defining execution modes and debugging capabilities.

    This enumeration specifies how tasks are created and executed, determining
    the available debugging interfaces, client attachment behavior, and resource
    allocation strategies. Each launch type provides different capabilities
    optimized for specific use cases.

    Launch Types:
    - ATTACH: Connection to existing running task instances
    - EXECUTE: Every task's start (the DAP execute command, which REST
      POST /task, the scheduler, run-now and submit all send). LAUNCH, the
      start by the retired DAP launch command (REST PUT /task), is gone
      (R7).

    Usage Scenarios:
    ---------------
    ATTACH: Multi-client collaborative debugging where multiple clients
            need to connect to the same running task instance. Enables
            shared debugging sessions and monitoring.

    EXECUTE: Production batch processing where debugging overhead should
             be minimized. Optimized for performance with minimal debugging
             interfaces but full monitoring capabilities.

    Resource Implications:
    ---------------------
    - ATTACH: Minimal resource overhead, reuses existing task resources
    - EXECUTE: Optimized resource usage with reduced debugging infrastructure

    Client Behavior:
    ---------------
    - ATTACH: Client shares debugging access with other attached clients
    - EXECUTE: Client receives monitoring events but limited debugging access
    """

    ATTACH = 'attach'  # Connect to existing task instance for debugging
    EXECUTE = 'execute'  # Create new task optimized for batch processing


class TaskError(RuntimeError):
    """
    A task lookup or readiness failure that carries a machine-readable code.

    ``DAPBase.build_exception`` copies ``code`` onto the DAP error packet next to
    the human-readable ``message``, so a client classifies the failure on the
    code instead of matching the English text. Subclasses ``RuntimeError`` so
    existing ``except RuntimeError`` handling is unchanged.

    Codes:
    - TASK_NOT_REGISTERED: the address or project/source names no live task
      on any rung the caller may reach — never started, terminated,
      replaced, or the engine restarted and rebuilt its in-memory registry
    - TASK_COMPLETED: the task finished before the request could be served
    - TASK_STOPPED: the task was stopped or cancelled before the request,
      or its engine ended while it had the request: then ``mayHaveRun`` is
      true, the request may have run in part, and the server never sends it
      again by itself
    - TASK_PERMISSION_DENIED: the caller may not do what the request asks
      (``TaskPermissionDenied``, also a ``PermissionError``): rrext_monitor's
      refusals for want of permission carry it, and so does every access
      refusal of the resolver (a control id not the caller's or gone, a run
      without the permission asked, a team or org root not the caller's, an
      address outside a scoped key's endpoints, a version the caller may not
      run), so a client stops asking instead of retrying (F67)
    - TASK_INVALID_ARGUMENT: a request value breaks the grammar — an address
      that is not 2 or 3 dot-free segments, a component or project id with
      a character outside ``[A-Za-z0-9_-]``, an identity carrying ``/``,
      whitespace or ``~``, or a client trying to name the registry key; or a
      bad target: data sent to a run whose source drives itself (a listener or
      a scan takes no data; ``field='token'``)
    - TASK_SOURCE_REQUIRED: a two-segment address names a pipe with several
      live sources and no default; ``sources`` lists them
    - TASK_CANCELLED: the caller cancelled the request (``pipe.cancel()``);
      the write or tool call it interrupted fails with it at the next node
      boundary, and the pipe's close still runs
    - TASK_PAYLOAD_TOO_LARGE: inline ``submit()`` data over
      ``CONST_SUBMIT_INLINE_MAX``; ``limit``
    - TASK_ENGINE_UNAVAILABLE: the engine under the caller's hold was stopped
      by an operator; ``engineKey`` and ``reason`` say which and why. Told
      once per control: the next call re-resolves. A start is refused with it
      too, and no control is dropped, so the same call works later:
      ``reason='superseded'`` while another version of the address still runs
      on its rung, ``reason='stopping'`` while an engine of the same pipeline
      still runs a self-driven source after a stop its runtime did not take,
      ``reason='concurrency_limit'`` (with ``limit``) while the paying org
      already has as many controls as its limit on active controls allows,
      ``reason='shutdown'`` while the server stops (call it once it is back),
      ``reason='custom_nodes_unavailable'`` when the pipeline names a
      published node and the server has no container runtime for one,
      ``reason='custom_node_start_failed'`` when that runtime could not start it
      (the hosted engine; with ``mayHaveRun`` when a self-driven source had begun),
      ``reason='custom_node_slots'`` (with ``limit``) while every place for a
      pipeline with published custom nodes is taken, or
      ``reason='custom_node_policy'`` (with ``limit`` for a limit reached) when
      the account does not let the paying org run it now.
      It also says that the engine stopped before it took a request (nothing
      of it ran: send it again), and, with ``mayHaveRun`` true, that the
      run was withdrawn (unpublished, disabled, a consent revoked, its
      publisher gone, its team or organization deleted) while a pipe of the
      caller's was open on it, or that the server's stop ended a run whose
      source works by itself (a listener, a scan) as it started
    - TASK_ENGINE_START_FAILED: an engine never confirmed running (plan 3.8,
      7.2): no event from the subprocess for ``CONST_MAX_READY_TIME``, a
      spec that cannot be keyed; ``engineKey``
    - TASK_PARAM_REJECTED: per-call ``params`` named a public name the
      pipeline's ``parameters`` map does not expose, or a value its setting
      refuses (plan 5.4 item 5); ``errors`` rides the error packet, one
      ``{name, reason}`` per rejected key, by its public name
    - TASK_VERSION_MISMATCH: a login named a wire protocol this server does
      not speak (plan 3.8, 11.2), or named none while protocol 1 is no
      longer accepted; ``serverProtocol`` and ``clientProtocol``
    - TASK_AUTH_REQUIRED: nodes whose services declare ``credentials`` have
      no connection they can run on: the name a node gives finds none on the
      run's levels, or one that is disabled, needs signing in again or does
      not allow what the node needs; ``missing`` rides the error packet, one
      ``{node, title, type, label, name?, reason, level?, credentialId?,
      scopes?, text}`` per node (``task_credentials.CredentialMissing``), so a client
      asks for those nodes alone, all at once. A personal publication's run
      with no person whose publisher has left the organization carries
      ``reason`` ``publisher_left`` and no ``missing`` entry. A run whose
      connections their owners have not allowed for it carries ``consent``
      (``{subject, uses}``, ``task_consent``) and a ``missing`` entry per use
      not allowed, by :data:`CONSENT_NEEDED` or :data:`ADMIN_CONSENT_NEEDED`.
      ``authUrl`` names the Agent Connections page, on a host with a public
      origin only (:func:`connections_url`)
    - STORE_VERSION_MISMATCH: a conditional store write or delete
      (``rrext_store`` ``fs_put_json`` / ``fs_delete`` with ``ifVersion``)
      found the file at another version than the one the caller read, absent
      when a version was given, or present when it had to be absent: the
      refused attempt wrote (or deleted) nothing. It does not prove the
      caller's bytes were never written: an earlier request whose answer was
      lost, or on S3 an earlier attempt of the same call (a retry after a
      transport failure), may already have stored them, and another writer
      may since have replaced them. The message names the path and never the
      stored version: read the file again to see what stands

    Extra keyword fields (``field``, ``address``, ``sources``, …) become
    attributes so a caller can classify on more than the code. Only the ones
    ``WIRE_FIELDS`` names for the code reach a client, beside ``code``.
    """

    NOT_REGISTERED = 'TASK_NOT_REGISTERED'
    COMPLETED = 'TASK_COMPLETED'
    STOPPED = 'TASK_STOPPED'
    INVALID_ARGUMENT = 'TASK_INVALID_ARGUMENT'
    SOURCE_REQUIRED = 'TASK_SOURCE_REQUIRED'
    ENGINE_UNAVAILABLE = 'TASK_ENGINE_UNAVAILABLE'
    CANCELLED = CONST_TASK_CANCELLED_CODE
    PAYLOAD_TOO_LARGE = 'TASK_PAYLOAD_TOO_LARGE'
    ENGINE_START_FAILED = 'TASK_ENGINE_START_FAILED'
    PARAM_REJECTED = 'TASK_PARAM_REJECTED'
    VERSION_MISMATCH = 'TASK_VERSION_MISMATCH'
    AUTH_REQUIRED = 'TASK_AUTH_REQUIRED'
    PERMISSION_DENIED = 'TASK_PERMISSION_DENIED'
    STORE_VERSION_MISMATCH = 'STORE_VERSION_MISMATCH'

    #: The fields an error of each code carries on its DAP error packet, beside
    #: ``code`` and ``message``, as structured values a client reads instead of
    #: the prose. A field not named here stays on the exception only.
    WIRE_FIELDS: Dict[str, Tuple[str, ...]] = {
        AUTH_REQUIRED: ('missing', 'reason', 'authUrl', 'consent'),
        # The argument refused, by its NAME (``name``, ``scopes``, a node's id),
        # never its value: a form shows the refusal at that field (R307). And,
        # where a refusal is met by sending another argument or by something
        # the account lacks, which one (``requires``: ``secretFields`` when a
        # credential update moves where its key goes, T1; ``developerId`` for
        # an organization with no developer id, offered the registration), so
        # a form acts on it without reading the prose. ``fields`` lists every
        # argument a refusal names when it names several (T1: each field an
        # update moved), ``field`` the first
        INVALID_ARGUMENT: ('field', 'fields', 'requires'),
        # Each refused parameter as ``{name, reason}``: the PUBLIC name the call
        # gave it and why, in a sentence that names settings by their public
        # names, the choices or bounds the leaf allows and the type it expects,
        # never a component, a schema path or the value sent
        # (``parameters.resolve_call_params``, ``TaskControl.check_params``)
        PARAM_REJECTED: ('errors',),
        # True when an engine may have had the request: it may have run in part, and cost money.
        # ENGINE_UNAVAILABLE also says why the engine is down (``reason='crash'``, ``reason='shutdown'`` while the server stops)
        STOPPED: ('mayHaveRun',),
        ENGINE_UNAVAILABLE: ('reason', 'mayHaveRun'),
    }

    def __init__(self, code: str, message: str, **fields: Any):
        """Keep the code beside the message, and every extra field as an attribute."""
        # Step 1: the prose for people, the code a client classifies on
        super().__init__(message)
        self.code = code

        # Step 2: every extra field, readable by name on the exception
        for name, value in fields.items():
            setattr(self, name, value)

        # Step 3: a refusal for credentials points at the page where
        # connections are made, derived here so every raise carries it; a host
        # with no public origin has no such page, and the field stays off
        if code == self.AUTH_REQUIRED and 'authUrl' not in fields:
            url = connections_url()
            if url:
                self.authUrl = url

    @classmethod
    def server_stopping(cls, *, may_have_run: bool = False, **fields: Any) -> 'TaskError':
        """
        The refusal of a start while the server stops, and the end of a start that its stop cut short.

        Args:
            may_have_run: True when the run's own source may have done some of its work by then.
            fields: The extra fields (``address``, ``engineKey``).
        """
        if may_have_run:
            return cls(
                cls.ENGINE_UNAVAILABLE,
                'The server is stopping and ended this run as it started; it may have run in part',
                reason=CONST_SHUTDOWN_REASON,
                mayHaveRun=True,
                **fields,
            )
        return cls(
            cls.ENGINE_UNAVAILABLE,
            'The server is stopping and starts no more runs; call again once it is back',
            reason=CONST_SHUTDOWN_REASON,
            **fields,
        )

    def wire_fields(self) -> Dict[str, Any]:
        """
        The structured fields this error's DAP packet carries beside ``code`` and ``message``.

        Returns:
            ``{field: value}`` for each field ``WIRE_FIELDS`` names for this
            code and this error carries; a list value is copied. Empty for
            any other code.
        """
        # Step 1: the fields this code puts on the wire, as the error holds them
        fields: Dict[str, Any] = {}
        for name in self.WIRE_FIELDS.get(self.code, ()):
            if not hasattr(self, name):
                continue

            # Step 2: a list goes out as a copy, so the packet shares nothing with the exception
            value = getattr(self, name)
            fields[name] = list(value) if isinstance(value, (list, tuple)) else value
        return fields


class TaskPermissionDenied(TaskError, PermissionError):
    """
    A refusal for want of permission that carries ``TASK_PERMISSION_DENIED`` (F67).

    Still a ``PermissionError``, so every ``except PermissionError`` handles it
    as before; also a ``TaskError``, so the DAP error packet carries the code
    beside the message and a client tells it from a passing failure. The
    message is the refusal's own, unchanged.
    """

    def __init__(self, message: str):
        """Keep the refusal's message, with the permission code beside it."""
        TaskError.__init__(self, TaskError.PERMISSION_DENIED, message)


class NotAControlId(PermissionError):
    """
    The token slot of a call that names a run by its control id holds something else.

    A ``PermissionError``, so every ``except PermissionError`` handles it as
    before; its own type lets a caller tell this shape refusal from an
    unauthenticated one without reading the message.
    """


class SessionChanged(PermissionError):
    """
    A handler's session was replaced while it awaited, so what it began is refused (R314).

    A second ``auth`` on a connection replaces ``_account_info`` and bumps
    ``_session_epoch`` (``TaskConn._end_session``) while handlers dispatched
    under the previous session may still be suspended at an await. A handler
    that takes its identity from one snapshot and refuses with this before
    it commits its effect never mixes two sessions: one session's team or
    org beside another's user, credential or resolved target.

    The message says the session changed and what to do again. It quotes no
    identity and no value, so it is never redacted (``on_rrext_validate``
    raises it as it is, even when its pipeline carried resolved values).
    """


def session_standing(info: Any) -> Tuple[Any, ...]:
    """
    Who a session is and what it may do, as one comparable value (R324).

    A second ``auth`` on a connection bumps ``_session_epoch`` whether it
    signs in someone else or refreshes the same person's token. A handler
    that must not hand one principal's answer to another, yet must keep
    working across a refresh, compares this instead of the epoch: equal
    for a refresh that leaves the person, their org, their home team and
    their rights as they were, different for another person, another org,
    a demotion (a team or org permission, a platform permission dropped)
    or a key whose ``endpoints`` scope narrowed.

    Args:
        info: The connection's ``_account_info``, or None.

    Returns:
        A hashable tuple: user, org, home team, org permissions, each team
        with its permissions, platform permissions and the key's endpoint
        scope (None for an unscoped key). ``()`` for no session.
    """
    if not info:
        return ()
    org = getattr(info, 'organization', None)
    if not isinstance(org, dict):
        # An org read as an object (an older model shape) carries the same three fields
        org = {name: getattr(org, name, None) for name in ('id', 'permissions', 'teams')} if org else {}
    teams = org.get('teams') or []
    endpoints = getattr(info, 'endpoints', None)
    return (
        str(getattr(info, 'userId', '') or ''),
        str(org.get('id') or ''),
        str(getattr(info, 'devTeam', '') or ''),
        tuple(getattr(info, 'teamOrder', None) or ()),
        tuple(sorted(org.get('permissions') or ())),
        tuple(
            sorted(
                (str(team.get('id') or ''), tuple(sorted(team.get('permissions') or ())))
                for team in teams
                if isinstance(team, dict)
            )
        ),
        tuple(sorted(getattr(info, 'sysPermissions', None) or ())),
        None if endpoints is None else tuple(sorted(endpoints)),
    )


def standing_holds(conn: Any, standing: Tuple[Any, ...]) -> bool:
    """
    Whether the connection is still held at the standing a handler snapshotted (R324).

    Judged by whoever holds the connection once a replacing ``auth`` is done:
    while one ends the previous session, its successor is named before the
    first await (``conn._replaced_by``) and decides, so a re-auth by the same
    person with the same rights keeps the answer, and a different principal
    or changed rights withholds it. A replacement in progress with no
    successor named (``_session_transition`` alone) holds nothing. Otherwise
    the installed identity decides.

    Args:
        conn: The connection (a ``TaskConn``).
        standing: ``session_standing(conn._account_info)`` as the handler
            read it before its first await.

    Returns:
        True when whoever holds the connection has the snapshotted standing.
    """
    replaced_by = getattr(conn, '_replaced_by', None)
    if replaced_by is not None:
        return replaced_by == standing
    if getattr(conn, '_session_transition', False):
        return False
    return session_standing(getattr(conn, '_account_info', None)) == standing


def holding_standing(conn: Any) -> Tuple[Any, ...]:
    """
    The ``session_standing`` of whoever holds the connection: a replacing auth's successor from its first await on (R324).

    A replacing auth accepts the new principal, then ends the old session
    (``TaskConn._end_session``, which awaits the store's handles) with the
    old identity still installed, and installs the new one only after.
    Before its first await it names the successor (``conn._replaced_by``),
    so an answer made in that window is judged by who holds the connection
    once the end is done, never by the identity on its way out.

    Args:
        conn: The connection (a ``TaskConn``).

    Returns:
        The successor's standing while a replacing auth ends the old session, else the installed identity's.
    """
    replaced_by = getattr(conn, '_replaced_by', None)
    if replaced_by is not None:
        return replaced_by
    return session_standing(getattr(conn, '_account_info', None))


def require_standing(conn: Any, standing: Tuple[Any, ...], message: str) -> None:
    """
    Refuse unless the connection's session is still the principal a handler snapshotted (R324).

    Unlike ``require_session``, a refresh of the same person's session with
    the same rights passes once it has completed: see ``standing_holds``.

    Args:
        conn: The connection (a ``TaskConn``).
        standing: ``session_standing(conn._account_info)`` as the handler
            read it before its first await.
        message: The refusal: that the session changed, and what stands.

    Raises:
        SessionChanged: Another principal holds the connection, none does,
            or a replacing ``auth`` is still ending the snapshotted session.
    """
    if not standing_holds(conn, standing):
        raise SessionChanged(message)


def require_session(conn: Any, epoch: int, message: str) -> None:
    """
    Refuse unless the connection's session is still the one a handler snapshotted.

    Args:
        conn: The connection (a ``TaskConn``).
        epoch: ``conn._session_epoch`` as the handler read it with its
            snapshot of ``conn._account_info``, before its first await.
        message: The refusal: that the session changed, and what to do again.

    Raises:
        SessionChanged: The epoch moved: the session was ended or replaced.
    """
    if getattr(conn, '_session_epoch', 0) != epoch:
        raise SessionChanged(message)


#: The session refusals the handler of the request being dispatched answered with itself (R324): the
#: dispatch (``TaskConn._call_method``) keeps them rather than putting its own refusal in their place
_HANDLER_REFUSALS: ContextVar[Optional[List[str]]] = ContextVar('session_handler_refusals', default=None)


@contextmanager
def handler_refusals() -> Iterator[List[str]]:
    """
    Collect the session refusals one dispatch's handler answers with itself (R324).

    A ContextVar, not a connection attribute: one connection dispatches
    requests concurrently, and each dispatch sees only its own handler's
    refusals.

    Yields:
        The refusal messages ``note_refusal`` recorded while the block ran.
    """
    refusals: List[str] = []
    token = _HANDLER_REFUSALS.set(refusals)
    try:
        yield refusals
    finally:
        _HANDLER_REFUSALS.reset(token)


def note_refusal(message: str) -> None:
    """
    Record that the handler being dispatched answered with its own session refusal (R324).

    A raised ``SessionChanged`` is recorded where it becomes the error
    response (``TaskConn.build_exception``). A handler that returns its
    refusal as an error response instead (``app_deploy._Session.refused``:
    the SaaS wrapper would hide a raised one behind a ref) records it here
    itself. Outside a dispatch this does nothing.

    Args:
        message: The refusal the handler answered with.
    """
    refusals = _HANDLER_REFUSALS.get()
    if refusals is not None:
        refusals.append(message)


def connections_url() -> Optional[str]:
    """
    Where a person sees and makes their connections: the cloud's Settings, at Agent Connections.

    Only a host with a public origin has that page to point at: ``RR_APP_URL``
    pins it, on SaaS only. OSS and desktop engines get none; their clients
    open their own Settings. The link opens the Rocket Builder app with
    Settings at the Agent Connections page (the shell's ``settings`` deep
    link; the group is built into the shell's Settings).

    Returns:
        ``<RR_APP_URL>/?appid=rocketride.pipeBuilder&settings=<section>``, or
        None when ``RR_APP_URL`` is not set.
    """
    # Step 1: no public origin, no page to point at
    origin = os.environ.get('RR_APP_URL', '').rstrip('/')
    if not origin:
        return None

    # Step 2: the Agent Connections page
    query = urlencode({'appid': CONNECTIONS_APP_ID, SETTINGS_LINK_PARAM: CONNECTIONS_LANDING_SECTION})
    return f'{origin}/?{query}'
