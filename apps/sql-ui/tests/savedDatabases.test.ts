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
// SAVED DATABASES — a saved database names a keyring connection by name
// =============================================================================
//
// What these prove: a direct record holds its label, the database kind, the
// keyring connection's type, name and owner level, and the database, and
// nothing else survives a load and a write; a record in an older shape is
// reported as needing to be set up again and is never opened; the temporary
// pipeline's database node names the connection, and nothing is chosen in
// the keyring first; a run whose connection belongs to another owner than
// the record says stops before anything runs; a refused start's one button
// opens the connection screen as its reason needs; a change made in one tab
// keeps what another tab stored; and a file that cannot be read, or holds no
// list, is reported and never written over.
// =============================================================================

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'rocketride';
import type { SavedDatabase } from '../src/connect';
import * as saved from '../src/connect/savedDatabases';
import * as resolver from '../src/connect/resolver';
import { consentActionOf, paneRequestFor } from '../src/sqlBridge';

// =============================================================================
// FIXTURES
// =============================================================================

/** A direct record in the current shape. */
const RECORD = {
	id: 'r1',
	name: 'Inventory',
	mode: 'direct',
	provider: 'rocketride.db_mysql',
	connection: { type: 'mysql', name: 'Sales DB', level: 'user' },
	database: 'sales',
};

/** The same record with fields a current record never keeps: a keyring row id, a login and a node config. */
const STRAY = { ...RECORD, connectionId: 'row-7', host: 'db.local', user: 'root', password: 'pw-123', config: {} };

/** A direct record saved before names: a keyring row id and a node config holding a password. */
const OLD_DIRECT = {
	id: 'o1',
	name: 'Old shop',
	mode: 'direct',
	provider: 'rocketride.db_postgres',
	config: { host: 'db.example.com', user: 'shop', password: 'old-secret', database: 'shop' },
	connectionId: 'row-1',
};

/** A pipeline-bound record saved before addresses: no address to call. */
const OLD_PIPELINE = { id: 'o2', name: 'Old orders', mode: 'pipeline', pipelineName: 'Orders', nodeId: 'db_1', projectId: 'p1', source: 'src' };

/** A pipeline-bound record in the current shape. */
const PIPELINE = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.orders', pipelineName: 'Orders', nodeId: 'db_postgres_1' };

/** The store file of a {@link storeClient}: what another tab changes, and what makes its calls fail. */
interface StoreFile {
	/** What it holds, as JSON; undefined: there is no file. */
	json: string | undefined;
	/** The version the server gives it. */
	version: number;
	/** What every read is refused with, when set. */
	readError?: Error;
}

/**
 * A client whose user store holds `stored`, versioned as the server does, and records the bytes of every write.
 *
 * @param stored - What the store file holds; undefined for no file.
 * @returns The client, the writes and the file.
 */
function storeClient(stored: unknown): { client: RocketRideClient; writes: unknown[][]; file: StoreFile } {
	const writes: unknown[][] = [];
	const file: StoreFile = { json: JSON.stringify(stored), version: 1 };
	const read = (): unknown => {
		if (file.readError) throw file.readError;
		if (file.json === undefined) throw new Error('File not found: .workspace/rocketride.sql.json');
		return JSON.parse(file.json);
	};
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async () => read(),
		fsReadJsonVersioned: async () => ({ value: read(), version: String(file.version) }),
		fsWriteJsonVersioned: async (_path: string, value: unknown, options?: { ifVersion?: string | null }) => {
			const current = file.json === undefined ? null : String(file.version);
			if (options?.ifVersion !== undefined && options.ifVersion !== current) throw Object.assign(new Error('changed'), { code: 'STORE_VERSION_MISMATCH' });
			file.json = JSON.stringify(value);
			file.version += 1;
			writes.push(JSON.parse(file.json) as unknown[]);
			return String(file.version);
		},
	} as unknown as RocketRideClient;
	return { client, writes, file };
}

/**
 * Another tab's write of the whole file.
 *
 * @param file - The store file.
 * @param value - What that tab stores.
 */
function otherTabStores(file: StoreFile, value: unknown): void {
	file.json = JSON.stringify(value);
	file.version += 1;
}

