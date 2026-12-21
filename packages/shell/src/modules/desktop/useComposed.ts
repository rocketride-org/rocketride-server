// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useComposed: whether the Desktop draws the Day 1 look now, and its sizes.
 *
 * The latch lives in memory per workspace, outside any component, so a trip
 * to another page and back keeps it; a page load or a new workspace starts it
 * afresh. A window resize is weighed against the latch only once it has
 * settled for {@link SETTLE_MS}, so dragging a window's edge past the fit
 * does not end the look halfway; the sizes follow the live window.
 */

import { useEffect, useState } from 'react';
import { useViewportSize, type ViewportSize } from '../../hooks/useViewportSize';
import { PHONE_MAX, composedFit, composedNext, d1Metrics, day1Layout, type ComposedGroup, type ComposedState, type Day1Layout } from './day1Layout';
import type { TileStyle } from './tileStyle';

/** How long a resize must rest before the latch weighs it, in ms. */
export const SETTLE_MS = 150;

/** The latch per workspace, for the session. */
const latches = new Map<string, ComposedState>();

/** A latch that has not decided yet. */
const FRESH: ComposedState = { latch: null };

/**
 * The window's size once a resize has rested.
 *
 * @param live - The live size.
 * @returns The last size that held for {@link SETTLE_MS}.
 */
function useSettledSize(live: ViewportSize): ViewportSize {
	const [settled, setSettled] = useState(live);
	const changed = settled.w !== live.w || settled.h !== live.h;
	useEffect(() => {
		if (!changed) return;
		const id = setTimeout(() => setSettled(live), SETTLE_MS);
		return () => clearTimeout(id);
	}, [changed, live]);
	return settled;
}

/**
 * Whether the Desktop shows the Day 1 look, and how.
 *
 * @param i - The workspace, the person's groups, how many apps, whether the
 *   Desktop is frozen (being edited, searched or dragged in), whether the
 *   host opted in, whether the plan box is open, and the tile style.
 * @returns `composed` and, while it is on, the layout to draw.
 */
export function useComposed(i: { workspaceId: string; groups: readonly ComposedGroup[]; n: number; frozen: boolean; enabled: boolean; planOpen: boolean; style: TileStyle }): { composed: boolean; layout: Day1Layout | null } {
	const live = useViewportSize();
	const settled = useSettledSize(live);
	if (!i.enabled) return { composed: false, layout: null };

	const phone = settled.w <= PHONE_MAX;
	const before = latches.get(i.workspaceId) ?? FRESH;
	const fit = composedFit(settled.w, d1Metrics(settled.w, settled.h));
	// Pure and idempotent, so running it again on a repeated render changes nothing
	const next = composedNext(before, { groups: i.groups, fit, frozen: i.frozen, phone });
	if (next !== before) latches.set(i.workspaceId, next);

	const composed = !phone && next.latch === true && i.n > 0;
	return {
		composed,
		layout: composed ? day1Layout({ w: live.w, h: live.h, n: i.n, planOpen: i.planOpen, style: i.style }) : null,
	};
}

/**
 * Forgets every latch (tests only: each starts a fresh session).
 */
export function resetComposedLatches(): void {
	latches.clear();
}
