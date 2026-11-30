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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// DEV TOOL PINS — the ONE toolbar list, for every host and every chrome
// =============================================================================
//
// One ordered array in the APP's prefs partition (its own workspace file,
// so it follows the person across browsers and machines — never
// localStorage, which is per-browser and silently diverges from the file
// everything else is read from, and never global.json, which is for what
// the SHELL is rather than for what an app's toolbar holds).
//
// The list is BOTH facts at once:
//
//   - the ORDER of the toolbar buttons, top to bottom, and
//   - WHICH dev tools exist for this person — so it is also the map of what
//     actually needs loading (the store entries; builtins are in the bundle).
//
// It replaced two keys that disagreed: `devToolPins` held the tool set,
// `sidebarTabOrder` held the strip order, and the workbench rail kept a
// THIRD order of its own in localStorage. Three writers, one concept.
//
//   [ "builtin.toolStore", "rocketride.sql", "builtin.apps", … ]
//
// `builtin.<id>` names something the host bundle already carries (a builtin
// tool, or a chrome container like Explorer); a bare id names a store tool
// by its app id. Builtin ids keep their declared casing — the container id
// round-trips exactly rather than being lowercased and guessed back.
//
// An id no chrome declares is kept, not dropped: a tool the server has not
// listed yet (or a container another app owns) must survive a reorder here
// and reappear where it was.
//
// A workspace with NO list (the key absent, not an empty list) has never had
// a tool installed, removed or moved, and reads as today's default with the
// default store tools (the Playground) added where a first install would put
// them: after the host's builtins (readDevToolPinsOrDefault). The first write
// stores that list, and from then on the stored list is the whole truth, so a
// removed Playground stays out even when the list left is empty. A default
// store tool the server does not list this session shows nothing, as any
// unlisted pin; its id waits in the list.
//
// LEAF MODULE — no imports. The VS Code EXTENSION HOST program compiles this
// too (DevToolStore), and that program has neither the DOM lib nor React, so
// nothing here may reach the shell's barrel. The realm-facing hook lives in
// useDevToolPins.ts beside it.
// =============================================================================

/**
 * The sidebar chrome's slice of an APP's prefs.
 *
 * App state, not shell settings: global.json carries what the shell itself
 * is (theme, chrome style), while which buttons an app's toolbar shows and
 * which one is selected belong to that app's own workspace file. One app's
 * arrangement has no business reordering another's.
 */
export interface SidebarPrefsMap {
	/** The one ordered toolbar list (see this file's header). */
	devToolPins?: string[];
	/**
	 * The selected sidebar container id — which toolbar button is active.
	 *
	 * SELECTION, not geometry: it cannot flash on boot (the chrome that
	 * reads it cannot mount before the app has declared its containers), so
	 * it belongs in the workspace file rather than in a localStorage hint.
	 */
	sidebarActiveView?: string;
}

/** Prefs key: the one ordered toolbar list. */
export const DEV_TOOL_PINS_KEY = 'devToolPins';

/** Marks an entry the host bundle carries (builtin tool or chrome container). */
export const BUILTIN_PIN_PREFIX = 'builtin.';

/**
 * The store tools a workspace's toolbar holds before anyone has arranged it,
 * by app id as the manifest and the catalog list them (`<developerId>.<slug>`,
 * the platform's developer id being `rocketride`): the Playground, so every
 * new workspace opens an agent from the rail.
 */
export const DEFAULT_STORE_TOOL_PINS: readonly string[] = ['rocketride.playground'];

/**
 * The pin id for a chrome container id.
 *
 * @param containerId - `tool:<appId>` for a store tool, else a builtin id.
 * @returns The pin id.
 */
export function pinIdOf(containerId: string): string {
	return containerId.startsWith('tool:')
		? containerId.slice('tool:'.length)
		: `${BUILTIN_PIN_PREFIX}${containerId}`;
}

/**
 * The chrome container id for a pin id — the inverse of {@link pinIdOf}.
 *
 * @param pinId - A `builtin.<id>` or a store tool's app id.
 * @returns The container id.
 */
export function containerIdOf(pinId: string): string {
	return pinId.startsWith(BUILTIN_PIN_PREFIX)
		? pinId.slice(BUILTIN_PIN_PREFIX.length)
		: `tool:${pinId}`;
}

/**
 * Whether a pin names a STORE tool — the entries that have to be loaded.
 *
 * @param pinId - The pin id.
 * @returns True for a store tool.
 */
export function isStoreToolPin(pinId: string): boolean {
	return !pinId.startsWith(BUILTIN_PIN_PREFIX);
}

/**
 * Reads the list out of a prefs bag, tolerating anything that is not one.
 *
 * @param prefs - A shell-partition prefs snapshot.
 * @returns The pins, or an empty list.
 */
export function readDevToolPins(prefs: Record<string, unknown> | undefined): string[] {
	const raw = prefs?.[DEV_TOOL_PINS_KEY];
	return Array.isArray(raw) ? raw.filter((v): v is string => typeof v === 'string') : [];
}

