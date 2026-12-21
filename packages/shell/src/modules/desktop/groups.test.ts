// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's group logic (groups.ts): reading the
 * stored layout into a tidy document, which groups the Desktop draws, and
 * the words they show. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import {
	COPY,
	MINE,
	NAME_MAX,
	appCount,
	canMoveGroup,
	createGroup,
	deleteGroup,
	drawnGroups,
	dropResult,
	isWritable,
	moveApp,
	moveGroup,
	nameError,
	newGroupId,
	readLayout,
	renameGroup,
	setCollapsed,
	showGroups,
	showHeadings,
	type EditResult,
	type LayoutDoc,
} from './groups';

// =============================================================================
// FIXTURES
// =============================================================================

const NOTES = { id: 'acme.notes', name: 'Notes' };
const PLANNER = { id: 'acme.planner', name: 'Planner' };
const SHEETS = { id: 'acme.sheets', name: 'Sheets' };

/**
 * A stored layout of My apps [Planner] and Reading [Notes], as the sign-in reply carries it.
 *
 * @returns A fresh copy.
 */
function stored(): Record<string, unknown> {
	return {
		version: 1,
		rev: 3,
		groups: [
			{ id: MINE, name: 'My apps', collapsed: false, apps: [{ id: 'acme.planner', by: ['me'] }] },
			{ id: 'g_reading', name: 'Reading', collapsed: false, apps: [{ id: 'acme.notes', by: ['me'] }] },
		],
	};
}

/**
 * Reads a layout that must be usable.
 *
 * @param raw - The stored layout.
 * @returns The tidy document.
 */
function read(raw: unknown): LayoutDoc {
	const doc = readLayout(raw);
	assert.ok(doc, 'the layout was not read');
	return doc;
}

/**
 * The group ids and app ids of a document, for comparing.
 *
 * @param doc - The document.
 * @returns [group id, app ids][] in order.
 */
const ids = (doc: LayoutDoc): Array<[string, string[]]> => doc.groups.map((group) => [group.id, group.apps.map((app) => app.id)]);

// =============================================================================
// THE GROUP RULES
// =============================================================================

test('rule 0, one group per app: an app stored in two groups is read into the first only', () => {
	const raw = stored();
	(raw.groups as Array<{ apps: unknown[] }>)[1].apps.push({ id: 'acme.planner', by: ['me'] });
	const doc = read(raw);
	assert.deepEqual(ids(doc), [
		[MINE, ['acme.planner']],
		['g_reading', ['acme.notes']],
	]);
	// and it is drawn once
	const shown = showGroups(doc, [NOTES, PLANNER]);
	assert.equal(shown.flatMap((group) => group.apps).filter((app) => app.id === 'acme.planner').length, 1);
});

test('rule 1, My apps can be renamed: its stored name is shown, and only an empty one falls back', () => {
	const raw = stored();
	(raw.groups as Array<{ name: string }>)[0].name = 'Reading list';
	assert.equal(read(raw).groups[0].name, 'Reading list');
	(raw.groups as Array<{ name: string }>)[0].name = '   ';
	assert.equal(read(raw).groups[0].name, 'My apps');
	assert.equal(COPY.cantDeleteMine, "My apps can't be deleted.");
});

test('rule 2, no Undo: none of the words the groups show offers one', () => {
	for (const text of Object.values(COPY)) assert.doesNotMatch(text, /\bundo\b/i);
});

test('rule 3, My apps is always first and never missing', () => {
	// second in the stored order: moved first
	const raw = stored();
	(raw.groups as unknown[]).reverse();
	assert.deepEqual(
		ids(read(raw)).map(([id]) => id),
		[MINE, 'g_reading']
	);
	// missing: added, empty
	const missing = read({ version: 1, groups: [{ id: 'g_tools', name: 'Tools', collapsed: false, apps: [] }] });
	assert.deepEqual(missing.groups[0], { id: MINE, name: 'My apps', collapsed: false, apps: [] });
	assert.equal(isWritable(missing), true);
	// two of them: the first wins
	const twice = stored();
	(twice.groups as unknown[]).push({ id: MINE, name: 'Again', collapsed: false, apps: [] });
	assert.equal(read(twice).groups.filter((group) => group.id === MINE).length, 1);
});

