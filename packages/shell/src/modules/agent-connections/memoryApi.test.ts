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
 * node:test suite for the Agent Connections seam held in memory: the rules
 * its header states, each proven over the sample workspace. Which connection
 * a type and name finds for the caller (`used`: their own, else their home
 * team's, else the workspace's, names compared without regard to case);
 * visibility; who writes which level; names (stored with spaces collapsed,
 * one per type at a level); what a connection allows (`scopes`, a map by
 * setting, never among the fields, an update's map replacing the whole map);
 * and the create, update, delete, get, test and secret rules the server's
 * `create` and `update` apply. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ServiceProperty } from 'rocketride';

import type { IAgentConnectionsContext, IConnectionRecord, IConnectionType, LevelRef } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import type { IMemoryAgentConnectionsOptions, IMemoryConnectionSeed, MemoryAgentConnectionsApi } from './memoryApi';
import { buildConnectionCreate } from './model';
import { CALLERS, CONNECTIONS, DEV, TYPES, sampleFor, sampleWithModes } from './sampleWorkspace';

// =============================================================================
// FIXTURES
// =============================================================================

/** Another team: never the caller's home team. */
const DS = { id: 'team-ds', name: 'Data Science' };

/** An Anthropic key's secret, as a create sends it. */
const CLAUDE_KEY = { apikey: 'work-key-1234' };

/** A Qdrant connection's fields and key, as the server takes them: every required one. */
const QDRANT_FIELDS = { url: 'https://q:6333' };
const QDRANT_KEY = { apikey: 'secret-abcd' };

/** PostgreSQL: several plain fields and an optional password (the sample workspace has no database). */
const POSTGRES: IConnectionType = {
	type: 'postgres',
	label: 'PostgreSQL',
	standardName: 'PostgreSQL',
	fields: [
		{ name: 'host', path: 'host', title: 'Host', type: 'string' },
		{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
		{ name: 'user', path: 'user', title: 'User', type: 'string' },
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	] as ServiceProperty[],
};

/** The sample's types with PostgreSQL. */
const WITH_POSTGRES = [...TYPES, POSTGRES];

/** The sample's types, MySQL narrowing one setting of each kind: a choice, a text and a number. */
const WITH_EVERY_KIND: IConnectionType[] = TYPES.map((type) =>
	type.type === 'mysql'
		? {
				...type,
				scopes: [
					{ field: 'model', kind: 'choice', title: 'Model', choices: [] },
					{ field: 'database', kind: 'text', title: 'Database' },
					{ field: 'size', kind: 'number', title: 'Size', min: 1, max: 5 },
				],
			}
		: type
);

/** A database login with four optional secret fields, and a type requiring both of its two. */
const SECRET_TYPES: IConnectionType[] = [
	{
		type: 'pglogin',
		label: 'Database login',
		standardName: 'Database login',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string' },
			...['password', 'readPassword', 'sslkey', 'sslpassword'].map((name) => ({ name, path: name, title: name, type: 'string', secret: true })),
		],
	},
	{
		type: 'twokey',
		label: 'Two keys',
		standardName: 'Two keys',
		fields: [
			{ name: 'url', path: 'url', title: 'URL', type: 'string' },
			{ name: 'apikey', path: 'apikey', title: 'Key', type: 'string', secret: true, required: true },
			{ name: 'signing', path: 'signing', title: 'Signing', type: 'string', secret: true, required: true },
		],
	},
] as IConnectionType[];

/** The team level of the caller's home team. */
const DEV_LEVEL: LevelRef = { kind: 'team', teamId: DEV.id };

/**
 * A seeded connection, with what a case does not care about filled in.
 *
 * @param parts - What differs.
 * @returns The seed.
 */
function seed(parts: Partial<IMemoryConnectionSeed> & Pick<IMemoryConnectionSeed, 'id' | 'name' | 'type'>): IMemoryConnectionSeed {
	return { level: { kind: 'user' }, ownerName: 'Rod', fields: {}, scopes: {}, status: 'active', ...parts };
}

/** Another team's Claude and its vectors: seen only by an admin of that team. */
const DS_CLAUDE = seed({ id: 'ds1', name: 'Claude', type: 'anthropic', level: { kind: 'team', teamId: DS.id }, ownerName: DS.name, secrets: { apikey: 'ds-key-0001' } });
const DS_VECTORS = seed({ id: 'ds2', name: 'ds-vectors', type: 'qdrant', level: { kind: 'team', teamId: DS.id }, ownerName: DS.name, fields: { url: 'https://qdrant.ds.io:6333' }, secrets: { apikey: 'ds-key-0002' } });

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The sample workspace for a caller, with its connections and caller changed.
 *
 * @param caller - Who is looking.
 * @param change - The connections kept (or added), the caller's parts replaced, and other options.
 * @returns The stand-in.
 */
function sample(caller: keyof typeof CALLERS, change: { connections?: (seeded: IMemoryConnectionSeed[]) => IMemoryConnectionSeed[]; context?: Partial<IAgentConnectionsContext>; options?: Partial<IMemoryAgentConnectionsOptions> } = {}): MemoryAgentConnectionsApi {
	return createMemoryAgentConnectionsApi({
		...sampleFor(caller),
		...(change.connections ? { connections: change.connections(CONNECTIONS) } : {}),
		context: { ...CALLERS[caller], ...change.context },
		...change.options,
	});
}

