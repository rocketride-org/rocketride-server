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
// CONNECT — SAVED DATABASES (the user's database list, two modes)
// =============================================================================
//
// A saved database is one of two records:
//  - 'pipeline': bound to a database node DISCOVERED inside a user pipeline —
//    usable only while that pipeline runs.
//  - 'direct': names the database kind (the node's provider), the keyring
//    connection the node logs in with by its TYPE and NAME, whose that
//    connection was when the record was saved, and the database on it (none
//    when the connection names the database, as ClickHouse's does); the
//    resolver starts a temporary tool pipeline on demand whose node names
//    that connection (see resolver.ts).
//
// Persistence: the list lives in the USER'S SERVER STORE
// (`@me/.workspace/rocketride.sql.json`) — a saved database describes a database
// reachable through the connected server, so its scope is per-user-per-server,
// and every host (the shell app, the App Builder preview, the VS Code tool
// mount) reads the same list. Every app the user runs can read that store,
// so a record holds no secret and no keyring row id: the host, user and
// password live in the keyring connection, which keeps them encrypted.
//
// A record is read field by field into its current shape, so nothing else a
// stored record carries is kept. A stored record that is not in a current
// shape (one saved by an older version) is OUTDATED: it is not in the list
// any view opens from, the sidebar names it as needing to be set up again by
// its id and label alone, and the file keeps it as stored until a record
// saved under its id replaces it or it is deleted. Nothing of it is used.
//
// OWNERSHIP (one writer): exactly one realm loads this store with
// persistence — the CONTROLLER realm, i.e. whichever document renders the
// sidebar list (the full app, or the devToolSidebar document in VS Code).
// Document realms never read the server file at all: the controller
// publishes the list as retained ToolChannel state and they apply it here
// as a read-only replica (applySavedDatabases — no writer installed, so
// any mutation attempted there is refused). Mutations always execute in the
// controller realm — documents hand their saves over as channel events (see
// sqlBridge), and a save that arrives before the controller's load finishes
// is queued, not dropped.
// =============================================================================

import { useSyncExternalStore } from 'react';
// The client type comes from the rocketride module itself (an MF shared
// singleton beside 'shell') — the full SDK surface, no barrel indirection.
import type { RocketRideClient } from 'rocketride';

// =============================================================================
// TYPES
// =============================================================================

/** Whose a keyring connection is: the person's own, their team's, or the organization's. */
export type ConnectionLevel = 'user' | 'team' | 'org';

/** The levels a stored record may name. */
const LEVELS: readonly ConnectionLevel[] = ['user', 'team', 'org'];

/** Fields shared by both saved-database modes. */
interface SavedDatabaseBase {
	/** Stable id (list identity, temp-pipeline naming). */
	id: string;
	/** The label the sidebar row and the workbench tab show. */
	name: string;
}

/**
 * A saved database bound to a database node of a pipe the caller can reach
 * (plan 3.6): the ADDRESS the tool call is made on and the NODE to call.
 */