test('rule 3, a document is writable only with exactly one My apps, first', () => {
	const mine = { id: MINE, name: 'My apps', collapsed: false, apps: [] };
	const tools = { id: 'g_tools', name: 'Tools', collapsed: false, apps: [] };
	assert.equal(isWritable({ version: 1, groups: [mine, tools] }), true);
	assert.equal(isWritable({ version: 1, groups: [tools] }), false, 'no My apps');
	assert.equal(isWritable({ version: 1, groups: [] }), false, 'no groups');
	assert.equal(isWritable({ version: 1, groups: [mine, { ...mine }] }), false, 'two My apps');
	assert.equal(isWritable({ version: 1, groups: [tools, mine] }), false, 'My apps not first');
	assert.equal(isWritable(read(stored())), true);
});

test('rule 4, an empty group is drawn while editing, so there is a place to drop into', () => {
	const doc = read({
		version: 1,
		groups: [
			{ id: MINE, name: 'My apps', collapsed: false, apps: [] },
			{ id: 'g_tools', name: 'Tools', collapsed: false, apps: [] },
		],
	});
	const shown = showGroups(doc, [NOTES]);
	assert.deepEqual(
		drawnGroups(shown, { editing: false, dragging: null }).map((group) => group.id),
		[MINE]
	);
	assert.deepEqual(
		drawnGroups(shown, { editing: true, dragging: null }).map((group) => group.id),
		[MINE, 'g_tools']
	);
	assert.equal(COPY.newGroup, 'New group');
});

test('rule 5, reading and drawing take no person or permission: only the document and the apps', () => {
	assert.equal(readLayout.length, 1);
	assert.equal(showGroups.length, 2);
	const doc = read(stored());
	assert.deepEqual(
		showGroups(doc, [NOTES, PLANNER]).map((group) => group.apps.map((app) => app.id)),
		[['acme.planner'], ['acme.notes']]
	);
});

test('with push on, a team or workspace app the person removed stays off; with it off it lands in My apps', () => {
	const teamApp = { id: 'acme.team-tool', name: 'Team tool', rung: 'team' };
	const orgApp = { id: 'acme.org-tool', name: 'Org tool', rung: 'org' };
	const ownApp = { id: 'acme.own', name: 'Own', rung: 'personal' };
	const doc = read({ ...stored(), push: true });
	const mine = (shown: ReturnType<typeof showGroups>) => shown[0].apps.map((app) => app.id);
	assert.deepEqual(mine(showGroups(doc, [teamApp, orgApp, ownApp])), ['acme.own']);
	const off = read(stored());
	assert.deepEqual(mine(showGroups(off, [teamApp, orgApp, ownApp])), ['acme.team-tool', 'acme.org-tool', 'acme.own']);
});

// =============================================================================
// READ
// =============================================================================

test('no usable layout reads as null', () => {
	for (const raw of [undefined, null, 'x', 1, [], {}, { version: 2, groups: [] }, { version: 1 }, { version: 1, groups: {} }]) {
		assert.equal(readLayout(raw), null, JSON.stringify(raw));
	}
});

test('bad group and app shapes are dropped, and repeated group ids keep the first', () => {
	const doc = read({
		version: 1,
		groups: [{ id: MINE, name: 'My apps', collapsed: false, apps: [{ id: 'acme.notes', by: [] }, 'acme.sheets', { by: [] }, { id: '' }] }, null, { id: 'g_a', name: 'Reading', apps: 'no' }, { id: 7, name: 'Tools', apps: [] }, { name: 'Tools', apps: [] }, { id: 'g_tools', name: 'Tools', collapsed: false, apps: [{ id: 'acme.planner', by: [] }] }, { id: 'g_tools', name: 'Tools again', collapsed: false, apps: [{ id: 'acme.sheets', by: [] }] }],
	});
	assert.deepEqual(ids(doc), [
		[MINE, ['acme.notes']],
		['g_tools', ['acme.planner']],
	]);
	assert.equal(doc.groups[1].name, 'Tools');
});