/**
 * One listed connection.
 *
 * @param api - The stand-in.
 * @param id - The connection.
 * @returns It, or undefined when not listed.
 */
async function listed(api: MemoryAgentConnectionsApi, id: string): Promise<IConnectionRecord | undefined> {
	return (await api.listConnections()).find((connection) => connection.id === id);
}

/**
 * Each listed connection's `used`, by id.
 *
 * @param api - The stand-in.
 * @returns `{ id: used }`.
 */
async function usedOfEach(api: MemoryAgentConnectionsApi): Promise<Record<string, boolean>> {
	return Object.fromEntries((await api.listConnections()).map((connection) => [connection.id, connection.used]));
}

/**
 * The ids listed, sorted.
 *
 * @param api - The stand-in.
 * @returns The ids.
 */
async function listedIds(api: MemoryAgentConnectionsApi): Promise<string[]> {
	return (await api.listConnections()).map((connection) => connection.id).sort();
}

// =============================================================================
// WHICH CONNECTION A NAME FINDS
// =============================================================================

test('used marks the row the caller’s lookup finds: their own over the home team’s over the workspace’s', async () => {
	// Claude at every level: the person's own is used, the team's and the workspace's are overridden
	assert.deepEqual(await usedOfEach(sample('member')), { c1: true, c2: false, c3: false, c4: true, c5: true, c6: true, c7: true });
	// Without their own: the home team's
	const noOwn = sample('member', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1') });
	assert.deepEqual([(await listed(noOwn, 'c2'))?.used, (await listed(noOwn, 'c3'))?.used], [true, false]);
	// Without the team's either: the workspace's
	const noTeam = sample('member', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1' && row.id !== 'c2') });
	assert.equal((await listed(noTeam, 'c3'))?.used, true);
	// No home team: the team level is not read, the person's own still wins over the workspace's
	const homeless = sample('workspaceAdmin', { context: { homeTeam: null } });
	assert.deepEqual([(await listed(homeless, 'c1'))?.used, (await listed(homeless, 'c2'))?.used, (await listed(homeless, 'c3'))?.used], [true, false, false]);
});

test('a name is looked up ignoring case and runs of spaces: one of the person’s own overrides the workspace’s of that name', async () => {
	const api = sample('member', { connections: (seeded) => [...seeded, seed({ id: 'm1', name: 'sales   DB', type: 'mysql', fields: { host: 'mine.example' } })] });
	assert.deepEqual([(await listed(api, 'm1'))?.used, (await listed(api, 'c7'))?.used], [true, false]);
	// Of another type, the same name overrides nothing
	const other = sample('member', { connections: (seeded) => [...seeded, seed({ id: 'm2', name: 'Sales DB', type: 'tavily' })] });
	assert.deepEqual([(await listed(other, 'm2'))?.used, (await listed(other, 'c7'))?.used], [true, true]);
});

test('a row the lookup finds is used whatever its status: a disabled one of the person’s own still overrides', async () => {
	const api = sample('member', { connections: (seeded) => seeded.map((row) => (row.id === 'c1' ? { ...row, status: 'disabled' as const } : row)) });
	assert.deepEqual([(await listed(api, 'c1'))?.used, (await listed(api, 'c2'))?.used, (await listed(api, 'c3'))?.used], [true, false, false]);
	// The sample's signed-out Google sign-in is the one its name finds
	assert.equal((await listed(sample('member'), 'c4'))?.used, true);
});

test('a row of a team the caller only administers is listed but never used: the lookup reads the home team only', async () => {
	const api = sample('workspaceAdmin', { connections: (seeded) => [...seeded.filter((row) => row.id !== 'c1' && row.id !== 'c2'), DS_CLAUDE, DS_VECTORS], context: { teamsAdministered: [DEV, DS] } });
	const used = await usedOfEach(api);
	// Data Science's Claude and vectors: listed, not used; the workspace's Claude is
	assert.deepEqual([used.ds1, used.ds2, used.c3], [false, false, true]);
	// The admin may still change them
	assert.equal((await listed(api, 'ds1'))?.canEdit, true);
});

test('deleting an override leaves the row above it found again', async () => {
	const api = sample('teamAdmin');
	await api.deleteConnection('c1');
	assert.deepEqual([(await listed(api, 'c2'))?.used, (await listed(api, 'c3'))?.used], [true, false]);
	await api.deleteConnection('c2');
	assert.equal((await listed(api, 'c3'))?.used, true);
});

test('a created override is used at once, and the row it overrides is not', async () => {
	const api = sample('member');
	const mine = await api.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'SALES DB', fields: { host: 'mine.example' }, secretFields: {}, scopes: { database: ['sales'] } });
	assert.equal(mine.used, true);
	assert.equal((await listed(api, 'c7'))?.used, false);
	// Renamed away, the workspace's is found again
	await api.updateConnection(mine.id, { name: 'My sales' });
	assert.equal((await listed(api, 'c7'))?.used, true);
});

// =============================================================================
// VISIBILITY AND LEVELS
// =============================================================================