export interface PipelineDatabase extends SavedDatabaseBase {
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

/** The keyring connection a direct record's node names, as the record was saved. */
export interface NamedConnection {
	/** The connection's type (`mysql`), the one the database node declares. */
	type: string;
	/** Its name: what the node's config names (`"connection": "<name>"`). */
	name: string;
	/** Whose connection that name found when the record was saved. */
	level: ConnectionLevel;
}

/** A saved database whose node the app runs itself, in a temp tool pipeline on open. */
export interface DirectDatabase extends SavedDatabaseBase {
	mode: 'direct';
	/** The database kind: the node's provider, e.g. 'rocketride.db_mysql'. */
	provider: string;
	/** The keyring connection the node logs in with, by type and name. */
	connection: NamedConnection;
	/**
	 * The database on that connection the node opens, written into the node's
	 * own setting for it. Absent for a node with no such setting, which opens
	 * the database its connection names (ClickHouse).
	 */
	database?: string;
}

/** One saved database. */
export type SavedDatabase = PipelineDatabase | DirectDatabase;

/**
 * A stored record in no current shape, as the sidebar names it: its id and
 * label, nothing else. What it stores stays in the file, never in memory
 * anywhere but this module.
 */
export interface OutdatedDatabase {
	/** Its id, or one this store made for a record that has none. */
	id: string;
	/** Its label, or a placeholder for a record that has none. */
	name: string;
}

/** The list as the owner realm publishes it to document realms. */
export interface SavedDatabasesSnapshot {
	/** The records views open from. */
	databases: SavedDatabase[];
	/** The records that need to be set up again. */
	outdated: OutdatedDatabase[];
}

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
export type SavedDatabasesStatus = 'idle' | 'loading' | 'ready';

let status: SavedDatabasesStatus = 'idle';
let databases: SavedDatabase[] = [];
/** The outdated records as the sidebar names them. */
let outdated: OutdatedDatabase[] = [];
/**
 * The outdated records as stored, by their id in {@link outdated}: written
 * back unchanged with every write, and never handed to anything else. Only
 * the owner realm holds any.
 */
let outdatedStored = new Map<string, unknown>();
/**
 * Writes the file back to the server store (installed by load): resolves
 * once the write landed, rejects when it failed.
 */
let persist: ((file: unknown[]) => Promise<void>) | null = null;
const listeners = new Set<() => void>();

/** Monotonic load counter — an outdated in-flight load never wins. */
let loadSeq = 0;

/** Why a mutation in a realm that does not own the list writes nothing. */
const NOT_OWNER = 'this document does not own the list of saved databases, so nothing was written';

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

// =============================================================================
// READING A STORED RECORD
// =============================================================================

/**
 * Whether a value is a plain object.
 *
 * @param value - Any value.
 * @returns True for a non-array object.
 */
function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Whether a value is a non-empty string.
 *
 * @param value - Any value.
 * @returns True for a string with at least one character.
 */
function isText(value: unknown): value is string {
	return typeof value === 'string' && value.length > 0;
}

/**
 * A stored record in its current shape, built field by field so nothing
 * else the stored record carries is kept.
 *
 * @param stored - One entry of the store file.
 * @returns The record, or null when the entry is in no current shape.
 */
function savedRecordOf(stored: unknown): SavedDatabase | null {
	// Step 1: every record has an id and a label
	if (!isObject(stored) || !isText(stored.id) || typeof stored.name !== 'string') return null;

	// Step 2: a pipeline-bound record names the address and the node to call
	if (stored.mode === 'pipeline') {
		if (!isText(stored.address) || !isText(stored.nodeId) || typeof stored.pipelineName !== 'string') return null;
		return {
			id: stored.id,
			name: stored.name,
			mode: 'pipeline',
			address: stored.address,
			pipelineName: stored.pipelineName,
			nodeId: stored.nodeId,
			...(isText(stored.provider) ? { provider: stored.provider } : {}),
		};
	}

	// Step 3: a direct record names its database kind, its keyring connection and the database, unless the connection names it
	if (stored.mode !== 'direct' || !isText(stored.provider) || (stored.database !== undefined && !isText(stored.database))) return null;
	const named = stored.connection;
	if (!isObject(named) || !isText(named.type) || !isText(named.name) || !LEVELS.includes(named.level as ConnectionLevel)) return null;
	return {
		id: stored.id,
		name: stored.name,
		mode: 'direct',
		provider: stored.provider,
		connection: { type: named.type, name: named.name, level: named.level as ConnectionLevel },
		...(isText(stored.database) ? { database: stored.database } : {}),
	};
}

/**
 * How the sidebar names an outdated record: its id and label, or stand-ins
 * for a record that has neither.
 *
 * @param stored - One entry of the store file.
 * @param index - Its place in the file.
 * @returns The id and label.
 */
function outdatedOf(stored: unknown, index: number): OutdatedDatabase {
	const fields = isObject(stored) ? stored : {};
	return {
		id: isText(fields.id) ? fields.id : `outdated-${index}`,
		name: isText(fields.name) ? fields.name : 'Unnamed database',
	};
}

// =============================================================================
// WRITING
// =============================================================================

/**
 * Notifies subscribers and writes the file through to the server store: the
 * list, then every outdated record as stored.
 *
 * @param next - The new list.
 * @returns Resolves once the write landed; rejects when it failed or this
 *          realm does not own the list. Callers that need nothing durable
 *          may ignore it.
 */
function commit(next: SavedDatabase[]): Promise<void> {
	// No writer = not the owner realm, or the owner's load is still in
	// flight. A commit here could never persist and would be overwritten by
	// the next load — and a commit onto the empty bootstrap list would WIPE
	// the file. Refuse; saves go through upsertSavedDatabase (which
	// queues), deletes only exist where the loaded list is on screen.
	if (!persist) {
		console.log('[sql-ui] change to the list ignored: this document does not own the saved-database list');
		return observed(Promise.reject(new Error(NOT_OWNER)));
	}
	databases = next;
	const written = observed(persist([...next, ...outdated.map((entry) => outdatedStored.get(entry.id))]));
	notify();
	return written;
}

/**
 * Forgets an outdated record: a record saved under its id replaces it, or it
 * is deleted. The caller commits.
 *
 * @param id - The record's id.
 */
function dropOutdated(id: string): void {
	if (!outdatedStored.has(id)) return;
	outdated = outdated.filter((entry) => entry.id !== id);
	outdatedStored.delete(id);
}

/**
 * Loads the list from the connected server's user store and installs the
 * persistence writer — the OWNER realm's load, called only by the realm
 * that renders the sidebar list (the full app, or the devToolSidebar
 * document). Document realms never call this: their list arrives from the
 * controller as retained channel state (applySavedDatabases). Reconnects
 * re-load against the new server; a missing file is first run.
 *
 * @param client - The shell's RocketRide client.
 */
export async function loadSavedDatabases(client: RocketRideClient): Promise<void> {
	const seq = ++loadSeq;
	status = 'loading';
	notify();
	// Ensure the app-data folder exists (idempotent; failure surfaces on write).
	try { await client.fsMkdir(STORE_DIR); } catch { /* already exists */ }
	const list: SavedDatabase[] = [];
	const old: OutdatedDatabase[] = [];
	const oldStored = new Map<string, unknown>();
	try {
		const raw: unknown = await client.fsReadJson(STORE_PATH);
		if (Array.isArray(raw)) {
			// Each entry in its current shape, or outdated: named in the
			// sidebar, kept in the file as stored, and used for nothing
			const records = raw.map(savedRecordOf);
			// The current records' ids, each kept by the first record holding it: no outdated one takes them
			const seen = new Set<string>();
			const current = new Set(records.filter((record, index) => record && records.findIndex((first) => first?.id === record.id) === index));
			for (const record of current) if (record) seen.add(record.id);
			raw.forEach((stored, index) => {
				const record = records[index];
				if (record && current.has(record)) {
					list.push(record);
					return;
				}
				// An outdated record whose id another record holds gets a fallback no record holds
				const named = outdatedOf(stored, index);
				let id = named.id;
				for (let n = 1; seen.has(id); n += 1) id = `outdated-${index}-${n}`;
				const entry = { ...named, id };
				seen.add(entry.id);
				old.push(entry);
				oldStored.set(entry.id, stored);
				console.log('[sql-ui] a saved database is in an older shape and needs to be set up again', entry.id, entry.name);
			});
		}
	} catch (err) {
		// Only a PROVEN-missing file is first run (the store raises
		// StorageError('File not found: …')). Any other failure — transport
		// drop, malformed JSON — must NOT install the writer: the next commit
		// would persist an empty-based list and wipe the stored databases.
		const absent = err instanceof Error && /file not found/i.test(err.message);
		if (!absent) {
			if (seq !== loadSeq) return;
			console.log('[sql-ui] failed to load databases', err);
			status = 'idle';
			notify();
			return;
		}
	}
	if (seq !== loadSeq) return;
	databases = list;
	outdated = old;
	outdatedStored = oldStored;
	persist = (file) => client.fsWriteJson(STORE_PATH, file).then(
		() => undefined,
		(err: unknown) => {
			console.log('[sql-ui] failed to persist databases', err);
			throw err;
		},
	);
	status = 'ready';
	notify();
	// Upserts that raced the load (channel saves landing while the file was
	// still being read) apply now, on top of the fresh list.
	if (pendingUpserts.length > 0) {
		const queued = pendingUpserts.splice(0);
		for (const pending of queued) upsertSavedDatabase(pending.db).then(pending.resolve, pending.reject);
	}
}

/**
 * Resets the store (app unmount); the next load starts fresh.
 *
 * Skipped while OTHER consumers still render the list: in an in-shell host
 * the frame and the devToolSidebar share this module, and the frame's
 * unmount must not wipe the list out from under the still-mounted sidebar
 * (seen as the database list flashing empty). The caller's own React
 * children have already unsubscribed by the time its cleanup runs, so in an
 * isolated document (VS Code webview) the listener set is empty here and
 * the reset proceeds exactly as before.
 */
export function resetSavedDatabases(): void {
	if (listeners.size > 0) return;
	loadSeq++;
	status = 'idle';
	databases = [];
	outdated = [];
	outdatedStored = new Map();
	persist = null;
	for (const pending of pendingUpserts.splice(0)) pending.reject(new Error('the list of saved databases was closed before this save was written'));
	notify();
}

/**
 * Applies the controller's published list as a READ-ONLY replica — document
 * realms render from this; no writer is installed, so a mutation attempted
 * here is refused by {@link commit}. An identical snapshot is a no-op:
 * in-shell the controller and the documents share this very store, and
 * skipping the echo is what keeps publish→apply→notify from looping.
 *
 * @param snapshot - The controller's authoritative snapshot.
 */
export function applySavedDatabases(snapshot: SavedDatabasesSnapshot): void {
	if (status === 'ready' && JSON.stringify(snapshot) === JSON.stringify(getSavedDatabasesSnapshot())) return;
	databases = snapshot.databases;
	outdated = snapshot.outdated;
	status = 'ready';
	notify();
}

/**
 * The list as the owner realm publishes it (pairs with
 * subscribeSavedDatabases): the records, and the outdated ones by id and
 * label alone.
 *
 * @returns The snapshot.
 */
export function getSavedDatabasesSnapshot(): SavedDatabasesSnapshot {
	return { databases, outdated };
}

/**
 * The records that need to be set up again, by id and label.
 *
 * @returns The outdated records.
 */
export function getOutdatedDatabases(): OutdatedDatabase[] {
	return outdated;
}

/**
 * Plain subscription to the list (for non-React consumers — the peer host
 * pushes changes to the sidebar mount). Returns unsubscribe.
 *
 * @param cb - Called on every change (not with the current value).
 */
export function subscribeSavedDatabases(cb: () => void): () => void {
	listeners.add(cb);
	return () => { listeners.delete(cb); };
}

/**
 * The store's load status (non-React consumers; pairs with
 * {@link useSavedDatabasesStatus}).
 *
 * @returns The current status.
 */
export function getSavedDatabasesStatus(): SavedDatabasesStatus {
	return status;
}

// =============================================================================
// ACTIONS
// =============================================================================

/**
 * Generates a collision-safe database id. Ids are minted by whoever BUILDS
 * the record (the editor form), so a save can open the new database's
 * workbench without waiting on the owner's commit.
 *
 * @returns A fresh database id.
 */
export function newDatabaseId(): string {
	// randomUUID exists in every host document (browser / webview).
	return typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : Math.random().toString(36).slice(2);
}

/** An upsert that arrived before this realm's owner load finished, and how to settle its caller. */
interface PendingUpsert {
	/** The record. */
	db: SavedDatabase;
	/** Settles the caller once the queued upsert is written. */
	resolve: () => void;
	/** Fails the caller when it was not. */
	reject: (err: unknown) => void;
}

/** Upserts that arrived before this realm's owner load finished. */
const pendingUpserts: PendingUpsert[] = [];

/**
 * Inserts or replaces a database by id — the ONE mutation path for saves,
 * running in the owner realm. A record saved under an outdated record's id
 * replaces that one. An upsert landing before the owner's load has
 * installed the writer is queued and applied (and persisted) when it does —
 * a racing save is deferred, never dropped and never committed onto the
 * empty bootstrap list. The record is stored in its current shape only:
 * any other field it carries is left out.
 *
 * @param db - The full record, id included.
 * @returns Resolves once the store write landed; rejects when it failed.
 *          A save that needs nothing durable may ignore it.
 */
export function upsertSavedDatabase(db: SavedDatabase): Promise<void> {
	if (!persist) {
		return observed(new Promise<void>((resolve, reject) => { pendingUpserts.push({ db, resolve, reject }); }));
	}
	const record = savedRecordOf(db);
	if (!record) return observed(Promise.reject(new Error('This database is missing a field it needs, so it was not saved.')));
	dropOutdated(record.id);
	const at = databases.findIndex((c) => c.id === record.id);
	return commit(at < 0 ? [...databases, record] : databases.map((c) => (c.id === record.id ? record : c)));
}

/**
 * Removes a database, or an outdated record, from the list.
 *
 * @param id - The database to delete.
 */
export function deleteSavedDatabase(id: string): void {
	dropOutdated(id);
	commit(databases.filter((c) => c.id !== id));
}

/**
 * Looks a database up by id.
 *
 * @param id - The database id.
 * @returns The database, or undefined.
 */
export function getSavedDatabase(id: string): SavedDatabase | undefined {
	return databases.find((c) => c.id === id);
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Subscribes to the saved-database list.
 *
 * @returns The current list snapshot.
 */
export function useSavedDatabases(): SavedDatabase[] {
	return useSyncExternalStore(
		(cb) => { listeners.add(cb); return () => listeners.delete(cb); },
		() => databases,
	);
}

/**
 * Subscribes to the records that need to be set up again.
 *
 * @returns The outdated records, by id and label.
 */
export function useOutdatedDatabases(): OutdatedDatabase[] {
	return useSyncExternalStore(
		(cb) => { listeners.add(cb); return () => listeners.delete(cb); },
		() => outdated,
	);
}

/**
 * Subscribes to the list's load lifecycle (the sidebar distinguishes
 * "still loading" from "genuinely empty").
 *
 * @returns The current status.
 */
export function useSavedDatabasesStatus(): SavedDatabasesStatus {
	return useSyncExternalStore(
		(cb) => { listeners.add(cb); return () => listeners.delete(cb); },
		() => status,
	);
}
