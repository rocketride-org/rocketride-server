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

const summary = { id: 'row-1', scope: 'user', scopeId: 'user-1', scopeName: 'Ada Lovelace', type: 'qdrant', name: 'prod-vectors', origin: 'https://q.example.com', status: 'active' };
const record = { ...summary, fields: { 'url': 'https://q.example.com' }, scopes: [], createdAt: '2026-11-30T18:04:05Z', updatedAt: '2026-11-30T18:04:05Z', canEdit: true };

function fakeClient(body: unknown) {
	return { call: jest.fn(async () => body) } as any;
}

describe('CredentialsApi', () => {
	it('context sends the context subcommand and returns who the person is', async () => {
		const context = { user: { id: 'user-1', name: 'Ada Lovelace' }, homeTeam: { id: 'team-1', name: 'Builders' }, teamsAdministered: [], workspace: { id: 'org-1', name: 'Acme' }, workspaceAdmin: false };
		const client = fakeClient(context);
		expect(await new CredentialsApi(client).context()).toEqual(context);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'context' });
	});

	it('types sends the types subcommand and unwraps the list', async () => {
		const type = { type: 'qdrant', label: 'Qdrant', description: 'A Qdrant cluster', fields: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] };
		const client = fakeClient({ types: [type] });
		expect(await new CredentialsApi(client).types()).toEqual([type]);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'types' });
		expect(await new CredentialsApi(fakeClient({})).types()).toEqual([]);
	});

	it('overview sends the overview subcommand and returns the server\'s answer unchanged', async () => {
		const using = { credentialId: 'row-1', name: 'prod-vectors', scope: 'user', scopeId: 'user-1', scopeName: 'Ada Lovelace' };
		const use = {
			agentKey: 'acme.docBrain', agentName: 'Doc brain', kind: 'agent', nodeId: 'qdrant_1', nodeTitle: 'Knowledge base', type: 'qdrant', scopes: ['invoices'],
			using, missing: [], choice: null,
			options: [{ ...using, selectable: true, isDefault: true, canEdit: true }, { credentialId: 'row-9', name: 'team-vectors', scope: 'team', scopeId: 'team-1', scopeName: 'Builders', selectable: false, isDefault: true, note: 'your connection is used', canEdit: false }],
		};
		const overview = {
			ctx: { user: { id: 'user-1', name: 'Ada Lovelace' }, homeTeam: { id: 'team-1', name: 'Builders' }, teamsAdministered: [], workspace: { id: 'org-1', name: 'Acme' }, workspaceAdmin: false },
			connections: [{ ...record, isDefault: true, usedBy: 1 }],
			uses: [use],
		};
		const client = fakeClient(overview);
		const answered = await new CredentialsApi(client).overview();
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'overview' });
		expect(answered).toEqual(overview);
		// The server's own answer for the use, read as is: no ladder on the client
		expect(answered.uses[0].using?.credentialId).toBe('row-1');
		expect(answered.connections[0].isDefault).toBe(true);
	});

	it('use sends the agent, the node and the connection, and returns the stored choice', async () => {
		const client = fakeClient({ agentKey: 'acme.docBrain', nodeId: 'qdrant_1', choice: 'row-2' });
		expect(await new CredentialsApi(client).use('acme.docBrain', 'qdrant_1', 'row-2')).toEqual({ agentKey: 'acme.docBrain', nodeId: 'qdrant_1', choice: 'row-2' });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'use', agentKey: 'acme.docBrain', nodeId: 'qdrant_1', credentialId: 'row-2' });
	});

	it('use sends a null connection to clear the choice', async () => {
		const client = fakeClient({ agentKey: 'acme.docBrain', nodeId: 'qdrant_1', choice: null });
		expect((await new CredentialsApi(client).use('acme.docBrain', 'qdrant_1', null)).choice).toBeNull();
		// The null is sent, not left out: it is what clears
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'use', agentKey: 'acme.docBrain', nodeId: 'qdrant_1', credentialId: null });
	});

	it('setDefault sends the credential and returns the record', async () => {
		const client = fakeClient({ ...record, isDefault: true });
		const made = await new CredentialsApi(client).setDefault('row-1');
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'setDefault', credentialId: 'row-1' });
		expect(made.isDefault).toBe(true);
	});

	it('has no agents or choose: the overview and use replace them', () => {
		const api = new CredentialsApi(fakeClient({})) as unknown as Record<string, unknown>;
		expect(api.agents).toBeUndefined();
		expect(api.choose).toBeUndefined();
	});

	it('allow sends the credential and the scopes and returns the record', async () => {
		const client = fakeClient({ ...record, scopes: ['invoices'] });
		const allowed = await new CredentialsApi(client).allow('row-1', ['invoices']);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'allow', credentialId: 'row-1', scopes: ['invoices'] });
		expect(allowed.scopes).toEqual(['invoices']);
	});

	it('create sends fields and secret fields apart and returns the summary', async () => {
		const client = fakeClient(summary);
		const created = await new CredentialsApi(client).create({ type: 'qdrant', scope: 'user', name: 'prod-vectors', fields: { 'url': 'https://q.example.com' }, secretFields: { 'apikey': 'k' } });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'create', type: 'qdrant', scope: 'user', name: 'prod-vectors', fields: { 'url': 'https://q.example.com' }, secretFields: { 'apikey': 'k' } });
		expect(created).toEqual(summary);
	});

	it('create answers whether the new connection is its level\'s default', async () => {
		// The first connection a level adds is its default with nothing stored
		const created = await new CredentialsApi(fakeClient({ ...summary, isDefault: true })).create({ type: 'qdrant', scope: 'user', name: 'prod-vectors', secretFields: { 'apikey': 'k' } });
		expect(created.isDefault).toBe(true);
	});

	it('create sends empty fields when none are given, and never an origin (the type has it)', async () => {
		const client = fakeClient(summary);
		// An origin a caller sends past the type is not sent on: the type has it
		await new CredentialsApi(client).create({ type: 'qdrant', scope: 'team', name: 'shared', secretFields: { 'apikey': 'k' }, ...({ origin: 'https://q.example.com' } as object) });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'create', type: 'qdrant', scope: 'team', name: 'shared', fields: {}, secretFields: { 'apikey': 'k' } });
	});

	it('create names the team only when one is given', async () => {
		const client = fakeClient(summary);
		await new CredentialsApi(client).create({ type: 'qdrant', scope: 'team', teamId: 'team-2', name: 'shared', secretFields: { 'apikey': 'k' } });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'create', type: 'qdrant', scope: 'team', name: 'shared', fields: {}, secretFields: { 'apikey': 'k' }, teamId: 'team-2' });
	});

	it('test sends the credential and returns the result', async () => {
		const result = { ok: false, available: false, message: 'Testing is not available for qdrant yet' };
		const client = fakeClient(result);
		expect(await new CredentialsApi(client).test('row-1')).toEqual(result);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'test', credentialId: 'row-1' });
	});

	it('test sends the targets named, and returns each target\'s result', async () => {
		const result = { ok: false, available: true, message: 'failed: HTTP 404, NoSuchBucket', results: [{ scope: 'docs', ok: false, status: 404, code: 'NoSuchBucket', message: 'HTTP 404, NoSuchBucket' }] };
		const client = fakeClient(result);
		expect(await new CredentialsApi(client).test('row-1', ['docs'])).toEqual(result);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'test', credentialId: 'row-1', scopes: ['docs'] });
	});

	it('list sends no filter by default and unwraps the list', async () => {
		const client = fakeClient({ credentials: [record] });
		expect(await new CredentialsApi(client).list()).toEqual([record]);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'list' });
	});

	it('list answers why a credential is not served as it was saved, beside the others', async () => {
		const problem = 'This connection was saved with its own address, which OpenAI connections no longer take: create it again';
		const unserved = { ...record, id: 'row-2', type: 'openai', problem };
		const client = fakeClient({ credentials: [record, unserved] });

		const listed = await new CredentialsApi(client).list();

		// Typed on the record, optional: a credential the proxy serves as it was saved answers none
		expect(listed.map((row) => row.problem)).toEqual([undefined, problem]);
	});

	it('list sends only the filters given and answers an empty list when the server sends none', async () => {
		const client = fakeClient({});
		expect(await new CredentialsApi(client).list({ type: 'qdrant', status: 'disabled' })).toEqual([]);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'list', type: 'qdrant', status: 'disabled' });
		await new CredentialsApi(client).list({ scope: 'team' });
		expect(client.call).toHaveBeenLastCalledWith('rrext_credentials', { subcommand: 'list', scope: 'team' });
	});

	it('update sends the credential and only the changes given, and returns the record', async () => {
		const client = fakeClient({ ...record, status: 'disabled' });
		const updated = await new CredentialsApi(client).update('row-1', { status: 'disabled', ...({ origin: '' } as object) });
		// No origin is sent: a connection's origin comes from its type
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'update', credentialId: 'row-1', status: 'disabled' });
		expect(updated.status).toBe('disabled');
	});

	it('update sends a rename, new fields and new secret fields apart, with their destination', async () => {
		const client = fakeClient(record);
		await new CredentialsApi(client).update('row-1', { name: 'renamed', fields: { 'url': 'https://q2.example.com' }, secretFields: { 'apikey': 'k2' }, destination: { 'url': 'https://q2.example.com' } });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'update', credentialId: 'row-1', name: 'renamed', fields: { 'url': 'https://q2.example.com' }, secretFields: { 'apikey': 'k2' }, destination: { 'url': 'https://q2.example.com' } });
	});

	it('update sends the scopes a form loaded beside those it saves (R254)', async () => {
		const client = fakeClient(record);
		await new CredentialsApi(client).update('row-1', { fields: { 'url': 'https://q2.example.com', 'scopes': ['docs', 'new'] }, scopesLoaded: ['docs', 'old'] });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'update', credentialId: 'row-1', fields: { 'url': 'https://q2.example.com', 'scopes': ['docs', 'new'] }, scopesLoaded: ['docs', 'old'] });
	});

	it('delete sends the credential and resolves to undefined', async () => {
		const client = fakeClient({ id: 'row-1' });
		expect(await new CredentialsApi(client).delete('row-1')).toBeUndefined();
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'delete', credentialId: 'row-1' });
	});

	it('a traced create or update request carries no secret field', () => {
		for (const subcommand of ['create', 'update']) {
			const traced = redactProtocolMessage({ command: 'rrext_credentials', arguments: { subcommand, name: 'prod-vectors', secretFields: { 'apikey': 'THE-SECRET' } } });
			expect(JSON.stringify(traced)).not.toContain('THE-SECRET');
			expect(traced.arguments.name).toBe('prod-vectors');
		}
	});
});
