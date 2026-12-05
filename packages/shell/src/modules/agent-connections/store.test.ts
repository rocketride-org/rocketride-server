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
 * node:test suite for the Agent Connections group's store: its nav (the
 * Connections landing, then the agents with their attention counts), the
 * landing's service rows and its Other services, whose data is shown, and
 * the reload after every change. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CONNECTIONS_LANDING_SECTION, agentConnectionsSection } from 'rocketride';

import type { AgentConnectionsApi } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { LANDING_TITLE, createAgentConnectionsStore, otherServiceRows, serviceRows } from './store';
import type { IStoreState } from './store';
import { CONNECTIONS, TYPES, seedFor } from './testSeed';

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

test('the nav is the Connections landing, then the agents by name with their counts of nodes needing attention', async () => {
	const store = adminStore();
	await store.reload();
	assert.deepEqual(
		store.entries().map((entry) => [entry.id, entry.title, entry.count]),
		[
			[CONNECTIONS_LANDING_SECTION, LANDING_TITLE, undefined],
			[agentConnectionsSection('dev:docs/docs.pipe'), 'Docs search', 1],
			[agentConnectionsSection('dev:email/email.pipe'), 'Email pipeline', 1],
			[agentConnectionsSection('dev:rag/my-rag.pipe'), 'My Rag', undefined],
			[agentConnectionsSection('dev:sales/sales.pipe'), 'Sales report', 1],
		],
	);
	assert.deepEqual(store.entries()[0].page, { kind: 'landing' });
	// The landing keeps the id the server's links name when no agent is named
	assert.equal(CONNECTIONS_LANDING_SECTION, 'agent-connections:agents');
});

test('the landing is always there, and there is no placeholder: before a load, with no server, with no agents', async () => {
	const titles = (store: ReturnType<typeof adminStore>): string[] => store.entries().map((entry) => entry.title);
	// Before the first load
	const store = adminStore();
	assert.deepEqual(titles(store), [LANDING_TITLE]);
	// No server to ask
	const offline = createAgentConnectionsStore({ getApi: () => null });
	await offline.reload();
	assert.equal(offline.getState().phase, 'offline');
	assert.deepEqual(titles(offline), [LANDING_TITLE]);
	// A workspace with no agents: no "No agents", no "No services"
	const empty = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi() });
	await empty.reload();
	assert.deepEqual(titles(empty), [LANDING_TITLE]);
});

test('the landing lists each service the person has a connection to, with how many, by label', () => {
	const connections = CONNECTIONS.map(({ secrets: _secrets, ...connection }) => ({ ...connection, canEdit: true }));
	// The admin sees all nine: Google 2, OpenAI 3, Qdrant 4; PostgreSQL has none, so no row
	assert.deepEqual(
		serviceRows(TYPES, connections).map((row) => [row.type.label, row.count]),
		[
			['Google', 2],
			['OpenAI', 3],
			['Qdrant', 4],
		],
	);
	// A type the catalog does not declare is still a service the person has
	const hook = { ...connections[0], id: 'x1', type: 'slack' };
	assert.deepEqual(serviceRows(TYPES, [hook]).map((row) => [row.type.label, row.count, row.type.fields]), [['Slack', 1, null]]);
	// None: no rows
	assert.deepEqual(serviceRows(TYPES, []), []);
});

