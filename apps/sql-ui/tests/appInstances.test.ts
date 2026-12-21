// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * App instances — the stores and bridge SQL Explorer ships, driven through
 * its own module-scope instances so the parameters it passes stay pinned:
 * its history preference keys, statement field and bounds, its saved
 * connections file, and one store shared by the sidebar and the frame.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import type { RocketRideClient } from 'rocketride';
import type { SavedSqlConnection } from '../src/connect';
import { getSavedConnections, loadSavedConnections, resetSavedConnections, upsertSavedConnection } from '../src/connect';
import { attachPrefs, setRecording } from '../src/history/historyStore';
import { emitRun } from '../src/history/runEvents';
import { attachSqlDocumentHost, createSidebarToolBridge, sendConnectionSave } from '../src/sqlBridge';

type ToolChannel = Parameters<typeof createSidebarToolBridge>[0]['channel'];

const PATH = '.workspace/rocketride.sql.json';
const PIPE: SavedSqlConnection = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.p1', pipelineName: 'Pipeline A', nodeId: 'db_1' };
const DIRECT: SavedSqlConnection = { id: 'd1', name: 'Shop', mode: 'direct', provider: 'db_mysql', config: { host: 'localhost' } };
const BOTH = '[{"id":"p1","name":"Orders","mode":"pipeline","address":"acme.p1","pipelineName":"Pipeline A","nodeId":"db_1"},'
	+ '{"id":"d1","name":"Shop","mode":"direct","provider":"db_mysql","config":{"host":"localhost"}}]';

/**
 * A fake owner client over SQL's file.
 *
 * @param stored - What the file holds.
 * @returns The client and every [path, bytes] written.
 */
function ownerClient(stored: unknown[]) {
	const reads: string[] = [];
	const writes: Array<[string, string]> = [];
	const client = {
		fsMkdir: async () => undefined,
		fsReadJson: async (path: string) => { reads.push(path); return stored; },
		fsWriteJson: async (path: string, value: unknown) => { writes.push([path, JSON.stringify(value)]); },
	} as unknown as RocketRideClient;
	return { client, reads, writes };
}

/**
 * One realm's channel as the shell wires it in-shell: state is retained and
 * replayed to late subscribers, and every payload is cloned.
 *
 * @returns The channel.
 */
function loopbackChannel(): ToolChannel {
	const retained = new Map<string, unknown>();
	const subs = new Map<string, Set<(value: unknown) => void>>();
	const add = (key: string, cb: (value: unknown) => void): (() => void) => {
		const set = subs.get(key) ?? new Set();
		subs.set(key, set);
		set.add(cb);
		return () => { set.delete(cb); };
	};
	const emit = (key: string, value: unknown): void => subs.get(key)?.forEach((cb) => cb(structuredClone(value)));
	const served = new Map<string, (params: unknown) => unknown>();
	return {
		publishState: (topic: string, snapshot: unknown) => { retained.set(topic, snapshot); emit(`state:${topic}`, snapshot); },
		onState: (topic: string, cb: (snapshot: unknown) => void) => {
			const off = add(`state:${topic}`, cb);
			if (retained.has(topic)) cb(structuredClone(retained.get(topic)));
			return off;
		},
		sendEvent: (name: string, payload?: unknown) => emit(`event:${name}`, payload),
		onEvent: (name: string, cb: (payload: unknown) => void) => add(`event:${name}`, cb),
		serveOp: (op: string, handler: (params: unknown) => unknown) => {
			served.set(op, handler);
			return () => { served.delete(op); };
		},
		call: async (op: string, params?: unknown) => {
			const handler = served.get(op);
			if (!handler) throw new Error(`no handler for ${op}`);
			return structuredClone(await handler(structuredClone(params)));
		},
	} as unknown as ToolChannel;
}

