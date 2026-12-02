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
// SAVED CONNECTIONS — one owner realm writes the list, every realm reads it
// =============================================================================
//
// The suite builds one store with the parameters SQL Explorer passes (its
// file and its pre-address filter), as the app builds one per realm. Every
// test starts from a reset (which only proceeds with no listeners attached)
// and asserts on what reached the fake server file.
// =============================================================================

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'rocketride';
import { createSavedConnectionsStore } from './savedConnections';

/** SQL Explorer's two record shapes. */
type SavedSqlConnection =
	| { id: string; name: string; mode: 'pipeline'; address: string; pipelineName: string; nodeId: string }
	| { id: string; name: string; mode: 'direct'; provider: string; config: Record<string, unknown> };

/** Every line the store logged, as [message, ...detail]. */
const logged: unknown[][] = [];

const store = createSavedConnectionsStore<SavedSqlConnection>({
	storePath: '.workspace/rocketride.sql.json',
	logPrefix: '[test]',
	log: (message, ...detail) => { logged.push([message, ...detail]); },
	accept: (conn) => conn.mode !== 'pipeline' || typeof conn.address === 'string',
});

const {
	apply: applySavedConnections,
	remove: deleteSavedConnection,
	get: getSavedConnection,
	list: getSavedConnections,
	status: getSavedConnectionsStatus,
	load: loadSavedConnections,
	reset: resetSavedConnections,
	subscribe: subscribeSavedConnections,
	upsert: upsertSavedConnection,
} = store;

// =============================================================================
// FAKES
// =============================================================================

/** The server file the list lives in, repeated here on purpose. */
const STORE_PATH = '.workspace/rocketride.sql.json';

/** A fake server store and what it recorded. */
interface IFakeStore {
	client: RocketRideClient;
	/** Every directory created. */
	mkdirs: string[];
	/** Every write, as [path, list]. */
	writes: Array<[string, unknown]>;
	/** Settles the pending read (when built with `deferred`). */
	release(): void;
}

/**
 * Build a fake client over one stored file.
 *
 * @param read - What `fsReadJson` answers, or an Error to throw.
 * @param deferred - Hold the read until `release()` is called.
 * @returns The fake and its records.
 */
function fakeStore(read: unknown, deferred = false): IFakeStore {
	const mkdirs: string[] = [];
	const writes: Array<[string, unknown]> = [];
	let release = (): void => undefined;
	const gate = deferred ? new Promise<void>((resolve) => { release = resolve; }) : Promise.resolve();
	const client = {
		fsMkdir: async (dir: string) => { mkdirs.push(dir); },
		fsReadJson: async () => {
			await gate;
			if (read instanceof Error) throw read;
			return read;
		},
		fsWriteJson: async (path: string, value: unknown) => { writes.push([path, JSON.parse(JSON.stringify(value))]); },
	} as unknown as RocketRideClient;
	return { client, mkdirs, writes, release: () => release() };
}

/** A pipeline-bound connection. */
const PIPE: SavedSqlConnection = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.p1', pipelineName: 'Pipeline A', nodeId: 'db_1' };

/** A direct connection. */
const DIRECT: SavedSqlConnection = { id: 'd1', name: 'Shop', mode: 'direct', provider: 'db_mysql', config: { host: 'localhost' } };

beforeEach(() => {
	resetSavedConnections();
	logged.length = 0;
});

// =============================================================================
// OWNER LOAD
// =============================================================================

