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
// FIRST USE — what a workspace remembers about being used for the first time
// =============================================================================
//
// One record in the shell partition of the workspace file (ShellPrefsMap
// `firstUse`): the owner's answer to the desktop's "how will you use
// RocketRide?" question, and one flag per app whose first-run introduction
// (a guided tour, a welcome panel) is done.
//
// Any app reads it through `useFirstUse`: `isFirstUse(appId)` says whether to
// show the introduction, `markUsed(appId)` records that it was shown. The
// shell never marks an app by itself: only the app knows when its
// introduction has actually been seen. Changes made together (in one tick)
// are written as one.
//
// An app whose introduction is a guided tour uses `useAppTour` instead: the
// same record, plus a note to the shell that this app HAS a tour. Every
// account menu then offers "Tour" for it (`useTourMenu`), which shows the
// tour again. An app with a tour never has to add that entry itself.
//
// "Tour" clears the app's own flag and sets `<appId>:replay`. An app whose
// tour depends on more than its own flag (one tour per mode, say) reads that
// key to know the menu asked, even when its own flag was never set, and
// clears it with `resetUsed` once the tour has been shown.

import { useCallback, useEffect, useMemo, useSyncExternalStore } from 'react';
import { ConnectionManager } from '../../connection/connection';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { realmPrefsHub, typedPrefs } from './prefsStore';
import { usePref } from './usePref';
import type { FirstUseRecord, ShellPrefsMap, TypedPrefsStore } from './prefsStore';
import { useOptionalWorkspace } from './WorkspaceContext';

// =============================================================================
// TYPES
// =============================================================================

/** How the workspace's owner said they use RocketRide. */
export type FirstUseMode = NonNullable<FirstUseRecord['mode']>;

/** What {@link useFirstUse} returns. */
export interface IFirstUse {
	/**
	 * True once the workspace file has been read. Until then every answer
	 * below is unknown, and a first-run introduction must not be shown: a
	 * returning user would see it flash before their record arrives.
	 */
	ready: boolean;
	/** The first-use answer, or undefined while it has not been given. */
	mode: FirstUseMode | undefined;
	/** Records the first-use answer. */
	setMode: (mode: FirstUseMode) => void;
	/** True when the app's first-run introduction has not been shown yet. */
	isFirstUse: (appId: string) => boolean;
	/** Records that the app's first-run introduction was finished or skipped. */
	markUsed: (appId: string) => void;
	/** Forgets that the app's introduction was seen, so it shows again. */
	resetUsed: (appId: string) => void;
}

/** What {@link useAppTour} returns. */
export interface IAppTour {
	/** True while the app's tour should be on screen. */
	open: boolean;
	/** Call when the tour ends, finished or skipped. */
	close: () => void;
}

/** What {@link useTourMenu} returns. */
export interface ITourMenu {
	/** True when the app on screen has a tour to show. */
	available: boolean;
	/** Shows that tour again. */
	replay: () => void;
}

// =============================================================================
// TOUR REGISTRY — which apps on this page have a tour mounted
// =============================================================================
//
// One per realm, like the prefs hub: the app that owns a tour and the menu
// that offers it are different components, often in different bundles.

/** How many mounted tours each app has (an app can mount its tour in more than one place). */
const mountedTours = new Map<string, number>();
const tourListeners = new Set<() => void>();
/** Bumped on every change: the snapshot useSyncExternalStore compares. */
let tourVersion = 0;

/**
 * Notes that an app's tour is mounted.
 *
 * @param appId - The app.
 * @returns The function that takes the note back.
 */
function registerTour(appId: string): () => void {
	const change = (by: number): void => {
		const count = (mountedTours.get(appId) ?? 0) + by;
		if (count > 0) mountedTours.set(appId, count);
		else mountedTours.delete(appId);
		tourVersion += 1;
		tourListeners.forEach((cb) => cb());
	};
	change(1);
	return () => change(-1);
}

/** Subscribes to registry changes (useSyncExternalStore's subscribe). */
function subscribeTours(cb: () => void): () => void {
	tourListeners.add(cb);
	return () => {
		tourListeners.delete(cb);
	};
}

