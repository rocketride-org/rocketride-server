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
 * its header states, each proven over the sample workspace. The ladder (own
 * choice, own default, home team's default, workspace's default, none);
 * what a use may choose (only a connection of the person's own); the
 * picker's lines, of which only the person's own can be chosen, and the note
 * on each team or workspace line; each level's one default per type (the first added, setDefault,
 * passed on when deleted); a deleted choice going back to the ladder; an
 * unusable connection skipped at every rung; missing scopes and Allow;
 * visibility; who writes which level; used-by counts; and the create,
 * update, delete, get, test and secret rules the server's `create` and
 * `update` apply. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ServiceProperty } from 'rocketride';

import type { IAgentConnectionsContext, IConnection, IConnectionType, IUse } from './api';
import { OWN_USED_NOTE, TEAM_USED_NOTE, createMemoryAgentConnectionsApi } from './memoryApi';
import type { IMemoryAgentConnectionsOptions, IMemoryConnectionSeed, MemoryAgentConnectionsApi } from './memoryApi';
import { buildConnectionCreate } from './model';
import { CALLERS, CONNECTIONS, DEV, TYPES, USES, sampleFor } from './sampleWorkspace';

// =============================================================================
// FIXTURES
// =============================================================================

/** A use, by its app or agent and its node. */
interface IUseAt {
	agentKey: string;
	nodeId: string;
}

/** Stock Research › Analyst: Anthropic, no choice (the person's own default, MyClaude). */
const ANALYST: IUseAt = { agentKey: 'app:acme.stockresearch/main', nodeId: 'n2' };

/** Stock Research › Filings: Qdrant, only the team has one. */
const FILINGS: IUseAt = { agentKey: 'app:acme.stockresearch/main', nodeId: 'n3' };

/** company_research › Researcher: Anthropic, no choice (the person's own default, MyClaude). */
const RESEARCHER: IUseAt = { agentKey: 'acme.company_research', nodeId: 'n4' };

/** company_research › Web search: Tavily, only the workspace has one. */
const WEB_SEARCH: IUseAt = { agentKey: 'acme.company_research', nodeId: 'n5' };

/** company_research › Write sheet: Google, needs sheets.edit that rod-gmail does not allow. */
const WRITE_SHEET: IUseAt = { agentKey: 'acme.company_research', nodeId: 'n11' };

/** trace_test › Embed: OpenAI, nothing anywhere. */
const EMBED: IUseAt = { agentKey: 'acme.trace_test', nodeId: 'n7' };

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
	fields: [
		{ name: 'host', path: 'host', title: 'Host', type: 'string' },
		{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
		{ name: 'user', path: 'user', title: 'User', type: 'string' },
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	] as ServiceProperty[],
};

/** The sample's types with PostgreSQL. */
const WITH_POSTGRES = [...TYPES, POSTGRES];

/** The sample's types with Qdrant as the server answers it: its collections a field, what a connection allows. */
const SCOPED_TYPES = TYPES.map((type) => (type.type === 'qdrant' ? { ...type, fields: [...type.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] } as ServiceProperty] } : type));

/** A database login with four optional secret fields, and a type requiring both of its two. */
const SECRET_TYPES: IConnectionType[] = [
	{
		type: 'pglogin',
		label: 'Database login',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string' },
			...['password', 'readPassword', 'sslkey', 'sslpassword'].map((name) => ({ name, path: name, title: name, type: 'string', secret: true })),
		],
	},
	{
		type: 'twokey',
		label: 'Two keys',
		fields: [
			{ name: 'url', path: 'url', title: 'URL', type: 'string' },
			{ name: 'apikey', path: 'apikey', title: 'Key', type: 'string', secret: true, required: true },
			{ name: 'signing', path: 'signing', title: 'Signing', type: 'string', secret: true, required: true },
		],
	},
] as IConnectionType[];

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The sample workspace for a caller, with its connections and caller changed.
 *
 * @param caller - Who is looking.
 * @param change - The connections kept (or added), and the caller's parts replaced.
 * @returns The stand-in.
 */
function sample(caller: keyof typeof CALLERS, change: { connections?: (seeded: IMemoryConnectionSeed[]) => IMemoryConnectionSeed[]; context?: Partial<IAgentConnectionsContext>; options?: Partial<IMemoryAgentConnectionsOptions> } = {}): MemoryAgentConnectionsApi {
	const seed = sampleFor(caller);
	return createMemoryAgentConnectionsApi({
		...seed,
		...(change.connections ? { connections: change.connections(CONNECTIONS) } : {}),
		context: { ...CALLERS[caller], ...change.context },
		...change.options,
	});
}

/**
 * One use as the stand-in answers it now.
 *
 * @param api - The stand-in.
 * @param at - The use.
 * @returns The use.
 */
async function useOf(api: MemoryAgentConnectionsApi, at: IUseAt): Promise<IUse> {
	const found = (await api.overview()).uses.find((use) => use.agentKey === at.agentKey && use.nodeId === at.nodeId);
	assert.ok(found, `no use ${at.agentKey} › ${at.nodeId}`);
	return found;
}

/**
 * The connection a use resolves to now, by id.
 *
 * @param api - The stand-in.
 * @param at - The use.
 * @returns Its id, or null when none resolves.
 */
async function usingOf(api: MemoryAgentConnectionsApi, at: IUseAt): Promise<string | null> {
	return (await useOf(api, at)).using?.connectionId ?? null;
}

/**
 * One listed connection, as the overview answers it.
 *
 * @param api - The stand-in.
 * @param id - The connection.
 * @returns It, or undefined when not listed.
 */
async function listed(api: MemoryAgentConnectionsApi, id: string): Promise<IConnection | undefined> {
	return (await api.overview()).connections.find((connection) => connection.id === id);
}

