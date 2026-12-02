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

import { createMemoryAgentConnectionsApi } from './memoryApi';
import { agentSectionId, createAgentConnectionsStore, landingId, serviceSectionId } from './store';
import { CONNECTIONS, seedFor } from './testSeed';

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