test('names are trimmed and cut to 40, an empty one takes the default, and collapsed is a boolean', () => {
	const long = 'R'.repeat(NAME_MAX + 5);
	const doc = read({
		version: 1,
		groups: [
			{ id: MINE, name: '  My apps  ', collapsed: 'yes', apps: [] },
			{ id: 'g_long', name: long, collapsed: true, apps: [] },
			{ id: 'g_blank', name: '  ', apps: [] },
		],
	});
	assert.deepEqual(
		doc.groups.map((group) => group.name),
		['My apps', 'R'.repeat(NAME_MAX), 'New group']
	);
	assert.deepEqual(
		doc.groups.map((group) => group.collapsed),
		[false, true, false]
	);
});

test('an app with no list of marks gets an empty one; good marks are kept', () => {
	const doc = read({
		version: 1,
		groups: [{ id: MINE, name: 'My apps', collapsed: false, apps: [{ id: 'acme.notes' }, { id: 'acme.planner', by: ['me', 3] }, { id: 'acme.sheets', by: ['team:t1', 'org'] }] }],
	});
	assert.deepEqual(doc.groups[0].apps, [
		{ id: 'acme.notes', by: [] },
		{ id: 'acme.planner', by: [] },
		{ id: 'acme.sheets', by: ['team:t1', 'org'] },
	]);
});

test('a group keeps only its known keys; the screen position is kept when a number or null', () => {
	const doc = read({
		version: 1,
		groups: [{ id: MINE, name: 'My apps', collapsed: false, apps: [], color: 'red', x: 10, y: null, width: 'wide' }],
	});
	assert.deepEqual(doc.groups[0], { id: MINE, name: 'My apps', collapsed: false, apps: [], x: 10, y: null });
});

test('top-level extras are kept on read, and rev only when it is a number', () => {
	const doc = read({ ...stored(), push: true });
	assert.equal(doc.push, true);
	assert.equal(doc.rev, 3);
	assert.equal(read({ ...stored(), rev: 'x' }).rev, undefined);
});

test('reading never changes the stored layout', () => {
	const raw = stored();
	(raw.groups as unknown[]).reverse();
	const before = JSON.stringify(raw);
	read(raw);
	assert.equal(JSON.stringify(raw), before);
});

// =============================================================================
// SHOW
// =============================================================================

test('an id the host did not pass is hidden but stays in the document', () => {
	const raw = stored();
	(raw.groups as Array<{ apps: unknown[] }>)[1].apps.push({ id: 'acme.gone', by: ['me'] });
	const doc = read(raw);
	const shown = showGroups(doc, [NOTES, PLANNER]);
	assert.deepEqual(
		shown[1].apps.map((app) => app.id),
		['acme.notes']
	);
	assert.deepEqual(
		doc.groups[1].apps.map((app) => app.id),
		['acme.notes', 'acme.gone']
	);
});

test('an app in no group shows at the end of My apps, in the host order', () => {
	const shown = showGroups(read(stored()), [SHEETS, NOTES, PLANNER, { id: 'acme.atlas', name: 'Atlas' }]);
	assert.deepEqual(
		shown[0].apps.map((app) => app.id),
		['acme.planner', 'acme.sheets', 'acme.atlas']
	);
	assert.equal(shown[0].mine, true);
	assert.equal(shown[1].mine, false);
});

test('a group is shown in the stored tile order, not the host order', () => {
	const doc = read({
		version: 1,
		groups: [
			{
				id: MINE,
				name: 'My apps',
				collapsed: false,
				apps: [
					{ id: 'acme.sheets', by: [] },
					{ id: 'acme.notes', by: [] },
				],
			},
		],
	});
	assert.deepEqual(
		showGroups(doc, [NOTES, SHEETS])[0].apps.map((app) => app.id),
		['acme.sheets', 'acme.notes']
	);
});

