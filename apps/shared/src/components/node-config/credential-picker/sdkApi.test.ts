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
 * node:test suite for the keyring seam over the client SDK, against a fake
 * client: every operation passes its arguments to `client.credentials` as
 * they came and maps the answer field by field, an origin is sent only when
 * the input names one, a refusal surfaces as an Error with readable words,
 * nothing is logged (so no secret can be), and the credential line runs over
 * it end to end. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { CredentialSummary as SdkCredentialSummary } from 'rocketride';

import { loadCredentialLine } from './CredentialLine';
import { sdkCredentialsApi, seamError } from './sdkApi';
import type { ICredentialsClient } from './sdkApi';

// =============================================================================
// FIXTURES
// =============================================================================

/** The SDK's credentials namespace, as the fake implements it. */
type SdkCredentials = ICredentialsClient['credentials'];

/** One recorded call: the method's name and its arguments. */
type Call = [string, ...unknown[]];

/** The pipeline's `.pipe` project id. */
const PIPE = 'docBrain';

/** A team credential as the server lists it. */
const SDK_TEAM: SdkCredentialSummary = { id: 'team-1', scope: 'team', scopeName: 'Platform', type: 'qdrant', name: 'prod-vectors', origin: 'https://qdrant.acme.io:6333', status: 'active' };

/**
 * A fake client whose `credentials` records every call and answers with
 * defaults, or with the overrides given.
 *
 * @param overrides - Answers to use in place of the defaults.
 * @returns The client and the calls it received, in order.
 */
function fakeClient(overrides: Partial<SdkCredentials> = {}): { client: ICredentialsClient; calls: Call[] } {
	const calls: Call[] = [];

	// What each method answers unless the test says otherwise
	const answers: SdkCredentials = {
		usable: async () => [SDK_TEAM],
		state: async (_projectId, nodeId, type) => ({ nodeId, type, scopes: [], state: 'missing' }),
		pick: async () => undefined,
		create: async (params) => ({ ...SDK_TEAM, id: 'new-1', name: params.name, origin: params.origin ?? '' }),
		test: async () => ({ ok: true, message: 'Reached it' }),
		...overrides,
	};

	// Every method records its arguments before it answers
	const credentials: SdkCredentials = {
		usable: (...args) => {
			calls.push(['usable', ...args]);
			return answers.usable(...args);
		},
		state: (...args) => {
			calls.push(['state', ...args]);
			return answers.state(...args);
		},
		pick: (...args) => {
			calls.push(['pick', ...args]);
			return answers.pick(...args);
		},
		create: (...args) => {
			calls.push(['create', ...args]);
			return answers.create(...args);
		},
		test: (...args) => {
			calls.push(['test', ...args]);
			return answers.test(...args);
		},
	};
	return { client: { credentials }, calls };
}

// =============================================================================
// MAPPING
// =============================================================================

test('usable, state, pick and test pass their arguments as they came and map the answers one to one', async () => {
	const { client, calls } = fakeClient({ state: async (_projectId, nodeId, type) => ({ nodeId, type, pickId: 'team-1', scopes: ['tickets'], state: 'satisfied' }) });
	const api = sdkCredentialsApi(client);

	// Each answer is the server's, in the seam's shape
	assert.deepEqual(await api.usable('qdrant'), [SDK_TEAM]);
	assert.deepEqual(await api.state(PIPE, 'qdrant_1', 'qdrant'), { nodeId: 'qdrant_1', type: 'qdrant', pickId: 'team-1', scopes: ['tickets'], state: 'satisfied' });
	assert.equal(await api.pick(PIPE, 'qdrant_1', 'team-1'), undefined);
	assert.deepEqual(await api.test('team-1'), { ok: true, message: 'Reached it' });

	// And each call reached the SDK with the same arguments, in the same order
	assert.deepEqual(calls, [
		['usable', 'qdrant'],
		['state', PIPE, 'qdrant_1', 'qdrant'],
		['pick', PIPE, 'qdrant_1', 'team-1'],
		['test', 'team-1'],
	]);
});

test('a state with no pick carries no pickId, and a test with no words carries no message', async () => {
	const { client } = fakeClient({ test: async () => ({ ok: false }) });
	const api = sdkCredentialsApi(client);
	assert.deepEqual(await api.state(PIPE, 'qdrant_1', 'qdrant'), { nodeId: 'qdrant_1', type: 'qdrant', scopes: [], state: 'missing' });
	assert.deepEqual(await api.test('team-1'), { ok: false });
});

test("a test's availability passes through as the server sent it", async () => {
	// No catalog test for the type: available false, and ok is no verdict
	const unavailable = sdkCredentialsApi(fakeClient({ test: async () => ({ ok: false, available: false, message: 'Testing is not available for qdrant yet' }) }).client);
	assert.deepEqual(await unavailable.test('team-1'), { ok: false, available: false, message: 'Testing is not available for qdrant yet' });

	// A real result says so too
	const real = sdkCredentialsApi(fakeClient({ test: async () => ({ ok: true, available: true }) }).client);
	assert.deepEqual(await real.test('team-1'), { ok: true, available: true });
});

