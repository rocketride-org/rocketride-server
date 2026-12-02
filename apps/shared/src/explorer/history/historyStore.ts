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
// HISTORY STORE — per-connection run history (App + Sidebar shared state)
// =============================================================================
//
// One store per app, created at module scope, persisted through the shell's
// WORKSPACE preferences (server-side, per user) rather than browser storage —
// history follows the person to another browser. The app names the two
// preference keys, the entry's text field, the entry reader, the bounds and
// the run bus it records from.
//
// WHERE A WRITE LANDS — the constraint that shapes this file:
// `usePrefs().setPref` reaches `useWorkspaceState.updatePrefs`, which patches
// `apps[activeAppIdRef.current].prefs` — the app that is active AT WRITE TIME,
// not the app that asked. A write issued while the app is in the background
// would be filed under whatever app is in the foreground, and the shell
// reloads each app's prefs from disk on every switch, so it would be both
// misfiled and lost.
//
// So the store writes ONLY while a HistoryPrefsBridge is mounted. The shell
// unmounts the whole app subtree when another app takes over, which makes
// "mounted" equivalent to "the app is active". On unmount the pending
// debounced write is DROPPED, not flushed: up to 300 ms of history can be
// lost if the user switches apps immediately after a run, and that is the
// honest trade against writing into another app's preferences.
//
// THE RECORDING SWITCH IS EXEMPT from that trade. Losing a run costs a row;
// losing a switch-OFF costs the user their decision not to have their text
// written down, and they would never know. So `setRecording` writes through
// immediately instead of riding the debounce, and any switch that could not
// be written (no bridge mounted) is remembered in `unsavedRecording` until a
// hydrate can land it.
// =============================================================================

