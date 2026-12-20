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
 * node:test suite for the Agent Connections view-model (view.ts): what a use
 * needs from the person and the nav's count, how the uses group (by service,
 * or by app and agent) and in what order, the uses that need attention, the
 * words on a row, its button and its picker lines, and the add form's
 * levels, owner words, verb, suggested name and note. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { IConnection, IUse, IUseOption, IUsing } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { CALLERS, DEV, TYPES, sampleFor } from './sampleWorkspace';
import {
	ATTENTION_HEADING,
	NOT_ALLOWED_WORDS,
	NO_CONNECTION_WORDS,
	VIEW_MODES,
	addLevelLabel,
	addLevels,
	addNote,
	addVerb,
	attentionCount,
	attentionGroups,
	groupUses,
	keyForUse,
	listWords,
	optionInUse,
	optionNote,
	ownerWords,
	stateOfUse,
	suggestedName,
	typeLabelOf,
	usingLabel,
} from './view';

// =============================================================================
// FIXTURES
// =============================================================================

/**
 * Every use of the sample workspace, resolved for a member.
 *
 * @returns The uses.
 */
async function sampleUses(): Promise<IUse[]> {
	return (await createMemoryAgentConnectionsApi(sampleFor('member')).overview()).uses;
}

/** What a use resolves to: the person's MyClaude. */
const MINE: IUsing = { connectionId: 'c1', name: 'MyClaude', level: { kind: 'user' }, ownerName: 'Rod' };

