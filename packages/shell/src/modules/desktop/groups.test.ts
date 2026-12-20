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
import { COPY, MINE, NAME_MAX, appCount, drawnGroups, isWritable, readLayout, showGroups, showHeadings, type LayoutDoc } from './groups';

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