/**
 * A client that starts temp pipelines: every keyring call is recorded by name, every start's spec is
 * kept, and each start answers a new control whose database node uses `bound`.
 *
 * @param bound - What the reply's `credentials` says of the database node.
 * @returns The client and what it recorded.
 */
function startClient(bound: unknown): { client: RocketRideClient; keyringCalls: string[]; specs: Array<{ pipeline: { components: Array<{ id: string; provider: string; config: Record<string, unknown> }> } }>; stopped: string[] } {
	const keyringCalls: string[] = [];
	const specs: Array<{ pipeline: { components: Array<{ id: string; provider: string; config: Record<string, unknown> }> } }> = [];
	const stopped: string[] = [];
	let started = 0;
	const credentials = new Proxy({}, {
		get: (_target, name) => async (...args: unknown[]) => {
			keyringCalls.push(String(name));
			return { args };
		},
	});
	const client = {
		getAccountInfo: () => ({ organization: { developerId: 'acme' } }),
		credentials,
		getService: async () => ({ properties: [{ name: 'database', path: 'database' }] }),
		use: async (spec: (typeof specs)[number]) => {
			specs.push(spec);
			started += 1;
			return { token: `ctl-${started}`, ignored: [], converged: 'started', credentials: { db_mysql_1: bound } };
		},
		terminate: async (address: string) => { stopped.push(address); },
		validate: async () => ({ errors: [], warnings: [] }),
	} as unknown as RocketRideClient;
	return { client, keyringCalls, specs, stopped };
}

beforeEach(() => saved.resetSavedDatabases());
afterEach(() => saved.resetSavedDatabases());

// =============================================================================
// THE RECORD
// =============================================================================

describe('a saved direct record', () => {
	it('round-trips in the current shape, holding no secret and no keyring row id', async () => {
		const store = storeClient([STRAY]);
		await saved.loadSavedDatabases(store.client);

		// Loaded: only the fields a record keeps
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [RECORD]);

		// Written back: the same, and nothing of the stray fields reaches the file
		await saved.upsertSavedDatabase(saved.getSavedDatabase('r1')!);
		const written = store.writes.at(-1)!;
		assert.deepEqual(written, [RECORD]);
		const bytes = JSON.stringify(written);
		for (const absent of ['row-7', 'pw-123', 'db.local', 'connectionId', 'password', 'config']) assert.ok(!bytes.includes(absent), `${absent} is not written`);
	});

	it('round-trips a record that names no database, whose connection names it (ClickHouse), and reads an empty database as no record', async () => {
		const { database: _dropped, ...bare } = RECORD;
		const clickhouse = { ...bare, id: 'r2', provider: 'rocketride.db_clickhouse', connection: { type: 'clickhouse', name: 'Analytics', level: 'user' } };
		const store = storeClient([clickhouse, { ...RECORD, id: 'r3', name: 'Empty', database: '' }]);
		await saved.loadSavedDatabases(store.client);
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [clickhouse]);
		assert.deepEqual(saved.getOutdatedDatabases(), [{ id: 'r3', name: 'Empty' }]);
		await saved.upsertSavedDatabase(saved.getSavedDatabase('r2')!);
		assert.deepEqual(store.writes.at(-1)![0], clickhouse);
	});

	it('reports a record in an older shape as needing to be set up again, and uses nothing of it', async () => {
		const store = storeClient([OLD_DIRECT, OLD_PIPELINE, PIPELINE]);
		await saved.loadSavedDatabases(store.client);

		// Nothing of the old records is in the list a view opens from
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [PIPELINE]);

		// They are named as needing to be set up again, by id and label only: no setting crosses
		assert.deepEqual(saved.getOutdatedDatabases(), [{ id: 'o1', name: 'Old shop' }, { id: 'o2', name: 'Old orders' }]);
		assert.deepEqual(saved.getSavedDatabasesSnapshot().outdated, [{ id: 'o1', name: 'Old shop' }, { id: 'o2', name: 'Old orders' }]);

		// The file keeps them as stored until they are set up again or deleted
		await saved.upsertSavedDatabase({ ...PIPELINE, name: 'Orders (renamed)' } as SavedDatabase);
		const written = JSON.stringify(store.writes.at(-1));
		assert.ok(written.includes(JSON.stringify(OLD_DIRECT)));
		assert.ok(written.includes(JSON.stringify(OLD_PIPELINE)));

		// Saving a record under an old record's id replaces it
		await saved.upsertSavedDatabase({ ...RECORD, id: 'o1' } as SavedDatabase);
		const replaced = store.writes.at(-1)!;
		assert.ok(!JSON.stringify(replaced).includes('old-secret'));
		assert.deepEqual(saved.getOutdatedDatabases(), [{ id: 'o2', name: 'Old orders' }]);

		// Deleting one removes it from the file
		await saved.deleteSavedDatabase('o2');
		assert.ok(!JSON.stringify(store.writes.at(-1)).includes('Old orders'));
		assert.deepEqual(saved.getOutdatedDatabases(), []);
	});

	it('gives each outdated record an id no other record holds, so a write keeps every one', async () => {
		// An old record whose own id is a fallback's, two old records alike, and a current record after them
		const outdated = [{ ...OLD_PIPELINE, id: 'outdated-2', name: 'A' }, { ...OLD_PIPELINE, id: 'dup', name: 'B' }, { ...OLD_PIPELINE, id: 'dup', name: 'C' }, { ...OLD_PIPELINE, id: 'p1', name: 'D' }];
		const store = storeClient([...outdated, PIPELINE]);
		await saved.loadSavedDatabases(store.client);
		const ids = saved.getOutdatedDatabases().map((entry) => entry.id);
		assert.equal(new Set([...ids, PIPELINE.id]).size, ids.length + 1, JSON.stringify(ids));
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [PIPELINE]);
		await saved.upsertSavedDatabase({ ...PIPELINE, name: 'Orders (renamed)' } as SavedDatabase);
		// Each outdated record is written once, as it was stored, beside the current one
		const written = store.writes.at(-1)!;
		assert.equal(written.length, 5, JSON.stringify(written));
		assert.deepEqual(written.filter((entry) => (entry as { name?: unknown }).name !== 'Orders (renamed)'), outdated);
	});
});