/**
 * Adds a second Anthropic connection of the person's own (not their default: they hold MyClaude).
 *
 * @param api - The stand-in.
 * @param name - Its name.
 * @returns It.
 */
function addOwnClaude(api: MemoryAgentConnectionsApi, name = 'work-claude'): Promise<IConnection> {
	return api.createConnection({ type: 'anthropic', level: { kind: 'user' }, name, fields: {}, secretFields: CLAUDE_KEY });
}

// =============================================================================
// THE LADDER
// =============================================================================

test('the ladder: the connection of their own chosen for the use, else their default, else the home team’s, else the workspace’s, else none', async () => {
	// Rung 2: no choice, their own default (MyClaude) though the team and the workspace have one too
	const api = sample('member');
	assert.equal(await usingOf(api, ANALYST), 'c1');

	// Rung 1: another connection of their own, chosen for this use, wins over their default
	const work = await addOwnClaude(api);
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, work.id);
	const chosen = await useOf(api, ANALYST);
	assert.equal(chosen.using?.connectionId, work.id);
	assert.equal(chosen.choice, work.id);
	assert.deepEqual(chosen.using, { connectionId: work.id, name: 'work-claude', level: { kind: 'user' }, ownerName: 'Rod' });

	// Rung 3: nothing of their own, the home team's default
	const noOwn = sample('member', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1') });
	assert.deepEqual((await useOf(noOwn, ANALYST)).using, { connectionId: 'c2', name: 'dev-claude', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development' });

	// Rung 4: nothing of their team's either, the workspace's
	const noTeam = sample('member', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1' && row.id !== 'c2') });
	assert.equal(await usingOf(noTeam, ANALYST), 'c3');

	// Rung 5: nothing anywhere: none, and nothing missing
	const nothing = sample('member', { connections: (seeded) => seeded.filter((row) => row.type !== 'anthropic') });
	const none = await useOf(nothing, ANALYST);
	assert.equal(none.using, null);
	assert.deepEqual(none.missing, []);
	assert.deepEqual(none.options, []);
});

test('the sample workspace resolves each service by the ladder: the team’s Qdrant, the workspace’s Tavily, no OpenAI', async () => {
	const api = sample('member');
	assert.equal(await usingOf(api, FILINGS), 'c5');
	assert.equal(await usingOf(api, WEB_SEARCH), 'c6');
	assert.equal(await usingOf(api, EMBED), null);
});

test('the team rung is the home team’s only: never another team’s, and none without a home team', async () => {
	// No home team: the team's default is passed over for the workspace's
	const homeless = sample('workspaceAdmin', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1'), context: { homeTeam: null } });
	assert.equal(await usingOf(homeless, ANALYST), 'c3');

	// Another team's default, even one the caller administers, is never theirs to resolve to
	const elsewhere = sample('workspaceAdmin', {
		connections: (seeded) => [...seeded.filter((row) => row.id !== 'c1' && row.id !== 'c2'), { id: 'ds1', name: 'ds-claude', type: 'anthropic', level: { kind: 'team', teamId: DS.id }, ownerName: DS.name, origin: '', fields: {}, secretsSet: ['apikey'], status: 'active' }],
		context: { teamsAdministered: [DEV, DS] },
	});
	assert.equal(await usingOf(elsewhere, ANALYST), 'c3');
});

// =============================================================================
// WHAT A USE MAY CHOOSE
// =============================================================================

test('the sample workspace sets no choice: the Researcher resolves to the person’s own default, as every Anthropic use does', async () => {
	const api = sample('member');
	const researcher = await useOf(api, RESEARCHER);
	assert.equal(researcher.choice, null);
	assert.equal(researcher.using?.connectionId, 'c1');
	assert.ok((await api.overview()).uses.every((use) => use.choice === null));
});

test('choosing one’s own default stores no choice, and null lets the ladder decide again', async () => {
	const api = sample('member');
	// Another of their own is stored, and wins over their default
	const work = await addOwnClaude(api);
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, work.id);
	assert.equal((await useOf(api, ANALYST)).choice, work.id);
	assert.equal(await usingOf(api, ANALYST), work.id);
	// Choosing MyClaude (their default) clears it: the ladder gives the same answer
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, 'c1');
	let analyst = await useOf(api, ANALYST);
	assert.equal(analyst.choice, null);
	assert.equal(analyst.using?.connectionId, 'c1');
	// Null clears a stored one
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, work.id);
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, null);
	analyst = await useOf(api, ANALYST);
	assert.equal(analyst.choice, null);
	assert.equal(analyst.using?.connectionId, 'c1');
});

test('a use takes only a connection of the person’s own, of its type: a team’s, the workspace’s or another type’s is refused and nothing changes', async () => {
	const api = sample('workspaceAdmin');
	// The team's and the workspace's (even for an admin of both), and their own Google sign-in for an Anthropic node
	await assert.rejects(api.setUse(ANALYST.agentKey, ANALYST.nodeId, 'c2'), /dev-claude cannot be chosen for this node: it takes a connection of your own, of its type/);
	await assert.rejects(api.setUse(ANALYST.agentKey, ANALYST.nodeId, 'c3'), /acme-claude cannot be chosen/);
	await assert.rejects(api.setUse(ANALYST.agentKey, ANALYST.nodeId, 'c4'), /rod-gmail cannot be chosen/);
	// No such connection, no such use
	await assert.rejects(api.setUse(ANALYST.agentKey, ANALYST.nodeId, 'no-such'), /No connection no-such/);
	await assert.rejects(api.setUse(ANALYST.agentKey, 'n99', null), /No node n99 in app:acme\.stockresearch\/main/);
	// Nothing was stored by any of them
	const analyst = await useOf(api, ANALYST);
	assert.equal(analyst.choice, null);
	assert.equal(analyst.using?.connectionId, 'c1');
});