describe('owner load', () => {
	it('reads the app file in the workspace folder and installs the writer', async () => {
		const fake = fakeStore([PIPE]);
		await loadSavedConnections(fake.client);
		assert.deepEqual(fake.mkdirs, ['.workspace']);
		assert.equal(getSavedConnectionsStatus(), 'ready');
		assert.deepEqual(getSavedConnections(), [PIPE]);
		upsertSavedConnection(DIRECT);
		assert.deepEqual(fake.writes, [[STORE_PATH, [PIPE, DIRECT]]]);
	});

	it('treats a missing file as first run: an empty list that can be written', async () => {
		const fake = fakeStore(new Error('StorageError: File not found: .workspace/rocketride.sql.json'));
		await loadSavedConnections(fake.client);
		assert.equal(getSavedConnectionsStatus(), 'ready');
		assert.deepEqual(getSavedConnections(), []);
		upsertSavedConnection(PIPE);
		assert.deepEqual(fake.writes, [[STORE_PATH, [PIPE]]]);
	});

	it('installs no writer when the read fails for any other reason, so nothing can wipe the file', async () => {
		const fake = fakeStore(new Error('socket hang up'));
		await loadSavedConnections(fake.client);
		assert.equal(getSavedConnectionsStatus(), 'idle');
		upsertSavedConnection(PIPE);
		deleteSavedConnection('p1');
		assert.deepEqual(fake.writes, []);
	});

	it('drops a pipeline-bound record saved before addresses and keeps the rest', async () => {
		const legacy = { id: 'old', name: 'Legacy', mode: 'pipeline', projectId: 'p', source: 's', pipelineName: 'Old', nodeId: 'db_1' };
		const fake = fakeStore([legacy, PIPE, DIRECT]);
		await loadSavedConnections(fake.client);
		assert.deepEqual(getSavedConnections(), [PIPE, DIRECT]);
		assert.equal(getSavedConnection('old'), undefined);
	});

	it('creates no folder for a file at the store root, and reads and writes that file', async () => {
		const rootStore = createSavedConnectionsStore<SavedSqlConnection>({ storePath: 'rocketride.root.json', logPrefix: '[test]', log: () => undefined });
		const reads: string[] = [];
		const fake = fakeStore([PIPE]);
		const readJson = fake.client.fsReadJson;
		(fake.client as { fsReadJson: (path: string) => Promise<unknown> }).fsReadJson = (path: string) => {
			reads.push(path);
			return readJson.call(fake.client, path);
		};
		await rootStore.load(fake.client);
		assert.deepEqual(fake.mkdirs, []);
		assert.deepEqual(reads, ['rocketride.root.json']);
		rootStore.upsert(DIRECT);
		assert.deepEqual(fake.writes, [['rocketride.root.json', [PIPE, DIRECT]]]);
	});

	it('lets only the newest of two overlapping loads land', async () => {
		const older = fakeStore([PIPE], true);
		const newer = fakeStore([DIRECT]);
		const first = loadSavedConnections(older.client);
		await loadSavedConnections(newer.client);
		older.release();
		await first;
		assert.deepEqual(getSavedConnections(), [DIRECT]);
		upsertSavedConnection(PIPE);
		assert.deepEqual(older.writes, []);
		assert.deepEqual(newer.writes, [[STORE_PATH, [DIRECT, PIPE]]]);
	});
});

// =============================================================================
// STORED FORMAT
// =============================================================================

describe('stored format', () => {
	it('writes the file as the plain array of records, byte for byte', async () => {
		// Read back as stored, a field the app no longer names included.
		const stored = '[{"id":"p1","name":"Orders","mode":"pipeline","address":"acme.p1","pipelineName":"Pipeline A","nodeId":"db_1","provider":"db_postgres"}]';
		const fake = fakeStore(JSON.parse(stored));
		await loadSavedConnections(fake.client);
		upsertSavedConnection(DIRECT);
		assert.equal(fake.writes.length, 1);
		const [path, list] = fake.writes[0] as [string, unknown];
		assert.equal(path, '.workspace/rocketride.sql.json');
		assert.equal(
			JSON.stringify(list),
			'[{"id":"p1","name":"Orders","mode":"pipeline","address":"acme.p1","pipelineName":"Pipeline A","nodeId":"db_1","provider":"db_postgres"},'
				+ '{"id":"d1","name":"Shop","mode":"direct","provider":"db_mysql","config":{"host":"localhost"}}]',
		);
	});
});

// =============================================================================
// MUTATIONS
// =============================================================================

