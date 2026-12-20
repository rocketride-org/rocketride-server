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
 * node:test suite for the Agent Connections seam over the client SDK
 * (sdkApi.ts): every seam operation served by one `client.credentials` call
 * (`rrext_credentials`) with the arguments it was given; the server's
 * answers copied as the seam names them (the overview's caller, connections
 * with `isDefault`, uses with what they resolve to, what is missing, the
 * choice and the picker's lines; a keyring owner as a level; types; a create's
 * summary; an update's, allow's and get's record; a test's rows); what the
 * server does not answer left blank; the types read once and read again after
 * a failure; and a refusal passed on as an Error with its words. The fake
 * client is typed by the seam's own `IAgentConnectionsClient`. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { IConnectionType } from './api';
import { connectionFromRecord, contextFromServer, overviewFromServer, sdkAgentConnectionsApi, typesFromServer } from './sdkApi';
import type { IAgentConnectionsClient } from './sdkApi';

// =============================================================================
// THE WIRE'S SHAPES, AS THE SEAM'S CLIENT NAMES THEM
// =============================================================================

/** The SDK's credentials namespace, as the seam calls it. */
type Credentials = IAgentConnectionsClient['credentials'];

/** What `overview` answers. */
type WireOverview = Awaited<ReturnType<Credentials['overview']>>;

/** A keyring record, as `get`, `update`, `allow` and `setDefault` answer it. */
type WireRecord = Awaited<ReturnType<Credentials['get']>>;

/** The summary `create` answers. */
type WireSummary = Awaited<ReturnType<Credentials['create']>>;

/** One credential type, as `types` answers it. */
type WireType = Awaited<ReturnType<Credentials['types']>>[number];

/** What `test` answers. */
type WireTest = Awaited<ReturnType<Credentials['test']>>;

/**
 * A wire answer with fields the SDK's types may not name yet (`isDefault`), or
 * malformed ones a test feeds on purpose: merged without an excess-property check.
 *
 * @param base - The answer.
 * @param extra - The fields added.
 * @returns The answer with them.
 */
function wire<T>(base: T, extra: Record<string, unknown>): T {
	return Object.assign({}, base, extra);
}

// =============================================================================
// FIXTURES
// =============================================================================

/** The caller, as `overview`'s `ctx` answers: a team admin of Development, home there. */
const CTX = {
	user: { id: 'u1', name: 'Rod' },
	homeTeam: { id: 'dev', name: 'Development' },
	teamsAdministered: [{ id: 'dev', name: 'Development' }],
	workspace: { id: 'acme', name: 'acme' },
	workspaceAdmin: false,
};

/** The types, as `types` answers: OpenAI with a key alone, Qdrant with its scopes field, Google with a sign-in. */
const TYPES: WireType[] = [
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
		sendingFields: ['url'],
	},
	{
		type: 'google',
		label: 'Google',
		description: 'Google, by a sign-in.',
		fields: [{ name: 'authType', path: 'authType', type: 'string', enum: { user: { title: 'User sign-in', properties: [{ name: 'userAuth', path: 'user.userAuth', type: 'oauth2' }] } } }],
	},
];

/** A keyring record: the team's Qdrant, allowing one collection, its level's default, used by one use. */
const TEAM_RECORD: WireRecord = wire(
	{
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
		createdAt: '2026-12-01T00:00:00Z',
		updatedAt: null,
		canEdit: true,
		usedBy: 1,
	} as WireRecord,
	{ isDefault: true },
);

/** The person's own OpenAI key: not their default, not counted, which the caller may change. */
const OWN_RECORD: WireRecord = wire(
	{ id: 'k2', scope: 'user', scopeId: 'u1', scopeName: 'Rod', type: 'openai', name: 'work-openai', origin: 'https://api.openai.com', status: 'active', fields: {}, scopes: [], createdAt: null, updatedAt: null, canEdit: true } as WireRecord,
	{ isDefault: false },
);

/** The workspace's Google sign-in, which says nothing of being a default. */
const ORG_RECORD: WireRecord = { id: 'k3', scope: 'org', scopeId: 'acme', scopeName: 'acme', type: 'google', name: 'acme-google', origin: '', status: 'auth_required', fields: { authType: 'user' }, scopes: ['gmail.send'], createdAt: null, updatedAt: null, canEdit: false } as WireRecord;

