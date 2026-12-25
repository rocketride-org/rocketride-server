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
// SEVERAL TABS: each tab (or window) the user has open owns the list for
// itself, so the file has more than one writer. Every change is applied to
// the file as it is stored at that moment, by record id, never to the list
// as this realm last read it, and the list then shows what was written: the
// other tabs' records included.
//
// A file that cannot be read, or holds something else than a list, is not an
// empty list: the load fails with its reason and nothing is written.
//
// OWNERSHIP (one owner per tab): exactly one realm of a tab loads this store
// with persistence — the CONTROLLER realm, i.e. whichever document renders the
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
import { updateStoredJson } from 'shared/utils/updateStoredJson';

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
	/** Why the list could not be read, when its last load failed. */
	failure?: string;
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

/** Load lifecycle of the list ('ready' = the server store has been read, 'failed' = it could not be). */
export type SavedDatabasesStatus = 'idle' | 'loading' | 'ready' | 'failed';

let status: SavedDatabasesStatus = 'idle';
/** Why the last load failed, while the status is 'failed'. */
let failure: string | null = null;
let databases: SavedDatabase[] = [];
/** The outdated records as the sidebar names them. */
let outdated: OutdatedDatabase[] = [];
/**
 * The outdated records as stored, by their id in {@link outdated}: what a
 * later read of the file finds them again by, and never handed to anything
 * else. Only the owner realm holds any.
 */
let outdatedStored = new Map<string, unknown>();
/** The client changes are written with (installed by a load that read the list). */
let writer: RocketRideClient | null = null;
/** Settles once the last load or write asked for is done: they run one at a time. */
let turn: Promise<unknown> = Promise.resolve();
const listeners = new Set<() => void>();

/** Monotonic load counter — an outdated in-flight load never wins. */
let loadSeq = 0;

/** Why a mutation in a realm that does not own the list writes nothing. */
const NOT_OWNER = 'this document does not own the list of saved databases, so nothing was written';

function notify(): void {
	listeners.forEach((fn) => fn());
}

/**
 * Runs a load or a write after the ones asked for before it, so the list
 * always shows the last of them.
 *
 * @param run - The load or write.
 * @returns What it settles with.
 */
