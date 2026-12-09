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
 * node:test suite for the Agent Connections seam over the SDK: every seam
 * operation served by one `client.credentials` call (`rrext_credentials`),
 * the server's answers copied as the seam names them (a team connection its
 * own team's, what a connection allows, its use count), what the server does
 * not answer left blank, and a refusal passed on as it came. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { AgentConnections, ConnectionsContext, CredentialRecord, CredentialTypeInfo } from 'rocketride';

import { agentProblemCount, connectionIndex, nodeRowStatus } from './model';
import { sdkAgentConnectionsApi, typesFromServer } from './sdkApi';
import type { IAgentConnectionsClient } from './sdkApi';

// =============================================================================
// FIXTURES
// =============================================================================

/** The caller, as `context` answers: a team admin of Development, home there. */
const CONTEXT: ConnectionsContext = {
	user: { id: 'u1', name: 'Rod' },
	homeTeam: { id: 'dev', name: 'Development' },
	teamsAdministered: [{ id: 'dev', name: 'Development' }],
	workspace: { id: 'acme', name: 'acme' },
	workspaceAdmin: false,
};

/** The types, as `types` answers: Qdrant with its scopes field, OpenAI with a key alone. */
const TYPES: CredentialTypeInfo[] = [
	{ type: 'openai', label: 'OpenAI', description: 'The OpenAI API, with an API key.', fields: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] },
	{
		type: 'qdrant',
		label: 'Qdrant',
		description: 'A Qdrant cluster.',
		fields: [
			{ name: 'url', path: 'url', type: 'string' },
			{ name: 'apikey', path: 'apikey', type: 'string', secret: true },
			{ name: 'scopes', path: 'scopes', type: 'array', item: { name: 'collection', type: 'string' }, default: [] },
		],
	},
];

/** The agents, as `agents` answers: one node that needs a collection, chosen by the team. */
const AGENTS: AgentConnections[] = [{ key: 'dev:docBrain', name: 'Doc brain', nodes: [{ nodeId: 'qdrant_1', title: 'Knowledge base', type: 'qdrant', scopes: ['docs'], choices: { teams: { dev: 'k1' } } }] }];

/** A keyring record, as `list` answers: a team's, allowing one collection, chosen once. */
const RECORD: CredentialRecord = {
	id: 'k1',
	scope: 'team',
	scopeId: 'dev',
	scopeName: 'Development',
	type: 'qdrant',
	name: 'team-vectors',
	origin: 'https://q:6333',
	status: 'active',
	fields: { url: 'https://q:6333', scopes: ['other'] },
	scopes: ['other'],
	createdAt: null,
	updatedAt: null,
	canEdit: true,
	usedBy: 1,
};

/**
 * A fake client over the fixtures, recording what it was sent.
 *
 * @param overrides - Calls to answer differently.
 * @returns The client and its record of calls.
 */
function fakeClient(overrides: Partial<IAgentConnectionsClient['credentials']> = {}) {
	const sent: Array<[string, unknown]> = [];
	const client: IAgentConnectionsClient = {
		credentials: {
			context: async () => CONTEXT,
			types: async () => {
				sent.push(['types', null]);
				return TYPES;
			},
			agents: async () => AGENTS,
			choose: async (agentKey, nodeId, changes) => {
				sent.push(['choose', { agentKey, nodeId, changes }]);
				return { teams: {} };
			},
			allow: async (credentialId, scopes) => {
				sent.push(['allow', { credentialId, scopes }]);
				return { ...RECORD, scopes: [...RECORD.scopes, ...scopes], fields: { ...RECORD.fields, scopes: [...RECORD.scopes, ...scopes] } };
			},
			list: async () => [RECORD],
			create: async (params) => {
				sent.push(['create', params]);
				return { id: 'k2', scope: params.scope, scopeId: params.teamId ?? 'u1', scopeName: 'Data Science', type: params.type, name: params.name, origin: '', status: 'active' };
			},
			update: async (id, changes) => {
				sent.push(['update', { id, changes }]);
				return { ...RECORD, ...(changes.name ? { name: changes.name } : {}) };
			},
			delete: async (id) => {
				sent.push(['delete', id]);
			},
			test: async () => ({ ok: false, available: false, message: 'Testing is not available for qdrant yet' }),
			...overrides,
		},
	};
	return { client, sent };
}

// =============================================================================
// TESTS
// =============================================================================

