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
// EXPLORER BRIDGE — the controller and document sides of the tool channel
// =============================================================================
//
// Each side is driven over a fake channel that records what it sent and lets
// the test deliver what the other side would. The suite builds one bridge the
// way SQL Explorer does (its stores, its sql.* op names), as the app builds
// one per realm. Every controller bridge a test creates is disposed after it,
// so the reset before each test always runs.
// =============================================================================

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { DevToolProps, ToolChannel } from 'shell';
import type { RocketRideClient } from 'rocketride';
import { createExplorerBridge } from './bridge';
import type { ExplorerControllerBridge, ExplorerToolMountContext } from './bridge';
import { createActiveKeyStore } from './navigation';
import { serveEndpointOps } from './ops';
import { createSavedConnectionsStore } from './savedConnections';

/** SQL Explorer's two record shapes. */
type SavedSqlConnection =
	| { id: string; name: string; mode: 'pipeline'; address: string; pipelineName: string; nodeId: string }
	| { id: string; name: string; mode: 'direct'; provider: string; config: Record<string, unknown> };

const store = createSavedConnectionsStore<SavedSqlConnection>({ storePath: '.workspace/rocketride.sql.json', logPrefix: '[test]', log: () => undefined });
const active = createActiveKeyStore();
const bridge = createExplorerBridge<SavedSqlConnection>({
	store,
	active,
	serveOps: (channel) => serveEndpointOps(channel, { resolve: 'sql.resolveEndpoint', release: 'sql.releaseEndpoint' }, {
		get: store.get,
		resolve: async (_client, conn) => conn,
		release: async () => undefined,
	}),
});

const { apply: applySavedConnections, list: getSavedConnections, load: loadSavedConnections, reset: resetSavedConnections } = store;
const setActiveConnection = active.set;
const { attachDocumentHost: attachSqlDocumentHost, sendConnectionSave } = bridge;

/** Controller bridges created by the running test, disposed after it. */
const controllers: ExplorerControllerBridge<SavedSqlConnection>[] = [];

/**
 * Build a controller bridge that is disposed after the test.
 *
 * @param ctx - The mount's channel and documents.
 * @returns The controller's bridge.
 */
function createSidebarToolBridge(ctx: ExplorerToolMountContext): ExplorerControllerBridge<SavedSqlConnection> {
	const controller = bridge.createSidebarBridge(ctx);
	controllers.push(controller);
	return controller;
}

// =============================================================================
// FAKES
// =============================================================================

/** A fake channel: what one side sent, and hooks to play the other side. */
interface IFakeChannel {
	channel: ToolChannel;
	/** Every publishState, as [topic, snapshot]. */
	published: Array<[string, unknown]>;
	/** Every sendEvent, as [name, payload]. */
	sent: Array<[string, unknown]>;
	/** Live onState subscriptions, per topic. */
	stateSubs(topic: string): number;
	/** Deliver an event from the other side. */
	deliverEvent(name: string, payload: unknown): void;
	/** Deliver a state snapshot from the other side. */
	deliverState(topic: string, snapshot: unknown): void;
	/** Call a served op, as a frame would. */
	call(op: string, params: unknown): Promise<unknown>;
}

/**
 * Build a fake channel.
 *
 * @returns The fake and its records.
 */
function fakeChannel(): IFakeChannel {
	const published: Array<[string, unknown]> = [];
	const sent: Array<[string, unknown]> = [];
	const events = new Map<string, Set<(payload: unknown) => void>>();
	const states = new Map<string, Set<(snapshot: unknown) => void>>();
	const ops = new Map<string, (params: unknown) => unknown>();
	const add = <T>(map: Map<string, Set<T>>, key: string, cb: T): (() => void) => {
		const set = map.get(key) ?? new Set<T>();
		map.set(key, set);
		set.add(cb);
		return () => { set.delete(cb); };
	};
	const channel = {
		publishState: (topic: string, snapshot: unknown) => { published.push([topic, snapshot]); },
		onState: (topic: string, cb: (snapshot: unknown) => void) => add(states, topic, cb),
		sendEvent: (name: string, payload?: unknown) => { sent.push([name, payload]); },
		onEvent: (name: string, cb: (payload: unknown) => void) => add(events, name, cb),
		call: async (op: string, params?: unknown) => {
			const handler = ops.get(op);
			if (!handler) throw new Error(`no op ${op}`);
			return handler(params);
		},
		serveOp: (op: string, handler: (params: unknown) => unknown) => {
			ops.set(op, handler);
			return () => { ops.delete(op); };
		},
	} as unknown as ToolChannel;
	return {
		channel,
		published,
		sent,
		stateSubs: (topic) => states.get(topic)?.size ?? 0,
		deliverEvent: (name, payload) => events.get(name)?.forEach((cb) => cb(payload)),
		deliverState: (topic, snapshot) => states.get(topic)?.forEach((cb) => cb(snapshot)),
		call: (op, params) => channel.call(op, params),
	};
}