test('drawn groups: My apps always, empty ones hidden at rest, shown during a drag of an app they do not hold', () => {
	const doc = read({
		version: 1,
		groups: [
			{ id: MINE, name: 'My apps', collapsed: false, apps: [] },
			{ id: 'g_reading', name: 'Reading', collapsed: false, apps: [{ id: 'acme.notes', by: [] }] },
			{ id: 'g_tools', name: 'Tools', collapsed: false, apps: [] },
		],
	});
	const shown = showGroups(doc, [NOTES]);
	assert.deepEqual(
		drawnGroups(shown, { editing: false, dragging: null }).map((group) => group.id),
		[MINE, 'g_reading']
	);
	assert.deepEqual(
		drawnGroups(shown, { editing: false, dragging: 'acme.notes' }).map((group) => group.id),
		[MINE, 'g_reading', 'g_tools']
	);
});

test('headings show with more than one drawn group, or while editing', () => {
	assert.equal(showHeadings(1, false), false);
	assert.equal(showHeadings(2, false), true);
	assert.equal(showHeadings(1, true), true);
});

test('the count says app or apps', () => {
	assert.equal(appCount(1), '1 app');
	assert.equal(appCount(0), '0 apps');
	assert.equal(appCount(4), '4 apps');
});

test('the words: no banned terms and no long dashes', () => {
	for (const text of Object.values(COPY)) {
		assert.doesNotMatch(text, /\b(row|rows|shortcut|undo|everyone|coming soon)\b/i, text);
		assert.doesNotMatch(text, /\u2014/, text);
	}
});

// =============================================================================
// EDIT: THE GROUP RULES
// =============================================================================

/**
 * The document an edit gave; fails when it was refused.
 *
 * @param result - The edit's result.
 * @returns The new document.
 */
function done(result: EditResult): LayoutDoc {
	assert.ok('doc' in result, 'the edit was refused: ' + ('error' in result ? result.error : ''));
	return result.doc;
}

/**
 * A layout of My apps, Reading and Tools.
 *
 * @param mine - My apps' app ids.
 * @param reading - Reading's app ids.
 * @param tools - Tools' app ids.
 * @returns The tidy document.
 */
function three(mine: string[], reading: string[], tools: string[] = []): LayoutDoc {
	const apps = (list: string[]) => list.map((id) => ({ id, by: ['me'] }));
	return read({
		version: 1,
		rev: 4,
		groups: [
			{ id: MINE, name: 'My apps', collapsed: false, apps: apps(mine) },
			{ id: 'g_reading', name: 'Reading', collapsed: false, apps: apps(reading) },
			{ id: 'g_tools', name: 'Tools', collapsed: false, apps: apps(tools) },
		],
	});
}

/** Every edit a person can make, run on one document with only that document and its own arguments. */
const EVERY_EDIT: Array<[string, (doc: LayoutDoc) => EditResult]> = [
	['create', (doc) => createGroup(doc, 'g_new')],
	['rename', (doc) => renameGroup(doc, 'g_reading', 'Books')],
	['rename mine', (doc) => renameGroup(doc, MINE, 'Mine')],
	['collapse', (doc) => setCollapsed(doc, 'g_reading', true)],
	['collapse mine', (doc) => setCollapsed(doc, MINE, true)],
	['move down', (doc) => moveGroup(doc, 'g_reading', 1, ['mine', 'g_reading', 'g_tools'])],
	['move up', (doc) => moveGroup(doc, 'g_tools', -1, ['mine', 'g_reading', 'g_tools'])],
	['delete', (doc) => deleteGroup(doc, 'g_reading')],
	['delete mine', (doc) => deleteGroup(doc, MINE)],
	['move an app', (doc) => moveApp(doc, 'acme.notes', MINE)],
	['move an app before another', (doc) => moveApp(doc, 'acme.notes', MINE, 'acme.planner')],
	['new group with an app', (doc) => createGroup(doc, 'g_new', 'acme.notes')],
	['drop on a group', (doc) => dropResult(doc, 'acme.planner', { gid: 'g_tools', before: null })],
	['drop on the well', (doc) => dropResult(doc, 'acme.planner', { well: true })],
];