describe('mutations', () => {
	it('queues a save that lands before the owner load, then applies and writes it', async () => {
		const fake = fakeStore([PIPE], true);
		const loading = loadSavedConnections(fake.client);
		upsertSavedConnection(DIRECT);
		assert.equal(getSavedConnectionsStatus(), 'loading');
		assert.deepEqual(getSavedConnections(), []);
		fake.release();
		await loading;
		assert.deepEqual(getSavedConnections(), [PIPE, DIRECT]);
		assert.deepEqual(fake.writes, [[STORE_PATH, [PIPE, DIRECT]]]);
	});

	it('replaces a record with the same id in place', async () => {
		const fake = fakeStore([PIPE, DIRECT]);
		await loadSavedConnections(fake.client);
		const renamed = { ...PIPE, name: 'Orders (prod)' };
		upsertSavedConnection(renamed);
		assert.deepEqual(getSavedConnections(), [renamed, DIRECT]);
	});

	it('deletes by id and writes the shorter list', async () => {
		const fake = fakeStore([PIPE, DIRECT]);
		await loadSavedConnections(fake.client);
		deleteSavedConnection('p1');
		assert.deepEqual(fake.writes, [[STORE_PATH, [DIRECT]]]);
	});
});

// =============================================================================
// READ-ONLY REPLICA
// =============================================================================

describe('read-only replica', () => {
	it('applies the published list, and refuses a delete because no writer is installed', () => {
		applySavedConnections([PIPE, DIRECT]);
		assert.equal(getSavedConnectionsStatus(), 'ready');
		deleteSavedConnection('p1');
		assert.deepEqual(getSavedConnections(), [PIPE, DIRECT]);
	});

	it('ignores an identical list, so publish and apply cannot loop', () => {
		applySavedConnections([PIPE]);
		let notified = 0;
		const off = subscribeSavedConnections(() => { notified += 1; });
		try {
			const before = getSavedConnections();
			applySavedConnections([{ ...PIPE }]);
			assert.equal(notified, 0);
			assert.equal(getSavedConnections(), before);
			applySavedConnections([PIPE, DIRECT]);
			assert.equal(notified, 1);
		} finally {
			off();
		}
	});
});

// =============================================================================
// LOG
// =============================================================================

describe('log', () => {
	it('reports a refused commit, a failed read and a failed write through the log it is given', async () => {
		deleteSavedConnection('p1');
		const readError = new Error('socket hang up');
		await loadSavedConnections(fakeStore(readError).client);
		const writeError = new Error('disk full');
		const fake = fakeStore([]);
		(fake.client as { fsWriteJson: () => Promise<void> }).fsWriteJson = async () => { throw writeError; };
		await loadSavedConnections(fake.client);
		upsertSavedConnection(PIPE);
		await new Promise((resolve) => setImmediate(resolve));
		assert.deepEqual(logged, [
			['[test] connection mutation ignored: this document does not own the saved-connection list'],
			['[test] failed to load connections', readError],
			['[test] failed to persist connections', writeError],
		]);
	});
});

// =============================================================================
// RESET
// =============================================================================

describe('reset', () => {
	it('is skipped while another consumer still renders the list', () => {
		applySavedConnections([PIPE]);
		const off = subscribeSavedConnections(() => undefined);
		try {
			resetSavedConnections();
			assert.deepEqual(getSavedConnections(), [PIPE]);
		} finally {
			off();
		}
		resetSavedConnections();
		assert.deepEqual(getSavedConnections(), []);
		assert.equal(getSavedConnectionsStatus(), 'idle');
	});

	it('drops queued saves and the writer', async () => {
		const fake = fakeStore([]);
		await loadSavedConnections(fake.client);
		resetSavedConnections();
		upsertSavedConnection(PIPE);
		resetSavedConnections();
		const next = fakeStore([]);
		await loadSavedConnections(next.client);
		assert.deepEqual(getSavedConnections(), []);
		assert.deepEqual(fake.writes, []);
		assert.deepEqual(next.writes, []);
	});
});
