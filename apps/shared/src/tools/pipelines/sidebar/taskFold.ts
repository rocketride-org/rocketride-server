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
import type { ActiveTaskState, TaskRunIdentity, TaskRunRef, UnknownTask } from './types';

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
	/** The rung that serves the run: `me` (your own run, sent or published to you), `team`, `org` or `public`. */
	rung?: string;
	/** The registry version a published run serves (absent on a run of a pipeline you sent). */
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
	/** The run's control id: the handle a Stop or an Open of exactly this run takes. Absent on a server that predates it. */
	controlId?: string;
	/** Bulk `running` snapshot rows (each row carries its own stamps). */
	tasks?: Array<{ projectId: string; source: string; name?: string; address?: string; controlId?: string; rung?: string; version?: number; pinned?: boolean; runKind?: string; teamId?: string }>;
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

/**
 * The key a run's state lives under: one address, one key.
 *
 * A run of a LOCAL pipeline (the host's {@link KnownTaskTest}, which goes by
 * the full address when the run carries one) lives under its row's key,
 * `projectId.sourceId`: that is the key the Explorer reads a row's status
 * by, and for the signed-in org it names exactly one address. Every other
 * run lives under its own full address, so `store.myPipe.dropper_1` never
 * shares a key with the local `acme.myPipe.dropper_1`, nor with a third
 * developer's run of the same project and source: its begin does not start
 * the local row, and its end does not end it. A run with no address (a
 * server that predates it) keeps its project and source identity. Two
 * controls at ONE address (your run of a pipeline and your own app's run of
 * it, which the server keeps as a control of its own) share the key: the
 * entry holds both runs, by control id, and ends with the last of them (see
 * TaskRunIdentity).
 *
 * @param projectId - The run's project id.
 * @param sourceId - The run's source component id.
 * @param address - The run's full address, when the server sent it.
 * @param known - Whether the run is a local pipeline's (the host's test).
 * @returns The key of the run's entry in the active-task map.
 */
export function taskKeyOf(projectId: string | undefined, sourceId: string | undefined, address: string | undefined, known: boolean): string {
	return known || !address ? `${projectId}.${sourceId}` : address;
}

/** The key of an unknown row's run: its address, else its project and source (see {@link taskKeyOf}). */
function unknownKeyOf(row: { projectId: string; sourceId: string; address?: string }): string {
	return taskKeyOf(row.projectId, row.sourceId, row.address, false);
}

/**
 * The run an event or a row names (see TaskRunIdentity).
 *
 * @param projectId - The run's project id.
 * @param sourceId - The run's source component id.
 * @param address - The run's full address, when the server sent it.
 * @param controlId - The run's control id, when the server sent one.
 * @param name - The task's display name, when the server sent one.
 * @returns The run, or null when the server names it by neither control id nor address (a server that predates both): such a run is only its project and source.
 */
function runOf(projectId: string | undefined, sourceId: string | undefined, address: string | undefined, controlId: string | undefined, name: string | undefined): TaskRunIdentity | null {
	if (!projectId || !sourceId || (!address && !controlId)) return null;
	return { projectId, sourceId, ...(address ? { address } : {}), ...(controlId ? { controlId } : {}), ...(name ? { name } : {}) };
}

/**
 * Whether a kept run is the run an event names.
 *
 * By control id when both carry one: two controls at one address (your run
 * of a pipeline and your own app's run of it) are two runs. A run
 * kept without a control id (a dashboard row has none) is the named run
 * when the address agrees.
 *
 * @param kept - A run an entry holds.
 * @param run - The run an event or a row names.
 * @returns True when they are the same run.
 */
function isRun(kept: TaskRunIdentity, run: TaskRunIdentity): boolean {
	if (kept.controlId && run.controlId) return kept.controlId === run.controlId;
	return !!run.address && kept.address === run.address;
}

