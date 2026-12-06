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
//
// A DIFFERENT SIGNED-IN USER: the store outlives the user, and the shell keeps
// the app mounted when another user signs in on the same page. The bridge
// names whose preferences it reads (the workspace writers the shell mints per
// user), detaches while the new user's workspace loads, and on the new owner
// the store drops everything it holds (entries, switches, queued runs) rather
// than merging it into the new user's file at the hydrate.
// =============================================================================

import React, { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { useOptionalWorkspace, usePrefs } from 'shell';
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
	/**
	 * Attach the shell's preference accessor (ref-counted); returns detach.
	 * `owner` names whose preferences these are: under another owner than
	 * the last, everything in memory is dropped before the hydrate.
	 */
	attachPrefs(api: IPrefsApi, owner?: unknown): () => void;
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
// STORED VALUES
// =============================================================================

/**
 * Reads the stored history bag: every connection's usable entries, bounded.
 *
 * @param raw - The history preference as stored.
 * @param readEntry - Narrows one entry; null drops it.
 * @param textField - The entry's text field.
 * @param limits - The per-connection bounds.
 * @returns The bag; a connection with no usable entry is left out.
 */
function readStoredBag<E extends HistoryEntryBase>(
	raw: unknown,
	readEntry: (value: unknown) => E | null,
	textField: HistoryTextField<E>,
	limits: HistoryLimits,
): HistoryBag<E> {
	const bag: HistoryBag<E> = {};
	if (!raw || typeof raw !== 'object') return bag;
	for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
		if (!Array.isArray(value)) continue;
		const entries = value.map(readEntry).filter((entry): entry is E => entry !== null);
		if (entries.length > 0) bag[key] = trimHistory(entries, textField, limits);
	}
	return bag;
}

/**
 * Reads the stored recording switches, keeping only boolean values.
 *
 * @param raw - The recording preference as stored.
 * @returns The switches by connection key.
 */
function readStoredFlags(raw: unknown): Record<string, boolean> {
	const flags: Record<string, boolean> = {};
	if (!raw || typeof raw !== 'object') return flags;
	for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
		if (typeof value === 'boolean') flags[key] = value;
	}
	return flags;
}

// =============================================================================
// PREFS SEAM
// =============================================================================

/** The store's access to the shell's preferences: the accessor, its mount count and the batched write. */
interface IPrefsSeam {
	/** The mounted accessor, or null while no bridge is mounted. */
	current(): IPrefsApi | null;
	/** Mount an accessor (ref-counted); returns detach. */
	attach(api: IPrefsApi): () => void;
	/** Queue a write; a no-op without an accessor or with one already queued. */
	schedule(): void;
	/** Write now, cancelling any queued write; a no-op without an accessor. */
	writeNow(): void;
}

/** What the store does at the seam's three moments. */
interface IPrefsSeamHooks {
	/**
	 * Write the store's state through the mounted accessor.
	 *
	 * @param api - The mounted accessor.
	 */
	write(api: IPrefsApi): void;
	/** An accessor was mounted (it is already current). */
	attached(): void;
	/** The last accessor was detached (none is current any more). */
	detached(): void;
}

/**
 * Creates a history store's prefs seam.
 *
 * Attachment is reference-counted so more than one bridge may be mounted
 * (the connection workbench keeps one alive; the History drawer mounts its
 * own). The LAST detach drops any queued write and forgets the accessor —
 * see this file's header for why a background write must never happen.
 *
 * Writes are batched: the first mutation starts the clock and later ones
 * ride the same write, so a burst of runs cannot postpone persistence
 * indefinitely.
 *
 * @param hooks - The store's write and its attach and detach reactions.
 * @returns The seam.
 */
function createPrefsSeam(hooks: IPrefsSeamHooks): IPrefsSeam {
	let prefs: IPrefsApi | null = null;
	let bridgeCount = 0;
	let persistTimer: ReturnType<typeof setTimeout> | null = null;

	/** Drop the queued write, if any. */
	const cancel = (): void => {
		if (persistTimer !== null) {
			clearTimeout(persistTimer);
			persistTimer = null;
		}
	};

	/** Write now, if an accessor is mounted. */
	const flush = (): void => {
		persistTimer = null;
		if (prefs) hooks.write(prefs);
	};

	return {
		current: () => prefs,

		attach(api) {
			prefs = api;
			bridgeCount += 1;
			hooks.attached();

			return () => {
				bridgeCount -= 1;
				if (bridgeCount > 0) return;
				cancel();
				prefs = null;
				hooks.detached();
			};
		},

		schedule() {
			if (!prefs || persistTimer !== null) return;
			persistTimer = setTimeout(flush, PERSIST_DELAY_MS);
		},

		writeNow() {
			cancel();
			flush();
		},
	};
}

// =============================================================================
// PREFS BRIDGE
// =============================================================================