test('Other services lists every served type the person has no connection to, by label; a connection moves it to Services', () => {
	const connections = CONNECTIONS.map(({ secrets: _secrets, ...connection }) => ({ ...connection, canEdit: true }));
	const labels = (types: Array<{ label: string }>): string[] => types.map((type) => type.label);

	// The admin has Google, OpenAI and Qdrant connections: PostgreSQL alone is other
	assert.deepEqual(labels(otherServiceRows(TYPES, connections)), ['PostgreSQL']);
	// The served type itself, so its page opens with its fields
	assert.equal(otherServiceRows(TYPES, connections)[0], TYPES.find((type) => type.type === 'postgres'));

	// No connections at all: every served type, by label (the catalog is not in label order)
	assert.deepEqual(labels(TYPES), ['Qdrant', 'OpenAI', 'Google', 'PostgreSQL']);
	assert.deepEqual(labels(otherServiceRows(TYPES, [])), ['Google', 'OpenAI', 'PostgreSQL', 'Qdrant']);

	// A PostgreSQL connection moves it from Other services to Services; every type connected leaves none
	const login = { ...connections[0], id: 'p1', type: 'postgres' };
	assert.deepEqual(otherServiceRows(TYPES, [...connections, login]), []);
	assert.deepEqual(labels(serviceRows(TYPES, [...connections, login]).map((row) => row.type)), ['Google', 'OpenAI', 'PostgreSQL', 'Qdrant']);

	// A type the server starts serving is other with no change; a connection to a type it does not serve adds nothing
	const mysql = { type: 'mysql', label: 'MySQL', fields: null };
	assert.deepEqual(labels(otherServiceRows([...TYPES, mysql], connections)), ['MySQL', 'PostgreSQL']);
	assert.deepEqual(labels(otherServiceRows(TYPES, [{ ...connections[0], id: 'x1', type: 'slack' }])), ['Google', 'OpenAI', 'PostgreSQL', 'Qdrant']);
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
	assert.deepEqual(store.entries().map((entry) => entry.title), [LANDING_TITLE]);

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
	assert.deepEqual(store.entries().map((entry) => entry.title), [LANDING_TITLE]);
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
	assert.deepEqual(store.entries().map((entry) => entry.title), [LANDING_TITLE]);
});

test('an answer read for someone the host has since left is never published: it is read again for whom it is now (R225)', async () => {
	// A host that names identities but gives the store no session events: nothing starts a newer load
	// when the person changes, so only the load itself can notice
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	const host = { identity: 'rod/acme' as string | null };
	let reads = 0;
	const switching: AgentConnectionsApi = {
		...seeded,
		listAgents: async () => {
			reads += 1;
			// The first read answers after the host has moved to another workspace
			if (reads === 1) host.identity = 'rod/globex';
			return seeded.listAgents();
		},
	};
	// No subscriber: the first one starts a load of its own, which would read again for any reason
	const store = createAgentConnectionsStore({ getApi: () => switching, identity: () => host.identity });
	await store.reload();

	// rod/acme's answer was dropped; the second read, for rod/globex, is the one published
	assert.equal(reads, 2);
	assert.equal(store.getState().phase, 'ready');
	assert.equal(store.getState().data?.identity, 'rod/globex');
});

test('a failure read for someone the host has since left is read again too, not shown (R225)', async () => {
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	const host = { identity: 'rod/acme' as string | null };
	let reads = 0;
	const switching: AgentConnectionsApi = {
		...seeded,
		context: async () => {
			reads += 1;
			if (reads > 1) return seeded.context();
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

test('an identity not known yet when a read answers is no change: the answer is published as before', async () => {
	// A reconnect whose account has not arrived: as at the start of a load, null names nobody new
	const seeded = createMemoryAgentConnectionsApi(seedFor('admin'));
	const host = { identity: 'rod/acme' as string | null };
	let reads = 0;
	const reconnecting: AgentConnectionsApi = {
		...seeded,
		listAgents: async () => {
			reads += 1;
			host.identity = null;
			return seeded.listAgents();
		},
	};
	const store = createAgentConnectionsStore({ getApi: () => reconnecting, identity: () => host.identity });
	await store.reload();

	assert.equal(reads, 1);
	assert.equal(store.getState().phase, 'ready');
	assert.equal(store.getState().data?.identity, 'rod/acme');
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
	assert.deepEqual(titles, [LANDING_TITLE, 'Docs search', 'Email pipeline', 'My Rag', 'Sales report']);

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
	assert.deepEqual(store.entries().map((entry) => entry.title), [LANDING_TITLE]);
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

test('a refresh whose reload fails rejects instead of answering from the data it kept', async () => {
	// Before (CodeRabbit, #3745): the reload's failure was caught inside it, and the refresh answered the old
	// connection as if it had been read again, so the panel said it pointed where it might no longer
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	assert.ok(await store.actions.refresh('c3'), 'a reload that ends ready answers the connection');
	api.listConnections = async () => {
		throw new Error('down');
	};
	await assert.rejects(store.actions.refresh('c3'), /down/);
	assert.equal(store.getState().phase, 'error');
});
