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
 * node:test suite for the Agent Connections model: resolution and its
 * captions, level filtering, the node panel's sections, draft, Save changes
 * and stacking return, the connection panel's footer and dirty state, and the
 * row words. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ServiceProperty } from 'rocketride';

import type { IAgentNode, IConnection } from './api';
import {
	CANT_RUN_CAPTION,
	EVERY_SCOPE,
	SAVE_BEFORE_TEST_HINT,
	UNUSABLE_CAPTION,
	agentProblemCount,
	buildConnectionCreate,
	buildConnectionUpdate,
	configOfConnection,
	connectionDot,
	connectionDraftDirty,
	connectionIndex,
	connectionSummary,
	connectionsOwnedBy,
	deleteConfirmMessage,
	draftChanges,
	draftDirty,
	draftOf,
	everyScopeHelp,
	everyScopeLabel,
	footerVerbs,
	formFieldsFor,
	keptScopes,
	levelKey,
	levelOfKey,
	missingScopes,
	nodePanelSections,
	nodeRowStatus,
	rebaseDraft,
	nodeTestTarget,
	resolveChoices,
	scopeChoiceOf,
	scopeWordsOf,
	sectionCaption,
	sectionMissing,
	shownVerdict,
	testVerb,
	unlistedAdditions,
	unusableWords,
	usableConnection,
	usedByWords,
	withChoice,
	withScopeChoice,
} from './model';
import { AGENTS, CALLERS, CONNECTIONS, DEV, DS, TYPES } from './testSeed';

// =============================================================================
// FIXTURES
// =============================================================================

/** The seed's connections as the screens see them (used counts aside). */
const CONNS: IConnection[] = CONNECTIONS.map(({ secrets: _secrets, ...connection }) => ({ ...connection, canEdit: true }));
const BY_ID = connectionIndex(CONNS);

/**
 * One seeded node.
 *
 * @param agentName - Its agent's name.
 * @param nodeId - Its id.
 * @returns The node.
 */
function node(agentName: string, nodeId: string): IAgentNode {
	const found = AGENTS.find((agent) => agent.name === agentName)?.nodes.find((candidate) => candidate.nodeId === nodeId);
	assert.ok(found, `no node ${agentName} › ${nodeId}`);
	return found;
}

/**
 * The section of a caller's node panel with a key.
 *
 * @param caller - Who is looking.
 * @param key - The section key.
 * @returns The section.
 */
function section(caller: keyof typeof CALLERS, key: string) {
	const found = nodePanelSections(CALLERS[caller]).find((candidate) => candidate.key === key);
	assert.ok(found, `no section ${key}`);
	return found;
}

const QDRANT = TYPES.find((type) => type.type === 'qdrant')!;

/** Qdrant's fields as the server answers them: with `scopes`, the collections a connection allows. */
const SCOPED_FIELDS: ServiceProperty[] = [...QDRANT.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] } as unknown as ServiceProperty];
const GOOGLE = TYPES.find((type) => type.type === 'google')!;

// =============================================================================
// LEVELS AND FILTERING
// =============================================================================

test('a level key round-trips, a team by its id', () => {
	assert.equal(levelKey({ kind: 'user' }), 'user');
	assert.equal(levelKey({ kind: 'team', teamId: DEV.id }), `team:${DEV.id}`);
	assert.equal(levelKey({ kind: 'org' }), 'org');
	assert.deepEqual(levelOfKey(`team:${DS.id}`), { kind: 'team', teamId: DS.id });
	assert.deepEqual(levelOfKey('org'), { kind: 'org' });
});

test('each level lists only its OWN connections of the type', () => {
	const names = (level: Parameters<typeof connectionsOwnedBy>[2]): string[] => connectionsOwnedBy(CONNS, 'qdrant', level).map((connection) => connection.name);
	assert.deepEqual(names({ kind: 'user' }), ['prod-vectors']);
	assert.deepEqual(names({ kind: 'team', teamId: DEV.id }), ['team-vectors']);
	assert.deepEqual(names({ kind: 'team', teamId: DS.id }), ['ds-vectors']);
	assert.deepEqual(names({ kind: 'org' }), ['archive-vectors']);
	// Another type's connections never appear
	assert.deepEqual(connectionsOwnedBy(CONNS, 'postgres', { kind: 'user' }), []);
});

