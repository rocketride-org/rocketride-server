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

/**
 * node:test suite for the Agent Connections store: what it loads (the caller,
 * the connections and the types, read together), whose data is shown
 * (identity, a reconnect, a switch, a sign-out), the order of reloads, the
 * operations (each change reloads; a test and a held read do not), refresh,
 * and the reload on window focus. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { AgentConnectionsApi } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import type { MemoryAgentConnectionsApi } from './memoryApi';
import { sampleFor } from './sampleWorkspace';
import { AGENT_CONNECTIONS_ORDER, AGENT_CONNECTIONS_TITLE, createAgentConnectionsStore } from './store';
import type { IStoreState } from './store';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A store over the sample workspace, seen by its workspace admin.
 *
 * @returns The store and the seam it reads.
 */
function adminStore() {
	const api = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	return { store: createAgentConnectionsStore({ getApi: () => api }), api };
}

/**
 * A seam whose connection list waits until released.
 *
 * @param seeded - The seam it answers from.
 * @returns The seam and its release.
 */
function gated(seeded: MemoryAgentConnectionsApi): { api: AgentConnectionsApi; release: () => void } {
	let release!: () => void;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	return {
		api: {
			...seeded,
			listConnections: async () => {
				await gate;
				return seeded.listConnections();
			},
		},
		release,
	};
}

/**
 * A seam whose connection list fails.
 *
 * @param seeded - The seam it answers the rest from.
 * @returns The seam.
 */
function failing(seeded: MemoryAgentConnectionsApi): AgentConnectionsApi {
	return {
		...seeded,
		listConnections: async () => {
			throw new Error('Session expired');
		},
	};
}

/**
 * A seam that counts its reads of the connection list.
 *
 * @param seeded - The seam it answers from.
 * @returns The seam and the count so far.
 */
function counted(seeded: MemoryAgentConnectionsApi): { api: AgentConnectionsApi; reads: () => number } {
	let reads = 0;
	return {
		api: {
			...seeded,
			listConnections: async () => {
				reads += 1;
				return seeded.listConnections();
			},
		},
		reads: () => reads,
	};
}

/**
 * A store whose host identity and session events the test drives.
 *
 * @param api - The seam it reads (changed by the test through `host.api`).
 * @returns The store and its host.
 */
function hostedStore(api: AgentConnectionsApi | null) {
	const host = { api, identity: 'rod/acme' as string | null, sessionChanged: null as (() => void) | null, signedOut: null as (() => void) | null };
	const store = createAgentConnectionsStore({
		getApi: () => host.api,
		identity: () => host.identity,
		onSessionChange: (listener) => {
			host.sessionChanged = listener;
			return () => {
				host.sessionChanged = null;
			};
		},
		onSignOut: (listener) => {
			host.signedOut = listener;
			return () => {
				host.signedOut = null;
			};
		},
	});
	return { store, host };
}

/** Lets every pending read of the in-memory seam finish. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/**
 * The names of the connections a store holds.
 *
 * @param state - The store's state.
 * @returns The names, or undefined with no data.
 */
const namesOf = (state: IStoreState): string[] | undefined => state.data?.connections.map((connection) => connection.name);

// =============================================================================
// WHAT IS LOADED
// =============================================================================

test('the settings entry is titled Agent Connections, at order 25: after Account, before Integrations', () => {
	assert.equal(AGENT_CONNECTIONS_TITLE, 'Agent Connections');
	assert.equal(AGENT_CONNECTIONS_ORDER, 25);
});

test('a load reads the caller, the connections and the types together, and keeps whom they were read for', async () => {
	const { store, api } = adminStore();
	assert.equal(store.getState().phase, 'loading');
	assert.equal(store.getState().data, null);
	await store.reload();
	const state = store.getState();
	assert.equal(state.phase, 'ready');
	assert.equal(state.error, null);
	assert.deepEqual(state.data?.context, await api.context());
	assert.deepEqual(state.data?.connections, await api.listConnections());
	assert.deepEqual(
		state.data?.types.map((type) => type.type),
		['anthropic', 'google', 'openai', 'qdrant', 'mysql', 'tavily'],
	);
	// A host that names no identity: nobody's
	assert.equal(state.data?.identity, null);
});

