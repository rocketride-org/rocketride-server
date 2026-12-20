// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The signed-in Catalog page's parts: the switch's shelves, Made here, Start
// here, the plain list and what is already on the Desktop.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { catalogMatches, catalogParts, isWorkspaceAdmin, searchResults, shelfOf, type PartsEntry, type Shelf } from './catalogParts';

/**
 * A catalog entry: a free app off the Desktop, published by the id's namespace.
 *
 * @param id - The entry id (`<developer id>.<name>`).
 * @param fields - Fields over the defaults.
 * @returns The entry.
 */
const entry = (id: string, fields: Partial<PartsEntry> = {}): PartsEntry =>
	({ id, moduleId: id.replace('.', '_'), name: id, mode: 'free', appStatus: 'free', onDesktop: false, ...fields }) as PartsEntry;

/** A member of the workspace `acme` on a server that sells no plans. */
const member = { organization: { developerId: 'acme', permissions: ['org.read'] }, apps: [] };
/** An admin of the workspace `acme`. */
const admin = { organization: { developerId: 'acme', permissions: ['org.admin'] }, apps: [] };

const none: ReadonlySet<string> = new Set();

/**
 * The parts' ids, for comparing.
 *
 * @param entries - The entries.
 * @param shelf - The shelf.
 * @param more - The rest of the options.
 * @returns Each part's ids.
 */
function ids(entries: PartsEntry[], shelf: Shelf = 'all', more: { identity?: unknown; kept?: ReadonlySet<string>; ownDeveloperId?: string } = {}) {
	const parts = catalogParts(entries, { shelf, identity: more.identity ?? member, kept: more.kept ?? none, ownDeveloperId: more.ownDeveloperId });
	return {
		made: parts.made.map((e) => e.id),
		start: parts.start.map((e) => e.id),
		rest: parts.rest.map((e) => e.id),
		owned: parts.owned.map((e) => e.id),
	};
}

test('shelfOf: an agent is on Agents, anything else on Apps', () => {
	assert.equal(shelfOf({ kind: 'pipe' }), 'agents');
	assert.equal(shelfOf({}), 'apps');
});

test('isWorkspaceAdmin reads org.admin on the workspace', () => {
	assert.equal(isWorkspaceAdmin(admin), true);
	assert.equal(isWorkspaceAdmin(member), false);
	assert.equal(isWorkspaceAdmin(null), false);
	assert.equal(isWorkspaceAdmin({ organization: {} }), false);
});

test('the switch keeps agents off Apps and apps off Agents', () => {
	const entries = [entry('zeta.alpha'), entry('zeta.bot', { kind: 'pipe' }), entry('zeta.gamma')];
	const apps = ids(entries, 'apps');
	assert.deepEqual([...apps.start, ...apps.rest].sort(), ['zeta.alpha', 'zeta.gamma']);
	const agents = ids(entries, 'agents');
	assert.deepEqual([...agents.start, ...agents.rest], ['zeta.bot']);
	const all = ids(entries, 'all');
	assert.equal(all.start.length + all.rest.length, 3);
});

test('Start here holds free apps that add, RocketRide first, at most four', () => {
	const entries = [
		entry('zeta.a'),
		entry('zeta.agent', { kind: 'pipe' }),
		entry('zeta.paid', { mode: 'subscription', appStatus: 'unsubscribed' }),
		entry('zeta.b'),
		entry('rocketride.chat'),
		entry('zeta.c'),
		entry('zeta.d'),
		entry('zeta.e'),
	];
	const parts = ids(entries);
	assert.deepEqual(parts.start, ['rocketride.chat', 'zeta.a', 'zeta.b', 'zeta.c']);
	// The rest keeps catalog order
	assert.deepEqual(parts.rest, ['zeta.agent', 'zeta.paid', 'zeta.d', 'zeta.e']);
});

test('Start here is not shown when only one app qualifies', () => {
	const parts = ids([entry('zeta.a'), entry('zeta.agent', { kind: 'pipe' }), entry('zeta.paid', { mode: 'paywall' })]);
	assert.deepEqual(parts.start, []);
	assert.deepEqual(parts.rest, ['zeta.a', 'zeta.agent', 'zeta.paid']);
});

test('a locked dev tool is never in Start here', () => {
	const viewer = { organization: { developerId: 'acme', permissions: [] }, platformPlan: { appId: 'rocketride.platform', status: '', plan: null }, apps: [] };
	const tool = entry('rocketride.monitor', { categories: ['devTool'] });
	const parts = ids([tool, entry('zeta.a'), entry('zeta.b')], 'all', { identity: viewer });
	assert.deepEqual(parts.start, ['zeta.a', 'zeta.b']);
	assert.deepEqual(parts.rest, ['rocketride.monitor']);
});