test('rule 1, My apps can be renamed and collapsed, never deleted', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	assert.equal(done(renameGroup(doc, MINE, 'Mine')).groups[0].name, 'Mine');
	assert.equal(done(renameGroup(doc, MINE, 'Mine')).groups[0].id, MINE);
	assert.equal(done(setCollapsed(doc, MINE, true)).groups[0].collapsed, true);
	assert.deepEqual(deleteGroup(doc, MINE), { error: "My apps can't be deleted." });
});

test('rule 1, deleting a group sends its apps to the end of My apps, with no doubles, and says where', () => {
	// Planner in both is not possible on read, so it is put there by hand
	const doc = three(['acme.planner'], ['acme.notes']);
	doc.groups[1].apps.push({ id: 'acme.planner', by: ['me'] });
	const result = deleteGroup(doc, 'g_reading');
	assert.deepEqual(ids(done(result)), [
		[MINE, ['acme.planner', 'acme.notes']],
		['g_tools', []],
	]);
	assert.equal('text' in result && result.text, 'Deleted Reading. Its apps are in My apps.');

	// My apps' current name, after a rename
	const renamed = done(renameGroup(doc, MINE, 'Mine'));
	const again = deleteGroup(renamed, 'g_reading');
	assert.equal('text' in again && again.text, 'Deleted Reading. Its apps are in Mine.');

	// an empty group: just its name
	const empty = deleteGroup(doc, 'g_tools');
	assert.equal('text' in empty && empty.text, 'Deleted Tools.');
});

test('rule 2, no Undo: every edit gives a document (and maybe a sentence) or a refusal, never anything to take it back', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	for (const [name, edit] of EVERY_EDIT) {
		const result = edit(doc);
		const keys = Object.keys(result).sort();
		assert.ok(['doc', 'doc,text', 'doc,renaming', 'error'].includes(keys.join(',')), `${name}: ${keys.join(',')}`);
		if ('text' in result && result.text) assert.doesNotMatch(result.text, /\bundo\b/i, name);
	}
});

test('rule 3, no edit gives a document that may not be written', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	for (const [name, edit] of EVERY_EDIT) {
		const result = edit(doc);
		if ('doc' in result) assert.equal(isWritable(result.doc), true, name);
	}
	// moving up past My apps is not possible
	assert.deepEqual(ids(done(moveGroup(doc, 'g_reading', -1, [MINE, 'g_reading', 'g_tools']))).map(([id]) => id), [MINE, 'g_reading', 'g_tools']);
});

test('rule 4, a new group goes at the end, named New group, never above My apps', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const made = done(createGroup(doc, 'g_new'));
	assert.deepEqual(made.groups.map((group) => group.id), [MINE, 'g_reading', 'g_tools', 'g_new']);
	assert.deepEqual(made.groups[3], { id: 'g_new', name: 'New group', collapsed: false, apps: [] });
	// an id already there makes nothing
	assert.equal(done(createGroup(doc, 'g_reading')), doc);
});

test('rule 5, the edits take no person or permission: only the document and what changes', () => {
	assert.equal(createGroup.length, 3);
	assert.equal(renameGroup.length, 3);
	assert.equal(setCollapsed.length, 3);
	assert.equal(moveGroup.length, 4);
	assert.equal(deleteGroup.length, 2);
	assert.equal(moveApp.length, 3);
	assert.equal(dropResult.length, 3);
	const doc = three(['acme.planner'], ['acme.notes']);
	for (const [name, edit] of EVERY_EDIT) assert.ok(edit(doc), name);
});

