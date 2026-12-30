// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Which run serves each source of the person's pipeline, for the canvas.
 *
 * A source's name is served by one run of the person's at a time: the
 * pipeline they sent (their Play run), or, when none is live, the version
 * they published to `@me`, which a call by name starts. The canvas draws the
 * one that is live and says which it is; its Stop ends that run, by its
 * control id.
 *
 * The dev status map stays the sent run's alone (the DEVELOPMENT page reads
 * it). The published run's status is folded here, beside it: from its status
 * updates, and from the task channel, which is what says it ended (the
 * server sends no status update after a publication's run ends).
 *
 * A team's or an organization's publication is not the person's run and
 * never enters: only the `me` rung does.
 *
 * Pure (type-only shell import, no DOM): node:test covers it directly.
 */

import { TASK_STATE } from 'rocketride';
import type { ITaskStatus } from 'shell';

/** Each source's published `@me` run, as its last status update told it. */
export type PublishedBySource = ReadonlyMap<string, ITaskStatus>;

/** No published run told. */
export const NO_PUBLISHED_RUNS: PublishedBySource = new Map();

/** What every task event body says of its run (the server's control identity), as far as this module reads it. */
interface IRunFields {
	runKind?: unknown;
	rung?: unknown;
	version?: unknown;
	pinned?: unknown;
	controlId?: unknown;
	project_id?: unknown;
	source?: unknown;
	action?: unknown;
	tasks?: unknown;
}

/** One raw server event, as far as this module reads it. */
interface IEventFields {
	event?: unknown;
	body?: unknown;
}

/**
 * The control id a status or lifecycle body names.
 *
 * @param body - A status, or an `apaevt_task` body or snapshot row.
 * @returns The control id, or null when the body names none.
 */
export function controlIdOf(body: unknown): string | null {
	const controlId = ((body ?? {}) as IRunFields).controlId;
	return typeof controlId === 'string' && controlId ? controlId : null;
}

/**
 * Whether a status is a run that is starting or running.
 *
 * @param status - The status, or undefined for a source told nothing.
 * @returns True while the run is live.
 */
export function isLive(status: ITaskStatus | undefined): boolean {
	if (!status || status.completed) return false;
	return status.state === TASK_STATE.STARTING || status.state === TASK_STATE.INITIALIZING || status.state === TASK_STATE.RUNNING;
}

/**
 * Fold one server event into the project's published `@me` runs.
 *
 * - A status update of a publication's run on the `me` rung is that source's
 *   published run now.
 * - A task `end` naming a held run's control drops it: the run is over.
 * - A task `running` snapshot is the server's whole answer: a held run it
 *   does not list is over.
 *
 * @param published - The current state.
 * @param event - The raw server event.
 * @param projectId - The project the host shows.
 * @returns The next state, or null when the event changes nothing.
 */
export function foldPublishedRuns(published: PublishedBySource, event: unknown, projectId: string): PublishedBySource | null {
	const message = (event ?? {}) as IEventFields;
	const body = (message.body ?? {}) as IRunFields;

	// Step 1: the published run's own status
	if (message.event === 'apaevt_status_update') {
		if (body.project_id !== projectId || body.runKind !== 'deploy' || body.rung !== 'me' || typeof body.source !== 'string') return null;
		// A pinned run answers calls that name its version (`:1`), never the bare name: it does not
		// serve the source, and the project's subscription delivers its status beside the current one's
		if (body.pinned === true) return null;
		const next = new Map(published);
		next.set(body.source, message.body as ITaskStatus);
		return next;
	}
	if (message.event !== 'apaevt_task') return null;

	// Step 2: the runs the task channel says are over
	let over: (controlId: string) => boolean;
	if (body.action === 'end') {
		const ended = controlIdOf(body);
		over = (controlId) => controlId === ended;
	} else if (body.action === 'running') {
		const listed = new Set((Array.isArray(body.tasks) ? body.tasks : []).map(controlIdOf));
		over = (controlId) => !listed.has(controlId);
	} else {
		return null;
	}
	const next = new Map([...published].filter(([, status]) => !over(controlIdOf(status) ?? '')));
	return next.size === published.size ? null : next;
}

/**
 * Whether a status is the shown project's own.
 *
 * An editor can come to show another project without being made again, and
 * the statuses it was told stay (a project shown again has what it was last
 * told). A source of the same id in the project shown now must not be drawn
 * with the other project's run: the node's Stop names the control its status
 * carries, and would end that run. A status that names no project (an older
 * server's) is taken as the shown project's.
 *
 * @param status - The status.
 * @param projectId - The project the host shows; undefined when the caller holds one project's statuses only.
 * @returns True when the canvas may draw it.
 */
function isOfProject(status: ITaskStatus, projectId: string | undefined): boolean {
	const named = (status as IRunFields).project_id;
	return projectId === undefined || typeof named !== 'string' || named === '' || named === projectId;
}

/**
 * The sent runs of the project the task channel said ended, by control id.
 *
 * A sent run that shares its engine ends with a task `end` and no last
 * status, so its status goes on saying live: the task channel is what knows
 * it is over. Only a control the channel said ended is over. One it has not
 * yet said began is not: a new run's STARTING status reaches the canvas
 * before its `begin` does, and that run serves its source from then on.
 */
export interface ISentRunEnds {
	/** The controls the channel said run, and has not said ended. */
	readonly running: ReadonlySet<string>;
	/** The controls the channel said ended, by an `end` or by a snapshot that no longer lists one it knew running. */
	readonly ended: ReadonlySet<string>;
}

/** Nothing told yet. */
export const NO_SENT_RUN_ENDS: ISentRunEnds = { running: new Set(), ended: new Set() };

/**
 * Fold one `apaevt_task` body into the project's ended sent runs.
 *
 * - `begin` / `restart`: the control runs (a restart in place goes on).
 * - `end`: the control ended.
 * - `running` (a snapshot): the listed controls run; one known running that
 *   it no longer lists ended.
 *
 * A publication's run, another project's run and a body that names no
 * control change nothing.
 *
 * @param ends - The current state.
 * @param body - The `apaevt_task` body.
 * @param projectId - The project the host shows.
 * @returns The next state, or null when the body changes nothing.
 */
export function foldSentRunEnds(ends: ISentRunEnds, body: unknown, projectId: string): ISentRunEnds | null {
	const fields = (body ?? {}) as IRunFields & { projectId?: unknown };
	const ofProject = (row: IRunFields & { projectId?: unknown }): string | null => (row.runKind !== 'deploy' && (row.projectId ?? row.project_id) === projectId ? controlIdOf(row) : null);

	// Step 1: the snapshot is the whole answer
	if (fields.action === 'running') {
		const listed = new Set<string>();
		for (const row of Array.isArray(fields.tasks) ? fields.tasks : []) {
			const controlId = ofProject(row as IRunFields);
			if (controlId) listed.add(controlId);
		}
		const ended = new Set([...ends.ended].filter((controlId) => !listed.has(controlId)));
		for (const controlId of ends.running) if (!listed.has(controlId)) ended.add(controlId);
		return { running: listed, ended };
	}

	// Step 2: one control began or ended
	if (fields.action !== 'begin' && fields.action !== 'restart' && fields.action !== 'end') return null;
	const controlId = ofProject(fields);
	if (!controlId) return null;
	const running = new Set(ends.running);
	const ended = new Set(ends.ended);
	if (fields.action === 'end') {
		running.delete(controlId);
		ended.add(controlId);
	} else {
		running.add(controlId);
		ended.delete(controlId);
	}
	return { running, ended };
}

/**
 * Whether a source's sent run is live: its status says so, and the task
 * channel has not said its control ended.
 *
 * @param status - The sent run's status.
 * @param ended - The sent runs the task channel said ended.
 * @returns True while the sent run serves the source.
 */
function isSentRunLive(status: ITaskStatus | undefined, ended: ReadonlySet<string>): boolean {
	if (!isLive(status)) return false;
	const controlId = controlIdOf(status);
	return controlId === null || !ended.has(controlId);
}

/**
 * The status the canvas draws for each source: the sent run's, or the
 * published `@me` run's while it is live and the sent one is not.
 *
 * @param dev - The sent runs' statuses, by source.
 * @param published - The published `@me` runs, by source.
 * @param ends - The sent runs the task channel said ended
 *   ({@link foldSentRunEnds}); absent, a sent run is as live as its status says.
 * @param projectId - The project the host shows: a status that names another
 *   project is not drawn. Absent, every status given is drawn.
 * @returns The statuses to draw, by source.
 */
export function servingStatuses(dev: Readonly<Record<string, ITaskStatus>>, published: PublishedBySource, ends: ISentRunEnds = NO_SENT_RUN_ENDS, projectId?: string): Record<string, ITaskStatus> {
	const serving = new Map(Object.entries(dev).filter(([, status]) => isOfProject(status, projectId)));
	for (const [source, status] of published) {
		if (!isOfProject(status, projectId)) continue;
		if (isLive(status) && !isSentRunLive(serving.get(source), ends.ended)) serving.set(source, status);
	}
	return Object.fromEntries(serving);
}

/**
 * What the node says is running, above its counts.
 *
 * @param status - The status the node draws.
 * @returns "Play run" for the pipeline the person sent, "Published v3 · @me"
 *   for their publication's run, or null for a status that does not say
 *   (an older server's).
 */
export function servingLabel(status: ITaskStatus | undefined): string | null {
	const fields = (status ?? {}) as IRunFields;
	if (fields.runKind === 'dev') return 'Play run';
	if (fields.runKind !== 'deploy') return null;
	return typeof fields.version === 'number' ? `Published v${fields.version} · @me` : 'Published · @me';
}
