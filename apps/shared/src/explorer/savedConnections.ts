// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer saved connections — the user's connection list, one writer.
 *
 * Persistence: the list lives in the USER'S SERVER STORE, in one file per app
 * (`@me/.workspace/rocketride.<app>.json`) — a connection describes a node
 * reachable through the connected server, so its scope is per-user-per-server,
 * and every host (the shell app, the App Builder preview, the VS Code tool
 * mount) reads the same list. Every app the user runs can read that file,
 * so a record must hold no secret: an app keeps a login where it is stored
 * encrypted (SQL Explorer: a keyring connection) and saves only its id here.
 *
 * OWNERSHIP (one writer): exactly one realm loads the store with persistence
 * — the CONTROLLER realm, i.e. whichever document renders the sidebar list
 * (the full app, or the devToolSidebar document in VS Code). Document realms
 * never read the server file at all: the controller publishes the list as
 * retained ToolChannel state and they apply it as a read-only replica
 * (`apply` — no writer installed, so any mutation attempted there is
 * refused). Mutations always execute in the controller realm — documents hand
 * their saves over as channel events (see bridge.ts), and a save that arrives
 * before the controller's load finishes is queued, not dropped.
 *
 * Each app creates ONE store at module scope: in an in-shell host the frame
 * and the devToolSidebar share that instance.
 */

import { useSyncExternalStore } from 'react';
// The client type comes from the rocketride module itself (an MF shared
// singleton beside 'shell') — the full SDK surface, no barrel indirection.
import type { RocketRideClient } from 'rocketride';

// =============================================================================
// TYPES
// =============================================================================

/** The fields every saved connection carries. */
export interface SavedConnectionBase {
	/** Stable id (list identity, temp-pipeline naming). */
	id: string;
	/** User-visible name (sidebar row, workbench tab). */
	name: string;
}

/** Load lifecycle of the list ('ready' = the server store has been read). */
export type SavedConnectionsStatus = 'idle' | 'loading' | 'ready';

/** What an app passes to its store. */
export interface SavedConnectionsOptions<C extends SavedConnectionBase> {
	/** The server-store file, e.g. `.workspace/rocketride.sql.json`; its folder, if any, is created on load. */
	storePath: string;
	/** Prefix of the store's log lines, e.g. `[sql-ui]`. */
	logPrefix: string;
	/**
	 * Where the store's log lines go (SQL Explorer: the console). Each
	 * message starts with `logPrefix`.
	 *
	 * @param message - The line.
	 * @param detail - What failed, when something did.
	 */
	log(message: string, ...detail: unknown[]): void;
	/**
	 * Whether a stored record is still usable. A rejected record is dropped
	 * from the loaded list; the next write leaves it out.
	 *
	 * @param record - One record from the file.
	 * @returns False to drop it.
	 */
	accept?: (record: C) => boolean;
	/**
	 * Runs once a commit's write has landed, with the list before and after
	 * it and the owner realm's client (SQL Explorer: forget the keyring pairs
	 * the commit retired). A failed write runs nothing; a failure here is the
	 * app's to log.
	 *
	 * @param previous - The list before the commit.
	 * @param next - The list the commit wrote.
	 * @param client - The client the owner realm loaded with.
	 */
	afterCommit?: (previous: C[], next: C[], client: RocketRideClient) => Promise<void>;
}

/** One app's saved-connection list. */
export interface ISavedConnectionsStore<C extends SavedConnectionBase> {
	/** The OWNER realm's load: read the file, install the writer. */
	load(client: RocketRideClient): Promise<void>;
	/** Reset on app unmount, unless another consumer still renders the list. */
	reset(): void;
	/** Apply the controller's published list as a read-only replica. */
	apply(list: C[]): void;
	/** Plain subscription to the list; returns unsubscribe. */
	subscribe(cb: () => void): () => void;
	/** The current list. */
	list(): C[];
	/** The load status. */
	status(): SavedConnectionsStatus;
	/**
	 * Insert or replace by id (queued until the owner load). Resolves once the
	 * store write landed; rejects when it failed. A save that needs nothing
	 * durable may ignore it.
	 */
	upsert(conn: C): Promise<void>;
	/**
	 * Replace a record with its rewrite only while the list still holds it
	 * exactly as the rewrite was made from it; true once written, false when
	 * the stored record changed or is gone (nothing written).
	 */
	replaceIfUnchanged(original: C, next: C): Promise<boolean>;
	/** Remove by id. */
	remove(id: string): void;
	/** Look a record up by id. */
	get(id: string): C | undefined;
	/** React hook: the current list. */
	useList(): C[];
	/** React hook: the load status. */
	useStatus(): SavedConnectionsStatus;
}

// =============================================================================
// IDS
// =============================================================================

/**
 * Generates a collision-safe connection id. Ids are minted by whoever BUILDS
 * the record (the editor form), so a save can open the new connection's
 * workbench without waiting on the owner's commit.
 *
 * @returns A fresh connection id.
 */