test('edits never change the document they are given, its marks or its rev, and keep ids not shown', () => {
	const doc = three(['acme.planner', 'acme.gone'], ['acme.notes']);
	doc.groups[1].apps[0].by = ['team:t1', 'org'];
	doc.push = true;
	const before = JSON.stringify(doc);
	for (const [name, edit] of EVERY_EDIT) {
		const result = edit(doc);
		assert.equal(JSON.stringify(doc), before, name);
		if (!('doc' in result)) continue;
		assert.equal(result.doc.rev, 4, name);
		assert.equal(result.doc.push, true, name);
		const all = result.doc.groups.flatMap((group) => group.apps);
		assert.ok(all.some((app) => app.id === 'acme.gone'), `${name} dropped an id`);
		assert.deepEqual(all.find((app) => app.id === 'acme.notes')?.by, ['team:t1', 'org'], name);
	}
});

test('an edit that changes nothing gives the same document back', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	assert.equal(done(renameGroup(doc, 'g_reading', ' Reading ')), doc);
	assert.equal(done(setCollapsed(doc, 'g_reading', false)), doc);
	assert.equal(done(moveGroup(doc, MINE, 1, [MINE, 'g_reading'])), doc);
	assert.equal(done(deleteGroup(doc, 'g_nothing')), doc);
});

test('a name must have something in it and be 40 characters or fewer', () => {
	assert.equal(nameError(''), 'Give the group a name.');
	assert.equal(nameError('   '), 'Give the group a name.');
	assert.equal(nameError('x'.repeat(41)), 'Use 40 characters or fewer.');
	assert.equal(nameError('x'.repeat(40)), '');
	const doc = three(['acme.planner'], ['acme.notes']);
	assert.deepEqual(renameGroup(doc, 'g_reading', '  '), { error: 'Give the group a name.' });
	assert.equal(done(renameGroup(doc, 'g_reading', '  Books  ')).groups[1].name, 'Books');
});

test('moving a group steps over a hidden empty one, never above My apps, and says which ways it can go', () => {
	const doc = read({
		version: 1,
		groups: [
			{ id: MINE, name: 'My apps', collapsed: false, apps: [] },
			{ id: 'g_reading', name: 'Reading', collapsed: false, apps: [{ id: 'acme.notes', by: [] }] },
			{ id: 'g_empty', name: 'Empty', collapsed: false, apps: [] },
			{ id: 'g_tools', name: 'Tools', collapsed: false, apps: [{ id: 'acme.sheets', by: [] }] },
		],
	});
	const drawn = [MINE, 'g_reading', 'g_tools'];
	assert.deepEqual(done(moveGroup(doc, 'g_tools', -1, drawn)).groups.map((group) => group.id), [MINE, 'g_tools', 'g_reading', 'g_empty']);
	assert.deepEqual(done(moveGroup(doc, 'g_reading', 1, drawn)).groups.map((group) => group.id), [MINE, 'g_empty', 'g_tools', 'g_reading']);
	assert.equal(done(moveGroup(doc, 'g_reading', -1, drawn)), doc);
	assert.equal(done(moveGroup(doc, 'g_tools', 1, drawn)), doc);
	assert.deepEqual(canMoveGroup(doc, 'g_reading', drawn), { up: false, down: true });
	assert.deepEqual(canMoveGroup(doc, 'g_tools', drawn), { up: true, down: false });
	assert.deepEqual(canMoveGroup(doc, MINE, drawn), { up: false, down: false });
});

test('a new group id is g_ and ten base-36 characters, different each time', () => {
	const a = newGroupId();
	assert.match(a, /^g_[0-9a-z]{10}$/);
	assert.notEqual(newGroupId(), a);
});

// =============================================================================
// MOVE AN APP
// =============================================================================

