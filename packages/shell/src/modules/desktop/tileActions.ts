// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE ACTIONS — what a desktop tile's ✕ offers
// =============================================================================
//
// "Remove from Desktop" is offered only where removing the user's desktop row
// takes the tile away; "Cancel Subscription" on a paid app the org holds. The
// ✕ shows while either remains. Pure (one import, itself pure), so node:test
// drives it directly.

import { isAgent } from './launch';

// =============================================================================
// TYPES
// =============================================================================

/** The fields of a desktop entry the actions read. */
export interface TileEntry {
	/** `'pipe'` on an agent entry; an app otherwise. */
	kind?: 'app' | 'pipe';
	/** The manifest entry's audience flag: false on an @me/@team deploy and a local dev registration. */
	public?: boolean;
}

/** What a tile's ✕ offers. */
export interface TileActions {
	/** "Remove from Desktop". */
	remove: boolean;
	/** "Cancel Subscription". */
	unsubscribe: boolean;
	/** Whether the ✕ shows: some action remains. */
	any: boolean;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * Whether the server lists a tile by pin, not by the user's desktop row: an
 * app that is not public (an @me/@team deploy, a local dev registration). The
 * server lists every such pin; removing a desktop row takes nothing away, and
 * the next rebuild lists the tile again, so the desktop does not offer it.
 *
 * @param entry - The desktop entry.
 * @returns True for a non-agent entry whose `public` is false.
 */
export function listedByPin(entry: TileEntry): boolean {
	return !isAgent(entry) && entry.public === false;
}

/**
 * The actions a tile's ✕ offers.
 *
 * @param entry - The desktop entry.
 * @param status - Its subscription status (`'subscribed'`, `'trialing'`, `'past_due'`, `'free'`, ...).
 * @param can - Which actions the host's adapter supports.
 * @param allowRemove - Whether the host allows the ✕ at all.
 * @returns What the ✕ offers, and whether it shows.
 */
export function tileActions(
	entry: TileEntry,
	status: string | undefined,
	can: { remove: boolean; unsubscribe: boolean },
	allowRemove: boolean,
): TileActions {
	const pastDue = status === 'past_due';
	const subscribed = status === 'subscribed' || status === 'trialing';
	// Remove: not past due (cancel first), and only a tile the desktop row governs
	const remove = allowRemove && can.remove && !pastDue && !listedByPin(entry);
	// Cancel: a subscription the org holds, past due included
	const unsubscribe = allowRemove && can.unsubscribe && (subscribed || pastDue);
	return { remove, unsubscribe, any: remove || unsubscribe };
}