// =============================================================================
// RESOLUTION AND THE ROWS
// =============================================================================

test('a node resolves by the ladder: own, home team, workspace, else not set', () => {
	const ctx = CALLERS.admin;
	// Own choice wins
	assert.deepEqual(nodeRowStatus(node('Email pipeline', 'r1'), ctx, BY_ID, TYPES), { kind: 'set', connection: BY_ID.get('c1'), from: 'yours' });
	// No own choice: the home team's (Development), never Data Science's
	assert.deepEqual(nodeRowStatus(node('My Rag', 'r3'), ctx, BY_ID, TYPES), { kind: 'set', connection: BY_ID.get('c4'), from: "the Development team's default" });
	// Nothing anywhere
	assert.deepEqual(nodeRowStatus(node('Sales report', 'r8'), ctx, BY_ID, TYPES), { kind: 'not_set' });
	// A Google sign-in without the node's scope needs access
	assert.deepEqual(nodeRowStatus(node('Email pipeline', 'r2'), ctx, BY_ID, TYPES), { kind: 'needs_access', connection: BY_ID.get('c1'), missing: ['sheets'] });
});

test('the first level that chose decides, as in a run: a connection gone or not active is not skipped', () => {
	// The home team chose c4, which is gone: the run is refused, it does not fall further
	const gone = connectionIndex(CONNS.filter((connection) => connection.id !== 'c4'));
	assert.deepEqual(nodeRowStatus(node('My Rag', 'r3'), CALLERS.admin, gone, TYPES), { kind: 'unusable', level: { kind: 'team', teamId: DEV.id } });
	assert.equal(unusableWords({ kind: 'team', teamId: DEV.id }, CALLERS.admin), 'Not set: the connection Team Development chose can no longer be used');
	assert.equal(unusableWords({ kind: 'user' }, CALLERS.admin), 'Not set: the connection you chose can no longer be used');
	// The team chose c7 and the workspace c8: with c7 gone the workspace's is NOT used
	const noTeamKey = connectionIndex(CONNS.filter((connection) => connection.id !== 'c7'));
	assert.equal(nodeRowStatus(node('My Rag', 'r6'), CALLERS.admin, noTeamKey, TYPES).kind, 'unusable');
	assert.equal(resolveChoices(node('My Rag', 'r6').choices, CALLERS.admin, noTeamKey, 'openai'), null);
	// A disabled connection is as unusable as a deleted one, and counts as a node needing attention
	const disabled = connectionIndex(CONNS.map((connection) => (connection.id === 'c7' ? { ...connection, status: 'disabled' as const } : connection)));
	assert.equal(nodeRowStatus(node('My Rag', 'r6'), CALLERS.admin, disabled, TYPES).kind, 'unusable');
	assert.equal(agentProblemCount(AGENTS.find((agent) => agent.name === 'My Rag')!, CALLERS.admin, disabled, TYPES), 1);
	// The captions say so: under the section that chose it, and under Me, whose default it is
	const draft = draftOf(node('My Rag', 'r6').choices);
	assert.deepEqual(sectionCaption(section('admin', `team:${DEV.id}`), draft, CALLERS.admin, disabled, 'openai'), { text: UNUSABLE_CAPTION, bad: true });
	assert.deepEqual(sectionCaption(section('admin', 'user'), draft, CALLERS.admin, disabled, 'openai'), { text: 'The connection the Development team chose can no longer be used.', bad: true });
});

test('a choice of a connection of another type is unusable, as the run holds it', () => {
	// The node now declares Qdrant; the person's choice is still their OpenAI key, active and unscoped
	const retyped: IAgentNode = { ...node('My Rag', 'r6'), type: 'qdrant', choices: { user: 'c6', teams: {} } };
	assert.deepEqual(nodeRowStatus(retyped, CALLERS.admin, BY_ID, TYPES), { kind: 'unusable', level: { kind: 'user' } });
	assert.equal(resolveChoices(retyped.choices, CALLERS.admin, BY_ID, retyped.type), null);
	// The header counts it
	assert.equal(agentProblemCount({ key: 'k', name: 'Retyped', nodes: [retyped] }, CALLERS.admin, BY_ID, TYPES), 1);
	// The node panel says the same under Me, and asks no access of a connection that cannot serve the node
	assert.deepEqual(sectionCaption(section('admin', 'user'), draftOf(retyped.choices), CALLERS.admin, BY_ID, retyped.type), { text: UNUSABLE_CAPTION, bad: true });
	const signIn = { ...retyped, scopes: ['docs'], choices: { user: 'c1', teams: {} } };
	assert.equal(sectionMissing(section('admin', 'user'), draftOf(signIn.choices), signIn, BY_ID, QDRANT), null);
});

