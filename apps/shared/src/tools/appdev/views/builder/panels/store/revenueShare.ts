// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Revenue share: the pure half of the Store pane's read-only "Revenue share"
 * block.
 *
 * The server answers `rrext_account_billing` `shares` for a published name
 * with the two shares of NET revenue RocketRide set for it: the publisher's
 * share of the tokens customers use, and of the subscriptions to it. This
 * module declares that reply and words the two lines. No React, no DOM, so a
 * node test covers it.
 */

// =============================================================================
// TYPES
// =============================================================================

/** The `shares` reply for one published name. */
export interface RevenueShares {
	/** The registry name the shares belong to (`developerId.name`). */
	appId: string;
	/** The publisher's share of the net value of tokens used, in percent. */
	usageSharePct: number;
	/** The publisher's share of net subscription revenue, in percent. */
	developerSharePct: number;
}

/** One line of the block: what is shared, and how. */
export interface RevenueShareLine {
	/** "Usage" or "Subscriptions". */
	label: string;
	/** The split in words. */
	text: string;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A share as a whole percent between 0 and 100.
 *
 * @param pct - The share as sent.
 * @returns The percent to show.
 */
function percentOf(pct: number): number {
	return Number.isFinite(pct) ? Math.min(100, Math.max(0, Math.round(pct))) : 0;
}

/**
 * One split in words: the publisher's part, then RocketRide's when it has one.
 *
 * @param pct - The publisher's share, in percent.
 * @returns "30% of net to you, 70% of net to RocketRide", or "100% of net to you".
 */
export function shareText(pct: number): string {
	const yours = percentOf(pct);
	return yours >= 100 ? '100% of net to you' : `${yours}% of net to you, ${100 - yours}% of net to RocketRide`;
}

/**
 * The block's two lines.
 *
 * @param shares - The `shares` reply.
 * @returns The Usage line and the Subscriptions line.
 */
export function revenueShareLines(shares: RevenueShares): RevenueShareLine[] {
	return [
		{ label: 'Usage', text: shareText(shares.usageSharePct) },
		{ label: 'Subscriptions', text: shareText(shares.developerSharePct) },
	];
}