/** The runs of an entry that are live now: none once it ended. */
function liveRuns(entry: ActiveTaskState | undefined): TaskRunIdentity[] {
	return entry?.running ? (entry.runs ?? []) : [];
}

/** `{ runs }` to spread into an entry, or nothing when it holds no named run. */
function runsPart(runs: TaskRunIdentity[]): { runs?: TaskRunIdentity[] } {
	return runs.length > 0 ? { runs } : {};
}

/**
 * The unknown rows, each naming a LIVE run of its entry by control id.
 *
 * A row's Stop and Open act on the control id it carries (see
 * {@link controlIdOfRun}), so when the run it named ends while another run
 * of the same address goes on, the row takes that one's. A row whose entry
 * holds no named run keeps what it had.
 *
 * @param rows - The unknown rows.
 * @param active - The active-task map the rows belong to.
 * @returns The rows, the same array when none changed.
 */
function rowsNamingLiveRuns(rows: UnknownTask[], active: Map<string, ActiveTaskState>): UnknownTask[] {
	let changed = false;
	const next = rows.map((row) => {
		const runs = liveRuns(active.get(unknownKeyOf(row)));
		if (runs.length === 0) return row;
		if (row.controlId && runs.some((run) => run.controlId === row.controlId)) return row;
		const controlId = runs.find((run) => run.controlId)?.controlId;
		if (controlId === row.controlId) return row;
		changed = true;
		const renamed: UnknownTask = { ...row };
		if (controlId) renamed.controlId = controlId;
		else delete renamed.controlId;
		return renamed;
	});
	return changed ? next : rows;
}

/**
 * The unknown-list row of one run: named by the task, labelled by its address (the project id's head without one).
 *
 * @param projectId - The run's project id.
 * @param sourceId - The run's source component id.
 * @param name - The task's display name, when the server sent one.
 * @param address - The run's full address, when the server sent it.
 * @param controlId - The run's control id, when the server sent one.
 * @returns The row.
 */
function unknownRowOf(projectId: string, sourceId: string, name: string | undefined, address: string | undefined, controlId: string | undefined): UnknownTask {
	return { projectId, sourceId, displayName: name || sourceId, projectLabel: address || projectId.substring(0, 8), ...(address ? { address } : {}), ...(controlId ? { controlId } : {}) };
}

/**
 * Put every run where the workspace's files say it belongs NOW.
 *
 * Whether a run is a local pipeline's can change while it runs: the
 * workspace scan finds its file after the run began, or the file is moved
 * or deleted under a running pipeline. The folds key each event by what is
 * true when it arrives (see {@link taskKeyOf}), so the state has to follow:
 *
 * - a listed run whose file was discovered leaves the unknown list, and its
 *   entry moves from its address to its row's key;
 * - a local run whose file is gone (deleted, moved, a branch switched, no
 *   longer parsable) moves from its row's key to its own address and is
 *   listed as unknown, so its `end`, keyed by the address now, finds it and
 *   ends it;
 * - a file that comes back takes its runs back the same way.
 *
 * Only LIVE runs move, and only runs the server names (see
 * TaskRunIdentity): an ended entry keeps its last-run chips under its row's
 * key (they show again if the file returns), and a run the server names by
 * neither control id nor address has one key either way.
 *
 * Pure function: returns fresh collections, never mutates the inputs.
 *
 * @param activeTasks - Current active-task map.
 * @param unknownTasks - Current unknown-task list.
 * @param isKnownTask - Host predicate over the entries as they are now.
 * @returns The next state, or null when every run is already where it belongs.
 */
