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
// CONNECT — SAVED CONNECTIONS (the user's connection list, two modes)
// =============================================================================
//
// A saved connection is one of two records:
//  - 'pipeline': bound to a database node DISCOVERED inside a user pipeline —
//    usable only while that pipeline runs.
//  - 'direct': owns its node config (the database, table and execution
//    settings) and names the keyring connection the node logs in with
//    (`connectionId`); the resolver materialises a temporary tool pipeline on
//    demand and chooses that connection for its node first (see resolver.ts).
//
// Persistence: the list lives in the USER'S SERVER STORE
// (`@me/.workspace/rocketride.sql.json`) — a connection describes a database
// reachable through the connected server, so its scope is per-user-per-server,
// and every host (the shell app, the App Builder preview, the VS Code tool
// mount) reads the same list. Every app the user runs can read that store,
// so a record holds no secret: the host, user and password live in the
// keyring connection, which keeps them encrypted. A record saved before
// that may still hold its node's old login fields; keyring.ts moves it.
//
// OWNERSHIP (one writer): exactly one realm loads this store with
// persistence — the CONTROLLER realm, i.e. whichever document renders the
// sidebar list (the full app, or the devToolSidebar document in VS Code).
// Document realms never read the server file at all: the controller
// publishes the list as retained ToolChannel state and they apply it here
// as a read-only replica (applySavedConnections — no writer installed, so
// any mutation attempted there is refused). Mutations always execute in the
// controller realm — documents hand their saves over as channel events (see
// sqlBridge), and a save that arrives before the controller's load finishes
// is queued, not dropped.
// =============================================================================

import { useSyncExternalStore } from 'react';
// The client type comes from the rocketride module itself (an MF shared
// singleton beside 'shell') — the full SDK surface, no barrel indirection.
import type { RocketRideClient } from 'rocketride';
import { forgetDirectPair, isCurrentPair, openedForOf, retiredPairs } from './directPipe';
import type { DirectPair } from './directPipe';

// =============================================================================
// TYPES
// =============================================================================

/** Fields shared by both connection modes. */
interface SavedConnectionBase {
	/** Stable id (list identity, temp-pipeline naming). */
	id: string;
	/** User-visible name (sidebar row, workbench tab). */
	name: string;
}

/**
 * A connection bound to a database node of a pipe the caller can reach
 * (plan 3.6): the ADDRESS the tool call is made on and the NODE to call.
 */
export interface PipelineBoundConnection extends SavedConnectionBase {
	mode: 'pipeline';
	/** The pipe address (`developerId.pipelineId[.source]`). */
	address: string;
	/** Pipeline display name (shown as the row's detail line). */
	pipelineName: string;
	/** The database component id inside the pipeline. */
	nodeId: string;
	/** Component provider when it was known at save time (a node found by classType has none). */
	provider?: string;
}

/** A connection that owns its node config (temp tool pipeline on open). */
export interface DirectConnection extends SavedConnectionBase {
	mode: 'direct';
	/** Component provider, e.g. 'rocketride.db_mysql'. */
	provider: string;
	/**
	 * The node configuration (NodeConfigForm output). It holds no login
	 * field; a record saved before keyring connections may still hold the
	 * old ones until it is moved (keyring.ts).
	 */
	config: Record<string, unknown>;
	/**
	 * The keyring connection the node logs in with: one of the person's own,
	 * chosen for the temp pipeline's node before it starts. Absent on a
	 * record saved before keyring connections.
	 */
	connectionId?: string;
	/**
	 * The apps the temp pipeline of this record and its connection was
	 * opened for: an app id, or null for none (the account's own namespace).
	 * Its choice and requirements are kept in each one's namespace, and are
	 * forgotten there when the pair is retired (directPipe.ts). Kept by this
	 * store, never by the editor; absent until the pair is first opened, and
	 * on a record saved before it was kept. Read through `openedForOf`.
	 */
	openedFor?: Array<string | null>;
}

/** One saved connection. */
export type SavedSqlConnection = PipelineBoundConnection | DirectConnection;

// =============================================================================
// STORE
// =============================================================================

/** The user store's app-data folder (shared with the shell's workspace
 *  files). A path with no root is the caller's own tree (`@me/...`); the
 *  other roots are `@<team>`, `=team/<tid>` and `@org` (plan 2.5). */
const STORE_DIR = '.workspace';

