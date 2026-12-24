// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { catalogMatches, catalogParts, makerWords, searchResults, type PartsEntry, type Shelf } from './catalogParts';

const entry = (id: string, fields: Partial<PartsEntry> = {}): PartsEntry =>
	({ id, moduleId: id.replace('.', '_'), name: id, mode: 'free', appStatus: 'free', onDesktop: false, ...fields }) as PartsEntry;

const member = { organization: { developerId: 'acme', permissions: ['org.read'] }, apps: [] };
const admin = { organization: { developerId: 'acme', permissions: ['org.admin'] }, apps: [] };

function ids(entries: PartsEntry[], shelf: Shelf = 'all', more: { identity?: unknown; kept?: ReadonlySet<string>; ownDeveloperId?: string } = {}) {
	const parts = catalogParts(entries, { shelf, identity: more.identity ?? member, kept: more.kept ?? new Set(), ownDeveloperId: more.ownDeveloperId });
	return { made: parts.made.map((e) => e.id), start: parts.start.map((e) => e.id), rest: parts.rest.map((e) => e.id), owned: parts.owned.map((e) => e.id) };
}

test('the switch keeps agents off Apps and apps off Agents', () => {
	const entries = [entry('zeta.alpha'), entry('zeta.bot', { kind: 'pipe' }), entry('zeta.gamma')];
	const apps = ids(entries, 'apps');
	assert.deepEqual([...apps.start, ...apps.rest].sort(), ['zeta.alpha', 'zeta.gamma']);
	const agents = ids(entries, 'agents');
	assert.deepEqual([...agents.start, ...agents.rest], ['zeta.bot']);
});

test('Start here holds free apps that add, RocketRide first, at most four; the rest A to Z', () => {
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
	assert.deepEqual(parts.rest, ['zeta.agent', 'zeta.d', 'zeta.e', 'zeta.paid']);
});

test('Made here and what is owned: ready to use first, then A to Z', () => {
	const entries = [
		entry('acme.zed'),
		entry('acme.bot', { kind: 'pipe' }),
		entry('acme.paid', { mode: 'subscription', appStatus: 'subscribed' }),
		entry('acme.able'),
		entry('zeta.y', { onDesktop: true, mode: 'paywall' }),
		entry('zeta.x', { onDesktop: true }),
	];
	const parts = ids(entries, 'all', { identity: admin, ownDeveloperId: 'acme' });
	assert.deepEqual(parts.made, ['acme.able', 'acme.zed', 'acme.bot', 'acme.paid']);
	assert.deepEqual(parts.owned, ['zeta.x', 'zeta.y']);
});

test('Start here is not shown when only one app qualifies', () => {
	const parts = ids([entry('zeta.a'), entry('zeta.agent', { kind: 'pipe' }), entry('zeta.paid', { mode: 'paywall' })]);
	assert.deepEqual(parts.start, []);
	assert.deepEqual(parts.rest, ['zeta.a', 'zeta.agent', 'zeta.paid']);
});

test('a locked dev tool is never in Start here', () => {
	const viewer = { organization: { developerId: 'acme', permissions: [] }, platformPlan: { appId: 'rocketride.platform', status: '', plan: null }, apps: [] };
	const parts = ids([entry('rocketride.monitor', { categories: ['devTool'] }), entry('zeta.a'), entry('zeta.b')], 'all', { identity: viewer });
	assert.deepEqual(parts.start, ['zeta.a', 'zeta.b']);
	assert.deepEqual(parts.rest, ['rocketride.monitor']);
});

test('an entry on the Desktop is owned, unless it was added on this visit', () => {
	const entries = [entry('zeta.a', { onDesktop: true }), entry('zeta.b'), entry('zeta.c'), entry('zeta.d', { onDesktop: true })];
	assert.deepEqual(ids(entries).owned, ['zeta.a', 'zeta.d']);
	const kept = ids(entries, 'all', { kept: new Set(['zeta.a']) });
	assert.deepEqual(kept.owned, ['zeta.d']);
	assert.deepEqual(kept.start, ['zeta.a', 'zeta.b', 'zeta.c']);
});

test('Made here: an admin sees what the workspace published; otherwise only your own', () => {
	const entries = [entry('acme.chat', { onDesktop: true }), entry('other.tool', { publisher: 'acme' }), entry('zeta.mine', { rung: 'personal' })];
	const asAdmin = ids(entries, 'all', { identity: admin, ownDeveloperId: 'acme' });
	assert.deepEqual(asAdmin.made, ['acme.chat', 'other.tool', 'zeta.mine']);
	assert.deepEqual(asAdmin.owned, []);
	assert.deepEqual(ids(entries, 'all', { identity: member, ownDeveloperId: 'acme' }).made, ['zeta.mine']);
	assert.deepEqual(ids(entries, 'all', { identity: admin }).made, ['zeta.mine']);
});

test('search: every word must match, across name, description, publisher and kind only', () => {
	const chat = entry('acme.chat', { name: 'Team Chat', description: 'Talk with your team', publisher: 'acme', publisherName: 'Acme Tools' });
	const bot = entry('zeta.bot', { name: 'Helper', kind: 'pipe' });
	assert.equal(catalogMatches(chat, '  TEAM   talk '), true);
	assert.equal(catalogMatches(chat, 'team zebra'), false);
	assert.equal(catalogMatches(chat, 'acme tools'), true);
	assert.equal(catalogMatches(entry('zeta.notes', { name: 'Notes' }), 'zeta'), true);
	assert.equal(catalogMatches(bot, 'agents'), true);
	assert.equal(catalogMatches(bot, 'apps'), false);
	assert.equal(catalogMatches(entry('zeta.notes', { name: 'Notes', categories: ['writing'] }), 'writing'), false);
	assert.equal(catalogMatches(entry('zeta.bot', { name: 'Helper', kind: 'pipe', tags: ['invoices'] }), 'invoices'), true);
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
	// One added from the results stays where it was pressed
	const added = entries.map((e) => (e.id === 'zeta.notes' ? { ...e, onDesktop: true } : e));
	assert.deepEqual(searchResults(added, 'notes', new Set(['zeta.notes'])).cat.map((e) => e.id), ['zeta.notes', 'zeta.planner']);
});

test('a row names no publisher, only the viewer and their workspace', () => {
	const chat = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', publisher: 'acme', publisherName: 'Acme Tools' } as PartsEntry;
	assert.equal(makerWords(chat), '');
	assert.equal(makerWords({ ...chat, rung: 'personal' }), 'You');
	assert.equal(makerWords({ ...chat, rung: 'org' }), 'Your workspace');
});