test('a connection with a problem cannot be used: its choices read so, are counted, and its dot says why', () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	// The team's Qdrant (c4), chosen for My Rag's knowledge base, saved before its type
	const broken = connectionIndex(CONNS.map((connection) => (connection.id === 'c4' ? { ...connection, problem } : connection)));
	assert.equal(usableConnection('c4', broken, 'qdrant'), undefined);
	assert.equal(usableConnection('c4', BY_ID, 'qdrant'), BY_ID.get('c4'));
	// The row: the level that chose it can no longer use it; the header counts it
	assert.deepEqual(nodeRowStatus(node('My Rag', 'r3'), CALLERS.admin, broken, TYPES), { kind: 'unusable', level: { kind: 'team', teamId: DEV.id } });
	assert.equal(agentProblemCount(AGENTS.find((agent) => agent.name === 'My Rag')!, CALLERS.admin, broken, TYPES), 1);
	// The node panel: under the team's own section, and under Me, whose default it is
	const draft = draftOf(node('My Rag', 'r3').choices);
	assert.deepEqual(sectionCaption(section('admin', `team:${DEV.id}`), draft, CALLERS.admin, broken, 'qdrant'), { text: UNUSABLE_CAPTION, bad: true });
	assert.deepEqual(sectionCaption(section('admin', 'user'), draft, CALLERS.admin, broken, 'qdrant'), { text: 'The connection the Development team chose can no longer be used.', bad: true });
	// Its dot warns, with the server's words; disabled still reads as disabled first
	assert.deepEqual(connectionDot(broken.get('c4')!), { variant: 'warning', title: problem });
	assert.deepEqual(connectionDot({ ...broken.get('c4')!, status: 'disabled' }), { variant: 'muted', title: 'Disabled' });
});

test('what a connection allows is the server’s: one that lists nothing allows nothing', () => {
	const needsDocs = { scopes: ['read', 'docs'] };
	const base = BY_ID.get('c3')!;
	// The server always says what a connection allows
	assert.deepEqual(missingScopes({ ...base, grants: [] }, needsDocs, QDRANT), ['read', 'docs']);
	assert.deepEqual(missingScopes({ ...base, grants: ['docs'] }, needsDocs, QDRANT), ['read']);
	assert.deepEqual(missingScopes({ ...base, grants: ['docs', 'read', 'more'] }, needsDocs, QDRANT), []);
	// A node that needs nothing is never missing anything
	assert.deepEqual(missingScopes({ ...base, grants: [] }, { scopes: [] }, QDRANT), []);
	// The row and the node panel's section (with its Allow) read the same rule
	const r4 = node('Email pipeline', 'r4');
	const narrow = connectionIndex(CONNS.map((connection) => (connection.id === 'c3' ? { ...connection, grants: ['other'] } : connection)));
	assert.deepEqual(nodeRowStatus(r4, CALLERS.admin, narrow, TYPES), { kind: 'needs_access', connection: narrow.get('c3'), missing: ['tickets'] });
	assert.deepEqual(sectionMissing(section('admin', 'user'), draftOf(r4.choices), r4, narrow, QDRANT), { connection: narrow.get('c3'), missing: ['tickets'] });
});