// =============================================================================
// WRITES — one per tick
// =============================================================================
//
// A caller often changes several flags at once (a tour that closes sets its
// own flag and clears the menu's replay key). Each prefs write comes back from
// the workspace manager as its own snapshot, and every snapshot replaces the
// realm's copy, so separate writes would show each in-between record again: a
// tour already closed would read as due. The writes of one tick, from any
// component, are therefore merged and sent as ONE write at the end of the
// tick. They reach the realm's copy before anything renders, and before any
// timer or snapshot from the manager can run.

/** Per store: the changes asked for in this tick and not yet written. */
const pendingWrites = new WeakMap<TypedPrefsStore<ShellPrefsMap>, FirstUseRecord>();

/**
 * Merges a change into the first-use record. Changes made in the same tick
 * are written together, once, at the end of it, over the store's record as
 * it is then; a later change to the same key wins.
 *
 * @param prefs - The shell partition's store.
 * @param patch - The keys to change.
 */
export function writeFirstUse(prefs: TypedPrefsStore<ShellPrefsMap>, patch: FirstUseRecord): void {
	const pending = pendingWrites.get(prefs);
	pendingWrites.set(prefs, { ...pending, ...patch });
	if (pending) return;
	queueMicrotask(() => {
		const changes = pendingWrites.get(prefs);
		// step: forget the batch before writing, so a change asked for during the write starts a new one
		pendingWrites.delete(prefs);
		if (changes) prefs.set('firstUse', { ...(prefs.get('firstUse') ?? {}), ...changes });
	});
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * The workspace's first-use record, live.
 *
 * Outside a workspace (a host with no `WorkspaceProvider`, or before sign-in)
 * `ready` stays false, so callers show no introduction there.
 *
 * @returns The record's readers and writers.
 */
export function useFirstUse(): IFirstUse {
	const workspace = useOptionalWorkspace();
	// The shell partition's store, through the realm's one prefs hub.
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const record = usePref(prefs, 'firstUse');
	const ready = !!workspace?.loaded;

	// Every write goes through writeFirstUse: the changes of one tick, from
	// this component or any other, reach the workspace as one record.
	const write = useCallback((patch: FirstUseRecord) => writeFirstUse(prefs, patch), [prefs]);
	const setMode = useCallback((mode: FirstUseMode) => write({ mode }), [write]);
	const markUsed = useCallback((appId: string) => write({ [appId]: true }), [write]);
	const resetUsed = useCallback((appId: string) => write({ [appId]: false }), [write]);
	const isFirstUse = useCallback((appId: string) => record?.[appId] !== true, [record]);

	const mode = record?.mode;
	return useMemo(() => ({ ready, mode, setMode, isFirstUse, markUsed, resetUsed }), [ready, mode, setMode, isFirstUse, markUsed, resetUsed]);
}

/**
 * An app's guided tour: when to show it, and how to end it.
 *
 * Mounting this is also what puts "Tour" in the account menus for the app,
 * so it is called wherever the tour itself is rendered.
 *
 * @param appId - The app the tour belongs to; '' while it is not known yet.
 * @param hold - True while something must come before the tour (a question
 *   still to be answered): the tour stays closed, but the app still has one.
 * @returns Whether the tour is open, and the function that closes it.
 */
export function useAppTour(appId: string, hold = false): IAppTour {
	const { ready, isFirstUse, markUsed } = useFirstUse();
	useEffect(() => (appId ? registerTour(appId) : undefined), [appId]);
	const close = useCallback(() => markUsed(appId), [markUsed, appId]);
	return { open: ready && !!appId && !hold && isFirstUse(appId), close };
}

/**
 * The "Tour" entry of an account menu, for the app on screen.
 *
 * @returns Whether that app has a tour, and the function that shows it again.
 */
export function useTourMenu(): ITourMenu {
	const activeAppId = useOptionalWorkspace()?.activeAppId ?? '';
	const { ready, markUsed, resetUsed } = useFirstUse();
	useSyncExternalStore(subscribeTours, () => tourVersion);
	const replay = useCallback(() => {
		resetUsed(activeAppId);
		markUsed(`${activeAppId}:replay`);
	}, [markUsed, resetUsed, activeAppId]);
	return { available: ready && mountedTours.has(activeAppId), replay };
}
