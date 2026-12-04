// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Shared fold of `apaevt_task` lifecycle events, and of the
 * `apaevt_status_update` bodies that reach the same lane, into the sidebar's
 * task state — used by BOTH hosts (rocket-ui SidebarProvider and the VS Code
 * SidebarWebview) so the dev-view classification exists exactly once. An
 * `end` ends a run whatever its `reason`, the `'restart'` that announces a
 * control a restart moved off its engine included.
 *
 * The classification rule: DEPLOY runs are not dev tasks. They belong to
 * their team's deployment (opened from the pipeline's DEPLOY page) and
 * never enter the active/ad-hoc lists. Every path of the fold applies it —
 * the top-level event, each row of a bulk `running` snapshot, and the
 * unknown-task rebuild — because the connection's event firehose carries
 * deploy events whenever a team-scoped subscription is open.
 */

import { TASK_STATE } from '../types';
import type { ActiveTaskState, UnknownTask } from './types';

// =============================================================================
// TYPES
// =============================================================================

/** The subset of an `apaevt_task` body the fold consumes. */
export interface TaskLifecycleEvent {
	/** Lifecycle action: 'begin' | 'restart' | 'running' | 'end'. */
	action?: string;
	/** Project identity of the run (absent on bulk snapshots). */
	projectId?: string;
	/** Source component id of the run (absent on bulk snapshots). */
	source?: string;
	/** Display name of the task, when the server knows one. */
	name?: string;
	/**
	 * The run's full address, `developerId.projectId.sourceId`: what a run is
	 * matched to a local pipeline by (projectId and source alone are not
	 * unique across developers). Absent on a server that predates it.
	 */
	address?: string;
	/** The rung that serves the run: `spec` (your own Play run), `me`, `team`, `org` or `public`. */
	rung?: string;
	/** The registry version a published run serves (absent on a `spec` run). */
	version?: number;
	/** True when the run serves a version the caller pinned (`:N`). */
	pinned?: boolean;
	/** Run classification stamp: deploy runs never enter the dev lists. */
	runKind?: string;
	/** Owning team of a deploy run (the stamped body carries the OWNER). */
	teamId?: string;
	/**
	 * Why an `end` ended the run, when the server says: `'restart'` when a
	 * restart moved the control off its engine (its next request starts it
	 * again, with a `begin`), else the engine's stop reason (`'user'`, `'ttl'`).
	 * Every `end` ends the entry alike; the reason is carried for the reader.
	 */
	reason?: string;
	/** Bulk `running` snapshot rows (each row carries its own stamps). */
	tasks?: Array<{ projectId: string; source: string; name?: string; address?: string; rung?: string; version?: number; pinned?: boolean; runKind?: string; teamId?: string }>;
}

/**
 * The host's test of whether a run belongs to one of its local pipelines:
 * by the run's full address when the server sends it (the address is
 * unique; projectId+sourceId is not), else by projectId+sourceId.
 */
export type KnownTaskTest = (projectId: string, sourceId: string, address?: string) => boolean;

/**
 * Whether a run belongs to one local pipeline entry.
 *
 * With the run's full address and the signed-in org's developer id, the
 * entry's own address for each of its sources
 * (`developerId.projectId.sourceId`) must equal it: two developers can
 * both have a `myPipe.dropper_1`, and an app's run of the same project
 * lives under the app's publisher. Without either (a server that predates
 * the address, an org with no developer id), projectId+sourceId decides.
 *
 * @param entry - The local pipeline entry (its project id and sources).
 * @param projectId - The run's project id.
 * @param sourceId - The run's source component id.
 * @param address - The run's full address, when the server sent it.
 * @param developerId - The signed-in org's developer id, when it has one.
 * @returns True when the run is this entry's.
 */
export function runMatchesEntry(entry: { projectId?: string; sources?: ReadonlyArray<{ id: string }> }, projectId: string, sourceId: string, address?: string, developerId?: string | null): boolean {
	if (address && developerId) return !!entry.projectId && !!entry.sources?.some((s) => `${developerId}.${entry.projectId}.${s.id}` === address);
	return entry.projectId === projectId && !!entry.sources?.some((s) => s.id === sourceId);
}

