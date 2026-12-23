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
// MORE THAN ONE REALM WRITES THE SAME KEY. A dev-tool frame and the full app
// (or two frames) each hold their own copy of this store, and the prefs
// mirrors replace a key wholesale — last writer wins. So every write first
// re-reads the stored bag and keeps what another realm changed since this
// store last read or wrote it: entries it added, entries it removed, switches
// it flipped. A switch-off taken from the other realm also drops the runs
// this realm recorded on that connection since it last read or wrote: it took
// them while it still read the switch as on. A shared entry keeps this
// realm's copy (a pin or note made in the other realm meanwhile is lost), and
// an entry written by the other realm and still in flight when this one
// re-reads can still be lost. The switches are written only by a realm that
// flipped one, so a realm that only recorded runs never writes a stale map
// over a switch-off still in flight. What this store last read or wrote
// outlives a detach, so a store re-attaching after a disconnect drops the
// entries removed elsewhere meanwhile instead of writing them back.
//
// THE RECORDING SWITCH IS EXEMPT from that trade. Losing a run costs a row;
// losing a switch-OFF costs the user their decision not to have their text
// written down, and they would never know. So `setRecording` writes through
// immediately instead of riding the debounce, and any switch that could not
// be written (no bridge mounted) is remembered in `unsavedRecording` until a
// hydrate can land it.
//
// ANOTHER SERVER OR USER: the store outlives the person signed in, so on a
// connection status, a new bag, a run, a write or a switch flip it checks
// whose workspace the client reads (`followOwner`). Under another owner
// everything in memory is the previous one's and is dropped, never merged
// into the next one's file; the next one's runs wait for the next bag. The same
// user at another server address is another owner, as for the shell's store.
// =============================================================================