test('the caller, the types and the agents are the server’s answers', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	assert.deepEqual(await api.context(), CONTEXT);
	// The types with their resolved fields (the form draws from them), read once per adapter
	const types = await api.connectionTypes();
	assert.deepEqual(types.map((type) => [type.type, type.label, type.fields?.map((field) => field.path)]), [
		['openai', 'OpenAI', ['apikey']],
		['qdrant', 'Qdrant', ['url', 'apikey', 'scopes']],
	]);
	await api.connectionTypes();
	assert.equal(sent.filter(([call]) => call === 'types').length, 1);
	// The agents, each node with what it needs and its choices
	assert.deepEqual(await api.listAgents(), [{ key: 'dev:docBrain', name: 'Doc brain', nodes: [{ nodeId: 'qdrant_1', title: 'Knowledge base', type: 'qdrant', scopes: ['docs'], choices: { teams: { dev: 'k1' } } }] }]);
});

test('a node’s recorded component reaches the panel, so its Test checks what the node needs', async () => {
	// Failing first: the adapter dropped `provider`, so NodePanel's Test never sent `node`. The pair: a node the
	// server records no component for has none (above), and the panel keeps its "Run the agent once" hint
	const recorded: AgentConnections[] = [{ ...AGENTS[0], nodes: [{ ...AGENTS[0].nodes[0], provider: 'store_qdrant' }] }];
	const { client } = fakeClient({ agents: async () => recorded });
	const [agent] = await sdkAgentConnectionsApi(client).listAgents();
	assert.equal(agent.nodes[0].provider, 'store_qdrant');
	const { client: blank } = fakeClient({ agents: async () => [{ ...AGENTS[0], nodes: [{ ...AGENTS[0].nodes[0], provider: '' }] }] });
	const [unrecorded] = await sdkAgentConnectionsApi(blank).listAgents();
	assert.equal('provider' in unrecorded.nodes[0], false);
});

test('a keyring record is a connection: its own team’s, what it allows, its use count; the rest blank', async () => {
	const [connection] = await sdkAgentConnectionsApi(fakeClient().client).listConnections();
	// The team is the one the record names, not the caller's home team
	assert.deepEqual(connection.level, { kind: 'team', teamId: 'dev' });
	assert.equal(connection.ownerName, 'Development');
	assert.deepEqual(connection.grants, ['other']);
	assert.deepEqual(connection.fields, { url: 'https://q:6333', scopes: ['other'] });
	assert.equal(connection.usedBy, 1);
	assert.equal(connection.canEdit, true);
	// The server does not say which secrets are held: its type's are taken as held
	assert.deepEqual(connection.secretsSet, ['apikey']);
	// Nor a key's hint, the account signed in as, or a last test
	assert.equal(connection.secretHint, undefined);
	assert.equal(connection.account, undefined);
	assert.equal(connection.lastTest, undefined);
});

test('a connection the server says cannot be used carries its problem, and nodes choosing it need attention', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	// The list answers a problem for it (R198): carried as the server words it
	const { client } = fakeClient({ list: async () => [{ ...RECORD, scopes: ['docs'], problem }] });
	const api = sdkAgentConnectionsApi(client);
	const [connection] = await api.listConnections();
	assert.equal(connection.problem, problem);
	// Active and allowing what the node needs, still the run refuses it: so does the page
	const [ctx, agents] = await Promise.all([api.context(), api.listAgents()]);
	assert.equal(nodeRowStatus(agents[0].nodes[0], ctx, connectionIndex([connection]), []).kind, 'unusable');
	assert.equal(agentProblemCount(agents[0], ctx, connectionIndex([connection]), []), 1);

	// None, an empty one, or anything but text (a malformed answer, hence the cast): no problem
	for (const value of [undefined, '', '  ', 42]) {
		const { client: other } = fakeClient({ list: async () => [{ ...RECORD, problem: value } as unknown as CredentialRecord] });
		const [plain] = await sdkAgentConnectionsApi(other).listConnections();
		assert.equal('problem' in plain, false);
	}
});

test('a connection that lists nothing allows nothing, as the run holds it', async () => {
	const { client } = fakeClient({ list: async () => [{ ...RECORD, scopes: [], fields: { url: 'https://q:6333', scopes: [] } }] });
	const [connection] = await sdkAgentConnectionsApi(client).listConnections();
	assert.deepEqual(connection.grants, []);
});