test('the caller sees their own, their home team’s, those of the teams they administer and the workspace’s, never another team’s', async () => {
	const withDs = (seeded: IMemoryConnectionSeed[]) => [...seeded, DS_VECTORS];
	const all = ['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7'];
	assert.deepEqual(await listedIds(sample('member', { connections: withDs })), all);
	assert.deepEqual(await listedIds(sample('teamAdmin', { connections: withDs })), all);
	assert.deepEqual(await listedIds(sample('workspaceAdmin', { connections: withDs })), all);
	// An admin of Data Science sees its rows too
	assert.deepEqual(await listedIds(sample('workspaceAdmin', { connections: withDs, context: { teamsAdministered: [DEV, DS] } })), [...all, 'ds2']);
	// Without a home team: their own and the workspace's
	assert.deepEqual(await listedIds(sample('member', { connections: withDs, context: { homeTeam: null } })), ['c1', 'c3', 'c4', 'c6', 'c7']);
	// One they cannot see is answered as an unknown id
	await assert.rejects(sample('member', { connections: withDs }).getConnection('ds2'), /No credential with that id is yours to use/);
});

test('a level is written only by whoever may write it: the person their own, a team its admins, the workspace its admins', async () => {
	const add = (api: MemoryAgentConnectionsApi, level: LevelRef, name: string) => api.createConnection({ type: 'qdrant', level, name, fields: QDRANT_FIELDS, secretFields: QDRANT_KEY });

	// A member: their own only, to add, change or delete
	const member = sample('member');
	assert.equal((await add(member, { kind: 'user' }, 'mine')).ownerName, 'Rod');
	await assert.rejects(add(member, DEV_LEVEL, 'teams'), /Only a team admin changes the team connections/);
	await assert.rejects(add(member, { kind: 'org' }, 'orgs'), /Only a workspace admin changes the workspace connections/);
	await assert.rejects(member.updateConnection('c5', { name: 'renamed' }), /Only a team admin/);
	await assert.rejects(member.deleteConnection('c3'), /Only a workspace admin/);

	// A team admin: their team too, never another team or the workspace
	const teamAdmin = sample('teamAdmin');
	assert.equal((await add(teamAdmin, DEV_LEVEL, 'team-two')).ownerName, 'Development');
	await assert.rejects(add(teamAdmin, { kind: 'team', teamId: DS.id }, 'elsewhere'), /Only a team admin/);
	await assert.rejects(add(teamAdmin, { kind: 'org' }, 'orgs'), /Only a workspace admin/);

	// A workspace admin: the workspace too
	assert.equal((await add(sample('workspaceAdmin'), { kind: 'org' }, 'org-vectors')).ownerName, 'acme');
	// Nothing refused was added
	assert.equal((await member.listConnections()).some((connection) => ['teams', 'orgs'].includes(connection.name)), false);
});

test('each listed connection says whether its caller may change it', async () => {
	const editable = async (caller: keyof typeof CALLERS): Promise<string[]> => (await sample(caller).listConnections()).filter((connection) => connection.canEdit).map((connection) => connection.id).sort();
	assert.deepEqual(await editable('workspaceAdmin'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7']);
	assert.deepEqual(await editable('teamAdmin'), ['c1', 'c2', 'c4', 'c5']);
	assert.deepEqual(await editable('member'), ['c1', 'c4']);
});

// =============================================================================
// NAMES
// =============================================================================

test('a name with spaces, dots, - and _ is accepted and stored with its spaces collapsed; any other character is refused', async () => {
	const api = sample('workspaceAdmin');
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: '  My   vectors_v2.prod-1 ', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY });
	assert.equal(created.name, 'My vectors_v2.prod-1');
	assert.equal((await listed(api, created.id))?.name, 'My vectors_v2.prod-1');
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'bad/name', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /The connection name may use only letters, digits, spaces, -, _ and \./);
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: '   ', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /The connection name is required/);
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'x'.repeat(65), fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /The connection name must be at most 64 characters/);
});

test('a create refuses a name another connection of its type holds at that level, case and spaces aside', async () => {
	const api = sample('workspaceAdmin');
	await assert.rejects(api.createConnection({ type: 'anthropic', level: { kind: 'user' }, name: 'CLAUDE', fields: {}, secretFields: CLAUDE_KEY }), /A anthropic connection named CLAUDE already exists there/);
	await assert.rejects(api.createConnection({ type: 'anthropic', level: DEV_LEVEL, name: ' claude ', fields: {}, secretFields: CLAUDE_KEY }), /named claude already exists there/);
	await assert.rejects(api.createConnection({ type: 'mysql', level: { kind: 'org' }, name: 'sales  db', fields: { host: 'h' }, secretFields: {} }), /A mysql connection named sales db already exists there/);
	// The same name at another type, or at a level that holds none of it, is free
	assert.equal((await api.createConnection({ type: 'tavily', level: { kind: 'user' }, name: 'Claude', fields: {}, secretFields: { apikey: 'tv-0001' } })).name, 'Claude');
	assert.equal((await api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'team-vectors', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY })).name, 'team-vectors');
	// Nothing refused was added
	assert.equal((await api.listConnections()).filter((connection) => connection.type === 'anthropic').length, 3);
});

test('a rename to a name another connection of its type holds at that level is refused; its own name in another case is not', async () => {
	const api = sample('teamAdmin');
	const second = await api.createConnection({ type: 'anthropic', level: DEV_LEVEL, name: 'dev-claude-2', fields: {}, secretFields: CLAUDE_KEY });
	await assert.rejects(api.updateConnection(second.id, { name: 'CLAUDE' }), /A anthropic connection named CLAUDE already exists there/);
	assert.equal((await listed(api, second.id))?.name, 'dev-claude-2');
	// Its own name, recased, and a rename with spaces stored collapsed
	assert.equal((await api.updateConnection('c2', { name: 'CLAUDE' })).name, 'CLAUDE');
	assert.equal((await api.updateConnection(second.id, { name: '  Dev   Claude ' })).name, 'Dev Claude');
	await assert.rejects(api.updateConnection(second.id, { name: 'bad/name' }), /may use only letters, digits/);
});