/** The subset of an `apaevt_status_update` body the status fold consumes. */
export interface TaskStatusEvent {
	/** Project identity of the run. */
	project_id?: string;
	/** Source component id of the run. */
	source?: string;
	/** Display name of the task. */
	name?: string;
	/** The run's full address, `developerId.projectId.sourceId` (see {@link TaskLifecycleEvent.address}). */
	address?: string;
	/** Run classification stamp: deploy runs never enter the dev lists. */
	runKind?: string;
	/** True once the run is over (completed, stopped, or a control a restart moved, which reads stopped). */
	completed?: boolean;
	/** The TASK_STATE the status reads. */
	state?: number;
	/** The run's errors as the status carries them. */
	errors?: string[];
	/** The run's warnings as the status carries them. */
	warnings?: string[];
}

/** The fold's output: the next task state, or null when nothing changed. */
export interface TaskFoldResult {
	/** Next active-task map (keyed 'projectId.sourceId'). */
	activeTasks: Map<string, ActiveTaskState>;
	/** Next unknown-task list (server runs with no local pipeline file). */
	unknownTasks: UnknownTask[];
}

// =============================================================================
// FOLD
// =============================================================================

/**
 * Fold one `apaevt_task` event into the sidebar task state.
 *
 * Pure function: returns fresh collections, never mutates the inputs.
 * Returns null when the event is not a dev-view task event (e.g. a deploy
 * run's lifecycle) so callers can skip their state updates entirely.
 *
 * @param event - The apaevt_task body (see {@link TaskLifecycleEvent}).
 * @param activeTasks - Current active-task map (keyed 'projectId.sourceId').
 * @param unknownTasks - Current unknown-task list.
 * @param isKnownTask - Host predicate: does projectId+sourceId match a local pipeline file.
 * @returns The next state, or null when the event does not affect the dev view.
 */
export function foldTaskEvent(
	event: TaskLifecycleEvent,
	activeTasks: Map<string, ActiveTaskState>,
	unknownTasks: UnknownTask[],
	isKnownTask: KnownTaskTest,
): TaskFoldResult | null {
	const { action, projectId, source: sourceId, address } = event;

	// Deploy runs are not dev tasks — see the module docstring.
	if (event.runKind === 'deploy') return null;

	// Fresh collections to fold into, so the inputs are never mutated
	const key = `${projectId}.${sourceId}`;
	const nextActive = new Map(activeTasks);
	let nextUnknown = unknownTasks;

	switch (action) {
		case 'begin':
		case 'restart': {
			// A begin/restart is a NEW run: stale diagnostics from the previous
			// run reset here, so a lingering warning chip always describes the
			// run the user is looking at (indicator-semantics decision: dots =
			// liveness, chips = the LAST run's diagnostics).
			nextActive.set(key, { running: true, errors: [], warnings: [] });
			if (projectId && sourceId && !isKnownTask(projectId, sourceId, address)) {
				if (!unknownTasks.some((ut) => ut.projectId === projectId && ut.sourceId === sourceId)) {
					nextUnknown = [
						...unknownTasks,
						{ projectId, sourceId, displayName: event.name || sourceId, projectLabel: address || projectId.substring(0, 8), ...(address ? { address } : {}) },
					];
				}
			}
			break;
		}

		case 'running': {
			// Bulk snapshot: rebuild the RUNNING set from the server state.
			// Each ROW carries its own runKind — the snapshot event itself has
			// none, so the per-row filter is what keeps deploy runs out.
			const rows = (event.tasks ?? []).filter((t) => t.runKind !== 'deploy');
			nextActive.clear();
			for (const t of rows) {
				// A task that was already RUNNING keeps its indicators — the
				// snapshot confirms liveness, it does not reset them. A retained
				// COMPLETED entry the snapshot reports running again is a NEW
				// run: its diagnostics reset, same rule as begin/restart.
				const prev = activeTasks.get(`${t.projectId}.${t.source}`);
				const carry = prev?.running ? prev : undefined;
				nextActive.set(`${t.projectId}.${t.source}`, { running: true, errors: carry?.errors ?? [], warnings: carry?.warnings ?? [] });
			}
			// Completed entries absent from the snapshot keep their last-run
			// chips — the snapshot enumerates what is RUNNING; it says nothing
			// about history (the next begin/restart still resets them).
			for (const [k, v] of activeTasks) {
				if (!v.running && !nextActive.has(k)) nextActive.set(k, v);
			}
			// The unknown rows are the running ones with no local file, each
			// keeping the row it already had
			nextUnknown = rows
				.filter((t) => !isKnownTask(t.projectId, t.source, t.address))
				.map((t) => {
					const existing = unknownTasks.find((ut) => ut.projectId === t.projectId && ut.sourceId === t.source);
					return existing ?? { projectId: t.projectId, sourceId: t.source, displayName: t.name || t.source, projectLabel: t.address || t.projectId.substring(0, 8), ...(t.address ? { address: t.address } : {}) };
				});
			break;
		}

		case 'end': {
			// Liveness ends; the LAST run's diagnostics stay on the entry
			// (running: false) so chips keep describing the finished run until
			// the next begin/restart resets them — the tooltip's "Last run"
			// contract. Unknown tasks leave the view with their row, so their
			// entry is dropped rather than retained. An end whose reason is
			// 'restart' is a control a restart moved off its engine: the server
			// sends it on the task channel this list always listens to, so the
			// pipeline leaves the running list here even when no editor
			// monitors its status; its next request sends a begin.
			const existing = nextActive.get(key);
			if (existing && projectId && sourceId && isKnownTask(projectId, sourceId, address)) {
				nextActive.set(key, { running: false, errors: existing.errors, warnings: existing.warnings });
			} else {
				nextActive.delete(key);
			}
			nextUnknown = unknownTasks.filter((ut) => !(ut.projectId === projectId && ut.sourceId === sourceId));
			break;
		}

		default:
			return null;
	}

	return { activeTasks: nextActive, unknownTasks: nextUnknown };
}

