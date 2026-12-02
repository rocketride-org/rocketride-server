// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Cost per 1,000 requests: the pure half of the catalog detail panel's third
 * stat.
 *
 * A catalog entry may carry `costPer1k`: what 1,000 requests to the pipeline
 * cost on average across every customer in the last full month, in tokens
 * and in cents at the floor price of a token. The server leaves it out when
 * the pipeline had too little usage to average (under 100 requests or under
 * 3 customers), and the stat is left out with it. No React, no DOM, so a
 * node test covers it.
 */

// =============================================================================
// TYPES
// =============================================================================

/** The `costPer1k` a catalog entry may carry. */
export interface CostPer1k {
	/** Tokens 1,000 requests used, on average. */
	tokens: number;
	/** The same in cents, at the floor price of a token. */
	cents: number;
	/** The month averaged, `YYYYMM`. */
	period?: number;
}

/** The stat as the panel draws it. */
export interface CostStat {
	/** The stat's label. */
	label: string;
	/** "1,240 tokens (about $12.40)". */
	value: string;
	/** What the figure averages. */
	caption: string;
	/** The longer explanation, shown on hover. */
	title: string;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The stat's label. */
export const COST_LABEL = 'Cost per 1,000 requests';

/** What the figure averages. */
export const COST_CAPTION = 'average across all customers, last full month';

/** The hover text. */
export const COST_TITLE = 'An all-in average. It includes the CPU used between requests. Shown only when the pipeline had more than 100 requests from 3 or more customers.';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The stat's value: tokens, then about how many dollars that is.
 *
 * @param cost - The entry's `costPer1k`.
 * @returns "1,240 tokens (about $12.40)".
 */
export function costPer1kValue(cost: CostPer1k): string {
	const tokens = Math.round(cost.tokens).toLocaleString('en-US');
	const dollars = (cost.cents / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
	return `${tokens} tokens (about $${dollars})`;
}

/**
 * The third stat of the detail panel, or null when the entry carries no
 * usable `costPer1k` (the stat is then left out).
 *
 * @param cost - The entry's `costPer1k`, as it came off the wire.
 * @returns The stat, or null.
 */
export function costStatOf(cost: unknown): CostStat | null {
	const value = cost as Partial<CostPer1k> | null | undefined;
	if (!value || typeof value.tokens !== 'number' || typeof value.cents !== 'number') return null;
	if (!Number.isFinite(value.tokens) || !Number.isFinite(value.cents)) return null;
	return { label: COST_LABEL, value: costPer1kValue({ tokens: value.tokens, cents: value.cents }), caption: COST_CAPTION, title: COST_TITLE };
}