test('a connection of the person’s own that a run cannot use is refused as a choice, and nothing changes', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes.';
	const api = sample('member', { connections: (seeded) => [...seeded, ownClaude('off', 'disabled'), ownClaude('signin', 'auth_required'), ownClaude('broken', 'active', { problem })] });
	for (const id of ['off', 'signin', 'broken']) await assert.rejects(api.setUse(ANALYST.agentKey, ANALYST.nodeId, id), new RegExp(`^Error: ${id} cannot be used now, so it cannot be chosen$`));
	const analyst = await useOf(api, ANALYST);
	assert.equal(analyst.choice, null);
	assert.equal(analyst.using?.connectionId, 'c1');
});

// =============================================================================
// THE PICKER
// =============================================================================

test('the picker lists the workspace’s, the team’s, then the person’s own; only the person’s own can be chosen', async () => {
	const api = sample('member');
	const work = await addOwnClaude(api);
	const lines = (await useOf(api, ANALYST)).options.map((option) => [option.connectionId, option.level.kind, option.selectable, option.isDefault, option.note]);
	// The person has their own: the team's and the workspace's say theirs is used
	assert.deepEqual(lines, [
		['c3', 'org', false, true, OWN_USED_NOTE],
		['c2', 'team', false, true, OWN_USED_NOTE],
		['c1', 'user', true, true, undefined],
		[work.id, 'user', true, false, undefined],
	]);
	assert.equal(OWN_USED_NOTE, 'your connection is used');
	// Each line names its connection as a use does
	const [workspace] = (await useOf(api, ANALYST)).options;
	assert.deepEqual([workspace.name, workspace.ownerName], ['acme-claude', 'acme']);
});

test('nothing of the person’s own while the team provides one: the team’s line is in use with no note, the workspace’s says the team’s is used', async () => {
	const api = sample('member', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1') });
	const analyst = await useOf(api, ANALYST);
	assert.equal(analyst.using?.connectionId, 'c2');
	assert.deepEqual(
		analyst.options.map((option) => [option.connectionId, option.selectable, option.note]),
		[
			['c3', false, TEAM_USED_NOTE],
			['c2', false, undefined],
		],
	);
	assert.equal(TEAM_USED_NOTE, 'team connection is used');
	// The sample's Filings: only the team has a Qdrant
	assert.deepEqual(
		(await useOf(api, FILINGS)).options.map((option) => [option.connectionId, option.selectable, option.note]),
		[['c5', false, undefined]],
	);
});

test('only the workspace provides one: its line is the one in use, with no note, and still cannot be chosen', async () => {
	const api = sample('member', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1' && row.id !== 'c2') });
	const analyst = await useOf(api, ANALYST);
	assert.equal(analyst.using?.connectionId, 'c3');
	assert.deepEqual(
		analyst.options.map((option) => [option.connectionId, option.selectable, option.note]),
		[['c3', false, undefined]],
	);
	// The sample's Web search: only the workspace has a Tavily
	assert.deepEqual(
		(await useOf(sample('member'), WEB_SEARCH)).options.map((option) => [option.connectionId, option.selectable, option.note]),
		[['c6', false, undefined]],
	);
	// A person with no home team and their own: the workspace's says theirs is used
	const homeless = sample('member', { context: { homeTeam: null } });
	assert.deepEqual(
		(await useOf(homeless, ANALYST)).options.map((option) => [option.connectionId, option.selectable, option.note]),
		[
			['c3', false, OWN_USED_NOTE],
			['c1', true, undefined],
		],
	);
});

test('a picker line says whether its caller may change the connection', async () => {
	const editable = async (caller: keyof typeof CALLERS): Promise<string[]> => (await useOf(sample(caller), ANALYST)).options.filter((option) => option.canEdit).map((option) => option.connectionId);
	assert.deepEqual(await editable('workspaceAdmin'), ['c3', 'c2', 'c1']);
	assert.deepEqual(await editable('teamAdmin'), ['c2', 'c1']);
	assert.deepEqual(await editable('member'), ['c1']);
});

// =============================================================================
// DEFAULTS
// =============================================================================

test('the first connection of a type at a level becomes its default; a later one does not', async () => {
	const api = sample('workspaceAdmin');
	// The person's first OpenAI key: their default, and Embed resolves to it
	const first = await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'my-openai', fields: {}, secretFields: { apikey: 'sk-first-0001' } });
	assert.equal(first.isDefault, true);
	assert.equal(await usingOf(api, EMBED), first.id);
	// A second: not the default, and Embed stays on the first
	const second = await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'my-openai-2', fields: {}, secretFields: { apikey: 'sk-second-0002' } });
	assert.equal(second.isDefault, false);
	assert.equal(await usingOf(api, EMBED), first.id);
	// The team's first and the workspace's first are each their level's default
	assert.equal((await api.createConnection({ type: 'openai', level: { kind: 'team', teamId: DEV.id }, name: 'team-openai', fields: {}, secretFields: { apikey: 'sk-team-0003' } })).isDefault, true);
	assert.equal((await api.createConnection({ type: 'openai', level: { kind: 'org' }, name: 'workspace-openai', fields: {}, secretFields: { apikey: 'sk-org-0004' } })).isDefault, true);
});