test('a first load that fails says why, with no data; with no server the store says so, with no data', async () => {
	const store = createAgentConnectionsStore({ getApi: () => failing(createMemoryAgentConnectionsApi(sampleFor('member'))) });
	await store.reload();
	assert.equal(store.getState().phase, 'error');
	assert.equal(store.getState().error, 'Session expired');
	assert.equal(store.getState().data, null);

	const offline = createAgentConnectionsStore({ getApi: () => null });
	await offline.reload();
	assert.equal(offline.getState().phase, 'offline');
	assert.equal(offline.getState().data, null);
});

test('the state is the same object between changes, and a new one after a reload', async () => {
	const { store } = adminStore();
	await store.reload();
	const state = store.getState();
	assert.equal(store.getState(), state);
	await store.reload();
	assert.notEqual(store.getState(), state);
});

test('a reload with no server supersedes a load still in flight', async () => {
	// A load whose reads wait until released
	const { api: slow, release } = gated(createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')));
	let api: AgentConnectionsApi | null = slow;
	const store = createAgentConnectionsStore({ getApi: () => api });
	const inFlight = store.reload();
	// The server goes; the reload that says so wins over the one still reading
	api = null;
	await store.reload();
	release();
	await inFlight;
	assert.equal(store.getState().phase, 'offline');
	assert.equal(store.getState().data, null);
});

test('a newer load wins over an older one that answers after it', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const { api: slow, release } = gated(seeded);
	let api: AgentConnectionsApi = slow;
	const store = createAgentConnectionsStore({ getApi: () => api });
	const older = store.reload();
	// The newer load reads after a change the older one did not see
	api = seeded;
	await seeded.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'my-openai', fields: {}, secretFields: { apikey: 'sk-0001' } });
	await store.reload();
	assert.ok(namesOf(store.getState())?.includes('my-openai'));
	const newer = store.getState().data;
	// The older answer lands afterwards (it, too, holds the change: what counts is that it is not published)
	release();
	await older;
	assert.equal(store.getState().data, newer);
});

// =============================================================================
// WHOSE DATA
// =============================================================================

test('a sign-out while the page is open drops the data at once and shows no server; nothing in flight brings it back', async () => {
	// A load whose reads wait until released, so one is still in flight at the sign-out
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const { store, host } = hostedStore(seeded);
	const stop = store.subscribe(() => undefined);
	await settle();
	assert.equal(store.getState().data?.identity, 'rod/acme');
	const { api: slow, release } = gated(seeded);
	host.api = slow;
	const inFlight = store.reload();

	// Signed out (the shell has cleared the account, and is still connected for a moment)
	host.identity = null;
	assert.ok(host.signedOut);
	host.signedOut();
	assert.equal(store.getState().data, null);
	assert.equal(store.getState().phase, 'offline');

	// The read that was in flight lands after it: it is not shown
	release();
	await inFlight;
	assert.equal(store.getState().data, null);
	assert.equal(store.getState().phase, 'offline');

	// The last listener stops listening for sign-outs too
	stop();
	assert.equal(host.signedOut, null);
});

test('an operation still running at a sign-out answers its caller, and loads nothing after it', async () => {
	// Adding a connection waits until released, so the sign-out lands while it runs
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	let release!: () => void;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	const { store, host } = hostedStore({
		...seeded,
		createConnection: async (input) => {
			await gate;
			return seeded.createConnection(input);
		},
	});
	store.subscribe(() => undefined);
	await settle();
	assert.ok(store.getState().data);

	// The person signs out mid-add; the realm still reports their account (the worst case: its reload would read them)
	const adding = store.actions.create({ type: 'qdrant', level: { kind: 'user' }, name: 'late-vectors', fields: { url: 'https://late.example:6333' }, secretFields: { apikey: 'late-key-1234' } });
	assert.ok(host.signedOut);
	host.signedOut();
	release();
	const created = await adding;
	await settle();

	// The caller has its answer; the store stays signed out, with no one's data
	assert.equal(created.name, 'late-vectors');
	assert.equal(store.getState().phase, 'offline');
	assert.equal(store.getState().data, null);
});

