// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a Play refused with `TASK_ENV_CHANGED` offers.
 *
 * A Play (`use()` without `useExisting`) on a pipeline whose live control
 * runs with other environment values is refused by the server with the code
 * `TASK_ENV_CHANGED`, and the refusal lists the variables that differ in
 * `names` (the SDK exception's field; never a value). Instead of an error
 * alone, every host offers to restart the source with the pipeline as
 * saved: the restart puts the new values on the same control, keeping its
 * id and monitors, and the engine starts on the control's next request.
 * Rocket Builder shows the offer in the shell's ConfirmDialog, with the
 * changed variables as a list (RestartOfferMessage), VS Code in its native
 * message with actions (restartOfferText); the words and the restart call
 * live here once. A server that lists no names (it predates the field) is
 * quoted instead: its message names them in a sentence.
 *
 * Pure apart from the injected client, so the rules are tested under
 * node:test without a server.
 */

// =============================================================================
// CONSTANTS
// =============================================================================

/** The server's code for a Play refused because the live control runs with other environment values. */
export const TASK_ENV_CHANGED = 'TASK_ENV_CHANGED';

/** The label of the choice that restarts the source. */
export const RESTART_TO_APPLY = 'Restart to apply';

/** What a host says when the control stopped between the refusal and the choice. */
export const NOTHING_TO_RESTART = 'Nothing is running to restart now. Press Play to start the pipeline with the new values.';

/** The heading a host puts above the variables whose values changed. */
export const CHANGED_VARIABLES = 'Changed variables';

// =============================================================================
// TYPES
// =============================================================================

/** The offer a host shows in place of the refusal. */
export interface IRestartOffer {
	/** The dialog's title. */
	title: string;
	/** What happened and what the restart does, in plain sentences. */
	message: string;
	/** The variables whose values differ, in the server's order (names only); empty when the server listed none. */
	names: string[];
	/** The server's own words, carried only when it listed no names (a server that predates the list); '' otherwise. */
	detail: string;
	/** The restart choice. */
	confirmLabel: string;
	/** The choice that leaves the running pipeline as it is. */
	cancelLabel: string;
}

/** The client calls a restart makes (the SDK client satisfies it). */
export interface IRestartClient {
	/** The live control's id for one source, or undefined when none runs. */
	getTaskToken(options: { projectId: string; source: string }): Promise<string | undefined>;
	/** Puts a pipeline on the control the id names, in place. */
	restart(options: { token: string; projectId: string; source: string; pipeline: Record<string, unknown> }): Promise<void>;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * Whether an error is a Play the server refused because the live control
 * runs with other environment values. The CODE decides, never the message:
 * the message is written for people and may be reworded.
 *
 * @param err - What the failed call threw.
 * @returns True for a `TASK_ENV_CHANGED` refusal.
 */
export function isEnvChangedRefusal(err: unknown): boolean {
	// Step 1: only an object can carry the server's code
	if (typeof err !== 'object' || err === null) return false;

	// Step 2: the code the SDK copies from the server's reply decides
	return (err as { code?: unknown }).code === TASK_ENV_CHANGED;
}

/**
 * The string entries of a value that should be a list of names, in order,
 * blanks left out; none for anything that is not a list.
 *
 * @param value - The value an error carries where its names belong.
 * @returns The names it lists.
 */
function namesIn(value: unknown): string[] {
	// Only a list lists names; its non-string and blank entries are no names
	if (!Array.isArray(value)) return [];
	return value.filter((entry): entry is string => typeof entry === 'string' && entry.trim() !== '');
}

/**
 * The variables a `TASK_ENV_CHANGED` refusal lists as changed, read from the
 * error rather than from its message.
 *
 * The SDK exception carries them in `names` (an own field, so it survives
 * the shell bus); an SDK that predates the field still holds the server's
 * packet in `dapResult`, whose `names` is the same list.
 *
 * @param err - What the failed call threw.
 * @returns The names, in the server's order; empty when the error lists none.
 */
export function changedNamesOf(err: unknown): string[] {
	// Step 1: only an object can carry the list
	if (typeof err !== 'object' || err === null) return [];

	// Step 2: the SDK's typed field first, else the server's packet the SDK keeps
	const carrier = err as { names?: unknown; dapResult?: { names?: unknown } };
	const typed = namesIn(carrier.names);
	return typed.length > 0 ? typed : namesIn(carrier.dapResult?.names);
}

/**
 * The offer a host shows for a refused Play, or null when the refusal is
 * not about the environment (the host shows its usual error then).
 *
 * @param err - What the failed `use()` threw.
 * @param pipelineName - The pipeline's display name ('' when unknown).
 * @returns The offer, or null.
 */
export function restartOfferOf(err: unknown, pipelineName: string): IRestartOffer | null {
	// Step 1: any other refusal is the host's usual error
	if (!isEnvChangedRefusal(err)) return null;

	// Step 2: the variables the server lists as changed, which the host shows as a list
	const names = changedNamesOf(err);

	// Step 3: a server that lists none names them only in its message, which
	// rides as the detail; with the list, the sentence would say it twice
	const raw = err instanceof Error ? err.message : (err as { message?: unknown }).message;
	const detail = names.length === 0 && typeof raw === 'string' ? raw.trim() : '';

	// Step 4: what happened and what a restart does, naming the pipeline
	const name = pipelineName.trim() || 'This pipeline';
	return {
		title: 'Restart to apply the new environment?',
		message: `${name} is already running with other environment values, so Play cannot start it with the new ones. Restart it to apply them; it starts again on its next request.`,
		names,
		detail,
		confirmLabel: RESTART_TO_APPLY,
		cancelLabel: 'Cancel',
	};
}

/**
 * The offer as one plain text, for a host that shows text only (VS Code's
 * native message): the message, then the changed variables after their
 * heading, or the server's own words when it listed none.
 *
 * @param offer - The offer (restartOfferOf).
 * @returns The text to show.
 */
export function restartOfferText(offer: IRestartOffer): string {
	// Step 1: the listed variables, named after their heading
	if (offer.names.length > 0) return `${offer.message} ${CHANGED_VARIABLES}: ${offer.names.join(', ')}.`;

	// Step 2: otherwise the server's sentence, when it sent one
	return offer.detail ? `${offer.message} ${offer.detail}` : offer.message;
}

/**
 * Restarts one source with a pipeline, in place: the control and its id
 * stay, nothing is started, and the control's next request starts its
 * engine with the new values.
 *
 * @param client - The connection's client.
 * @param projectId - The pipeline's project id.
 * @param source - The source component's id.
 * @param pipeline - The pipeline as saved.
 * @returns True when a running control took the pipeline; false when none runs.
 */
export async function restartSource(client: IRestartClient, projectId: string, source: string, pipeline: Record<string, unknown>): Promise<boolean> {
	// Step 1: the live control's id; with none, nothing runs to restart (the server refuses a tokenless restart)
	const token = await client.getTaskToken({ projectId, source });
	if (!token) return false;

	// Step 2: the pipeline goes on that control in place; a refusal propagates to the caller's error handling
	await client.restart({ token, projectId, source, pipeline });
	return true;
}

/**
 * The source a Play of `pipeline` ran, resolved as the server resolves it:
 * the source the Play named, else the pipeline's top-level `source`, else
 * its one component configured as a source (`config.mode` is `'Source'`).
 * The restart offer of a refused Play names this source, so it finds the
 * control that Play reached.
 *
 * @param pipeline - The pipeline the Play sent.
 * @param sourceId - The source the Play named, if any.
 * @returns The source's component id; undefined when none resolves (no source, or several).
 */
export function playedSource(pipeline: Record<string, unknown>, sourceId?: string): string | undefined {
	// Step 1: a source the Play named, else the pipeline's own
	if (sourceId) return sourceId;
	if (typeof pipeline.source === 'string' && pipeline.source) return pipeline.source;

	// Step 2: the one component configured as a source; none, or several, resolves nothing
	const components = Array.isArray(pipeline.components) ? (pipeline.components as Array<{ id?: unknown; config?: { mode?: unknown } }>) : [];
	const sources = components.filter((component) => component?.config?.mode === 'Source');
	const only = sources.length === 1 ? sources[0].id : undefined;
	return typeof only === 'string' && only ? only : undefined;
}