// =============================================================================
// WHAT A CONNECTION ALLOWS
// =============================================================================

test('a create keeps the map of what it allows it is given, each kind of entry as given', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_EVERY_KIND } });
	const map = { model: '*' as const, database: ['sales', 'hr'], size: { min: 1, max: 5 } };
	const scoped = await api.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'My DB', fields: { host: 'h' }, secretFields: {}, scopes: map });
	assert.deepEqual(scoped.scopes, map);
	assert.deepEqual((await listed(api, scoped.id))?.scopes, map);
	assert.deepEqual((await api.getConnection(scoped.id)).scopes, map);
});

test('a create without a map starts allowing everything for each setting its type narrows, as the server starts one', async () => {
	const api = sample('workspaceAdmin');
	const created = await api.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'Open DB', fields: { host: 'h' }, secretFields: {} });
	assert.deepEqual(created.scopes, { database: ['*'] });
	assert.deepEqual((await listed(api, created.id))?.scopes, { database: ['*'] });
	// A type that narrows nothing holds an empty map
	const plain = await api.createConnection({ type: 'tavily', level: { kind: 'user' }, name: 'Search', fields: {}, secretFields: { apikey: 'k' } });
	assert.deepEqual(plain.scopes, {});
});

test('a create with a partial map starts each setting it leaves out; an empty list stays empty', async () => {
	const api = sample('workspaceAdmin');
	const partial = await api.createConnection({ type: 'anthropic', level: { kind: 'user' }, name: 'Mine', fields: {}, secretFields: { apikey: 'k' }, scopes: {} });
	assert.deepEqual(partial.scopes, { model: '*' });
	const emptied = await api.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'Shut DB', fields: { host: 'h' }, secretFields: {}, scopes: { database: [] } });
	assert.deepEqual(emptied.scopes, { database: [] });
});

test('an update’s map replaces the whole map; an update without one keeps it', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_EVERY_KIND } });
	// Sales DB allows { database: ['sales'] }: a map naming another setting replaces it, the database entry goes
	assert.deepEqual((await api.updateConnection('c7', { scopes: { model: '*' } })).scopes, { model: '*' });
	assert.deepEqual((await listed(api, 'c7'))?.scopes, { model: '*' });
	// An update without a map keeps what it allows
	const kept = await api.updateConnection('c7', { fields: { host: 'db2.corp.com' } });
	assert.deepEqual([kept.scopes, kept.fields], [{ model: '*' }, { host: 'db2.corp.com' }]);
	// An empty map: it allows nothing
	assert.deepEqual((await api.updateConnection('c7', { scopes: {} })).scopes, {});
});

test('a map is refused as the server refuses it: a setting the type does not narrow, a choice it does not declare, a range outside its own, text that is not a list', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_EVERY_KIND } });
	await assert.rejects(api.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'Odd DB', fields: { host: 'h' }, secretFields: {}, scopes: { region: ['eu'] } }), /no mysql node lets a connection narrow "region"/);
	await assert.rejects(api.updateConnection('c7', { scopes: { model: ['gpt-9'] } }), /"gpt-9" is no choice of Model/);
	await assert.rejects(api.updateConnection('c7', { scopes: { size: { min: 0, max: 9 } } }), /Size runs from 1 to 5/);
	// A range runs from its first number to its second, never backwards
	await assert.rejects(api.updateConnection('c7', { scopes: { size: { min: 5, max: 1 } } }), /a range is \{"min": n, "max": m\}, two numbers, min not above max/);
	await assert.rejects(api.updateConnection('c7', { scopes: { size: { min: 1, max: Number.NaN } } }), /a range is \{"min": n, "max": m\}, two numbers, min not above max/);
	await assert.rejects(api.updateConnection('c7', { scopes: { database: '*' } }), /Database is text: a connection allows a list of values/);
	assert.deepEqual((await listed(api, 'c7'))?.scopes, { database: ['sales'] });
});

test('an update naming the revision its editor loaded is refused once the row was written since', async () => {
	const api = sample('workspaceAdmin', { connections: (seeded) => seeded.map((row) => (row.id === 'c7' ? { ...row, revision: 'r1' } : row)) });
	const first = await api.updateConnection('c7', { fields: { host: 'db2.corp.com' }, revision: 'r1' });
	assert.notEqual(first.revision, 'r1');
	await assert.rejects(api.updateConnection('c7', { fields: { host: 'db3.corp.com' }, revision: 'r1' }), /changed by someone else since it was opened/);
	assert.deepEqual((await listed(api, 'c7'))?.fields, { host: 'db2.corp.com' });
	assert.deepEqual((await api.updateConnection('c7', { fields: { host: 'db3.corp.com' }, revision: first.revision })).fields, { host: 'db3.corp.com' });
});