/** The overview: the three connections, and three uses (resolved by the team, unresolved, chosen by the person). */
const OVERVIEW: WireOverview = {
	ctx: CTX,
	connections: [TEAM_RECORD, OWN_RECORD, ORG_RECORD],
	uses: [
		{
			agentKey: 'app:acme.docs/main',
			agentName: 'Docs',
			kind: 'app',
			nodeId: 'n1',
			nodeTitle: 'Knowledge base',
			type: 'qdrant',
			scopes: ['docs'],
			using: { credentialId: 'k1', name: 'team-vectors', scope: 'team', scopeId: 'dev', scopeName: 'Development' },
			missing: ['docs'],
			choice: null,
			options: [{ credentialId: 'k1', name: 'team-vectors', scope: 'team', scopeId: 'dev', scopeName: 'Development', selectable: false, isDefault: true, canEdit: true }],
		},
		{ agentKey: 'acme.trace', agentName: 'trace', kind: 'agent', nodeId: 'n2', nodeTitle: 'Post', type: 'slack', scopes: [], using: null, missing: [], choice: null, options: [] },
		{
			agentKey: 'acme.writer',
			agentName: 'Writer',
			kind: 'agent',
			nodeId: 'n3',
			nodeTitle: 'Draft',
			type: 'openai',
			scopes: [],
			using: { credentialId: 'k2', name: 'work-openai', scope: 'user', scopeId: 'u1', scopeName: 'Rod' },
			missing: [],
			choice: 'k2',
			options: [
				{ credentialId: 'k9', name: 'acme-openai', scope: 'org', scopeId: 'acme', scopeName: 'acme', selectable: false, isDefault: true, note: 'your connection is used', canEdit: false },
				{ credentialId: 'k2', name: 'work-openai', scope: 'user', scopeId: 'u1', scopeName: 'Rod', selectable: true, isDefault: false, note: '', canEdit: true },
			],
		},
	],
} as WireOverview;

/** One call the fake client was sent: its method and arguments. */
type Sent = [string, ...unknown[]];

/**
 * A fake client over the fixtures, recording every call it was sent.
 *
 * @param overrides - Calls to answer differently.
 * @returns The client and its record of calls.
 */
function fakeClient(overrides: Partial<Credentials> = {}) {
	const sent: Sent[] = [];
	const credentials: Credentials = {
		overview: async () => (sent.push(['overview']), OVERVIEW),
		types: async () => (sent.push(['types']), TYPES),
		use: async (agentKey, nodeId, credentialId) => (sent.push(['use', agentKey, nodeId, credentialId]), { agentKey, nodeId, choice: credentialId } as Awaited<ReturnType<Credentials['use']>>),
		setDefault: async (credentialId) => (sent.push(['setDefault', credentialId]), wire(OWN_RECORD, { isDefault: true })),
		allow: async (credentialId, scopes) => (sent.push(['allow', credentialId, scopes]), { ...TEAM_RECORD, scopes: [...TEAM_RECORD.scopes, ...scopes], fields: { ...TEAM_RECORD.fields, scopes: [...TEAM_RECORD.scopes, ...scopes] } }),
		get: async (credentialId) => (sent.push(['get', credentialId]), { ...TEAM_RECORD, secretFieldsHeld: ['apikey'] }),
		create: async (params) => (sent.push(['create', params]), wire({ id: 'k5', scope: params.scope, scopeId: params.teamId ?? 'u1', scopeName: params.teamId ? 'Data Science' : 'Rod', type: params.type, name: params.name, origin: 'https://q2:6333', status: 'active' } as WireSummary, { isDefault: true })),
		update: async (credentialId, changes) => (sent.push(['update', credentialId, changes]), { ...TEAM_RECORD, ...(changes.name ? { name: changes.name } : {}) }),
		delete: async (credentialId) => {
			sent.push(['delete', credentialId]);
		},
		test: async (credentialId, scopes, node) => (sent.push(['test', credentialId, scopes, node]), { ok: false, available: false, message: 'Testing is not available for qdrant yet' } as WireTest),
		...overrides,
	};
	return { client: { credentials } as IAgentConnectionsClient, sent };
}

