// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer bridge — the controller publishes and commits, and the document
 * side applies a replica.
 */

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { ConnectionManager } from 'shell';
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
		resolve: async () => { throw Object.assign(new Error('no connection'), { code: 'TASK_AUTH_REQUIRED' }); },
		release: async () => undefined,
		save: store.upsert,
	}),
	sendSave: (channel, conn) => createEndpointOpsClient<never, Conn>(channel, OPS).saveConnection(conn),
});

const A: Conn = { id: 'a', name: 'A' };
const B: Conn = { id: 'b', name: 'B' };

// A connected realm, so a resolve reaches the app's procedure
(ConnectionManager as unknown as { getInstance: () => unknown }).getInstance = () => ({ getClient: () => ({}), isConnected: () => true });

// An owner client whose file holds [A]; `write` does the store write
const ownerClient = (write: (list: unknown) => Promise<void>) =>
	({ fsMkdir: async () => undefined, fsReadJson: async () => [A], fsWriteJson: (_path: string, list: unknown) => write(list) }) as unknown as RocketRideClient;

/**
 * A fake channel that records publishes and sends and counts live listeners.
 *
 * @returns The channel, its records and a hook to play the other side.
 */
function fakeChannel() {
	const published: Array<[string, unknown]> = [];
	const sent: Array<[string, unknown]> = [];
	const listeners = new Map<string, Set<(value: unknown) => void>>();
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
		serveOp: (op: string, cb: (params: unknown) => void) => add(`op:${op}`, cb),
		call: async (op: string, params?: unknown) => {
			const [handler] = listeners.get(`op:${op}`) ?? [];
			if (!handler) throw new Error(`no handler for ${op}`);
			// Like the real reply envelope, a thrown error crosses as its message only
			try { return await handler(params); } catch (err) { throw new Error((err as Error).message); }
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

/** The sidebars a test mounted, disposed after it so the next one starts on a reset store. */
const mounted: Array<{ dispose(): void }> = [];
const mountSidebar = (channel: ToolChannel) => {
	const sidebar = bridge.createSidebarBridge({ channel });
	mounted.push(sidebar);
	return sidebar;
};

beforeEach(() => {
	store.reset();
	active.set(null);
	(globalThis as { document?: unknown }).document = Object.assign(new EventTarget(), { visibilityState: 'visible' });
});

afterEach(() => {
	for (const sidebar of mounted.splice(0)) sidebar.dispose();
	delete (globalThis as { document?: unknown }).document;
});

describe('controller side', () => {
	it('publishes the list once ready, and commits a save op sent before the owner load', async () => {
		const fake = fakeChannel();
		mountSidebar(fake.channel);
		const saved = bridge.sendConnectionSave({ channel: fake.channel }, B);
		assert.deepEqual(fake.published, []);
		const writes: unknown[] = [];
		await store.load(ownerClient(async (list) => { writes.push(list); }));
		await saved;
		assert.deepEqual(writes, [[A, B]]);
		assert.deepEqual(fake.published.at(-1), ['connections', [A, B]]);
	});

	it('answers a save only once its write settles, and hands a failed write back to the sender', async () => {
		const fake = fakeChannel();
		mountSidebar(fake.channel);
		let fail!: (err: Error) => void;
		await store.load(ownerClient(() => new Promise((_resolve, reject) => { fail = reject; })));
		let settled = false;
		const saved = bridge.sendConnectionSave({ channel: fake.channel }, B).finally(() => { settled = true; });
		await new Promise((resolve) => setImmediate(resolve));
		assert.equal(settled, false);
		fail(new Error('disk full'));
		await assert.rejects(saved, /disk full/);
	});

	it('releases the store, the events and the ops on dispose, so the store can reset', async () => {
		const fake = fakeChannel();
		const sidebar = mountSidebar(fake.channel);
		await store.load(ownerClient(async () => undefined));
		const published = fake.published.length;
		sidebar.dispose();
		assert.equal(fake.live(), 0);
		await store.upsert(B);
		assert.equal(fake.published.length, published);
		store.reset();
		assert.deepEqual(store.list(), []);
	});

	it('carries a refusal\'s code across the channel, so the sidebar offers "Choose connections"', async () => {
		const fake = fakeChannel();
		mountSidebar(fake.channel);
		store.apply([A]);
		const ops = createEndpointOpsClient<never, Conn>(fake.channel, OPS);
		const local = bridge.createLocalSidebarBridge({ open: (conn) => ops.resolveEndpoint(conn.id), openEditor: () => undefined });
		const failure = new Promise((resolve) => local.subscribeError(resolve));
		local.openConnection(A);
		const got = await failure;
		assert.deepEqual(got, { message: 'no connection', connId: 'a', chooseConnections: true });
	});
});

describe('document side', () => {
	it('applies the published list, announces the active key (again when visible), and wires once for many frames', () => {
		const fake = fakeChannel();
		const first = bridge.attachDocumentHost({ channel: fake.channel });
		const second = bridge.attachDocumentHost({ channel: fake.channel });
		fake.deliver('state:connections', [B]);
		active.set('acme.p1:db_1');
		document.dispatchEvent(new Event('visibilitychange'));
		assert.deepEqual(store.list(), [B]);
		assert.deepEqual(fake.sent, [['active', null], ['active', 'acme.p1:db_1'], ['active', 'acme.p1:db_1']]);
		// A panel being hidden must not claim the active key
		Object.assign(document, { visibilityState: 'hidden' });
		document.dispatchEvent(new Event('visibilitychange'));
		assert.equal(fake.sent.length, 3);
		Object.assign(document, { visibilityState: 'visible' });
		first();
		assert.equal(fake.live(), 1);
		second();
		assert.equal(fake.live(), 0);
		document.dispatchEvent(new Event('visibilitychange'));
		assert.equal(fake.sent.length, 3);
	});
});