test('setDefault makes a connection its level’s default for its type, for whoever may change it', async () => {
	const api = sample('teamAdmin');
	const work = await addOwnClaude(api);
	await api.setDefault(work.id);
	// Every use of the type with no choice follows; the old default is no longer one
	assert.equal(await usingOf(api, ANALYST), work.id);
	assert.equal((await listed(api, work.id))?.isDefault, true);
	assert.equal((await listed(api, 'c1'))?.isDefault, false);

	// A team admin moves the team's default: a person with nothing of their own follows it
	const noOwn = sample('teamAdmin', { connections: (seeded) => seeded.filter((row) => row.id !== 'c1') });
	const team = await noOwn.createConnection({ type: 'anthropic', level: { kind: 'team', teamId: DEV.id }, name: 'dev-claude-2', fields: {}, secretFields: CLAUDE_KEY });
	assert.equal(team.isDefault, false);
	assert.equal(await usingOf(noOwn, ANALYST), 'c2');
	await noOwn.setDefault(team.id);
	assert.equal(await usingOf(noOwn, ANALYST), team.id);

	// The workspace's is not theirs to change; nor is any level a member does not write
	await assert.rejects(api.setDefault('c3'), /Only a workspace admin changes the workspace connections/);
	await assert.rejects(sample('member').setDefault('c2'), /Only a team admin changes the team connections/);
	await assert.rejects(api.setDefault('no-such'), /No connection no-such/);
});

test('deleting a default passes it to the level’s next connection of the type; the last one leaves the level with none', async () => {
	const api = sample('member');
	const work = await addOwnClaude(api);
	await api.deleteConnection('c1');
	// The next of their own is the default now, and the uses follow it
	assert.equal((await listed(api, work.id))?.isDefault, true);
	assert.equal(await usingOf(api, ANALYST), work.id);
	// Their last gone: the ladder falls to the team's
	await api.deleteConnection(work.id);
	assert.equal(await usingOf(api, ANALYST), 'c2');
	// A new one is the first again: the default
	assert.equal((await addOwnClaude(api, 'new-claude')).isDefault, true);
});

/**
 * A connection of the person's own (Anthropic), as seeded.
 *
 * @param id - Its id, and its name.
 * @param status - Whether it is active.
 * @param extra - Its other parts.
 * @returns The seed.
 */
function ownClaude(id: string, status: IMemoryConnectionSeed['status'], extra: Partial<IMemoryConnectionSeed> = {}): IMemoryConnectionSeed {
	return { id, name: id, type: 'anthropic', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: {}, secretsSet: ['apikey'], status, ...extra };
}

/**
 * The person's own Anthropic connections that are their default.
 *
 * @param api - The stand-in.
 * @returns Their ids.
 */
async function ownDefaults(api: MemoryAgentConnectionsApi): Promise<string[]> {
	return (await api.overview()).connections.filter((connection) => connection.level.kind === 'user' && connection.type === 'anthropic' && connection.isDefault).map((connection) => connection.id);
}

test('with no default set, a level’s default is its oldest connection a run can use; with none usable it has none', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes.';
	// A disabled one and one with a problem are older: the oldest usable one is the default, and the uses resolve to it
	const usableLater = sample('member', { connections: (seeded) => [ownClaude('off', 'disabled'), ownClaude('broken', 'active', { problem }), ownClaude('on', 'active'), ...seeded.filter((row) => row.id !== 'c1')] });
	assert.deepEqual(await ownDefaults(usableLater), ['on']);
	assert.equal(await usingOf(usableLater, ANALYST), 'on');

	// None usable: the level has no default at all, and the ladder moves on to the team's
	const noneUsable = sample('member', { connections: (seeded) => [ownClaude('off', 'disabled'), ownClaude('signin', 'auth_required'), ...seeded.filter((row) => row.id !== 'c1')] });
	assert.deepEqual(await ownDefaults(noneUsable), []);
	assert.equal(await usingOf(noneUsable, ANALYST), 'c2');
});

test('a default set explicitly wins over the oldest while a run can use it; unusable, it is passed over for the oldest usable one', async () => {
	// Two of their own, the newer one set as the default; the stand-in changes no status, so the two states are seeded
	const seeded = (status: IMemoryConnectionSeed['status']) => sample('member', { connections: (rows) => [ownClaude('older', 'active'), ownClaude('named', status), ...rows.filter((row) => row.id !== 'c1')], options: { defaults: ['named'] } });
	const usable = seeded('active');
	assert.deepEqual(await ownDefaults(usable), ['named']);
	assert.equal(await usingOf(usable, ANALYST), 'named');
	// The one set disabled: the oldest usable is the default; usable again (the first state), it is back
	const disabled = seeded('disabled');
	assert.deepEqual(await ownDefaults(disabled), ['older']);
	assert.equal(await usingOf(disabled, ANALYST), 'older');
	assert.equal((await listed(disabled, 'named'))?.isDefault, false);
});

test('a disabled default of the person’s own, with another of their own active, resolves to the active one: the team’s line then says theirs is used', async () => {
	// MyClaude set as the default, then disabled; another of their own active
	const api = sample('member', { connections: (seeded) => [...seeded.map((row) => (row.id === 'c1' ? { ...row, status: 'disabled' as const } : row)), ownClaude('on', 'active')], options: { defaults: ['c1'] } });
	const analyst = await useOf(api, ANALYST);
	assert.equal(analyst.using?.connectionId, 'on');
	assert.deepEqual(
		analyst.options.map((option) => [option.connectionId, option.selectable, option.isDefault, option.note]),
		[
			['c3', false, true, OWN_USED_NOTE],
			['c2', false, true, OWN_USED_NOTE],
			['on', true, true, undefined],
		],
	);

	// With no usable one of their own, the team's is the one used: its line has no note, the workspace's names the team's
	const none = sample('member', { connections: (seeded) => seeded.map((row) => (row.id === 'c1' ? { ...row, status: 'disabled' as const } : row)), options: { defaults: ['c1'] } });
	const fallen = await useOf(none, ANALYST);
	assert.equal(fallen.using?.connectionId, 'c2');
	assert.deepEqual(
		fallen.options.map((option) => [option.connectionId, option.note]),
		[
			['c3', TEAM_USED_NOTE],
			['c2', undefined],
		],
	);
});