/** The types as the seam names them. */
const SEAM_TYPES: IConnectionType[] = typesFromServer(TYPES);

// =============================================================================
// THE OVERVIEW
// =============================================================================

test('the overview’s caller is copied as the seam names it', async () => {
	const { ctx } = await sdkAgentConnectionsApi(fakeClient().client).overview();
	assert.deepEqual(ctx, CTX);
	assert.notEqual(ctx.homeTeam, CTX.homeTeam);
	// No home team, and a workspace admin flag that is anything but true: none, and not an admin
	const homeless = contextFromServer({ ...CTX, homeTeam: null, workspaceAdmin: undefined } as unknown as typeof CTX);
	assert.equal(homeless.homeTeam, null);
	assert.equal(homeless.workspaceAdmin, false);
	assert.equal(contextFromServer({ ...CTX, workspaceAdmin: true }).workspaceAdmin, true);
});

test('the overview’s connections: each owner as a level, whether it is its level’s default, what it allows and its count', async () => {
	const { connections } = await sdkAgentConnectionsApi(fakeClient().client).overview();
	assert.deepEqual(
		connections.map((connection) => [connection.id, connection.level, connection.ownerName, connection.isDefault, connection.grants, connection.usedBy, connection.status, connection.canEdit]),
		[
			['k1', { kind: 'team', teamId: 'dev' }, 'Development', true, ['other'], 1, 'active', true],
			['k2', { kind: 'user' }, 'Rod', false, [], undefined, 'active', true],
			['k3', { kind: 'org' }, 'acme', undefined, ['gmail.send'], undefined, 'auth_required', false],
		],
	);
	// What the server does not say is absent, never a guess
	assert.equal('isDefault' in connections[2], false);
	assert.equal('usedBy' in connections[1], false);
	// The server does not say which secrets are held: the type's declared ones (a sign-in's grant among them)
	assert.deepEqual(
		connections.map((connection) => connection.secretsSet),
		[['apikey'], ['apikey'], ['user.userAuth']],
	);
	// Nor a key's hint, the account signed in as, or a last test
	assert.deepEqual([connections[0].secretHint, connections[0].account, connections[0].lastTest], [undefined, undefined, undefined]);
	// Fields and origin as answered, copied
	assert.deepEqual(connections[0].fields, { url: 'https://q:6333', scopes: ['other'] });
	assert.notEqual(connections[0].fields, TEAM_RECORD.fields);
	assert.equal(connections[0].origin, 'https://q:6333');
});

test('the overview’s uses: what each resolves to, what is missing, the choice and the picker’s lines, owners as levels', async () => {
	const { uses } = await sdkAgentConnectionsApi(fakeClient().client).overview();
	assert.deepEqual(uses, [
		{
			agentKey: 'app:acme.docs/main',
			agentName: 'Docs',
			kind: 'app',
			nodeId: 'n1',
			nodeTitle: 'Knowledge base',
			type: 'qdrant',
			scopes: ['docs'],
			using: { connectionId: 'k1', name: 'team-vectors', level: { kind: 'team', teamId: 'dev' }, ownerName: 'Development' },
			missing: ['docs'],
			choice: null,
			options: [{ connectionId: 'k1', name: 'team-vectors', level: { kind: 'team', teamId: 'dev' }, ownerName: 'Development', selectable: false, isDefault: true, canEdit: true }],
		},
		{ agentKey: 'acme.trace', agentName: 'trace', kind: 'agent', nodeId: 'n2', nodeTitle: 'Post', type: 'slack', scopes: [], using: null, missing: [], choice: null, options: [] },
		{
			agentKey: 'acme.writer',
			agentName: 'Writer',
			kind: 'agent',
			nodeId: 'n3',
			nodeTitle: 'Draft',
			type: 'openai',
			scopes: [],
			using: { connectionId: 'k2', name: 'work-openai', level: { kind: 'user' }, ownerName: 'Rod' },
			missing: [],
			choice: 'k2',
			// A note only when it says something: the empty one is dropped
			options: [
				{ connectionId: 'k9', name: 'acme-openai', level: { kind: 'org' }, ownerName: 'acme', selectable: false, isDefault: true, note: 'your connection is used', canEdit: false },
				{ connectionId: 'k2', name: 'work-openai', level: { kind: 'user' }, ownerName: 'Rod', selectable: true, isDefault: false, canEdit: true },
			],
		},
	]);
});