// =============================================================================
// SEVERAL TABS
// =============================================================================

describe('a change made while another tab changed the list', () => {
	/** A second record in the current shape. */
	const OTHER = { ...PIPELINE, id: 'p2', name: 'Other tab' };

	it('keeps the record the other tab added, and shows it', async () => {
		const store = storeClient([RECORD]);
		await saved.loadSavedDatabases(store.client);
		otherTabStores(store.file, [RECORD, OTHER]);
		await saved.upsertSavedDatabase(PIPELINE as SavedDatabase);
		assert.deepEqual(store.writes.at(-1), [RECORD, OTHER, PIPELINE]);
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [RECORD, OTHER, PIPELINE]);
	});

	it('does not bring back a record the other tab deleted, or undo its edit', async () => {
		const store = storeClient([RECORD, PIPELINE, OTHER]);
		await saved.loadSavedDatabases(store.client);
		const edited = { ...RECORD, name: 'Renamed elsewhere' };
		otherTabStores(store.file, [edited, OTHER]);
		await saved.deleteSavedDatabase('p2');
		assert.deepEqual(store.writes.at(-1), [edited]);
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [edited]);
	});

	it('is applied again when the other tab writes between its read and its write', async () => {
		const store = storeClient([RECORD]);
		await saved.loadSavedDatabases(store.client);
		const write = store.client.fsWriteJsonVersioned.bind(store.client);
		let raced = false;
		store.client.fsWriteJsonVersioned = async (...args) => {
			if (!raced) {
				raced = true;
				otherTabStores(store.file, [RECORD, OTHER]);
			}
			return write(...args);
		};
		await saved.upsertSavedDatabase(PIPELINE as SavedDatabase);
		assert.deepEqual(store.writes, [[RECORD, OTHER, PIPELINE]]);
	});

	it('keeps outdated records as stored, and each under the id it was listed by', async () => {
		// Two records with no id of their own, told apart by what they store
		const first = { name: 'First', mode: 'pipeline', nodeId: 'db_1' };
		const second = { name: 'Second', mode: 'pipeline', nodeId: 'db_2' };
		const store = storeClient([first, second]);
		await saved.loadSavedDatabases(store.client);
		const listed = saved.getOutdatedDatabases()[1]!;

		// The other tab removes the first and adds one; setting up the second again replaces only it
		otherTabStores(store.file, [second, OLD_DIRECT]);
		await saved.upsertSavedDatabase(PIPELINE as SavedDatabase);
		assert.deepEqual(store.writes.at(-1), [second, OLD_DIRECT, PIPELINE]);
		assert.deepEqual(saved.getOutdatedDatabases(), [listed, { id: 'o1', name: 'Old shop' }]);
		await saved.upsertSavedDatabase({ ...RECORD, id: listed.id } as SavedDatabase);
		assert.deepEqual(store.writes.at(-1), [{ ...RECORD, id: listed.id }, OLD_DIRECT, PIPELINE]);
	});

	it('deletes no other outdated record when the one meant, stored exactly like it, was set up again in the other tab', async () => {
		// Two records with no id that store the same thing
		const twin = { name: 'Twin', mode: 'pipeline', nodeId: 'db_1' };
		const store = storeClient([twin, twin]);
		await saved.loadSavedDatabases(store.client);
		const first = saved.getOutdatedDatabases()[0]!;
		otherTabStores(store.file, [RECORD, twin]);
		await assert.rejects(saved.deleteSavedDatabase(first.id), /another tab changed a database just like it/);
		assert.deepEqual(JSON.parse(store.file.json!), [RECORD, twin]);
		assert.equal(saved.getOutdatedDatabases().length, 1);

		// The one left is deleted by the id it is now listed under
		await saved.deleteSavedDatabase(saved.getOutdatedDatabases()[0]!.id);
		assert.deepEqual(JSON.parse(store.file.json!), [RECORD]);
	});

	it('deletes both of two outdated records stored alike, one after the other', async () => {
		const twin = { name: 'Twin', mode: 'pipeline', nodeId: 'db_1' };
		const store = storeClient([twin, twin]);
		await saved.loadSavedDatabases(store.client);
		const [first, second] = saved.getOutdatedDatabases();
		await Promise.all([saved.deleteSavedDatabase(first!.id), saved.deleteSavedDatabase(second!.id)]);
		assert.deepEqual(JSON.parse(store.file.json!), []);
	});

	it('leaves an unchanged record the same object, so its open document stays as it is', async () => {
		const store = storeClient([RECORD]);
		await saved.loadSavedDatabases(store.client);
		const before = saved.getSavedDatabase('r1');
		await saved.upsertSavedDatabase(PIPELINE as SavedDatabase);
		assert.equal(saved.getSavedDatabase('r1'), before);
	});

	it('keeps two saves made at once in one tab, and the first of all in a store with no file', async () => {
		const store = storeClient(undefined);
		await saved.loadSavedDatabases(store.client);
		await Promise.all([saved.upsertSavedDatabase(RECORD as SavedDatabase), saved.upsertSavedDatabase(PIPELINE as SavedDatabase)]);
		assert.deepEqual(store.writes.at(-1), [RECORD, PIPELINE]);
	});
});

