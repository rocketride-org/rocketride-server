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
 * node:test suite for the Agent Connections seam over the SDK and its
 * fallback: the caller read from the account info, the types from the
 * catalog's credentials blocks, keyring records as connections, the
 * operations the server lacks throwing NotAvailableYetError, and the fallback
 * reaching the stand-in for exactly those. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ConnectResult, CredentialRecord, ServiceDefinitionsResponse } from 'rocketride';

import { NotAvailableYetError, isNotAvailableYet } from './api';
import type { AgentConnectionsApi } from './api';
import { withStandIn } from './fallbackApi';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { contextFromAccount, sdkAgentConnectionsApi, typesFromCatalog } from './sdkApi';
import type { IAgentConnectionsClient } from './sdkApi';
import { seedFor } from './testSeed';

// =============================================================================
// FIXTURES
// =============================================================================

/**
 * An account: home team dev, a member of dev and ds.
 *
 * @param orgPermissions - The org-level permissions.
 * @param devPermissions - The dev team's permissions.
 * @returns The account info.
 */
function account(orgPermissions: string[], devPermissions: string[]): ConnectResult {
	return {
		userId: 'u1',
		displayName: 'Rod',
		devTeam: 'dev',
		teamOrder: ['dev', 'ds'],
		organization: {
			id: 'acme',
			name: 'acme',
			permissions: orgPermissions,
			teams: [
				{ id: 'ds', name: 'Data Science', permissions: [] },
				{ id: 'dev', name: 'Development', permissions: devPermissions },
			],
		},
	} as unknown as ConnectResult;
}

/** A catalog with a Qdrant block declared twice (the first unresolved) and a service without one. */
const CATALOG = {
	services: {
		filesys: { title: 'Files' },
		store_qdrant_old: { credentials: { type: 'qdrant', properties: ['qdrant.url'] } },
		store_qdrant: { credentials: { type: 'qdrant', label: 'Qdrant', properties: [{ name: 'url', path: 'url', type: 'string' }, { name: 'apikey', path: 'apikey', type: 'string', secret: true }] } },
		llm_openai: { credentials: { type: 'openai', properties: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] } },
	},
} as unknown as ServiceDefinitionsResponse;

/** A keyring record. */
const RECORD: CredentialRecord = { id: 'k1', scope: 'team', scopeName: 'Development', type: 'qdrant', name: 'team-vectors', origin: 'https://q:6333', status: 'active', fields: { url: 'https://q:6333' }, scopes: [], createdAt: null, updatedAt: null, canEdit: true };

/**
 * A fake client over the fixtures, recording what it was sent.
 *
 * @param info - The account info.
 * @returns The client and its record of calls.
 */
function fakeClient(info: ConnectResult | undefined) {
	const sent: Array<[string, unknown]> = [];
	const client: IAgentConnectionsClient = {
		credentials: {
			list: async () => [RECORD],
			create: async (params) => {
				sent.push(['create', params]);
				return { id: 'k2', scope: params.scope, scopeName: 'Rod', type: params.type, name: params.name, origin: params.origin ?? '', status: 'active' };
			},
			update: async (id, changes) => {
				sent.push(['update', { id, changes }]);
				return { ...RECORD, ...(changes.name ? { name: changes.name } : {}) };
			},
			delete: async (id) => {
				sent.push(['delete', id]);
			},
			test: async () => ({ ok: true, available: true, message: 'ok' }),
		},
		getAccountInfo: () => info,
		getServices: async () => CATALOG,
	};
	return { client, sent };
}

// =============================================================================
// TESTS
// =============================================================================

test('the caller comes from the account info: home team, team and org admin roles', () => {
	// A team admin of Development: that team, home first
	const teamAdmin = contextFromAccount(account([], ['team.admin']));
	assert.deepEqual(teamAdmin.homeTeam, { id: 'dev', name: 'Development' });
	assert.deepEqual(teamAdmin.teamsAdministered, [{ id: 'dev', name: 'Development' }]);
	assert.equal(teamAdmin.workspaceAdmin, false);
	// An org admin administers every team, in their team order
	const admin = contextFromAccount(account(['org.admin'], []));
	assert.equal(admin.workspaceAdmin, true);
	assert.deepEqual(admin.teamsAdministered.map((team) => team.id), ['dev', 'ds']);
	assert.deepEqual(admin.workspace, { id: 'acme', name: 'acme' });
});

test('the types come from the catalog’s credentials blocks, resolved fields winning', () => {
	const types = typesFromCatalog(CATALOG);
	assert.deepEqual(types.map((type) => [type.type, type.label, type.fields?.length ?? null]), [
		['openai', 'Openai', 1],
		['qdrant', 'Qdrant', 2],
	]);
});

test('keyring records are connections: a team one is the home team’s, its type’s secrets held', async () => {
	const api = sdkAgentConnectionsApi(fakeClient(account([], ['team.admin'])).client);
	const [connection] = await api.listConnections();
	assert.deepEqual(connection.level, { kind: 'team', teamId: 'dev' });
	assert.deepEqual(connection.secretsSet, ['apikey']);
	assert.equal(connection.grants, undefined);
	assert.equal(connection.usedBy, undefined);
});

test('a create goes to the keyring; a non-home team is refused, not stood in for', async () => {
	const { client, sent } = fakeClient(account(['org.admin'], []));
	const api = sdkAgentConnectionsApi(client);
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: 'dev' }, name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' }, origin: 'https://u' });
	assert.deepEqual(created.level, { kind: 'team', teamId: 'dev' });
	assert.deepEqual(sent[0], ['create', { type: 'qdrant', scope: 'team', name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' }, origin: 'https://u' }]);
	// Data Science is not the home team: an ordinary refusal
	const refusal = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: 'ds' }, name: 'y', fields: {}, secretFields: {} }).catch((caught: unknown) => caught);
	assert.ok(refusal instanceof Error);
	assert.equal(isNotAvailableYet(refusal), false);
});

test('what the server lacks throws NotAvailableYetError', async () => {
	const api = sdkAgentConnectionsApi(fakeClient(account([], [])).client);
	await assert.rejects(api.listAgents(), NotAvailableYetError);
	await assert.rejects(api.setNodeChoices('a', 'n', []), NotAvailableYetError);
	await assert.rejects(api.allowAccess('k1', ['x']), NotAvailableYetError);
	await assert.rejects(api.testConnection({ input: { type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} } }), NotAvailableYetError);
	// No identity on the connection: no context either
	await assert.rejects(sdkAgentConnectionsApi(fakeClient(undefined).client).context(), NotAvailableYetError);
});

test('the fallback reaches the stand-in only for what the server lacks', async () => {
	const { client } = fakeClient(account([], ['team.admin']));
	const standIn = createMemoryAgentConnectionsApi(seedFor('teamAdmin'));
	const api = withStandIn(sdkAgentConnectionsApi(client), standIn);
	// Served by the server: its connections, not the stand-in's
	assert.deepEqual((await api.listConnections()).map((connection) => connection.id), ['k1']);
	// The server has no agents yet: the stand-in's
	assert.equal((await api.listAgents()).length, 4);
	// A refusal from the server stands
	const failing: AgentConnectionsApi = { ...sdkAgentConnectionsApi(client), deleteConnection: async () => { throw new Error('refused'); } };
	await assert.rejects(withStandIn(failing, standIn).deleteConnection('c3'), /refused/);
	assert.equal((await standIn.listConnections()).some((connection) => connection.id === 'c3'), true);
});
