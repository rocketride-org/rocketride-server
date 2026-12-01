/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

import { describe, it, expect, jest } from '@jest/globals';
import { CredentialsApi } from '../src/client/credentials';
import { redactProtocolMessage } from '../src/client/core/TransportBase';

const summary = { id: 'row-1', scope: 'user', scopeName: 'Ada Lovelace', type: 'qdrant', name: 'prod-vectors', origin: 'https://q.example.com', status: 'active' };

function fakeClient(body: unknown) {
	return { call: jest.fn(async () => body) } as any;
}

describe('CredentialsApi', () => {
	it('usable sends the type and unwraps the list', async () => {
		const client = fakeClient({ credentials: [summary] });
		const rows = await new CredentialsApi(client).usable('qdrant');
		expect(client.call).toHaveBeenCalledWith('rrext_credentials_usable', { type: 'qdrant' });
		expect(rows).toEqual([summary]);
	});

	it('usable answers an empty list when the server sends none', async () => {
		expect(await new CredentialsApi(fakeClient({})).usable('qdrant')).toEqual([]);
	});

	it('state sends the project, node and type and returns the state', async () => {
		const state = { nodeId: 'qdrant_1', type: 'qdrant', pickId: 'row-1', scopes: [], state: 'satisfied' };
		const client = fakeClient(state);
		expect(await new CredentialsApi(client).state('docBrain', 'qdrant_1', 'qdrant')).toEqual(state);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials_state', { projectId: 'docBrain', nodeId: 'qdrant_1', type: 'qdrant' });
	});

	it('pick sends the project, node and credential and resolves to undefined', async () => {
		const client = fakeClient({ nodeId: 'qdrant_1', pickId: 'row-1' });
		expect(await new CredentialsApi(client).pick('docBrain', 'qdrant_1', 'row-1')).toBeUndefined();
		expect(client.call).toHaveBeenCalledWith('rrext_credentials_pick', { projectId: 'docBrain', nodeId: 'qdrant_1', credentialId: 'row-1' });
	});

	it('create sends fields and secret fields apart and returns the summary', async () => {
		const client = fakeClient(summary);
		const created = await new CredentialsApi(client).create({ type: 'qdrant', scope: 'user', name: 'prod-vectors', fields: { 'qdrant.url': 'https://q.example.com' }, secretFields: { 'qdrant.apikey': 'k' } });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials_create', { type: 'qdrant', scope: 'user', name: 'prod-vectors', fields: { 'qdrant.url': 'https://q.example.com' }, secretFields: { 'qdrant.apikey': 'k' } });
		expect(created).toEqual(summary);
	});

	it('create sends an origin only when one is given, and empty fields when none are', async () => {
		const client = fakeClient(summary);
		await new CredentialsApi(client).create({ type: 'qdrant', scope: 'team', name: 'shared', secretFields: { 'qdrant.apikey': 'k' }, origin: 'https://q.example.com' });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials_create', { type: 'qdrant', scope: 'team', name: 'shared', fields: {}, secretFields: { 'qdrant.apikey': 'k' }, origin: 'https://q.example.com' });
	});

	it('test sends the credential and returns the result', async () => {
		const result = { ok: false, available: false, message: 'Testing is not available for qdrant yet' };
		const client = fakeClient(result);
		expect(await new CredentialsApi(client).test('row-1')).toEqual(result);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials_test', { credentialId: 'row-1' });
	});

	it('a traced create request carries no secret field', () => {
		const traced = redactProtocolMessage({ command: 'rrext_credentials_create', arguments: { name: 'prod-vectors', secretFields: { 'qdrant.apikey': 'THE-SECRET' } } });
		expect(JSON.stringify(traced)).not.toContain('THE-SECRET');
		expect(traced.arguments.name).toBe('prod-vectors');
	});
});
