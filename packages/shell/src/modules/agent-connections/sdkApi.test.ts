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
 * answers copied field by field as the seam names them (the caller; a keyring
 * record as a connection, its owner as a level, `scopes`, `canEdit`, `used`,
 * `problem`, `secretFieldsHeld`; the types with their standard names; a
 * create's summary; an update's and get's record; a test's rows); a create
 * and an update sending what a connection allows as a `scopes` map on its own; the
 * types read once and read again after a failure; and a refusal passed on as
 * an Error with its words. The fake client is typed by the seam's own
 * `IAgentConnectionsClient`. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { connectionFromRecord, contextFromServer, sdkAgentConnectionsApi, typesFromServer } from './sdkApi';
import type { IAgentConnectionsClient } from './sdkApi';

// =============================================================================
// THE WIRE'S SHAPES, AS THE SEAM'S CLIENT NAMES THEM
// =============================================================================

/** The SDK's credentials namespace, as the seam calls it. */
type Credentials = IAgentConnectionsClient['credentials'];

/** What `context` answers. */
type WireContext = Awaited<ReturnType<Credentials['context']>>;

/** A keyring record, as `list`, `get` and `update` answer it. */
type WireRecord = Awaited<ReturnType<Credentials['get']>>;

/** The summary `create` answers. */
type WireSummary = Awaited<ReturnType<Credentials['create']>>;

/** One credential type, as `types` answers it. */
type WireType = Awaited<ReturnType<Credentials['types']>>[number];

/** What `test` answers. */
type WireTest = Awaited<ReturnType<Credentials['test']>>;

/**
 * A wire answer with malformed fields a test feeds on purpose: merged without
 * an excess-property or type check.
 *
 * @param base - The answer.
 * @param extra - The fields added or replaced.
 * @returns The answer with them.
 */
function wire<T>(base: T, extra: Record<string, unknown>): T {
	return Object.assign({}, base, extra);
}

// =============================================================================
// FIXTURES
// =============================================================================

/** The caller, as `context` answers: a team admin of Development, home there. */
const CTX: WireContext = {
	user: { id: 'u1', name: 'Rod' },
	homeTeam: { id: 'dev', name: 'Development' },
	teamsAdministered: [{ id: 'dev', name: 'Development' }],
	workspace: { id: 'acme', name: 'acme' },
	workspaceAdmin: false,
};

/** The types, as `types` answers: OpenAI with a key alone, Qdrant with its server and key, Google with a sign-in. */
const TYPES: WireType[] = [
	{ type: 'openai', label: 'OpenAI', standardName: 'OpenAI', description: 'The OpenAI API, with an API key.', fields: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] },
	{
		type: 'qdrant',
		label: 'Qdrant',
		standardName: 'Qdrant',
		description: 'A Qdrant cluster.',
		fields: [
			{ name: 'url', path: 'url', type: 'string' },
			{ name: 'apikey', path: 'apikey', type: 'string', secret: true },
		],
		sendingFields: ['url'],
	},
	{
		type: 'google',
		label: 'Google',
		standardName: 'Google',
		description: 'Google, by a sign-in.',
		fields: [{ name: 'authType', path: 'authType', type: 'string', enum: { user: { title: 'User sign-in', properties: [{ name: 'userAuth', path: 'user.userAuth', type: 'oauth2' }] } } }],
	},
];

/** A keyring record: the team's Qdrant, allowing one collection and every model, the one the person's lookup finds. */
const TEAM_RECORD = {
	id: 'k1',
	scope: 'team',
	scopeId: 'dev',
	scopeName: 'Development',
	type: 'qdrant',
	name: 'team-vectors',
	origin: 'https://q:6333',
	status: 'active',
	fields: { url: 'https://q:6333' },
	scopes: { collection: ['other'], model: '*' },
	createdAt: '2026-12-01T00:00:00Z',
	updatedAt: null,
	canEdit: true,
	used: true,
	revision: 'r1',
} as WireRecord;

/** The person's own OpenAI key, which overrides nothing and is not found (another of the same name wins). */
const OWN_RECORD = { id: 'k2', scope: 'user', scopeId: 'u1', scopeName: 'Rod', type: 'openai', name: 'work-openai', origin: 'https://api.openai.com', status: 'active', fields: {}, scopes: {}, createdAt: null, updatedAt: null, canEdit: true, used: false, revision: 'r2' } as WireRecord;