test('a reload drops data of another known identity before it reads, even with no session event', async () => {
	// A host that names identities but gives the store no session events: only reloads ever run
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const host = { api: seeded as AgentConnectionsApi, identity: 'rod/acme' as string | null };
	const store = createAgentConnectionsStore({ getApi: () => host.api, identity: () => host.identity });
	await store.reload();
	const loaded = store.getState().data;
	assert.equal(loaded?.identity, 'rod/acme');

	// The same identity, reads failing: the data stays, with why
	host.api = failing(seeded);
	await store.reload();
	assert.equal(store.getState().phase, 'error');
	assert.equal(store.getState().data, loaded);

	// Not known yet (a reconnect without its account): nothing dropped, nothing read
	host.identity = null;
	await store.reload();
	assert.equal(store.getState().data, loaded);

	// Another workspace, reads failing: the old one's data is gone before the read, and stays gone
	host.identity = 'rod/globex';
	const reloading = store.reload();
	assert.equal(store.getState().data, null);
	await reloading;
	assert.equal(store.getState().phase, 'error');
	assert.equal(store.getState().data, null);
});

test('an answer read for someone the host has since left is never published: it is read again for whom it is now', async () => {
	// A host that names identities but gives the store no session events: nothing starts a newer load
	// when the person changes, so only the load itself can notice
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const host = { identity: 'rod/acme' as string | null };
	let reads = 0;
	const switching: AgentConnectionsApi = {
		...seeded,
		listConnections: async () => {
			reads += 1;
			// The first read answers after the host has moved to another workspace
			if (reads === 1) host.identity = 'rod/globex';
			return seeded.listConnections();
		},
	};
	const store = createAgentConnectionsStore({ getApi: () => switching, identity: () => host.identity });
	await store.reload();

	// rod/acme's answer was dropped; the second read, for rod/globex, is the one published
	assert.equal(reads, 2);
	assert.equal(store.getState().phase, 'ready');
	assert.equal(store.getState().data?.identity, 'rod/globex');
});

test('a failure read for someone the host has since left is read again too, not shown', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const host = { identity: 'rod/acme' as string | null };
	let reads = 0;
	const switching: AgentConnectionsApi = {
		...seeded,
		listConnections: async () => {
			reads += 1;
			if (reads > 1) return seeded.listConnections();
			// rod/acme's session fails as the host moves to another workspace
			host.identity = 'rod/globex';
			throw new Error('Session expired');
		},
	};
	const store = createAgentConnectionsStore({ getApi: () => switching, identity: () => host.identity });
	await store.reload();

	assert.equal(reads, 2);
	assert.equal(store.getState().phase, 'ready');
	assert.equal(store.getState().error, null);
	assert.equal(store.getState().data?.identity, 'rod/globex');
});

test('an identity not known yet when a read answers is no change: the answer is published', async () => {
	// A reconnect whose account has not arrived: as at the start of a load, null names nobody new
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const host = { identity: 'rod/acme' as string | null };
	let reads = 0;
	const reconnecting: AgentConnectionsApi = {
		...seeded,
		listConnections: async () => {
			reads += 1;
			host.identity = null;
			return seeded.listConnections();
		},
	};
	const store = createAgentConnectionsStore({ getApi: () => reconnecting, identity: () => host.identity });
	await store.reload();

	assert.equal(reads, 1);
	assert.equal(store.getState().phase, 'ready');
	assert.equal(store.getState().data?.identity, 'rod/acme');
});

test('a reconnect as the same person reloads in place: the data, and the panels over it, stay', async () => {
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')));
	// Every state a page would draw, from the first load on
	const seen: Array<IStoreState['data']> = [];
	const stop = store.subscribe(() => seen.push(store.getState().data));
	await settle();
	assert.equal(store.getState().data?.identity, 'rod/acme');

	// The same identity after a connect: never a state without the data
	seen.length = 0;
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	await settle();
	assert.ok(seen.length > 0);
	assert.ok(seen.every((data) => data !== null));
	assert.equal(store.getState().phase, 'ready');

	// The last listener stops listening for the session
	stop();
	assert.equal(host.sessionChanged, null);
});