test('fields.scopes is refused on a create and an update, and nothing changes', async () => {
	const api = sample('workspaceAdmin');
	await assert.rejects(api.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'Bad DB', fields: { host: 'h', scopes: { database: ['x'] } }, secretFields: {} }), /fields\.scopes is not taken: what a connection allows is sent as scopes/);
	assert.equal((await api.listConnections()).some((connection) => connection.name === 'Bad DB'), false);
	await assert.rejects(api.updateConnection('c7', { fields: { host: 'h', scopes: { database: ['x'] } } }), /fields\.scopes is not taken/);
	const after = await listed(api, 'c7');
	assert.deepEqual([after?.fields, after?.scopes], [{ host: 'db.corp.com' }, { database: ['sales'] }]);
});

// =============================================================================
// CREATE, UPDATE, DELETE, GET, TEST AND SECRETS
// =============================================================================

test('a created connection keeps its secrets apart: get answers only the names of the secret fields it holds', async () => {
	const api = sample('teamAdmin');
	const created = await api.createConnection({ type: 'qdrant', level: DEV_LEVEL, name: 'dev-vectors', fields: { url: 'https://q:6333' }, secretFields: { apikey: 'secret-abcd' } });
	assert.equal(created.ownerName, 'Development');
	assert.deepEqual(created.level, DEV_LEVEL);
	assert.deepEqual([created.status, created.canEdit, created.used], ['active', true, true]);
	assert.equal(JSON.stringify(created).includes('secret-abcd'), false);
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'secret-abcd' });
	// get: the held secret fields by name, never a value
	const read = await api.getConnection(created.id);
	assert.deepEqual(read.secretFieldsHeld, ['apikey']);
	assert.equal(JSON.stringify(read).includes('secret-abcd'), false);
	assert.deepEqual((await api.getConnection('c1')).secretFieldsHeld, ['apikey']);
	assert.equal(JSON.stringify(await api.getConnection('c1')).includes('sample-key'), false);
	// The listing never carries a secret, seeded or added, nor which are held
	const list = JSON.stringify(await api.listConnections());
	assert.equal(list.includes('secret-abcd'), false);
	assert.equal(list.includes('sample-key'), false);
	assert.equal(list.includes('secretFieldsHeld'), false);
});

test('a created connection takes a fresh id, never a seeded one', async () => {
	const api = sample('member', { connections: (seeded) => [...seeded, seed({ id: 'conn-1', name: 'seeded', type: 'tavily' })] });
	const created = await api.createConnection({ type: 'tavily', level: { kind: 'user' }, name: 'fresh', fields: {}, secretFields: { apikey: 'tv-key-0001' } });
	assert.notEqual(created.id, 'conn-1');
	assert.equal((await listed(api, 'conn-1'))?.name, 'seeded');
});

test('a create is refused as the server refuses it: non-empty secret fields, only declared fields, every required one', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_POSTGRES } });
	const create = (fields: Record<string, unknown>, secretFields: Record<string, string>, type = 'qdrant') => api.createConnection({ type, level: { kind: 'user' }, name: 'vectors', fields, secretFields });
	// Secret fields of non-empty text (several allowed, each declared): an empty one is refused, and none is refused
	// only for a type that requires its key
	await assert.rejects(create(QDRANT_FIELDS, {}), /A qdrant connection needs apikey in secretFields/);
	await assert.rejects(create(QDRANT_FIELDS, { apikey: '' }), /each non-empty text/);
	// Several are one secret, but each must be one the type declares (postgres declares only password)
	await assert.rejects(create({ host: 'h' }, { password: 'pw-1111', token: 'tk-2222' }, 'postgres'), /secretFields names token: no secret field of a postgres connection/);
	// A field is secret or not, never both
	await assert.rejects(create({ ...QDRANT_FIELDS, apikey: 'x' }, QDRANT_KEY), /apikey cannot be both a secret field and a field/);
	// Only what the type declares, under its paths and kind
	await assert.rejects(create({ 'qdrant.url': 'https://q:6333' }, QDRANT_KEY), /fields names qdrant\.url: no field of a qdrant connection, which takes url/);
	await assert.rejects(create(QDRANT_FIELDS, { token: 'secret-abcd' }), /secretFields names token: no secret field of a qdrant connection, which takes apikey/);
	await assert.rejects(create({ apikey: 'k' }, { url: 'secret-abcd' }), /names apikey: no field/);
	// Every required one of each kind
	await assert.rejects(create({}, QDRANT_KEY), /A qdrant connection needs url in fields/);
	await assert.rejects(create({}, { apikey: 'k' }, 'nosuch'), /nosuch is no credential type this server serves/);
	// Nothing was added by any of them
	assert.equal((await api.listConnections()).some((connection) => connection.name === 'vectors'), false);
	// Well formed, it is added
	assert.equal((await create(QDRANT_FIELDS, QDRANT_KEY)).name, 'vectors');
});

test('a create is checked before its level: a bad argument is refused as such even at a level the caller may not write', async () => {
	const api = sample('member');
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'bad/name', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /letters, digits/);
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'w', fields: {}, secretFields: QDRANT_KEY }), /needs url in fields/);
	await assert.rejects(api.createConnection({ type: 'mysql', level: { kind: 'org' }, name: 'w', fields: { host: 'h', scopes: {} }, secretFields: {} }), /fields\.scopes is not taken/);
	// Well formed: the level is refused
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'w', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /Only a workspace admin/);
});

