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
 * encrypted and saves only its id here.
 *
 * OWNERSHIP (one writer): exactly one realm loads the store with persistence
 * — the CONTROLLER realm, i.e. whichever document renders the sidebar list
 * (the full app, or the devToolSidebar document in VS Code). Document realms
 * never read the server file at all: the controller publishes the list as
 * retained ToolChannel state and they apply it as a read-only replica
 * (`apply` — no writer installed, so any mutation attempted there is
 * refused). Mutations always execute in the controller realm — documents hand
 * their saves over as channel events (see bridge.ts), and a save that arrives
 * before the controller's load finishes waits for it, and fails if it fails.
 * Changes are written one at a time, and one joins the list only once its
 * write landed: a failed write leaves the list as the file has it.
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
	 * store write landed; rejects when it failed, or when the load it waits on
	 * or the last one did. A save that needs nothing durable may ignore it.
	 */
	upsert(conn: C): Promise<void>;
	/**
	 * Remove by id. Resolves once the store write landed; rejects, with the
	 * list unchanged, when it failed or when this realm has no writer: a
	 * document realm, during a load, or after one failed.
	 */
	remove(id: string): Promise<void>;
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

/** Why a mutation in a realm that has no writer writes nothing. */
const NO_WRITER = 'this document has not loaded the saved-connection list as its owner, so nothing was written';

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
 * Creates one app's saved-connection store.
 *
 * @param options - The file, the log prefix and sink, and the record filter.
 * @returns The store.
 */
export function createSavedConnectionsStore<C extends SavedConnectionBase>(options: SavedConnectionsOptions<C>): ISavedConnectionsStore<C> {
	const { storePath, logPrefix, log, accept } = options;
	// The file's folder; a file at the store root has none to create.
	const slash = storePath.lastIndexOf('/');
	const storeDir = slash > 0 ? storePath.slice(0, slash) : null;

	let status: SavedConnectionsStatus = 'idle';
	let connections: C[] = [];
	/**
	 * Writes a change to the server store, after the changes before it
	 * (installed by load): resolves once the write landed, rejects when it
	 * failed.
	 */
	let persist: ((change: (list: C[]) => C[]) => Promise<void>) | null = null;
	const listeners = new Set<() => void>();
	/** Upserts that arrived before this realm's owner load finished. */
	const pendingUpserts: PendingUpsert<C>[] = [];
	/** Monotonic load counter — an outdated in-flight load never wins. */
	let loadSeq = 0;
	/** Why the last load failed; null while one is in flight and once one landed. */
	let loadFailure: { error: unknown } | null = null;

	const notify = (): void => {
		listeners.forEach((fn) => fn());
	};

	/** Fails every save still waiting on a load. */
	const rejectPending = (err: unknown): void => {
		for (const pending of pendingUpserts.splice(0)) pending.reject(err);
	};

	/**
	 * Builds one load's writer. Its writes run one after another, each on the
	 * list the one before it left, so a change that failed is in no later
	 * write. A change joins the list once its write landed.
	 *
	 * @param client - The client the list was loaded with.
	 * @returns The writer.
	 */
	const createWriter = (client: RocketRideClient): NonNullable<typeof persist> => {
		let last: Promise<void> = Promise.resolve();
		const write: NonNullable<typeof persist> = (change) => {
			const written = last.then(async () => {
				if (persist !== write) throw new Error('the saved-connection list was reloaded or closed before this change was written');
				const next = change(connections);
				try {
					await client.fsWriteJson(storePath, next);
				} catch (err) {
					log(`${logPrefix} failed to persist connections`, err);
					throw err;
				}
				// Reloaded or closed meanwhile: the list is no longer this writer's
				if (persist !== write) return;
				connections = next;
				notify();
			});
			last = written.catch(() => undefined);
			return written;
		};
		return write;
	};

	/**
	 * Writes a change through to the server store.
	 *
	 * @param change - The new list, from the current one.
	 * @returns Resolves once the write landed; rejects when it failed or this
	 *          realm has no writer. Callers that need nothing durable may
	 *          ignore it.
	 */
	const commit = (change: (list: C[]) => C[]): Promise<void> => {
		// No writer = not the owner realm, or the owner's load is still in
		// flight. A commit here could never persist and would be overwritten by
		// the next load — and a commit onto the empty bootstrap list would WIPE
		// the file. Refuse; saves go through upsert (which queues), deletes
		// only exist where the loaded list is on screen.
		if (!persist) {
			log(`${logPrefix} connection mutation ignored: ${NO_WRITER}`);
			return observed(Promise.reject(new Error(NO_WRITER)));
		}
		return observed(persist(change));
	};

	/**
	 * Inserts or replaces a connection by id — the ONE mutation path for
	 * saves, running in the owner realm. An upsert landing before the owner's
	 * load has installed the writer is queued, and applied (and persisted)
	 * when it does — never committed onto the empty bootstrap list. It rejects
	 * when that load fails, and at once when the last load already has.
	 */
	const upsert = (conn: C): Promise<void> => {
		if (!persist) {
			if (loadFailure) return observed(Promise.reject(loadFailure.error));
			return observed(new Promise<void>((resolve, reject) => { pendingUpserts.push({ conn, resolve, reject }); }));
		}
		return commit((list) => (list.some((c) => c.id === conn.id) ? list.map((c) => (c.id === conn.id ? conn : c)) : [...list, conn]));
	};

	/** Looks a record up by id. */
	const get = (id: string): C | undefined => connections.find((c) => c.id === id);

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
			// The previous load's writer goes first: a save made from here on
			// waits for this load instead of writing through the old client.
			persist = null;
			loadFailure = null;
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
					loadFailure = { error: err };
					rejectPending(err);
					status = 'idle';
					notify();
					return;
				}
			}
			if (seq !== loadSeq) return;
			connections = list;
			persist = createWriter(client);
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
			loadFailure = null;
			rejectPending(new Error('the saved-connection list was closed before this save was written'));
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
		remove: (id) => commit((list) => list.filter((c) => c.id !== id)),
		get,
		useList: () => useSyncExternalStore(subscribe, () => connections),
		useStatus: () => useSyncExternalStore(subscribe, () => status),
	};
}