/** A fake host documents API that records every open. */
function fakeDocuments(): { documents: DevToolProps['documents']; opened: Array<[string, string]> } {
	const opened: Array<[string, string]> = [];
	const documents = {
		open: (docKey: string, title: string) => { opened.push([docKey, title]); },
		close: () => undefined,
	} as unknown as DevToolProps['documents'];
	return { documents, opened };
}

/** A pipeline-bound connection. */
const PIPE: SavedSqlConnection = { id: 'p1', name: 'Orders', mode: 'pipeline', address: 'acme.p1', pipelineName: 'Pipeline A', nodeId: 'db_1' };

/** A direct connection. */
const DIRECT: SavedSqlConnection = { id: 'd1', name: 'Shop', mode: 'direct', provider: 'db_mysql', config: {} };

/** The browser document the document side listens on, faked for node. */
type FakeDocument = EventTarget & { visibilityState: string };

let fakeDoc: FakeDocument;

beforeEach(() => {
	resetSavedConnections();
	setActiveConnection(null);
	fakeDoc = Object.assign(new EventTarget(), { visibilityState: 'visible' });
	(globalThis as { document?: unknown }).document = fakeDoc;
});

afterEach(() => {
	for (const controller of controllers.splice(0)) controller.dispose();
	delete (globalThis as { document?: unknown }).document;
});

// =============================================================================
// CONTROLLER SIDE
// =============================================================================

describe('createSidebarToolBridge', () => {
	it('publishes the list only once it is ready, then on every change', () => {
		const fake = fakeChannel();
		createSidebarToolBridge({ channel: fake.channel });
		assert.deepEqual(fake.published, []);
		applySavedConnections([PIPE]);
		applySavedConnections([PIPE, DIRECT]);
		assert.deepEqual(fake.published, [['connections', [PIPE]], ['connections', [PIPE, DIRECT]]]);
	});

	it('publishes the current list at once when it is already ready', () => {
		applySavedConnections([PIPE]);
		const fake = fakeChannel();
		createSidebarToolBridge({ channel: fake.channel });
		assert.deepEqual(fake.published, [['connections', [PIPE]]]);
	});

	it('hands a saveConnection event to the store, which applies it at the owner load', async () => {
		const fake = fakeChannel();
		createSidebarToolBridge({ channel: fake.channel });
		const before = getSavedConnections();
		fake.deliverEvent('saveConnection', PIPE);
		assert.equal(getSavedConnections(), before);
		const writes: unknown[] = [];
		const client = {
			fsMkdir: async () => undefined,
			fsReadJson: async () => [],
			fsWriteJson: async (_path: string, value: unknown) => { writes.push(value); },
		} as unknown as RocketRideClient;
		await loadSavedConnections(client);
		assert.deepEqual(getSavedConnections(), [PIPE]);
		assert.deepEqual(writes, [[PIPE]]);
	});

	it('replays the active key and follows the active event', () => {
		const fake = fakeChannel();
		const bridge = createSidebarToolBridge({ channel: fake.channel });
		const seen: Array<string | null> = [];
		bridge.subscribeActive((key) => seen.push(key));
		fake.deliverEvent('active', 'acme.p1:db_1');
		fake.deliverEvent('active', null);
		const late: Array<string | null> = [];
		fake.deliverEvent('active', 'acme.p2:db_2');
		bridge.subscribeActive((key) => late.push(key));
		assert.deepEqual(seen, [null, 'acme.p1:db_1', null, 'acme.p2:db_2']);
		assert.deepEqual(late, ['acme.p2:db_2']);
	});

	it('passes openError on as text', () => {
		const fake = fakeChannel();
		const bridge = createSidebarToolBridge({ channel: fake.channel });
		const errors: string[] = [];
		const off = bridge.subscribeError((message) => errors.push(message));
		fake.deliverEvent('openError', 'start failed');
		off();
		fake.deliverEvent('openError', 'unseen');
		assert.deepEqual(errors, ['start failed']);
	});

	it('opens a connection by its id and the editor by its edit: key', () => {
		const fake = fakeChannel();
		const { documents, opened } = fakeDocuments();
		const bridge = createSidebarToolBridge({ channel: fake.channel, documents });
		bridge.openConnection(PIPE);
		bridge.openConnectionEditor(null);
		bridge.openConnectionEditor(DIRECT);
		assert.deepEqual(opened, [['p1', 'Orders'], ['edit:*new*', 'New Connection'], ['edit:d1', 'Edit Shop']]);
	});

	it('serves endpoint resolution, refusing an unknown connection id', async () => {
		const fake = fakeChannel();
		createSidebarToolBridge({ channel: fake.channel });
		await assert.rejects(fake.call('sql.resolveEndpoint', { connId: 'missing' }), /No saved connection 'missing'\./);
		applySavedConnections([PIPE]);
		await assert.rejects(fake.call('sql.resolveEndpoint', { connId: 'p1' }), /Not connected to a server\./);
	});

	it('stops publishing, committing, following and serving once disposed', async () => {
		// The owner load comes first, so a save that still reached the store
		// would be written, not queued.
		const writes: unknown[] = [];
		const client = {
			fsMkdir: async () => undefined,
			fsReadJson: async () => [PIPE],
			fsWriteJson: async (_path: string, value: unknown) => { writes.push(value); },
		} as unknown as RocketRideClient;
		await loadSavedConnections(client);
		const fake = fakeChannel();
		const controller = createSidebarToolBridge({ channel: fake.channel });
		const keys: Array<string | null> = [];
		const errors: string[] = [];
		controller.subscribeActive((key) => keys.push(key));
		controller.subscribeError((message) => errors.push(message));
		controller.dispose();
		fake.deliverEvent('saveConnection', DIRECT);
		fake.deliverEvent('active', 'acme.p1:db_1');
		fake.deliverEvent('openError', 'unseen');
		applySavedConnections([DIRECT]);
		assert.deepEqual(writes, []);
		assert.deepEqual(fake.published, [['connections', [PIPE]]]);
		assert.deepEqual(keys, [null]);
		assert.deepEqual(errors, []);
		await assert.rejects(fake.call('sql.resolveEndpoint', { connId: 'p1' }), /no op sql\.resolveEndpoint/);
	});
});

