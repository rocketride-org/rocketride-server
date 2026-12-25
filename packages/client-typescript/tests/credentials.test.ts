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

const summary = { id: 'row-1', scope: 'user', scopeId: 'user-1', scopeName: 'Ada Lovelace', type: 'qdrant', name: 'prod-vectors', origin: 'https://q.example.com', status: 'active', canEdit: true, used: true, scopes: { collection: ['docs'] }, revision: '3' };
const record = { ...summary, fields: { 'url': 'https://q.example.com' }, createdAt: '2026-11-30T18:04:05Z', updatedAt: '2026-11-30T18:04:05Z' };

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

	it('types sends the types subcommand and unwraps the list, each type with its standard name', async () => {
		const type = { type: 'qdrant', label: 'Qdrant', standardName: 'Qdrant', description: 'A Qdrant cluster', fields: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] };
		const client = fakeClient({ types: [type] });
		expect(await new CredentialsApi(client).types()).toEqual([type]);
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'types' });
		expect(await new CredentialsApi(fakeClient({})).types()).toEqual([]);
	});

	it('create sends fields and secret fields apart and returns the summary', async () => {
		const client = fakeClient(summary);
		const created = await new CredentialsApi(client).create({ type: 'qdrant', scope: 'user', name: 'prod-vectors', fields: { 'url': 'https://q.example.com' }, secretFields: { 'apikey': 'k' } });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'create', type: 'qdrant', scope: 'user', name: 'prod-vectors', fields: { 'url': 'https://q.example.com' }, secretFields: { 'apikey': 'k' } });
		expect(created).toEqual(summary);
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

	it('list answers, per connection, whether it is the one its name finds and whether the caller may change it', async () => {
		// A team's connection the caller has overridden with one of their own of the same name: not the one used
		const overridden = { ...record, id: 'row-3', scope: 'team', scopeId: 'team-1', scopeName: 'Builders', canEdit: false, used: false };
		const listed = await new CredentialsApi(fakeClient({ credentials: [record, overridden] })).list();
		expect(listed.map((row) => [row.id, row.used, row.canEdit])).toEqual([
			['row-1', true, true],
			['row-3', false, false],
		]);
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

	it('update sends what the connection allows from now beside its other changes', async () => {
		const client = fakeClient(record);
		await new CredentialsApi(client).update('row-1', { fields: { 'url': 'https://q2.example.com' }, scopes: { collection: ['docs', 'new'] } }).catch(() => undefined);
		expect(client.call.mock.calls).toEqual([['rrext_credentials', { subcommand: 'update', credentialId: 'row-1', fields: { 'url': 'https://q2.example.com' }, scopes: { collection: ['docs', 'new'] } }]]);
	});

	it('update sends the revision the editor loaded, which the server refuses once another write moved it', async () => {
		const client = fakeClient(record);
		await new CredentialsApi(client).update('row-1', { scopes: { collection: ['docs'] }, revision: '4' });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'update', credentialId: 'row-1', scopes: { collection: ['docs'] }, revision: '4' });
	});

	it('update does not spread a non-array clearSecretFields into a character array', async () => {
		const client = fakeClient(record);
		await new CredentialsApi(client).update('row-1', { clearSecretFields: 'readPassword' as unknown as string[] });
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'update', credentialId: 'row-1', clearSecretFields: 'readPassword' });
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