test('a type with scopes: the connection opens with what it allows, and an update replaces it', () => {
	const connection = { ...BY_ID.get('c3')!, fields: { url: 'https://qdrant.acme.io:6333', scopes: ['docs'] }, grants: ['docs'] };
	const config = configOfConnection(connection, SCOPED_FIELDS);
	assert.deepEqual(config, { url: 'https://qdrant.acme.io:6333', scopes: ['docs'], secureParameters: { secure: ['apikey'] } });
	// Opened and saved untouched: nothing to send, whatever order the server answered the fields in
	assert.equal(buildConnectionUpdate({ ...connection, fields: { scopes: ['docs'], url: 'https://qdrant.acme.io:6333' } }, 'prod-vectors', SCOPED_FIELDS, config), null);
	// A collection added: the fields go whole, the scopes among them, beside what was loaded (R254); the kept key is not sent
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', SCOPED_FIELDS, { ...config, scopes: ['docs', 'invoices'] }), { fields: { url: 'https://qdrant.acme.io:6333', scopes: ['docs', 'invoices'] }, scopesLoaded: ['docs'] });
	// Every collection removed: an empty list, and the server takes away only what was loaded
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', SCOPED_FIELDS, { ...config, scopes: [] }), { fields: { url: 'https://qdrant.acme.io:6333', scopes: [] }, scopesLoaded: ['docs'] });
	// A new connection sends them with its fields
	assert.deepEqual(buildConnectionCreate('qdrant', { kind: 'user' }, 'new', SCOPED_FIELDS, { url: 'https://q.example:6333', apikey: 'k-12345', scopes: ['docs'] }).fields, { url: 'https://q.example:6333', scopes: ['docs'] });
});

test("an agent's count is its nodes that need attention", () => {
	const count = (name: string): number => agentProblemCount(AGENTS.find((agent) => agent.name === name)!, CALLERS.admin, BY_ID, TYPES);
	assert.equal(count('Email pipeline'), 1);
	assert.equal(count('My Rag'), 0);
	assert.equal(count('Docs search'), 1);
	assert.equal(count('Sales report'), 1);
});

// =============================================================================
// THE NODE PANEL
// =============================================================================

test('the sections follow what the caller administers, in the accepted words', () => {
	const keys = (caller: keyof typeof CALLERS): string[] => nodePanelSections(CALLERS[caller]).map((candidate) => candidate.key);
	assert.deepEqual(keys('admin'), ['user', `team:${DEV.id}`, `team:${DS.id}`, 'org']);
	assert.deepEqual(keys('teamAdmin'), ['user', `team:${DEV.id}`]);
	assert.deepEqual(keys('member'), ['user']);

	const [me, dev, , workspace] = nodePanelSections(CALLERS.admin);
	assert.deepEqual([me.heading, me.description, me.defaultLabel], ['Me', 'Used when you run this agent.', '<Use the default team or workspace connection>']);
	assert.deepEqual([dev.heading, dev.description, dev.defaultLabel], ['Team Development', "Used by everyone in the Development team who hasn't chosen their own connection.", '<Use the default workspace connection>']);
	assert.deepEqual([workspace.heading, workspace.description, workspace.defaultLabel], ['Workspace acme', 'Used by everyone in the workspace when neither they nor their team has chosen a connection.', '<Not specified>']);
});

test("the captions say what each default gives, live from the draft", () => {
	const ctx = CALLERS.admin;
	const draft = draftOf(node('My Rag', 'r3').choices);

	// Me on its default: the home team's choice
	assert.deepEqual(sectionCaption(section('admin', 'user'), draft, ctx, BY_ID, 'qdrant'), { text: "That is team-vectors, the Development team's connection.", bad: false });
	// A section with its own choice says nothing
	assert.equal(sectionCaption(section('admin', `team:${DEV.id}`), draft, ctx, BY_ID, 'qdrant'), null);
	// The workspace on its default
	assert.deepEqual(sectionCaption(section('admin', 'org'), draft, ctx, BY_ID, 'qdrant'), { text: 'No workspace connection is set for this node.', bad: false });

	// Clearing the team's choice in the draft moves Me's caption at once: nothing below, red
	const cleared = { ...draft, [`team:${DEV.id}`]: '' };
	assert.deepEqual(sectionCaption(section('admin', 'user'), cleared, ctx, BY_ID, 'qdrant'), { text: CANT_RUN_CAPTION, bad: true });
	assert.deepEqual(sectionCaption(section('admin', `team:${DEV.id}`), cleared, ctx, BY_ID, 'qdrant'), { text: 'The workspace has none set either.', bad: false });

	// With a workspace choice instead, both fall to it
	const workspace = { ...cleared, org: 'c5' };
	assert.deepEqual(sectionCaption(section('admin', 'user'), workspace, ctx, BY_ID, 'qdrant'), { text: "That is archive-vectors, the workspace's connection.", bad: false });
	assert.deepEqual(sectionCaption(section('admin', `team:${DEV.id}`), workspace, ctx, BY_ID, 'qdrant'), { text: "That is archive-vectors, the workspace's connection.", bad: false });
});