test('a use’s missing parts read as none, its kind as an agent unless it is an app, and a line’s flags as true only when true', () => {
	const sparse = wire(OVERVIEW, {
		connections: [],
		uses: [
			{ agentKey: 'x', agentName: 'X', kind: 'pipeline', nodeId: 'n', nodeTitle: 'N', type: 'openai', using: null, options: [{ credentialId: 'k2', name: 'work-openai', scope: 'user', scopeId: 'u1', scopeName: 'Rod', selectable: 'yes', isDefault: 1 }] },
		],
	});
	const [use] = overviewFromServer(sparse, SEAM_TYPES).uses;
	assert.equal(use.kind, 'agent');
	assert.deepEqual([use.scopes, use.missing, use.choice], [[], [], null]);
	assert.deepEqual(use.options, [{ connectionId: 'k2', name: 'work-openai', level: { kind: 'user' }, ownerName: 'Rod', selectable: false, isDefault: false, canEdit: false }]);
});

// =============================================================================
// TYPES
// =============================================================================

test('the types are the server’s, with their resolved fields, sending fields and pattern flag', () => {
	const types = typesFromServer([...TYPES, { type: 's3', label: '', description: '', fields: [], scopePatterns: true }, { type: 'gcs', label: 'GCS', description: '', fields: [], scopePatterns: false }]);
	assert.deepEqual(
		types.map((type) => [type.type, type.label, type.fields?.map((field) => field.path)]),
		[
			['openai', 'OpenAI', ['apikey']],
			['qdrant', 'Qdrant', ['url', 'apikey', 'scopes']],
			['google', 'Google', ['authType']],
			// A type the server labels with nothing is named by itself
			['s3', 's3', []],
			['gcs', 'GCS', []],
		],
	);
	// Sending fields when answered (copied), none otherwise; the pattern flag only when true
	assert.deepEqual(types[1].sendingFields, ['url']);
	assert.notEqual(types[1].sendingFields, TYPES[1].sendingFields);
	assert.equal('sendingFields' in types[0], false);
	assert.equal(types[3].scopePatterns, true);
	assert.equal('scopePatterns' in types[4], false);
	assert.equal('scopePatterns' in types[0], false);
});

test('the types are read once per seam, and read again after a read that failed', async () => {
	let fail = true;
	const { client, sent } = fakeClient({
		types: async () => {
			sent.push(['types']);
			if (fail) throw new Error('The engine is starting');
			return TYPES;
		},
	});
	const api = sdkAgentConnectionsApi(client);
	await assert.rejects(api.connectionTypes(), /The engine is starting/);
	fail = false;
	assert.equal((await api.connectionTypes()).length, 3);
	// Cached from here on: another read, an overview, a get, an update and an allow ask no more
	await api.connectionTypes();
	await api.overview();
	await api.getConnection!('k1');
	await api.updateConnection('k1', { name: 'renamed' });
	await api.allowAccess('k1', ['docs']);
	assert.equal(sent.filter(([call]) => call === 'types').length, 2);
});

// =============================================================================
// RECORDS
// =============================================================================

