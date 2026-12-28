// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// ENGINE MAP MODEL — tasks, the engine each points to, pipes, IGlobal sets
// =============================================================================
//
// Pure functions over the engine map the server sends on the DASHBOARD stream
// (one 'engine_map' snapshot, then 'engine_map_update' rows). Nothing here
// touches React, the connection or the clock: a caller passes `now`.
//
// Three levels, in this order: TASK (the server's TaskControl), ENGINE (the
// TaskEngine process a task points to), PIPE (a request a task has open on an
// engine). An IGlobal set is the context a task's pipes run on inside an
// engine; it is shown inside the task and the engine, never as a level.
//
// The rules for "failing", "needs attention" and the server's verdict live
// here, once, so every page and every host (Monitor, Admin) agrees.
// =============================================================================

import type { DashboardEngineMapEvent, EngineMapControl, EngineMapEngine, EngineMapGlobalSet, EngineMapOpenPipe } from 'rocketride';

export type { DashboardEngineMapEvent, EngineMapControl, EngineMapEngine, EngineMapGlobalSet, EngineMapOpenPipe };

// =============================================================================
// STATE — what a client keeps, and how an event changes it
// =============================================================================

/** The engine map as a client holds it: every row by its id. */
export interface EngineMapState {
	/** False until the first snapshot arrived. */
	ready: boolean;
	/** The sequence number of the last event applied. */
	seq: number;
	/** Tasks by `controlId`. */
	controls: Record<string, EngineMapControl>;
	/** Engines by `id`. */
	engines: Record<string, EngineMapEngine>;
	/** IGlobal sets by `id`. */
	globalSets: Record<string, EngineMapGlobalSet>;
}

/** The map before any snapshot. */
export const EMPTY_ENGINE_MAP: EngineMapState = { ready: false, seq: 0, controls: {}, engines: {}, globalSets: {} };

/**
 * Whether an `apaevt_dashboard` body is an engine map event (and not one of
 * the activity events the Activity page lists).
 *
 * @param body - The event body.
 * @returns True for a snapshot or an update.
 */
export function isEngineMapEvent(body: unknown): body is DashboardEngineMapEvent {
	const action = (body as { action?: unknown } | null)?.action;
	return action === 'engine_map' || action === 'engine_map_update';
}

/** The result of applying one event. */
export interface IEngineMapApplied {
	/** The map after the event. */
	state: EngineMapState;
	/** True when an update was lost before this one: the caller asks for a new snapshot. */
	gap: boolean;
}

/**
 * Apply one engine map event.
 *
 * A snapshot replaces everything. An update replaces the rows it carries, by
 * id, and removes the rows it names. An update that is not the next in
 * sequence, or that arrives before any snapshot, is not applied and reports a
 * gap.
 *
 * @param state - The map so far.
 * @param event - The event body.
 * @returns The new map, and whether an update was lost.
 */
export function applyEngineMapEvent(state: EngineMapState, event: DashboardEngineMapEvent): IEngineMapApplied {
	// Step 1: a snapshot is the whole picture
	if (event.action === 'engine_map') {
		const next: EngineMapState = { ready: true, seq: event.seq, controls: {}, engines: {}, globalSets: {} };
		for (const row of event.controls) next.controls[row.controlId] = row;
		for (const row of event.engines) next.engines[row.id] = row;
		for (const row of event.globalSets) next.globalSets[row.id] = row;
		return { state: next, gap: false };
	}

	// Step 2: an update follows the event before it, or something was lost
	if (!state.ready || event.seq !== state.seq + 1) {
		return { state, gap: true };
	}

	// Step 3: whole rows replace by id; removed rows go
	const next: EngineMapState = {
		ready: true,
		seq: event.seq,
		controls: { ...state.controls },
		engines: { ...state.engines },
		globalSets: { ...state.globalSets },
	};
	for (const row of event.controls) next.controls[row.controlId] = row;
	for (const row of event.engines) next.engines[row.id] = row;
	for (const row of event.globalSets) next.globalSets[row.id] = row;
	for (const id of event.removed.controls) delete next.controls[id];
	for (const id of event.removed.engines) delete next.engines[id];
	for (const id of event.removed.globalSets) delete next.globalSets[id];
	return { state: next, gap: false };
}

