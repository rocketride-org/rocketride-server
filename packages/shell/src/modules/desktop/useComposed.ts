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
 * does not flip the look halfway; the sizes follow the live window. The
 * window never ends the latch: too narrow for the apps draws the usual grid,
 * and Day 1 comes back once it is wide enough again. While the
 * Desktop is frozen the block never gets narrower than it was, so a drop into
 * a new group does not squeeze it.
 */

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ViewportSize } from '../../hooks/useViewportSize';
import { PHONE_MAX, composedFit, composedNext, composedShows, d1Metrics, day1Layout, type ComposedGroup, type ComposedState, type Day1Layout } from './day1Layout';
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
	// Pure, and gives back the same state when nothing changed, so a repeated render changes nothing
	const next = composedNext(before, { groups: i.groups, frozen: i.frozen, phone, firstDay: firstDays.has(i.workspaceId) });
	if (next !== before) latches.set(i.workspaceId, next);

	// The window is weighed here, not in the latch, with the count from before a freeze so a drop does not flip it
	const fit = composedFit(settled.w, d1Metrics(settled.w, settled.h));
	const composed = i.n > 0 && composedShows(next, { n: i.frozen ? held.current : i.n, fit, phone });
	const n = i.frozen ? Math.max(i.n, held.current) : i.n;
	return {
		composed,
		layout: composed ? day1Layout({ w: live.w, h: live.h, n, planOpen: i.planOpen, style: i.style }) : null,
	};
}

/**
 * Whether the Desktop is drawn in the Day 1 look now and these groups would
 * end it (an add made on another page): it then comes back as it was, without
 * the new apps, and makes the change once it has settled in.
 *
 * @param i - The workspace, the window size, the groups with the new apps and how many apps were drawn before them.
 * @returns True when the new apps end the Day 1 look.
 */
export function endsDay1(i: { workspaceId: string; size: ViewportSize; groups: readonly ComposedGroup[]; n: number }): boolean {
	const before = latches.get(i.workspaceId) ?? null;
	if (!before?.on || i.size.w <= PHONE_MAX) return false;
	// Not drawn at this width: there is no Day 1 look to end, so nothing is held back
	if (!composedShows(before, { n: i.n, fit: composedFit(i.size.w, d1Metrics(i.size.w, i.size.h)), phone: false })) return false;
	return !composedNext(before, { groups: i.groups, frozen: false, phone: false })?.on;
}

/** The apps each workspace's Desktop drew last, for the session (absent: not drawn yet). */
const drawnApps = new Map<string, Set<string>>();

/** How long an empty Desktop waits before it counts as drawn (its apps may still be on their way), in ms. */
const EMPTY_SEEN_MS = 1500;

/**
 * The apps arriving on the Desktop: on it now and not when it last drew in
 * this workspace (an add here or on another page, a team's app). Nothing
 * arrives the first time a workspace's Desktop draws. An arrival keeps its
 * mark for `holdMs`, so its landing plays through later renders.
 *
 * @param workspaceId - The workspace.
 * @param ids - The apps on the Desktop now.
 * @param holdMs - How long an arrival keeps its mark.
 * @returns Whether an app is arriving, and the apps that were arriving when the Desktop mounted.
 */
export function useArrivals(workspaceId: string, ids: readonly string[], holdMs: number): { arriving: (id: string) => boolean; atMount: readonly string[] } {
	const landing = useRef(new Set<string>());
	const before = drawnApps.get(workspaceId);
	const fresh = before ? ids.filter((id) => !before.has(id)) : [];
	const atMount = useRef<readonly string[] | null>(null);
	if (atMount.current === null) atMount.current = fresh;
	const key = ids.join('\n');

	useLayoutEffect(() => {
		const marks = landing.current;
		const timers = fresh.map((id) => {
			marks.add(id);
			return setTimeout(() => marks.delete(id), holdMs);
		});
		if (ids.length > 0 || drawnApps.has(workspaceId)) {
			drawnApps.set(workspaceId, new Set(ids));
			return;
		}
		// An empty Desktop counts as drawn once it has stayed empty for a moment
		const wait = setTimeout(() => drawnApps.has(workspaceId) || drawnApps.set(workspaceId, new Set()), EMPTY_SEEN_MS);
		return () => {
			clearTimeout(wait);
			timers.forEach(clearTimeout);
		};
		// The ids are compared by value (key), and fresh follows from them
	}, [workspaceId, key]);

	return { arriving: (id) => landing.current.has(id) || fresh.includes(id), atMount: atMount.current };
}

/**
 * Forgets every latch (tests only: each starts a fresh session).
 */
export function resetComposedLatches(): void {
	latches.clear();
	firstDays.clear();
	drawnApps.clear();
}
