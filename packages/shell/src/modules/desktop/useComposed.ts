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
 * does not end the look halfway; the sizes follow the live window. While the
 * Desktop is frozen the block never gets narrower than it was, so a drop into
 * a new group does not squeeze it.
 */

import { useEffect, useRef, useState } from 'react';
import type { ViewportSize } from '../../hooks/useViewportSize';
import { PHONE_MAX, composedFit, composedNext, d1Metrics, day1Layout, type ComposedGroup, type ComposedState, type Day1Layout } from './day1Layout';
import type { TileStyle } from './tileStyle';

/** How long a resize must rest before the latch weighs it, in ms. */
const SETTLE_MS = 150;

/** The latch per workspace, for the session. */
const latches = new Map<string, ComposedState>();

/** The workspaces whose first-use answer was given this session. */
const firstDays = new Set<string>();

/**
 * Marks a workspace's first day: its first-use answer was just given, so the
 * starter apps it adds may start Day 1 with as many as fit.
 *
 * @param workspaceId - The workspace.
 */
export function markFirstDay(workspaceId: string): void {
	firstDays.add(workspaceId);
}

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
 * @param i - The workspace, the live window size, the person's groups with
 *   their app counts (the first is the built-in group), the most apps one
 *   drawn group holds, whether the Desktop is frozen (edited, searched or
 *   dragged in), whether the host opted in, whether the plan box is open,
 *   and the tile style.
 * @returns `composed` and, while it is on, the layout to draw.
 */
export function useComposed(i: { workspaceId: string; live: ViewportSize; groups: readonly ComposedGroup[]; n: number; frozen: boolean; enabled: boolean; planOpen: boolean; style: TileStyle }): { composed: boolean; layout: Day1Layout | null } {
	const { live } = i;
	const settled = useSettledSize(live);
	// The widest group when the freeze began, held until it ends
	const held = useRef(0);
	const last = useRef(0);
	if (!i.frozen) {
		held.current = 0;
		last.current = i.n;
	} else if (!held.current) held.current = last.current || i.n;
	if (!i.enabled) return { composed: false, layout: null };

	const phone = settled.w <= PHONE_MAX;
	const before = latches.get(i.workspaceId) ?? null;
	const fit = composedFit(settled.w, d1Metrics(settled.w, settled.h));
	// Pure, and gives back the same state when nothing changed, so a repeated render changes nothing
	const next = composedNext(before, { groups: i.groups, fit, frozen: i.frozen, phone, firstDay: firstDays.has(i.workspaceId) });
	if (next !== before) latches.set(i.workspaceId, next);

	const composed = !phone && !!next?.on && i.n > 0;
	const n = i.frozen ? Math.max(i.n, held.current) : i.n;
	return {
		composed,
		layout: composed ? day1Layout({ w: live.w, h: live.h, n, planOpen: i.planOpen, style: i.style }) : null,
	};
}

/**
 * Forgets every latch (tests only: each starts a fresh session).
 */
export function resetComposedLatches(): void {
	latches.clear();
	firstDays.clear();
}
