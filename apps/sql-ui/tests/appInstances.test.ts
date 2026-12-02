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
// APP INSTANCES — the stores and the bridge SQL Explorer actually ships
// =============================================================================
//
// The shared explorer suites build their own stores. These tests drive the
// app's own module-scope instances instead, so the names SQL Explorer passes
// are pinned where it passes them: the workspace preference keys, the
// statement field, the entry reader, the bounds and the budget of its
// history, the file and the pre-address filter of its saved connections,
// and the sql.* op names its controller serves and its frames call. Every
// expected value is repeated here on purpose.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import type { RocketRideClient } from 'rocketride';
import type { SavedSqlConnection } from '../src/connect';
import { getSavedConnections, loadSavedConnections, savedConnectionsStore, subscribeSavedConnections, upsertSavedConnection, useSavedConnections } from '../src/connect';
import { attachPrefs, clearForKey, setRecording } from '../src/history/historyStore';
import { emitRun } from '../src/history/runEvents';
import { createSqlOpsClient } from '../src/ops';
import { attachSqlDocumentHost, createSidebarToolBridge, sendConnectionSave } from '../src/sqlBridge';

// =============================================================================
// FAKES
// =============================================================================

/** The shell's preference accessor, as the history store takes it. */
type IPrefsApi = Parameters<typeof attachPrefs>[0];

/** The shell's tool channel, as the bridge and the ops client take it. */
type ToolChannel = Parameters<typeof createSqlOpsClient>[0];

/** Long statements of the bounds case that fit the 256 KiB history budget. */
const BULK_KEPT = 28;

/**
 * SHA-256 of both preferences as the bounds case writes them. The history
 * modules SQL Explorer shipped before the move to shared/explorer write the
 * same bytes.
 */
const WRITTEN_SHA256 = '742454d3ef79b853ced24997ff22b2dcfd9de6e6aae4eb38a76cffb577d11c0e';

/** A pipeline-bound connection. */
const PIPE: SavedSqlConnection = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.p1', pipelineName: 'Pipeline A', nodeId: 'db_1' };

/** A direct connection. */
const DIRECT: SavedSqlConnection = { id: 'd1', name: 'Shop', mode: 'direct', provider: 'db_mysql', config: { host: 'localhost' } };

/** A fake channel that records publishes and op calls, and serves registered ops. */
interface IFakeChannel {
	channel: ToolChannel;
	/** Every publishState, as [topic, snapshot]. */
	published: Array<[string, unknown]>;
	/** Every op name called. */
	called: string[];
	/** The op names currently served. */
	served(): string[];
}

/**
 * Build a fake channel.
 *
 * @returns The fake and its records.
 */
function fakeChannel(): IFakeChannel {
	const published: Array<[string, unknown]> = [];
	const called: string[] = [];
	const ops = new Map<string, (params: unknown) => unknown>();
	const channel = {
		publishState: (topic: string, snapshot: unknown) => { published.push([topic, snapshot]); },
		onState: () => () => undefined,
		sendEvent: () => undefined,
		onEvent: () => () => undefined,
		call: async (op: string, params?: unknown) => {
			called.push(op);
			const handler = ops.get(op);
			if (!handler) throw new Error(`no op ${op}`);
			return handler(params);
		},
		serveOp: (op: string, handler: (params: unknown) => unknown) => {
			ops.set(op, handler);
			return () => { ops.delete(op); };
		},
	} as unknown as ToolChannel;
	return { channel, published, called, served: () => [...ops.keys()] };
}

// =============================================================================
// HISTORY
// =============================================================================

