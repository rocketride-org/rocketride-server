// MIT License
//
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

/**
 * Settings deep link — `?settings=<section id>` opens Settings at a section.
 *
 * The URL form of `shell:openOverlay { id: 'settings', section }`, for a link
 * from outside the page: a server's `TASK_AUTH_REQUIRED` refusal names one as
 * its `authUrl` (`?appid=rocketride.pipeBuilder&settings=agent-connections:agent:<key>`).
 * The section id is a registry section's or a rich section's, as the
 * overlay's `section` takes it.
 *
 * Two steps, because a sign-in can come between: the shell HOLDS the link at
 * boot (off the address bar, into the tab's sessionStorage), before an
 * auth-required app's OAuth round trip, whose return lands on the origin root
 * without the query; the overlay manager TAKES it once when it mounts. The
 * split is pure, so node:test drives the rules with a stand-in window.
 */

// =============================================================================
// CONSTANTS
// =============================================================================

/** The query parameter that names the section. */
export const SETTINGS_LINK_PARAM = 'settings';

/** The sessionStorage key the held link waits under. */
export const SETTINGS_LINK_KEY = 'rr:settings-link';

// =============================================================================
// TYPES
// =============================================================================

/** A query with its settings link taken out. */
export interface SettingsLinkSplit {
	/** The section the link names, or null when the query has none (or an empty one). */
	section: string | null;
	/** The query without the link ('' when nothing remains, else '?...'); the input itself when it had no link. */
	search: string;
}

/** The parts of a window the link reads and writes. */
export interface SettingsLinkWindow {
	location: { pathname: string; search: string; hash: string };
	history: { state: unknown; replaceState(data: unknown, unused: string, url?: string): void };
	sessionStorage: { getItem(key: string): string | null; setItem(key: string, value: string): void; removeItem(key: string): void };
}

// =============================================================================
// FUNCTIONS
// =============================================================================

/**
 * The section a query names, and the query without it.
 *
 * @param search - A `location.search`.
 * @returns The section and the remaining query.
 */
export function splitSettingsLink(search: string): SettingsLinkSplit {
	// Step 1: no link, nothing to take: the query stays as it was
	const query = new URLSearchParams(search);
	const raw = query.get(SETTINGS_LINK_PARAM);
	if (raw === null) return { section: null, search };

	// Step 2: the link comes out (every copy of it); the rest stays in order
	query.delete(SETTINGS_LINK_PARAM);
	const rest = query.toString();
	const section = raw.trim();
	return { section: section || null, search: rest ? `?${rest}` : '' };
}

/**
 * Moves the address bar's settings link into the tab's sessionStorage, so it
 * survives a sign-in round trip and a reload does not open Settings again.
 * Idempotent: a URL without a link changes nothing.
 *
 * @param win - The window (the page's own by default).
 */
export function holdSettingsLink(win: SettingsLinkWindow = window): void {
	// Step 1: only a URL that carries the link is rewritten
	const { section, search } = splitSettingsLink(win.location.search);
	if (search === win.location.search) return;

	// Step 2: off the address bar, the history state and fragment kept
	try {
		win.history.replaceState({ ...((win.history.state as Record<string, unknown> | null) ?? {}) }, '', win.location.pathname + search + win.location.hash);
	} catch {
		/* history unavailable — the link is still held below */
	}

	// Step 3: held for the overlay manager; an empty link holds nothing
	if (!section) return;
	try {
		win.sessionStorage.setItem(SETTINGS_LINK_KEY, section);
	} catch {
		/* storage unavailable — no deep link this time */
	}
}

/**
 * Takes the held settings link, once: the section Settings opens at, or null.
 * Holds the address bar's link first, so a caller that mounts before the
 * boot hold ran still finds it.
 *
 * @param win - The window (the page's own by default).
 * @returns The section, or null when no link is held.
 */
export function takeSettingsLink(win: SettingsLinkWindow = window): string | null {
	// Step 1: a link still on the address bar is held first
	holdSettingsLink(win);

	// Step 2: the held link, removed as it is read
	try {
		const section = win.sessionStorage.getItem(SETTINGS_LINK_KEY);
		if (section === null) return null;
		win.sessionStorage.removeItem(SETTINGS_LINK_KEY);
		return section || null;
	} catch {
		return null;
	}
}
