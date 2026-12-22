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

/**
 * A save that must have settled by now: one left waiting fails the test
 * instead of hanging the suite.
 *
 * @param save - The save's promise.
 * @returns Its outcome.
 */
function settled(save: Promise<void>): Promise<void> {
	return Promise.race([save, new Promise<void>((_resolve, reject) => { setImmediate(() => reject(new Error('still waiting'))); })]);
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
		await assert.rejects(settled(saved), /socket hang up/);
		const up = fakeStore([B]);
		await store.load(up.client);
		assert.deepEqual(store.list(), [B]);
		assert.deepEqual(up.writes, []);
	});
});

describe('saves around a load that fails or a reset', () => {
	it('fails a waiting save when the store is reset', async () => {
		const saved = store.upsert(A);
		store.reset();
		await assert.rejects(settled(saved), /closed before this save was written/);
	});

	it('fails a save made after a load failed, and does not write it later', async () => {
		await store.load(fakeStore([A]).client);
		await store.load(fakeStore(new Error('socket hang up')).client);
		await assert.rejects(settled(store.upsert(B)), /socket hang up/);
		const up = fakeStore([A]);
		await store.load(up.client);
		assert.deepEqual(up.writes, []);
	});

	it('queues saves again once the next load starts, or the store is reset', async () => {
		const down = fakeStore(new Error('socket hang up')).client;
		const up = fakeStore([A]);
		await store.load(down);
		const reload = store.load(up.client);
		const during = store.upsert(B);
		await reload;
		await settled(during);

		await store.load(down);
		store.reset();
		const before = store.upsert(B);
		await store.load(up.client);
		await settled(before);
		assert.deepEqual(up.writes, [[PATH, [A, B]], [PATH, [A, B]]]);
	});

	it('keeps saves waiting when only an outdated load fails', async () => {
		let fail!: (err: Error) => void;
		const outdated = store.load(fakeStore(new Promise((_resolve, reject) => { fail = reject; })).client);
		const saved = store.upsert(A);
		let release!: () => void;
		const current = fakeStore(new Promise((resolve) => { release = () => resolve([B]); }));
		const reload = store.load(current.client);
		fail(new Error('socket hang up'));
		await outdated;
		const later = store.upsert({ ...A, name: 'A2' });
		release();
		await reload;
		await settled(saved);
		await settled(later);
		assert.deepEqual(current.writes, [[PATH, [B, A]], [PATH, [B, { ...A, name: 'A2' }]]]);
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