test('a reconnect whose connect arrives before its account (VS Code) keeps the data, and never stamps it with nobody', async () => {
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')));
	const seen: Array<IStoreState['data']> = [];
	store.subscribe(() => seen.push(store.getState().data));
	await settle();
	const loaded = store.getState().data;
	assert.equal(loaded?.identity, 'rod/acme');
	seen.length = 0;

	// The connection dropped and came back: the realm says connected while its account is not known yet
	host.identity = null;
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	await settle();
	// Nothing dropped and nothing reloaded: the same data, untouched
	assert.equal(store.getState().data, loaded);
	assert.ok(seen.every((data) => data !== null));

	// The account arrives as the same person: a reload in place, stamped with them
	host.identity = 'rod/acme';
	host.sessionChanged();
	await settle();
	assert.ok(seen.length > 0);
	assert.ok(seen.every((data) => data !== null && data.identity === 'rod/acme'));
	assert.equal(store.getState().phase, 'ready');
	assert.notEqual(store.getState().data, loaded);
});

test('a page opened before the account is known waits for it, and loads nothing stamped with nobody', async () => {
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')));
	host.identity = null;
	const seen: Array<IStoreState['data']> = [];
	store.subscribe(() => seen.push(store.getState().data));
	await settle();
	// Connected, but not yet as anyone: loading, nothing read
	assert.equal(store.getState().phase, 'loading');
	assert.equal(store.getState().data, null);
	// A Retry meanwhile waits too
	await store.reload();
	assert.equal(store.getState().data, null);

	// The account arrives: the load runs, stamped with whom it is for
	host.identity = 'rod/acme';
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	await settle();
	assert.equal(store.getState().phase, 'ready');
	assert.equal(store.getState().data?.identity, 'rod/acme');
	assert.ok(seen.every((data) => data === null || data.identity === 'rod/acme'));
});

test('another person or workspace drops the last one’s data before the reload; an ordinary reload keeps it', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const { store, host } = hostedStore(seeded);
	store.subscribe(() => undefined);
	await settle();
	const loaded = store.getState().data;
	assert.ok(loaded);

	// An ordinary reload that fails keeps what is on screen, with why
	host.api = failing(seeded);
	await store.reload();
	assert.equal(store.getState().phase, 'error');
	assert.equal(store.getState().data, loaded);

	// A workspace switch whose load fails lists nothing of the last workspace
	host.identity = 'rod/globex';
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	assert.equal(store.getState().data, null);
	await settle();
	assert.equal(store.getState().phase, 'error');
	assert.equal(store.getState().data, null);
});

test('reopened after a workspace switch made while closed, the page never shows the old workspace', async () => {
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')));
	let stop = store.subscribe(() => undefined);
	await settle();
	stop();

	// Closed: no events reach the store; reopened as the same identity, the data stays while it reloads
	stop = store.subscribe(() => undefined);
	assert.equal(store.getState().data?.identity, 'rod/acme');
	await settle();
	stop();

	// Switched while closed: reopening drops the old workspace's data before anything draws it
	host.identity = 'rod/globex';
	host.api = createMemoryAgentConnectionsApi(sampleFor('member'));
	const drawn: Array<IStoreState['data']> = [];
	store.subscribe(() => drawn.push(store.getState().data));
	assert.equal(store.getState().data, null);
	await settle();
	assert.ok(drawn.every((data) => data === null || data.identity === 'rod/globex'));
	assert.equal(store.getState().data?.identity, 'rod/globex');
	assert.equal(store.getState().data?.context.workspaceAdmin, false);
});

// =============================================================================
// OPERATIONS
// =============================================================================

test('create, update and remove each run through the seam and reload the store', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const { api, reads } = counted(seeded);
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	assert.equal(reads(), 1);

	// create: the seam holds it, and the store read it again
	let before = store.getState().data;
	const created = await store.actions.create({ type: 'openai', level: { kind: 'user' }, name: 'my-openai', fields: {}, secretFields: { apikey: 'sk-0001' } });
	assert.equal(reads(), 2);
	assert.notEqual(store.getState().data, before);
	assert.ok((await seeded.listConnections()).some((connection) => connection.id === created.id));
	assert.equal(store.getState().data?.connections.find((connection) => connection.id === created.id)?.name, 'my-openai');

	// update: the answer is the seam's, and the list shows it
	before = store.getState().data;
	const renamed = await store.actions.update(created.id, { name: 'my-openai-2' });
	assert.equal(renamed.name, 'my-openai-2');
	assert.equal(reads(), 3);
	assert.notEqual(store.getState().data, before);
	assert.equal(store.getState().data?.connections.find((connection) => connection.id === created.id)?.name, 'my-openai-2');

	// remove: gone from the seam and the list
	await store.actions.remove(created.id);
	assert.equal(reads(), 4);
	assert.equal((await seeded.listConnections()).some((connection) => connection.id === created.id), false);
	assert.equal(store.getState().data?.connections.some((connection) => connection.id === created.id), false);
	assert.equal(store.getState().phase, 'ready');
});

