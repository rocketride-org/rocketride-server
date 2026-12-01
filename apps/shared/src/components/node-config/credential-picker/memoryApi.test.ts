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
 * node:test suite for the in-memory keyring behind the CredentialsApi seam:
 * the usable order, a node's state from missing through a pick to a scope
 * upgrade and back, the one-credential auto-pick end to end, and secrets kept
 * apart from every summary. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { CredentialSummary } from './api';
import { createMemoryCredentialsApi } from './memoryApi';
import { autoPickCandidate } from './model';

// =============================================================================
// FIXTURES
// =============================================================================

const PIPE = 'acme.docBrain';

const SEED: CredentialSummary[] = [
	{ id: 'org-1', scope: 'org', scopeName: 'acme', type: 'qdrant', name: 'cold-vectors', origin: 'https://qdrant-cold.acme.io', status: 'active' },
	{ id: 'team-1', scope: 'team', scopeName: 'Platform', type: 'qdrant', name: 'prod-vectors', origin: 'https://qdrant.acme.io:6333', status: 'active' },
	{ id: 'mine-1', scope: 'user', scopeName: 'Rod', type: 'qdrant', name: 'local-qdrant', origin: 'http://localhost:6333', status: 'active' },
	{ id: 'goog-1', scope: 'user', scopeName: 'Rod', type: 'google', name: 'rod@gmail.com', origin: '', status: 'active' },
];

// =============================================================================
// TESTS
// =============================================================================

test('usable lists one type, own first, then teams, then the org', async () => {
	const api = createMemoryCredentialsApi({ credentials: SEED });
	assert.deepEqual(
		(await api.usable('qdrant')).map((credential) => credential.id),
		['mine-1', 'team-1', 'org-1']
	);
	assert.deepEqual(
		(await api.usable('google')).map((credential) => credential.id),
		['goog-1']
	);
	assert.deepEqual(await api.usable('openai'), []);
});

test('a node goes missing, satisfied on a pick, scope upgrade when it asks for more, satisfied when allowed', async () => {
	const api = createMemoryCredentialsApi({ credentials: SEED });
	api.declareNode(PIPE, 'qdrant_1', 'qdrant', ['tickets']);
	assert.deepEqual(await api.state(PIPE, 'qdrant_1'), { nodeId: 'qdrant_1', type: 'qdrant', scopes: ['tickets'], state: 'missing' });

	// The pick approves the node's scopes as they are now
	await api.pick(PIPE, 'qdrant_1', 'team-1');
	assert.deepEqual(await api.state(PIPE, 'qdrant_1'), { nodeId: 'qdrant_1', type: 'qdrant', pickId: 'team-1', scopes: ['tickets'], state: 'satisfied' });

	// The node now names a second collection: beyond the approval
	api.declareNode(PIPE, 'qdrant_1', 'qdrant', ['tickets', 'faq']);
	assert.equal((await api.state(PIPE, 'qdrant_1')).state, 'scope_upgrade');

	// Picking the same credential again approves the new scopes
	await api.pick(PIPE, 'qdrant_1', 'team-1');
	assert.equal((await api.state(PIPE, 'qdrant_1')).state, 'satisfied');

	// Picks are per node: a second node of the pipeline is untouched
	assert.equal((await api.state(PIPE, 'qdrant_2')).state, 'missing');
});

test('a pick of another type, or of a credential that does not exist, is refused', async () => {
	const api = createMemoryCredentialsApi({ credentials: SEED });
	api.declareNode(PIPE, 'qdrant_1', 'qdrant');
	await assert.rejects(api.pick(PIPE, 'qdrant_1', 'goog-1'), /needs qdrant/);
	await assert.rejects(api.pick(PIPE, 'qdrant_1', 'nope'), /No credential nope/);
});