// =============================================================================
// RULES — one word for a task, what needs attention, the server's verdict
// =============================================================================

/** One word for a task: the most pressing thing true of it. What a cell, a pill and a filter show. */
export type TaskCellState = 'failing' | 'draining' | 'releasing' | 'awaiting' | 'starting' | 'inflight' | 'idle' | 'dormant';

/** Every cell state, most pressing first: the order cells are drawn in and filters list. */
export const TASK_CELL_STATES: TaskCellState[] = ['failing', 'draining', 'releasing', 'awaiting', 'starting', 'inflight', 'idle', 'dormant'];

/** The label of each cell state. */
export const TASK_CELL_LABEL: Record<TaskCellState, string> = {
	failing: 'Failing',
	draining: 'Draining',
	releasing: 'Releasing',
	awaiting: 'Awaiting request',
	starting: 'Starting',
	inflight: 'Pipes open',
	idle: 'Idle',
	dormant: 'Dormant',
};

/** What each cell state means, in a sentence. */
export const TASK_CELL_HELP: Record<TaskCellState, string> = {
	failing: 'Its requests are not working right now',
	draining: 'Restarted; finishing requests on its old engine',
	releasing: 'Configuration changed; letting go of an old IGlobal set',
	awaiting: 'Restarted; its next request starts the new engine',
	starting: 'Its engine is starting',
	inflight: 'On an engine, with requests in progress',
	idle: 'On an engine, no request in progress',
	dormant: 'Its engine stopped; the next request starts it again',
};

/** The title of each engine kind. */
export const ENGINE_KIND_TITLE: Record<EngineMapEngine['kind'], string> = {
	shared: 'Shared engine',
	private: 'Private engine',
	'self-driven': 'Listener engine',
};

/** A drain longer than this needs attention: requests should finish on the old engine well before (seconds). */
export const ATTENTION_DRAINING_SECONDS = 5 * 60;

/** A releasing set older than this needs attention: the engine's idle sweep should have ended it (seconds). */
export const ATTENTION_RELEASING_SECONDS = 15 * 60;

/** The share of active tasks failing at which the server reads as having a problem. */
export const PROBLEM_FAILING_SHARE = 0.1;

/** The fewest failing tasks that share is judged on. */
export const PROBLEM_FAILING_MINIMUM = 3;

/**
 * How many requests a task has in progress: its open pipes, or its requests
 * in flight when there are more of those.
 *
 * The two are not the same thing. A pipe is recorded while a caller holds
 * one open, between its writes too; a request made in one frame (`send`)
 * opens no pipe, and is in flight from the moment the server passes it to
 * the engine until the answer comes back. A task that is only ever sent
 * one-frame requests has no open pipe however busy it is, so the larger of
 * the two is what it has in progress. The server samples both once a second:
 * a request shorter than that may come and go between two events.
 *
 * @param control - The task.
 * @returns The count.
 */
export function inFlightOf(control: EngineMapControl): number {
	return Math.max(control.openPipes.length, control.requestsInFlight ?? 0);
}

/**
 * One word for a task.
 *
 * @param control - The task.
 * @param sets - The task's IGlobal sets.
 * @returns Its cell state.
 */
export function taskCellState(control: EngineMapControl, sets: readonly EngineMapGlobalSet[]): TaskCellState {
	if (control.failing) return 'failing';
	if (control.draining.length > 0) return 'draining';
	if (sets.some((set) => set.state === 'releasing')) return 'releasing';
	if (control.state === 'awaiting') return 'awaiting';
	if (control.state === 'starting') return 'starting';
	if (control.state === 'dormant' || control.state === 'stopped') return 'dormant';
	return inFlightOf(control) > 0 ? 'inflight' : 'idle';
}

/** Why a task needs attention. */
export type AttentionReason = 'failing' | 'draining' | 'releasing';

/**
 * Whether a task needs someone's attention, and why.
 *
 * Draining, releasing and awaiting a request are routine and pass by
 * themselves. A task needs attention when it is failing, when it has been
 * draining longer than {@link ATTENTION_DRAINING_SECONDS}, or when it has
 * been releasing an old IGlobal set longer than
 * {@link ATTENTION_RELEASING_SECONDS}. Awaiting a request never counts.
 *
 * @param control - The task.
 * @param sets - The task's IGlobal sets.
 * @param now - Unix time, seconds.
 * @returns The reason, or null.
 */