function inTurn<T>(run: () => Promise<T>): Promise<T> {
	const done = turn.then(run);
	turn = done.catch(() => undefined);
	return done;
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

/** One entry of the store file. */
interface StoredEntry {
	/** The id it is changed by: no other entry of the file has it. */
	id: string;
	/** The entry as stored. */
	stored: unknown;
	/** The record in its current shape, or null for an outdated one. */
	record: SavedDatabase | null;
}

/**
 * The entries of the store file. The first current record holding an id
 * keeps it. An outdated one, or another record of that id, keeps the id this
 * realm already lists it under, else its own when it is free, else gets a new
 * one. When the file holds fewer entries alike than this realm lists, another
 * tab changed one of them and nothing says which: those left get new ids, so a
 * change meant for the one that is gone never lands on another.
 *
 * @param file - What the file holds; undefined for no file.
 * @returns The entries, in the file's order.
 * @throws When the file holds something else than a list.
 */
function entriesOf(file: unknown): StoredEntry[] {
	if (file === undefined) return [];
	if (!Array.isArray(file)) throw new Error(`The file ${STORE_PATH} does not hold a list of databases.`);

	// Step 1: the current records take their ids first, so no outdated one takes them
	const taken = new Set<string>();
	const records = file.map((stored: unknown) => {
		const record = savedRecordOf(stored);
		if (!record || taken.has(record.id)) return null;
		taken.add(record.id);
		return record;
	});

	// Step 2: every other entry, by the id it is already listed under when it has one
	const bytesAt = file.map((stored: unknown, index) => (records[index] ? null : JSON.stringify(stored)));
	const listedAs = new Map<string, string[]>();
	for (const [id, was] of outdatedStored) {
		const bytes = JSON.stringify(was);
		if (!taken.has(id)) listedAs.set(bytes, [...(listedAs.get(bytes) ?? []), id]);
	}
	return file.map((stored: unknown, index) => {
		const record = records[index] ?? null;
		if (record) return { id: record.id, stored, record };
		const bytes = bytesAt[index]!;
		const ids = listedAs.get(bytes) ?? [];
		const unsure = ids.length > bytesAt.filter((other) => other === bytes).length;
		const listed = ids.find((listedId) => !taken.has(listedId));
		const own = isObject(stored) && isText(stored.id) && !taken.has(stored.id) ? stored.id : undefined;
		const id = (unsure ? undefined : (listed ?? own)) ?? `outdated-${newDatabaseId()}`;
		taken.add(id);
		return { id, stored, record };
	});
}

/**
 * Makes the list what the store file holds. A record that did not change
 * stays the same object: an open document starts its database again when its
 * record changes.
 *
 * @param entries - The file's entries.
 */
function show(entries: StoredEntry[]): void {
	const before = new Map(databases.map((db) => [db.id, db]));
	databases = entries.flatMap(({ record }) => {
		if (!record) return [];
		const was = before.get(record.id);
		return [was && JSON.stringify(was) === JSON.stringify(record) ? was : record];
	});
	const old = entries.filter((entry) => !entry.record);
	outdated = old.map(({ id, stored }) => ({ id, name: isObject(stored) && isText(stored.name) ? stored.name : 'Unnamed database' }));
	outdatedStored = new Map(old.map(({ id, stored }) => [id, stored]));
}

// =============================================================================
// WRITING
// =============================================================================

/** Why nothing can be written now: the list could not be read, or this realm does not own it. */
function whyNoWriter(): Error {
	return new Error(failure === null ? NOT_OWNER : `your saved databases could not be read: ${failure}`);
}

/**
 * Changes the store file and shows what was written. The change is applied
 * to the entries stored at that moment (and again when another tab wrote in
 * between), so it goes by id. Current records are written in their current
 * shape only, outdated ones as stored.
 *
 * @param edit - From the stored entries to the entries to store.
 * @returns Resolves once the write landed and the list shows it; rejects
 *          when nothing was written. Callers that need nothing durable may
 *          ignore it.
 */
function change(edit: (entries: StoredEntry[]) => StoredEntry[]): Promise<void> {
	return observed(inTurn(async () => {
		const client = writer;
		if (!client) throw whyNoWriter();
		let written: unknown[] | undefined;
		let edited: StoredEntry[] = [];
		try {
			written = await updateStoredJson(client, STORE_PATH, (file) => {
				edited = edit(entriesOf(file));
				return edited.map((entry) => entry.record ?? entry.stored);
			});
		} catch (err) {
			console.log('[sql-ui] failed to persist databases', err);
			throw err;
		}
		// The store was reset while the write was on its way
		if (writer !== client) return;
		// The outdated entries keep the ids this change knew them by
		outdatedStored = new Map(edited.filter((entry) => !entry.record).map(({ id, stored }) => [id, stored]));
		show(entriesOf(written));
		notify();
	}));
}

/**
 * Loads the list from the connected server's user store and installs the
 * persistence writer — the OWNER realm's load, called only by the realm
 * that renders the sidebar list (the full app, or the devToolSidebar
 * document). Document realms never call this: their list arrives from the
 * controller as retained channel state (applySavedDatabases). Reconnects
 * re-load against the new server; a missing file is first run. A file that
 * cannot be read leaves the list as it was, with the status 'failed' and
 * its reason, and refuses every change until a load succeeds.
 *
 * @param client - The shell's RocketRide client.
 * @returns Resolves once the load is over, read or failed.
 */
export function loadSavedDatabases(client: RocketRideClient): Promise<void> {
	const seq = ++loadSeq;
	status = 'loading';
	failure = null;
	notify();
	return inTurn(async () => {
		if (seq !== loadSeq) return;
		// Ensure the app-data folder exists (idempotent; failure surfaces on write).
		try { await client.fsMkdir(STORE_DIR); } catch { /* already exists */ }
		let entries: StoredEntry[];
		try {
			// Only a PROVEN-missing file is first run (the store raises
			// StorageError('File not found: …')). Any other failure — transport
			// drop, malformed JSON — is not an empty list.
			const file: unknown = await client.fsReadJson(STORE_PATH).catch((err: unknown) => {
				if (err instanceof Error && /file not found/i.test(err.message)) return undefined;
				throw err;
			});
			entries = entriesOf(file);
		} catch (err) {
			if (seq !== loadSeq) return;
			console.log('[sql-ui] failed to load databases', err);
			writer = null;
			status = 'failed';
			failure = err instanceof Error ? err.message : String(err);
			for (const pending of pendingUpserts.splice(0)) pending.reject(whyNoWriter());
			notify();
			return;
		}
		if (seq !== loadSeq) return;
		show(entries);
		for (const entry of outdated) console.log('[sql-ui] a saved database is in an older shape and needs to be set up again', entry.id, entry.name);
		writer = client;
		status = 'ready';
		notify();
		// Upserts that raced the load (channel saves landing while the file was
		// still being read) apply now, on top of the fresh list.
		for (const pending of pendingUpserts.splice(0)) upsertSavedDatabase(pending.db).then(pending.resolve, pending.reject);
	});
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
	failure = null;
	databases = [];
	outdated = [];
	outdatedStored = new Map();
	writer = null;
	for (const pending of pendingUpserts.splice(0)) pending.reject(new Error('the list of saved databases was closed before this save was written'));
	notify();
}

/**
 * Applies the controller's published list as a READ-ONLY replica — document
 * realms render from this; no writer is installed, so a mutation attempted
 * here is never written. An identical snapshot is a no-op:
 * in-shell the controller and the documents share this very store, and
 * skipping the echo is what keeps publish→apply→notify from looping.
 *
 * @param snapshot - The controller's authoritative snapshot.
 */
export function applySavedDatabases(snapshot: SavedDatabasesSnapshot): void {
	if ((status === 'ready' || status === 'failed') && JSON.stringify(snapshot) === JSON.stringify(getSavedDatabasesSnapshot())) return;
	databases = snapshot.databases;
	outdated = snapshot.outdated;
	failure = snapshot.failure ?? null;
	status = failure === null ? 'ready' : 'failed';
	notify();
}

/**
 * The list as the owner realm publishes it (pairs with
 * subscribeSavedDatabases): the records, and the outdated ones by id and
 * label alone, and why the list could not be read when it could not.
 *
 * @returns The snapshot.
 */
export function getSavedDatabasesSnapshot(): SavedDatabasesSnapshot {
	return { databases, outdated, ...(failure === null ? {} : { failure }) };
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
 * empty bootstrap list; a load that fails rejects it. The record is stored in its current shape only:
 * any other field it carries is left out.
 *
 * @param db - The full record, id included.
 * @returns Resolves once the store write landed; rejects when it failed.
 *          A save that needs nothing durable may ignore it.
 */
export function upsertSavedDatabase(db: SavedDatabase): Promise<void> {
	const record = savedRecordOf(db);
	if (!record) return observed(Promise.reject(new Error('This database is missing a field it needs, so it was not saved.')));
	if (!writer && status !== 'failed') {
		return observed(new Promise<void>((resolve, reject) => { pendingUpserts.push({ db: record, resolve, reject }); }));
	}
	const saved: StoredEntry = { id: record.id, stored: record, record };
	return change((entries) => (entries.some((entry) => entry.id === saved.id)
		? entries.map((entry) => (entry.id === saved.id ? saved : entry))
		: [...entries, saved]));
}

/**
 * Removes a database, or an outdated record, from the list.
 *
 * @param id - The database to delete.
 * @returns Resolves once the store write landed; rejects when it failed, and
 *          the list still holds it, or when another tab changed one of several
 *          outdated records stored alike, so which one was meant is not known
 *          and none was removed (the list then shows those left).
 */
export function deleteSavedDatabase(id: string): Promise<void> {
	let unsure = false;
	return observed(change((entries) => {
		const meant = outdatedStored.has(id) ? JSON.stringify(outdatedStored.get(id)) : undefined;
		unsure = meant !== undefined && !entries.some((entry) => entry.id === id) && entries.some((entry) => !entry.record && JSON.stringify(entry.stored) === meant);
		return entries.filter((entry) => entry.id !== id);
	}).then(() => {
		if (unsure) throw new Error('another tab changed a database just like it. Check the list, and remove it again if it is still there.');
	}));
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

/**
 * Subscribes to why the list could not be read.
 *
 * @returns The reason while the last load failed, else null.
 */
export function useSavedDatabasesFailure(): string | null {
	return useSyncExternalStore(
		(cb) => { listeners.add(cb); return () => listeners.delete(cb); },
		() => failure,
	);
}