/** The workspace's Google sign-in, signed out, which the caller may not change. */
const ORG_RECORD = { id: 'k3', scope: 'org', scopeId: 'acme', scopeName: 'acme', type: 'google', name: 'acme-google', origin: '', status: 'auth_required', fields: { authType: 'user' }, scopes: { size: { min: 1, max: 5 } }, createdAt: null, updatedAt: null, canEdit: false, used: true, revision: 'r3' } as WireRecord;

/** One call the fake client was sent: its method and arguments. */
type Sent = [string, ...unknown[]];

/**
 * A fake client over the fixtures, recording every call it was sent with
 * every argument it was given.
 *
 * @param overrides - Calls to answer differently.
 * @returns The client and its record of calls.
 */
function fakeClient(overrides: Partial<Credentials> = {}) {
	const sent: Sent[] = [];
	const credentials: Credentials = {
		context: async (...args: unknown[]) => (sent.push(['context', ...args]), CTX),
		types: async (...args: unknown[]) => (sent.push(['types', ...args]), TYPES),
		list: async (...args: unknown[]) => (sent.push(['list', ...args]), [TEAM_RECORD, OWN_RECORD, ORG_RECORD]),
		get: async (...args: unknown[]) => (sent.push(['get', ...args]), { ...TEAM_RECORD, secretFieldsHeld: ['apikey'] }),
		create: async (...args: unknown[]) => {
			sent.push(['create', ...args]);
			const params = args[0] as Parameters<Credentials['create']>[0];
			return { id: 'k5', scope: params.scope, scopeId: params.teamId ?? 'u1', scopeName: params.teamId ? 'Data Science' : 'Rod', type: params.type, name: params.name, origin: 'https://q2:6333', status: 'active', canEdit: true, used: true, scopes: params.scopes ?? {}, revision: 'r5' } as WireSummary;
		},
		update: async (...args: unknown[]) => {
			sent.push(['update', ...args]);
			const changes = args[1] as Parameters<Credentials['update']>[1];
			return { ...TEAM_RECORD, ...(changes.name ? { name: changes.name } : {}), ...(changes.scopes ? { scopes: changes.scopes } : {}) };
		},
		delete: async (...args: unknown[]) => {
			sent.push(['delete', ...args]);
		},
		test: async (...args: unknown[]) => (sent.push(['test', ...args]), { ok: false, available: false, message: 'Testing is not available for qdrant yet' } as WireTest),
		...overrides,
	};
	return { client: { credentials } as IAgentConnectionsClient, sent };
}

// =============================================================================
// THE CALLER
// =============================================================================

test('the caller is copied as the seam names it', async () => {
	const { client, sent } = fakeClient();
	const ctx = await sdkAgentConnectionsApi(client).context();
	assert.deepEqual(sent, [['context']]);
	assert.deepEqual(ctx, CTX);
	assert.notEqual(ctx.homeTeam, CTX.homeTeam);
	assert.notEqual(ctx.teamsAdministered, CTX.teamsAdministered);
	// Copied field by field: nothing the seam does not name
	const extra = contextFromServer(wire(CTX, { orgRole: 'admin', user: { id: 'u1', name: 'Rod', email: 'rod@acme.io' } }));
	assert.deepEqual(extra, CTX);
	// No home team, and a workspace admin flag that is anything but true: none, and not an admin
	const homeless = contextFromServer(wire(CTX, { homeTeam: null, workspaceAdmin: undefined }));
	assert.equal(homeless.homeTeam, null);
	assert.equal(homeless.workspaceAdmin, false);
	assert.equal(contextFromServer({ ...CTX, workspaceAdmin: true }).workspaceAdmin, true);
});

test('the caller on the open-source server is marked so, from the account the client signed in with', async () => {
	const { client } = fakeClient();
	const on = (capabilities: string[]) => ({ ...client, getAccountInfo: () => ({ capabilities }) }) as IAgentConnectionsClient;
	assert.equal((await sdkAgentConnectionsApi(on(['oss'])).context()).openSource, true);
	assert.equal((await sdkAgentConnectionsApi(on(['saas'])).context()).openSource, undefined);
	assert.equal((await sdkAgentConnectionsApi(client).context()).openSource, undefined);
});

// =============================================================================
// THE CONNECTIONS
// =============================================================================