test("a member's Me caption reads the home team's saved choice they cannot see", () => {
	const draft = draftOf(node('My Rag', 'r6').choices);
	assert.deepEqual(sectionCaption(section('member', 'user'), draft, CALLERS.member, BY_ID, 'openai'), { text: "That is team-key, the Development team's connection.", bad: false });
});

test('a chosen connection missing the node’s access says so in its section', () => {
	const draft = draftOf(node('Email pipeline', 'r2').choices);
	assert.deepEqual(sectionMissing(section('admin', 'user'), draft, node('Email pipeline', 'r2'), BY_ID, GOOGLE), { connection: BY_ID.get('c1'), missing: ['sheets'] });
	// The workspace's sign-in allows it
	assert.equal(sectionMissing(section('admin', 'org'), { ...draft, org: 'c2' }, node('Email pipeline', 'r2'), BY_ID, GOOGLE), null);
});

test('Save writes only the sections the person sees, and a default as null', () => {
	const saved = draftOf(node('My Rag', 'r3').choices);
	// A member changes Me; a team value in the draft (not theirs to see) is never written
	const draft = { ...saved, user: 'c3', [`team:${DEV.id}`]: '' };
	assert.deepEqual(draftChanges(draft, saved, nodePanelSections(CALLERS.member)), [{ level: { kind: 'user' }, connectionId: 'c3' }]);
	// An admin sees both: the team goes back to its default
	assert.deepEqual(draftChanges(draft, saved, nodePanelSections(CALLERS.teamAdmin)), [
		{ level: { kind: 'user' }, connectionId: 'c3' },
		{ level: { kind: 'team', teamId: DEV.id }, connectionId: null },
	]);
});

test('the draft is dirty only when it differs; the stacking return selects the new connection', () => {
	const saved = draftOf(node('Docs search', 'r5').choices);
	assert.equal(draftDirty(saved, saved), false);
	// '' and absent are the same default
	assert.equal(draftDirty({ ...saved, [`team:${DS.id}`]: '' }, saved), false);
	// Added from the Team Development section: selected there, and now dirty
	const returned = withChoice(saved, `team:${DEV.id}`, 'conn-new');
	assert.equal(returned[`team:${DEV.id}`], 'conn-new');
	assert.equal(draftDirty(returned, saved), true);
});

test('new saved choices rebase the draft: untouched follow, edited keep', () => {
	const previous = { user: '', org: '', 'team:a': 'x' };
	const draft = { user: 'mine', org: '', 'team:a': 'x' };
	const saved = { user: 'mine', org: 'w', 'team:a': 'x' };
	// After a Save: the edit is saved, the workspace moved meanwhile: clean, both followed
	assert.deepEqual(rebaseDraft(draft, previous, saved), saved);
	// Another surface changed the workspace while Me is still unsaved: Me kept, workspace followed
	assert.deepEqual(rebaseDraft(draft, previous, { ...previous, org: 'w' }), { user: 'mine', org: 'w', 'team:a': 'x' });
});

test('a connection the node panel added retires once the page lists it', () => {
	const ids = (connections: IConnection[]): string[] => connections.map((connection) => connection.id);
	const added = [
		{ ...BY_ID.get('c3')!, id: 'new-1' },
		{ ...BY_ID.get('c3')!, id: 'new-2' },
	];
	// Not listed yet: both are the panel's
	assert.deepEqual(ids(unlistedAdditions(added, CONNS)), ['new-1', 'new-2']);
	// The list holds one: the list speaks for it
	const kept = unlistedAdditions(added, [...CONNS, added[0]]);
	assert.deepEqual(ids(kept), ['new-2']);
	// A later list without it (deleted elsewhere) cannot bring it back
	assert.deepEqual(ids(unlistedAdditions(kept, CONNS)), ['new-2']);
});

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

test('the footer: Delete only when editing, the primary verb only once dirty', () => {
	assert.deepEqual(footerVerbs(false, false), { del: false, primary: null });
	assert.deepEqual(footerVerbs(false, true), { del: false, primary: 'Add connection' });
	assert.deepEqual(footerVerbs(true, false), { del: true, primary: null });
	assert.deepEqual(footerVerbs(true, true), { del: true, primary: 'Save' });
});