test('isDefault follows which connection a run can use: the older one while it is active, the newer while it is not', async () => {
	// The stand-in changes no status, so each state is seeded
	const state = (olderStatus: IMemoryConnectionSeed['status']) => sample('member', { connections: (seeded) => [ownClaude('a', olderStatus), ownClaude('b', 'active'), ...seeded.filter((row) => row.id !== 'c1')] });
	const both = state('active');
	assert.deepEqual([(await listed(both, 'a'))?.isDefault, (await listed(both, 'b'))?.isDefault], [true, false]);
	const disabled = state('disabled');
	assert.deepEqual([(await listed(disabled, 'a'))?.isDefault, (await listed(disabled, 'b'))?.isDefault], [false, true]);
	const signIn = state('auth_required');
	assert.deepEqual([(await listed(signIn, 'a'))?.isDefault, (await listed(signIn, 'b'))?.isDefault], [false, true]);
});

test('deleting a default leaves the oldest usable sibling the default; with only an unusable one left, the level has none', async () => {
	// MyClaude (the oldest), then a disabled sibling, then a usable one
	const api = sample('member', { connections: (seeded) => [...seeded, ownClaude('off', 'disabled'), ownClaude('on', 'active')] });
	assert.deepEqual(await ownDefaults(api), ['c1']);
	await api.deleteConnection('c1');
	// The usable one, though the disabled one is older; the uses follow it
	assert.deepEqual(await ownDefaults(api), ['on']);
	assert.equal((await listed(api, 'off'))?.isDefault, false);
	assert.equal(await usingOf(api, ANALYST), 'on');

	// Only the disabled one left: no default, and the uses fall to the team's
	await api.deleteConnection('on');
	assert.deepEqual(await ownDefaults(api), []);
	assert.equal(await usingOf(api, ANALYST), 'c2');
});

test('deleting a default that was set explicitly drops it: the oldest usable connection is the default again', async () => {
	const api = sample('member');
	const work = await addOwnClaude(api);
	await api.setDefault(work.id);
	assert.deepEqual(await ownDefaults(api), [work.id]);
	await api.deleteConnection(work.id);
	assert.deepEqual(await ownDefaults(api), ['c1']);
	// A new one is not the default: nothing was stored for it, and MyClaude is older
	assert.equal((await addOwnClaude(api, 'newer-claude')).isDefault, false);
});

test('deleting a chosen connection sends every use that chose it back to the ladder', async () => {
	const api = sample('member');
	const work = await addOwnClaude(api);
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, work.id);
	await api.setUse(RESEARCHER.agentKey, RESEARCHER.nodeId, work.id);
	await api.deleteConnection(work.id);
	for (const at of [ANALYST, RESEARCHER]) {
		const use = await useOf(api, at);
		assert.equal(use.choice, null);
		assert.equal(use.using?.connectionId, 'c1');
	}
});

// =============================================================================
// A CONNECTION THAT CANNOT BE USED
// =============================================================================

test('a connection that cannot be used (disabled, needing a sign-in, or with a problem) is skipped at every rung', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const off = (ids: Record<string, Partial<IMemoryConnectionSeed>>) => sample('member', { connections: (seeded) => seeded.map((row) => (ids[row.id] ? { ...row, ...ids[row.id] } : row)) });

	// Their own default disabled, or with a problem: the team's
	assert.equal(await usingOf(off({ c1: { status: 'disabled' } }), ANALYST), 'c2');
	assert.equal(await usingOf(off({ c1: { problem } }), ANALYST), 'c2');
	// The team's needing a sign-in too: the workspace's, the one line listed (in use, so no note, and never chosen)
	const teamOff = off({ c1: { status: 'disabled' }, c2: { status: 'auth_required' } });
	const analyst = await useOf(teamOff, ANALYST);
	assert.equal(analyst.using?.connectionId, 'c3');
	assert.deepEqual(
		analyst.options.map((option) => [option.connectionId, option.selectable, option.note]),
		[['c3', false, undefined]],
	);
	// Every rung unusable: none
	assert.equal(await usingOf(off({ c1: { status: 'disabled' }, c2: { problem }, c3: { status: 'auth_required' } }), ANALYST), null);

	// A connection of their own chosen for the use (stored while it could be used), now disabled, is passed over for their default
	const api = sample('member', {
		connections: (seeded) => [...seeded, ownClaude('own2', 'disabled')],
		options: { uses: USES.map((use) => (use.nodeId === ANALYST.nodeId ? { ...use, choice: 'own2' } : use)) },
	});
	const passed = await useOf(api, ANALYST);
	assert.equal(passed.choice, 'own2');
	assert.equal(passed.using?.connectionId, 'c1');
	assert.equal(passed.options.some((option) => option.connectionId === 'own2'), false);
});

// =============================================================================
// SCOPES
// =============================================================================

test('a use lists the scopes its connection does not allow, and Allow clears them', async () => {
	const api = sample('member');
	const sheet = await useOf(api, WRITE_SHEET);
	assert.equal(sheet.using?.connectionId, 'c4');
	assert.deepEqual(sheet.missing, ['sheets.edit']);
	// The uses rod-gmail allows are missing nothing
	assert.deepEqual((await useOf(api, { agentKey: 'app:acme.stockresearch/main', nodeId: 'n8' })).missing, []);

	// Allowed: nothing missing, and what it allowed before stays
	const allowed = await api.allowAccess('c4', ['sheets.edit']);
	assert.deepEqual(allowed.grants, ['gmail.send', 'gmail.read', 'sheets.edit']);
	assert.deepEqual((await useOf(api, WRITE_SHEET)).missing, []);
	// A sign-in's grant is not a field: its fields are untouched
	assert.deepEqual(allowed.fields, { authType: 'user' });
	// Allow on a connection the caller may not change is refused
	await assert.rejects(api.allowAccess('c5', ['docs']), /Only a team admin changes the team connections/);
});