test('a refused change rejects before any reload and leaves the data as it was', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const { api, reads } = counted(seeded);
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const before = store.getState();

	// The person already holds a Claude of their own: a second one of that name is refused
	await assert.rejects(store.actions.create({ type: 'anthropic', level: { kind: 'user' }, name: 'claude', fields: {}, secretFields: { apikey: 'sk-0002' } }), /already exists/);
	assert.equal(reads(), 1);
	assert.equal(store.getState(), before);
	assert.equal(store.getState().phase, 'ready');
});

test('a test and a held read answer through the seam without reloading the store', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const { api, reads } = counted(seeded);
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const before = store.getState();

	// test: the seam's result, nothing read again
	assert.equal((await store.actions.test({ connectionId: 'c5' })).ok, true);
	// held: which secret fields the connection holds, nothing read again
	assert.deepEqual((await store.actions.held('c5')).secretFieldsHeld, ['apikey']);
	await settle();
	assert.equal(reads(), 1);
	assert.equal(store.getState(), before);
});

test('with no server every operation is refused, and nothing is read', async () => {
	const store = createAgentConnectionsStore({ getApi: () => null });
	await assert.rejects(store.actions.create({ type: 'openai', level: { kind: 'user' }, name: 'my-openai', fields: {}, secretFields: { apikey: 'sk-0001' } }), /Not connected to a server/);
	await assert.rejects(store.actions.update('c1', { name: 'other' }), /Not connected to a server/);
	await assert.rejects(store.actions.remove('c1'), /Not connected to a server/);
	await assert.rejects(store.actions.test({ connectionId: 'c1' }), /Not connected to a server/);
	await assert.rejects(store.actions.held('c1'), /Not connected to a server/);
	assert.equal(store.getState().phase, 'loading');
	assert.equal(store.getState().data, null);
});

test('a refresh reloads the store and answers the connection as now read, undefined when gone', async () => {
	const { store, api } = adminStore();
	await store.reload();
	// Changed behind the store's back: the refresh reads it again
	await api.updateConnection('c5', { name: 'moved-vectors' });
	assert.equal((await store.actions.refresh('c5'))?.name, 'moved-vectors');
	assert.ok(namesOf(store.getState())?.includes('moved-vectors'));
	await api.deleteConnection('c5');
	assert.equal(await store.actions.refresh('c5'), undefined);
	assert.equal(store.getState().data?.connections.some((connection) => connection.id === 'c5'), false);
});

test('a refresh whose reload fails rejects instead of answering from the data it kept', async () => {
	// The reload keeps the data it had; answering from it would show a connection as the server may no longer hold it
	const api = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	assert.ok(await store.actions.refresh('c5'), 'a reload that ends ready answers the connection');
	api.listConnections = async () => {
		throw new Error('down');
	};
	await assert.rejects(store.actions.refresh('c5'), /down/);
	assert.equal(store.getState().phase, 'error');
});

test('the store loads when the first listener comes, and again when the window gets focus while anyone listens', async () => {
	const seeded = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	let reads = 0;
	const counting: AgentConnectionsApi = { ...seeded, connectionTypes: async () => (reads++, seeded.connectionTypes()) };
	const focus = { listener: null as (() => void) | null };
	const store = createAgentConnectionsStore({
		getApi: () => counting,
		onFocus: (listener) => {
			focus.listener = listener;
			return () => {
				focus.listener = null;
			};
		},
	});
	const stop = store.subscribe(() => undefined);
	await settle();
	assert.equal(reads, 1);
	// The window gets focus: everything is read again
	focus.listener?.();
	await settle();
	assert.equal(reads, 2);
	// The last listener leaves: focus reads nothing
	stop();
	assert.equal(focus.listener, null);
});
