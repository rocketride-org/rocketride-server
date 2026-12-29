/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Dashboard Types for RocketRide Server Monitor.
 *
 * Type definitions for the rrext_dashboard DAP command response and
 * server-level dashboard push events (apaevt_dashboard).
 */

/** Server-level aggregate metrics (scoped to the caller's account). */
export interface DashboardOverview {
	/** Number of currently active WebSocket connections for this account. */
	totalConnections: number;
	/** Number of tasks currently in the registry for this account. */
	activeTasks: number;
	/** Seconds since server started. */
	serverUptime: number;
}

/** Details for a single active WebSocket connection. */
export interface DashboardConnection {
	/** Unique monotonic connection identifier. */
	id: number;
	/** Unix timestamp when connection was established. */
	connectedAt: number;
	/** Unix timestamp of last received message. */
	lastActivity: number;
	/** Total messages received from this client. */
	messagesIn: number;
	/** Total messages sent to this client. */
	messagesOut: number;
	/** Whether the connection has completed auth. */
	authenticated: boolean;
	/** AccountInfo.clientid (account identifier). */
	clientId: string | null;
	/** Stable user identifier resolved server-side from the connection's account (null until the connection authenticates). */
	userId?: string | null;
	/** Human display name of the authenticated user — displayName falling back to email (null when unauthenticated or nameless). */
	userName?: string | null;
	/** Organization id of the authenticated user (null when unauthenticated or without org membership). */
	orgId?: string | null;
	/** Organization display name of the authenticated user (null when unauthenticated or without org membership). */
	orgName?: string | null;
	/** Masked API key (first 4 + last 4 chars). */
	apikey: string;
	/** Client name/version from auth handshake. */
	clientInfo: Record<string, string>;
	/** Active monitor subscriptions with their event flags. */
	monitors: { key: string; flags: string[] }[];
	/** Task display names this connection is monitoring. */
	attachedTasks: string[];
}

/** Details for a single managed task. */
export interface DashboardTask {
	/** Internal task identifier (token[:8].source). */
	id: string;
	/** Display name (pipeline filename, config name, or source ID). */
	name: string;
	/** The control's address (`developerId.pipelineId.source`) — what `tool()` and `interfaces()` take. */
	address?: string;
	/** Project identifier. */
	projectId: string;
	/** Source component identifier. */
	source: string;
	/** Provider name. */
	provider: string;
	/** 'execute': every task starts by execute. */
	launchType: string;
	/** Unix timestamp when task was created. */
	startTime: number;
	/** Runtime duration in seconds. */
	elapsedTime: number;
	/** Whether the task has finished. */
	completed: boolean;
	/** Current status message (running tasks only). */
	status: string | null;
	/** Exit code (completed tasks only). */
	exitCode: number | null;
	/** Unix timestamp of completion (completed tasks only). */
	endTime: number | null;
	/** Number of attached client connections. */
	connections: number;
	/** TASK_STATE enum value. */
	state: number;
	/** Seconds since last activity. */
	idleTime: number;
	/** Time-to-live in seconds (0 = no timeout). */
	ttl: number;
	/** Performance metrics (timers, counters). */
	metrics: Record<string, unknown> | null;
	/** Total items to process. */
	totalCount: number;
	/** Items completed so far. */
	completedCount: number;
	/** Current processing rate (items/sec). */
	rateCount: number;
	/** Current processing rate (bytes/sec). */
	rateSize: number;
	/** Requests sent to the task's engine process that it has not answered yet (absent from an older server). */
	requestsInFlight?: number;
}

/** Complete response from the rrext_dashboard command. */
export interface DashboardResponse {
	overview: DashboardOverview;
	connections: DashboardConnection[];
	tasks: DashboardTask[];
}

/** One sort instruction for a list command: a row key and a direction. */
export interface ListSortSpec {
	/** The row key to sort by (e.g. 'startTime', 'connectedAt'). */
	field: string;
	/** Sort direction. */
	dir: 'asc' | 'desc';
}

/**
 * Request arguments shared by the rrext_list_* commands (platform list-API
 * convention). Field names are the wire argument names — page_size stays
 * snake_case so a grid fetcher forwards {page, page_size, sort, filters,
 * search} verbatim.
 */
