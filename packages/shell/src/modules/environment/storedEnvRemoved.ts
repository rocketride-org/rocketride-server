// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The shell's refusal for stored environment variables, which have been
 * removed: nothing reads them. Members of the frozen shell API that served
 * them keep their signatures and throw this sentence.
 */

/** The one message every refused stored-variable call carries. */
export const STORED_ENV_REMOVED = 'Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).';

/**
 * Refuses: stored environment variables have been removed, so there is no
 * saved scope to describe. Kept with its frozen signature.
 *
 * @param changes - Ignored.
 * @throws Error with {@link STORED_ENV_REMOVED}, always.
 */
export function savedEnv(changes: Record<string, string | null>): Record<string, string> {
	// The frozen signature names the parameter; it is deliberately unused.
	void changes;
	throw new Error(STORED_ENV_REMOVED);
}
