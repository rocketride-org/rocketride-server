// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TabControl helpers kept out of the component body: the overflow fit, and
 * the focus moves a re-render must finish (arrowing onto a tab that only
 * shows once it is active, and closing the focused tab).
 */

import { RefObject, useEffect, useLayoutEffect, useRef } from 'react';

/** Gap between tabs, in px (the strip's and the tablist's `gap`). */
export const TAB_GAP = 2;

/** Width reserved for the overflow chevron, in px. */
export const CHEVRON_WIDTH = 24;

/**
 * Picks the tabs that show in a strip `avail` px wide. When they all fit,
 * all show. Otherwise the leading tabs that fit beside the chevron show, and
 * an active tab past them takes the place of as many as it needs, so the
 * active tab (and its close button) never hides in the overflow menu. At
 * least one tab always shows.
 *
 * @param widths - Measured width of each tab, in order.
 * @param avail - Width the tabs may use, in px.
 * @param activeIndex - Index of the active tab, or -1 for none.
 * @returns The indices of the visible tabs, ascending.
 */
export function fitTabs(widths: number[], avail: number, activeIndex: number): number[] {
	const all = widths.map((_, i) => i);
	const total = widths.reduce((sum, w, i) => sum + w + (i > 0 ? TAB_GAP : 0), 0);
	if (total <= avail) return all;
	/** How many leading tabs fit in `room`, each after the first adding a gap. */
	const lead = (room: number, end: number, gapFirst: boolean): number => {
		let used = 0;
		let n = 0;
		for (; n < end; n++) {
			used += widths[n] + (n > 0 || gapFirst ? TAB_GAP : 0);
			if (used > room) break;
		}
		return n;
	};
	const budget = avail - CHEVRON_WIDTH;
	const fit = lead(budget, widths.length, false);
	if (activeIndex < 0 || activeIndex < fit) return all.slice(0, Math.max(fit, 1));
	// Each kept leading tab is followed by a gap before the active one.
	return [...all.slice(0, lead(budget - widths[activeIndex], activeIndex, true)), activeIndex];
}

/**
 * Finishes TabControl's focus moves after the host re-renders. `focusTab`
 * focuses a tab now and again after the next render, because a tab in the
 * overflow only shows once the host has made it active. `markClosing`
 * notes a close: once the entry set changes, focus goes back to the
 * strip's tab stop, or to the add button when no tab is left, unless the
 * host moved focus itself.
 *
 * @param entryIds - Ids of the entries, in order.
 * @param entriesKey - Key of the entry set; changes when entries are added or removed.
 * @param activeIndex - Index of the active entry, or -1 for none.
 * @param tabRefs - The rendered tab elements, by index.
 * @param addRef - The add button, when there is one.
 * @returns `focusTab` and `markClosing`.
 */
export function useTabFocus(
	entryIds: string[],
	entriesKey: string,
	activeIndex: number,
	tabRefs: RefObject<(HTMLElement | null)[]>,
	addRef: RefObject<HTMLElement | null>
): { focusTab: (index: number) => void; markClosing: () => void } {
	const pendingRef = useRef<string | null>(null);
	const closingRef = useRef(false);

	useLayoutEffect(() => {
		const id = pendingRef.current;
		if (id === null) return;
		pendingRef.current = null;
		const tabs = tabRefs.current ?? [];
		const el = tabs[entryIds.indexOf(id)];
		const from = document.activeElement;
		// Only while focus is still on a tab (or dropped with a hidden one).
		if (el && el !== from && (!from || from === document.body || tabs.includes(from as HTMLElement))) el.focus();
	});

	useEffect(() => {
		if (!closingRef.current) return;
		closingRef.current = false;
		if (document.activeElement && document.activeElement !== document.body) return;
		(tabRefs.current?.[Math.max(activeIndex, 0)] ?? addRef.current)?.focus();
		// eslint-disable-next-line react-hooks/exhaustive-deps -- runs when the entry SET changes
	}, [entriesKey]);

	return {
		focusTab: (index) => {
			pendingRef.current = entryIds[index] ?? null;
			tabRefs.current?.[index]?.focus();
		},
		markClosing: () => {
			closingRef.current = true;
		},
	};
}