/**
 * Creates the component that mounts a store's access to workspace preferences.
 *
 * The component renders nothing. Mount it wherever the app is on screen and
 * history should be kept — SQL Explorer's connection workbench does, and its
 * History drawer mounts its own so the drawer works even from a query
 * document whose workbench tab was closed. Multiple mounts are safe.
 *
 * @param attachPrefs - The store's ref-counted attach; returns detach.
 * @param claim - Names the owner while the bridge waits for the workspace.
 * @returns The null-rendering bridge component.
 */
function createHistoryPrefsBridge(attachPrefs: (api: IPrefsApi, owner?: unknown) => () => void, claim: (owner: unknown) => void): React.FC {
	const HistoryPrefsBridge: React.FC = () => {
		const api = usePrefs();
		// The shell mints the workspace writers per signed-in user (and per
		// workspace): `updatePrefs` keeps one identity for one user's
		// workspace, so it names whose prefs `api` reads. The
		// app stays mounted across a user change, and until the new user's
		// workspace has loaded `api` reads the defaults: the bridge detaches
		// then, drops the previous user's history at once, and attaches again
		// once the load lands. No workspace (a standalone host): always attached.
		const workspace = useOptionalWorkspace();
		const owner = workspace?.updatePrefs;
		const ready = workspace ? workspace.loaded : true;

		// The shell hands out a NEW accessor object whenever any preference
		// changes; the store needs one stable identity for the mount's lifetime,
		// so calls are forwarded through a ref instead.
		const latest = useRef(api);
		latest.current = api;

		const stable = useMemo<IPrefsApi>(() => ({
			getPref: (key: string) => latest.current.getPref(key),
			setPref: (key: string, value: unknown) => latest.current.setPref(key, value),
		}), []);

		useEffect(() => {
			if (ready) return attachPrefs(stable, owner);
			claim(owner);
			return undefined;
		}, [stable, ready, owner]);

		return null;
	};
	return HistoryPrefsBridge;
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

	/** Whose preferences the state in memory came from (undefined: not yet named). */
	let owner: unknown = undefined;

	const listeners = new Set<() => void>();

	/** Notify every subscribed component that the store changed. */
	const notify = (): void => {
		listeners.forEach((listener) => listener());
	};

	/**
	 * Name whose preferences the store now serves. Under another owner than
	 * the last, everything in memory is the previous owner's (their entries,
	 * their switches, their queued runs) and is dropped, never merged: the
	 * hydrate merges the in-memory bag into the stored one and writes it.
	 *
	 * @param next - The owner; undefined leaves the current one.
	 */
	const claim = (next: unknown): void => {
		if (next === undefined || next === owner) return;
		const previous = owner;
		owner = next;
		if (previous === undefined) return;
		bag = {};
		recording = {};
		unsavedRecording = {};
		pendingRuns = [];
		hydrated = false;
		notify();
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
		const next = readStoredBag(seam.current()?.getPref(historyKey), readEntry, textField, limits);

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

		const flags = readStoredFlags(seam.current()?.getPref(recordingKey));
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

	/**
	 * Write both preference keys now, applying the whole-bag budget first.
	 *
	 * @param prefs - The mounted accessor.
	 */
	const flush = (prefs: IPrefsApi): void => {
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

	const seam = createPrefsSeam({
		write: flush,
		attached: () => {
			if (!hydrated) hydrate();
		},
		// The workspace file is the source of truth and is re-read by the
		// shell on every app switch, so the next attach hydrates afresh.
		detached: () => {
			hydrated = false;
		},
	});

	/** Queue a write (see createPrefsSeam). */
	const schedulePersist = seam.schedule;

	/**
	 * Write both preference keys NOW, cancelling any batch already in flight.
	 *
	 * A no-op when no bridge is mounted — the seam refuses to write without an
	 * accessor, which is the rule this whole file is built around. The caller
	 * is responsible for keeping the unwritten intent (see `unsavedRecording`).
	 */
	const persistNow = seam.writeNow;

	/**
	 * Attach the shell's preference accessor and hydrate from it.
	 *
	 * Exposed because it is the store's real seam onto the shell:
	 * HistoryPrefsBridge is a null-rendering wrapper around this call, and
	 * the persistence rules worth testing (what a hydrate trusts, what a
	 * detach drops) live here rather than in React.
	 *
	 * @param api - The `{ getPref, setPref }` accessor; must be stable.
	 * @param next - Whose preferences these are (see `claim`).
	 * @returns The detach function.
	 */
	const attachPrefs = (api: IPrefsApi, next?: unknown): (() => void) => {
		claim(next);
		return seam.attach(api);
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

	/** Mounts the store's access to workspace preferences; renders nothing. */
	const HistoryPrefsBridge = createHistoryPrefsBridge(attachPrefs, claim);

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
			// write (see createPrefsSeam), so a debounced switch-off dropped there
			// would leave the stored flag saying `true` and the next page load
			// would quietly resume recording.
			persistNow();
		},

		useHistory: (key) => useSyncExternalStore(subscribe, () => bag[key] ?? NO_ENTRIES),
		useRecording: (key) => useSyncExternalStore(subscribe, () => recording[key] ?? true),
		HistoryPrefsBridge,
	};
}
