// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TASK ROWS — what the Tasks page draws of each task and each agent
// =============================================================================
//
// Pure functions over the engine map view: the page's filter, one grid row
// per task (the time-based fields need `now`, in Unix seconds), and one
// summary per agent. Nothing here touches React or the clock.
// =============================================================================

import { TASK_CELL_LABEL, TASK_CELL_STATES, callerLabel, inFlightOf, orgLabel, taskSearchText } from '../../engineMap/model';
import type { EngineMapEngine, IEngineMapView, ITaskView, TaskCellState } from '../../engineMap/model';
import { engineMeters } from '../../engineMap/visuals';

// =============================================================================
// FILTER
// =============================================================================

/** The Tasks page's filter: the text box, the state selector and the attention flag. */
export interface ITaskFilter {
	/** Text matched against agent, caller, org and rung ('' matches every task). */
	query: string;
	/** Only tasks in this state ('' for any state). */
	state: TaskCellState | '';
	/** Only tasks that need attention. */
	attentionOnly: boolean;
}

/**
 * Whether a task passes the page's filter.
 *
 * @param task - The task.
 * @param filter - The filter.
 * @returns True when it is shown.
 */
export function taskMatches(task: ITaskView, filter: ITaskFilter): boolean {
	if (filter.state && task.cell !== filter.state) return false;
	if (filter.attentionOnly && task.attention == null) return false;
	const needle = filter.query.trim().toLowerCase();
	return !needle || taskSearchText(task.control).includes(needle);
}

// =============================================================================
// TASK ROWS
// =============================================================================

/** One engine a task is on, as its Engine cell lists it. */
export interface ITaskEngineRef {
	/** The engine's id in the map. */
	id: string;
	/** The engine row, or null when the map does not (yet) carry it. */
	engine: EngineMapEngine | null;
	/** True for an engine the task moved off and is still finishing requests on. */
	draining: boolean;
}

/**
 * What the CPU and Memory cells show: the engine's own figures (a private or
 * listener engine whose row carries them), a link to a shared engine (its
 * figures are every holder's, never one task's), or nothing.
 */
export type TaskMeterMode = 'own' | 'shared' | 'none';

/** One grid row: one task, flattened to the fields the grid sorts, filters and searches. */
export interface ITaskRow extends Record<string, unknown> {
	/** The task's control id (the row key and the pick id). */
	id: string;
	/** First line of the Task cell: the task's name, or its caller inside an agent. */
	name: string;
	/** Second line of the Task cell: the address, or the control id inside an agent. */
	detail: string;
	/** Entry source component id ('-' when the server sent none). */
	source: string;
	/** Who the task runs for. */
	caller: string;
	/** The org the task belongs to. */
	org: string;
	/** The rung that answered, as `@me`. */
	rung: string;
	/** The Engine cell as text (sorting and search): kind and short id of each engine. */
	engine: string;
	/** Seconds since its engine started; null when it has not started. */
	elapsed: number | null;
	/** CPU percent of its own engine; null unless {@link meterMode} is 'own'. */
	cpu: number | null;
	/** Memory in MB of its own engine; null unless {@link meterMode} is 'own'. */
	mem: number | null;
	/** Requests it completed. */
	completions: number;
	/** Seconds since its last activity; null when the server sent none. */
	idle: number | null;
	/** Idle time-to-live in seconds (0 = no limit). */
	ttl: number;
	/** Its one-word state in words (the Status cell and its filter). */
	status: string;
	/** Its one-word state. */
	cell: TaskCellState;
	/** The engines its Engine cell links to: the one it points to, then the ones it drains on. */
	engines: ITaskEngineRef[];
	/** What its CPU and Memory cells show. */
	meterMode: TaskMeterMode;
	/** The engine its CPU and Memory cells stand for (its own or the shared one); null with none. */
	meterEngineId: string | null;
}

/**
 * The engines a task's Engine cell lists: the one it points to, then every
 * one it is draining on, each once.
 *
 * @param task - The task.
 * @param view - The engine map view.
 * @returns The engines, in that order; empty when it is on none.
 */
export function taskEngines(task: ITaskView, view: IEngineMapView): ITaskEngineRef[] {
	const refs: ITaskEngineRef[] = [];
	const seen = new Set<string>();
	const add = (id: string, draining: boolean): void => {
		if (seen.has(id)) return;
		seen.add(id);
		refs.push({ id, engine: view.engineById[id]?.engine ?? null, draining });
	};
	if (task.control.engineId) add(task.control.engineId, false);
	for (const drain of task.control.draining) add(drain.engineId, true);
	return refs;
}

/** The short label of an engine kind, as EngineLink draws it. */
export function engineKindLabel(kind: EngineMapEngine['kind']): string {
	return kind === 'self-driven' ? 'listener' : kind;
}

