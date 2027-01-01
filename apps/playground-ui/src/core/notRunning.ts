// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * When the pane reads again an agent that is not running. `TASK_NOT_REGISTERED`
 * is the answer both for a run that stopped (Open in Playground starts it again
 * under the address the pane shows) and for an agent that was removed or is not
 * shared with you, so the reads slow down and then stop: a run that comes back
 * is opened by itself within a minute, one that never does is not asked for
 * forever.
 */

/** The code of an agent that is not running, or not there for you. */
export const TASK_NOT_REGISTERED = 'TASK_NOT_REGISTERED';

/** The wait before the first read made again. */
export const NOT_RUNNING_FIRST_MS = 4_000;

/** The longest wait between two reads. */
export const NOT_RUNNING_MAX_MS = 60_000;

/** The reads made again before the pane stops asking (about 15 minutes of waiting). */
export const NOT_RUNNING_MAX_ATTEMPTS = 20;

/**
 * How long to wait before reading the agent again after a failed read.
 *
 * @param code The failure's code (`failureOf(err).code`).
 * @param attempt The reads already made again since the last open (0 for the first failure).
 * @returns The wait in milliseconds, doubling from 4 seconds up to a minute; null for any other code, and once the
 *   pane has asked `NOT_RUNNING_MAX_ATTEMPTS` times.
 */
export function retryDelay(code: string | undefined, attempt: number): number | null {
	if (code !== TASK_NOT_REGISTERED) return null;
	if (!Number.isFinite(attempt) || attempt < 0 || attempt >= NOT_RUNNING_MAX_ATTEMPTS) return null;
	return Math.min(NOT_RUNNING_FIRST_MS * 2 ** attempt, NOT_RUNNING_MAX_MS);
}
