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
// DEV TOOL PINS — the sidebar's ONE module list, for every host and chrome
// =============================================================================
//
// One ordered array of strings in the APP's prefs partition (its own
// workspace file, so it follows the person across browsers and machines).
// It says which modules the sidebar has and in what order; nothing else
// decides either.
//
//   [ "builtin.explorer", "builtin.agent", "rocketride.sql", "builtin.toolStore" ]
//
// `builtin.<id>` names a module the host bundle carries (a builtin tool, or a
// chrome container such as Files, whose container id is `explorer`); a bare id
// names a catalog module by its app id. An id a host does not draw is kept:
// the two hosts share one list, and a catalog module the server does not list
// this session waits in its place.
//
// ONE reader and ONE writer. {@link readModuleList} answers the list: the
// stored one with Files put at the top and Modules at the bottom when they
// are missing, or {@link DEFAULT_MODULE_LIST} while the list is empty or
// absent. {@link writeModuleList} applies one edit to the list as read and
// stores the result, only once the workspace file has loaded: until then the
// bag reads as empty whatever the file holds, and a write then would replace
// the person's real list. The edits ({@link addModule}, {@link removeModule},
// {@link moveModule}) are pure functions of the list.
//
// LEAF MODULE — no imports. The VS Code EXTENSION HOST program compiles this
// too (DevToolStore), and that program has neither the DOM lib nor React, so
// nothing here may reach the shell's barrel.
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
	/** The one ordered module list (see this file's header). */
	devToolPins?: string[];
	/**
	 * The selected sidebar container id — which toolbar button is active.
	 *
	 * SELECTION, not geometry: it cannot flash on boot (the chrome that
	 * reads it cannot mount before the app has declared its containers), so
	 * it belongs in the workspace file rather than in a localStorage hint.
	 */
	sidebarActiveView?: string;
	/** Ids of the announcements the person closed in this app's sidebar (sidebar-footer/PlanFoot.tsx). */
	dismissedAnnouncements?: string[];
}

/** Prefs key: the one ordered module list. */
export const DEV_TOOL_PINS_KEY = 'devToolPins';

/** Marks an entry the host bundle carries (builtin tool or chrome container). */
export const BUILTIN_PIN_PREFIX = 'builtin.';

/** Files: the Explorer container. A list that lacks it gets it at the top. */
export const FILES_MODULE = `${BUILTIN_PIN_PREFIX}explorer`;

/** Modules: the catalog container (`toolStore`). It cannot be removed, and a list that lacks it gets it at the bottom. */
export const MODULES_MODULE = `${BUILTIN_PIN_PREFIX}toolStore`;

/** The list a workspace gets, and saves, while its list is empty or absent. */
export const DEFAULT_MODULE_LIST: readonly string[] = [
	FILES_MODULE,
	`${BUILTIN_PIN_PREFIX}agent`,
	`${BUILTIN_PIN_PREFIX}apps`,
	`${BUILTIN_PIN_PREFIX}pipelines`,
	`${BUILTIN_PIN_PREFIX}nodes`,
	MODULES_MODULE,
];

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
 * The stored list as it is: its strings, in order, nothing added. Anything
 * that is not a list (which no writer produces) reads as an empty one.
 *
 * @param prefs - The app partition's prefs snapshot.
 * @returns The stored entries.
 */
function storedModuleList(prefs: Record<string, unknown> | undefined): string[] {
	const raw = prefs?.[DEV_TOOL_PINS_KEY];
	return Array.isArray(raw) ? raw.filter((v): v is string => typeof v === 'string') : [];
}

/**
 * A list made whole: each entry once (its first place kept), Files at the top
 * when it is missing and Modules at the bottom when it is missing.
 *
 * @param list - The list.
 * @returns The whole list.
 */
function completeModuleList(list: readonly string[]): string[] {
	const once = list.filter((id, i) => list.indexOf(id) === i);
	const withFiles = once.includes(FILES_MODULE) ? once : [FILES_MODULE, ...once];
	return withFiles.includes(MODULES_MODULE) ? withFiles : [...withFiles, MODULES_MODULE];
}

/**
 * THE reader: the sidebar's module list. While the stored list is empty or
 * absent this is {@link DEFAULT_MODULE_LIST}; otherwise it is the stored list
 * with Files at the top and Modules at the bottom when they are missing.
 * Nothing else is ever added here: a catalog module enters only through
 * {@link addModule}, when the person installs it.
 *
 * @param prefs - The app partition's prefs snapshot. Before the workspace
 *                file has loaded it is empty and reads as the default.
 * @returns The list.
 */
