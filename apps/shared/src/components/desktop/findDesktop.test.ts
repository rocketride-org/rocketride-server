// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for Find on the Desktop (findDesktop.ts). Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { findTiles, matchesName, offDesktopRows, sourceLine, type FindEntry, type FindGroup } from './findDesktop';

const NAMES: Record<string, string> = {
	'acme.notes': 'Notes',
	'acme.reports': 'Reports',
	'acme.planner': 'Planner',
	'acme.inbox': 'Inbox',
	'acme.notebook': 'Notebook',
};

const nameOf = (id: string): string | undefined => NAMES[id];

const GROUPS: FindGroup[] = [
	{ id: 'mine', appIds: ['acme.planner', 'acme.inbox'] },
	{ id: 'g_work', appIds: ['acme.reports'] },
	{ id: 'g_reading', collapsed: true, appIds: ['acme.notebook', 'acme.notes'] },
];

const MEMBER = { userId: 'u1', organization: { name: 'Acme', permissions: [] as string[] }, desktopLayout: { push: true } };

const entry = (id: string, name: string, more: Partial<FindEntry> = {}): FindEntry => ({ id, name, moduleId: id.replace('.', '_'), rung: 'team', mode: 'free', appStatus: 'free', ...more });

test('names only, case-insensitive; a blank search keeps everything', () => {
	assert.equal(matchesName('Notes', '  NOT '), true);
	assert.equal(matchesName(undefined, 'note'), false);

	const all = findTiles(GROUPS, nameOf, '   ');
	assert.equal(all.active, false);
	assert.equal(all.visibleIds.size, 5);
	assert.equal(all.hiddenGroupIds.size, 0);
	assert.equal(all.firstId, null);
});

test('every group is searched; no-match groups hide; a collapsed group with a match opens for the search only', () => {
	const res = findTiles(GROUPS, nameOf, 'note');
	assert.deepEqual([...res.visibleIds], ['acme.notebook', 'acme.notes']);
	assert.deepEqual([...res.hiddenGroupIds].sort(), ['g_work', 'mine']);
	assert.deepEqual([...res.openGroupIds], ['g_reading']);
	assert.equal(GROUPS[2].collapsed, true);
	assert.equal(findTiles(GROUPS, nameOf, 'inbox').openGroupIds.size, 0);
});

test('Enter opens the first match: in group order, then tile order', () => {
	assert.equal(findTiles(GROUPS, nameOf, 'n').firstId, 'acme.planner');
	assert.equal(findTiles(GROUPS, nameOf, 'note').firstId, 'acme.notebook');
	assert.equal(findTiles(GROUPS, nameOf, 'zzz').firstId, null);
});

test('the off-Desktop list: team and workspace apps in no group, by the same name rule, sorted by name', () => {
	const entries = [
		entry('acme.timesheets', 'Timesheets', { rung: 'org' }),
		entry('acme.notes', 'Notes'),
		entry('acme.tasks', 'Tasks'),
		entry('acme.tasks', 'Tasks'),
		entry('acme.travel', 'Travel', { rung: 'public' }),
		entry('acme.todo', 'To do', { rung: 'personal' }),
		entry('rocketride.home', 'Team home'),
		entry('acme.timer', 'Clock'),
	];

	assert.deepEqual(offDesktopRows(entries, GROUPS, '   ', MEMBER), []);
	const rows = offDesktopRows(entries, GROUPS, 't', MEMBER);
	assert.deepEqual(rows.map((row) => [row.entry.id, row.source]), [['acme.tasks', 'team'], ['acme.timesheets', 'org']]);
});

test('off-Desktop rows: Add, or Request permission when the requests rule says so', () => {
	const action = (more: Partial<FindEntry>) => offDesktopRows([entry('acme.tasks', 'Tasks', more)], GROUPS, 'tasks', MEMBER)[0]?.action;
	assert.equal(action({ mode: 'free', appStatus: 'free' }), 'add');
	assert.equal(action({ mode: 'subscription', appStatus: 'unsubscribed' }), 'request');
});

test('the line under an off-Desktop app names the team or the workspace it is in', () => {
	const teams = (id: string) => (id === 't1' ? 'Team A' : undefined);
	const [row] = offDesktopRows([entry('acme.tasks', 'Tasks', { teamId: 't1' })], GROUPS, 'tasks', MEMBER, teams);
	assert.equal(sourceLine(row, 'Acme'), 'In Team A');
	assert.equal(sourceLine({ source: 'org' }, 'Acme'), 'In Acme');
	assert.equal(sourceLine({ source: 'org' }, ''), 'In your workspace');
});