test('a connection of a type whose secret is optional may hold none, as the server keeps {}', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_POSTGRES } });
	// Created with no secret field: kept with none
	const keyless = await api.createConnection({ type: 'postgres', level: { kind: 'user' }, name: 'local-db', fields: { host: 'localhost' }, secretFields: {} });
	assert.deepEqual((await api.getConnection(keyless.id)).secretFieldsHeld, []);
	assert.deepEqual(api.secretsOf(keyless.id), {});
	// Given one later; {} on an update is refused, whatever the type requires, since a field left out is kept
	await api.updateConnection(keyless.id, { secretFields: { password: 'pw-12345678' } });
	assert.deepEqual(api.secretsOf(keyless.id), { password: 'pw-12345678' });
	await assert.rejects(api.updateConnection(keyless.id, { secretFields: {} }), /secretFields names at least one secret field: a secret field left out of an update is kept/);
	await assert.rejects(api.updateConnection('c5', { secretFields: {} }), /secretFields names at least one secret field/);
	assert.deepEqual(api.secretsOf(keyless.id), { password: 'pw-12345678' });
	assert.deepEqual(api.secretsOf('c5'), { apikey: 'sample-key-41aa' });
});

test('a sign-in’s grant is a secret field, as the form sends it', async () => {
	const api = sample('member');
	const google = TYPES.find((type) => type.type === 'google')!;
	// The form's own create for a Google sign-in: the grant goes among the secret fields
	const input = buildConnectionCreate('google', { kind: 'user' }, 'mine', google.fields!, { grant: 'grant-token' });
	assert.deepEqual(input.secretFields, { grant: 'grant-token' });
	const created = await api.createConnection(input);
	assert.deepEqual((await api.getConnection(created.id)).secretFieldsHeld, ['grant']);
	assert.deepEqual(api.secretsOf(created.id), { grant: 'grant-token' });
	// Sent in the clear instead, it is no plain field of the type
	await assert.rejects(api.createConnection({ ...input, name: 'mine-2', fields: { grant: 'grant-token' }, secretFields: { grant: 'x' } }), /cannot be both a secret field and a field/);
	await assert.rejects(api.createConnection({ type: 'google', level: { kind: 'user' }, name: 'mine-3', fields: { grant: 'grant-token' }, secretFields: {} }), /fields names grant: no field of a google connection/);
});

test('a new grant stored on a signed-out sign-in connection makes it active, as the server does', async () => {
	const api = sample('member');
	assert.equal((await api.getConnection('c4')).status, 'auth_required');
	// Another change leaves it signed out
	await api.updateConnection('c4', { name: 'Google' });
	assert.equal((await api.getConnection('c4')).status, 'auth_required');
	// The grant alone, no status sent
	const saved = await api.updateConnection('c4', { secretFields: { grant: '{"refresh_token":"again"}' } });
	assert.equal(saved.status, 'active');
	assert.equal((await api.getConnection('c4')).status, 'active');
});

test('changing a database password keeps its read password and client key', async () => {
	const api = sample('member', { options: { types: [...TYPES, ...SECRET_TYPES] } });
	const held = { password: 'pw-1111', readPassword: 'read-2222', sslkey: 'key-3333', sslpassword: 'kp-4444' };
	const created = await api.createConnection({ type: 'pglogin', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: held });
	// The form sends only the field typed: the others stay held
	await api.updateConnection(created.id, { secretFields: { password: 'pw-5555' } });
	assert.deepEqual(api.secretsOf(created.id), { ...held, password: 'pw-5555' });
	assert.deepEqual((await api.getConnection(created.id)).secretFieldsHeld, ['password', 'readPassword', 'sslkey', 'sslpassword']);
});

test('changing one of two required secrets needs no retyping of the other', async () => {
	const api = sample('member', { options: { types: [...TYPES, ...SECRET_TYPES] } });
	const created = await api.createConnection({ type: 'twokey', level: { kind: 'user' }, name: 'k', fields: { url: 'https://k.example.com' }, secretFields: { apikey: 'key-1111', signing: 'sign-2222' } });
	await api.updateConnection(created.id, { secretFields: { apikey: 'key-3333' } });
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'key-3333', signing: 'sign-2222' });
	// A create still needs both
	await assert.rejects(api.createConnection({ type: 'twokey', level: { kind: 'user' }, name: 'k2', fields: { url: 'https://k.example.com' }, secretFields: { apikey: 'key-1111' } }), /A twokey connection needs signing in secretFields/);
});

test('an update edits the secret, and is checked as a create is', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_POSTGRES } });
	const created = await api.createConnection({ type: 'postgres', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: { password: 'pw-1111' } });
	const updated = await api.updateConnection(created.id, { name: 'db-2', secretFields: { password: 'pw-3333' } });
	assert.equal(updated.name, 'db-2');
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-3333' });
	// Nothing to change, an undeclared secret beside a declared one, an undeclared one, a required field left out: refused, nothing changed
	await assert.rejects(api.updateConnection(created.id, {}), /update changes at least one of/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { password: 'a', token: 'b' } }), /secretFields names token: no secret field of a postgres connection/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { token: 'tk-2222' } }), /no secret field of a postgres connection/);
	await assert.rejects(api.updateConnection('c5', { fields: {} }), /A qdrant connection needs url in fields/);
	// A field may not become what the kept secret already is
	await assert.rejects(api.updateConnection(created.id, { fields: { host: 'h', password: 'x' } }), /no field of a postgres connection|cannot be both/);
	await assert.rejects(api.updateConnection(created.id, { name: 'bad/name' }), /letters, digits/);
	await assert.rejects(api.updateConnection('no-such', { name: 'x' }), /No credential with that id is yours to use/);
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-3333' });
	assert.equal((await listed(api, 'c5'))?.fields.url, 'https://qdrant.dev.acme.io:6333');
});

