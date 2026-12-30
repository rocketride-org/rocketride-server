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
 * Whether a source's sent run is live: its status says so, and the task
 * channel has not said its control ended.
 *
 * A sent run that shares its engine ends with a task `end` and no last
 * status, so its status goes on saying live. The lifecycle channel is what
 * knows: once it has told the source anything, a status whose control is not
 * among the source's running ones is an ended run's.
 *
 * @param status - The sent run's status.
 * @param runningControls - The source's running dev controls as the task
 *   channel last told them; undefined before it told the source anything.
 * @returns True while the sent run serves the source.
 */
function isSentRunLive(status: ITaskStatus | undefined, runningControls: readonly string[] | undefined): boolean {
	if (!isLive(status)) return false;
	const controlId = controlIdOf(status);
	return runningControls === undefined || controlId === null || runningControls.includes(controlId);
}

/**
 * The status the canvas draws for each source: the sent run's, or the
 * published `@me` run's while it is live and the sent one is not.
 *
 * @param dev - The sent runs' statuses, by source.
 * @param published - The published `@me` runs, by source.
 * @param running - Each source's running dev controls, from the task channel
 *   (runningControls.ts); absent, a sent run is as live as its status says.
 * @returns The statuses to draw, by source.
 */
export function servingStatuses(dev: Readonly<Record<string, ITaskStatus>>, published: PublishedBySource, running?: ReadonlyMap<string, readonly string[]>): Record<string, ITaskStatus> {
	const serving = new Map(Object.entries(dev));
	for (const [source, status] of published) {
		if (isLive(status) && !isSentRunLive(serving.get(source), running?.get(source))) serving.set(source, status);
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