export function attentionReason(control: EngineMapControl, sets: readonly EngineMapGlobalSet[], now: number): AttentionReason | null {
	if (control.failing) return 'failing';
	if (control.draining.some((drain) => now - drain.since > ATTENTION_DRAINING_SECONDS)) return 'draining';
	if (sets.some((set) => set.releasingSince != null && now - set.releasingSince > ATTENTION_RELEASING_SECONDS)) return 'releasing';
	return null;
}

/** The label of each attention reason. */
export const ATTENTION_LABEL: Record<AttentionReason, string> = {
	failing: 'Failing',
	draining: 'Draining too long',
	releasing: 'Releasing too long',
};

/** What each attention reason means, in a sentence. */
export const ATTENTION_HELP: Record<AttentionReason, string> = {
	failing: 'its last requests all failed, or its engine crashed and has not come back',
	draining: 'still finishing requests on its old engine after 5 minutes',
	releasing: 'still holding an old IGlobal set after 15 minutes',
};

// =============================================================================
// VIEW — the map indexed for drawing
// =============================================================================

/** One task with everything a page draws of it. */
export interface ITaskView {
	/** The row. */
	control: EngineMapControl;
	/** Its IGlobal sets, on every engine. */
	sets: EngineMapGlobalSet[];
	/** Its one-word state. */
	cell: TaskCellState;
	/** Why it needs attention, or null. */
	attention: AttentionReason | null;
}

/** One pipe with the task that opened it. */
export interface IPipeView {
	/** The task. */
	task: ITaskView;
	/** The pipe. */
	pipe: EngineMapOpenPipe;
}

/** One engine with the tasks on it. */
export interface IEngineView {
	/** The row. */
	engine: EngineMapEngine;
	/** The tasks that point to it, drain on it or have a pipe open on it; most pressing first. */
	tasks: ITaskView[];
	/** The pipes open on it. */
	pipes: IPipeView[];
	/** The requests in progress on it: its tasks' open pipes and requests in flight ({@link pipesOnEngine}). */
	inFlight: number;
	/** How many of its tasks need attention. */
	attention: number;
}

/** One agent: the tasks that run one pipeline address. */
export interface IAgentView {
	/** `developerId.pipelineId.source`. */
	address: string;
	/** The pipeline's display name. */
	name: string;
	/** Its tasks. */
	tasks: ITaskView[];
}

/** The server's verdict. */
export interface IVerdict {
	/** 'problem', 'attention' or 'healthy'. */
	level: 'healthy' | 'attention' | 'problem';
	/** One sentence saying why. */
	reason: string;
}

/** The engine map, indexed for drawing. */
export interface IEngineMapView {
	/** False until the first snapshot arrived. */
	ready: boolean;
	/** Every task, most pressing first. */
	tasks: ITaskView[];
	/** Tasks by `controlId`. */
	taskById: Record<string, ITaskView>;
	/** Every engine, most tasks first. */
	engines: IEngineView[];
	/** Engines by id. */
	engineById: Record<string, IEngineView>;
	/** IGlobal sets by id. */
	setById: Record<string, EngineMapGlobalSet>;
	/** Tasks that are on no engine at all: dormant, or awaiting with nothing draining. */
	loose: ITaskView[];
	/** Agents, most tasks first. */
	agents: IAgentView[];
	/** The tasks that need attention. */
	attention: ITaskView[];
	/** Every open pipe. */
	pipes: IPipeView[];
	/** The requests in progress on the server: every task's ({@link inFlightOf}). */
	inFlight: number;
	/** Tasks with at least one request in progress. */
	busyTasks: number;
	/** Engines with at least one request in progress. */
	busyEngines: number;
	/** The server's verdict. */
	verdict: IVerdict;
}

/** The engines a task is on: the one it points to, the ones it drains on, the ones it has a pipe open on. */
function enginesOf(control: EngineMapControl): string[] {
	const ids = new Set<string>();
	if (control.engineId) ids.add(control.engineId);
	for (const drain of control.draining) ids.add(drain.engineId);
	for (const pipe of control.openPipes) ids.add(pipe.engineId);
	return [...ids];
}