import React, { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { ConnectionManager, useOptionalWorkspace, usePrefs } from 'shell';
import type { IPrefsApi } from 'shell';
import type { RocketRideClient } from 'rocketride';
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

/**
 * Merges what another realm changed in the stored bag into this realm's.
 *
 * An entry the stored bag gained since `base` was added elsewhere and is
 * kept; one it lost was removed elsewhere and is dropped. Everything else is
 * this realm's own state, which wins.
 *
 * @param mine - This realm's bag.
 * @param stored - The bag as stored now.
 * @param base - Ids per connection as this realm last read or wrote them.
 * @param textField - The entry's text field.
 * @param limits - The per-connection bounds.
 * @returns The merged bag.
 */
function mergeStoredBag<E extends HistoryEntryBase>(
	mine: HistoryBag<E>,
	stored: HistoryBag<E>,
	base: Record<string, Set<string>>,
	textField: HistoryTextField<E>,
	limits: HistoryLimits,
): HistoryBag<E> {
	const merged: HistoryBag<E> = {};
	for (const key of new Set([...Object.keys(mine), ...Object.keys(stored)])) {
		const seen = base[key] ?? new Set<string>();
		const theirs = stored[key] ?? [];
		const theirIds = new Set(theirs.map((entry) => entry.id));
		const kept = (mine[key] ?? []).filter((entry) => !seen.has(entry.id) || theirIds.has(entry.id));
		const keptIds = new Set(kept.map((entry) => entry.id));
		const added = theirs.filter((entry) => !seen.has(entry.id) && !keptIds.has(entry.id));
		const entries = [...kept, ...added].sort((a, b) => b.at - a.at);
		if (entries.length > 0) merged[key] = trimHistory(entries, textField, limits);
	}
	return merged;
}

/**
 * Ids per connection in a bag.
 *
 * @param bag - The bag.
 * @returns Each connection's entry ids.
 */
function idsOf(bag: HistoryBag): Record<string, Set<string>> {
	const ids: Record<string, Set<string>> = {};
	for (const [key, entries] of Object.entries(bag)) ids[key] = new Set(entries.map((entry) => entry.id));
	return ids;
}

/**
 * Whose workspace the client reads, as the shell's workspace store names it: the
 * server address too, since every self-hosted server calls its user 'local'.
 *
 * @returns The owner, or undefined while nobody is signed in.
 */
function currentOwner(): string | undefined {
	const client = ConnectionManager.getInstance().getClient() as RocketRideClient | null;
	const userId = client?.getAccountInfo?.()?.userId;
	return userId ? `${client?.getConnectionInfo?.().uri ?? ''}\n${userId}` : undefined;
}

/** Both keys as a store last read or wrote them: what its next write merges against. */
interface IStoredBase {
	/** Entry ids per connection. */
	ids: Record<string, Set<string>>;
	/** Recording switches per connection. */
	flags: Record<string, boolean>;
}

/**
 * Takes the switches another realm flipped since `base` into this realm's.
 *
 * A switch is taken unless this realm flipped it too (it is in `unsaved`); a
 * switch absent from the stored map is kept, never reset to on. A stored
 * switch-off also drops the runs this realm recorded on that connection since
 * `base`, unless this realm has since switched it back on: it took them while
 * it still read the switch as on, and writing their text now would be the
 * loss the file header forbids. That holds when this realm switched off too.
 *
 * @param mine - This realm's bag and switches.
 * @param stored - The switches as stored now.
 * @param base - Both keys as this realm last read or wrote them.
 * @param unsaved - The switches this realm flipped and has not written.
 * @returns This realm's bag and switches with the other realm's flips taken.
 */
function takeStoredFlags<E extends HistoryEntryBase>(
	mine: { bag: HistoryBag<E>; recording: Record<string, boolean> },
	stored: Record<string, boolean>,
	base: IStoredBase,
	unsaved: Record<string, boolean>,
): { bag: HistoryBag<E>; recording: Record<string, boolean> } {
	const recording = { ...mine.recording };
	let bag = mine.bag;
	for (const [key, on] of Object.entries(stored)) {
		if (on === base.flags[key]) continue;
		if (!(key in unsaved)) recording[key] = on;
		// This realm switching off too does not keep the runs; switching back on does.
		if (!on && unsaved[key] !== true && bag[key]) {
			const seen = base.ids[key] ?? new Set<string>();
			bag = { ...bag, [key]: bag[key].filter((entry) => seen.has(entry.id)) };
		}
	}
	return { bag, recording };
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
	/** Drop the queued write, if any. */
	cancel(): void;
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

		cancel,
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
 * @param followOwner - Drops what the store holds for a previous server or user.
 * @param bagChanged - Follows the owner, then reads a new owner's bag.
 * @returns The null-rendering bridge component.
 */
function createHistoryPrefsBridge(attachPrefs: (api: IPrefsApi) => () => void, followOwner: () => boolean, bagChanged: () => void): React.FC {
	const HistoryPrefsBridge: React.FC = () => {
		const api = usePrefs();
		// While the shell reads the workspace again (another server or user)
		// `api` reads the defaults: the bridge detaches, so nothing is written
		// during the read, and attaches again, hydrating from the new file,
		// once it has landed. No workspace (a dev-tool frame): always attached.
		const workspace = useOptionalWorkspace();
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

		// Before the attach, so nothing of a previous owner's is merged at the hydrate, and on every new
		// `api`: that is how another owner's bag reaches a frame, whose bridge stays attached.
		useEffect(() => { bagChanged(); }, [api]);
		// Emitted before the shell says connected, so before the next user can start a run.
		useEffect(() => ConnectionManager.getInstance().on('shell:statusChange', () => { followOwner(); }), []);
		useEffect(() => (ready ? attachPrefs(stable) : undefined), [stable, ready]);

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

	/**
	 * Both keys as this store last read or wrote them: what a write merges
	 * against. Kept across a detach, so the next hydrate can tell an entry
	 * removed elsewhere meanwhile from one this realm recorded.
	 */
	let base: IStoredBase = { ids: {}, flags: {} };

	/** Whose state is in memory; undefined until somebody is signed in. */
	let owner: string | undefined;
	/** When this store saw the owner change (0: never): a run started earlier was the previous owner's. */
	let ownerSince = 0;
	/** The owner changed and their history has not been read: the mounted bag may be the last one's, or empty meanwhile. */
	let awaitingBag = false;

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
	 * the two lists are merged by age. An in-memory entry this store last read
	 * or wrote that the file no longer holds was removed or cleared in another
	 * realm meanwhile, and is dropped rather than written back. Unknown
	 * connections read as empty.
	 *
	 * Runs that finished while the recording switch was unknown are decided
	 * at the END of this function, once the stored flags are in hand.
	 */
	const hydrate = (): void => {
		const raw = seam.current()?.getPref(historyKey);
		if (raw !== undefined) awaitingBag = false;
		const stored = readStoredBag(raw, readEntry, textField, limits);
		const flags = readStoredFlags(seam.current()?.getPref(recordingKey));
		const pendingKeys = Object.keys(bag);
		// A switch-off made elsewhere while detached also drops the runs held for it.
		bag = mergeStoredBag(takeStoredFlags({ bag, recording }, flags, base, unsavedRecording).bag, stored, base.ids, textField, limits);
		base = { ids: idsOf(stored), flags };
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
	 * Write both preference keys now, merging what another realm stored since
	 * the last read or write (see the file header), then applying the
	 * whole-bag budget.
	 *
	 * @param prefs - The mounted accessor.
	 */
	const flush = (prefs: IPrefsApi): void => {
		// The batch was the previous owner's, or the new owner's bag is still to
		// come: a write now would replace it. The hydrate schedules what waited.
		if (followOwner() || !hydrated) return;
		const storedFlags = readStoredFlags(prefs.getPref(recordingKey));
		const mine = takeStoredFlags({ bag, recording }, storedFlags, base, unsavedRecording);
		const merged = mergeStoredBag(mine.bag, readStoredBag(prefs.getPref(historyKey), readEntry, textField, limits), base.ids, textField, limits);
		const trimmed = trimBag(merged, maxBagChars);
		// Only re-notify when the merge or the budget changed something.
		const changed = JSON.stringify(trimmed) !== JSON.stringify(bag) || JSON.stringify(mine.recording) !== JSON.stringify(recording);
		bag = trimmed;
		recording = mine.recording;
		// Now the key is this owner's, so the new bag this write makes is not read (and written) again.
		awaitingBag = false;
		prefs.setPref(historyKey, bag);
		// The switches are written only when this realm flipped one: writing
		// them otherwise could put back, over the other realm's switch-off
		// still in flight, the map this realm last read.
		const flipped = Object.keys(unsavedRecording).length > 0;
		if (flipped) prefs.setPref(recordingKey, recording);
		base = { ids: idsOf(bag), flags: flipped ? recording : storedFlags };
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

	/**
	 * Under another server or user than the last, drop everything in memory.
	 * Runs wait, as before any hydrate, for the next bag (see `bagChanged`)
	 * or the next attach. VS Code always brings one (it clears the prefs, then
	 * sends the account, the status and the bag); were the new owner's bag
	 * mounted already, nothing would be read or written until the next.
	 *
	 * @returns Whether the owner changed.
	 */
	const followOwner = (): boolean => {
		const now = currentOwner();
		if (now === undefined || now === owner) return false;
		const moved = owner !== undefined;
		owner = now;
		if (!moved) return false;
		// Its batch too: once the bag has been read empty, it would write that over the new owner's file.
		seam.cancel();
		ownerSince = Date.now();
		bag = {};
		recording = {};
		unsavedRecording = {};
		pendingRuns = [];
		base = { ids: {}, flags: {} };
		hydrated = false;
		awaitingBag = true;
		notify();
		return true;
	};

	/**
	 * The bridge has a new accessor: read the bag if the owner changed and
	 * theirs has not been read. The accessor also changes when another pref is
	 * written while their file is being read; the bag is empty then, exactly as
	 * for a user with no history, so it is taken as theirs until the key shows.
	 */
	const bagChanged = (): void => {
		followOwner();
		if (awaitingBag && seam.current()) hydrate();
	};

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
	 * @returns The detach function.
	 */
	const attachPrefs = (api: IPrefsApi): (() => void) => seam.attach(api);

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
		followOwner();
		if (entry.at < ownerSince) return;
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
	const HistoryPrefsBridge = createHistoryPrefsBridge(attachPrefs, followOwner, bagChanged);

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
			followOwner();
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

		// The server snapshots let a test render a history view to markup
		useHistory: (key) => {
			const read = (): E[] => bag[key] ?? NO_ENTRIES;
			return useSyncExternalStore(subscribe, read, read);
		},
		useRecording: (key) => {
			const read = (): boolean => recording[key] ?? true;
			return useSyncExternalStore(subscribe, read, read);
		},
		HistoryPrefsBridge,
	};
}