test('with exactly one usable credential the auto-pick satisfies the node', async () => {
	const api = createMemoryCredentialsApi({ credentials: SEED });
	api.declareNode(PIPE, 'gmail_1', 'google', ['gmail_send']);

	// The line's own steps: read, find the one candidate, pick it, read again
	const before = await api.state(PIPE, 'gmail_1');
	const single = autoPickCandidate(before, await api.usable('google'));
	assert.equal(single?.id, 'goog-1');
	await api.pick(PIPE, 'gmail_1', single!.id);
	assert.equal((await api.state(PIPE, 'gmail_1')).state, 'satisfied');
});

test('create keeps secrets apart, returns none, and the new credential is usable', async () => {
	const api = createMemoryCredentialsApi({ owners: { team: 'Platform' } });
	const created = await api.create({ type: 'qdrant', scope: 'team', name: ' prod-vectors ', fields: { url: 'https://qdrant.acme.io:6333' }, secretFields: { apikey: 's3cret' } });

	// The summary names the credential and its owner, and carries no value
	assert.deepEqual(created, { id: created.id, scope: 'team', scopeName: 'Platform', type: 'qdrant', name: 'prod-vectors', origin: 'https://qdrant.acme.io:6333', status: 'active' });
	assert.equal(JSON.stringify(await api.usable('qdrant')).includes('s3cret'), false);
	assert.deepEqual(api.secretsOf(created.id), { apikey: 's3cret' });

	// Ids are unique, and a name is required
	const second = await api.create({ type: 'qdrant', scope: 'user', name: 'local', fields: {}, secretFields: {} });
	assert.notEqual(second.id, created.id);
	await assert.rejects(api.create({ type: 'qdrant', scope: 'user', name: '  ', fields: {}, secretFields: {} }), /needs a name/);
});

test("a created credential never takes a seeded credential's id", async () => {
	const seeded: CredentialSummary = { id: 'mem-1', scope: 'org', scopeName: 'acme', type: 'qdrant', name: 'cold-vectors', origin: '', status: 'active' };
	const api = createMemoryCredentialsApi({ credentials: [seeded] });
	api.declareNode(PIPE, 'qdrant_1', 'qdrant');
	await api.pick(PIPE, 'qdrant_1', 'mem-1');

	// The next free id is taken, and the seeded credential and its pick are untouched
	const created = await api.create({ type: 'qdrant', scope: 'user', name: 'local', fields: {}, secretFields: {} });
	assert.equal(created.id, 'mem-2');
	assert.deepEqual(
		(await api.usable('qdrant')).map((credential) => [credential.id, credential.name]),
		[['mem-2', 'local'], ['mem-1', 'cold-vectors']]
	);
	assert.equal((await api.state(PIPE, 'qdrant_1')).pickId, 'mem-1');
});

test('a node declared with another type loses its pick; one with new scopes keeps it', async () => {
	const api = createMemoryCredentialsApi({ credentials: SEED });
	api.declareNode(PIPE, 'node_1', 'qdrant', ['tickets']);
	await api.pick(PIPE, 'node_1', 'team-1');

	// Same type, more scopes: the pick stays, and the node asks for the upgrade
	api.declareNode(PIPE, 'node_1', 'qdrant', ['tickets', 'faq']);
	assert.equal((await api.state(PIPE, 'node_1')).state, 'scope_upgrade');

	// Another type: the Qdrant pick cannot serve it
	api.declareNode(PIPE, 'node_1', 'google', ['tickets', 'faq']);
	assert.deepEqual(await api.state(PIPE, 'node_1'), { nodeId: 'node_1', type: 'google', scopes: ['tickets', 'faq'], state: 'missing' });
});

test("test runs the host's check, and passes by default", async () => {
	const api = createMemoryCredentialsApi({ credentials: SEED, test: (credential) => ({ ok: credential.scope !== 'org', message: credential.scope === 'org' ? 'Unauthorized' : 'Reached it' }) });
	assert.deepEqual(await api.test('team-1'), { ok: true, message: 'Reached it' });
	assert.deepEqual(await api.test('org-1'), { ok: false, message: 'Unauthorized' });
	assert.equal((await api.test('missing')).ok, false);
	assert.equal((await createMemoryCredentialsApi({ credentials: SEED }).test('team-1')).ok, true);
});