// =============================================================================
// STATUS FOLD
// =============================================================================

/** The states a live run reads (the ones its Play button shows Stop for). */
const LIVE_STATES: ReadonlySet<number> = new Set([TASK_STATE.STARTING, TASK_STATE.INITIALIZING, TASK_STATE.RUNNING]);

/**
 * Fold one `apaevt_status_update` body into the sidebar task state.
 *
 * The list follows the STATUS the server announces as well as the lifecycle
 * events, and still needs both for the servers that predate two of those
 * events. A current server sends a control whose request joins an engine
 * already running for another holder its own `begin`, once; a server that
 * predates it sends no begin then, only a status that reads live. And a
 * server that predates the restart `end` announces a control a restart
 * moved to another engine only by a status that reads stopped (a current
 * server sends that status with `awaitingRequestAfterRestart` AND an `end`
 * with reason `'restart'`, and the two fold to the same entry). So a status
 * that reads over (completed, stopped) ends the entry as an `end` does, and
 * one that reads live while the entry is not running starts it as a `begin`
 * does. Either way the entry carries the status's own errors and warnings,
 * as every status update always set them. Statuses reach the list only for
 * the runs an editor monitors; lifecycle events reach it for every run.
 *
 * Pure function: returns fresh collections, never mutates the inputs.
 *
 * @param body - The apaevt_status_update body (see {@link TaskStatusEvent}).
 * @param activeTasks - Current active-task map (keyed 'projectId.sourceId').
 * @param unknownTasks - Current unknown-task list.
 * @param isKnownTask - Host predicate: does projectId+sourceId match a local pipeline file.
 * @returns The next state, or null when the body does not affect the dev view.
 */
export function foldTaskStatus(
	body: TaskStatusEvent,
	activeTasks: Map<string, ActiveTaskState>,
	unknownTasks: UnknownTask[],
	isKnownTask: KnownTaskTest,
): TaskFoldResult | null {
	// Step 1: a dev run with an identity, or nothing (deploy runs belong to their deployment)
	const { project_id: projectId, source: sourceId, address } = body;
	if (!projectId || !sourceId || body.runKind === 'deploy') return null;
	const key = `${projectId}.${sourceId}`;
	const diagnostics = { errors: body.errors ?? [], warnings: body.warnings ?? [] };

	// Step 2: where the run is, as the status reads it
	const ended = body.completed === true || body.state === TASK_STATE.COMPLETED || body.state === TASK_STATE.CANCELLED;
	const live = !ended && body.state !== undefined && LIVE_STATES.has(body.state);
	const wasRunning = activeTasks.get(key)?.running === true;

	// Step 3: a status that reads over ends the entry, and one that reads live
	// starts a stopped one, by the lifecycle fold's own rules
	const lifecycle = ended ? 'end' : live && !wasRunning ? 'begin' : null;
	const folded = lifecycle ? foldTaskEvent({ action: lifecycle, projectId, source: sourceId, ...(body.name ? { name: body.name } : {}), ...(address ? { address } : {}) }, activeTasks, unknownTasks, isKnownTask) : null;
	const nextActive = new Map(folded?.activeTasks ?? activeTasks);
	const nextUnknown = folded?.unknownTasks ?? unknownTasks;

	// Step 4: the entry carries the status's diagnostics (a local pipeline's
	// chips describe its last run); an ended unknown task has left the view
	// with its row, so it gets no entry back
	const existing = nextActive.get(key);
	if (existing) nextActive.set(key, { ...existing, ...diagnostics });
	else if (!ended || isKnownTask(projectId, sourceId, address)) nextActive.set(key, { running: false, ...diagnostics });
	return { activeTasks: nextActive, unknownTasks: nextUnknown };
}