/** `n thing` or `n things`. */
export function plural(count: number, word: string): string {
	return `${count} ${word}${count === 1 ? '' : 's'}`;
}

/**
 * The server's verdict, from the tasks and engines a viewer sees.
 *
 * - **Problem**: a task's engine crashed and has not come back, or at least
 *   {@link PROBLEM_FAILING_SHARE} of the active tasks are failing (and at
 *   least {@link PROBLEM_FAILING_MINIMUM}).
 * - **Attention**: any task needs attention ({@link attentionReason}).
 * - **Healthy**: neither.
 *
 * @param tasks - Every task.
 * @returns The verdict, with its reason.
 */
export function serverVerdict(tasks: readonly ITaskView[]): IVerdict {
	// Step 1: an engine that is down is a problem by itself
	const engineDown = tasks.filter((task) => task.control.failingReason === 'engine');
	if (engineDown.length > 0) {
		const count = engineDown.length;
		return { level: 'problem', reason: `The engine of ${plural(count, 'task')} crashed and has not come back.` };
	}

	// Step 2: many failing tasks are a problem; "active" leaves out the tasks no request reaches right now
	const failing = tasks.filter((task) => task.control.failing);
	const active = tasks.filter((task) => task.cell !== 'dormant' && task.cell !== 'awaiting');
	if (failing.length >= PROBLEM_FAILING_MINIMUM && failing.length >= active.length * PROBLEM_FAILING_SHARE) {
		return { level: 'problem', reason: `${failing.length} of ${plural(active.length, 'active task')} are failing.` };
	}

	// Step 3: anything that needs attention
	const attention = tasks.filter((task) => task.attention != null);
	if (attention.length > 0) {
		const count = attention.length;
		return { level: 'attention', reason: `${plural(count, 'task')} ${count === 1 ? 'needs' : 'need'} attention.` };
	}
	return { level: 'healthy', reason: 'No task is failing and nothing is stuck.' };
}

/**
 * Index the map for drawing.
 *
 * @param state - The map.
 * @param now - Unix time, seconds.
 * @returns The view.
 */
export function buildEngineMapView(state: EngineMapState, now: number): IEngineMapView {
	// Step 1: each task with its sets, its one-word state and its attention reason
	const setsByControl: Record<string, EngineMapGlobalSet[]> = {};
	for (const set of Object.values(state.globalSets)) {
		(setsByControl[set.controlId] ??= []).push(set);
	}
	const rank = (task: ITaskView): number => TASK_CELL_STATES.indexOf(task.cell);
	const tasks: ITaskView[] = Object.values(state.controls).map((control) => {
		const sets = setsByControl[control.controlId] ?? [];
		return { control, sets, cell: taskCellState(control, sets), attention: attentionReason(control, sets, now) };
	});
	tasks.sort((a, b) => rank(a) - rank(b) || a.control.name.localeCompare(b.control.name) || a.control.controlId.localeCompare(b.control.controlId));
	const taskById: Record<string, ITaskView> = {};
	for (const task of tasks) taskById[task.control.controlId] = task;

	// Step 2: each engine with the tasks on it and the pipes open on it
	const engineById: Record<string, IEngineView> = {};
	for (const engine of Object.values(state.engines)) {
		engineById[engine.id] = { engine, tasks: [], pipes: [], inFlight: 0, attention: 0 };
	}
	const loose: ITaskView[] = [];
	const pipes: IPipeView[] = [];
	for (const task of tasks) {
		const on = enginesOf(task.control).filter((id) => engineById[id]);
		if (on.length === 0) loose.push(task);
		for (const id of on) {
			engineById[id].tasks.push(task);
			engineById[id].inFlight += pipesOnEngine(task.control, id);
			if (task.attention) engineById[id].attention += 1;
		}
		for (const pipe of task.control.openPipes) {
			const view = { task, pipe };
			pipes.push(view);
			engineById[pipe.engineId]?.pipes.push(view);
		}
	}
	const engines = Object.values(engineById).sort((a, b) => b.tasks.length - a.tasks.length || a.engine.id.localeCompare(b.engine.id));

	// Step 3: agents, by pipeline address
	const agentByAddress: Record<string, IAgentView> = {};
	for (const task of tasks) {
		const address = task.control.address;
		(agentByAddress[address] ??= { address, name: task.control.name, tasks: [] }).tasks.push(task);
	}
	const agents = Object.values(agentByAddress).sort((a, b) => b.tasks.length - a.tasks.length || a.address.localeCompare(b.address));

	return {
		ready: state.ready,
		tasks,
		taskById,
		engines,
		engineById,
		setById: state.globalSets,
		loose,
		agents,
		attention: tasks.filter((task) => task.attention != null),
		pipes,
		inFlight: tasks.reduce((sum, task) => sum + inFlightOf(task.control), 0),
		busyTasks: tasks.filter((task) => inFlightOf(task.control) > 0).length,
		busyEngines: engines.filter((engine) => engine.inFlight > 0).length,
		verdict: serverVerdict(tasks),
	};
}

