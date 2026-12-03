// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Which of a project's dev runs are running, by source: the lifecycle
 * channel beside the stamped live feed (R222).
 *
 * The stamped feed a source panel replays carries the engine's own begin and
 * end, but not the server's: the end it sends when a restart moves a control
 * or a removal ends one, the begin it sends when a request joins a running
 * engine, and a restart in place. A panel that mounts after such an event
 * replays stamped history that no longer says how its run stands. The host
 * folds EVERY `apaevt_task` lifecycle event of the project here, stamped or
 * not, and seeds it from the task channel's `running` snapshot, so a panel
 * reads its run from what the server last said.
 *
 * A `Map`, never a plain object: a source is a node id the pipeline's author
 * chose, and one named `constructor` or `__proto__` is an ordinary source.
 *
 * Pure (no shell import, no DOM): node:test covers it directly.
 */

/** Each source's running dev controls, by control id. A source absent here has been told nothing yet. */
export type RunningBySource = ReadonlyMap<string, readonly string[]>;

/** The fields of an `apaevt_task` body (or a `running` snapshot row) this fold reads. */
interface ILifecycleFields {
	action?: unknown;
	tasks?: unknown;
	runKind?: unknown;
	projectId?: unknown;
	project_id?: unknown;
	source?: unknown;
	controlId?: unknown;
}

/**
 * Fold one `apaevt_task` body into the project's running dev controls.
 *
 * - `running` (the snapshot a subscription is sent) is the server's whole
 *   answer: every source told before stays told, stopped unless the
 *   snapshot lists it, and a listed source's controls are exactly the
 *   listed ones.
 * - `begin` / `restart`: the control runs (a restart in place goes on).
 * - `end`: the control's run ended, whatever the reason; the source stays
 *   told, with an empty list when nothing else of it runs.
 *
 * Deploy runs, another project's runs and bodies without a control id do
 * not change it.
 *
 * @param running - The current state.
 * @param body - The `apaevt_task` body.
 * @param projectId - The project the host shows.
 * @returns The next state, or null when the body changes nothing.
 */
export function foldRunningControls(running: RunningBySource, body: unknown, projectId: string): RunningBySource | null {
	const fields = (body ?? {}) as ILifecycleFields;

	// Step 1: the snapshot is the whole answer: every told source stopped, then its listed controls running
	if (fields.action === 'running') {
		const next = new Map<string, string[]>();
		for (const source of running.keys()) next.set(source, []);
		for (const row of Array.isArray(fields.tasks) ? (fields.tasks as ILifecycleFields[]) : []) {
			if (row.runKind === 'deploy' || row.projectId !== projectId) continue;
			if (typeof row.source !== 'string' || typeof row.controlId !== 'string') continue;
			next.set(row.source, [...(next.get(row.source) ?? []), row.controlId]);
		}
		return next;
	}

	// Step 2: a dev run of this project, named by its control
	if (fields.action !== 'begin' && fields.action !== 'restart' && fields.action !== 'end') return null;
	if (fields.runKind === 'deploy' || (fields.projectId ?? fields.project_id) !== projectId) return null;
	if (typeof fields.source !== 'string' || typeof fields.controlId !== 'string') return null;
	const source = fields.source;
	const controlId = fields.controlId;
	const current = running.get(source) ?? [];

	// Step 3: it runs, or its run ended
	const next = new Map(running);
	if (fields.action === 'end') {
		next.set(
			source,
			current.filter((id) => id !== controlId)
		);
		return next;
	}
	if (running.has(source) && current.includes(controlId)) return null;
	next.set(source, [...current, controlId]);
	return next;
}

/**
 * Whether a source's dev run is running, as the lifecycle channel last said.
 *
 * @param running - The project's running dev controls.
 * @param sourceId - The source.
 * @returns True or false once the source was told anything; undefined before
 *   (the panel then reads its own feed and status).
 */
export function isSourceRunning(running: RunningBySource, sourceId: string): boolean | undefined {
	const controls = running.get(sourceId);
	return controls === undefined ? undefined : controls.length > 0;
}