export function reconcileTasks(activeTasks: Map<string, ActiveTaskState>, unknownTasks: UnknownTask[], isKnownTask: KnownTaskTest): TaskFoldResult | null {
	let changed = false;

	// Step 1: the listed runs whose file was discovered leave the list
	let nextUnknown = unknownTasks.filter((ut) => !isKnownTask(ut.projectId, ut.sourceId, ut.address));
	if (nextUnknown.length !== unknownTasks.length) changed = true;

	// Step 2: every live named run lives under ITS OWN key as it is now.
	//
	// Each run goes by its own address: the runs of one entry are usually
	// one address, but not always (an org with no developer id matches a
	// run to its file by project and source alone, so two addresses can
	// share a local entry, and part when the file goes).
	//
	// The destinations are built from the state as it WAS, into a map of
	// their own: rebuilding the map in place, a run moved in by one entry
	// would be thrown out when a later entry left the same key.
	const placed = new Map<string, ActiveTaskState>();
	for (const [key, state] of activeTasks) {
		for (const run of liveRuns(state)) {
			const known = isKnownTask(run.projectId, run.sourceId, run.address);
			const want = taskKeyOf(run.projectId, run.sourceId, run.address, known);
			if (want !== key) changed = true;
			const there = placed.get(want);
			if (!there) {
				placed.set(want, { ...state, runs: [run] });
			} else if (!liveRuns(there).some((kept) => isRun(kept, run))) {
				// The entry that was under this key already keeps its chips
				placed.set(want, { ...(key === want ? state : there), runs: [...liveRuns(there), run] });
			}
			// A live run with no local file is listed
			if (!known && !nextUnknown.some((ut) => unknownKeyOf(ut) === want)) {
				nextUnknown = [...nextUnknown, unknownRowOf(run.projectId, run.sourceId, run.name, run.address, run.controlId)];
				changed = true;
			}
		}
	}
	if (!changed) return null;

	// An entry with no live named run stays where it is, unless live runs
	// took its key
	const nextActive = new Map<string, ActiveTaskState>();
	for (const [key, state] of activeTasks) {
		if (liveRuns(state).length === 0 && !placed.has(key)) nextActive.set(key, state);
	}
	for (const [key, state] of placed) nextActive.set(key, state);
	return { activeTasks: nextActive, unknownTasks: rowsNamingLiveRuns(nextUnknown, nextActive) };
}

/** The subset of a dashboard task row the seed consumes. */
export interface DashboardTaskRow {
	/** Display name of the task. */
	name: string;
	/** Project identity of the run. */
	projectId: string;
	/** Source component id of the run. */
	source: string;
	/** The run's full address (see {@link TaskLifecycleEvent.address}); absent on a server that predates it. */
	address?: string;
	/** The run's control id (see {@link TaskLifecycleEvent.controlId}); the dashboard does not send one today. */
	controlId?: string;
	/** True once the run is over: it is not seeded. */
	completed: boolean;
	/** Run classification stamp: deploy runs never enter the dev lists. */
	runKind?: string;
}

/**
 * Seed the sidebar task state from a dashboard snapshot.
 *
 * The state is rebuilt from the rows still running, each under its own key
 * (see {@link taskKeyOf}) and by the same classification as every event
 * path: deploy runs stay out, and a run that is no local pipeline's (by its
 * full address when the row carries one) is listed as unknown. An entry
 * already running under a row's key keeps its diagnostics and the runs it
 * holds, and a run already listed keeps its row: the snapshot confirms the
 * run, it does not reset what is known of it (the task channel's own
 * snapshot may have arrived first, and its rows carry the control ids the
 * dashboard's do not).
 *
 * Pure function: returns fresh collections, never mutates the inputs.
 *
 * @param rows - The dashboard's task rows.
 * @param activeTasks - Current active-task map (keyed by {@link taskKeyOf}).
 * @param unknownTasks - Current unknown-task list.
 * @param isKnownTask - Host predicate: is the run a local pipeline file's.
 * @returns The seeded state.
 */