test('rule 0, one group per app: a moved app sits in exactly one group, the target', () => {
	const doc = three(['acme.planner'], ['acme.notes'], ['acme.sheets']);
	for (const to of [MINE, 'g_reading', 'g_tools']) {
		const moved = done(moveApp(doc, 'acme.notes', to));
		const holders = moved.groups.filter((group) => group.apps.some((app) => app.id === 'acme.notes')).map((group) => group.id);
		assert.deepEqual(holders, [to]);
	}
});

test('rule 4, a new group can be made holding an app (Move to > New group)', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const made = done(createGroup(doc, 'g_new', 'acme.notes'));
	assert.deepEqual(ids(made), [
		[MINE, ['acme.planner']],
		['g_reading', []],
		['g_tools', []],
		['g_new', ['acme.notes']],
	]);
	assert.equal(made.groups[3].name, 'New group');
});

test('moving an app: before a given tile, or at the end; its marks go with it', () => {
	const doc = three(['acme.planner', 'acme.sheets'], ['acme.notes']);
	doc.groups[1].apps[0].by = ['team:t1'];
	assert.deepEqual(ids(done(moveApp(doc, 'acme.notes', MINE, 'acme.sheets')))[0], [MINE, ['acme.planner', 'acme.notes', 'acme.sheets']]);
	const atEnd = done(moveApp(doc, 'acme.notes', MINE));
	assert.deepEqual(ids(atEnd)[0], [MINE, ['acme.planner', 'acme.sheets', 'acme.notes']]);
	assert.deepEqual(atEnd.groups[0].apps[2].by, ['team:t1']);
	// within its own group
	assert.deepEqual(ids(done(moveApp(doc, 'acme.sheets', MINE, 'acme.planner')))[0], [MINE, ['acme.sheets', 'acme.planner']]);
});

test('moving an app to where it already is, or onto itself, gives the same document', () => {
	const doc = three(['acme.planner', 'acme.sheets'], ['acme.notes']);
	assert.equal(done(moveApp(doc, 'acme.sheets', MINE)), doc);
	assert.equal(done(moveApp(doc, 'acme.planner', MINE, 'acme.sheets')), doc);
	assert.equal(done(moveApp(doc, 'acme.notes', 'g_reading', 'acme.notes')), doc);
	assert.equal(done(moveApp(doc, 'acme.notes', 'g_nothing')), doc);
});

test('moving an app into a collapsed group keeps it collapsed', () => {
	const doc = done(setCollapsed(three(['acme.planner'], ['acme.notes']), 'g_reading', true));
	const moved = done(moveApp(doc, 'acme.planner', 'g_reading'));
	assert.equal(moved.groups[1].collapsed, true);
	assert.deepEqual(ids(moved)[1], ['g_reading', ['acme.notes', 'acme.planner']]);
});

test('an app the document does not hold yet is placed with no marks', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const moved = done(moveApp(doc, 'acme.sheets', 'g_tools'));
	assert.deepEqual(moved.groups[2].apps, [{ id: 'acme.sheets', by: [] }]);
});

test('a drop on a collapsed group puts the app at its end and leaves it collapsed', () => {
	const doc = done(setCollapsed(three(['acme.planner'], ['acme.notes']), 'g_reading', true));
	const dropped = dropResult(doc, 'acme.planner', { gid: 'g_reading', before: null });
	assert.ok('doc' in dropped);
	assert.equal(dropped.doc.groups[1].collapsed, true);
	assert.deepEqual(ids(dropped.doc)[1], ['g_reading', ['acme.notes', 'acme.planner']]);
	assert.equal('renaming' in dropped, false);
});

test('a drop on the well makes a new group holding the app, with its name open for typing', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const dropped = dropResult(doc, 'acme.notes', { well: true });
	assert.ok('doc' in dropped);
	const made = dropped.doc.groups[dropped.doc.groups.length - 1];
	assert.match(made.id, /^g_[0-9a-z]{10}$/);
	assert.equal(dropped.renaming, made.id);
	assert.deepEqual(made.apps.map((app) => app.id), ['acme.notes']);
	assert.equal(made.name, 'New group');
	assert.equal(isWritable(dropped.doc), true);
});