test('the form is dirty on a name or field change, not on opening', () => {
	const connection = BY_ID.get('c3')!;
	const config = configOfConnection(connection, QDRANT.fields);
	assert.equal(connectionDraftDirty('prod-vectors', config, 'prod-vectors', config), false);
	assert.equal(connectionDraftDirty('prod-vectors-2', config, 'prod-vectors', config), true);
	assert.equal(connectionDraftDirty('prod-vectors', { ...config, url: 'https://other:6333' }, 'prod-vectors', config), true);
});

test('a test verdict shows only while the form is the one it ran against', () => {
	const config = { url: 'https://qdrant.acme.io:6333', secureParameters: { secure: ['apikey'] } };
	const baseline = { name: 'prod-vectors', config, connection: BY_ID.get('c3') };
	const run = { result: { ok: true, message: 'Connected. The test passed.' }, config, baseline };
	assert.deepEqual(shownVerdict(run, config, baseline), run.result);
	assert.equal(shownVerdict(null, config, baseline), null);
	// A key typed after the test: a new config, even one that reads the same
	assert.equal(shownVerdict(run, { ...config, apikey: 'new-key-1234' }, baseline), null);
	assert.equal(shownVerdict(run, { ...config }, baseline), null);
	// A save: a new baseline, even one that reads the same
	assert.equal(shownVerdict(run, config, { ...baseline }), null);
});

test('a saved connection is tested only while its form is unchanged, so a pass never sits beside a new key', () => {
	// Test checks the saved connection: with unsaved edits it waits for the save, and says so
	assert.deepEqual(testVerb(true, false), { enabled: true, hint: null });
	assert.deepEqual(testVerb(true, true), { enabled: false, hint: SAVE_BEFORE_TEST_HINT });
	// One not added yet is tested by what is typed, edited or not
	assert.deepEqual(testVerb(false, true), { enabled: true, hint: null });
	assert.deepEqual(testVerb(false, false), { enabled: true, hint: null });

	// The saved case: a pass on the unchanged form shows; typing a new key retires it, and Test waits
	const connection = BY_ID.get('c3')!;
	const config = configOfConnection(connection, QDRANT.fields);
	const baseline = { name: connection.name, config, connection };
	const run = { result: { ok: true, message: 'Connected. The test passed.' }, config, baseline };
	assert.deepEqual(shownVerdict(run, baseline.config, baseline), run.result);
	const typed = { ...config, apikey: 'bad-key-0000' };
	assert.equal(shownVerdict(run, typed, baseline), null);
	assert.equal(testVerb(true, connectionDraftDirty(connection.name, typed, baseline.name, baseline.config)).enabled, false);
});

test('an edited connection opens with its fields, and its secrets saved securely', () => {
	assert.deepEqual(configOfConnection(BY_ID.get('c3'), QDRANT.fields), { url: 'https://qdrant.acme.io:6333', secureParameters: { secure: ['apikey'] } });
	assert.deepEqual(configOfConnection(undefined, QDRANT.fields), {});
});

test('an update sends only what changed; a kept secret is never sent', () => {
	const connection = BY_ID.get('c3')!;
	const config = configOfConnection(connection, QDRANT.fields);
	// Nothing changed
	assert.equal(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, config), null);
	// A rename alone
	assert.deepEqual(buildConnectionUpdate(connection, ' prod-2 ', QDRANT.fields, config), { name: 'prod-2' });
	// A replaced key goes as a secret, nothing else
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, { ...config, apikey: 'new-key-1234' }), { secretFields: { apikey: 'new-key-1234' } });
	// A moved server is its field, and only its field: where requests go is the type's to say, never a sent origin
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, { ...config, url: 'https://other.example:6333' }), { fields: { url: 'https://other.example:6333' } });
});

test('a create splits secret and non-secret fields at the panel’s level', () => {
	const input = buildConnectionCreate('qdrant', { kind: 'team', teamId: DEV.id }, 'new-vectors', QDRANT.fields!, { url: 'https://q.example:6333', apikey: 'k-12345' });
	assert.deepEqual(input, { type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, name: 'new-vectors', fields: { url: 'https://q.example:6333' }, secretFields: { apikey: 'k-12345' } });
});