/** The team's connection, and the workspace's. */
const TEAMS: IUsing = { connectionId: 'c2', name: 'dev-claude', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development' };
const WORKSPACE: IUsing = { connectionId: 'c3', name: 'acme-claude', level: { kind: 'org' }, ownerName: 'acme' };

/**
 * A use, its parts given.
 *
 * @param parts - What differs from an Anthropic use resolving to MyClaude.
 * @returns The use.
 */
function use(parts: Partial<IUse>): IUse {
	return { agentKey: 'acme.a', agentName: 'a', kind: 'agent', nodeId: 'n1', nodeTitle: 'Node', type: 'anthropic', scopes: [], using: MINE, missing: [], choice: null, options: [], ...parts };
}

/**
 * A picker line.
 *
 * @param using - Its connection.
 * @param parts - Its other parts.
 * @returns The line.
 */
function option(using: IUsing, parts: Partial<IUseOption> = {}): IUseOption {
	return { ...using, selectable: true, isDefault: false, canEdit: true, ...parts };
}

/**
 * A listed connection.
 *
 * @param parts - Its parts.
 * @returns The connection.
 */
function connection(parts: Partial<IConnection> & Pick<IConnection, 'name' | 'type' | 'level'>): IConnection {
	return { id: parts.name, ownerName: 'Rod', origin: '', fields: {}, secretsSet: [], status: 'active', canEdit: true, ...parts };
}

// =============================================================================
// USES
// =============================================================================

test('a use’s key names its app or agent and its node, never two uses alike', () => {
	assert.equal(keyForUse({ agentKey: 'acme.a', nodeId: 'n1' }), 'acme.a\nn1');
	assert.notEqual(keyForUse({ agentKey: 'a', nodeId: 'b/c' }), keyForUse({ agentKey: 'a/b', nodeId: 'c' }));
});

test('a use needs Setup with nothing to use, Allow with a scope missing, else nothing', () => {
	assert.equal(stateOfUse(use({ using: null })), 'setup');
	assert.equal(stateOfUse(use({ missing: ['sheets.edit'] })), 'allow');
	assert.equal(stateOfUse(use({})), 'ok');
});

test('the nav’s count is the uses needing the person: the sample workspace’s Embed and Write sheet', async () => {
	const uses = await sampleUses();
	assert.equal(attentionCount(uses), 2);
	assert.deepEqual(
		uses.filter((candidate) => stateOfUse(candidate) !== 'ok').map((candidate) => [candidate.nodeTitle, stateOfUse(candidate)]),
		[
			['Write sheet', 'allow'],
			['Embed', 'setup'],
		],
	);
	assert.equal(attentionCount([]), 0);
	assert.equal(attentionCount([use({})]), 0);
});

test('a type is named by the server’s label, else its own name capitalised', () => {
	assert.equal(typeLabelOf('anthropic', TYPES), 'Anthropic');
	assert.equal(typeLabelOf('openai', TYPES), 'OpenAI');
	assert.equal(typeLabelOf('slack', TYPES), 'Slack');
	assert.equal(typeLabelOf('slack', []), 'Slack');
});

test('names are listed as a sentence lists them', () => {
	assert.equal(listWords([]), '');
	assert.equal(listWords(['a']), 'a');
	assert.equal(listWords(['a', 'b']), 'a and b');
	assert.equal(listWords(['a', 'b', 'c']), 'a, b and c');
});

// =============================================================================
// GROUPS
// =============================================================================

test('by service: a group per service by label, each with its apps and agents in order and a line naming them', async () => {
	const groups = groupUses(await sampleUses(), 'service', TYPES);
	assert.deepEqual(
		groups.map((group) => [group.key, group.title, group.kind, group.summary]),
		[
			['service:anthropic', 'Anthropic', undefined, 'Anthropic, company_research, Mail Digest, Stock Research and trace_test'],
			['service:google', 'Google', undefined, 'company_research, Mail Digest and Stock Research'],
			['service:openai', 'OpenAI', undefined, 'trace_test'],
			['service:qdrant', 'Qdrant', undefined, 'Stock Research'],
			['service:tavily', 'Tavily', undefined, 'company_research'],
		],
	);
	// Each group's uses: by app or agent, then by node
	assert.deepEqual(
		groups[0].uses.map((candidate) => `${candidate.agentName} › ${candidate.nodeTitle}`),
		['Anthropic › Anthropic', 'company_research › Researcher', 'Mail Digest › Summarize', 'Stock Research › Analyst', 'trace_test › Summarize'],
	);
	assert.deepEqual(
		groups[1].uses.map((candidate) => candidate.nodeTitle),
		['Write sheet', 'Read inbox', 'Email report'],
	);
});

test('by app or agent: a group per app or agent by name, with its kind, its services in order and a line naming them', async () => {
	const groups = groupUses(await sampleUses(), 'app', TYPES);
	assert.deepEqual(
		groups.map((group) => [group.key, group.title, group.kind, group.summary]),
		[
			['app:acme.anthropic', 'Anthropic', 'agent', 'Anthropic'],
			['app:acme.company_research', 'company_research', 'agent', 'Anthropic, Google and Tavily'],
			['app:app:acme.maildigest/main', 'Mail Digest', 'app', 'Anthropic and Google'],
			['app:app:acme.stockresearch/main', 'Stock Research', 'app', 'Anthropic, Google and Qdrant'],
			['app:acme.trace_test', 'trace_test', 'agent', 'Anthropic and OpenAI'],
		],
	);
	// Each group's uses: by service, then by node
	assert.deepEqual(
		groups[3].uses.map((candidate) => candidate.nodeTitle),
		['Analyst', 'Email report', 'Filings'],
	);
});

test('the order ignores case, a tie goes by node, and a service named twice is named once', () => {
	const uses = [use({ agentName: 'beta', nodeTitle: 'b' }), use({ agentName: 'Alpha', nodeTitle: 'z' }), use({ agentName: 'alpha', nodeTitle: 'a', agentKey: 'acme.alpha' }), use({ agentName: 'beta', nodeTitle: 'A', nodeId: 'n2' })];
	const [group] = groupUses(uses, 'service', TYPES);
	assert.deepEqual(
		group.uses.map((candidate) => `${candidate.agentName} ${candidate.nodeTitle}`),
		['alpha a', 'Alpha z', 'beta A', 'beta b'],
	);
	assert.equal(group.summary, 'alpha, Alpha and beta');

	// By app: one app with two Anthropic nodes and a service the server does not serve
	const app = groupUses([use({ nodeTitle: 'Second' }), use({ nodeTitle: 'first', nodeId: 'n2' }), use({ type: 'slack', nodeId: 'n3', nodeTitle: 'Post' })], 'app', TYPES);
	assert.equal(app.length, 1);
	assert.equal(app[0].summary, 'Anthropic and Slack');
	assert.deepEqual(
		app[0].uses.map((candidate) => candidate.nodeTitle),
		['first', 'Second', 'Post'],
	);
	// No uses, no groups
	assert.deepEqual(groupUses([], 'service', TYPES), []);
});

test('the attention groups hold only the uses needing the person, grouped as the page is', async () => {
	const uses = await sampleUses();
	const byService = attentionGroups(uses, 'service', TYPES);
	assert.deepEqual(
		byService.map((group) => [group.title, group.uses.map((candidate) => candidate.nodeTitle)]),
		[
			['Google', ['Write sheet']],
			['OpenAI', ['Embed']],
		],
	);
	const byApp = attentionGroups(uses, 'app', TYPES);
	assert.deepEqual(
		byApp.map((group) => [group.title, group.kind, group.uses.map((candidate) => candidate.nodeTitle)]),
		[
			['company_research', 'agent', ['Write sheet']],
			['trace_test', 'agent', ['Embed']],
		],
	);
	// Nothing needing the person: no groups
	assert.deepEqual(attentionGroups([use({})], 'service', TYPES), []);
});

// =============================================================================
// WORDS
// =============================================================================

test('whose a connection is reads Mine, Team <name> or Workspace <name>', () => {
	assert.equal(ownerWords(MINE), 'Mine');
	assert.equal(ownerWords(TEAMS), 'Team Development');
	assert.equal(ownerWords(WORKSPACE), 'Workspace acme');
});

test('a resolved use’s button names the person’s own by its name, a team’s or the workspace’s by whose it is', () => {
	assert.equal(usingLabel(MINE), 'MyClaude');
	assert.equal(usingLabel(TEAMS), 'Team Development');
	assert.equal(usingLabel(WORKSPACE), 'Workspace acme');
});

test('a picker line’s note: the server’s, else “my default” on the person’s default, else nothing', () => {
	assert.equal(optionNote(option(WORKSPACE, { selectable: false, isDefault: true, note: 'team connection is used' })), 'team connection is used');
	assert.equal(optionNote(option(MINE, { isDefault: true })), 'my default');
	assert.equal(optionNote(option(MINE, { isDefault: false })), '');
	// A team's default is no "my default"
	assert.equal(optionNote(option(TEAMS, { isDefault: true })), '');
	// The server's note wins over the default's words
	assert.equal(optionNote(option(MINE, { isDefault: true, note: 'chosen here' })), 'chosen here');
});

test('the line in use is the one the use resolves to', () => {
	const resolved = use({ using: TEAMS });
	assert.equal(optionInUse(resolved, option(TEAMS)), true);
	assert.equal(optionInUse(resolved, option(MINE)), false);
	assert.equal(optionInUse(use({ using: null }), option(MINE)), false);
});

test('the view switch, the attention heading and the row words', () => {
	assert.deepEqual(VIEW_MODES, [
		{ id: 'service', label: 'By service' },
		{ id: 'app', label: 'By app or agent' },
	]);
	assert.equal(ATTENTION_HEADING, 'Needs your attention');
	assert.equal(NO_CONNECTION_WORDS, 'No connection yet');
	assert.equal(NOT_ALLOWED_WORDS, 'Not allowed yet');
});

// =============================================================================
// ADDING
// =============================================================================

test('the levels a person adds for: their own, their home team as its admin, the workspace as its admin', () => {
	const kinds = (ctx: Parameters<typeof addLevels>[0]): string[] => addLevels(ctx).map((level) => (level.kind === 'team' ? `team:${level.teamId}` : level.kind));
	assert.deepEqual(kinds(CALLERS.workspaceAdmin), ['user', `team:${DEV.id}`, 'org']);
	assert.deepEqual(kinds(CALLERS.teamAdmin), ['user', `team:${DEV.id}`]);
	assert.deepEqual(kinds(CALLERS.member), ['user']);
	// Never another team, even one they administer; no team without a home team
	assert.deepEqual(kinds({ ...CALLERS.member, teamsAdministered: [{ id: 'team-ds', name: 'Data Science' }] }), ['user']);
	assert.deepEqual(kinds({ ...CALLERS.workspaceAdmin, homeTeam: null }), ['user', 'org']);
});

test('the owner switch’s words and the primary verb name whose the connection will be', () => {
	assert.equal(addLevelLabel({ kind: 'user' }), 'Me');
	assert.equal(addLevelLabel({ kind: 'team', teamId: DEV.id }), 'My team');
	assert.equal(addLevelLabel({ kind: 'org' }), 'My workspace');
	assert.equal(addVerb({ kind: 'user' }), 'Add as my connection');
	assert.equal(addVerb({ kind: 'team', teamId: DEV.id }), 'Add for my team');
	assert.equal(addVerb({ kind: 'org' }), 'Add for my workspace');
});

test('a suggested name the keyring accepts and no connection at the level holds yet', () => {
	const team = { kind: 'team' as const, teamId: DEV.id };
	assert.equal(suggestedName('openai', { kind: 'user' }, []), 'my-openai');
	assert.equal(suggestedName('openai', team, []), 'team-openai');
	assert.equal(suggestedName('openai', { kind: 'org' }, []), 'workspace-openai');
	// Taken at the level (ignoring case): the next number free
	const mine = [connection({ name: 'My-OpenAI', type: 'openai', level: { kind: 'user' } }), connection({ name: 'my-openai-2', type: 'openai', level: { kind: 'user' } })];
	assert.equal(suggestedName('openai', { kind: 'user' }, mine), 'my-openai-3');
	assert.equal(suggestedName('openai', { kind: 'user' }, mine.slice(0, 1)), 'my-openai-2');
	// A name at another level takes nothing here
	assert.equal(suggestedName('openai', team, [connection({ name: 'team-openai', type: 'openai', level: { kind: 'user' } })]), 'team-openai');
	// A type's characters the keyring refuses become '-', and a long one is cut to fit
	assert.equal(suggestedName('azure.blob storage', { kind: 'user' }, []), 'my-azure-blob-storage');
	assert.equal(suggestedName('x'.repeat(80), { kind: 'user' }, []).length, 60);
});

test('the add form’s note: the first of its type at a level becomes its default; a later one says what it does', () => {
	const ctx = CALLERS.workspaceAdmin;
	const team = { kind: 'team' as const, teamId: DEV.id };
	const embed = use({ agentName: 'trace_test', nodeTitle: 'Embed', type: 'openai', using: null });
	const openai: IConnection[] = [];
	// The first of its type
	assert.equal(addNote('openai', 'OpenAI', { kind: 'user' }, ctx, openai, embed), 'For trace_test › Embed. It becomes your default for OpenAI: everything of yours uses it unless you choose otherwise.');
	assert.equal(addNote('openai', 'OpenAI', { kind: 'user' }, ctx, openai), 'It becomes your default for OpenAI: everything of yours uses it unless you choose otherwise.');
	assert.equal(addNote('openai', 'OpenAI', team, ctx, openai), 'It becomes the default for Team Development: everyone there uses it unless they use their own.');
	// The workspace's default comes after a person's own and their home team's default
	assert.equal(addNote('openai', 'OpenAI', { kind: 'org' }, ctx, openai), "It becomes the default for Workspace acme: everyone there uses it unless they use their own or their home team's default.");

	// A later one: the person's serves only the use it was added from; a team's or workspace's leaves the default as it is
	const held = [connection({ name: 'mine', type: 'openai', level: { kind: 'user' } }), connection({ name: 'theirs', type: 'openai', level: team }), connection({ name: 'all', type: 'openai', level: { kind: 'org' } })];
	assert.equal(addNote('openai', 'OpenAI', { kind: 'user' }, ctx, held, embed), 'For trace_test › Embed. It is yours, and only this one uses it.');
	assert.equal(addNote('openai', 'OpenAI', { kind: 'user' }, ctx, held), 'It is yours.');
	assert.equal(addNote('openai', 'OpenAI', team, ctx, held), 'It is added for Team Development; its default for OpenAI stays as it is.');
	assert.equal(addNote('openai', 'OpenAI', { kind: 'org' }, ctx, held), 'It is added for Workspace acme; its default for OpenAI stays as it is.');

	// Another level's, another team's or another type's connection does not make it a later one
	const elsewhere = [connection({ name: 'theirs', type: 'openai', level: { kind: 'team', teamId: 'team-ds' } }), connection({ name: 'claude', type: 'anthropic', level: { kind: 'user' } })];
	assert.match(addNote('openai', 'OpenAI', team, ctx, elsewhere), /^It becomes the default for Team Development/);
	assert.match(addNote('openai', 'OpenAI', { kind: 'user' }, ctx, elsewhere), /^It becomes your default/);
});

test('the add form’s note follows the default a run would use: a level whose connections of the type cannot be used gets the new one as its default', () => {
	const ctx = CALLERS.workspaceAdmin;
	const team = { kind: 'team' as const, teamId: DEV.id };
	// Disabled, signed out, or with a problem: the ladder skips each, so the level has no default now
	const unusable = (level: IConnection['level']): IConnection[] => [
		connection({ name: 'off', type: 'qdrant', level, status: 'disabled' }),
		connection({ name: 'signed-out', type: 'qdrant', level, status: 'auth_required' }),
		connection({ name: 'broken', type: 'qdrant', level, problem: 'saved before its type' }),
	];
	assert.equal(addNote('qdrant', 'Qdrant', team, ctx, unusable(team)), 'It becomes the default for Team Development: everyone there uses it unless they use their own.');
	assert.equal(addNote('qdrant', 'Qdrant', { kind: 'org' }, ctx, unusable({ kind: 'org' })), "It becomes the default for Workspace acme: everyone there uses it unless they use their own or their home team's default.");
	assert.equal(addNote('qdrant', 'Qdrant', { kind: 'user' }, ctx, unusable({ kind: 'user' })), 'It becomes your default for Qdrant: everything of yours uses it unless you choose otherwise.');
	// One usable connection beside them is the default, and stays it
	assert.equal(addNote('qdrant', 'Qdrant', team, ctx, [...unusable(team), connection({ name: 'on', type: 'qdrant', level: team })]), 'It is added for Team Development; its default for Qdrant stays as it is.');
});