// =============================================================================
// DEPLOY RUN-STATE FOLD
// =============================================================================

/**
 * Fold one `apaevt_task` event into a TEAM deployment's running-source map.
 *
 * The event-driven replacement for the deploy surfaces' rrext_get_tasks
 * polling: the server's catch-up `running` snapshot seeds the map on
 * subscribe, and `begin`/`restart`/`end` flip individual sources the moment
 * they happen. Shared by both hosts (rocket-ui DeploymentProvider and the
 * VS Code deployment drawer) so the classification exists exactly once.
 *
 * Pure function: returns a fresh map, never mutates the input. Returns
 * null when the event does not affect THIS team deployment's view (wrong
 * team, wrong project, or a dev run).
 *
 * @param event - The apaevt_task body (see {@link TaskLifecycleEvent}).
 * @param running - Current running-source map (keyed by source id).
 * @param teamId - The deployment's owning team.
 * @param projectId - The deployed project.
 * @returns The next running-source map, or null when nothing changed.
 */
export function foldDeployRunState(
	event: TaskLifecycleEvent,
	running: Record<string, boolean>,
	teamId: string,
	projectId: string,
): Record<string, boolean> | null {
	const { action } = event;

	// Bulk snapshot: rebuild from the rows that belong to THIS deployment —
	// each row carries its own runKind/teamId stamps.
	if (action === 'running') {
		const next: Record<string, boolean> = {};
		for (const row of event.tasks ?? []) {
			if (row.runKind === 'deploy' && row.teamId === teamId && row.projectId === projectId && row.source) {
				next[row.source] = true;
			}
		}
		return next;
	}

	// Lifecycle flips: only THIS deployment's runs apply. The stamped body
	// carries the OWNER team for deploy runs.
	if (event.runKind !== 'deploy' || event.teamId !== teamId || event.projectId !== projectId || !event.source) {
		return null;
	}
	if (action === 'begin' || action === 'restart') {
		return { ...running, [event.source]: true };
	}
	if (action === 'end') {
		const next = { ...running };
		delete next[event.source];
		return next;
	}
	return null;
}

/**
 * Fold one `apaevt_task` event into a PROJECT's deploy-run map across every
 * team — feeds the where-live table's running badges (one project, N team
 * deployments). Same event source as {@link foldDeployRunState}, different
 * grouping: `teamId → sourceId → running`.
 *
 * Pure function: returns fresh maps, never mutates the input. Returns null
 * when the event does not affect this project's deploy runs.
 *
 * @param event - The apaevt_task body (see {@link TaskLifecycleEvent}).
 * @param runsByTeam - Current map (teamId → running-source map).
 * @param projectId - The project whose deployments are displayed.
 * @returns The next map, or null when nothing changed.
 */
export function foldProjectDeployRuns(
	event: TaskLifecycleEvent,
	runsByTeam: Record<string, Record<string, boolean>>,
	projectId: string,
): Record<string, Record<string, boolean>> | null {
	const { action } = event;

	// Bulk snapshot: rebuild the whole map from this project's deploy rows.
	if (action === 'running') {
		const next: Record<string, Record<string, boolean>> = {};
		for (const row of event.tasks ?? []) {
			if (row.runKind === 'deploy' && row.teamId && row.projectId === projectId && row.source) {
				(next[row.teamId] ??= {})[row.source] = true;
			}
		}
		return next;
	}

	// Lifecycle flips: only this project's deploy runs apply.
	if (event.runKind !== 'deploy' || !event.teamId || event.projectId !== projectId || !event.source) {
		return null;
	}
	if (action === 'begin' || action === 'restart') {
		return { ...runsByTeam, [event.teamId]: { ...runsByTeam[event.teamId], [event.source]: true } };
	}
	if (action === 'end') {
		const team = { ...runsByTeam[event.teamId] };
		delete team[event.source];
		return { ...runsByTeam, [event.teamId]: team };
	}
	return null;
}