// =============================================================================
// ROW WORDS
// =============================================================================

test('a row summarises a connection by its server, account or masked key', () => {
	assert.equal(connectionSummary(BY_ID.get('c3')!, QDRANT), 'qdrant.acme.io:6333');
	assert.equal(connectionSummary(BY_ID.get('c1')!, GOOGLE), 'rod@gmail.com');
	assert.equal(connectionSummary(BY_ID.get('c2')!, GOOGLE), 'Service account · admin@acme.com');
	assert.equal(connectionSummary(BY_ID.get('c6')!), 'key ••••a1d0');
});

test('used-by words and the delete confirmation', () => {
	assert.equal(usedByWords(undefined), '');
	assert.equal(usedByWords(0), 'unused');
	assert.equal(usedByWords(3), 'used by 3');
	const connection = BY_ID.get('c4')!;
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: 0 }), 'team-vectors will be deleted.');
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: 1 }), 'team-vectors will be deleted. The 1 node choice that uses it will go back to their default.');
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: 3 }), 'team-vectors will be deleted. The 3 node choices that use it will go back to their default.');
});

test('a node Test is bound to the target it tested: the connection, the scopes in any order, and the provider', () => {
	const tested = nodeTestTarget('conn-a', ['read', 'orders'], 'db_postgres');
	// The same target, its scopes in another order: the result still stands
	assert.equal(nodeTestTarget('conn-a', ['orders', 'read'], 'db_postgres'), tested);
	// Another connection saved (CodeRabbit #3742: A's pass must not sit under B), other scopes, or a provider learned
	assert.notEqual(nodeTestTarget('conn-b', ['read', 'orders'], 'db_postgres'), tested);
	assert.notEqual(nodeTestTarget('conn-a', ['read'], 'db_postgres'), tested);
	assert.notEqual(nodeTestTarget('conn-a', ['read', 'orders'], undefined), tested);
	assert.equal(nodeTestTarget('conn-a', undefined, undefined), nodeTestTarget('conn-a', [], ''));
});

// =============================================================================
// A STORAGE CONNECTION'S REACH
// =============================================================================

/** A storage type's fields: an endpoint, and its buckets list (titled as the shipped s3's). */
const BUCKET_FIELDS = [
	{ name: 'endpoint', path: 'endpoint', type: 'string', title: 'Endpoint' },
	{ name: 'scopes', path: 'scopes', type: 'array', title: 'Buckets', item: { name: 'bucket', type: 'string', title: 'Bucket' } },
] as unknown as ServiceProperty[];

const BUCKETS = { type: 's3', label: 'Amazon S3', fields: BUCKET_FIELDS, scopePatterns: true };

test("a storage connection's reach is an on/off control, labelled and helped in the type's own words", () => {
	const words = scopeWordsOf(BUCKET_FIELDS)!;
	assert.deepEqual(words, { one: 'bucket', many: 'buckets' });
	assert.equal(everyScopeLabel(words), 'Every bucket in the account');
	assert.equal(everyScopeHelp(words), 'This connection may reach any bucket the key can. Leave off to list buckets.');
	const containers = { one: 'container', many: 'containers' };
	assert.equal(everyScopeLabel(containers), 'Every container in the account');
	assert.equal(everyScopeHelp(containers), 'This connection may reach any container the key can. Leave off to list containers.');
});

test('"*" among the scopes is every bucket (on); a type that takes no patterns has no control', () => {
	assert.equal(scopeChoiceOf(BUCKETS, { scopes: ['logs-*', 'photos'] }), 'named');
	assert.equal(scopeChoiceOf(BUCKETS, { scopes: [EVERY_SCOPE] }), 'every');
	assert.equal(scopeChoiceOf(BUCKETS, { scopes: ['photos', EVERY_SCOPE] }), 'every');
	assert.equal(scopeChoiceOf(BUCKETS, {}), 'named');
	assert.equal(scopeChoiceOf({ ...BUCKETS, scopePatterns: undefined }, { scopes: [EVERY_SCOPE] }), null);
	assert.equal(scopeChoiceOf({ ...BUCKETS, fields: [BUCKET_FIELDS[0]] }, {}), null);
	assert.equal(scopeChoiceOf(undefined, {}), null);
});

