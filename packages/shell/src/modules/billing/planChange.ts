// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The result of a plan change, as a host may pass it on. This type is part of
 * the frozen shell API (v2), so it stays; no dialog reads it.
 */

/** What the server answers to a plan change, where the host passes it on. */
export interface PlanChangeResult {
	/** The server's word for the result. */
	status?: string;
	/** 'upgrade' (applied now) or 'downgrade' (waits for the renewal). */
	direction?: string;
	/** When a waiting change starts (ISO). */
	effectiveDate?: string | null;
}