test('a keyring record is a connection: its own team’s, its default flag, what it allows; nothing the seam does not name', () => {
	const connection = connectionFromRecord(wire(TEAM_RECORD, { sendingTo: { url: 'https://q:6333' }, createdAt: '2026-12-01T00:00:00Z' }), SEAM_TYPES);
	assert.deepEqual(connection, {
		id: 'k1',
		type: 'qdrant',
		name: 'team-vectors',
		level: { kind: 'team', teamId: 'dev' },
		ownerName: 'Development',
		origin: 'https://q:6333',
		fields: { url: 'https://q:6333', scopes: ['other'] },
		secretsSet: ['apikey'],
		grants: ['other'],
		status: 'active',
		usedBy: 1,
		canEdit: true,
		isDefault: true,
	});
	// A type the server serves none of declares no secrets
	assert.deepEqual(connectionFromRecord({ ...TEAM_RECORD, type: 'slack' }, SEAM_TYPES).secretsSet, []);
	// A connection that lists nothing allows nothing; one whose scopes are absent too
	assert.deepEqual(connectionFromRecord({ ...TEAM_RECORD, scopes: [] }, SEAM_TYPES).grants, []);
	assert.deepEqual(connectionFromRecord(wire(TEAM_RECORD, { scopes: undefined }), SEAM_TYPES).grants, []);
});

test('a record’s problem and warnings are carried as text only', () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	assert.equal(connectionFromRecord({ ...TEAM_RECORD, problem }, SEAM_TYPES).problem, problem);
	// None, an empty one, or anything but text: no problem
	for (const value of [undefined, '', '  ', 42]) assert.equal('problem' in connectionFromRecord(wire(TEAM_RECORD, { problem: value }), SEAM_TYPES), false, JSON.stringify(value));
	// Warnings: the text ones; none, an empty list, or anything but text, none
	const warning = 'The custom endpoint is used and the region "eu" is not.';
	assert.deepEqual(connectionFromRecord(wire(TEAM_RECORD, { warnings: [warning, '', 7] }), SEAM_TYPES).warnings, [warning]);
	for (const value of [undefined, [], [''], [7], 'one']) assert.equal('warnings' in connectionFromRecord(wire(TEAM_RECORD, { warnings: value }), SEAM_TYPES), false, JSON.stringify(value));
});

test('get answers which secret fields are held, or that it is not known and why', async () => {
	const { client, sent } = fakeClient();
	const read = await sdkAgentConnectionsApi(client).getConnection!('k1');
	assert.deepEqual(sent.find(([call]) => call === 'get'), ['get', 'k1']);
	assert.deepEqual(read.secretFieldsHeld, ['apikey']);
	assert.equal(read.heldUnknown, undefined);

	// Not known: carried as such, never as an empty list; its reason when given
	const off = sdkAgentConnectionsApi(fakeClient({ get: async () => ({ ...TEAM_RECORD, heldUnknown: true, heldUnknownReason: 'not active' }) }).client);
	const unknown = await off.getConnection!('k1');
	assert.deepEqual([unknown.heldUnknown, unknown.secretFieldsHeld, unknown.heldUnknownReason], [true, undefined, 'not active']);
	const bare = await sdkAgentConnectionsApi(fakeClient({ get: async () => ({ ...TEAM_RECORD, heldUnknown: true }) }).client).getConnection!('k1');
	assert.deepEqual([bare.heldUnknown, 'heldUnknownReason' in bare], [true, false]);
	// A listing says neither
	const [listed] = (await sdkAgentConnectionsApi(fakeClient().client).overview()).connections;
	assert.deepEqual(['secretFieldsHeld' in listed, 'heldUnknown' in listed], [false, false]);
});

// =============================================================================
// OPERATIONS
// =============================================================================

test('setUse and setDefault call the server’s use and setDefault with what the seam was given', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	assert.equal(await api.setUse('acme.writer', 'n3', 'k2'), undefined);
	await api.setUse('acme.writer', 'n3', null);
	assert.equal(await api.setDefault('k2'), undefined);
	assert.deepEqual(sent, [
		['use', 'acme.writer', 'n3', 'k2'],
		['use', 'acme.writer', 'n3', null],
		['setDefault', 'k2'],
	]);
});