/** The server-store file the list persists in — app-id-named, beside the
 *  shell's per-app workspace files in the same folder. */
const STORE_PATH = `${STORE_DIR}/rocketride.sql.json`;

/** Load lifecycle of the list ('ready' = the server store has been read). */
export type SavedConnectionsStatus = 'idle' | 'loading' | 'ready';

let status: SavedConnectionsStatus = 'idle';
let connections: SavedSqlConnection[] = [];
/**
 * Writes the list back to the server store (installed by load): resolves
 * once the write landed, rejects when it failed.
 */
let persist: ((list: SavedSqlConnection[]) => Promise<void>) | null = null;
/**
 * Forgets what a retired record and connection pair left in the keyring
 * (installed by load with the owner realm's client; directPipe.ts).
 */
let forgetPair: ((pair: DirectPair) => Promise<void>) | null = null;
const listeners = new Set<() => void>();

/** Monotonic load counter — an outdated in-flight load never wins. */
let loadSeq = 0;

/** Why a mutation in a realm that does not own the list writes nothing. */
const NOT_OWNER = 'this document does not own the saved-connection list, so nothing was written';

function notify(): void {
	listeners.forEach((fn) => fn());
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
 * Notifies subscribers and writes the list through to the server store.
 *
 * @param next - The new list.
 * @returns Resolves once the write landed; rejects when it failed or this
 *          realm does not own the list. Callers that need nothing durable
 *          may ignore it.
 */
function commit(next: SavedSqlConnection[]): Promise<void> {
	// No writer = not the owner realm, or the owner's load is still in
	// flight. A commit here could never persist and would be overwritten by
	// the next load — and a commit onto the empty bootstrap list would WIPE
	// the file. Refuse; saves go through upsertSavedConnection (which
	// queues), deletes only exist where the loaded list is on screen.
	if (!persist) {
		console.log('[sql-ui] connection mutation ignored: this document does not own the saved-connection list');
		return observed(Promise.reject(new Error(NOT_OWNER)));
	}
	const retired = retiredPairs(connections, next);
	connections = next;
	const written = observed(persist(next));
	notify();
	// Once the list without them is durable, the pairs it retired (a direct
	// record deleted, or naming another connection) are forgotten in the
	// keyring, one after another; a write that failed retires nothing. A pair
	// a later change brought back by then (A -> B -> A within one write) is
	// current again and keeps its choice
	const forget = forgetPair;
	if (forget && retired.length > 0) {
		void written.then(
			async () => {
				for (const pair of retired) {
					if (!isCurrentPair(pair, connections)) await forget(pair);
				}
			},
			() => undefined
		);
	}
	return written;
}

/**
 * Loads the list from the connected server's user store and installs the
 * persistence writer — the OWNER realm's load, called only by the realm
 * that renders the sidebar list (the full app, or the devToolSidebar
 * document). Document realms never call this: their list arrives from the
 * controller as retained channel state (applySavedConnections). Reconnects
 * re-load against the new server; a missing file is first run.
 *
 * @param client - The shell's RocketRide client.
 */
export async function loadSavedConnections(client: RocketRideClient): Promise<void> {
	const seq = ++loadSeq;
	status = 'loading';
	notify();
	// Ensure the app-data folder exists (idempotent; failure surfaces on write).
	try { await client.fsMkdir(STORE_DIR); } catch { /* already exists */ }
	let list: SavedSqlConnection[] = [];
	try {
		const raw = (await client.fsReadJson(STORE_PATH)) as SavedSqlConnection[] | null | undefined;
		if (Array.isArray(raw)) {
			// A pipeline-bound record from before addresses (projectId + source,
			// no address) cannot be reached any more: there is no developer id
			// to build its address from. It is dropped from the loaded list and
			// said so; the next commit writes the list without it.
			list = raw.filter((conn) => {
				if (conn.mode !== 'pipeline' || typeof conn.address === 'string') return true;
				console.log('[sql-ui] dropped a saved connection without an address (pre-address record)', conn.id, conn.name);
				return false;
			});
		}
	} catch (err) {
		// Only a PROVEN-missing file is first run (the store raises
		// StorageError('File not found: …')). Any other failure — transport
		// drop, malformed JSON — must NOT install the writer: the next commit
		// would persist an empty-based list and wipe the stored connections.
		const absent = err instanceof Error && /file not found/i.test(err.message);
		if (!absent) {
			if (seq !== loadSeq) return;
			console.log('[sql-ui] failed to load connections', err);
			status = 'idle';
			notify();
			return;
		}
	}
	if (seq !== loadSeq) return;
	connections = list;
	persist = (next) => client.fsWriteJson(STORE_PATH, next).then(
		() => undefined,
		(err: unknown) => {
			console.log('[sql-ui] failed to persist connections', err);
			throw err;
		},
	);
	forgetPair = (pair) => forgetDirectPair(client, pair);
	status = 'ready';
	notify();
	// Upserts that raced the load (channel saves landing while the file was
	// still being read) apply now, on top of the fresh list.
	if (pendingUpserts.length > 0) {
		const queued = pendingUpserts.splice(0);
		for (const pending of queued) upsertSavedConnection(pending.conn).then(pending.resolve, pending.reject);
	}
}

/**
 * Resets the store (app unmount); the next load starts fresh.
 *
 * Skipped while OTHER consumers still render the list: in an in-shell host
 * the frame and the devToolSidebar share this module, and the frame's
 * unmount must not wipe the list out from under the still-mounted sidebar
 * (seen as the connection list flashing empty). The caller's own React
 * children have already unsubscribed by the time its cleanup runs, so in an
 * isolated document (VS Code webview) the listener set is empty here and
 * the reset proceeds exactly as before.
 */
export function resetSavedConnections(): void {
	if (listeners.size > 0) return;
	loadSeq++;
	status = 'idle';
	connections = [];
	persist = null;
	forgetPair = null;
	for (const pending of pendingUpserts.splice(0)) pending.reject(new Error('the saved-connection list was closed before this save was written'));
	notify();
}

/**
 * Applies the controller's published list as a READ-ONLY replica — document
 * realms render from this; no writer is installed, so a mutation attempted
 * here is refused by {@link commit}. An identical list is a no-op: in-shell
 * the controller and the documents share this very store, and skipping the
 * echo is what keeps publish→apply→notify from looping.
 *
 * @param list - The controller's authoritative snapshot.
 */
export function applySavedConnections(list: SavedSqlConnection[]): void {
	if (status === 'ready' && JSON.stringify(list) === JSON.stringify(connections)) return;
	connections = list;
	status = 'ready';
	notify();
}

/**
 * Plain subscription to the list (for non-React consumers — the peer host
 * pushes changes to the sidebar mount). Returns unsubscribe.
 *
 * @param cb - Called on every change (not with the current value).
 */
export function subscribeSavedConnections(cb: () => void): () => void {
	listeners.add(cb);
	return () => { listeners.delete(cb); };
}

/**
 * The current list (pairs with subscribeSavedConnections).
 *
 * @returns The saved connections.
 */
export function getSavedConnections(): SavedSqlConnection[] {
	return connections;
}

/**
 * The store's load status (non-React consumers; pairs with
 * {@link useSavedConnectionsStatus}).
 *
 * @returns The current status.
 */
export function getSavedConnectionsStatus(): SavedConnectionsStatus {
	return status;
}

// =============================================================================
// ACTIONS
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

/** An upsert that arrived before this realm's owner load finished, and how to settle its caller. */
interface PendingUpsert {
	/** The record. */
	conn: SavedSqlConnection;
	/** Settles the caller once the queued upsert is written. */
	resolve: () => void;
	/** Fails the caller when it was not. */
	reject: (err: unknown) => void;
}

/** Upserts that arrived before this realm's owner load finished. */
const pendingUpserts: PendingUpsert[] = [];

/**
 * Inserts or replaces a connection by id — the ONE mutation path for saves,
 * running in the owner realm. An upsert landing before the owner's load has
 * installed the writer is queued and applied (and persisted) when it does —
 * a racing save is deferred, never dropped and never committed onto the
 * empty bootstrap list.
 *
 * @param conn - The full record, id included.
 * @returns Resolves once the store write landed; rejects when it failed.
 *          A save that needs nothing durable may ignore it.
 */
export function upsertSavedConnection(conn: SavedSqlConnection): Promise<void> {
	if (!persist) {
		return observed(new Promise<void>((resolve, reject) => { pendingUpserts.push({ conn, resolve, reject }); }));
	}
	const at = connections.findIndex((c) => c.id === conn.id);
	const record = withStoredOpenedFor(conn, at < 0 ? undefined : connections[at]);
	return commit(at < 0 ? [...connections, record] : connections.map((c) => (c.id === record.id ? record : c)));
}

/**
 * A saved record with the apps its pair was opened for as this store keeps
 * them: those of the stored record while the save keeps its pair (the same
 * connection and provider), none for a pair the save makes new. What the
 * save itself carries in the field is never taken.
 *
 * @param conn - The record being saved.
 * @param stored - The record the list holds under its id, if any.
 * @returns The record to store.
 */
function withStoredOpenedFor(conn: SavedSqlConnection, stored: SavedSqlConnection | undefined): SavedSqlConnection {
	if (conn.mode !== 'direct') return conn;
	const { openedFor: _carried, ...record } = conn;
	const samePair = stored?.mode === 'direct' && stored.connectionId === record.connectionId && stored.provider === record.provider;
	const openedFor = samePair ? openedForOf(stored.openedFor) : undefined;
	return openedFor ? { ...record, openedFor } : record;
}

/**
 * Notes, on the stored record of a direct pair, an app its temp pipeline is
 * being opened for, so a later retirement forgets the pair in that app's
 * namespace too. Only the owner realm notes, only while the list holds the
 * record on that pair, and only an app not noted yet.
 *
 * The note is made on the stored record in place, and subscribers are not
 * told: no view shows the field, and a new record object would restart the
 * resolve of every open document of the record. The write is best effort:
 * one that fails is logged, and the in-memory list keeps the note for this
 * realm's retirements and its next write.
 *
 * @param pair - The record and connection being opened.
 * @param appId - The app it runs for, or undefined for none.
 */
export function noteDirectOpening(pair: DirectPair, appId: string | undefined): void {
	const stored = getSavedConnection(pair.recordId);
	if (!persist || stored?.mode !== 'direct' || !isCurrentPair(pair, [stored])) return;
	const app = appId ?? null;
	const noted = openedForOf(stored.openedFor) ?? [];
	if (noted.includes(app)) return;
	stored.openedFor = [...noted, app];
	persist(connections).catch(() => undefined);
}

/**
 * Whether two records are the same in every field.
 *
 * @param a - A record.
 * @param b - Another record.
 * @returns True when they serialise alike.
 */
function sameRecord(a: SavedSqlConnection, b: SavedSqlConnection): boolean {
	return JSON.stringify(a) === JSON.stringify(b);
}

/**
 * Replaces a record with its rewrite only while the list still holds the
 * record exactly as the rewrite was made from it, and resolves once the
 * write is durable: the commit of a move into a keyring connection
 * (keyring.ts). A record edited or deleted meanwhile is left as it now is,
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
export async function replaceSavedConnectionIfUnchanged(original: SavedSqlConnection, next: SavedSqlConnection): Promise<boolean> {
	// Step 1: only the owner writes, and only over the record the move began from
	if (!persist) throw new Error(NOT_OWNER);
	const stored = getSavedConnection(original.id);
	if (!stored || !sameRecord(stored, original)) return false;

	// Step 2: the rewrite, durable before it counts
	try {
		await commit(connections.map((c) => (c.id === next.id ? next : c)));
		return true;
	} catch (err) {
		// The store still holds the original: so does the list again
		if (getSavedConnection(next.id) === next) {
			connections = connections.map((c) => (c === next ? original : c));
			notify();
		}
		throw err;
	}
}

/**
 * Removes a connection from the list.
 *
 * @param id - The connection to delete.
 */
export function deleteSavedConnection(id: string): void {
	commit(connections.filter((c) => c.id !== id));
}

/**
 * Looks a connection up by id.
 *
 * @param id - The connection id.
 * @returns The connection, or undefined.
 */
export function getSavedConnection(id: string): SavedSqlConnection | undefined {
	return connections.find((c) => c.id === id);
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Subscribes to the saved-connection list.
 *
 * @returns The current list snapshot.
 */
export function useSavedConnections(): SavedSqlConnection[] {
	return useSyncExternalStore(
		(cb) => { listeners.add(cb); return () => listeners.delete(cb); },
		() => connections,
	);
}

/**
 * Subscribes to the list's load lifecycle (the sidebar distinguishes
 * "still loading" from "genuinely empty").
 *
 * @returns The current status.
 */
export function useSavedConnectionsStatus(): SavedConnectionsStatus {
	return useSyncExternalStore(
		(cb) => { listeners.add(cb); return () => listeners.delete(cb); },
		() => status,
	);
}