test('the agent page’s states come from the server’s agents and connections', async () => {
	const api = sdkAgentConnectionsApi(fakeClient().client);
	const [ctx, agents, connections] = await Promise.all([api.context(), api.listAgents(), api.listConnections()]);
	// The team's connection allows "other", the node needs "docs": needs access, and one node needing attention
	const status = nodeRowStatus(agents[0].nodes[0], ctx, connectionIndex(connections), []);
	assert.equal(status.kind, 'needs_access');
	assert.deepEqual(status.kind === 'needs_access' ? status.missing : null, ['docs']);
	assert.equal(agentProblemCount(agents[0], ctx, connectionIndex(connections), []), 1);
	// Allowed (what Allow sends), the same node is set
	const allowed = await api.allowAccess('k1', ['docs']);
	assert.deepEqual(allowed.grants, ['other', 'docs']);
	assert.equal(nodeRowStatus(agents[0].nodes[0], ctx, connectionIndex([allowed]), []).kind, 'set');
});

test('choices and access go to the server as the seam was given them', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	await api.setNodeChoices('dev:docBrain', 'qdrant_1', [{ level: { kind: 'team', teamId: 'dev' }, connectionId: 'k1' }, { level: { kind: 'user' }, connectionId: null }]);
	await api.allowAccess('k1', ['docs']);
	assert.deepEqual(sent.filter(([call]) => call !== 'types'), [
		['choose', { agentKey: 'dev:docBrain', nodeId: 'qdrant_1', changes: [{ level: { kind: 'team', teamId: 'dev' }, connectionId: 'k1' }, { level: { kind: 'user' }, connectionId: null }] }],
		['allow', { credentialId: 'k1', scopes: ['docs'] }],
	]);
});

test('a create names its team and sends its scopes among the fields; update, delete and test follow', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	// Any team the caller administers, not only their home team: the server judges
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: 'ds' }, name: 'x', fields: { url: 'u', scopes: ['docs'] }, secretFields: { apikey: 'k' } });
	assert.deepEqual(sent[0], ['create', { type: 'qdrant', scope: 'team', teamId: 'ds', name: 'x', fields: { url: 'u', scopes: ['docs'] }, secretFields: { apikey: 'k' } }]);
	assert.deepEqual(created.level, { kind: 'team', teamId: 'ds' });
	assert.deepEqual(created.grants, ['docs']);
	assert.deepEqual(created.secretsSet, ['apikey']);
	// A person's own names no team
	await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'y', fields: {}, secretFields: { apikey: 'k' } });
	assert.deepEqual(sent[1], ['create', { type: 'openai', scope: 'user', name: 'y', fields: {}, secretFields: { apikey: 'k' } }]);

	// An update sends only the changes named
	await api.updateConnection('k1', { fields: { url: 'u', scopes: ['docs', 'more'] } });
	assert.deepEqual(sent.find(([call]) => call === 'update'), ['update', { id: 'k1', changes: { fields: { url: 'u', scopes: ['docs', 'more'] } } }]);
	// ... and what the form loaded, when it says (R254)
	await api.updateConnection('k1', { fields: { url: 'u', scopes: ['more'] }, scopesLoaded: ['docs'] });
	assert.deepEqual(sent.filter(([call]) => call === 'update').at(-1), ['update', { id: 'k1', changes: { fields: { url: 'u', scopes: ['more'] }, scopesLoaded: ['docs'] } }]);
	await api.deleteConnection('k1');
	assert.deepEqual(sent.at(-1), ['delete', 'k1']);

	// A saved one's test is the server's; one not added yet has no test, which is never a failure
	assert.deepEqual(await api.testConnection({ connectionId: 'k1' }), { ok: false, available: false, message: 'Testing is not available for qdrant yet' });
	const unsaved = await api.testConnection({ input: { type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} } });
	assert.equal(unsaved.available, false);
});

test('a create’s or update’s warnings ride on the connection it answers, read as text only', async () => {
	const warning = 'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint. Clear the custom endpoint to use the region.';
	const { client } = fakeClient({
		create: async (params) => ({ id: 'k2', scope: params.scope, scopeId: 'u1', scopeName: 'Me', type: params.type, name: params.name, origin: '', status: 'active', warnings: [warning] }),
		update: async () => ({ ...RECORD, warnings: [warning] }),
	});
	const api = sdkAgentConnectionsApi(client);
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' } });
	assert.deepEqual(created.warnings, [warning]);
	assert.deepEqual((await api.updateConnection('k1', { name: 'y' })).warnings, [warning]);

	// None, an empty list, or anything but text (a malformed answer, hence the cast): no warnings
	for (const value of [undefined, [], [''], [7], 'one']) {
		const { client: other } = fakeClient({ update: async () => ({ ...RECORD, warnings: value } as unknown as CredentialRecord) });
		const plain = await sdkAgentConnectionsApi(other).updateConnection('k1', { name: 'y' });
		assert.equal('warnings' in plain, false, JSON.stringify(value));
	}
	// A listed connection carries none
	assert.equal('warnings' in (await api.listConnections())[0], false);
});

