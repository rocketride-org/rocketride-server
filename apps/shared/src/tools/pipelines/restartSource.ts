// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The one restart call every host makes: a source's live control takes a
 * pipeline in place, keeping its id and monitors, and the engine starts on
 * the control's next request. With no running control there is nothing to
 * restart, and nothing is sent (the server refuses a tokenless restart).
 *
 * Pure apart from the injected client, so the rule is tested under
 * node:test without a server.
 */

// =============================================================================
// CONSTANTS
// =============================================================================

/** What a host says when a restart finds no running control. */
export const NOTHING_TO_RESTART = 'Nothing is running to restart now. Press Play to start the pipeline.';

// =============================================================================
// TYPES
// =============================================================================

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
 * Restarts one source with a pipeline, in place: the control and its id
 * stay, nothing is started, and the control's next request starts its
 * engine.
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