test('the scopes field and what a connection allows stay one list', async () => {
	const api = sample('workspaceAdmin', { options: { types: SCOPED_TYPES } });
	// A create that lists scopes allows exactly them; an empty list allows none; none listed is unscoped
	const scoped = await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'docs-vectors', fields: { url: 'https://q:6333', scopes: ['docs'] }, secretFields: QDRANT_KEY });
	assert.deepEqual(scoped.grants, ['docs']);
	assert.deepEqual((await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'none-vectors', fields: { ...QDRANT_FIELDS, scopes: [] }, secretFields: QDRANT_KEY })).grants, []);
	assert.equal((await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'open-vectors', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY })).grants, undefined);
	// An update that lists scopes replaces both; one that lists none keeps both
	const replaced = await api.updateConnection(scoped.id, { fields: { url: 'https://q:6333', scopes: ['docs', 'tickets'] } });
	assert.deepEqual([replaced.grants, replaced.fields.scopes], [['docs', 'tickets'], ['docs', 'tickets']]);
	const kept = await api.updateConnection(scoped.id, { fields: { url: 'https://r:6333' } });
	assert.deepEqual([kept.grants, kept.fields], [['docs', 'tickets'], { url: 'https://r:6333', scopes: ['docs', 'tickets'] }]);
	// Allow widens both
	const allowed = await api.allowAccess(scoped.id, ['invoices']);
	assert.deepEqual([allowed.grants, allowed.fields.scopes], [['docs', 'tickets', 'invoices'], ['docs', 'tickets', 'invoices']]);
});

test('a form save with what it loaded keeps a scope allowed since and drops only its own removal (R254)', async () => {
	const api = sample('workspaceAdmin', { options: { types: SCOPED_TYPES } });
	const scoped = await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'docs-vectors', fields: { url: 'https://q:6333', scopes: ['docs', 'payroll'] }, secretFields: QDRANT_KEY });
	// The form loaded docs and payroll; a run's allow adds invoices after that
	await api.allowAccess(scoped.id, ['invoices']);
	// The form saves docs and reports: payroll removed, reports added; invoices stays
	const saved = await api.updateConnection(scoped.id, { fields: { url: 'https://q:6333', scopes: ['docs', 'reports'] }, scopesLoaded: ['docs', 'payroll'] });
	assert.deepEqual([saved.grants, saved.fields.scopes], [['docs', 'invoices', 'reports'], ['docs', 'invoices', 'reports']]);
});

// =============================================================================
// VISIBILITY, LEVELS AND COUNTS
// =============================================================================

