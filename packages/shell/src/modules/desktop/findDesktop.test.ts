// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for Find on the Desktop: names only, every group searched,
 * a collapsed group opened for the search without changing it, what Enter
 * opens, which team and workspace apps are listed as not on the Desktop and
 * the one button each gets, and the line under their names. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { findTiles, matchesName, offDesktopRows, sourceLine, type FindEntry, type FindGroup } from './findDesktop';

// =============================================================================
// FIXTURES
// =============================================================================

/** App names by id, as the Desktop's tiles carry them. */
const NAMES: Record<string, string> = {
	'acme.notes': 'Notes',
	'acme.reports': 'Reports',
	'acme.planner': 'Planner',
	'acme.inbox': 'Inbox',
	'acme.notebook': 'Notebook',
};

/** Each tile's description; never searched. */
const DESCRIPTIONS: Record<string, string> = {
	'acme.planner': 'Plan your notes and tasks',
};

const nameOf = (id: string): string | undefined => NAMES[id];

/** Three groups: My apps, then two of the person's own. */
const GROUPS: FindGroup[] = [
	{ id: 'mine', appIds: ['acme.planner', 'acme.inbox'] },
	{ id: 'g_work', appIds: ['acme.reports'] },
	{ id: 'g_reading', collapsed: true, appIds: ['acme.notebook', 'acme.notes'] },
];

/** A member of a workspace on a server that takes requests. */
const MEMBER = { userId: 'u1', organization: { name: 'Acme', permissions: [] as string[] }, desktopLayout: { push: true } };

/** An admin of the same workspace. */
const ADMIN = { ...MEMBER, organization: { name: 'Acme', permissions: ['org.admin'] } };

/**
 * A team or workspace app that reaches the person.
 *
 * @param id - Its id.
 * @param name - Its name.
 * @param more - Other fields.
 * @returns The entry.
 */
const entry = (id: string, name: string, more: Partial<FindEntry> = {}): FindEntry => ({ id, name, moduleId: id.replace('.', '_'), rung: 'team', mode: 'free', appStatus: 'free', ...more });

// =============================================================================
// THE NAME RULE
// =============================================================================

test('a name matches case-insensitively, a description never does, and a blank search matches everything', () => {
	assert.equal(matchesName('Notes', 'NOT'), true);
	assert.equal(matchesName('Notes', '  tes '), true);
	assert.equal(matchesName('Reports', 'note'), false);
	assert.equal(matchesName(undefined, 'note'), false);

	// "Planner" is described as planning notes: the description is not searched
	const res = findTiles(GROUPS, nameOf, 'notes');
	assert.ok(DESCRIPTIONS['acme.planner'].includes('notes'));
	assert.equal(res.visibleIds.has('acme.planner'), false);
	assert.deepEqual([...res.visibleIds], ['acme.notes']);

	for (const blank of ['', '   ']) {
		assert.equal(matchesName('Notes', blank), true);
		const all = findTiles(GROUPS, nameOf, blank);
		assert.equal(all.active, false);
		assert.equal(all.visibleIds.size, 5);
		assert.equal(all.hiddenGroupIds.size, 0);
		assert.equal(all.openGroupIds.size, 0);
		assert.equal(all.firstId, null);
	}
});

// =============================================================================
// TILES AND GROUPS
// =============================================================================

test('every group is searched, and a group with no match is hidden', () => {
	const res = findTiles(GROUPS, nameOf, 'report');
	assert.equal(res.active, true);
	assert.deepEqual([...res.visibleIds], ['acme.reports']);
	assert.deepEqual([...res.hiddenGroupIds].sort(), ['g_reading', 'mine']);

	// a match in the third group alone
	const third = findTiles(GROUPS, nameOf, 'notebook');
	assert.deepEqual([...third.visibleIds], ['acme.notebook']);
	assert.deepEqual([...third.hiddenGroupIds].sort(), ['g_work', 'mine']);
});

test('a collapsed group with a match opens for the search only; the group itself is not changed', () => {
	const res = findTiles(GROUPS, nameOf, 'note');
	assert.deepEqual([...res.openGroupIds], ['g_reading']);
	assert.equal(GROUPS[2].collapsed, true);

	// with no match it stays hidden, not opened
	const none = findTiles(GROUPS, nameOf, 'inbox');
	assert.equal(none.openGroupIds.size, 0);
	assert.equal(none.hiddenGroupIds.has('g_reading'), true);
});

test('Enter opens the first match: in group order, then tile order', () => {
	assert.equal(findTiles(GROUPS, nameOf, 'n').firstId, 'acme.planner');
	assert.equal(findTiles(GROUPS, nameOf, 'note').firstId, 'acme.notebook');
	assert.equal(findTiles(GROUPS, nameOf, 'zzz').firstId, null);
});

// =============================================================================
// NOT ON YOUR DESKTOP
// =============================================================================

test('the off-Desktop list: team and workspace apps in no group, by the same name rule, sorted by name', () => {
	const entries = [
		entry('acme.timesheets', 'Timesheets', { rung: 'org' }),
		entry('acme.notes', 'Notes'),
		entry('acme.tasks', 'Tasks'),
		entry('acme.tasks', 'Tasks'),
		entry('acme.travel', 'Travel', { rung: 'public' }),
		entry('acme.todo', 'To do', { rung: 'personal' }),
		entry('rocketride.home', 'Team home'),
		entry('acme.timer', 'Clock', { rung: 'team' }),
	];

	assert.deepEqual(offDesktopRows(entries, GROUPS, '', MEMBER), []);
	assert.deepEqual(offDesktopRows(entries, GROUPS, '   ', MEMBER), []);

	// "t": Notes sits in a group; Travel and To do are public and personal; the Desktop app itself is never listed;
	// Clock matches only by id, and the name is the rule
	const rows = offDesktopRows(entries, GROUPS, 't', MEMBER);
	assert.deepEqual(rows.map((row) => row.entry.id), ['acme.tasks', 'acme.timesheets']);
	assert.deepEqual(rows.map((row) => row.source), ['team', 'org']);
});

test('off-Desktop rows: Add, or Request permission for a paid app that does not reach a member', () => {
	const action = (more: Partial<FindEntry>, identity: unknown = MEMBER) => offDesktopRows([entry('acme.tasks', 'Tasks', more)], GROUPS, 'tasks', identity)[0]?.action;

	assert.equal(action({ mode: 'free', appStatus: 'free' }), 'add');
	assert.equal(action({ mode: 'paywall', appStatus: 'unsubscribed' }), 'add');
	for (const appStatus of ['unsubscribed', 'canceled', 'past_due']) {
		assert.equal(action({ mode: 'subscription', appStatus }), 'request', appStatus);
	}
	assert.equal(action({ mode: 'subscription', appStatus: 'subscribed', rung: 'team' }), 'add');

	// an admin subscribes rather than asks, and no one signed in asks
	assert.equal(action({ mode: 'subscription', appStatus: 'unsubscribed' }, ADMIN), 'add');
	assert.equal(action({ mode: 'subscription', appStatus: 'unsubscribed' }, null), 'add');
});

test('the line under an off-Desktop app says where it comes from', () => {
	assert.equal(sourceLine('org', 'Acme'), 'In Acme');
	assert.equal(sourceLine('org', ''), 'In your workspace');
	assert.equal(sourceLine('org', undefined), 'In your workspace');
	assert.equal(sourceLine('team', 'Acme'), 'From a team');
});