// =============================================================================
// LOCAL BRIDGE
// =============================================================================

describe('createLocalSidebarBridge', () => {
	it('reports a failed open as an open error and follows the active store', async () => {
		const opened: string[] = [];
		const local = bridge.createLocalSidebarBridge({
			open: async (conn) => {
				if (conn.mode === 'direct') throw new Error('pipeline start failed');
				opened.push(conn.id);
			},
			openEditor: (editing) => opened.push(`editor:${editing?.id ?? 'new'}`),
		});
		const errors: string[] = [];
		const keys: Array<string | null> = [];
		local.subscribeError((message) => errors.push(message));
		const off = local.subscribeActive((key) => keys.push(key));
		local.openConnection(PIPE);
		local.openConnection(DIRECT);
		local.openConnectionEditor(null);
		setActiveConnection('acme.p1:db_1');
		off();
		setActiveConnection(null);
		await new Promise((resolve) => setImmediate(resolve));
		assert.deepEqual(opened, ['p1', 'editor:new']);
		assert.deepEqual(errors, ['pipeline start failed']);
		assert.deepEqual(keys, [null, 'acme.p1:db_1']);
	});
});

// =============================================================================
// DOCUMENT SIDE
// =============================================================================

describe('attachSqlDocumentHost', () => {
	it('applies the published list as this realm\'s replica', () => {
		const fake = fakeChannel();
		const detach = attachSqlDocumentHost({ channel: fake.channel });
		try {
			fake.deliverState('connections', [DIRECT]);
			assert.deepEqual(getSavedConnections(), [DIRECT]);
		} finally {
			detach();
		}
	});

	it('wires once however many frames attach, and unwires on the last detach', () => {
		const fake = fakeChannel();
		const first = attachSqlDocumentHost({ channel: fake.channel });
		const second = attachSqlDocumentHost({ channel: fake.channel });
		assert.equal(fake.stateSubs('connections'), 1);
		first();
		assert.equal(fake.stateSubs('connections'), 1);
		second();
		assert.equal(fake.stateSubs('connections'), 0);
	});

	it('announces the active key at attach and on each change, never twice in a row', () => {
		const fake = fakeChannel();
		const detach = attachSqlDocumentHost({ channel: fake.channel });
		setActiveConnection('acme.p1:db_1');
		setActiveConnection('acme.p1:db_1');
		setActiveConnection(null);
		detach();
		setActiveConnection('acme.p2:db_2');
		assert.deepEqual(fake.sent, [['active', null], ['active', 'acme.p1:db_1'], ['active', null]]);
	});

	it('re-announces the same key when the document becomes visible again', () => {
		const fake = fakeChannel();
		setActiveConnection('acme.p1:db_1');
		const detach = attachSqlDocumentHost({ channel: fake.channel });
		fakeDoc.visibilityState = 'hidden';
		fakeDoc.dispatchEvent(new Event('visibilitychange'));
		fakeDoc.visibilityState = 'visible';
		fakeDoc.dispatchEvent(new Event('visibilitychange'));
		detach();
		fakeDoc.dispatchEvent(new Event('visibilitychange'));
		assert.deepEqual(fake.sent, [['active', 'acme.p1:db_1'], ['active', 'acme.p1:db_1']]);
	});

	it('sends an editor save to the controller', () => {
		const fake = fakeChannel();
		sendConnectionSave({ channel: fake.channel }, PIPE);
		assert.deepEqual(fake.sent, [['saveConnection', PIPE]]);
	});
});