export interface ListPageRequest {
	/** 1-based page number (default 1). */
	page?: number;
	/** Rows per page (server-clamped 1..100, default 50). */
	page_size?: number;
	/** Free text matched case-insensitively over the command's searchable keys. */
	search?: string;
	/** Sort instructions, most significant first; unknown fields are ignored. */
	sort?: ListSortSpec[];
	/**
	 * Flat {key: value} filters. A string value means contains (strings) or
	 * coerced equality (booleans/numbers); an array means set membership.
	 * Range bounds ride as separate string entries under `${field}__gte` /
	 * `${field}__lte` keys (a date-only upper bound is end-of-day inclusive).
	 */
	filters?: Record<string, string | string[]>;
}

/** Standard list envelope returned by the rrext_list_* commands. */
export interface ListPageResponse<TRow> {
	/** The rows of the requested page. */
	rows: TRow[];
	/** Total row count after search/filters, across all pages. */
	total: number;
	/** The (clamped) 1-based page that was returned. */
	page: number;
	/** The (clamped) page size that was applied. */
	pageSize: number;
}

/** Response from the rrext_list_connections command. */
export type ListConnectionsResponse = ListPageResponse<DashboardConnection>;

/** Response from the rrext_list_tasks command. */
export type ListTasksResponse = ListPageResponse<DashboardTask>;

/** Base fields shared by all dashboard events. */
interface DashboardEventBase {
	/** Unix timestamp when the event occurred. */
	timestamp: number;
}

/** A new connection authenticated with the server. */
interface DashboardConnectionAdded extends DashboardEventBase {
	action: 'connection_added';
	/** Unique monotonic connection identifier. */
	connectionId: number;
	/** Client display name from auth handshake. */
	clientName?: string | null;
	/** Client version from auth handshake. */
	clientVersion?: string | null;
	/** Wire protocol the login negotiated: 2, or 1 for a 1.x client that named none. */
	protocol?: number | null;
	/** Account identifier. */
	clientId?: string | null;
}

/** A connection was closed. */
interface DashboardConnectionRemoved extends DashboardEventBase {
	action: 'connection_removed';
	/** Unique monotonic connection identifier. */
	connectionId: number;
	/** Client display name from auth handshake. */
	clientName?: string | null;
	/** Client version from auth handshake. */
	clientVersion?: string | null;
}

/** A task was started or restarted. */
interface DashboardTaskStarted extends DashboardEventBase {
	action: 'task_started';
	/** Task display identifier. */
	taskId: string;
}

/** A task stopped (completed or errored). */
interface DashboardTaskStopped extends DashboardEventBase {
	action: 'task_stopped';
	/** Task display identifier. */
	taskId: string;
}

/** A completed task was cleaned up from the registry. */
interface DashboardTaskRemoved extends DashboardEventBase {
	action: 'task_removed';
	/** Task display identifier. */
	taskId: string;
}

/** A task exited with a non-zero exit code. */
interface DashboardTaskError extends DashboardEventBase {
	action: 'task_error';
	/** Task display identifier. */
	taskId: string;
	/** Process exit code. */
	exitCode: number;
	/** Exit message from the engine. */
	exitMessage?: string | null;
}

/** An authentication attempt failed. */
interface DashboardAuthFailed extends DashboardEventBase {
	action: 'auth_failed';
	/** Unique monotonic connection identifier. */
	connectionId: number;
	/** Reason the auth was rejected. */
	reason: string;
}

/** A monitor subscription changed on a connection. */
interface DashboardMonitorChanged extends DashboardEventBase {
	action: 'monitor_changed';
	/** Unique monotonic connection identifier. */
	connectionId: number;
	/** Client display name from auth handshake. */
	clientName?: string | null;
	/** Client version from auth handshake. */
	clientVersion?: string | null;
	/** The monitor key that changed. */
	key: string;
	/** Whether the monitor was added or removed. */
	change: 'subscribed' | 'unsubscribed';
}

/** Discriminated union of all dashboard activity events. */
export type DashboardEvent = DashboardConnectionAdded | DashboardConnectionRemoved | DashboardTaskStarted | DashboardTaskStopped | DashboardTaskRemoved | DashboardTaskError | DashboardAuthFailed | DashboardMonitorChanged;