import React, { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { usePrefs } from 'shell';
import type { IPrefsApi } from 'shell';
import type { HistoryEntryBase, HistoryTextField } from './types';
import type { HistoryBag, HistoryLimits } from './trim';
import { DEFAULT_HISTORY_LIMITS, MAX_HISTORY_BAG_CHARS, trimBag, trimHistory } from './trim';
import type { RunListener } from './runEvents';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Delay before a batch of mutations is written to the workspace file (ms). */
const PERSIST_DELAY_MS = 300;

/**
 * How many pre-hydration runs are held while the recording switch is unknown.
 * The queue exists to survive a hydrate, not to accumulate a session's work,
 * and it holds the user's text — so it is bounded like everything else here.
 */
const MAX_PENDING_RUNS = 100;

// =============================================================================
// TYPES
// =============================================================================

/** What an app passes to its history store. */
export interface HistoryStoreOptions<E extends HistoryEntryBase> {
	/** Preference key holding every connection's entries (SQL: `sql.history`). */
	historyKey: string;
	/** Preference key holding the per-connection recording switch (SQL: `sql.historyRecording`). */
	recordingKey: string;
	/** The entry's text field (SQL: `sql`). */
	textField: HistoryTextField<E>;
	/**
	 * Narrows one persisted entry; null drops it.
	 *
	 * @param value - A candidate entry from the preferences bag.
	 * @returns The entry, or null when it cannot be used.
	 */
	readEntry(value: unknown): E | null;
	/** The per-connection bounds (defaults to the approved bounds). */
	limits?: HistoryLimits;
	/** The whole-bag budget in characters of JSON (defaults to 256 KiB). */
	maxBagChars?: number;
	/**
	 * The run bus the store records from, subscribed once at creation.
	 *
	 * @param callback - The store's recorder.
	 * @returns Unsubscribe (never called: the store lives as long as the app).
	 */
	subscribeRuns(callback: RunListener<E>): () => void;
}

/** One app's history store. */
export interface IHistoryStore<E extends HistoryEntryBase> {
	/** Attach the shell's preference accessor (ref-counted); returns detach. */
	attachPrefs(api: IPrefsApi): () => void;
	/** Forget one entry. */
	removeEntry(key: string, id: string): void;
	/** Flip one entry's pinned state. */
	togglePin(key: string, id: string): void;
	/** Set (or clear, with '') one entry's note. */
	setNote(key: string, id: string, note: string): void;
	/** Forget every entry for one connection, pinned entries included. */
	clearForKey(key: string): void;
	/** Turn recording on or off for one connection (written through at once). */
	setRecording(key: string, on: boolean): void;
	/** React hook: one connection's entries, newest first. */
	useHistory(key: string): E[];
	/** React hook: one connection's recording switch (default on). */
	useRecording(key: string): boolean;
	/** Null-rendering component that mounts the store's prefs access. */
	HistoryPrefsBridge: React.FC;
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates one app's history store and subscribes it to the app's run bus.
 *
 * @param options - The keys, the text field, the reader, the bounds and the run bus.
 * @returns The store.
 */
export function createHistoryStore<E extends HistoryEntryBase>(options: HistoryStoreOptions<E>): IHistoryStore<E> {
	const { historyKey, recordingKey, textField, readEntry } = options;
	const limits = options.limits ?? DEFAULT_HISTORY_LIMITS;
	const maxBagChars = options.maxBagChars ?? MAX_HISTORY_BAG_CHARS;

	/** Shared empty list, so an unknown connection keeps a stable snapshot. */
	const NO_ENTRIES: E[] = [];

	// ── STATE ────────────────────────────────────────────────────────────────

	let bag: HistoryBag<E> = {};
	let recording: Record<string, boolean> = {};
	let hydrated = false;

	/**
	 * Recording switches flipped since the last successful write. These are
	 * the ONLY overrides allowed to outrank the stored flags at hydration.
	 *
	 * Keeping the whole of `recording` as an override instead would make every
	 * hydrate prefer a value that may be arbitrarily old: a flag that has
	 * already reached disk is re-read from disk, so a second copy of it in
	 * memory can only ever be stale — and a stale `true` surviving a detach
	 * would turn recording back on for a connection the workspace file says
	 * is off.
	 */
	let unsavedRecording: Record<string, boolean> = {};

	/**
	 * Runs that finished before the recording switch could be read. Holding
	 * them here rather than in `bag` is what keeps a user who turned recording
	 * OFF from having their text persisted: until hydrate, a stored `false` is
	 * indistinguishable from "never set", and the default is on.
	 */
	let pendingRuns: { key: string; entry: E }[] = [];

	let prefs: IPrefsApi | null = null;
	let bridgeCount = 0;
	let persistTimer: ReturnType<typeof setTimeout> | null = null;

	const listeners = new Set<() => void>();

	/** Notify every subscribed component that the store changed. */
	const notify = (): void => {
		listeners.forEach((listener) => listener());
	};

	// ── HYDRATION AND PERSISTENCE ────────────────────────────────────────────

	/**
	 * Read both preference keys into memory, MERGING anything already
	 * recorded.
	 *
	 * Entries recorded during an earlier attach are in memory only once the
	 * last bridge detaches. Replacing the bag wholesale would throw them away
	 * at the moment persistence became possible, which is the one moment they
	 * could have been saved — so the in-memory entry wins on a shared id and
	 * the two lists are merged by age. Unknown connections read as empty.
	 *
	 * Runs that finished while the recording switch was unknown are decided
	 * at the END of this function, once the stored flags are in hand.
	 */
	const hydrate = (): void => {
		const rawBag = prefs?.getPref(historyKey);
		const next: HistoryBag<E> = {};
		if (rawBag && typeof rawBag === 'object') {
			for (const [key, value] of Object.entries(rawBag as Record<string, unknown>)) {
				if (!Array.isArray(value)) continue;
				const entries = value.map(readEntry).filter((entry): entry is E => entry !== null);
				if (entries.length > 0) next[key] = trimHistory(entries, textField, limits);
			}
		}

		const pendingKeys = Object.keys(bag);
		for (const key of pendingKeys) {
			const pending = bag[key] ?? [];
			const stored = next[key] ?? [];
			const known = new Set(pending.map((entry) => entry.id));
			const merged = [...pending, ...stored.filter((entry) => !known.has(entry.id))]
				.sort((a, b) => b.at - a.at);
			next[key] = trimHistory(merged, textField, limits);
		}
		bag = next;

		const rawRecording = prefs?.getPref(recordingKey);
		const flags: Record<string, boolean> = {};
		if (rawRecording && typeof rawRecording === 'object') {
			for (const [key, value] of Object.entries(rawRecording as Record<string, unknown>)) {
				if (typeof value === 'boolean') flags[key] = value;
			}
		}
		// A switch flipped before the bridge mounted outranks the stored one —
		// but only while it is still UNSAVED. Rebuilding from the stored flags
		// rather than layering onto the previous in-memory map is what keeps a
		// value from an earlier attach from outliving the file it came from.
		recording = { ...flags, ...unsavedRecording };

		hydrated = true;

		// Runs held back while the switch was unknown are recorded (or dropped)
		// now, oldest first so the newest still ends up at the top of the list.
		const queued = pendingRuns;
		pendingRuns = [];
		for (const run of queued) recordRun(run.key, run.entry);

		notify();
		// Anything that was waiting in memory now has somewhere to go — entries
		// recorded before the bridge mounted, and switches flipped before it did.
		if (pendingKeys.length > 0 || Object.keys(unsavedRecording).length > 0) schedulePersist();
	};

	/** Write both preference keys now, applying the whole-bag budget first. */
	const flush = (): void => {
		persistTimer = null;
		if (!prefs) return;
		const trimmed = trimBag(bag, maxBagChars);
		// Only re-notify when the budget actually dropped something.
		const changed = JSON.stringify(trimmed) !== JSON.stringify(bag);
		bag = trimmed;
		prefs.setPref(historyKey, bag);
		prefs.setPref(recordingKey, recording);
		// The switches are on disk now, so nothing in memory outranks them.
		unsavedRecording = {};
		if (changed) notify();
	};

	/**
	 * Queue a write. The first mutation starts the clock and later ones ride
	 * the same write, so a burst of runs cannot postpone persistence
	 * indefinitely.
	 */
	const schedulePersist = (): void => {
		if (!prefs || persistTimer !== null) return;
		persistTimer = setTimeout(flush, PERSIST_DELAY_MS);
	};

	/**
	 * Write both preference keys NOW, cancelling any batch already in flight.
	 *
	 * A no-op when no bridge is mounted — `flush` refuses to write without an
	 * accessor, which is the rule this whole file is built around. The caller
	 * is responsible for keeping the unwritten intent (see `unsavedRecording`).
	 */
	const persistNow = (): void => {
		if (persistTimer !== null) {
			clearTimeout(persistTimer);
			persistTimer = null;
		}
		flush();
	};

	/**
	 * Attach the shell's preference accessor and hydrate from it.
	 *
	 * Attachment is reference-counted so more than one bridge may be mounted
	 * (the connection workbench keeps one alive; the History drawer mounts
	 * its own). The LAST detach drops any pending write and forgets the
	 * accessor — see this file's header for why a background write must
	 * never happen.
	 *
	 * Exposed because it is the store's real seam onto the shell:
	 * HistoryPrefsBridge is a null-rendering wrapper around this call, and
	 * the persistence rules worth testing (what a hydrate trusts, what a
	 * detach drops) live here rather than in React.
	 *
	 * @param api - The `{ getPref, setPref }` accessor; must be stable.
	 * @returns The detach function.
	 */
	const attachPrefs = (api: IPrefsApi): (() => void) => {
		prefs = api;
		bridgeCount += 1;
		if (!hydrated) hydrate();

		return () => {
			bridgeCount -= 1;
			if (bridgeCount > 0) return;
			if (persistTimer !== null) {
				clearTimeout(persistTimer);
				persistTimer = null;
			}
			prefs = null;
			// The workspace file is the source of truth and is re-read by the
			// shell on every app switch, so the next attach hydrates afresh.
			hydrated = false;
		};
	};

	// ── ACTIONS ──────────────────────────────────────────────────────────────

	/** Replace one connection's entries and schedule a write. */
	const setEntries = (key: string, entries: E[]): void => {
		if (entries.length === 0) {
			if (!(key in bag)) return;
			const next = { ...bag };
			delete next[key];
			bag = next;
		} else {
			bag = { ...bag, [key]: entries };
		}
		notify();
		schedulePersist();
	};

	/**
	 * Record one finished run, unless recording is off for that connection.
	 *
	 * Before hydration the stored switch is UNREADABLE, and `recording[key]`
	 * is simply absent — which reads as the default, on. Recording the run
	 * then would persist the text of a user who turned history off, because
	 * hydrate merges whatever is already in the bag and schedules a write. So
	 * a run that arrives early waits in `pendingRuns` until the switch is
	 * known.
	 */
	const recordRun = (key: string, entry: E): void => {
		if (!hydrated) {
			pendingRuns.push({ key, entry });
			if (pendingRuns.length > MAX_PENDING_RUNS) pendingRuns.shift();
			return;
		}
		if (recording[key] === false) return;
		setEntries(key, trimHistory([entry, ...(bag[key] ?? [])], textField, limits));
	};

	// ── HOOKS ────────────────────────────────────────────────────────────────

	/** Register a store listener; stable, so each component subscribes once. */
	const subscribe = (callback: () => void): (() => void) => {
		listeners.add(callback);
		return () => { listeners.delete(callback); };
	};

	// ── PREFS BRIDGE ─────────────────────────────────────────────────────────

	/**
	 * Mounts the store's access to workspace preferences.
	 *
	 * Renders nothing. Mount it wherever the app is on screen and history
	 * should be kept — SQL Explorer's connection workbench does, and its
	 * History drawer mounts its own so the drawer works even from a query
	 * document whose workbench tab was closed. Multiple mounts are safe.
	 */
	const HistoryPrefsBridge: React.FC = () => {
		const api = usePrefs();

		// The shell hands out a NEW accessor object whenever any preference
		// changes; the store needs one stable identity for the mount's lifetime,
		// so calls are forwarded through a ref instead.
		const latest = useRef(api);
		latest.current = api;

		const stable = useMemo<IPrefsApi>(() => ({
			getPref: (key: string) => latest.current.getPref(key),
			setPref: (key: string, value: unknown) => latest.current.setPref(key, value),
		}), []);

		useEffect(() => attachPrefs(stable), [stable]);

		return null;
	};

	// ── RUN SUBSCRIPTION ─────────────────────────────────────────────────────
	// The runner emits every finished run; recording is decided here, so the
	// runner stays unaware of whether history is on, off, or persisted.
	options.subscribeRuns(recordRun);

	return {
		attachPrefs,

		removeEntry(key, id) {
			const current = bag[key];
			if (!current) return;
			setEntries(key, current.filter((entry) => entry.id !== id));
		},

		togglePin(key, id) {
			const current = bag[key];
			if (!current) return;
			setEntries(key, current.map((entry) => (
				entry.id === id ? { ...entry, pinned: !entry.pinned } : entry
			)));
		},

		setNote(key, id, note) {
			const current = bag[key];
			if (!current) return;
			setEntries(key, current.map((entry) => {
				if (entry.id !== id) return entry;
				const next = { ...entry };
				if (note) next.note = note;
				else delete next.note;
				return next;
			}));
		},

		clearForKey(key) {
			setEntries(key, []);
		},

		/**
		 * Existing entries are kept either way — switching off stops new
		 * records, it does not erase old ones.
		 */
		setRecording(key, on) {
			if ((recording[key] ?? true) === on) return;
			recording = { ...recording, [key]: on };
			unsavedRecording = { ...unsavedRecording, [key]: on };
			notify();
			// NOT debounced, unlike every other mutation here. Runs arrive in
			// bursts and one lost run costs a list row, so they batch. This
			// switch is the opposite on both counts: a person flips it once,
			// deliberately, and what a lost write costs is their decision not
			// to have their text persisted. The last detach CANCELS a pending
			// write (see attachPrefs), so a debounced switch-off dropped there
			// would leave the stored flag saying `true` and the next page load
			// would quietly resume recording.
			persistNow();
		},

		useHistory: (key) => useSyncExternalStore(subscribe, () => bag[key] ?? NO_ENTRIES),
		useRecording: (key) => useSyncExternalStore(subscribe, () => recording[key] ?? true),
		HistoryPrefsBridge,
	};
}