test('tests: a saved one passes by default; one not added yet has none; a host’s test runs for both', async () => {
	const api = sample('member');
	assert.deepEqual(await api.testConnection({ connectionId: 'c1' }), { ok: true, available: true, message: 'Connected. The test passed.' });
	assert.equal((await api.testConnection({ connectionId: 'no-such' })).ok, false);
	const draft = await api.testConnection({ input: { type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} } });
	assert.deepEqual(draft, { ok: false, available: false, message: 'A connection can be tested once it is added.' });

	// A host's test sees the saved connection (never its secret) and the unsaved input
	const seen: string[] = [];
	const hosted = sample('member', { options: { test: (target) => (seen.push('id' in target ? `saved ${target.id} ${JSON.stringify(target).includes('sample-key')}` : `input ${target.name}`), { ok: false, message: 'refused' }) } });
	assert.deepEqual(await hosted.testConnection({ connectionId: 'c1' }), { ok: false, message: 'refused' });
	await hosted.testConnection({ input: { type: 'tavily', level: { kind: 'user' }, name: 'draft', fields: {}, secretFields: { apikey: 'tv-0001' } } });
	assert.deepEqual(seen, ['saved c1 false', 'input draft']);
});

test('a held optional secret is removed by name, the others kept, and get says which are held', async () => {
	const api = sample('member', { options: { types: [...TYPES, ...SECRET_TYPES] } });
	const held = { password: 'pw-1111', readPassword: 'read-2222', sslkey: 'key-3333', sslpassword: 'kp-4444' };
	const created = await api.createConnection({ type: 'pglogin', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: held });
	assert.deepEqual((await api.getConnection(created.id)).secretFieldsHeld, ['password', 'readPassword', 'sslkey', 'sslpassword']);

	// Removed with another set in the same edit; one not held removes nothing
	await api.updateConnection(created.id, { secretFields: { password: 'pw-5555' }, clearSecretFields: ['readPassword', 'sslkey'] });
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-5555', sslpassword: 'kp-4444' });
	await api.updateConnection(created.id, { clearSecretFields: ['readPassword'] });
	const read = await api.getConnection(created.id);
	assert.deepEqual(read.secretFieldsHeld, ['password', 'sslpassword']);
	assert.equal(read.heldUnknown, undefined);
});

test('a removal the type does not allow is refused, naming it, and nothing changes', async () => {
	const api = sample('member', { options: { types: [...TYPES, ...SECRET_TYPES] } });
	const created = await api.createConnection({ type: 'twokey', level: { kind: 'user' }, name: 'k', fields: { url: 'https://k.example.com' }, secretFields: { apikey: 'key-1111', signing: 'sign-2222' } });
	await assert.rejects(api.updateConnection(created.id, { clearSecretFields: ['apikey'] }), /A twokey connection requires apikey: a required secret field can be replaced, never removed/);
	await assert.rejects(api.updateConnection(created.id, { clearSecretFields: ['token'] }), /clearSecretFields names token: no secret field of a twokey connection/);
	await assert.rejects(api.updateConnection(created.id, { clearSecretFields: [] }), /clearSecretFields is a list of the secret fields to remove/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { signing: 'sign-3333' }, clearSecretFields: ['signing'] }), /signing cannot be both given in secretFields and removed/);
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'key-1111', signing: 'sign-2222' });
});

test('get answers an unknown or unseen connection alike, and a disabled one as not known', async () => {
	const off = seed({ id: 'c-off', name: 'off-db', type: 'postgres', fields: { host: 'h' }, status: 'disabled', secrets: { password: 'pw-1111' } });
	const api = sample('member', { connections: (seeded) => [...seeded, off, DS_VECTORS], options: { types: WITH_POSTGRES } });
	// Unknown, and another team's the caller cannot see: one answer
	await assert.rejects(api.getConnection('no-such-row'), /No credential with that id is yours to use/);
	await assert.rejects(api.getConnection('ds2'), /No credential with that id is yours to use/);
	// Disabled: which secret fields it holds is not known, and never read as none
	const read = await api.getConnection('c-off');
	assert.equal(read.heldUnknown, true);
	assert.equal(read.secretFieldsHeld, undefined);
	assert.match(read.heldUnknownReason ?? '', /enable it to see which secret fields it holds/);
	// Active: the ones it holds, by name, as the list shows it otherwise
	const active = await api.getConnection('c5');
	assert.deepEqual(active.secretFieldsHeld, ['apikey']);
	assert.deepEqual([active.used, active.canEdit], [true, false]);
	// A listing says nothing of what is held
	assert.equal((await listed(api, 'c-off'))?.secretFieldsHeld, undefined);
});

test('a connection seeded with a problem is listed with it until it is deleted', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const api = sample('teamAdmin', { connections: (seeded) => seeded.map((row) => (row.id === 'c5' ? { ...row, problem } : row)) });
	assert.equal((await listed(api, 'c5'))?.problem, problem);
	// A rename keeps it: only the server says when it is cleared
	await api.updateConnection('c5', { name: 'old-vectors' });
	assert.equal((await listed(api, 'c5'))?.problem, problem);
	// Deleted, it is gone
	await api.deleteConnection('c5');
	assert.equal(await listed(api, 'c5'), undefined);
});