// =============================================================================
// ENGINE MAP — tasks, the engine each points to, and the IGlobal sets
// =============================================================================
//
// A wildcard DASHBOARD subscription (it needs task.monitor) is answered with
// one apaevt_dashboard event whose action is 'engine_map': every task the
// caller sees. After it, at most once a second, 'engine_map_update' events
// carry the rows that changed, whole, and the ids of the rows that left. A
// client keeps the rows by id and replaces or removes them; a gap in `seq`
// means an update was lost, and removing and adding the subscription again
// brings a new snapshot.
// =============================================================================

/** One pipe a task has open on an engine: a request in progress. */
export interface EngineMapOpenPipe {
	/** The engine the pipe was opened on (`EngineMapEngine.id`). */
	engineId: string;
	/** The pipe's slot number on that engine. */
	slot: number;
	/** The request tree's trace id. */
	traceId: string;
	/** Bytes the pipe's writes carried so far. */
	bytes: number;
	/** The user who opened it (null for a caller with no user). */
	openerId: string | null;
	/** That user's display name, when the server knows it. */
	openerName: string | null;
}

/** An engine a task moved off while requests it opened there are still finishing. */
export interface EngineMapDrain {
	/** The engine the requests are finishing on. */
	engineId: string;
	/** The global key those requests opened under. */
	globalKey: string;
	/** Unix time the drain began. */
	since: number;
}

/** What a task's own requests did: counts and bytes, never its engine's totals. */
export interface EngineMapStats {
	/** Requests opened. */
	total: number;
	/** Requests that finished without failure. */
	completed: number;
	/** Requests that failed. */
	failed: number;
	/** Bytes written by requests that completed. */
	completedSize: number;
	/** Bytes written by requests that failed. */
	failedSize: number;
	/** Requests that failed since the last one that completed. */
	failedStreak: number;
}

/** One task: a caller's run of a pipeline (the server's TaskControl). */
export interface EngineMapControl {
	/** The task's id: the control id every command names. Unique per task. */
	controlId: string;
	/** Display name: the pipeline's name, else its address. */
	name: string;
	/** `developerId.pipelineId.source`. Two tasks can share one address. */
	address: string;
	/** Pipeline id. */
	projectId: string | null;
	/** Entry source component id. */
	source: string | null;
	/** 'deploy' for a run of a publication, 'dev' for a pipeline the call sent. */
	runKind: 'dev' | 'deploy';
	/** The rung that answered: 'me', 'team', 'org' or 'public'. */
	rung: string;
	/** What fired a deployment run: '', 'manual', 'schedule' or 'submit'. */
	trigger: string;
	/** The run's ledger user. */
	userId: string | null;
	/** That user's display name, when the server knows it. */
	userName: string | null;
	/** The caller the task runs for (null for a run with no caller: a schedule, a listener). */
	callerId: string | null;
	/** The caller's display name, when the server knows it. */
	callerName: string | null;
	/** The ledger team. */
	teamId: string | null;
	/** The paying org. */
	orgId: string | null;
	/** The org's display name, when the server knows it. */
	orgName: string | null;
	/** Who owns the run. */
	ownerKind: 'user' | 'team' | 'org';
	/** The owner's id. */
	ownerId: string | null;
	/** The team layer of the run's environment. */
	envTeam: string | null;
	/**
	 * What the task is doing: 'running' or 'starting' (its engine's
	 * availability), 'dormant' (its engine stopped; the next request starts
	 * it), 'awaiting' (a restart moved it; the next request starts or joins
	 * the new engine), 'stopped' (it holds no engine).
	 */
	state: 'running' | 'starting' | 'dormant' | 'awaiting' | 'stopped';
	/** Status line (never a shared engine's, which is other holders' work too). */
	status: string | null;
	/** Whether its requests are not working right now. */
	failing: boolean;
	/** Why: 'requests' (its last requests all failed) or 'engine' (its engine crashed and has not come back). */
	failingReason: 'requests' | 'engine' | null;
	/** Unix time its engine started (0 without one). */
	startTime: number;
	/** Unix time of its last activity; count idle time from it. */
	lastActivity: number;
	/** Idle time-to-live in seconds (0 = no limit). */
	ttl: number;
	/** Its own requests still open. */
	requestsInFlight: number;
	/** The engine it points to (`EngineMapEngine.id`); null when dormant, awaiting or stopped. */
	engineId: string | null;
	/** The fingerprint of its resolved configuration: what keys its IGlobal sets. */
	globalKey: string;
	/** Engines it moved off and is still finishing requests on. */
	draining: EngineMapDrain[];
	/** Its own counts. */
	stats: EngineMapStats;
	/** The pipes it has open, on whichever engine each was opened. */
	openPipes: EngineMapOpenPipe[];
}