test('the list maps each record: its owner as a level and name, what it allows, whether the person may change it and whether it is the one found', async () => {
	const { client, sent } = fakeClient();
	const connections = await sdkAgentConnectionsApi(client).listConnections();
	assert.deepEqual(sent, [['list']]);
	assert.deepEqual(
		connections.map((connection) => [connection.id, connection.level, connection.ownerName, connection.status, connection.scopes, connection.canEdit, connection.used]),
		[
			['k1', { kind: 'team', teamId: 'dev' }, 'Development', 'active', { collection: ['other'], model: '*' }, true, true],
			['k2', { kind: 'user' }, 'Rod', 'active', {}, true, false],
			['k3', { kind: 'org' }, 'acme', 'auth_required', { size: { min: 1, max: 5 } }, false, true],
		],
	);
	// Copied: changing the answer changes nothing the server sent
	assert.notEqual(connections[0].fields, TEAM_RECORD.fields);
	assert.notEqual(connections[0].scopes, TEAM_RECORD.scopes);
	// A listing says nothing of which secret fields are held
	assert.deepEqual(['secretFieldsHeld' in connections[0], 'heldUnknown' in connections[0]], [false, false]);
});

test('a keyring record is a connection, copied field by field: nothing the seam does not name', () => {
	const connection = connectionFromRecord(wire(TEAM_RECORD, { sendingTo: { url: 'https://q:6333' }, unnamed: true }));
	assert.deepEqual(connection, {
		id: 'k1',
		type: 'qdrant',
		name: 'team-vectors',
		level: { kind: 'team', teamId: 'dev' },
		ownerName: 'Development',
		status: 'active',
		fields: { url: 'https://q:6333' },
		scopes: { collection: ['other'], model: '*' },
		canEdit: true,
		used: true,
		revision: 'r1',
	});
	// Scopes absent: an empty map; canEdit and used true only when true
	assert.deepEqual(connectionFromRecord(wire(TEAM_RECORD, { scopes: undefined })).scopes, {});
	const loose = connectionFromRecord(wire(TEAM_RECORD, { canEdit: 'yes', used: 1 }));
	assert.deepEqual([loose.canEdit, loose.used], [false, false]);
	assert.deepEqual([connectionFromRecord(OWN_RECORD).used, connectionFromRecord(ORG_RECORD).canEdit], [false, false]);
});

test('a listed record’s map of what it allows is copied: a change to the answer does not reach the connection', async () => {
	const answer = structuredClone(TEAM_RECORD);
	const [connection] = await sdkAgentConnectionsApi(fakeClient({ list: async () => [answer] }).client).listConnections();
	assert.deepEqual(connection.scopes, { collection: ['other'], model: '*' });
	// A setting replaced, added, and a list grown in the answer after the fact
	answer.scopes.model = ['gpt-4o'];
	answer.scopes.size = { min: 1, max: 2 };
	(answer.scopes.collection as string[]).push('more');
	assert.deepEqual(connection.scopes, { collection: ['other'], model: '*' });
});

test('a record’s problem and warnings are carried as text only', () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	assert.equal(connectionFromRecord({ ...TEAM_RECORD, problem }).problem, problem);
	// None, an empty one, or anything but text: no problem
	for (const value of [undefined, '', '  ', 42]) assert.equal('problem' in connectionFromRecord(wire(TEAM_RECORD, { problem: value })), false, JSON.stringify(value));
	// Warnings: the text ones; none, an empty list, or anything but text, none
	const warning = 'The custom endpoint is used and the region "eu" is not.';
	assert.deepEqual(connectionFromRecord(wire(TEAM_RECORD, { warnings: [warning, '', 7] })).warnings, [warning]);
	for (const value of [undefined, [], [''], [7], 'one']) assert.equal('warnings' in connectionFromRecord(wire(TEAM_RECORD, { warnings: value })), false, JSON.stringify(value));
});