test('what the stand-in answers is a copy: changing it changes nothing held', async () => {
	const api = sample('member');
	const first = await api.listConnections();
	first[0].name = 'changed';
	first[0].scopes.model = ['changed'];
	const salesDb = first.find((connection) => connection.id === 'c7')!;
	(salesDb.scopes.database as string[]).push('changed');
	const ctx = await api.context();
	ctx.user.name = 'changed';
	const types = await api.connectionTypes();
	types[0].label = 'changed';
	types[0].scopes![0].choices![0].title = 'changed';
	const again = await api.listConnections();
	assert.equal(again[0].name, 'Claude');
	assert.deepEqual(again[0].scopes, { model: '*' });
	assert.deepEqual((await listed(api, 'c7'))?.scopes, { database: ['sales'] });
	assert.equal((await api.context()).user.name, 'Rod');
	assert.equal((await api.connectionTypes())[0].label, 'Anthropic');
	assert.equal((await api.connectionTypes())[0].scopes![0].choices![0].title, 'Claude Haiku 4.5');
	// A seed or an input changed after the fact changes nothing held either
	const admin = sample('workspaceAdmin');
	const databases = ['sales'];
	const created = await admin.createConnection({ type: 'mysql', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: {}, scopes: { database: databases } });
	databases.push('changed');
	assert.deepEqual((await listed(admin, created.id))?.scopes, { database: ['sales'] });
	const replacing = { database: ['hr'] };
	await admin.updateConnection(created.id, { scopes: replacing });
	replacing.database.push('changed');
	assert.deepEqual((await listed(admin, created.id))?.scopes, { database: ['hr'] });
});

test('the types answer what a connection of each may narrow, as seeded; a type that narrows nothing has none', async () => {
	const types = await sample('member').connectionTypes();
	const byType = (type: string): IConnectionType => types.find((candidate) => candidate.type === type)!;
	assert.deepEqual(byType('anthropic').scopes, TYPES.find((type) => type.type === 'anthropic')!.scopes);
	assert.deepEqual(byType('mysql').scopes, [{ field: 'database', kind: 'text', title: 'Database' }]);
	assert.equal(byType('openai').scopes, undefined);
});

test("a credential mode's own field is required only in that mode, as the server reads it", async () => {
	const api = createMemoryAgentConnectionsApi(sampleWithModes('member'));
	// The API key mode: its key alone; the service account's required key is not asked for
	const key = await api.createConnection({ type: 'google', level: { kind: 'user' }, name: 'Gemini 2', fields: { credentialMode: 'apiKey' }, secretFields: { 'apiKey.apikey': 'AIza-0123' } });
	assert.deepEqual(api.secretsOf(key.id), { 'apiKey.apikey': 'AIza-0123' });
	// The service account mode without its key: refused, naming that mode's field alone
	await assert.rejects(api.createConnection({ type: 'google', level: { kind: 'user' }, name: 'Robot', fields: { credentialMode: 'serviceAccount' }, secretFields: {} }), /needs serviceAccount\.serviceKey in secretFields/);
});

test("a move to another credential mode is held to the secrets the connection would then hold", async () => {
	const api = createMemoryAgentConnectionsApi(sampleWithModes('member'));
	const before = api.secretsOf('g3');
	// g3 is in its API key mode. The service account's key is required: a move that gives none is refused
	await assert.rejects(api.updateConnection('g3', { fields: { credentialMode: 'serviceAccount' }, clearSecretFields: ['apiKey.apikey'] }), /A google connection needs serviceAccount\.serviceKey in secretFields/);
	assert.deepEqual(api.secretsOf('g3'), before);
	assert.equal((await api.listConnections()).find((connection) => connection.id === 'g3')?.fields.credentialMode, 'apiKey');
	// Every secret field of the new mode given: they replace the held ones whole, so the old mode's key is not kept
	await api.updateConnection('g3', { fields: { credentialMode: 'serviceAccount' }, secretFields: { 'serviceAccount.serviceKey': 'sa-key-0001' } });
	assert.deepEqual(api.secretsOf('g3'), { 'serviceAccount.serviceKey': 'sa-key-0001' });
});

test("a move to another credential mode may remove the old mode's required key, never the new mode's", async () => {
	const api = createMemoryAgentConnectionsApi(sampleWithModes('member'));
	// g3 is in its API key mode, its key required there: removed with a move to the service account, given its key
	await api.updateConnection('g3', { fields: { credentialMode: 'serviceAccount' }, secretFields: { 'serviceAccount.serviceKey': 'sa-key-0001' }, clearSecretFields: ['apiKey.apikey'] });
	assert.deepEqual(api.secretsOf('g3'), { 'serviceAccount.serviceKey': 'sa-key-0001' });
	// The mode it is in now requires its key: refused, nothing changed
	await assert.rejects(api.updateConnection('g3', { clearSecretFields: ['serviceAccount.serviceKey'] }), /A google connection requires serviceAccount\.serviceKey: a required secret field can be replaced, never removed/);
	assert.deepEqual(api.secretsOf('g3'), { 'serviceAccount.serviceKey': 'sa-key-0001' });
});