test('an entry on the Desktop is owned, unless it was added on this visit', () => {
	const entries = [entry('zeta.a', { onDesktop: true }), entry('zeta.b'), entry('zeta.c'), entry('zeta.d', { onDesktop: true })];
	assert.deepEqual(ids(entries).owned, ['zeta.a', 'zeta.d']);
	// Added on this visit: it stays in Start here, where it was pressed
	const kept = ids(entries, 'all', { kept: new Set(['zeta.a']) });
	assert.deepEqual(kept.owned, ['zeta.d']);
	assert.deepEqual(kept.start, ['zeta.a', 'zeta.b', 'zeta.c']);
});

test('Made here: an admin sees everything the workspace published and her own', () => {
	const entries = [entry('acme.chat', { onDesktop: true }), entry('acme.notes'), entry('zeta.mine', { rung: 'personal' }), entry('zeta.a'), entry('zeta.b')];
	const parts = ids(entries, 'all', { identity: admin, ownDeveloperId: 'acme' });
	assert.deepEqual(parts.made, ['acme.chat', 'acme.notes', 'zeta.mine']);
	// An entry in Made here is in no other part
	assert.deepEqual(parts.owned, []);
	assert.deepEqual(parts.start, ['zeta.a', 'zeta.b']);
	assert.deepEqual(parts.rest, []);
});

test('Made here: a member sees only what she published herself', () => {
	const entries = [entry('acme.chat', { rung: 'org' }), entry('acme.mine', { rung: 'personal' })];
	const parts = ids(entries, 'all', { identity: member, ownDeveloperId: 'acme' });
	assert.deepEqual(parts.made, ['acme.mine']);
	assert.deepEqual(parts.rest, ['acme.chat']);
});

test('Made here: an admin whose workspace has no developer id sees only her own', () => {
	const entries = [entry('acme.chat'), entry('acme.mine', { rung: 'personal' })];
	const parts = ids(entries, 'all', { identity: admin });
	assert.deepEqual(parts.made, ['acme.mine']);
	assert.deepEqual(parts.rest, ['acme.chat']);
});

test('Made here reads the publisher, not only the id', () => {
	const parts = ids([entry('other.tool', { publisher: 'acme' })], 'all', { identity: admin, ownDeveloperId: 'acme' });
	assert.deepEqual(parts.made, ['other.tool']);
});

test('search: every word must match, across name, description, publisher and kind', () => {
	const chat = entry('acme.chat', { name: 'Team Chat', description: 'Talk with your team', publisher: 'acme', publisherName: 'Acme Tools' });
	assert.equal(catalogMatches(chat, 'chat'), true);
	assert.equal(catalogMatches(chat, '  TEAM   talk '), true);
	assert.equal(catalogMatches(chat, 'team zebra'), false);
	// The publisher's public name and the developer id
	assert.equal(catalogMatches(chat, 'acme tools'), true);
	assert.equal(catalogMatches(entry('zeta.notes', { name: 'Notes' }), 'zeta'), true);
	// The kind
	assert.equal(catalogMatches(entry('zeta.bot', { name: 'Helper', kind: 'pipe' }), 'agents'), true);
	assert.equal(catalogMatches(entry('zeta.bot', { name: 'Helper', kind: 'pipe' }), 'apps'), false);
	assert.equal(catalogMatches(chat, 'app'), true);
	// Nothing else is searched, and an empty query matches nothing
	assert.equal(catalogMatches(entry('zeta.notes', { name: 'Notes', categories: ['writing'] }), 'writing'), false);
	assert.equal(catalogMatches(chat, '   '), false);
});

test('search results ignore the switch, split by the Desktop, names that start with the query first', () => {
	const entries = [
		entry('zeta.planner', { name: 'Planner', description: 'Plans your notes' }),
		entry('zeta.notes', { name: 'Notes' }),
		entry('zeta.bot', { name: 'Notes bot', kind: 'pipe', onDesktop: true }),
		entry('zeta.memo', { name: 'Memo', description: 'Quick notes', onDesktop: true }),
		entry('zeta.other', { name: 'Other' }),
	];
	const found = searchResults(entries, 'notes');
	assert.deepEqual(found.desk.map((e) => e.id), ['zeta.bot', 'zeta.memo']);
	assert.deepEqual(found.cat.map((e) => e.id), ['zeta.notes', 'zeta.planner']);
	assert.deepEqual(searchResults(entries, ''), { desk: [], cat: [] });
});