test('get answers which secret fields are held, or that it is not known and why', async () => {
	const { client, sent } = fakeClient();
	const read = await sdkAgentConnectionsApi(client).getConnection('k1');
	assert.deepEqual(sent, [['get', 'k1']]);
	assert.deepEqual(read.secretFieldsHeld, ['apikey']);
	assert.equal(read.heldUnknown, undefined);
	assert.equal(read.used, true);

	// Not known: carried as such, never as an empty list; its reason when given
	const off = sdkAgentConnectionsApi(fakeClient({ get: async () => ({ ...TEAM_RECORD, heldUnknown: true, heldUnknownReason: 'not active' }) }).client);
	const unknown = await off.getConnection('k1');
	assert.deepEqual([unknown.heldUnknown, unknown.secretFieldsHeld, unknown.heldUnknownReason], [true, undefined, 'not active']);
	const bare = await sdkAgentConnectionsApi(fakeClient({ get: async () => ({ ...TEAM_RECORD, heldUnknown: true }) }).client).getConnection('k1');
	assert.deepEqual([bare.heldUnknown, 'heldUnknownReason' in bare], [true, false]);
});

// =============================================================================
// TYPES
// =============================================================================

test('the types are the server’s, with their standard names, resolved fields and sending fields', () => {
	const types = typesFromServer([
		...TYPES,
		{ type: 's3', label: '', standardName: null, description: '', fields: [] },
		{ type: 'gcs', label: 'GCS', standardName: '', description: '', fields: [] },
		wire<WireType>({ type: 'old', label: 'Old', standardName: null, description: '', fields: [] }, { standardName: undefined }),
	]);
	assert.deepEqual(
		types.map((type) => [type.type, type.label, type.standardName, type.fields?.map((field) => field.path)]),
		[
			['openai', 'OpenAI', 'OpenAI', ['apikey']],
			['qdrant', 'Qdrant', 'Qdrant', ['url', 'apikey']],
			['google', 'Google', 'Google', ['authType']],
			// A type the server labels with nothing is named by itself; a standard name null, empty or missing is null
			['s3', 's3', null, []],
			['gcs', 'GCS', null, []],
			['old', 'Old', null, []],
		],
	);
	// Sending fields when answered (copied), none otherwise
	assert.deepEqual(types[1].sendingFields, ['url']);
	assert.notEqual(types[1].sendingFields, TYPES[1].sendingFields);
	assert.equal('sendingFields' in types[0], false);
	// Nothing the seam does not name: no description
	assert.equal('description' in types[0], false);
});

test('the types carry what a connection of each may narrow, copied to the last choice; a type that narrows nothing has none', () => {
	const scopes: NonNullable<WireType['scopes']> = [
		// A choice carries its service's kind, which names its group on the connection screen
		{ field: 'model', kind: 'choice', title: 'Model', choices: [{ value: 'gpt-5', title: 'GPT-5', service: 'llm_openai', serviceTitle: 'OpenAI', serviceKind: 'llm', deprecated: true }] },
		{ field: 'size', kind: 'number', title: 'Size', min: 1, max: 8 },
		{ field: 'database', kind: 'text', title: 'Database' },
	];
	const types = typesFromServer([{ ...TYPES[0], scopes }, TYPES[1]]);
	assert.deepEqual(types[0].scopes, scopes);
	// A copy: a change to the answer does not reach the type
	scopes[0].choices![0].title = 'changed';
	scopes[1].max = 99;
	assert.equal(types[0].scopes?.[0].choices?.[0].title, 'GPT-5');
	assert.equal(types[0].scopes?.[1].max, 8);
	assert.equal('scopes' in types[1], false);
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
	// Cached from here on: another read, a list, a get and an update ask no more
	await api.connectionTypes();
	await api.listConnections();
	await api.getConnection('k1');
	await api.updateConnection('k1', { name: 'renamed' });
	assert.equal(sent.filter(([call]) => call === 'types').length, 2);
});

// =============================================================================
// OPERATIONS
// =============================================================================

