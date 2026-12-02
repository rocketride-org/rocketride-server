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
 * node:test suite for the Agent Connections group's store: its nav entries
 * per pill (agents with their attention counts, services including types only
 * a connection has), the placeholder and its landing id, the pill switch's
 * memory, and the reload after every change. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { AgentConnectionsApi } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { agentSectionId, createAgentConnectionsStore, landingId, serviceSectionId } from './store';
import type { IStoreState } from './store';
import { AGENTS, CONNECTIONS, seedFor } from './testSeed';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A store over the sample workspace, seen by a workspace admin.
 *
 * @returns The store.
 */
function adminStore() {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	return createAgentConnectionsStore({ getApi: () => api });
}

// =============================================================================
// TESTS
// =============================================================================

test('agents are listed by name, each with its count of nodes needing attention', async () => {
	const store = adminStore();
	await store.reload();
	assert.deepEqual(
		store.entries().map((entry) => [entry.title, entry.count]),
		[
			['Docs search', 1],
			['Email pipeline', 1],
			['My Rag', undefined],
			['Sales report', 1],
		],
	);
	assert.equal(store.entries()[2].id, agentSectionId('dev:rag/my-rag.pipe'));
});

test('services are the catalog’s types plus any a connection has', async () => {
	// A connection of a type the catalog does not declare
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), connections: [...CONNECTIONS, { id: 'x1', name: 'hook', type: 'slack', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: {}, secretsSet: [], status: 'active' }] });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	store.setPill('services');
	assert.deepEqual(store.entries().map((entry) => entry.title), ['Google', 'OpenAI', 'PostgreSQL', 'Qdrant', 'Slack']);
	assert.equal(store.entries()[3].id, serviceSectionId('qdrant'));
});

test('a service only a node declares is listed too, carrying that node’s count', async () => {
	// An agent whose node needs a service the catalog does not declare and no connection has
	const agents = [...AGENTS, { key: 'dev:chat/chat.pipe', name: 'Chat', nodes: [{ nodeId: 'n1', title: 'Post', type: 'slack', scopes: [], choices: { teams: {} } }] }];
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), agents });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	store.setPill('services');
	assert.deepEqual(
		store.entries().map((entry) => [entry.title, entry.count]),
		[
			['Google', 1],
			['OpenAI', undefined],
			['PostgreSQL', 1],
			['Qdrant', 1],
			['Slack', 1],
		],
	);
});

test('before a load, with no server, and with nothing to list: one placeholder at the landing id', async () => {
	// Before the first load
	const store = adminStore();
	assert.deepEqual(store.entries().map((entry) => [entry.id, entry.title]), [[landingId('agents'), 'Loading…']]);
	// No server to ask
	const offline = createAgentConnectionsStore({ getApi: () => null });
	await offline.reload();
	assert.equal(offline.getState().phase, 'offline');
	assert.deepEqual(offline.entries().map((entry) => entry.title), ['Not connected']);
	// A workspace with no agents
	const empty = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi() });
	await empty.reload();
	assert.deepEqual(empty.entries().map((entry) => [entry.id, entry.title]), [[landingId('agents'), 'No agents']]);
});

test('landed on the placeholder, the first entry keeps the landing id until the person moves on', async () => {
	const store = adminStore();
	store.noteActive(landingId('agents'));
	await store.reload();
	// The settings page's selection survives the load
	assert.equal(store.entries()[0].id, landingId('agents'));
	assert.equal(store.entries()[0].title, 'Docs search');
	// Moving to another agent gives the first its own id back
	store.noteActive(agentSectionId('dev:rag/my-rag.pipe'));
	assert.equal(store.entries()[0].id, agentSectionId('dev:docs/docs.pipe'));
});

test('the pill switch returns the pill’s last section, else its first', async () => {
	const store = adminStore();
	await store.reload();
	store.noteActive(agentSectionId('dev:rag/my-rag.pipe'));
	// First visit to services: the first service
	assert.equal(store.setPill('services'), serviceSectionId('google'));
	store.noteActive(serviceSectionId('qdrant'));
	// Back to agents: My Rag; back to services: Qdrant
	assert.equal(store.setPill('agents'), agentSectionId('dev:rag/my-rag.pipe'));
	assert.equal(store.setPill('services'), serviceSectionId('qdrant'));
	assert.equal(store.getState().pill, 'services');
});