test('only the fields the seam names reach it: anything else the client returns stays behind', async () => {
	// A summary carrying a field the seam does not name (never a secret, but the adapter does not trust that)
	const extra = { ...SDK_TEAM, secret: 's3cret' } as SdkCredentialSummary;
	const { client } = fakeClient({ usable: async () => [extra], create: async () => extra });
	const api = sdkCredentialsApi(client);
	assert.equal(JSON.stringify(await api.usable('qdrant')).includes('s3cret'), false);
	assert.equal(JSON.stringify(await api.create({ type: 'qdrant', scope: 'team', name: 'prod-vectors', fields: {}, secretFields: { apikey: 's3cret' } })).includes('s3cret'), false);
});

test('create sends the input as the SDK takes it, with an origin only when the input names one', async () => {
	const { client, calls } = fakeClient();
	const api = sdkCredentialsApi(client);

	// A type with no fixed origin: the origin the form found rides along
	const created = await api.create({ type: 'qdrant', scope: 'team', name: 'prod-vectors', fields: { url: 'https://qdrant.acme.io:6333' }, secretFields: { apikey: 's3cret' }, origin: 'https://qdrant.acme.io:6333' });
	assert.deepEqual(created, { id: 'new-1', scope: 'team', scopeName: 'Platform', type: 'qdrant', name: 'prod-vectors', origin: 'https://qdrant.acme.io:6333', status: 'active' });

	// A type with a fixed one: no origin key at all, so the SDK sends none
	await api.create({ type: 'openai', scope: 'user', name: 'mine', fields: {}, secretFields: { apikey: 'sk-1' } });
	assert.deepEqual(calls, [
		['create', { type: 'qdrant', scope: 'team', name: 'prod-vectors', fields: { url: 'https://qdrant.acme.io:6333' }, secretFields: { apikey: 's3cret' }, origin: 'https://qdrant.acme.io:6333' }],
		['create', { type: 'openai', scope: 'user', name: 'mine', fields: {}, secretFields: { apikey: 'sk-1' } }],
	]);
	assert.equal('origin' in (calls[1][1] as object), false);
});

// =============================================================================
// ERRORS
// =============================================================================

test('a refusal surfaces as the seam error: an Error, its words kept, never "[object Object]"', async () => {
	// The SDK's own exception is an Error: the very one reaches the caller, message and code intact
	const refused = Object.assign(new Error('No credential with that id is yours to use'), { code: 'TASK_PERMISSION' });
	const { client } = fakeClient({ pick: async () => Promise.reject(refused), usable: async () => Promise.reject({ message: 'socket closed' }) });
	const api = sdkCredentialsApi(client);
	await assert.rejects(api.pick(PIPE, 'qdrant_1', 'org-9'), (caught) => caught === refused);

	// Anything else thrown becomes an Error with its words, or says it has none
	await assert.rejects(api.usable('qdrant'), (caught) => caught instanceof Error && caught.message === 'socket closed');
	assert.equal(seamError('timed out').message, 'timed out');
	assert.equal(seamError({ code: 7 }).message, 'The keyring did not say why');
	assert.equal(seamError(undefined).message, 'The keyring did not say why');
});

test('nothing is logged, on success or on a refusal, so no secret can reach a console', async () => {
	// Every console channel is counted while a create succeeds and another is refused
	const channels = ['log', 'info', 'warn', 'error', 'debug'] as const;
	const saved = channels.map((channel) => console[channel]);
	let written = 0;
	for (const channel of channels) {
		console[channel] = () => {
			written += 1;
		};
	}
	try {
		const ok = sdkCredentialsApi(fakeClient().client);
		await ok.create({ type: 'qdrant', scope: 'user', name: 'local', fields: {}, secretFields: { apikey: 's3cret' } });
		const refused = sdkCredentialsApi(fakeClient({ create: async () => Promise.reject(new Error('The name is taken')) }).client);
		await assert.rejects(refused.create({ type: 'qdrant', scope: 'user', name: 'local', fields: {}, secretFields: { apikey: 's3cret' } }), /The name is taken/);
	} finally {
		// The console as it was, whatever happened
		channels.forEach((channel, index) => {
			console[channel] = saved[index];
		});
	}
	assert.equal(written, 0);
});

// =============================================================================
// END TO END
// =============================================================================

test('the credential line over the adapter picks the only credential under the project id and shows it picked', async () => {
	// A server that records the pick and reports it on the next read
	let picked: string | undefined;
	const { client, calls } = fakeClient({
		state: async (_projectId, nodeId, type) => (picked ? { nodeId, type, pickId: picked, scopes: [], state: 'satisfied' } : { nodeId, type, scopes: [], state: 'missing' }),
		pick: async (_projectId, _nodeId, credentialId) => {
			picked = credentialId;
		},
	});
	const host = { api: sdkCredentialsApi(client), projectId: PIPE };

	// Read, pick the one credential, read again: every call names the project, the node and (for state) the type
	const snapshot = await loadCredentialLine(host, 'qdrant_1', 'qdrant', { tried: { current: null }, pending: { current: null }, isCurrent: () => true });
	assert.equal(snapshot?.state.state, 'satisfied');
	assert.equal(snapshot?.state.pickId, 'team-1');
	assert.deepEqual(calls, [
		['state', PIPE, 'qdrant_1', 'qdrant'],
		['usable', 'qdrant'],
		['pick', PIPE, 'qdrant_1', 'team-1'],
		['state', PIPE, 'qdrant_1', 'qdrant'],
	]);
});