/**
 * Flatten one task into its grid row.
 *
 * @param task - The task.
 * @param view - The engine map view (engines by id).
 * @param now - Unix time, seconds.
 * @param inAgent - True for a row inside an agent: the caller and control id lead the Task cell.
 * @returns The row.
 */
export function toTaskRow(task: ITaskView, view: IEngineMapView, now: number, inAgent: boolean): ITaskRow {
	const control = task.control;
	const engines = taskEngines(task, view);

	// Step 1: CPU and Memory stand for the engine the task points to, and show figures only for one of its own
	const own = control.engineId ? (view.engineById[control.engineId]?.engine ?? null) : null;
	let meterMode: TaskMeterMode = 'none';
	if (own?.kind === 'shared') meterMode = 'shared';
	else if (own && engineMeters(own)) meterMode = 'own';

	// Step 2: time since start and since the last activity (0 means the server has none)
	const elapsed = control.startTime > 0 ? Math.max(0, now - control.startTime) : null;
	const idle = control.lastActivity > 0 ? Math.max(0, now - control.lastActivity) : null;

	return {
		id: control.controlId,
		name: inAgent ? callerLabel(control) : control.name,
		detail: inAgent ? control.controlId : control.address,
		source: control.source ?? '-',
		caller: callerLabel(control),
		org: orgLabel(control),
		rung: `@${control.rung}`,
		engine: engines.map((ref) => (ref.engine ? `${engineKindLabel(ref.engine.kind)} ${ref.id.slice(0, 8)}` : ref.id.slice(0, 8))).join(' '),
		elapsed,
		cpu: meterMode === 'own' ? (own?.cpuPercent ?? null) : null,
		mem: meterMode === 'own' ? (own?.memoryMb ?? null) : null,
		completions: control.stats.completed,
		idle,
		ttl: control.ttl,
		status: TASK_CELL_LABEL[task.cell],
		cell: task.cell,
		engines,
		meterMode,
		meterEngineId: own ? own.id : null,
	};
}

/**
 * Rank of a state, most pressing first (the Status column sorts by it).
 *
 * @param state - The state.
 * @returns Its index in {@link TASK_CELL_STATES}.
 */
export function stateRank(state: TaskCellState): number {
	return TASK_CELL_STATES.indexOf(state);
}

// =============================================================================
// AGENTS
// =============================================================================

/** One agent row of the "By agent" view: the matching tasks of one pipeline address. */
export interface IAgentRow {
	/** `developerId.pipelineId.source` (the row key). */
	address: string;
	/** The pipeline's display name. */
	name: string;
	/** Entry source component id ('-' when the server sent none). */
	source: string;
	/** Its matching tasks, most pressing first. */
	tasks: ITaskView[];
	/** Pipes those tasks hold open. */
	pipes: number;
	/** How many of them need attention. */
	attention: number;
	/** The engines they are on (pointed to or draining on) that the map carries. */
	engines: EngineMapEngine[];
	/** Requests they completed. */
	completions: number;
	/** The rungs that answered, as `@me, @org`. */
	rungs: string;
}

/**
 * Group the matching tasks by agent (pipeline address).
 *
 * The tasks keep the view's order (most pressing first), so an agent's first
 * rows are the ones worth a look. Agents come most tasks first.
 *
 * @param tasks - The matching tasks, in the view's order.
 * @param view - The engine map view (engines by id).
 * @returns One row per agent with at least one matching task.
 */
export function agentRows(tasks: readonly ITaskView[], view: IEngineMapView): IAgentRow[] {
	// Step 1: the tasks of each address, in order
	const byAddress = new Map<string, ITaskView[]>();
	for (const task of tasks) {
		const list = byAddress.get(task.control.address);
		if (list) list.push(task);
		else byAddress.set(task.control.address, [task]);
	}

	// Step 2: one summary per address
	const rows: IAgentRow[] = [];
	for (const [address, list] of byAddress) {
		const engineIds = new Set<string>();
		const rungs = new Set<string>();
		let pipes = 0;
		let attention = 0;
		let completions = 0;
		for (const task of list) {
			pipes += inFlightOf(task.control);
			if (task.attention != null) attention += 1;
			completions += task.control.stats.completed;
			rungs.add(`@${task.control.rung}`);
			if (task.control.engineId) engineIds.add(task.control.engineId);
			for (const drain of task.control.draining) engineIds.add(drain.engineId);
		}
		const engines = [...engineIds].map((id) => view.engineById[id]?.engine).filter((engine): engine is EngineMapEngine => engine != null);
		rows.push({ address, name: list[0].control.name, source: list[0].control.source ?? '-', tasks: list, pipes, attention, engines, completions, rungs: [...rungs].join(', ') });
	}
	return rows.sort((a, b) => b.tasks.length - a.tasks.length || a.address.localeCompare(b.address));
}