test('a reload with no server supersedes a load still in flight', async () => {
	// A load whose reads wait until released
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	let release!: () => void;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	const slow: AgentConnectionsApi = {
		...seeded,
		context: async () => {
			await gate;
			return seeded.context();
		},
	};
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

test('a sign-out while the page is open drops the data at once and shows no server; nothing in flight brings it back', async () => {
	// A load whose reads wait until released, so one is still in flight at the sign-out
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	let release!: () => void;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	const { store, host } = hostedStore(seeded);
	const stop = store.subscribe(() => undefined);
	await settle();
	assert.equal(store.getState().data?.identity, 'rod/acme');
	host.api = {
		...seeded,
		context: async () => {
			await gate;
			return seeded.context();
		},
	};
	const inFlight = store.reload();

	// Signed out (the shell has cleared the account, and is still connected for a moment)
	host.identity = null;
	assert.ok(host.signedOut);
	host.signedOut();
	assert.equal(store.getState().data, null);
	assert.equal(store.getState().phase, 'offline');
	assert.deepEqual(store.entries().map((entry) => entry.title), ['Not connected']);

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
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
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
	assert.deepEqual(store.entries().map((entry) => entry.title), ['Not connected']);
});

test('a reload drops data of another known identity before it reads, even with no session event', async () => {
	// A host that names identities but gives the store no session events: only reloads ever run
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	const failing: AgentConnectionsApi = {
		...seeded,
		context: async () => {
			throw new Error('Session expired');
		},
	};
	const host = { api: seeded as AgentConnectionsApi, identity: 'rod/acme' as string | null };
	const store = createAgentConnectionsStore({ getApi: () => host.api, identity: () => host.identity });
	await store.reload();
	const titles = store.entries().map((entry) => entry.title);
	assert.equal(store.getState().data?.identity, 'rod/acme');

	// The same identity, reads failing: the data stays, with why
	host.api = failing;
	await store.reload();
	assert.equal(store.getState().phase, 'error');
	assert.deepEqual(store.entries().map((entry) => entry.title), titles);

	// Not known yet (a reconnect without its account): nothing dropped, nothing read
	host.identity = null;
	await store.reload();
	assert.equal(store.getState().data?.identity, 'rod/acme');

	// Another workspace, reads failing: the old one's agents are gone before the read, and stay gone
	host.identity = 'rod/globex';
	const reloading = store.reload();
	assert.equal(store.getState().data, null);
	await reloading;
	assert.equal(store.getState().phase, 'error');
	assert.deepEqual(store.entries().map((entry) => entry.title), ['Not available']);
});

test('a reconnect as the same person reloads in place: the data, and the panels over it, stay', async () => {
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(seedFor('admin')));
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
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(seedFor('admin')));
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
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(seedFor('admin')));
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
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	const failing: AgentConnectionsApi = {
		...seeded,
		context: async () => {
			throw new Error('Session expired');
		},
	};
	const { store, host } = hostedStore(seeded);
	store.subscribe(() => undefined);
	await settle();
	const titles = store.entries().map((entry) => entry.title);
	assert.deepEqual(titles, ['Docs search', 'Email pipeline', 'My Rag', 'Sales report']);

	// An ordinary reload that fails keeps what is on screen, with why
	host.api = failing;
	await store.reload();
	assert.equal(store.getState().phase, 'error');
	assert.deepEqual(store.entries().map((entry) => entry.title), titles);

	// A workspace switch whose load fails lists nothing of the last workspace
	host.identity = 'rod/globex';
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	assert.equal(store.getState().data, null);
	await settle();
	assert.equal(store.getState().phase, 'error');
	assert.deepEqual(store.entries().map((entry) => entry.title), ['Not available']);
});

test('reopened after a workspace switch made while closed, the page never shows the old workspace', async () => {
	const { store, host } = hostedStore(createMemoryAgentConnectionsApi(seedFor('admin')));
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
	host.api = createMemoryAgentConnectionsApi(seedFor('member'));
	const drawn: Array<IStoreState['data']> = [];
	store.subscribe(() => drawn.push(store.getState().data));
	assert.equal(store.getState().data, null);
	await settle();
	assert.ok(drawn.every((data) => data === null || data.identity === 'rod/globex'));
	assert.equal(store.getState().data?.identity, 'rod/globex');
});

test('a change through the store reloads it, so the counts follow', async () => {
	const store = adminStore();
	await store.reload();
	// Docs search › Knowledge base gets the person's own connection: nothing left to attend to
	await store.actions.saveChoices('dev:docs/docs.pipe', 'r5', [{ level: { kind: 'user' }, connectionId: 'c3' }]);
	assert.equal(store.entries().find((entry) => entry.title === 'Docs search')?.count, undefined);
	// A refused change rejects and leaves the data as it was
	await assert.rejects(store.actions.saveChoices('dev:docs/docs.pipe', 'r5', [{ level: { kind: 'user' }, connectionId: 'c5' }]));
	assert.equal(store.getState().phase, 'ready');
});