export function seedTaskState(rows: ReadonlyArray<DashboardTaskRow>, activeTasks: Map<string, ActiveTaskState>, unknownTasks: UnknownTask[], isKnownTask: KnownTaskTest): TaskFoldResult {
	// Step 1: the running dev rows, grouped by entry (two controls at one address are one entry)
	const groups = new Map<string, { known: boolean; first: DashboardTaskRow; runs: TaskRunIdentity[] }>();
	for (const row of rows) {
		if (row.completed || row.runKind === 'deploy') continue;
		const known = isKnownTask(row.projectId, row.source, row.address);
		const key = taskKeyOf(row.projectId, row.source, row.address, known);
		const group = groups.get(key) ?? { known, first: row, runs: [] };
		const run = runOf(row.projectId, row.source, row.address, row.controlId, row.name);
		if (run && !group.runs.some((kept) => isRun(kept, run))) group.runs.push(run);
		groups.set(key, group);
	}

	// Step 2: one entry per group, and one row per group with no local file
	const nextActive = new Map<string, ActiveTaskState>();
	const nextUnknown: UnknownTask[] = [];
	for (const [key, { known, first, runs }] of groups) {
		const prev = activeTasks.get(key);
		const held = liveRuns(prev);
		nextActive.set(key, { running: true, errors: prev?.errors ?? [], warnings: prev?.warnings ?? [], ...runsPart(held.length > 0 ? held : runs) });
		if (!known) nextUnknown.push(unknownTasks.find((ut) => unknownKeyOf(ut) === key) ?? unknownRowOf(first.projectId, first.source, first.name, first.address, first.controlId));
	}
	return { activeTasks: nextActive, unknownTasks: rowsNamingLiveRuns(nextUnknown, nextActive) };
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
	/** The run's control id (see {@link TaskLifecycleEvent.controlId}). */
	controlId?: string;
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
	/** Next active-task map (keyed by {@link taskKeyOf}; an entry holds every live run of its key). */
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
 * @param activeTasks - Current active-task map (keyed by {@link taskKeyOf}).
 * @param unknownTasks - Current unknown-task list.
 * @param isKnownTask - Host predicate: is the run a local pipeline file's (by its full address when it carries one).
 * @returns The next state, or null when the event does not affect the dev view.
 */
export function foldTaskEvent(
	event: TaskLifecycleEvent,
	activeTasks: Map<string, ActiveTaskState>,
	unknownTasks: UnknownTask[],
	isKnownTask: KnownTaskTest,
): TaskFoldResult | null {
	const { action, projectId, source: sourceId, address, controlId } = event;

	// Deploy runs are not dev tasks — see the module docstring.
	if (event.runKind === 'deploy') return null;

	// The run's own key (see taskKeyOf): a local pipeline's run under its
	// row's key, any other under its full address. The bulk snapshot carries
	// no identity of its own; each of its rows is keyed below.
	const known = !!projectId && !!sourceId && isKnownTask(projectId, sourceId, address);
	const key = taskKeyOf(projectId, sourceId, address, known);
	// The run itself, when the server names it: an entry holds every live
	// run of its key, so the end of one leaves the others running
	const run = runOf(projectId, sourceId, address, controlId, event.name);

	// Fresh collections to fold into, so the inputs are never mutated
	const nextActive = new Map(activeTasks);
	let nextUnknown = unknownTasks;

	switch (action) {
		case 'begin':
		case 'restart': {
			// A begin/restart is a NEW run: stale diagnostics from the previous
			// run reset here, so a lingering warning chip always describes the
			// run the user is looking at (indicator-semantics decision: dots =
			// liveness, chips = the LAST run's diagnostics). The entry's other
			// live runs stay on it.
			const others = run ? liveRuns(nextActive.get(key)).filter((kept) => !isRun(kept, run)) : [];
			nextActive.set(key, { running: true, errors: [], warnings: [], ...runsPart(run ? [...others, run] : []) });
			if (projectId && sourceId && !known) {
				if (!unknownTasks.some((ut) => unknownKeyOf(ut) === key)) {
					nextUnknown = [...unknownTasks, unknownRowOf(projectId, sourceId, event.name, address, controlId)];
				}
			}
			break;
		}

		case 'running': {
			// Bulk snapshot: rebuild the RUNNING set from the server state.
			// Each ROW carries its own runKind — the snapshot event itself has
			// none, so the per-row filter is what keeps deploy runs out.
			// Each row is one run, under its own key (the host's test once per row).
			const rows = (event.tasks ?? [])
				.filter((t) => t.runKind !== 'deploy')
				.map((t) => {
					const rowKnown = isKnownTask(t.projectId, t.source, t.address);
					return { t, rowKnown, rowKey: taskKeyOf(t.projectId, t.source, t.address, rowKnown) };
				});
			// The runs of each entry, as the server lists them (two controls at
			// one address are two rows of one entry)
			const runsByKey = new Map<string, TaskRunIdentity[]>();
			for (const { t, rowKey } of rows) {
				const runs = runsByKey.get(rowKey) ?? [];
				const rowRun = runOf(t.projectId, t.source, t.address, t.controlId, t.name);
				if (rowRun && !runs.some((kept) => isRun(kept, rowRun))) runs.push(rowRun);
				runsByKey.set(rowKey, runs);
			}
			nextActive.clear();
			for (const [rowKey, runs] of runsByKey) {
				// A task that was already RUNNING keeps its indicators — the
				// snapshot confirms liveness, it does not reset them. A retained
				// COMPLETED entry the snapshot reports running again is a NEW
				// run: its diagnostics reset, same rule as begin/restart.
				const prev = activeTasks.get(rowKey);
				const carry = prev?.running ? prev : undefined;
				nextActive.set(rowKey, { running: true, errors: carry?.errors ?? [], warnings: carry?.warnings ?? [], ...runsPart(runs) });
			}
			// Completed entries absent from the snapshot keep their last-run
			// chips — the snapshot enumerates what is RUNNING; it says nothing
			// about history (the next begin/restart still resets them).
			for (const [k, v] of activeTasks) {
				if (!v.running && !nextActive.has(k)) nextActive.set(k, v);
			}
			// The unknown rows are the running entries with no local file, one
			// row each, keeping the row it already had
			const listed = new Set<string>();
			nextUnknown = [];
			for (const { t, rowKnown, rowKey } of rows) {
				if (rowKnown || listed.has(rowKey)) continue;
				listed.add(rowKey);
				nextUnknown.push(unknownTasks.find((ut) => unknownKeyOf(ut) === rowKey) ?? unknownRowOf(t.projectId, t.source, t.name, t.address, t.controlId));
			}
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
			// The end is its own run's: another developer's run of the same
			// project and source has another key, and keeps its entry and its
			// row. And another run of the SAME entry (your run of a pipeline
			// and your own app's run of it are two controls at one address)
			// keeps the entry running: only its last run's end ends it.
			const existing = nextActive.get(key);
			const remaining = run ? liveRuns(existing).filter((kept) => !isRun(kept, run)) : [];
			if (existing && remaining.length > 0) {
				nextActive.set(key, { ...existing, runs: remaining });
				break;
			}
			if (existing && known) {
				nextActive.set(key, { running: false, errors: existing.errors, warnings: existing.warnings });
			} else {
				nextActive.delete(key);
			}
			nextUnknown = unknownTasks.filter((ut) => unknownKeyOf(ut) !== key);
			break;
		}

		default:
			return null;
	}

	return { activeTasks: nextActive, unknownTasks: rowsNamingLiveRuns(nextUnknown, nextActive) };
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
 * @param activeTasks - Current active-task map (keyed by {@link taskKeyOf}).
 * @param unknownTasks - Current unknown-task list.
 * @param isKnownTask - Host predicate: is the run a local pipeline file's (by its full address when it carries one).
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
	// The run's own key, as the lifecycle fold keys it (see taskKeyOf)
	const known = isKnownTask(projectId, sourceId, address);
	const key = taskKeyOf(projectId, sourceId, address, known);
	const diagnostics = { errors: body.errors ?? [], warnings: body.warnings ?? [] };

	// Step 2: where the run is, as the status reads it
	const ended = body.completed === true || body.state === TASK_STATE.COMPLETED || body.state === TASK_STATE.CANCELLED;
	const live = !ended && body.state !== undefined && LIVE_STATES.has(body.state);
	const wasRunning = activeTasks.get(key)?.running === true;

	// Step 3: a status that reads over ends the entry, and one that reads live
	// starts a stopped one, by the lifecycle fold's own rules
	const lifecycle = ended ? 'end' : live && !wasRunning ? 'begin' : null;
	const folded = lifecycle
		? foldTaskEvent({ action: lifecycle, projectId, source: sourceId, ...(body.name ? { name: body.name } : {}), ...(address ? { address } : {}), ...(body.controlId ? { controlId: body.controlId } : {}) }, activeTasks, unknownTasks, isKnownTask)
		: null;
	const nextActive = new Map(folded?.activeTasks ?? activeTasks);
	const nextUnknown = folded?.unknownTasks ?? unknownTasks;

	// Step 4: the entry carries the status's diagnostics (a local pipeline's
	// chips describe its last run); an ended unknown task has left the view
	// with its row, so it gets no entry back
	const existing = nextActive.get(key);
	if (existing) nextActive.set(key, { ...existing, ...diagnostics });
	else if (!ended || known) nextActive.set(key, { running: false, ...diagnostics });
	return { activeTasks: nextActive, unknownTasks: nextUnknown };
}

// =============================================================================
// ACTING ON ONE RUN
// =============================================================================

/**
 * Whether an action on a row can name the row's run.
 *
 * A row that names an address without a control id cannot: the only other
 * handle is project and source, which select the CALLER's run of that
 * project and source, another run. Such a row offers no Stop.
 *
 * @param run - What the row knows of its run.
 * @returns True when the run can be named: by its control id, or (a row with no address) by its project and source.
 */
export function runCanBeNamed(run: TaskRunRef): boolean {
	return !!run.controlId || !run.address;
}

/**
 * A live run of a LOCAL pipeline's source, named for an action on its row.
 *
 * The row is one entry, and the entry may hold more than one live control
 * (your run of a pipeline and your own app's run of it). A Stop on the
 * row ends one of the controls the entry really holds; the next press ends
 * the next.
 *
 * @param activeTasks - Current active-task map.
 * @param projectId - The row's project id.
 * @param sourceId - The row's source component id.
 * @returns The first live run that carries a control id, or undefined (the host then looks the caller's control up by project and source, as before).
 */
export function liveRunOf(activeTasks: Map<string, ActiveTaskState>, projectId: string, sourceId: string): TaskRunRef | undefined {
	const run = liveRuns(activeTasks.get(taskKeyOf(projectId, sourceId, undefined, true))).find((kept) => kept.controlId);
	return run?.controlId ? { controlId: run.controlId, ...(run.address ? { address: run.address } : {}) } : undefined;
}

/**
 * The control id an action on a run uses (Stop, Open): ONE rule for every host.
 *
 * The run's own control id when the row has one. A row with no address (a
 * local pipeline's source, a run from a server that predates addresses) is
 * the caller's run of that project and source, looked up as before. A row
 * that names an address without a control id resolves to nothing: looking
 * it up by project and source would return the caller's own run, and the
 * action would land on the wrong one.
 *
 * @param lookup - The host's lookup of the caller's control by project and source (`client.getTaskToken`).
 * @param projectId - The run's project id.
 * @param sourceId - The run's source component id.
 * @param run - What the row knows of its run, when it knows more than project and source.
 * @returns The control id, or undefined when the run cannot be named or is not running.
 */
export async function controlIdOfRun(lookup: (projectId: string, sourceId: string) => Promise<string | undefined>, projectId: string, sourceId: string, run?: TaskRunRef): Promise<string | undefined> {
	if (run?.controlId) return run.controlId;
	if (run?.address) return undefined;
	return lookup(projectId, sourceId);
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