export function newConnectionId(): string {
	// randomUUID exists in every host document (browser / webview).
	return typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : Math.random().toString(36).slice(2);
}

// =============================================================================
// STORE
// =============================================================================

/** Why a mutation in a realm that does not own the list writes nothing. */
const NOT_OWNER = 'this document does not own the saved-connection list, so nothing was written';

/** An upsert that arrived before this realm's owner load finished, and how to settle its caller. */
interface PendingUpsert<C> {
	/** The record. */
	conn: C;
	/** Settles the caller once the queued upsert is written. */
	resolve: () => void;
	/** Fails the caller when it was not. */
	reject: (err: unknown) => void;
}

/**
 * A promise whose rejection is already observed: a caller that never awaits
 * it raises no unhandled rejection, and one that does still receives it.
 *
 * @param promise - Any promise.
 * @returns The same promise.
 */
function observed<T>(promise: Promise<T>): Promise<T> {
	promise.catch(() => undefined);
	return promise;
}

/**
 * Whether two records are the same in every field.
 *
 * @param a - A record.
 * @param b - Another record.
 * @returns True when they serialise alike.
 */
function sameRecord<C>(a: C, b: C): boolean {
	return JSON.stringify(a) === JSON.stringify(b);
}

/**
 * Creates one app's saved-connection store.
 *
 * @param options - The file, the log prefix and sink, and the record filter.
 * @returns The store.
 */
