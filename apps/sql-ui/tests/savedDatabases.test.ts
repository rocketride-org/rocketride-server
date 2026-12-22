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
// the keyring first; a save whose store write fails rejects for whoever asked
// for it, across the tool channel too; a run whose connection belongs to another owner than
// the record says stops before anything runs; a refused start's one button
// opens the connection screen as its reason needs.
// =============================================================================

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import type { RocketRideClient } from 'rocketride';
import { createToolChannel } from '../../../packages/shell/src/components/workspace/toolChannel';
import { createToolOpClient, createToolOpServer } from '../../../packages/shell/src/components/workspace/toolOps';
import type { SavedDatabase } from '../src/connect';
import * as saved from '../src/connect/savedDatabases';
import * as resolver from '../src/connect/resolver';
import { serveSqlOps } from '../src/ops';
import { consentActionOf, paneRequestFor, sendDatabaseSave } from '../src/sqlBridge';

/** The test runner's module loader: the shell stub is set up through it. */
const load = createRequire(__filename);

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

/**
 * A client whose user store holds `stored` and records the bytes of every write.
 *
 * @param stored - What the store file holds.
 * @returns The client and the writes.
 */
function storeClient(stored: unknown[]): { client: RocketRideClient; writes: unknown[][] } {
	const writes: unknown[][] = [];
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async () => JSON.parse(JSON.stringify(stored)),
		fsWriteJson: async (_path: string, value: unknown) => {
			writes.push(JSON.parse(JSON.stringify(value)) as unknown[]);
		},
	} as unknown as RocketRideClient;
	return { client, writes };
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
		saved.deleteSavedDatabase('o2');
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
// A FAILED WRITE
// =============================================================================

describe('a save whose store write fails', () => {
	/** Makes the store refuse its next `times` writes, then write again. */
	const refuseWrites = (client: RocketRideClient, times: number): void => {
		const write = client.fsWriteJson;
		let left = times;
		client.fsWriteJson = async (path, value) => {
			if (left-- > 0) throw new Error('the disk is full');
			return write(path, value);
		};
	};

	it('answers the editor\'s save op with the write\'s error, and the same save again with success', async () => {
		const store = storeClient([PIPELINE]);
		await saved.loadSavedDatabases(store.client);
		refuseWrites(store.client, 1);

		// The controller serves the op and the document calls it, over the shell's own tool channel
		Object.assign(load('shell'), { createToolOpClient, createToolOpServer });
		const subscribers = new Set<(message: unknown) => void>();
		const channel = createToolChannel({
			post: (message) => void setImmediate(() => subscribers.forEach((cb) => cb(message))),
			subscribe: (cb) => { subscribers.add(cb); return () => void subscribers.delete(cb); },
		});
		const stop = serveSqlOps(channel);
		const save = () => sendDatabaseSave({ channel }, RECORD as SavedDatabase);
		await assert.rejects(save(), /^Error: the disk is full$/);
		assert.deepEqual(store.writes, []);

		await save();
		assert.deepEqual(store.writes, [[PIPELINE, RECORD]]);
		stop();
	});

	it('fails only the save it belongs to among those that waited for the list to load', async () => {
		const store = storeClient([]);
		refuseWrites(store.client, 1);
		const waiting = Promise.allSettled([saved.upsertSavedDatabase(RECORD as SavedDatabase), saved.upsertSavedDatabase(PIPELINE as SavedDatabase)]);
		await saved.loadSavedDatabases(store.client);
		assert.deepEqual(await waiting, [{ status: 'rejected', reason: new Error('the disk is full') }, { status: 'fulfilled', value: undefined }]);
		assert.equal(store.writes.length, 1);
		assert.ok(JSON.stringify(store.writes[0]).includes(JSON.stringify(PIPELINE)));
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
