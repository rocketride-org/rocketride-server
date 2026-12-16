// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// GRAPH — QUERY TABS OF ONE CONNECTION (pure)
// =============================================================================
//
// The tab list QueryView shows above its run surface. A connection holds at
// most MAX_QUERY_TABS and always keeps one. Ids count up and are never reused,
// so a closed tab's text or result cannot come back under a new tab.
// =============================================================================

/** The most query tabs one connection holds. */
export const MAX_QUERY_TABS = 8;

/** One query tab. */
export interface QueryTab {
	id: string;
	label: string;
}

/** The tabs of one connection. */
export interface QueryTabs {
	tabs: QueryTab[];
	activeId: string;
	/** The number the next tab gets. */
	next: number;
}

/** The tabs a connection opens with. */
export const INITIAL_QUERY_TABS: QueryTabs = { tabs: [{ id: 'q1', label: 'Query 1' }], activeId: 'q1', next: 2 };

/**
 * Adds a tab and makes it active.
 *
 * @param state - The tabs now.
 * @returns The new tabs, or `state` itself when it already holds MAX_QUERY_TABS.
 */
export function addQueryTab(state: QueryTabs): QueryTabs {
	if (state.tabs.length >= MAX_QUERY_TABS) return state;
	const tab = { id: `q${state.next}`, label: `Query ${state.next}` };
	return { tabs: [...state.tabs, tab], activeId: tab.id, next: state.next + 1 };
}

/**
 * Closes a tab. When it was active, the tab to its right becomes active, or
 * the one to its left when it was last.
 *
 * @param state - The tabs now.
 * @param id - The tab to close.
 * @returns The new tabs, or `state` itself when `id` is unknown or the only tab.
 */
export function closeQueryTab(state: QueryTabs, id: string): QueryTabs {
	const index = state.tabs.findIndex((tab) => tab.id === id);
	if (index < 0 || state.tabs.length === 1) return state;
	const tabs = state.tabs.filter((tab) => tab.id !== id);
	const activeId = state.activeId === id ? tabs[Math.min(index, tabs.length - 1)].id : state.activeId;
	return { ...state, tabs, activeId };
}
