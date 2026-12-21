// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE ACTIONS — what a desktop tile's "Remove from my Desktop" does
// =============================================================================
//
// A Remove takes the tile off where removing the user's desktop row takes it
// away; where it cannot (a paid app past due, or one the server lists by pin)
// and the org holds a subscription, the same row cancels that subscription,
// after a confirm. The row shows while either remains. Pure (one import,
// itself pure), so node:test drives it directly.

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

/** What a tile's Remove can do. */
export interface TileActions {
	/** "Remove from Desktop". */
	remove: boolean;
	/** "Cancel Subscription". */
	unsubscribe: boolean;
	/** Whether the Remove row shows: some action remains. */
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
 * A tile a team or the workspace put in a stored layout that says `push`
 * offers Remove: the server takes it out of that layout.
 *
 * @param entry - The desktop entry.
 * @returns True for a non-agent entry whose `public` is false.
 */
export function listedByPin(entry: TileEntry): boolean {
	return !isAgent(entry) && entry.public === false;
}

/**
 * The actions a tile's Remove can take.
 *
 * @param entry - The desktop entry.
 * @param status - Its subscription status (`'subscribed'`, `'trialing'`, `'past_due'`, `'free'`, ...).
 * @param can - Which actions the host's adapter supports.
 * @param allowRemove - Whether the host allows Remove at all.
 * @param removeSticks - Whether a Remove on this tile sticks even though the server lists it by pin (see `removeSticks` in tileFrom.ts).
 * @returns What Remove can do, and whether it shows.
 */
export function tileActions(
	entry: TileEntry,
	status: string | undefined,
	can: { remove: boolean; unsubscribe: boolean },
	allowRemove: boolean,
	removeSticks = false,
): TileActions {
	const pastDue = status === 'past_due';
	const subscribed = status === 'subscribed' || status === 'trialing';
	// Remove: not past due (cancel first), and only a tile the desktop row or the stored layout governs
	const remove = allowRemove && can.remove && !pastDue && (removeSticks || !listedByPin(entry));
	// Cancel: a subscription the org holds, past due included
	const unsubscribe = allowRemove && can.unsubscribe && (subscribed || pastDue);
	return { remove, unsubscribe, any: remove || unsubscribe };
}

/**
 * Whether the Remove row asks first: only when it would cancel a paid
 * subscription (the tile itself cannot be taken off). A plain Remove runs at
 * once.
 *
 * @param actions - The tile's actions ({@link tileActions}).
 * @returns True for a paid unsubscribe.
 */
export function removeNeedsConfirm(actions: TileActions): boolean {
	return !actions.remove && actions.unsubscribe;
}