describe('the app history store', () => {
	it('writes the sql.history and sql.historyRecording preferences, byte for byte', () => {
		const values: Record<string, unknown> = {};
		const api = {
			getPref: (key: string) => values[key],
			setPref: (key: string, value: unknown) => { values[key] = JSON.parse(JSON.stringify(value)); },
		} as IPrefsApi;
		const detach = attachPrefs(api);
		try {
			emitRun('conn-a', { id: 'a-1', sql: 'SELECT 1', at: 10, ms: 3, outcome: 'rows', rows: 1, kind: 'read' });
			// The switch writes through, carrying the batched run with it.
			setRecording('conn-b', false);
			assert.equal(
				JSON.stringify(values),
				'{"sql.history":{"conn-a":[{"id":"a-1","sql":"SELECT 1","at":10,"ms":3,"outcome":"rows","rows":1,"kind":"read"}]},'
					+ '"sql.historyRecording":{"conn-b":false}}',
			);
		} finally {
			detach();
		}
	});

	it('reads stored entries and bounds every write with SQL\'s reader, limits and budget, byte for byte', () => {
		// The first case's run is still in this module's memory; start without it.
		clearForKey('conn-a');
		const values: Record<string, unknown> = {
			'sql.history': {
				stored: [
					{ id: 's-1', sql: 'SELECT 9', at: 'bad', ms: null, rows: '3', pinned: 1, note: 5, extra: 'dropped' },
					{ id: 7, sql: 'no string id' },
					'junk',
					{ id: 's-2' },
					{ id: 's-0', sql: 'y'.repeat(9000), at: 5, pinned: true },
				],
				empty: [],
				notAList: 'x',
			},
			'sql.historyRecording': { stored: 'yes' },
		};
		const api = {
			getPref: (key: string) => values[key],
			setPref: (key: string, value: unknown) => { values[key] = JSON.parse(JSON.stringify(value)); },
		} as IPrefsApi;
		const detach = attachPrefs(api);
		try {
			// Forty long statements, older than everything below: the bag budget
			// drops the oldest of them.
			for (let i = 0; i < 40; i += 1) {
				emitRun('bulk', { id: `b-${i}`, sql: `SELECT ${i} -- ${'b'.repeat(9000)}`, at: 100 + i, ms: 1, outcome: 'rows', rows: 0, kind: 'read' });
			}
			// 101 short statements and one long failing one: the count cap keeps 100.
			for (let i = 0; i <= 100; i += 1) {
				emitRun('bounds', { id: `n-${i}`, sql: `SELECT ${i}`, at: 1000 + i, ms: 2, outcome: 'rows', rows: 1, kind: 'read' });
			}
			emitRun('bounds', { id: 'long', sql: `UPDATE t SET v = '${'v'.repeat(9000)}'`, at: 2000, ms: 3, outcome: 'error', error: 'e'.repeat(1100), kind: 'write' });
			// The switch writes through, carrying every batched run with it.
			setRecording('bounds', false);

			const history = values['sql.history'] as Record<string, Array<Record<string, unknown>>>;
			assert.deepEqual(Object.keys(history), ['stored', 'bulk', 'bounds']);
			assert.equal(
				JSON.stringify(history.stored),
				'[{"id":"s-1","sql":"SELECT 9","at":0,"ms":0,"outcome":"rows","kind":"other","pinned":true},'
					+ `{"id":"s-0","sql":"${'y'.repeat(8192)}","at":5,"ms":0,"outcome":"rows","kind":"other","pinned":true,"truncated":true}]`,
			);
			const bounds = history.bounds ?? [];
			assert.equal(bounds.length, 100);
			assert.equal((bounds[0]?.sql as string).length, 8192);
			assert.equal(bounds[0]?.truncated, true);
			assert.equal((bounds[0]?.error as string).length, 1024);
			assert.equal(bounds[99]?.sql, 'SELECT 2');
			assert.equal(history.bulk?.length, BULK_KEPT);
			assert.equal(history.bulk?.[BULK_KEPT - 1]?.id, `b-${40 - BULK_KEPT}`);
			assert.ok(JSON.stringify(history).length <= 256 * 1024);
			assert.equal(JSON.stringify(values['sql.historyRecording']), '{"bounds":false}');
			// Every byte written, pinned.
			assert.equal(createHash('sha256').update(JSON.stringify(values)).digest('hex'), WRITTEN_SHA256);
		} finally {
			detach();
		}
	});
});

// =============================================================================
// SAVED CONNECTIONS AND THE BRIDGE
// =============================================================================

describe('the app saved connections and bridge', () => {
	it('reads and writes .workspace/rocketride.sql.json and drops pre-address records', async () => {
		const mkdirs: string[] = [];
		const reads: string[] = [];
		const writes: Array<[string, string]> = [];
		const legacy = { id: 'old', name: 'Legacy', mode: 'pipeline', projectId: 'p', source: 's', pipelineName: 'Old', nodeId: 'db_1' };
		const client = {
			fsMkdir: async (dir: string) => { mkdirs.push(dir); },
			fsReadJson: async (path: string) => {
				reads.push(path);
				return [legacy, PIPE];
			},
			fsWriteJson: async (path: string, value: unknown) => { writes.push([path, JSON.stringify(value)]); },
		} as unknown as RocketRideClient;
		await loadSavedConnections(client);
		assert.deepEqual(mkdirs, ['.workspace']);
		assert.deepEqual(reads, ['.workspace/rocketride.sql.json']);
		assert.deepEqual(getSavedConnections(), [PIPE]);
		upsertSavedConnection(DIRECT);
		assert.deepEqual(writes, [[
			'.workspace/rocketride.sql.json',
			'[{"id":"p1","name":"Orders","mode":"pipeline","address":"acme.p1","pipelineName":"Pipeline A","nodeId":"db_1"},'
				+ '{"id":"d1","name":"Shop","mode":"direct","provider":"db_mysql","config":{"host":"localhost"}}]',
		]]);
	});

	it('serves sql.resolveEndpoint and sql.releaseEndpoint on the controller, and the frames call them', async () => {
		const fake = fakeChannel();
		const controller = createSidebarToolBridge({ channel: fake.channel });
		try {
			assert.deepEqual(fake.published, [['connections', [PIPE, DIRECT]]]);
			assert.deepEqual(fake.served().sort(), ['sql.releaseEndpoint', 'sql.resolveEndpoint']);
			await assert.rejects(fake.channel.call('sql.resolveEndpoint', { connId: 'missing' }), /No saved connection 'missing'\./);
			// A known connection reaches the resolver, which needs this realm's client.
			await assert.rejects(fake.channel.call('sql.resolveEndpoint', { connId: 'p1' }), /Not connected to a server\./);

			const frame = createSqlOpsClient(fake.channel);
			await assert.rejects(frame.resolveEndpoint('missing'), /No saved connection 'missing'\./);
			assert.deepEqual(fake.called.slice(-1), ['sql.resolveEndpoint']);
			frame.releaseEndpoint('acme.p1:db_1');
			assert.deepEqual(fake.called.slice(-1), ['sql.releaseEndpoint']);
		} finally {
			controller.dispose();
		}
		assert.deepEqual(fake.served(), []);
	});
});