export function readModuleList(prefs: Record<string, unknown> | undefined): string[] {
	const stored = storedModuleList(prefs);
	return stored.length === 0 ? [...DEFAULT_MODULE_LIST] : completeModuleList(stored);
}

/** The prefs bag the writer stores the list in: a realm's PrefsStore satisfies it, and the extension host adapts its WorkspaceStore. */
export interface ModuleListStore {
	/** Settles once the bag holds the workspace file's own values (never rejects). */
	readonly ready: Promise<void>;
	/** The bag's current values. */
	snapshot(): Record<string, unknown>;
	/** Stores one key. */
	set(key: string, value: unknown): void;
}

/** One change to the list: the new list given the list as read, or null for no change. */
export type ModuleListEdit = (list: readonly string[]) => readonly string[] | null;

/**
 * THE writer: applies one edit to the list as read and stores the result,
 * made whole (Files and Modules in it, each entry once). It waits for the
 * workspace file to load and reads the list only then, so an edit made
 * before the load applies to the stored list and never replaces it with one
 * built from the empty bag. Nothing is stored when the result is the list
 * already stored.
 *
 * @param store - The app partition's prefs bag.
 * @param edit - The change.
 * @returns Settles once the edit has been applied.
 */
export function writeModuleList(store: ModuleListStore, edit: ModuleListEdit): Promise<void> {
	return store.ready.then(() => {
		const next = edit(readModuleList(store.snapshot()));
		if (next === null) return;
		const whole = completeModuleList(next);
		const stored = storedModuleList(store.snapshot());
		if (whole.length === stored.length && whole.every((id, i) => id === stored[i])) return;
		store.set(DEV_TOOL_PINS_KEY, whole);
	});
}

/**
 * Saves the list as read: the default while the stored list is empty or
 * absent, Files and Modules put in when they are missing. A host calls it
 * once the workspace is open; it is the writer with no change of its own.
 *
 * @param store - The app partition's prefs bag.
 * @returns Settles once the list has been saved.
 */
export function saveModuleList(store: ModuleListStore): Promise<void> {
	return writeModuleList(store, (list) => list);
}

/**
 * Adds a module at the end of the list: a catalog module the person installs,
 * or a built-in they enable.
 *
 * @param pinId - The module's list entry.
 * @returns The edit (no change when the list holds it already).
 */
export function addModule(pinId: string): ModuleListEdit {
	return (list) => (list.includes(pinId) ? null : [...list, pinId]);
}

/**
 * Removes a module from the list. Modules itself cannot be removed.
 *
 * @param pinId - The module's list entry.
 * @returns The edit (no change for Modules, or a module the list lacks).
 */
export function removeModule(pinId: string): ModuleListEdit {
	return (list) => (pinId === MODULES_MODULE || !list.includes(pinId) ? null : list.filter((id) => id !== pinId));
}

/**
 * Moves one module beside another: a drag on any chrome. Every other entry,
 * a hidden module included, keeps its place.
 *
 * @param pinId - The dragged module's list entry.
 * @param targetId - The entry it was dropped on.
 * @param after - True to land after the target, false before it.
 * @returns The edit (no change when either entry is not in the list).
 */
export function moveModule(pinId: string, targetId: string, after: boolean): ModuleListEdit {
	return (list) => {
		if (pinId === targetId || !list.includes(pinId) || !list.includes(targetId)) return null;
		const rest = list.filter((id) => id !== pinId);
		const at = rest.indexOf(targetId) + (after ? 1 : 0);
		return [...rest.slice(0, at), pinId, ...rest.slice(at)];
	};
}

/**
 * Offers a built-in module that a setting controls (Source Control): the
 * first time its setting shows it, it is added at the end unless the list
 * holds it already. `offeredKey` records that the offer was made, so a
 * module the person removes afterwards is not added again. The record is one
 * true/false fact per such module, kept beside the list; it names no other
 * module and no order.
 *
 * @param store - The app partition's prefs bag.
 * @param pinId - The module's list entry.
 * @param offeredKey - The prefs key that records the offer.
 * @returns Settles once the offer has been made, or found made already.
 */
export function offerModule(store: ModuleListStore, pinId: string, offeredKey: string): Promise<void> {
	return store.ready.then(() => {
		if (store.snapshot()[offeredKey] === true) return undefined;
		store.set(offeredKey, true);
		return writeModuleList(store, addModule(pinId));
	});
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