test('the caller sees their own, their home team’s and the workspace’s connections, never another team’s', async () => {
	const otherTeam: IMemoryConnectionSeed = { id: 'ds1', name: 'ds-vectors', type: 'qdrant', level: { kind: 'team', teamId: DS.id }, ownerName: DS.name, origin: '', fields: { url: 'https://qdrant.ds.io:6333' }, secretsSet: ['apikey'], status: 'active' };
	const ids = async (caller: keyof typeof CALLERS, context: Partial<IAgentConnectionsContext> = {}): Promise<string[]> => (await sample(caller, { connections: (seeded) => [...seeded, otherTeam], context }).overview()).connections.map((connection) => connection.id).sort();
	assert.deepEqual(await ids('member'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6']);
	assert.deepEqual(await ids('teamAdmin'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6']);
	// A workspace admin who administers Data Science too: still not listed (it is not their home team)
	assert.deepEqual(await ids('workspaceAdmin', { teamsAdministered: [DEV, DS] }), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6']);
	// Without a home team: their own and the workspace's
	assert.deepEqual(await ids('member', { homeTeam: null }), ['c1', 'c3', 'c4', 'c6']);
});

test('a level is written only by whoever may write it: the person their own, a team its admins, the workspace its admins', async () => {
	const add = (api: MemoryAgentConnectionsApi, level: IConnection['level'], name: string) => api.createConnection({ type: 'qdrant', level, name, fields: QDRANT_FIELDS, secretFields: QDRANT_KEY });
	const team = { kind: 'team' as const, teamId: DEV.id };

	// A member: their own only, to add, change or delete
	const member = sample('member');
	assert.equal((await add(member, { kind: 'user' }, 'mine')).ownerName, 'Rod');
	await assert.rejects(add(member, team, 'teams'), /Only a team admin changes the team connections/);
	await assert.rejects(add(member, { kind: 'org' }, 'orgs'), /Only a workspace admin changes the workspace connections/);
	await assert.rejects(member.updateConnection('c5', { name: 'renamed' }), /Only a team admin/);
	await assert.rejects(member.deleteConnection('c3'), /Only a workspace admin/);

	// A team admin: their team too, never another team or the workspace
	const teamAdmin = sample('teamAdmin');
	assert.equal((await add(teamAdmin, team, 'team-two')).ownerName, 'Development');
	await assert.rejects(add(teamAdmin, { kind: 'team', teamId: DS.id }, 'elsewhere'), /Only a team admin/);
	await assert.rejects(add(teamAdmin, { kind: 'org' }, 'orgs'), /Only a workspace admin/);

	// A workspace admin: the workspace too
	assert.equal((await add(sample('workspaceAdmin'), { kind: 'org' }, 'org-vectors')).ownerName, 'acme');
	// Nothing refused was added
	assert.equal((await member.overview()).connections.some((connection) => ['teams', 'orgs'].includes(connection.name)), false);
});

test('each listed connection says whether its caller may change it', async () => {
	const editable = async (caller: keyof typeof CALLERS): Promise<string[]> => (await sample(caller).overview()).connections.filter((connection) => connection.canEdit).map((connection) => connection.id).sort();
	assert.deepEqual(await editable('workspaceAdmin'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6']);
	assert.deepEqual(await editable('teamAdmin'), ['c1', 'c2', 'c4', 'c5']);
	assert.deepEqual(await editable('member'), ['c1', 'c4']);
});

test('usedBy counts the caller’s uses that resolve to a connection, and isDefault marks each level’s default', async () => {
	const api = sample('member');
	const counts = async (): Promise<Record<string, [number | undefined, boolean | undefined]>> => Object.fromEntries((await api.overview()).connections.map((connection) => [connection.id, [connection.usedBy, connection.isDefault]]));
	// MyClaude: every Anthropic use (Analyst, the Researcher, both Summarize, the Anthropic agent); the team's and the
	// workspace's Anthropic none; rod-gmail: three Google uses
	assert.deepEqual(await counts(), { c1: [5, true], c2: [0, true], c3: [0, true], c4: [3, true], c5: [1, true], c6: [1, true] });

	// A use moved to another of their own moves its count
	const work = await addOwnClaude(api);
	await api.setUse(ANALYST.agentKey, ANALYST.nodeId, work.id);
	const after = await counts();
	assert.deepEqual(after.c1, [4, true]);
	assert.deepEqual(after[work.id], [1, false]);
});

// =============================================================================
// CREATE, UPDATE, DELETE, GET, TEST AND SECRETS
// =============================================================================

test('a created connection keeps its secrets apart, with only their paths and a hint', async () => {
	const api = sample('teamAdmin');
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, name: 'dev-vectors', fields: { url: 'https://q:6333' }, secretFields: { apikey: 'secret-abcd' } });
	assert.equal(created.ownerName, 'Development');
	assert.equal(created.origin, '');
	assert.deepEqual(created.secretsSet, ['apikey']);
	assert.equal(created.secretHint, 'abcd');
	assert.equal(JSON.stringify(created).includes('secret-abcd'), false);
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'secret-abcd' });
	// The overview never carries a secret, seeded or added
	const overview = JSON.stringify(await api.overview());
	assert.equal(overview.includes('secret-abcd'), false);
	assert.equal(overview.includes('sample-key'), false);
	// A name the keyring would refuse is refused here too
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'bad name', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /letters, digits/);
});

test('a created connection takes a fresh id, never a seeded one', async () => {
	const api = sample('member', { connections: (seeded) => [...seeded, { id: 'conn-1', name: 'seeded', type: 'tavily', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: {}, secretsSet: [], status: 'active' }] });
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
	assert.equal((await api.overview()).connections.some((connection) => connection.name === 'vectors'), false);
	// Well formed, it is added
	assert.equal((await create(QDRANT_FIELDS, QDRANT_KEY)).name, 'vectors');
});

test('a create is checked before its level: a bad argument is refused as such even at a level the caller may not write', async () => {
	const api = sample('member');
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'bad name', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /letters, digits/);
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'w', fields: {}, secretFields: QDRANT_KEY }), /needs url in fields/);
});

test('a connection of a type whose secret is optional may hold none, as the server keeps {}', async () => {
	const api = sample('workspaceAdmin', { options: { types: WITH_POSTGRES } });
	// Created with no secret field: kept with none, and no hint
	const keyless = await api.createConnection({ type: 'postgres', level: { kind: 'user' }, name: 'local-db', fields: { host: 'localhost' }, secretFields: {} });
	assert.deepEqual(keyless.secretsSet, []);
	assert.equal(keyless.secretHint, undefined);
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
	// The form's own create for Google's user sign-in: the grant goes among the secret fields
	const input = buildConnectionCreate('google', { kind: 'user' }, 'mine', google.fields!, { authType: 'user', user: { userAuth: 'grant-token' } });
	assert.deepEqual(input.secretFields, { 'user.userAuth': 'grant-token' });
	const created = await api.createConnection(input);
	assert.deepEqual(created.secretsSet, ['user.userAuth']);
	assert.deepEqual(api.secretsOf(created.id), { 'user.userAuth': 'grant-token' });
	// Sent in the clear instead, it is no plain field of the type
	await assert.rejects(api.createConnection({ ...input, name: 'mine-2', fields: { authType: 'user', 'user.userAuth': 'grant-token' }, secretFields: { 'user.userAuth': 'x' } }), /cannot be both a secret field and a field/);
	await assert.rejects(api.createConnection({ type: 'google', level: { kind: 'user' }, name: 'mine-3', fields: { authType: 'user', 'user.userAuth': 'grant-token' }, secretFields: { 'service.adminEmail': 'a@b.c' } }), /fields names user\.userAuth: no field of a google connection/);
});

test('changing a database password keeps its read password and client key', async () => {
	const api = sample('member', { options: { types: [...TYPES, ...SECRET_TYPES] } });
	const held = { password: 'pw-1111', readPassword: 'read-2222', sslkey: 'key-3333', sslpassword: 'kp-4444' };
	const created = await api.createConnection({ type: 'pglogin', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: held });
	// The form sends only the field typed: the others stay held
	const updated = await api.updateConnection(created.id, { secretFields: { password: 'pw-5555' } });
	assert.deepEqual(api.secretsOf(created.id), { ...held, password: 'pw-5555' });
	assert.deepEqual([...updated.secretsSet].sort(), ['password', 'readPassword', 'sslkey', 'sslpassword']);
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
	assert.equal(updated.secretHint, '3333');
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-3333' });
	// Nothing to change, an undeclared secret beside a declared one, an undeclared one, a required field left out: refused, nothing changed
	await assert.rejects(api.updateConnection(created.id, {}), /update changes at least one of/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { password: 'a', token: 'b' } }), /secretFields names token: no secret field of a postgres connection/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { token: 'tk-2222' } }), /no secret field of a postgres connection/);
	await assert.rejects(api.updateConnection('c5', { fields: {} }), /A qdrant connection needs url in fields/);
	// A field may not become what the kept secret already is
	await assert.rejects(api.updateConnection(created.id, { fields: { host: 'h', password: 'x' } }), /no field of a postgres connection|cannot be both/);
	await assert.rejects(api.updateConnection(created.id, { name: 'bad name' }), /letters, digits/);
	await assert.rejects(api.updateConnection('no-such', { name: 'x' }), /No connection no-such/);
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-3333' });
	assert.equal((await listed(api, 'c5'))?.fields.url, 'https://qdrant.dev.acme.io:6333');
});

