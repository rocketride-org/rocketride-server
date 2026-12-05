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

// =============================================================================
// PIN EDITS — the strip's writes, applied to the list as stored
// =============================================================================
//
// The strip's list lives in a mirrored prefs bag that is EMPTY until its
// first snapshot lands, whatever the workspace file holds. A write computed
// from that empty bag would replace the stored list (and drop the default
// Playground with it), so an edit made before the bag has loaded waits for
// the snapshot and is then applied to the list as stored, never to the
// empty one. Pure: the bag is handed in, so node:test drives it.
// =============================================================================

import { BUILTIN_PIN_PREFIX, DEV_TOOL_PINS_KEY, hasDevToolPins, readDevToolPins } from 'shell/src/workspace/devToolPins';

/** One change to the strip: the list to store, given the list as it stands; null stores nothing. */
export type PinsEdit = (list: readonly string[]) => string[] | null;

/** The bag holding the strip's list, as an edit sees it. */
export interface PinsBag {
	/** Whether its first snapshot has landed. */
	loaded: boolean;
	/** Settles once it has (it never rejects). */
	ready: Promise<void>;
	/** The list as stored, or the default while the workspace has none; read when the edit applies. */
	read: () => string[];
	/** Stores a new list. */
	write: (next: string[]) => void;
}

/**
 * Pins a tool at the end of the strip.
 *
 * @param appId - The tool's app id.
 * @param builtins - This host's builtin pin ids, in registration order.
 * @returns The edit (no change when the tool is already pinned).
 */
export function pinEdit(appId: string, builtins: readonly string[]): PinsEdit {
	return (list) => {
		// step: a tool already pinned leaves the list as it is
		if (list.includes(appId)) return null;
		// step: an EMPTY stored list means every builtin shows, but a list that exists is the
		// enablement allowlist, so the first pin materialises the builtins before the tool
		// (appending to the empty list would hide every builtin tab)
		const base = list.length === 0 ? builtins : list;
		return [...base, appId];
	};
}

/**
 * Unpins a tool: the strip only, never a desktop verb.
 *
 * @param appId - The tool's app id.
 * @returns The edit.
 */
export function unpinEdit(appId: string): PinsEdit {
	return (list) => list.filter((id) => id !== appId);
}

/**
 * A one-time migration that puts a builtin back on a stored strip: a list stored while the builtin
 * was off lacks it (shared/tools/agent/enabled.ts). It goes in before the first builtin. The bag's
 * `marker` records the run even when nothing was missing, so a builtin removed later stays out.
 *
 * @param prefs - The strip's bag, loaded.
 * @param pinId - The builtin's pin id.
 * @param marker - The bag key that records the run.
 * @returns The keys to write, or null once it has run.
 */
export function restorePinOnce(prefs: Record<string, unknown>, pinId: string, marker: string): Record<string, unknown> | null {
	if (prefs[marker] === true) return null;
	const list = readDevToolPins(prefs);
	if (!hasDevToolPins(prefs) || list.includes(pinId)) return { [marker]: true };
	const at = list.findIndex((id) => id.startsWith(BUILTIN_PIN_PREFIX));
	const next = at < 0 ? [pinId, ...list] : [...list.slice(0, at), pinId, ...list.slice(at)];
	return { [DEV_TOOL_PINS_KEY]: next, [marker]: true };
}

/**
 * Applies one edit to the bag's list: at once when the bag has loaded, else
 * once its snapshot lands, to the list read then.
 *
 * @param bag - The bag holding the list.
 * @param edit - The change.
 */
export function applyPinsEdit(bag: PinsBag, edit: PinsEdit): void {
	/** Reads the list as it stands now, edits it, and stores the result. */
	const run = (): void => {
		const next = edit(bag.read());
		if (next) bag.write(next);
	};
	// step: a loaded bag holds the stored list, so the edit applies now, as the click that made it
	if (bag.loaded) {
		run();
		return;
	}
	// step: an unloaded bag is empty whatever the workspace holds: the edit waits for the snapshot
	void bag.ready.then(run);
}