test('a create names its level (a team by its id) and its summary is the connection: its default flag, its secrets, what it allows', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	// A team's: any team, the server judges
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: 'ds' }, name: 'x', fields: { url: 'u', scopes: ['docs'] }, secretFields: { apikey: 'k' } });
	assert.deepEqual(sent[0], ['create', { type: 'qdrant', scope: 'team', teamId: 'ds', name: 'x', fields: { url: 'u', scopes: ['docs'] }, secretFields: { apikey: 'k' } }]);
	assert.deepEqual(created, {
		id: 'k5',
		type: 'qdrant',
		name: 'x',
		level: { kind: 'team', teamId: 'ds' },
		ownerName: 'Data Science',
		origin: 'https://q2:6333',
		fields: { url: 'u', scopes: ['docs'] },
		secretsSet: ['apikey'],
		grants: ['docs'],
		status: 'active',
		canEdit: true,
		isDefault: true,
	});
	// A person's own and the workspace's name no team
	await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'y', fields: {}, secretFields: { apikey: 'k' } });
	await api.createConnection({ type: 'openai', level: { kind: 'org' }, name: 'z', fields: {}, secretFields: { apikey: 'k' } });
	assert.deepEqual(sent.slice(1), [
		['create', { type: 'openai', scope: 'user', name: 'y', fields: {}, secretFields: { apikey: 'k' } }],
		['create', { type: 'openai', scope: 'org', name: 'z', fields: {}, secretFields: { apikey: 'k' } }],
	]);

	// Not the default, or a summary that does not say: so carried, or absent
	const second = sdkAgentConnectionsApi(fakeClient({ create: async (params) => wire({ id: 'k6', scope: params.scope, scopeId: 'u1', scopeName: 'Rod', type: params.type, name: params.name, origin: '', status: 'active' } as WireSummary, { isDefault: false }) }).client);
	assert.equal((await second.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'w', fields: {}, secretFields: { apikey: 'k' } })).isDefault, false);
	const unsaid = sdkAgentConnectionsApi(fakeClient({ create: async (params) => ({ id: 'k7', scope: params.scope, scopeId: 'u1', scopeName: 'Rod', type: params.type, name: params.name, origin: '', status: 'active' }) as WireSummary }).client);
	const plain = await unsaid.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'v', fields: {}, secretFields: { apikey: 'k' } });
	assert.equal('isDefault' in plain, false);
	// Nothing listed as scopes allows nothing
	assert.deepEqual(plain.grants, []);
});

test('a create’s or update’s warnings ride on the connection it answers', async () => {
	const warning = 'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint.';
	const { client } = fakeClient({
		create: async (params) => ({ id: 'k2', scope: params.scope, scopeId: 'u1', scopeName: 'Rod', type: params.type, name: params.name, origin: '', status: 'active', warnings: [warning] }) as WireSummary,
		update: async () => wire(TEAM_RECORD, { warnings: [warning] }),
	});
	const api = sdkAgentConnectionsApi(client);
	assert.deepEqual((await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' } })).warnings, [warning]);
	assert.deepEqual((await api.updateConnection('k1', { name: 'y' })).warnings, [warning]);
	// A listed connection carries none
	assert.equal('warnings' in (await sdkAgentConnectionsApi(fakeClient().client).overview()).connections[0], false);
});

test('an update sends only the changes named, each as given, and answers the record as it now is', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	const renamed = await api.updateConnection('k1', { name: 'renamed' });
	assert.equal(renamed.name, 'renamed');
	assert.deepEqual(renamed.level, { kind: 'team', teamId: 'dev' });
	assert.equal(renamed.isDefault, true);
	await api.updateConnection('k1', { fields: { url: 'u', scopes: ['docs', 'more'] }, scopesLoaded: ['docs'] });
	await api.updateConnection('k1', { secretFields: { apikey: 'k' }, destination: { url: 'u' } });
	await api.updateConnection('k1', { clearSecretFields: ['signing'] });
	assert.deepEqual(
		sent.filter(([call]) => call === 'update'),
		[
			['update', 'k1', { name: 'renamed' }],
			['update', 'k1', { fields: { url: 'u', scopes: ['docs', 'more'] }, scopesLoaded: ['docs'] }],
			['update', 'k1', { secretFields: { apikey: 'k' }, destination: { url: 'u' } }],
			['update', 'k1', { clearSecretFields: ['signing'] }],
		],
	);
});

test('delete and allow call the server with the connection, and allow answers what it now allows', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	assert.equal(await api.deleteConnection('k1'), undefined);
	const allowed = await api.allowAccess('k1', ['docs']);
	assert.deepEqual(allowed.grants, ['other', 'docs']);
	assert.deepEqual(allowed.fields.scopes, ['other', 'docs']);
	assert.deepEqual(
		sent.filter(([call]) => call !== 'types'),
		[
			['delete', 'k1'],
			['allow', 'k1', ['docs']],
		],
	);
});

