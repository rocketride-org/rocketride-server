// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer bridge — the controller publishes and commits, the document side
 * applies a replica, and dispose() leaves nothing wired.
 */

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ToolChannel } from 'shell';
import type { RocketRideClient } from 'rocketride';
import { createExplorerBridge } from './bridge';
import { createActiveKeyStore } from './navigation';
import { createEndpointOpsClient, serveEndpointOps } from './ops';
import { createSavedConnectionsStore } from './savedConnections';

type Conn = { id: string; name: string };

const store = createSavedConnectionsStore<Conn>({ storePath: '.workspace/test.json', logPrefix: '[test]', log: () => undefined });
const active = createActiveKeyStore();
const OPS = { resolve: 'x.resolve', release: 'x.release', save: 'x.save' };
const bridge = createExplorerBridge<Conn>({
	store,
	active,
	serveOps: (channel) => serveEndpointOps(channel, OPS, {
		get: store.get,
		resolve: async () => { throw new Error('unused'); },
		release: async () => undefined,
		save: store.upsert,
	}),
	sendSave: (channel, conn) => createEndpointOpsClient<never, Conn>(channel, OPS).saveConnection(conn),
});

const A: Conn = { id: 'a', name: 'A' };
const B: Conn = { id: 'b', name: 'B' };

/**
 * A fake channel that records publishes and sends and counts live listeners.
 *
 * @returns The channel, its records and a hook to play the other side.
 */
function fakeChannel() {
	const published: Array<[string, unknown]> = [];
	const sent: Array<[string, unknown]> = [];
	const listeners = new Map<string, Set<(value: unknown) => void>>();
	const served = new Map<string, (params: unknown) => unknown>();
	const add = (key: string, cb: (value: unknown) => void): (() => void) => {
		const set = listeners.get(key) ?? new Set();
		listeners.set(key, set);
		set.add(cb);
		return () => { set.delete(cb); };
	};
	const channel = {
		publishState: (topic: string, snapshot: unknown) => { published.push([topic, snapshot]); },
		onState: (topic: string, cb: (snapshot: unknown) => void) => add(`state:${topic}`, cb),
		sendEvent: (name: string, payload?: unknown) => { sent.push([name, payload]); },
		onEvent: (name: string, cb: (payload: unknown) => void) => add(`event:${name}`, cb),
		serveOp: (op: string, cb: (params: unknown) => unknown) => {
			served.set(op, cb);
			const off = add(`op:${op}`, cb);
			return () => { served.delete(op); off(); };
		},
		call: async (op: string, params?: unknown) => {
			const handler = served.get(op);
			if (!handler) throw new Error(`no handler for ${op}`);
			return handler(params);
		},
	} as unknown as ToolChannel;
	return {
		channel,
		published,
		sent,
		live: () => [...listeners.values()].reduce((n, set) => n + set.size, 0),
		deliver: (key: string, value: unknown) => listeners.get(key)?.forEach((cb) => cb(value)),
	};
}

beforeEach(() => {
	store.reset();
	active.set(null);
	(globalThis as { document?: unknown }).document = Object.assign(new EventTarget(), { visibilityState: 'visible' });
});

afterEach(() => {
	delete (globalThis as { document?: unknown }).document;
});

describe('controller side', () => {
	it('publishes the list once ready, and commits a save op at the owner load, answering once written', async () => {
		const fake = fakeChannel();
		const controller = bridge.createSidebarBridge({ channel: fake.channel });
		const saved = bridge.sendConnectionSave({ channel: fake.channel }, B);
		assert.deepEqual(fake.published, []);
		const writes: unknown[] = [];
		const client = {
			fsMkdir: async () => undefined,
			fsReadJson: async () => [A],
			fsWriteJson: async (_path: string, value: unknown) => { writes.push(value); },
		} as unknown as RocketRideClient;
		await store.load(client);
		await saved;
		assert.deepEqual(writes, [[A, B]]);
		assert.deepEqual(fake.published.at(-1), ['connections', [A, B]]);
		controller.dispose();
	});

	it('removes every listener on dispose()', () => {
		const fake = fakeChannel();
		const controller = bridge.createSidebarBridge({ channel: fake.channel });
		assert.ok(fake.live() > 0);
		controller.dispose();
		assert.equal(fake.live(), 0);
		store.apply([A]);
		assert.deepEqual(fake.published, []);
	});
});

describe('document side', () => {
	it('applies the published list, announces the active key, and wires once for many frames', () => {
		const fake = fakeChannel();
		const first = bridge.attachDocumentHost({ channel: fake.channel });
		const second = bridge.attachDocumentHost({ channel: fake.channel });
		fake.deliver('state:connections', [A]);
		active.set('acme.p1:db_1');
		assert.deepEqual(store.list(), [A]);
		assert.deepEqual(fake.sent, [['active', null], ['active', 'acme.p1:db_1']]);
		first();
		assert.equal(fake.live(), 1);
		second();
		assert.equal(fake.live(), 0);
	});
});