test('a create names its level (a team by its id), sends its map of what it allows top level, and its summary is the connection', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	// A team's: any team, the server judges; the map beside the fields, never among them
	const scopes = { collection: ['docs'], model: '*' as const };
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: 'ds' }, name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' }, scopes });
	assert.deepEqual(sent[0], ['create', { type: 'qdrant', scope: 'team', teamId: 'ds', name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' }, scopes: { collection: ['docs'], model: '*' } }]);
	assert.notEqual((sent[0][1] as { scopes: unknown }).scopes, scopes);
	assert.deepEqual(created, {
		id: 'k5',
		type: 'qdrant',
		name: 'x',
		level: { kind: 'team', teamId: 'ds' },
		ownerName: 'Data Science',
		status: 'active',
		fields: { url: 'u' },
		scopes: { collection: ['docs'], model: '*' },
		canEdit: true,
		used: true,
		revision: 'r5',
	});
	// A person's own and the workspace's name no team; none given sends none
	await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'y', fields: {}, secretFields: { apikey: 'k' } });
	await api.createConnection({ type: 'openai', level: { kind: 'org' }, name: 'z', fields: {}, secretFields: { apikey: 'k' } });
	assert.deepEqual(sent.slice(1), [
		['create', { type: 'openai', scope: 'user', name: 'y', fields: {}, secretFields: { apikey: 'k' } }],
		['create', { type: 'openai', scope: 'org', name: 'z', fields: {}, secretFields: { apikey: 'k' } }],
	]);
	// An empty map is sent as one
	await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'w', fields: { url: 'u' }, secretFields: { apikey: 'k' }, scopes: {} });
	assert.deepEqual((sent[3][1] as { scopes?: unknown }).scopes, {});

	// A summary that does not say it may be changed or is the one found: false
	const unsaid = sdkAgentConnectionsApi(fakeClient({ create: async (params) => wire({ id: 'k7', scope: params.scope, scopeId: 'u1', scopeName: 'Rod', type: params.type, name: params.name, origin: '', status: 'active', scopes: {} } as WireSummary, {}) }).client);
	const plain = await unsaid.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'v', fields: {}, secretFields: { apikey: 'k' } });
	assert.deepEqual([plain.canEdit, plain.used, plain.scopes], [false, false, {}]);
});

test('a create’s connection allows what the summary says, not what was sent', async () => {
	// The server starts a create without a map with every choice: the summary says so
	const every = { model: '*' as const };
	const { client } = fakeClient({ create: async (params) => ({ id: 'k8', scope: params.scope, scopeId: 'u1', scopeName: 'Rod', type: params.type, name: params.name, origin: '', status: 'active', canEdit: true, used: true, scopes: every, revision: 'r8' }) as WireSummary });
	const api = sdkAgentConnectionsApi(client);
	const created = await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'v', fields: {}, secretFields: { apikey: 'k' } });
	assert.deepEqual(created.scopes, { model: '*' });
	assert.notEqual(created.scopes, every);
	// A map sent and another answered: the answer's
	const narrowed = await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'u', fields: {}, secretFields: { apikey: 'k' }, scopes: { model: ['gpt-4o'] } });
	assert.deepEqual(narrowed.scopes, { model: '*' });
});

test('a create’s or update’s warnings ride on the connection it answers', async () => {
	const warning = 'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint.';
	const { client } = fakeClient({
		create: async (params) => ({ id: 'k2', scope: params.scope, scopeId: 'u1', scopeName: 'Rod', type: params.type, name: params.name, origin: '', status: 'active', canEdit: true, used: true, warnings: [warning] }) as WireSummary,
		update: async () => wire(TEAM_RECORD, { warnings: [warning] }),
	});
	const api = sdkAgentConnectionsApi(client);
	assert.deepEqual((await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: { url: 'u' }, secretFields: { apikey: 'k' } })).warnings, [warning]);
	assert.deepEqual((await api.updateConnection('k1', { name: 'y' })).warnings, [warning]);
	// A listed connection carries none
	assert.equal('warnings' in (await sdkAgentConnectionsApi(fakeClient().client).listConnections())[0], false);
});

test('an update sends only the changes named, its map of what it allows among them, and answers the record as it now is', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	const renamed = await api.updateConnection('k1', { name: 'renamed' });
	assert.equal(renamed.name, 'renamed');
	assert.deepEqual(renamed.level, { kind: 'team', teamId: 'dev' });
	assert.equal(renamed.used, true);
	const map = { collection: ['docs', 'more'], size: { min: 1, max: 5 } };
	const rescoped = await api.updateConnection('k1', { fields: { url: 'u' }, scopes: map });
	assert.deepEqual(rescoped.scopes, { collection: ['docs', 'more'], size: { min: 1, max: 5 } });
	assert.notEqual((sent[1][2] as { scopes: unknown }).scopes, map);
	await api.updateConnection('k1', { scopes: {} });
	await api.updateConnection('k1', { secretFields: { apikey: 'k' }, destination: { url: 'u' } });
	await api.updateConnection('k1', { clearSecretFields: ['signing'] });
	assert.deepEqual(sent, [
		['update', 'k1', { name: 'renamed' }],
		['update', 'k1', { fields: { url: 'u' }, scopes: { collection: ['docs', 'more'], size: { min: 1, max: 5 } } }],
		['update', 'k1', { scopes: {} }],
		['update', 'k1', { secretFields: { apikey: 'k' }, destination: { url: 'u' } }],
		['update', 'k1', { clearSecretFields: ['signing'] }],
	]);
});