test('a refusal is the server’s answer, passed on as an Error with its words', async () => {
	const { client } = fakeClient({
		choose: async () => {
			throw new Error('That level is not yours to choose for');
		},
		agents: async () => {
			throw { message: 'This server has no keyring, so it holds no credentials' };
		},
	});
	const api = sdkAgentConnectionsApi(client);
	await assert.rejects(api.setNodeChoices('a', 'n', [{ level: { kind: 'org' }, connectionId: 'k1' }]), /not yours to choose for/);
	// Anything thrown that is no Error still reads as words, never as an object
	await assert.rejects(api.listAgents(), (caught: unknown) => caught instanceof Error && /no keyring/.test(caught.message));
});

test('a type that takes patterns says so; one that does not carries no flag', () => {
	const types = typesFromServer([
		{ type: 's3', label: 'Amazon S3', description: '', fields: [], scopePatterns: true },
		{ type: 'qdrant', label: 'Qdrant', description: '', fields: [] },
	] as CredentialTypeInfo[]);
	assert.equal(types[0].scopePatterns, true);
	assert.equal('scopePatterns' in types[1], false);
});


test('a test for a node sends its targets and component, and keeps each target and tier', async () => {
	const seen: unknown[] = [];
	const rows = [
		{ scope: 'sales', tier: 'write' as const, ok: true, message: 'logged in', pgvector: false },
		{ scope: 'sales', tier: 'read' as const, ok: false, message: 'refused', code: 'login_refused' },
	];
	const { client } = fakeClient({
		test: async (credentialId, scopes, node) => {
			seen.push([credentialId, scopes, node]);
			return { ok: false, available: true, message: 'failed: refused', results: rows };
		},
	});
	const api = sdkAgentConnectionsApi(client);
	const result = await api.testConnection({ connectionId: 'k1', scopes: ['write', 'sales'], node: 'store_postgres' });
	assert.deepEqual(seen, [['k1', ['write', 'sales'], 'store_postgres']]);
	assert.deepEqual(result.results, [
		{ scope: 'sales', tier: 'write', ok: true, message: 'logged in', pgvector: false },
		{ scope: 'sales', tier: 'read', ok: false, message: 'refused' },
	]);
});

test('get answers which secret fields are held, a clear is sent by name, and an SDK without get falls back to the list', async () => {
	const { client, sent } = fakeClient({
		get: async (id) => {
			sent.push(['get', id]);
			return { ...RECORD, secretFieldsHeld: ['apikey'] };
		},
	});
	const api = sdkAgentConnectionsApi(client);
	const read = await api.getConnection!('k1');
	assert.deepEqual(sent.find(([call]) => call === 'get'), ['get', 'k1']);
	assert.deepEqual(read.secretFieldsHeld, ['apikey']);
	assert.equal(read.heldUnknown, undefined);

	// Not known: carried as such, never as an empty list
	const off = sdkAgentConnectionsApi(fakeClient({ get: async () => ({ ...RECORD, heldUnknown: true, heldUnknownReason: 'not active' }) }).client);
	const unknown = await off.getConnection!('k1');
	assert.equal(unknown.heldUnknown, true);
	assert.equal(unknown.secretFieldsHeld, undefined);
	assert.equal(unknown.heldUnknownReason, 'not active');

	// A clear goes by name, beside what else changed
	await api.updateConnection('k1', { clearSecretFields: ['signing'] });
	assert.deepEqual(sent.filter(([call]) => call === 'update').at(-1), ['update', { id: 'k1', changes: { clearSecretFields: ['signing'] } }]);

	// An SDK of an earlier release has no get: the listed row, which names none held
	const older = await sdkAgentConnectionsApi(fakeClient().client).getConnection!('k1');
	assert.equal(older.id, 'k1');
	assert.equal(older.secretFieldsHeld, undefined);
	await assert.rejects(sdkAgentConnectionsApi(fakeClient().client).getConnection!('nope'), /No credential with that id is yours to use/);
});
