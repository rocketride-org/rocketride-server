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
Dashboard Types for RocketRide Server Monitor.

Defines TypedDict structures for the server dashboard API response
(rrext_dashboard command), providing typed access to server overview
metrics, connection details, and task information.

Usage:
    from rocketride.types import DASHBOARD_RESPONSE

    dashboard: DASHBOARD_RESPONSE = await client.get_dashboard()
    print(f"Active tasks: {dashboard['overview']['activeTasks']}")
    for conn in dashboard['connections']:
        print(f"Connection {conn['id']}: {conn['messagesIn']} msgs in")
"""

from typing import Any, Dict, List, Literal, Optional, Union
from typing_extensions import NotRequired, TypedDict


class DASHBOARD_OVERVIEW(TypedDict):
    """Server-level aggregate metrics (scoped to the caller's account)."""

    totalConnections: int  # Number of currently active WebSocket connections for this account
    activeTasks: int  # Number of tasks currently in the registry for this account
    serverUptime: float  # Seconds since server started


class DASHBOARD_MONITOR(TypedDict):
    """A single monitor subscription with its event flags."""

    key: str  # Human-friendly subscription label
    flags: List[str]  # Active event type flags (e.g. ['summary', 'task'])


class DASHBOARD_CONNECTION(TypedDict, total=False):
    """Details for a single active WebSocket connection."""

    id: int  # Unique monotonic connection identifier
    connectedAt: float  # Unix timestamp when connection was established
    lastActivity: float  # Unix timestamp of last received message
    messagesIn: int  # Total messages received from this client
    messagesOut: int  # Total messages sent to this client
    authenticated: bool  # Whether the connection has completed auth
    clientId: str  # AccountInfo.clientid (account identifier)
    userId: Optional[str]  # Stable user identifier resolved server-side (None until authenticated)
    userName: Optional[str]  # User display name — displayName falling back to email (None when unauthenticated)
    orgId: Optional[str]  # Organization id (None when unauthenticated or without org membership)
    orgName: Optional[str]  # Organization display name (None when unauthenticated or without org membership)
    apikey: str  # Masked API key (first 4 + last 4 chars)
    clientInfo: Dict[str, str]  # Client name/version from auth handshake
    monitors: List[DASHBOARD_MONITOR]  # Active monitor subscriptions with flags
    attachedTasks: List[str]  # Task display names this connection is monitoring


class DASHBOARD_TASK(TypedDict, total=False):
    """Details for a single managed task."""

    id: str  # Human-readable task identifier (token_hash[:8].source)
    controlId: str  # Unique control handle (=control/<32 hex>) distinguishing controls at the same address
    name: str  # Display name ({task_name|task_id}.{component_name|source})
    projectId: str  # Project identifier
    source: str  # Source component identifier
    provider: str  # Provider name
    launchType: str  # 'execute': every task starts by execute
    startTime: float  # Unix timestamp when task was created
    elapsedTime: float  # Runtime duration in seconds
    completed: bool  # Whether the task has finished
    status: Optional[str]  # Current status message (running tasks only)
    exitCode: Optional[int]  # Exit code (completed tasks only)
    endTime: Optional[float]  # Unix timestamp of completion (completed tasks only)
    connections: int  # Number of attached client connections
    state: int  # TASK_STATE enum value
    idleTime: int  # Seconds since last activity
    ttl: int  # Time-to-live in seconds (0 = no timeout)
    metrics: Optional[Dict[str, Any]]  # Performance metrics (timers, counters)
    totalCount: int  # Total items to process
    completedCount: int  # Items completed so far
    rateCount: int  # Current processing rate (items/sec)
    rateSize: int  # Current processing rate (bytes/sec)
    awaitingRequestAfterRestart: bool  # True while a moved control awaits its next request after restart()


class DASHBOARD_RESPONSE(TypedDict):
    """Complete response from the rrext_dashboard command."""

    overview: DASHBOARD_OVERVIEW
    connections: List[DASHBOARD_CONNECTION]
    tasks: List[DASHBOARD_TASK]


# ============================================================================
# Paginated List Commands (rrext_list_connections / rrext_list_tasks)
# ============================================================================


class LIST_SORT_SPEC(TypedDict):
    """One sort instruction for a list command: a row key and a direction."""

    field: str  # The row key to sort by (e.g. 'startTime', 'connectedAt')
    dir: Literal['asc', 'desc']  # Sort direction


class LIST_PAGE_REQUEST(TypedDict, total=False):
    """
    Request arguments shared by the rrext_list_* commands (platform list-API
    convention). Keys are the wire argument names — page_size stays
    snake_case so a caller forwards {page, page_size, sort, filters, search}
    verbatim.
    """

    page: int  # 1-based page number (default 1)
    page_size: int  # Rows per page (server-clamped 1..100, default 50)
    search: str  # Free text matched case-insensitively over the searchable keys
    sort: List[LIST_SORT_SPEC]  # Sort instructions, most significant first
    # Flat {key: value} filters: a string means contains (strings) or coerced
    # equality (booleans/numbers); an array means set membership. Range bounds
    # ride as separate string entries under '<field>__gte' / '<field>__lte'.
    filters: Dict[str, Union[str, List[str]]]


class LIST_CONNECTIONS_RESPONSE(TypedDict):
    """Standard list envelope returned by the rrext_list_connections command."""

    rows: List[DASHBOARD_CONNECTION]  # The rows of the requested page
    total: int  # Total row count after search/filters, across all pages
    page: int  # The (clamped) 1-based page that was returned
    pageSize: int  # The (clamped) page size that was applied


class LIST_TASKS_RESPONSE(TypedDict):
    """Standard list envelope returned by the rrext_list_tasks command."""

    rows: List[DASHBOARD_TASK]  # The rows of the requested page
    total: int  # Total row count after search/filters, across all pages
    page: int  # The (clamped) 1-based page that was returned
    pageSize: int  # The (clamped) page size that was applied


# ============================================================================
# Dashboard Activity Events
# ============================================================================


class _DASHBOARD_EVENT_BASE(TypedDict):
    """Base fields shared by all dashboard events."""

    timestamp: float  # Unix timestamp when the event occurred


class DASHBOARD_EVENT_CONNECTION_ADDED(_DASHBOARD_EVENT_BASE):
    """A new connection authenticated with the server."""

    action: Literal['connection_added']
    connectionId: int
    clientName: Optional[str]
    clientVersion: Optional[str]
    protocol: Optional[int]  # Wire protocol the login negotiated: 2, or 1 for a 1.x client that named none
    clientId: Optional[str]


class DASHBOARD_EVENT_CONNECTION_REMOVED(_DASHBOARD_EVENT_BASE):
    """A connection was closed."""

    action: Literal['connection_removed']
    connectionId: int
    clientName: Optional[str]
    clientVersion: Optional[str]


class DASHBOARD_EVENT_TASK_STARTED(_DASHBOARD_EVENT_BASE):
    """A task was started or restarted."""

    action: Literal['task_started']
    taskId: str


class DASHBOARD_EVENT_TASK_STOPPED(_DASHBOARD_EVENT_BASE):
    """A task stopped (completed or errored)."""

    action: Literal['task_stopped']
    taskId: str


class DASHBOARD_EVENT_TASK_REMOVED(_DASHBOARD_EVENT_BASE):
    """A completed task was cleaned up from the registry."""

    action: Literal['task_removed']
    taskId: str


class DASHBOARD_EVENT_TASK_ERROR(_DASHBOARD_EVENT_BASE):
    """A task exited with a non-zero exit code."""

    action: Literal['task_error']
    taskId: str
    exitCode: int
    exitMessage: Optional[str]


class DASHBOARD_EVENT_AUTH_FAILED(_DASHBOARD_EVENT_BASE):
    """An authentication attempt failed."""

    action: Literal['auth_failed']
    connectionId: int
    reason: str


class DASHBOARD_EVENT_MONITOR_CHANGED(_DASHBOARD_EVENT_BASE):
    """A monitor subscription changed on a connection."""

    action: Literal['monitor_changed']
    connectionId: int
    clientName: Optional[str]
    clientVersion: Optional[str]
    key: str
    change: Literal['subscribed', 'unsubscribed']


DASHBOARD_EVENT = Union[
    DASHBOARD_EVENT_CONNECTION_ADDED,
    DASHBOARD_EVENT_CONNECTION_REMOVED,
    DASHBOARD_EVENT_TASK_STARTED,
    DASHBOARD_EVENT_TASK_STOPPED,
    DASHBOARD_EVENT_TASK_REMOVED,
    DASHBOARD_EVENT_TASK_ERROR,
    DASHBOARD_EVENT_AUTH_FAILED,
    DASHBOARD_EVENT_MONITOR_CHANGED,
]


# =============================================================================
# ENGINE MAP: tasks, the engine each points to, and the IGlobal sets
# =============================================================================
#
# A wildcard DASHBOARD subscription (it needs task.monitor) is answered with
# one apaevt_dashboard event whose action is 'engine_map': every task the
# caller sees. After it, at most once a second, 'engine_map_update' events
# carry the rows that changed, whole, and the ids of the rows that left. A
# client keeps the rows by id and replaces or removes them; a gap in ``seq``
# means an update was lost, and removing and adding the subscription again
# brings a new snapshot.


class ENGINE_MAP_OPEN_PIPE(TypedDict):
    """One pipe a task has open on an engine: a request in progress."""

    engineId: str
    slot: int
    traceId: str
    bytes: int
    openerId: Optional[str]
    openerName: Optional[str]


class ENGINE_MAP_DRAIN(TypedDict):
    """An engine a task moved off while requests it opened there are still finishing."""

    engineId: str
    globalKey: str
    since: float


class ENGINE_MAP_STATS(TypedDict):
    """What a task's own requests did: counts and bytes, never its engine's totals."""

    total: int
    completed: int
    failed: int
    completedSize: int
    failedSize: int
    failedStreak: int


class ENGINE_MAP_CONTROL(TypedDict):
    """
    One task: a caller's run of a pipeline (the server's TaskControl).

    ``controlId`` is unique per task; two tasks can share one ``address``.
    ``state`` is 'running', 'starting', 'dormant' (its engine stopped; the next
    request starts it), 'awaiting' (a restart moved it; the next request starts
    or joins the new engine) or 'stopped'. ``engineId`` is None when the task
    points to no engine. ``failing`` says its requests are not working right
    now, and ``failingReason`` why: 'requests' or 'engine'.
    """

    controlId: str
    name: str
    address: str
    projectId: Optional[str]
    source: Optional[str]
    runKind: Literal['dev', 'deploy']
    rung: str
    trigger: str
    userId: Optional[str]
    userName: Optional[str]
    callerId: Optional[str]
    callerName: Optional[str]
    teamId: Optional[str]
    orgId: Optional[str]
    orgName: Optional[str]
    ownerKind: Literal['user', 'team', 'org']
    ownerId: Optional[str]
    envTeam: Optional[str]
    state: Literal['running', 'starting', 'dormant', 'awaiting', 'stopped']
    status: Optional[str]
    failing: bool
    failingReason: Optional[Literal['requests', 'engine']]
    startTime: float
    lastActivity: float
    ttl: float
    requestsInFlight: int
    engineId: Optional[str]
    globalKey: str
    draining: List[ENGINE_MAP_DRAIN]
    stats: ENGINE_MAP_STATS
    openPipes: List[ENGINE_MAP_OPEN_PIPE]


class _ENGINE_MAP_ENGINE_BASE(TypedDict):
    id: str
    kind: Literal['shared', 'private', 'self-driven']
    shape: List[str]
    state: Literal['starting', 'running', 'stopping', 'stopped', 'failed']
    startTime: float


class ENGINE_MAP_ENGINE(_ENGINE_MAP_ENGINE_BASE, total=False):
    """
    One engine process.

    The process figures (``key``, ``pid``, ``threads``, ``cpuPercent``,
    ``memoryMb``, ``holders``) are absent from a SHARED engine's row unless
    the viewer is an operator (sys.admin): they are every holder's work.
    A standalone server has one person, who is sent them.
    """

    key: str
    pid: Optional[int]
    threads: Optional[int]
    cpuPercent: int
    memoryMb: int
    holders: int


class ENGINE_MAP_NODE(TypedDict):
    """One node a set holds an IGlobal for."""

    id: str
    provider: Optional[str]
    releasing: bool


class ENGINE_MAP_GLOBAL_SET(TypedDict):
    """
    The IGlobals one caller of one task has inside one engine.

    ``state`` is 'releasing' once a release marked it: it ends when its last
    request lets go. ``current`` is False for a set of an earlier configuration.
    """

    id: str
    engineId: str
    controlId: str
    callerId: Optional[str]
    callerName: Optional[str]
    orgId: Optional[str]
    orgName: Optional[str]
    globalKey: str
    state: Literal['ready', 'releasing']
    releasingSince: Optional[float]
    current: bool
    nodes: List[ENGINE_MAP_NODE]
    builtAt: float


class ENGINE_MAP_REMOVED(TypedDict):
    """The ids of the rows that left the map."""

    controls: List[str]
    engines: List[str]
    globalSets: List[str]


class DASHBOARD_EVENT_ENGINE_MAP(_DASHBOARD_EVENT_BASE):
    """The whole engine map: sent once, when a wildcard DASHBOARD subscription is added (``seq`` 0)."""

    action: Literal['engine_map']
    seq: int
    controls: List[ENGINE_MAP_CONTROL]
    engines: List[ENGINE_MAP_ENGINE]
    globalSets: List[ENGINE_MAP_GLOBAL_SET]
    # Present, and True, on the empty map sent when the subscriber's permission lapsed while the subscription
    # stands: empty because they may not see it, not because nothing is running. The whole map follows, without
    # this key, when the permission returns
    lapsed: NotRequired[Literal[True]]


class DASHBOARD_EVENT_ENGINE_MAP_UPDATE(_DASHBOARD_EVENT_BASE):
    """What changed since the last event: whole rows to replace by id, and the ids of rows that left."""

    action: Literal['engine_map_update']
    seq: int
    controls: List[ENGINE_MAP_CONTROL]
    engines: List[ENGINE_MAP_ENGINE]
    globalSets: List[ENGINE_MAP_GLOBAL_SET]
    removed: ENGINE_MAP_REMOVED


#: The engine map events an apaevt_dashboard body can be, beside the activity events of DASHBOARD_EVENT
DASHBOARD_ENGINE_MAP_EVENT = Union[DASHBOARD_EVENT_ENGINE_MAP, DASHBOARD_EVENT_ENGINE_MAP_UPDATE]