/**
 * Whether a prefs bag holds a toolbar list at all.
 *
 * ABSENT is not EMPTY: a stored list, even `[]`, is the person's own. A value
 * that is not a list (which no writer produces) reads as no list, as
 * {@link readDevToolPins} reads it as empty.
 *
 * @param prefs - A HYDRATED prefs snapshot: a bag whose partition has not
 *                loaded yet holds no list whatever the file says.
 * @returns True when the bag carries the list.
 */
export function hasDevToolPins(prefs: Record<string, unknown> | undefined): boolean {
	return Array.isArray(prefs?.[DEV_TOOL_PINS_KEY]);
}

/**
 * Reads the list a host shows: the stored one, or, while the workspace has
 * none, today's default with the default store tools added where a first
 * install puts them (the host's builtins first, as that install materialises
 * them, then {@link DEFAULT_STORE_TOOL_PINS}).
 *
 * @param prefs - A HYDRATED prefs snapshot (see {@link hasDevToolPins}).
 * @param builtinPins - This host's builtin pin ids in registration order;
 *                      empty for a host that cannot know them.
 * @returns The pins.
 */
export function readDevToolPinsOrDefault(prefs: Record<string, unknown> | undefined, builtinPins: readonly string[]): string[] {
	return hasDevToolPins(prefs) ? readDevToolPins(prefs) : [...builtinPins, ...DEFAULT_STORE_TOOL_PINS];
}

/** The Dev Tools catalog's pin id: the container both chromes declare as `toolStore`, after which nothing installed sits. */
const TOOL_STORE_PIN = `${BUILTIN_PIN_PREFIX}toolStore`;

/**
 * The first list a chrome writes for a workspace that had none, with the
 * default store tools it read kept in it. A write that folds what the chrome
 * DRAWS (a rail drag) cannot see a default store tool the server does not
 * list this session, so without this it would drop it; a kept one goes
 * before the Dev Tools container, where installed tools sit, else last.
 *
 * @param list - The list the write produced.
 * @returns The list with every default store tool in it.
 */
export function keepDefaultStoreTools(list: readonly string[]): string[] {
	const missing = DEFAULT_STORE_TOOL_PINS.filter((id) => !list.includes(id));
	if (missing.length === 0) return [...list];
	const at = list.indexOf(TOOL_STORE_PIN);
	return at < 0 ? [...list, ...missing] : [...list.slice(0, at), ...missing, ...list.slice(at)];
}

/**
 * The store-tool app ids in the list, in order — what a host must load.
 *
 * @param pins - The pin list.
 * @returns The store tool app ids.
 */
export function storeToolIds(pins: readonly string[]): string[] {
	return pins.filter(isStoreToolPin);
}

/**
 * Orders declared containers by the pin list.
 *
 * The containers the list names take, in its order, the slots the named
 * containers hold in the declared order; a container it does not name keeps
 * its own declared slot. So a list that names only some containers (the
 * builtins and tools a first install writes) leaves the others where they
 * were (Explorer stays first), a list that names them all (a drag writes
 * every container) is the order exactly, and a chrome that grows a new
 * container shows it in its declared place without a re-drag.
 *
 * @param items - The declared containers, in their default order.
 * @param pins - The pin list.
 * @returns The items, ordered.
 */
export function orderByPins<T extends { id: string }>(items: readonly T[], pins: readonly string[]): T[] {
	if (pins.length === 0) return [...items];
	const rank = new Map(pins.map((pinId, i) => [containerIdOf(pinId), i]));
	// The named containers in the list's order, dealt into the named slots
	const named = items.filter((item) => rank.has(item.id)).sort((a, b) => rank.get(a.id)! - rank.get(b.id)!);
	let next = 0;
	return items.map((item) => (rank.has(item.id) ? named[next++]! : item));
}

/**
 * Folds a chrome's new container order back into the full pin list.
 *
 * Only the containers THIS chrome declares were draggable, so every other
 * entry (a store tool the server has not listed, a container belonging to a
 * different app) is preserved at its existing index rather than dropped.
 *
 * @param orderedContainerIds - The chrome's containers, in their new order.
 * @param pins - The current pin list.
 * @returns The list to persist.
 */
export function applyContainerOrder(orderedContainerIds: readonly string[], pins: readonly string[]): string[] {
	const moved = orderedContainerIds.map(pinIdOf);
	const movedSet = new Set(moved);
	const out: string[] = [];
	let next = 0;
	// Walk the existing list, substituting the reordered ids in sequence at
	// the slots they already occupied; untouched entries keep their place.
	for (const pinId of pins) {
		if (movedSet.has(pinId)) {
			const replacement = moved[next++];
			if (replacement !== undefined) out.push(replacement);
			continue;
		}
		out.push(pinId);
	}
	// Anything newly named (a container the list had never seen) appends.
	for (; next < moved.length; next++) {
		const pinId = moved[next]!;
		if (!out.includes(pinId)) out.push(pinId);
	}
	return out;
}