export function createSavedConnectionsStore<C extends SavedConnectionBase>(options: SavedConnectionsOptions<C>): ISavedConnectionsStore<C> {
	const { storePath, logPrefix, log, accept, afterCommit } = options;
	// The file's folder; a file at the store root has none to create.
	const slash = storePath.lastIndexOf('/');
	const storeDir = slash > 0 ? storePath.slice(0, slash) : null;

	let status: SavedConnectionsStatus = 'idle';
	let connections: C[] = [];
	/**
	 * Writes the list back to the server store (installed by load): resolves
	 * once the write landed, rejects when it failed.
	 */
	let persist: ((list: C[]) => Promise<void>) | null = null;
	/** The owner realm's client (installed by load, beside the writer). */
	let owner: RocketRideClient | null = null;
	const listeners = new Set<() => void>();
	/** Upserts that arrived before this realm's owner load finished. */
	const pendingUpserts: PendingUpsert<C>[] = [];
	/** Monotonic load counter — an outdated in-flight load never wins. */
	let loadSeq = 0;

	const notify = (): void => {
		listeners.forEach((fn) => fn());
	};

	/**
	 * Notifies subscribers and writes the list through to the server store.
	 *
	 * @param next - The new list.
	 * @returns Resolves once the write landed; rejects when it failed or this
	 *          realm does not own the list. Callers that need nothing durable
	 *          may ignore it.
	 */
	const commit = (next: C[]): Promise<void> => {
		// No writer = not the owner realm, or the owner's load is still in
		// flight. A commit here could never persist and would be overwritten by
		// the next load — and a commit onto the empty bootstrap list would WIPE
		// the file. Refuse; saves go through upsert (which queues), deletes
		// only exist where the loaded list is on screen.
		if (!persist) {
			log(`${logPrefix} connection mutation ignored: this document does not own the saved-connection list`);
			return observed(Promise.reject(new Error(NOT_OWNER)));
		}
		const previous = connections;
		connections = next;
		const written = observed(persist(next));
		notify();
		const client = owner;
		if (afterCommit && client) void written.then(() => afterCommit(previous, next, client), () => undefined);
		return written;
	};

	/**
	 * Inserts or replaces a connection by id — the ONE mutation path for
	 * saves, running in the owner realm. An upsert landing before the owner's
	 * load has installed the writer is queued and applied (and persisted)
	 * when it does — a racing save is deferred, never dropped and never
	 * committed onto the empty bootstrap list.
	 */
	const upsert = (conn: C): Promise<void> => {
		if (!persist) {
			return observed(new Promise<void>((resolve, reject) => { pendingUpserts.push({ conn, resolve, reject }); }));
		}
		const at = connections.findIndex((c) => c.id === conn.id);
		return commit(at < 0 ? [...connections, conn] : connections.map((c) => (c.id === conn.id ? conn : c)));
	};

	/** Looks a record up by id. */
	const get = (id: string): C | undefined => connections.find((c) => c.id === id);

	/**
	 * Replaces a record with its rewrite only while the list still holds the
	 * record exactly as the rewrite was made from it, and resolves once the
	 * write is durable: the commit of a move (SQL Explorer: into a keyring
	 * connection). A record edited or deleted meanwhile is left as it now is,
	 * and nothing is written.
	 *
	 * The rewrite is applied at once and taken back when its write fails. This
	 * store has one writer, and every write is the whole list cut from the
	 * in-memory one, so the in-memory list must stay the one source: holding
	 * the rewrite back until it is written would let a save committed
	 * meanwhile cut its list without it, and whichever of the two writes landed
	 * last would decide the file. Taking it back restores only this record, and
	 * only while it is still the rewrite, so a newer edit is never undone. The
	 * take-back writes nothing: the file still holds the bytes of the last
	 * write that landed.
	 *
	 * @param original - The record as it was when the move began.
	 * @param next - Its rewrite (the same id).
	 * @returns True once written; false when the stored record changed or is
	 *          gone, with nothing written.
	 * @throws When this realm does not own the list, or the write failed (the
	 *         in-memory record is then the original again).
	 */
	const replaceIfUnchanged = async (original: C, next: C): Promise<boolean> => {
		// Step 1: only the owner writes, and only over the record the move began from
		if (!persist) throw new Error(NOT_OWNER);
		const stored = get(original.id);
		if (!stored || !sameRecord(stored, original)) return false;

		// Step 2: the rewrite, durable before it counts
		try {
			await commit(connections.map((c) => (c.id === next.id ? next : c)));
			return true;
		} catch (err) {
			// The store still holds the original: so does the list again
			if (get(next.id) === next) {
				connections = connections.map((c) => (c === next ? original : c));
				notify();
			}
			throw err;
		}
	};

	const subscribe = (cb: () => void): (() => void) => {
		listeners.add(cb);
		return () => { listeners.delete(cb); };
	};

	return {
		/**
		 * Loads the list from the connected server's user store and installs
		 * the persistence writer — the OWNER realm's load, called only by the
		 * realm that renders the sidebar list. Reconnects re-load against the
		 * new server; a missing file is first run.
		 */
		async load(client) {
			const seq = ++loadSeq;
			status = 'loading';
			notify();
			// Ensure the app-data folder exists (idempotent; failure surfaces on write).
			if (storeDir !== null) {
				try { await client.fsMkdir(storeDir); } catch { /* already exists */ }
			}
			let list: C[] = [];
			try {
				const raw = (await client.fsReadJson(storePath)) as C[] | null | undefined;
				if (Array.isArray(raw)) list = accept ? raw.filter(accept) : raw;
			} catch (err) {
				// Only a PROVEN-missing file is first run (the store raises
				// StorageError('File not found: …')). Any other failure — transport
				// drop, malformed JSON — must NOT install the writer: the next commit
				// would persist an empty-based list and wipe the stored connections.
				const absent = err instanceof Error && /file not found/i.test(err.message);
				if (!absent) {
					if (seq !== loadSeq) return;
					log(`${logPrefix} failed to load connections`, err);
					status = 'idle';
					notify();
					return;
				}
			}
			if (seq !== loadSeq) return;
			connections = list;
			owner = client;
			persist = (next) => client.fsWriteJson(storePath, next).then(
				() => undefined,
				(err: unknown) => {
					log(`${logPrefix} failed to persist connections`, err);
					throw err;
				},
			);
			status = 'ready';
			notify();
			// Upserts that raced the load (channel saves landing while the file was
			// still being read) apply now, on top of the fresh list.
			if (pendingUpserts.length > 0) {
				const queued = pendingUpserts.splice(0);
				for (const pending of queued) upsert(pending.conn).then(pending.resolve, pending.reject);
			}
		},

		/**
		 * Skipped while OTHER consumers still render the list: in an in-shell
		 * host the frame and the devToolSidebar share this store, and the
		 * frame's unmount must not wipe the list out from under the
		 * still-mounted sidebar (seen as the connection list flashing empty).
		 * The caller's own React children have already unsubscribed by the
		 * time its cleanup runs, so in an isolated document (VS Code webview)
		 * the listener set is empty here and the reset proceeds.
		 */
		reset() {
			if (listeners.size > 0) return;
			loadSeq++;
			status = 'idle';
			connections = [];
			persist = null;
			owner = null;
			for (const pending of pendingUpserts.splice(0)) pending.reject(new Error('the saved-connection list was closed before this save was written'));
			notify();
		},

		/**
		 * No writer is installed, so a mutation attempted here is refused. An
		 * identical list is a no-op: in-shell the controller and the documents
		 * share this very store, and skipping the echo is what keeps
		 * publish→apply→notify from looping.
		 */
		apply(list) {
			if (status === 'ready' && JSON.stringify(list) === JSON.stringify(connections)) return;
			connections = list;
			status = 'ready';
			notify();
		},

		subscribe,
		list: () => connections,
		status: () => status,
		upsert,
		replaceIfUnchanged,
		remove(id) {
			void commit(connections.filter((c) => c.id !== id));
		},
		get,
		useList: () => useSyncExternalStore(subscribe, () => connections),
		useStatus: () => useSyncExternalStore(subscribe, () => status),
	};
}