// =============================================================================
// A FILE THAT CANNOT BE READ
// =============================================================================

describe('a store file that cannot be read', () => {
	it('that holds no list is reported, and nothing is written over it', async () => {
		const stored = { connections: [RECORD], note: 'by hand' };
		const store = storeClient(stored);
		await saved.loadSavedDatabases(store.client);
		assert.equal(saved.getSavedDatabasesStatus(), 'failed');
		assert.match(saved.getSavedDatabasesSnapshot().failure ?? '', /does not hold a list of databases/);
		await assert.rejects(saved.upsertSavedDatabase(PIPELINE as SavedDatabase), /could not be read: .*does not hold a list/);
		await assert.rejects(saved.deleteSavedDatabase('r1'), /could not be read/);
		assert.deepEqual(store.writes, []);
		assert.equal(store.file.json, JSON.stringify(stored));
	});

	it('refuses a save that waited for the load, and saves again once a load succeeds', async () => {
		const store = storeClient([RECORD]);
		store.file.readError = new Error('File is not valid JSON: .workspace/rocketride.sql.json');
		const waiting = saved.upsertSavedDatabase(PIPELINE as SavedDatabase);
		await saved.loadSavedDatabases(store.client);
		await assert.rejects(waiting, /could not be read: File is not valid JSON/);
		assert.deepEqual(store.writes, []);

		delete store.file.readError;
		await saved.loadSavedDatabases(store.client);
		assert.equal(saved.getSavedDatabasesStatus(), 'ready');
		assert.equal(saved.getSavedDatabasesSnapshot().failure, undefined);
		await saved.upsertSavedDatabase(PIPELINE as SavedDatabase);
		assert.deepEqual(store.writes, [[RECORD, PIPELINE]]);
	});

	it('that turned into something else after the load refuses the save, and the list stays', async () => {
		const store = storeClient([RECORD]);
		await saved.loadSavedDatabases(store.client);
		otherTabStores(store.file, { not: 'a list' });
		await assert.rejects(saved.upsertSavedDatabase(PIPELINE as SavedDatabase), /does not hold a list/);
		assert.deepEqual(store.writes, []);
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [RECORD]);
	});

	it('is told to the documents, which show the reason', () => {
		saved.applySavedDatabases({ databases: [], outdated: [], failure: 'no answer' });
		assert.equal(saved.getSavedDatabasesStatus(), 'failed');
		saved.applySavedDatabases({ databases: [], outdated: [] });
		assert.equal(saved.getSavedDatabasesStatus(), 'ready');
	});

	it('lists an entry that is no record at all as one to set up again', async () => {
		const store = storeClient([null, RECORD]);
		await saved.loadSavedDatabases(store.client);
		assert.deepEqual(saved.getSavedDatabasesSnapshot().databases, [RECORD]);
		assert.deepEqual(saved.getOutdatedDatabases().map((entry) => entry.name), ['Unnamed database']);
	});
});