// =============================================================================
// COUNTS AND CELLS — what one engine, one set or one filtered page counts
// =============================================================================

/**
 * Whether a pipe runs on an IGlobal set: it was opened on the set's engine,
 * by the set's caller (a set built for the task itself takes every caller's).
 *
 * @param pipe - The pipe.
 * @param set - The set.
 * @returns True when the pipe is one of the set's.
 */
export function pipeRunsOnSet(pipe: EngineMapOpenPipe, set: EngineMapGlobalSet): boolean {
	return pipe.engineId === set.engineId && (set.callerId == null || pipe.openerId === set.callerId);
}

/**
 * Whether the pipes {@link pipeRunsOnSet} gives a set may belong to another
 * set of the same task: another set on the same engine takes pipes from the
 * same caller (an old configuration being released beside the new one, or a
 * set built for the task itself beside a caller's). A pipe does not say which
 * configuration it runs on, so such a set's pipes are the caller's on the
 * engine, not the set's alone.
 *
 * @param task - The set's task.
 * @param set - The set.
 * @returns True when the set's pipe count is caller-wide rather than exact.
 */
export function setSharesPipes(task: ITaskView, set: EngineMapGlobalSet): boolean {
	return task.sets.some((other) => other.id !== set.id && other.engineId === set.engineId && (set.callerId == null || other.callerId == null || other.callerId === set.callerId));
}

/**
 * How many requests a task has in progress on one engine. A draining task
 * has pipes on its old engine and its new one; an engine's pane counts its
 * own. The requests in flight that hold no pipe ({@link inFlightOf}) are on
 * the engine the task points to: the server names no engine for them.
 *
 * @param control - The task.
 * @param engineId - The engine.
 * @returns The count.
 */
export function pipesOnEngine(control: EngineMapControl, engineId: string): number {
	const recorded = control.openPipes.filter((pipe) => pipe.engineId === engineId).length;
	const unrecorded = control.engineId === engineId ? inFlightOf(control) - control.openPipes.length : 0;
	return recorded + unrecorded;
}

/**
 * How many distinct tasks across some lists pass a filter. One task can be in
 * two engines' lists (it points to its new engine while it drains on its old
 * one), and counts once.
 *
 * @param lists - The task lists (the shown tiles' tasks, the tray's).
 * @param matches - The filter.
 * @returns The count.
 */
export function countMatchingTasks(lists: readonly (readonly ITaskView[])[], matches: (task: ITaskView) => boolean): number {
	const ids = new Set<string>();
	for (const list of lists) {
		for (const task of list) {
			if (matches(task)) ids.add(task.control.controlId);
		}
	}
	return ids.size;
}

/** The cells a capped list draws, and how many it leaves out. */
export interface ICellsToDraw {
	/** The tasks drawn, in drawing order. */
	shown: ITaskView[];
	/** How many tasks are not drawn. */
	hidden: number;
}

/**
 * The cells a list of tasks draws under a cap. While a filter is on, the
 * matching tasks come first (each group keeps its order), so a match is
 * drawn even when it sits past the cap.
 *
 * @param tasks - The tasks, in the order the view gives them.
 * @param matches - The filter.
 * @param filtering - Whether a filter is on.
 * @param cap - The most cells drawn.
 * @returns The drawn tasks and the count left out.
 */