// =============================================================================
// ONE STORE FOR THE SIDEBAR AND THE FRAME
// =============================================================================

/**
 * One realm's tool channel as the shell wires it in-shell: published state is
 * retained and replayed to late subscribers, events reach every listener, and
 * every payload is cloned on the way, as a transport would.
 *
 * @returns The channel.
 */
function loopbackChannel(): ToolChannel {
	const retained = new Map<string, unknown>();
	const states = new Map<string, Set<(snapshot: unknown) => void>>();
	const events = new Map<string, Set<(payload: unknown) => void>>();
	const add = <T>(map: Map<string, Set<T>>, key: string, cb: T): (() => void) => {
		const set = map.get(key) ?? new Set<T>();
		map.set(key, set);
		set.add(cb);
		return () => { set.delete(cb); };
	};
	return {
		publishState: (topic: string, snapshot: unknown) => {
			retained.set(topic, snapshot);
			states.get(topic)?.forEach((cb) => cb(structuredClone(snapshot)));
		},
		onState: (topic: string, cb: (snapshot: unknown) => void) => {
			const off = add(states, topic, cb);
			if (retained.has(topic)) cb(structuredClone(retained.get(topic)));
			return off;
		},
		sendEvent: (name: string, payload?: unknown) => {
			events.get(name)?.forEach((cb) => cb(structuredClone(payload)));
		},
		onEvent: (name: string, cb: (payload: unknown) => void) => add(events, name, cb),
		call: async (op: string) => { throw new Error(`no op ${op}`); },
		serveOp: () => () => undefined,
	} as unknown as ToolChannel;
}

describe('the app sidebar and frame', () => {
	it('see the same saved connections from one store, and only the owner realm writes them', async () => {
		// The sidebar (SqlSidebar.tsx) and the frame (SqlApp.tsx) both render
		// useSavedConnections from ../src/connect, which reads the app's one store.
		assert.equal(useSavedConnections, savedConnectionsStore.useList);
		assert.equal(getSavedConnections, savedConnectionsStore.list);

		const writes: Array<[string, string]> = [];
		const owner = {
			fsMkdir: async () => undefined,
			fsReadJson: async () => [PIPE],
			fsWriteJson: async (path: string, value: unknown) => { writes.push([path, JSON.stringify(value)]); },
		} as unknown as RocketRideClient;
		// The owner realm, the one rendering the sidebar list, loads the file.
		await loadSavedConnections(owner);
		const loaded = getSavedConnections();
		assert.deepEqual(loaded, [PIPE]);

		const channel = loopbackChannel();
		const notified: unknown[] = [];
		const offNotify = subscribeSavedConnections(() => { notified.push(getSavedConnections()); });
		(globalThis as { document?: unknown }).document = Object.assign(new EventTarget(), { visibilityState: 'visible' });
		const controller = createSidebarToolBridge({ channel });
		const detachFrame = attachSqlDocumentHost({ channel });
		try {
			// The frame applies a clone of the controller's retained list to
			// the store it shares with the sidebar: identical, so the sidebar's
			// list is untouched and nothing is written.
			assert.equal(getSavedConnections(), loaded);
			assert.deepEqual(notified, []);
			assert.deepEqual(writes, []);

			// The frame's editor save is committed by the controller, once, to
			// the owner's file; the replica apply of the republished list adds
			// no second write and no second change.
			sendConnectionSave({ channel }, DIRECT);
			assert.deepEqual(writes, [[
				'.workspace/rocketride.sql.json',
				'[{"id":"p1","name":"Orders","mode":"pipeline","address":"acme.p1","pipelineName":"Pipeline A","nodeId":"db_1"},'
					+ '{"id":"d1","name":"Shop","mode":"direct","provider":"db_mysql","config":{"host":"localhost"}}]',
			]]);
			assert.deepEqual(getSavedConnections(), [PIPE, DIRECT]);
			assert.equal(notified.length, 1);
		} finally {
			detachFrame();
			controller.dispose();
			offNotify();
			delete (globalThis as { document?: unknown }).document;
		}
	});
});