test('on, every bucket is "*" in place of the list; off, the named ones come back as they were', () => {
	const every = withScopeChoice({ endpoint: 'https://s3.example.com', scopes: ['logs-*'] }, 'every', ['logs-*']);
	assert.deepEqual(every, { endpoint: 'https://s3.example.com', scopes: ['*'] });
	assert.deepEqual(withScopeChoice(every, 'named', ['logs-*', 'photos']).scopes, ['logs-*', 'photos']);
	// a connection that held only "*" names none when turned off
	assert.deepEqual(withScopeChoice(every, 'named', ['*']).scopes, []);
	// the form draws no list while it is on
	assert.deepEqual(formFieldsFor(BUCKET_FIELDS, 'every').map((field) => field.path), ['endpoint']);
	assert.deepEqual(formFieldsFor(BUCKET_FIELDS, 'named').map((field) => field.path), ['endpoint', 'scopes']);
	assert.deepEqual(formFieldsFor(BUCKET_FIELDS, null).map((field) => field.path), ['endpoint', 'scopes']);
});

test('a saved connection naming buckets beside "*" keeps them aside; a save that comes back with one added keeps that too', () => {
	// Opened holding logs-* and every bucket: logs-* is kept for the toggle's off; one holding only "*" keeps none
	assert.deepEqual(keptScopes([], ['logs-*', EVERY_SCOPE]), ['logs-*']);
	assert.deepEqual(keptScopes([], [EVERY_SCOPE]), []);
	assert.deepEqual(keptScopes([], undefined), []);
	// Kept logs, saved with every bucket on while photos was allowed elsewhere: both come back, logs first, each once
	assert.deepEqual(keptScopes(['logs'], [EVERY_SCOPE, 'photos', 'logs']), ['logs', 'photos']);
	assert.deepEqual(withScopeChoice({ scopes: [EVERY_SCOPE, 'photos'] }, 'named', keptScopes(['logs'], [EVERY_SCOPE, 'photos'])).scopes, ['logs', 'photos']);
});

test('on a type that takes patterns, "*" in what a connection allows admits every bucket; names admit themselves', () => {
	const conn = (grants: string[]): IConnection => ({ ...BY_ID.get('c3')!, type: 's3', grants });
	const photos = { scopes: ['photos'] };
	// Every bucket in the account: nothing missing; a named grant as the control
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), photos, BUCKETS), []);
	assert.deepEqual(missingScopes(conn(['photos']), photos, BUCKETS), []);
	assert.deepEqual(missingScopes(conn(['logs']), photos, BUCKETS), ['photos']);
	// A node's own pattern: the same pattern or "*" admits it
	assert.deepEqual(missingScopes(conn(['logs-*']), { scopes: ['logs-*', 'logs-2*'] }, BUCKETS), ['logs-2*']);
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), { scopes: ['logs-2*'] }, BUCKETS), []);
	// A narrower pattern the API set is the server's to judge: the panel copies no pattern rule
	assert.deepEqual(missingScopes(conn(['logs-*']), { scopes: ['logs-2024'] }, BUCKETS), ['logs-2024']);
	// A type that takes no patterns: "*" is a name like any other
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), photos, { ...BUCKETS, scopePatterns: undefined }), ['photos']);
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), photos, undefined), ['photos']);

	// The row and the node panel's section read the same rule: set, with no Allow
	const node: IAgentNode = { nodeId: 's1', title: 'Photos', type: 's3', scopes: ['photos'], choices: { user: 'c3', teams: {} } };
	const every = connectionIndex([conn([EVERY_SCOPE])]);
	assert.equal(nodeRowStatus(node, CALLERS.admin, every, [...TYPES, BUCKETS]).kind, 'set');
	assert.equal(sectionMissing(section('admin', 'user'), draftOf(node.choices), node, every, BUCKETS), null);
	const named = connectionIndex([conn(['logs'])]);
	assert.deepEqual(nodeRowStatus(node, CALLERS.admin, named, [...TYPES, BUCKETS]), { kind: 'needs_access', connection: named.get('c3'), missing: ['photos'] });
	assert.deepEqual(sectionMissing(section('admin', 'user'), draftOf(node.choices), node, named, BUCKETS), { connection: named.get('c3'), missing: ['photos'] });
});
