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
 * The tabs that show for TabControl's entries: the fit (see fitTabs) with the
 * entry whose id is `activeId` kept in view, or null while every tab shows,
 * on the measure pass (`avail` null) or before the widths match the entries.
 *
 * @param entries - The entries, in order.
 * @param activeId - Id of the active entry.
 * @param widths - Measured width of each tab, in order.
 * @param avail - Width the tabs may use, in px; null on the measure pass.
 * @returns The indices of the visible tabs, or null when all show.
 */
export function visibleTabs(entries: { id: string }[], activeId: string, widths: number[], avail: number | null): Set<number> | null {
	if (avail === null || widths.length !== entries.length) return null;
	return new Set(fitTabs(widths, avail, entries.findIndex((entry) => entry.id === activeId)));
}

/**
 * Key of what the measured tab widths depend on: the entry set, and whether
 * close buttons (which widen each tab's cell) and the add button (which takes
 * room from the tabs) show. TabControl re-measures when it changes.
 *
 * @param entriesKey - Key of the entry set.
 * @param closable - Whether the tabs have close buttons.
 * @param addable - Whether the add button shows.
 * @returns The key.
 */
export function measureKey(entriesKey: string, closable: boolean, addable: boolean): string {
	return `${closable ? 'c' : '-'}${addable ? 'a' : '-'}${entriesKey}`;
}

/** What the focus moves need of an element. */
type Focusable = { focus: () => void };
/** What the focus moves need of the document. */
type FocusDoc = { activeElement: unknown; body: unknown };

/** TabControl's focus moves (see {@link createTabFocus}). */
export interface ITabFocus {
	focusTab: (entryIds: string[], tabs: (Focusable | null)[], index: number) => void;
	markClosing: (id: string) => void;
	afterRender: (entryIds: string[], tabs: (Focusable | null)[], doc: FocusDoc) => void;
	afterEntriesChange: (entryIds: string[], tabs: (Focusable | null)[], activeIndex: number, add: Focusable | null, doc: FocusDoc) => void;
}

/**
 * TabControl's focus moves that a re-render must finish. `focusTab` focuses
 * a tab now and again after the next render (`afterRender`), because a tab
 * in the overflow only shows once the host has made it active.
 * `markClosing` notes a close: once the entry set changes
 * (`afterEntriesChange`) without that entry, focus goes back to the active
 * tab, or to the add button when no tab is left, unless the host moved focus
 * itself. A close the host declined (the entry stays) moves nothing.
 *
 * @returns The focus moves, holding their own pending state.
 */
export function createTabFocus(): ITabFocus {
	let pending: string | null = null;
	let closing: string | null = null;
	return {
		focusTab(entryIds: string[], tabs: (Focusable | null)[], index: number): void {
			pending = entryIds[index] ?? null;
			tabs[index]?.focus();
		},
		markClosing(id: string): void {
			closing = id;
		},
		afterRender(entryIds: string[], tabs: (Focusable | null)[], doc: FocusDoc): void {
			const id = pending;
			if (id === null) return;
			pending = null;
			const el = tabs[entryIds.indexOf(id)];
			const from = doc.activeElement;
			// Only while focus is still on a tab (or dropped with a hidden one).
			if (el && el !== from && (!from || from === doc.body || tabs.includes(from as Focusable))) el.focus();
		},
		afterEntriesChange(entryIds: string[], tabs: (Focusable | null)[], activeIndex: number, add: Focusable | null, doc: FocusDoc): void {
			const id = closing;
			closing = null;
			if (id === null || entryIds.includes(id)) return;
			if (doc.activeElement && doc.activeElement !== doc.body) return;
			(tabs[Math.max(activeIndex, 0)] ?? add)?.focus();
		},
	};
}

/**
 * Runs {@link createTabFocus} for a TabControl: `afterRender` after every
 * render and `afterEntriesChange` when the entry set changes.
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
): { focusTab: (index: number) => void; markClosing: (id: string) => void } {
	const focusRef = useRef<ITabFocus | null>(null);
	if (!focusRef.current) focusRef.current = createTabFocus();
	const focus = focusRef.current;

	useLayoutEffect(() => focus.afterRender(entryIds, tabRefs.current ?? [], document));

	useEffect(() => {
		focus.afterEntriesChange(entryIds, tabRefs.current ?? [], activeIndex, addRef.current, document);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- runs when the entry SET changes
	}, [entriesKey]);

	return { focusTab: (index) => focus.focusTab(entryIds, tabRefs.current ?? [], index), markClosing: focus.markClosing };
}