export function cellsToDraw(tasks: readonly ITaskView[], matches: (task: ITaskView) => boolean, filtering: boolean, cap: number): ICellsToDraw {
	const ordered = filtering ? [...tasks.filter(matches), ...tasks.filter((task) => !matches(task))] : tasks;
	return { shown: ordered.slice(0, cap), hidden: Math.max(0, tasks.length - cap) };
}

/**
 * Whether a list's filter box is shown: once the list is longer than `from`,
 * and for as long as the box holds text, so a filter that is still applied
 * can always be cleared.
 *
 * @param count - How many rows the list has.
 * @param from - The length past which the box appears.
 * @param query - The box's text.
 * @returns True to show the box.
 */
export function showsListFilter(count: number, from: number, query: string): boolean {
	return count > from || query !== '';
}

// =============================================================================
// CHANGES AND NAVIGATION — shared by the hook, the pages and their host
// =============================================================================

/** One change to an engine or an IGlobal set, read off an update: a row of the Activity page. */
export interface IEngineMapChange {
	/** A unique key for React lists. */
	id: string;
	/** 'engine' or 'iglobal'. */
	kind: 'engine' | 'iglobal';
	/** True for a change that is worth a second look (a set being released). */
	warning: boolean;
	/** What happened. */
	message: string;
	/** When this client heard of it (epoch ms). */
	receivedAt: number;
	/** The task it concerns, when it concerns one. */
	controlId?: string;
	/** The engine it concerns. */
	engineId?: string;
}

/** The monitor's pages: the ids the page switcher selects. */
export type MonitorPageId = 'overview' | 'engines' | 'connections' | 'tasks' | 'activity';

/** A filter one page hands another when it sends the user there ("Show on Engines"). */
export interface IMonitorFilter {
	/** Text matched against agent, caller, org and rung. */
	query?: string;
	/** Only tasks in this state. */
	state?: TaskCellState;
	/** Only tasks that need attention. */
	attentionOnly?: boolean;
	/** Only tasks that need attention for this reason (a "Needs attention" group's link). */
	attention?: AttentionReason;
	/** Only tasks with at least one pipe open, whatever their state (the "Pipes open" card's link). */
	openPipesOnly?: boolean;
	/** Only engines of this kind (Engines page). */
	engineKind?: EngineMapEngine['kind'];
}

/** Fired to switch page, optionally with a filter the target page applies. */
export type NavigateHandler = (page: MonitorPageId, filter?: IMonitorFilter) => void;

// =============================================================================
// SMALL HELPERS shared by the pages
// =============================================================================

/**
 * Who a task runs for, as a page shows it: the caller's name, else the
 * user's, else an id, else "no caller" (a schedule, a listener).
 *
 * @param control - The task.
 * @returns The display text.
 */
export function callerLabel(control: EngineMapControl): string {
	return control.callerName ?? control.userName ?? control.callerId ?? control.userId ?? 'no caller';
}

/**
 * The org a task belongs to, as a page shows it.
 *
 * @param control - The task.
 * @returns The org's name, else its id, else a dash.
 */
export function orgLabel(control: EngineMapControl): string {
	return control.orgName ?? control.orgId ?? '-';
}

/**
 * An engine's shape as one line: `chat > llm_openai > answer`.
 *
 * @param engine - The engine.
 * @returns The line.
 */
export function shapeLabel(engine: EngineMapEngine): string {
	return engine.shape.map((provider) => provider.replace(/^rocketride\./, '')).join(' > ');
}

/**
 * The environment layers a task's run resolves through, widest first.
 *
 * @param control - The task.
 * @returns One label per layer that applies.
 */
export function environmentLayers(control: EngineMapControl): string[] {
	const layers: string[] = [];
	if (control.orgId) layers.push(`org ${control.orgName ?? control.orgId}`);
	if (control.envTeam) layers.push(`team ${control.envTeam}`);
	if (control.userId) layers.push(`user ${control.userName ?? control.userId}`);
	return layers;
}

/**
 * Text a filter box searches of a task: agent, caller, org and rung.
 *
 * @param control - The task.
 * @returns The lower-cased haystack.
 */
export function taskSearchText(control: EngineMapControl): string {
	return `${control.name} ${control.address} ${callerLabel(control)} ${orgLabel(control)} @${control.rung}`.toLowerCase();
}
