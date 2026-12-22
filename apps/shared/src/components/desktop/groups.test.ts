// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's group logic (groups.ts): reading the
 * stored layout into a tidy document, which groups the Desktop draws, and
 * the words they show. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import {
	MINE,
	GROUPS_MAX,
	NAME_MAX,
	canMoveGroup,
	createGroup,
	deleteGroup,
	drawnGroups,
	dropResult,
	moveApp,
	moveGroup,
	onShownApps,
	readLayout,
	renameGroup,
	setCollapsed,
	showGroups,
	withShownApps,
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

test('rule 3, My apps is always first and never missing', () => {
	// second in the stored order: moved first
	const raw = stored();
	(raw.groups as unknown[]).reverse();
	const before = JSON.stringify(raw);
	assert.deepEqual(
		ids(read(raw)).map(([id]) => id),
		[MINE, 'g_reading']
	);
	assert.equal(JSON.stringify(raw), before, 'reading changed the stored layout');
	// missing: added, empty
	const missing = read({ version: 1, groups: [{ id: 'g_tools', name: 'Tools', collapsed: false, apps: [] }] });
	assert.deepEqual(missing.groups[0], { id: MINE, name: 'My apps', collapsed: false, apps: [] });
	// two of them: the first wins
	const twice = stored();
	(twice.groups as unknown[]).push({ id: MINE, name: 'Again', collapsed: false, apps: [] });
	assert.equal(read(twice).groups.filter((group) => group.id === MINE).length, 1);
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

test('bad group and app shapes and unknown keys are dropped, and repeated group ids keep the first', () => {
	const doc = read({
		version: 1,
		groups: [{ id: MINE, name: 'My apps', collapsed: false, apps: [{ id: 'acme.notes', by: [] }, 'acme.sheets', { by: [] }, { id: '' }] }, null, { id: 'g_a', name: 'Reading', apps: 'no' }, { id: 7, name: 'Tools', apps: [] }, { name: 'Tools', apps: [] }, { id: 'g_tools', name: 'Tools', collapsed: false, apps: [{ id: 'acme.planner', by: [] }], color: 'red', x: 10 }, { id: 'g_tools', name: 'Tools again', collapsed: false, apps: [{ id: 'acme.sheets', by: [] }] }],
	});
	assert.deepEqual(ids(doc), [
		[MINE, ['acme.notes']],
		['g_tools', ['acme.planner']],
	]);
	assert.deepEqual(doc.groups[1], { id: 'g_tools', name: 'Tools', collapsed: false, apps: [{ id: 'acme.planner', by: [] }] });
});

test('names are trimmed and cut to 40, an empty one takes the default, and collapsed is a boolean', () => {
	const long = 'R'.repeat(NAME_MAX + 5);
	const doc = read({
		version: 1,
		groups: [
			{ id: MINE, name: '   ', collapsed: 'yes', apps: [] },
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

test('top-level extras are kept on read, and rev only when it is a number', () => {
	const doc = read({ ...stored(), push: true });
	assert.equal(doc.push, true);
	assert.equal(doc.rev, 3);
	assert.equal(read({ ...stored(), rev: 'x' }).rev, undefined);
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
});

test('drawn groups: empty ones (My apps too) hidden at rest, shown while editing or during a drag; My apps alone on an empty Desktop', () => {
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
		['g_reading']
	);
	assert.deepEqual(
		drawnGroups(shown, { editing: false, dragging: 'acme.notes' }).map((group) => group.id),
		[MINE, 'g_reading', 'g_tools']
	);
	assert.deepEqual(
		drawnGroups(shown, { editing: true, dragging: null }).map((group) => group.id),
		[MINE, 'g_reading', 'g_tools']
	);
	assert.deepEqual(
		drawnGroups(showGroups(doc, []), { editing: false, dragging: null }).map((group) => group.id),
		[MINE]
	);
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

/** Every edit a person can make. */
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

test('rule 4, a new group goes at the end, named New group, never above My apps', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const made = done(createGroup(doc, 'g_new'));
	assert.deepEqual(made.groups.map((group) => group.id), [MINE, 'g_reading', 'g_tools', 'g_new']);
	assert.deepEqual(made.groups[3], { id: 'g_new', name: 'New group', collapsed: false, apps: [] });
	// an id already there makes nothing
	assert.equal(done(createGroup(doc, 'g_reading')), doc);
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
		// What the server accepts: My apps first and only first, a short id, a flag, and apps as {id, by}
		assert.deepEqual(result.doc.groups.map((group) => group.id === MINE), result.doc.groups.map((_, at) => at === 0), name);
		for (const group of result.doc.groups) {
			assert.match(group.id, /^[A-Za-z0-9_-]{1,40}$/, name);
			assert.deepEqual(Object.keys(group).sort(), ['apps', 'collapsed', 'id', 'name'], name);
			assert.equal(typeof group.collapsed, 'boolean', name);
			for (const app of group.apps) assert.deepEqual(Object.keys(app).sort(), ['by', 'id'], name);
		}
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
	const doc = three(['acme.planner'], ['acme.notes']);
	assert.deepEqual(renameGroup(doc, 'g_reading', '  '), { error: 'Give the group a name.' });
	assert.deepEqual(renameGroup(doc, 'g_reading', 'R'.repeat(NAME_MAX + 1)), { error: 'Use 40 characters or fewer.' });
	// Counted in characters, as the server counts them
	assert.equal(done(renameGroup(doc, 'g_reading', '\u{1F600}'.repeat(NAME_MAX))).groups[1].name.length, NAME_MAX * 2);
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

// =============================================================================
// MOVE AN APP
// =============================================================================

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

test('an app the document does not hold yet is placed with no marks', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const moved = done(moveApp(doc, 'acme.sheets', 'g_tools'));
	assert.deepEqual(moved.groups[2].apps, [{ id: 'acme.sheets', by: [] }]);
});

test('a move among the apps My apps draws without the document holding them lands where the tiles show it', () => {
	const doc = three(['acme.planner'], ['acme.notes']);
	const apps = [PLANNER, NOTES, SHEETS];
	// Drawn: My apps [Planner, Sheets]. Planner to the end goes after Sheets, its marks with it
	const moved = done(onShownApps(doc, apps, (d) => moveApp(d, 'acme.planner', MINE)));
	assert.deepEqual(ids(moved)[0], [MINE, ['acme.sheets', 'acme.planner']]);
	assert.deepEqual(moved.groups[0].apps[1].by, ['me']);
	assert.deepEqual(moved.groups[0].apps[0].by, []);
	// A move that changes nothing gives back the document it was handed
	assert.equal(done(onShownApps(doc, apps, (d) => moveApp(d, 'acme.sheets', MINE))), doc);
	// Holding every drawn app already: the same document
	assert.equal(withShownApps(doc, [PLANNER, NOTES]), doc);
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
});

test('a Desktop holds at most 50 groups, so a 51st is never sent', () => {
	let doc = three(['acme.planner'], ['acme.notes']);
	for (let i = doc.groups.length; i < GROUPS_MAX; i++) doc = done(createGroup(doc, `g_${i}`));
	assert.equal(doc.groups.length, GROUPS_MAX);
	assert.deepEqual(createGroup(doc, 'g_more'), { error: 'A Desktop holds at most 50 groups.' });
	assert.deepEqual(dropResult(doc, 'acme.notes', { well: true }), { error: 'A Desktop holds at most 50 groups.' });
});