test('a saved connection’s test is the server’s, for a node’s targets and component, each target and tier kept', async () => {
	const rows = [
		{ scope: 'sales', tier: 'write' as const, ok: true, message: 'logged in', pgvector: false },
		{ scope: 'sales', tier: 'read' as const, ok: false, message: 'refused', code: 'login_refused', status: 401, refusal: 'login' },
		{ ok: true, message: 'HTTP 200' },
	];
	const { client, sent } = fakeClient({ test: async (credentialId, scopes, node) => (sent.push(['test', credentialId, scopes, node]), { ok: false, available: true, message: 'failed: refused', results: rows } as WireTest) });
	const api = sdkAgentConnectionsApi(client);
	const result = await api.testConnection({ connectionId: 'k1', scopes: ['write', 'sales'], node: 'store_postgres' });
	assert.deepEqual(sent, [['test', 'k1', ['write', 'sales'], 'store_postgres']]);
	// Only the fields a person reads: no code, status or refusal
	assert.deepEqual(result, {
		ok: false,
		available: true,
		message: 'failed: refused',
		results: [
			{ scope: 'sales', tier: 'write', ok: true, message: 'logged in', pgvector: false },
			{ scope: 'sales', tier: 'read', ok: false, message: 'refused' },
			{ ok: true, message: 'HTTP 200' },
		],
	});
	// A connection's own test: no targets or component; an answer with nothing beside its verdict carries nothing else
	const { client: bare, sent: bareSent } = fakeClient({ test: async (credentialId, scopes, node) => (bareSent.push(['test', credentialId, scopes, node]), { ok: true, results: [] } as WireTest) });
	assert.deepEqual(await sdkAgentConnectionsApi(bare).testConnection({ connectionId: 'k1' }), { ok: true });
	assert.deepEqual(bareSent, [['test', 'k1', undefined, undefined]]);
});

test('a connection not added yet has no test, which is never a failure, and asks the server nothing', async () => {
	const { client, sent } = fakeClient();
	const unsaved = await sdkAgentConnectionsApi(client).testConnection({ input: { type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} } });
	assert.deepEqual(unsaved, { ok: false, available: false, message: 'A connection can be tested once it is added.' });
	assert.deepEqual(sent, []);
});

// =============================================================================
// REFUSALS
// =============================================================================

test('a refusal is the server’s answer, passed on as an Error with its words, whatever was thrown', async () => {
	// An Error passes as it is, its code readable to a caller that classifies on it
	const refusal = Object.assign(new Error('dev-vectors cannot be chosen for this node'), { code: 'TASK_INVALID_ARGUMENT' });
	const { client } = fakeClient({
		use: async () => {
			throw refusal;
		},
		overview: async () => {
			throw { message: 'This server has no keyring, so it holds no credentials' };
		},
		setDefault: async () => {
			throw 'Only a team admin changes the team connections';
		},
		create: async () => {
			throw {};
		},
		get: async () => {
			throw new Error('No credential with that id is yours to use');
		},
	});
	const api = sdkAgentConnectionsApi(client);
	await assert.rejects(api.setUse('a', 'n', 'k1'), (caught: unknown) => caught === refusal && (caught as { code?: string }).code === 'TASK_INVALID_ARGUMENT');
	// Anything thrown that is no Error still reads as words, never as an object
	await assert.rejects(api.overview(), (caught: unknown) => caught instanceof Error && caught.message === 'This server has no keyring, so it holds no credentials');
	await assert.rejects(api.setDefault('k1'), (caught: unknown) => caught instanceof Error && caught.message === 'Only a team admin changes the team connections');
	// Nothing to read: the seam says so
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} }), (caught: unknown) => caught instanceof Error && caught.message === 'The keyring did not say why');
	await assert.rejects(api.getConnection!('nope'), /No credential with that id is yours to use/);
});
