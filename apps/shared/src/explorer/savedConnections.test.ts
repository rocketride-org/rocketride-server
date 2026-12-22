// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Saved connections — one owner realm writes the list, every realm reads it.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'rocketride';
import { createSavedConnectionsStore } from './savedConnections';

type Conn = { id: string; name: string; address?: string };

const PATH = '.workspace/test.json';
const store = createSavedConnectionsStore<Conn>({
	storePath: PATH,
	logPrefix: '[test]',
	log: () => undefined,
	accept: (conn) => typeof conn.address === 'string',
});

const A: Conn = { id: 'a', name: 'A', address: 'acme.p1' };
const B: Conn = { id: 'b', name: 'B', address: 'acme.p2' };

/**
 * A fake client over one stored file.
 *
 * @param read - What the read answers, or an Error to throw.
 * @returns The client and its writes.
 */
function fakeStore(read: unknown) {
	const writes: Array<[string, unknown]> = [];
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async () => {
			if (read instanceof Error) throw read;
			return read;
		},
		fsWriteJson: async (path: string, value: unknown) => { writes.push([path, structuredClone(value)]); },
	} as unknown as RocketRideClient;
	return { client, writes };
}

beforeEach(() => store.reset());

describe('owner realm', () => {
	it('loads the file, drops records the filter refuses, and writes every change', async () => {
		const fake = fakeStore([{ id: 'old', name: 'Legacy' }, A]);
		await store.load(fake.client);
		assert.deepEqual(store.list(), [A]);
		store.upsert(B);
		store.remove('a');
		assert.deepEqual(fake.writes, [[PATH, [A, B]], [PATH, [B]]]);
	});

	it('treats a missing file as an empty list, and any other read failure as read-only', async () => {
		const missing = fakeStore(new Error('StorageError: File not found: .workspace/test.json'));
		await store.load(missing.client);
		store.upsert(A);
		assert.deepEqual(missing.writes, [[PATH, [A]]]);

		store.reset();
		const down = fakeStore(new Error('socket hang up'));
		await store.load(down.client);
		store.upsert(A);
		assert.deepEqual(down.writes, []);
	});

	it('lets only the newest of two overlapping loads land', async () => {
		let release!: () => void;
		const older = fakeStore(new Promise((resolve) => { release = () => resolve([A]); }));
		const newer = fakeStore([B]);
		const first = store.load(older.client);
		await store.load(newer.client);
		release();
		await first;
		store.upsert(A);
		assert.deepEqual(older.writes, []);
		assert.deepEqual(newer.writes, [[PATH, [B, A]]]);
	});

	it('holds a save made during a reload for the new client, and never writes through the previous one', async () => {
		let release!: () => void;
		const previous = fakeStore([A]);
		const next = fakeStore(new Promise((resolve) => { release = () => resolve([B]); }));
		await store.load(previous.client);
		const reload = store.load(next.client);
		const saved = store.upsert(A);
		release();
		await reload;
		await saved;
		assert.deepEqual(previous.writes, []);
		assert.deepEqual(next.writes, [[PATH, [B, A]]]);
	});

	it('leaves no writer behind when a reload fails', async () => {
		const previous = fakeStore([A]);
		await store.load(previous.client);
		await store.load(fakeStore(new Error('socket hang up')).client);
		void store.upsert(B);
		store.remove('a');
		assert.deepEqual(previous.writes, []);
	});

	it('fails a save that was waiting on a load that failed, and does not write it later', async () => {
		const down = store.load(fakeStore(new Error('socket hang up')).client);
		const saved = store.upsert(A);
		await down;
		// Raced, so a save left waiting fails here instead of hanging the suite.
		await assert.rejects(Promise.race([saved, Promise.resolve()]), /socket hang up/);
		const up = fakeStore([B]);
		await store.load(up.client);
		assert.deepEqual(store.list(), [B]);
		assert.deepEqual(up.writes, []);
	});
});

describe('replica realm', () => {
	it('applies the published list, ignores an identical one, never writes, and keeps it while a consumer renders it', () => {
		let notified = 0;
		store.apply([A]);
		const off = store.subscribe(() => { notified += 1; });
		store.apply([{ ...A }]);
		store.remove('a');
		store.reset();
		off();
		assert.equal(notified, 0);
		assert.deepEqual(store.list(), [A]);
	});
});