/** One engine process. */
export interface EngineMapEngine {
	/** The engine's id in the map (not its engine key). */
	id: string;
	/** 'shared' (many tasks hold it), 'private' (one owner's) or 'self-driven' (a listener or scan source's own). */
	kind: 'shared' | 'private' | 'self-driven';
	/** The provider of each component it runs, its entry source first. */
	shape: string[];
	/** The process's state. */
	state: 'starting' | 'running' | 'stopping' | 'stopped' | 'failed';
	/** Unix time it started (0 before it did). */
	startTime: number;
	// The process figures below are absent from a SHARED engine's row unless
	// the viewer is an operator (sys.admin): they are every holder's work.
	// A standalone server has one person, who is sent them.
	/** The engine key. */
	key?: string;
	/** Process id. */
	pid?: number | null;
	/** Thread count. */
	threads?: number | null;
	/** CPU use, whole percent. */
	cpuPercent?: number;
	/** Memory use, whole megabytes. */
	memoryMb?: number;
	/** How many tasks hold it, the viewer's and everyone else's. */
	holders?: number;
}

/** The IGlobals one caller of one task has inside one engine. */
export interface EngineMapGlobalSet {
	/** The set's id in the map. */
	id: string;
	/** The engine it lives in. */
	engineId: string;
	/** The task it belongs to. */
	controlId: string;
	/** The caller it was built for (null for the task's own). */
	callerId: string | null;
	/** The caller's display name, when the server knows it. */
	callerName: string | null;
	/** The caller's org. */
	orgId: string | null;
	/** The org's display name, when the server knows it. */
	orgName: string | null;
	/** The configuration fingerprint it was built from. */
	globalKey: string;
	/** 'releasing': a release marked it and it ends when its last request lets go. */
	state: 'ready' | 'releasing';
	/** Unix time it was marked for release (null while it is not). */
	releasingSince: number | null;
	/** Whether the task's new requests run on it; false for a set of an earlier configuration. */
	current: boolean;
	/** The nodes it holds an IGlobal for. */
	nodes: { id: string; provider: string | null; releasing: boolean }[];
	/** Unix time its first IGlobal was built. */
	builtAt: number;
}

/** The whole engine map: sent once, when a wildcard DASHBOARD subscription is added. */
export interface DashboardEngineMap {
	action: 'engine_map';
	/** Unix timestamp of the snapshot. */
	timestamp: number;
	/** This connection's sequence number: 0 for a snapshot. */
	seq: number;
	controls: EngineMapControl[];
	engines: EngineMapEngine[];
	globalSets: EngineMapGlobalSet[];
	/**
	 * Present, and true, on the empty map sent when the subscriber's
	 * permission lapsed while the subscription stands: the map is empty
	 * because they may not see it, not because nothing is running. The whole
	 * map follows, without this field, when the permission returns.
	 */
	lapsed?: true;
}

/** What changed since the last event: whole rows to replace by id, and the ids of rows that left. */
export interface DashboardEngineMapUpdate {
	action: 'engine_map_update';
	/** Unix timestamp of the update. */
	timestamp: number;
	/** One more than the previous event's; a gap means an update was lost. */
	seq: number;
	controls: EngineMapControl[];
	engines: EngineMapEngine[];
	globalSets: EngineMapGlobalSet[];
	removed: { controls: string[]; engines: string[]; globalSets: string[] };
}

/** The engine map events an apaevt_dashboard body can be, beside the activity events of {@link DashboardEvent}. */
export type DashboardEngineMapEvent = DashboardEngineMap | DashboardEngineMapUpdate;