test('Enable and Disable send the status alone', async () => {
	const { client, sent } = fakeClient();
	const api = sdkAgentConnectionsApi(client);
	await api.updateConnection('k1', { status: 'disabled' });
	await api.updateConnection('k1', { status: 'active' });
	assert.deepEqual(sent, [
		['update', 'k1', { status: 'disabled' }],
		['update', 'k1', { status: 'active' }],
	]);
});

test('delete calls the server with the connection and answers nothing', async () => {
	const { client, sent } = fakeClient();
	assert.equal(await sdkAgentConnectionsApi(client).deleteConnection('k1'), undefined);
	assert.deepEqual(sent, [['delete', 'k1']]);
});

test('a saved connection’s test sends only its id, and keeps each target and tier', async () => {
	const rows = [
		{ scope: 'sales', tier: 'write' as const, ok: true, message: 'logged in', pgvector: false },
		{ scope: 'sales', tier: 'read' as const, ok: false, message: 'refused', code: 'login_refused', status: 401 },
		{ ok: true, message: 'HTTP 200' },
	];
	const { client, sent } = fakeClient({ test: async (...args: unknown[]) => (sent.push(['test', ...args]), { ok: false, available: true, message: 'failed: refused', results: rows, untested: ['more'] } as WireTest) });
	const result = await sdkAgentConnectionsApi(client).testConnection({ connectionId: 'k1' });
	assert.deepEqual(sent, [['test', 'k1']]);
	// Only the fields a person reads: no code, status or untested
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
	// An answer with nothing beside its verdict carries nothing else
	const bare = sdkAgentConnectionsApi(fakeClient({ test: async () => ({ ok: true, available: true, results: [] }) as WireTest }).client);
	assert.deepEqual(await bare.testConnection({ connectionId: 'k1' }), { ok: true, available: true });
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
	const refusal = Object.assign(new Error('A qdrant connection named x already exists there'), { code: 'TASK_INVALID_ARGUMENT' });
	const { client } = fakeClient({
		update: async () => {
			throw refusal;
		},
		list: async () => {
			throw { message: 'This server has no keyring, so it holds no credentials' };
		},
		context: async () => {
			throw 'Sign in to see your connections';
		},
		create: async () => {
			throw {};
		},
		delete: async () => {
			throw 42;
		},
		get: async () => {
			throw new Error('No credential with that id is yours to use');
		},
	});
	const api = sdkAgentConnectionsApi(client);
	await assert.rejects(api.updateConnection('k1', { name: 'x' }), (caught: unknown) => caught === refusal && (caught as { code?: string }).code === 'TASK_INVALID_ARGUMENT');
	// Anything thrown that is no Error still reads as words, never as an object
	await assert.rejects(api.listConnections(), (caught: unknown) => caught instanceof Error && caught.message === 'This server has no keyring, so it holds no credentials');
	await assert.rejects(api.context(), (caught: unknown) => caught instanceof Error && caught.message === 'Sign in to see your connections');
	// Nothing to read: the seam says so
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} }), (caught: unknown) => caught instanceof Error && caught.message === 'The keyring did not say why');
	await assert.rejects(api.deleteConnection('k1'), (caught: unknown) => caught instanceof Error && caught.message === 'The keyring did not say why');
	await assert.rejects(api.getConnection('nope'), /No credential with that id is yours to use/);
});

// =============================================================================
// TWO EDITORS: THE REVISION
// =============================================================================

test('a record carries its revision, and an update sends the revision the screen loaded', async () => {
	const { client, sent } = fakeClient({ list: async () => [{ ...TEAM_RECORD, revision: 'r1' } as WireRecord] });
	const api = sdkAgentConnectionsApi(client);
	assert.equal((await api.listConnections())[0].revision, 'r1');
	await api.updateConnection('k1', { name: 'renamed', revision: 'r1' });
	assert.deepEqual(sent.at(-1), ['update', 'k1', { name: 'renamed', revision: 'r1' }]);
});
