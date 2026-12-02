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
 * @param deferred - Hold the read until `release()` is called.
 * @returns The client, its writes and the release hook.
 */
function fakeStore(read: unknown, deferred = false) {
	const writes: Array<[string, unknown]> = [];
	let release = (): void => undefined;
	const gate = deferred ? new Promise<void>((resolve) => { release = resolve; }) : Promise.resolve();
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async () => {
			await gate;
			if (read instanceof Error) throw read;
			return read;
		},
		fsWriteJson: async (path: string, value: unknown) => { writes.push([path, structuredClone(value)]); },
	} as unknown as RocketRideClient;
	return { client, writes, release: () => release() };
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

	it('lands an upsert queued before the load', async () => {
		const fake = fakeStore([A], true);
		const loading = store.load(fake.client);
		store.upsert(B);
		assert.deepEqual(store.list(), []);
		fake.release();
		await loading;
		assert.deepEqual(store.list(), [A, B]);
		assert.deepEqual(fake.writes, [[PATH, [A, B]]]);
	});
});

describe('replica realm', () => {
	it('applies the published list, ignores an identical one, and never writes', () => {
		let notified = 0;
		store.apply([A]);
		const off = store.subscribe(() => { notified += 1; });
		store.apply([{ ...A }]);
		store.remove('a');
		off();
		assert.equal(notified, 0);
		assert.deepEqual(store.list(), [A]);
	});
});