describe('the app history store', () => {
	it('writes sql.history and sql.historyRecording with SQL\'s field and bounds, byte for byte', () => {
		const values: Record<string, unknown> = { 'sql.history': { stored: [{ id: 's-1', sql: 'SELECT 9', at: 5, pinned: true, extra: 'dropped' }] } };
		const detach = attachPrefs({
			getPref: (key: string) => values[key],
			setPref: (key: string, value: unknown) => { values[key] = JSON.parse(JSON.stringify(value)); },
		} as Parameters<typeof attachPrefs>[0]);
		try {
			for (let i = 0; i < 40; i += 1) emitRun('bulk', { id: `b-${i}`, sql: `SELECT ${i} -- ${'b'.repeat(9000)}`, at: 100 + i, ms: 1, outcome: 'rows', rows: 0, kind: 'read' });
			for (let i = 0; i <= 100; i += 1) emitRun('bounds', { id: `n-${i}`, sql: `SELECT ${i}`, at: 1000 + i, ms: 2, outcome: 'rows', rows: 1, kind: 'read' });
			emitRun('bounds', { id: 'long', sql: `UPDATE t SET v = '${'v'.repeat(9000)}'`, at: 2000, ms: 3, outcome: 'error', error: 'e'.repeat(1100), kind: 'write' });
			setRecording('bounds', false);

			const history = values['sql.history'] as Record<string, Array<Record<string, unknown>>>;
			assert.equal(JSON.stringify(history.stored), '[{"id":"s-1","sql":"SELECT 9","at":5,"ms":0,"outcome":"rows","kind":"other","pinned":true}]');
			assert.equal(history.bounds?.length, 100);
			assert.equal((history.bounds?.[0]?.sql as string).length, 8192);
			assert.equal((history.bounds?.[0]?.error as string).length, 1024);
			assert.equal(history.bulk?.length, 29);
			assert.equal(JSON.stringify(values['sql.historyRecording']), '{"bounds":false}');
			assert.equal(createHash('sha256').update(JSON.stringify(values)).digest('hex'), '5c1fbfe72a29c0fe98dc165a78f3713991fb05e41f20d04735d56bcdb3de3bbe');
		} finally {
			detach();
		}
	});
});

describe('the app saved connections', () => {
	it('reads and writes .workspace/rocketride.sql.json and drops pre-address records', async () => {
		resetSavedConnections();
		const legacy = { id: 'old', name: 'Legacy', mode: 'pipeline', projectId: 'p', source: 's', pipelineName: 'Old', nodeId: 'db_1' };
		const owner = ownerClient([legacy, PIPE]);
		await loadSavedConnections(owner.client);
		assert.deepEqual(owner.reads, [PATH]);
		assert.deepEqual(getSavedConnections(), [PIPE]);
		upsertSavedConnection(DIRECT);
		assert.deepEqual(owner.writes, [[PATH, BOTH]]);
	});

	it('are the one store the sidebar and the frame see, written only by the owner realm', async () => {
		resetSavedConnections();
		(globalThis as { document?: unknown }).document = Object.assign(new EventTarget(), { visibilityState: 'visible' });
		const channel = loopbackChannel();
		try {
			// A frame applies the controller's published list to the app's store.
			const detachReplica = attachSqlDocumentHost({ channel });
			channel.publishState('connections', [PIPE]);
			assert.deepEqual(getSavedConnections(), [PIPE]);
			detachReplica();
			resetSavedConnections();

			// The owner realm loads the file; a frame's save is committed there once.
			const owner = ownerClient([PIPE]);
			await loadSavedConnections(owner.client);
			createSidebarToolBridge({ channel });
			const detachFrame = attachSqlDocumentHost({ channel });
			await sendConnectionSave({ channel }, DIRECT);
			detachFrame();
			assert.deepEqual(owner.writes, [[PATH, BOTH]]);
			assert.deepEqual(getSavedConnections(), [PIPE, DIRECT]);
		} finally {
			delete (globalThis as { document?: unknown }).document;
		}
	});

	it('answers sql.saveConnection only once the store write has finished', async () => {
		resetSavedConnections();
		let finishWrite!: () => void;
		const client = {
			fsMkdir: async () => undefined,
			fsReadJson: async () => [PIPE],
			fsWriteJson: () => new Promise<void>((resolve) => { finishWrite = resolve; }),
		} as unknown as RocketRideClient;
		await loadSavedConnections(client);
		const channel = loopbackChannel();
		createSidebarToolBridge({ channel });
		let answered = false;
		const reply = channel.call('sql.saveConnection', { conn: DIRECT }).then(() => { answered = true; });
		await new Promise((resolve) => setImmediate(resolve));
		assert.equal(answered, false);
		finishWrite();
		await reply;
		assert.equal(answered, true);
	});
});