// =============================================================================
// THE TEMPORARY PIPELINE
// =============================================================================

describe('the temporary pipeline of a direct record', () => {
	it('names the connection in its database node, and starts nothing else', async () => {
		await saved.loadSavedDatabases(storeClient([STRAY]).client);
		const fake = startClient({ id: 'k1', name: 'Sales DB', level: 'user' });
		try {
			await resolver.resolveEndpoint(fake.client, saved.getSavedDatabase('r1')!);
		} catch {
			// What the start refused is asserted on below
		}
		assert.equal(fake.specs.length, 1);
		const node = fake.specs[0]?.pipeline.components.find((c) => c.provider === 'rocketride.db_mysql');
		assert.deepEqual(node?.config, { connection: 'Sales DB', database: 'sales', allow_execute: true });
	});

	it('makes no keyring call before it starts', async () => {
		await saved.loadSavedDatabases(storeClient([STRAY]).client);
		const fake = startClient({ id: 'k1', name: 'Sales DB', level: 'user' });
		try {
			await resolver.resolveEndpoint(fake.client, saved.getSavedDatabase('r1')!);
		} catch {
			// Only the keyring calls matter here
		}
		assert.deepEqual(fake.keyringCalls, []);
	});
});

// =============================================================================
// WHOSE CONNECTION THE RUN GOT
// =============================================================================