test('tests: a saved one passes by default and records its last test; one not added yet has none; a host’s test runs for both', async () => {
	const api = sample('member');
	assert.equal((await api.testConnection({ connectionId: 'c1' })).ok, true);
	assert.equal((await listed(api, 'c1'))?.lastTest?.ok, true);
	assert.equal((await api.testConnection({ connectionId: 'no-such' })).ok, false);
	const draft = await api.testConnection({ input: { type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} } });
	assert.equal(draft.available, false);

	// A host's test sees the saved connection (never its secret) and the unsaved input
	const seen: string[] = [];
	const hosted = sample('member', { options: { test: (target) => (seen.push('id' in target ? `saved ${target.id} ${JSON.stringify(target).includes('sample-key')}` : `input ${target.name}`), { ok: false, message: 'refused' }) } });
	assert.deepEqual(await hosted.testConnection({ connectionId: 'c1' }), { ok: false, message: 'refused' });
	const last = (await listed(hosted, 'c1'))?.lastTest;
	assert.deepEqual([last?.ok, last?.message], [false, 'refused']);
	await hosted.testConnection({ input: { type: 'tavily', level: { kind: 'user' }, name: 'draft', fields: {}, secretFields: { apikey: 'tv-0001' } } });
	assert.deepEqual(seen, ['saved c1 false', 'input draft']);
});

test('a held optional secret is removed by name, the others kept, and get says which are held', async () => {
	const api = sample('member', { options: { types: [...TYPES, ...SECRET_TYPES] } });
	const held = { password: 'pw-1111', readPassword: 'read-2222', sslkey: 'key-3333', sslpassword: 'kp-4444' };
	const created = await api.createConnection({ type: 'pglogin', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: held });
	assert.deepEqual((await api.getConnection!(created.id)).secretFieldsHeld, ['password', 'readPassword', 'sslkey', 'sslpassword']);

	// Removed with another set in the same edit; one not held removes nothing
	await api.updateConnection(created.id, { secretFields: { password: 'pw-5555' }, clearSecretFields: ['readPassword', 'sslkey'] });
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-5555', sslpassword: 'kp-4444' });
	await api.updateConnection(created.id, { clearSecretFields: ['readPassword'] });
	const read = await api.getConnection!(created.id);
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
	const off: IMemoryConnectionSeed = { id: 'c-off', name: 'off-db', type: 'postgres', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: { host: 'h' }, secretsSet: ['password'], status: 'disabled', secrets: { password: 'pw-1111' } };
	const unseen: IMemoryConnectionSeed = { id: 'ds1', name: 'ds-vectors', type: 'qdrant', level: { kind: 'team', teamId: DS.id }, ownerName: DS.name, origin: '', fields: { url: 'https://qdrant.ds.io:6333' }, secretsSet: ['apikey'], status: 'active' };
	const api = sample('member', { connections: (seeded) => [...seeded, off, unseen], options: { types: WITH_POSTGRES } });
	// Unknown, and another team's the caller cannot see: one answer
	await assert.rejects(api.getConnection!('no-such-row'), /No credential with that id is yours to use/);
	await assert.rejects(api.getConnection!('ds1'), /No credential with that id is yours to use/);
	// Disabled: which secret fields it holds is not known, and never read as none
	const read = await api.getConnection!('c-off');
	assert.equal(read.heldUnknown, true);
	assert.equal(read.secretFieldsHeld, undefined);
	assert.match(read.heldUnknownReason ?? '', /enable it to see which secret fields it holds/);
	// Active: the ones it holds, by name
	assert.deepEqual((await api.getConnection!('c5')).secretFieldsHeld, ['apikey']);
	// A listing says nothing of what is held
	assert.equal((await listed(api, 'c-off'))?.secretFieldsHeld, undefined);
});

test('a connection seeded with a problem is listed with it until it is deleted', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const api = sample('teamAdmin', { connections: (seeded) => seeded.map((row) => (row.id === 'c5' ? { ...row, problem } : row)) });
	assert.equal((await listed(api, 'c5'))?.problem, problem);
	// The use it would serve resolves to nothing while it has one
	assert.equal(await usingOf(api, FILINGS), null);
	// A rename keeps it: only the server says when it is cleared
	await api.updateConnection('c5', { name: 'old-vectors' });
	assert.equal((await listed(api, 'c5'))?.problem, problem);
	// Deleted, it is gone
	await api.deleteConnection('c5');
	assert.equal(await listed(api, 'c5'), undefined);
});

test('what the overview answers is a copy: changing it changes nothing held', async () => {
	const api = sample('member');
	const first = await api.overview();
	first.connections[0].name = 'changed';
	first.uses[0].scopes.push('changed');
	first.ctx.user.name = 'changed';
	const again = await api.overview();
	assert.equal(again.connections[0].name, 'MyClaude');
	assert.deepEqual(again.uses[0].scopes, []);
	assert.equal(again.ctx.user.name, 'Rod');
});