describe('whose connection the run got', () => {
	it('stops a run whose connection belongs to another owner than the record says, before anything runs', async () => {
		await saved.loadSavedDatabases(storeClient([STRAY]).client);
		const fake = startClient({ id: 'k9', name: 'Sales DB', level: 'team' });
		let caught: { message?: string; code?: unknown; levelChange?: unknown } | undefined;
		try {
			await resolver.resolveEndpoint(fake.client, saved.getSavedDatabase('r1')!);
		} catch (err) {
			caught = err as typeof caught;
		}
		assert.equal(caught?.code, 'SQL_CONNECTION_LEVEL_CHANGED');
		assert.deepEqual(caught?.levelChange, { saved: 'user', found: { id: 'k9', name: 'Sales DB', level: 'team' } });
		assert.equal(caught?.message, 'The name "Sales DB" now finds your team\'s connection; when Inventory was saved it found yours. Nothing was run.');
		// The run this call started is stopped, and the endpoint holds no address
		assert.deepEqual(fake.stopped, ['ctl-1']);
		assert.equal(resolver.endpointForDatabase(saved.getSavedDatabase('r1')!).address, '');
	});

	it('uses a run whose connection belongs to the owner the record says', async () => {
		await saved.loadSavedDatabases(storeClient([STRAY]).client);
		const fake = startClient({ id: 'k1', name: 'Sales DB', level: 'user' });
		let address: string | undefined;
		try {
			address = (await resolver.resolveEndpoint(fake.client, saved.getSavedDatabase('r1')!)).address;
		} catch {
			// A refusal leaves no address
		}
		assert.equal(address, 'ctl-1');
		assert.deepEqual(fake.stopped, []);
		await resolver.releaseDirectEndpoint(fake.client, resolver.endpointKeyForDatabase(saved.getSavedDatabase('r1')!));
	});
});

// =============================================================================
// A REFUSED START
// =============================================================================

describe('the button of a refused start', () => {
	/** The pane request and label a refusal's entry gives. */
	const requestFor = (missing: { reason: string; type: string; name?: string; credentialId?: string }, connection?: { id: string; canEdit: boolean }): unknown => paneRequestFor(missing, connection);

	it('adds a connection of the name when none is found', () => {
		assert.deepEqual(requestFor({ reason: 'name_not_found', type: 'mysql', name: 'Sales DB' }), { request: { mode: 'add', type: 'mysql', name: 'Sales DB' }, label: 'Add connection…' });
		assert.deepEqual(requestFor({ reason: 'no_connection_name', type: 'mysql' }), { request: { mode: 'add', type: 'mysql' }, label: 'Add connection…' });
	});

	it('edits a connection the person may change, and views one they may not', () => {
		for (const reason of ['connection_disabled', 'sign_in_needed', 'not_allowed', 'connection_mismatch']) {
			const missing = { reason, type: 'mysql', name: 'Sales DB', credentialId: 'k1' };
			assert.deepEqual(requestFor(missing, { id: 'k1', canEdit: true }), { request: { mode: 'edit', connectionId: 'k1' }, label: 'Edit connection…' });
			assert.deepEqual(requestFor(missing, { id: 'k1', canEdit: false }), { request: { mode: 'view', connectionId: 'k1' }, label: 'View connection…' });
			// A connection the person cannot see has no screen to open
			assert.equal(requestFor(missing, undefined), null);
		}
	});

	it('offers nothing for a refusal no connection screen fixes', () => {
		assert.equal(requestFor({ reason: 'no_keyring', type: 'mysql', name: 'Sales DB' }), null);
		assert.equal(requestFor({ reason: 'unavailable', type: 'mysql', name: 'Sales DB' }, { id: 'k1', canEdit: true }), null);
	});

	it('offers the consent dialog for a refusal that waits only for an answer, and no connection screen', () => {
		const question = {
			subject: { kind: 'app' as const, publisherOrgId: 'o-rr', publisher: 'rocketride', name: 'rocketride.sql', version: 3 },
			uses: [{ node: 'db_mysql_1', type: 'mysql', name: 'Sales DB', level: 'user' as const, connectionId: 'k1', settings: {}, platformNode: true, answerable: true, granted: false }],
		};
		const missing = { reason: 'consent_needed', type: 'mysql', name: 'Sales DB', text: 'Sales DB (yours) has not been allowed for this agent' };
		const waiting = { message: missing.text, code: 'TASK_AUTH_REQUIRED', missing, consent: question };
		assert.deepEqual(consentActionOf(waiting), { label: 'Review and allow…', question });
		assert.equal(requestFor(missing, { id: 'k1', canEdit: true }), null);
		// A refusal with no question, or any other, has no consent button
		assert.equal(consentActionOf({ message: missing.text, code: 'TASK_AUTH_REQUIRED', missing }), null);
		assert.equal(consentActionOf({ message: 'no', code: 'TASK_AUTH_REQUIRED', missing: { reason: 'name_not_found', type: 'mysql', name: 'Sales DB', text: 'no' } }), null);
	});
});
