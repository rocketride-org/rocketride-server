// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the logic behind useDesktopLayout (desktopEdit.ts):
 * each change sends one write, a refusal sends none and says why, a failed
 * save puts the server's layout back, and the own copy is dropped once the
 * server catches up. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { EDIT_START, applyEdit, reconcile, settle, shownLayout, type EditOp, type EditState } from './desktopEdit';
import { MINE, createGroup, deleteGroup, moveGroup, readLayout, renameGroup, setCollapsed, type LayoutDoc } from './groups';

// =============================================================================
// FIXTURES
// =============================================================================

/**
 * The server's layout: My apps [Planner], Reading [Notes], Tools [Sheets].
 *
 * @param rev - Its rev.
 * @returns The tidy document.
 */
function server(rev = 7): LayoutDoc {
	const doc = readLayout({
		version: 1,
		rev,
		push: true,
		groups: [
			{ id: MINE, name: 'My apps', collapsed: false, apps: [{ id: 'acme.planner', by: ['me'] }] },
			{ id: 'g_reading', name: 'Reading', collapsed: false, apps: [{ id: 'acme.notes', by: ['me'] }] },
			{ id: 'g_tools', name: 'Tools', collapsed: false, apps: [{ id: 'acme.sheets', by: ['me'] }] },
		],
	});
	assert.ok(doc);
	return doc;
}

const DRAWN = [MINE, 'g_reading', 'g_tools'];

/** One of each change a person can make. */
const CHANGES: Array<[string, EditOp]> = [
	['collapse', (doc) => setCollapsed(doc, 'g_reading', true)],
	['rename', (doc) => renameGroup(doc, 'g_reading', 'Books')],
	['new', (doc) => createGroup(doc, 'g_new')],
	['move up', (doc) => moveGroup(doc, 'g_tools', -1, DRAWN)],
	['move down', (doc) => moveGroup(doc, 'g_reading', 1, DRAWN)],
	['delete', (doc) => deleteGroup(doc, 'g_reading')],
];

// =============================================================================
// TESTS
// =============================================================================

test('collapse, rename, new, move up, move down and delete each send exactly one write: the version and groups, with the server rev', () => {
	const doc = server();
	for (const [name, op] of CHANGES) {
		const step = applyEdit(EDIT_START, doc, op);
		assert.ok(step.send, `${name} sent nothing`);
		assert.deepEqual(Object.keys(step.send.layout).sort(), ['groups', 'version'], name);
		assert.equal(step.send.rev, 7, name);
		assert.equal(step.state.busy, true, name);
		assert.equal(shownLayout(step.state, doc), step.state.local, `${name}: the own copy shows`);
	}
});

test('two quick changes chain: the second runs on the first one\'s layout', () => {
	const doc = server();
	const first = applyEdit(EDIT_START, doc, (d) => renameGroup(d, 'g_reading', 'Books'));
	const second = applyEdit(first.state, doc, (d) => setCollapsed(d, 'g_reading', true));
	assert.equal(second.send?.layout.groups[1].name, 'Books');
	assert.equal(second.send?.layout.groups[1].collapsed, true);
});

test('a refused change sends nothing and shows why', () => {
	const doc = server();
	const step = applyEdit(EDIT_START, doc, (d) => deleteGroup(d, MINE));
	assert.equal(step.send, undefined);
	assert.equal(step.toast, "My apps can't be deleted.");
	assert.equal(step.state, EDIT_START);

	const empty = applyEdit(EDIT_START, doc, (d) => renameGroup(d, 'g_reading', ''));
	assert.equal(empty.send, undefined);
	assert.equal(empty.toast, 'Give the group a name.');
});

test('a change that changes nothing sends nothing; with no layout nothing runs', () => {
	const doc = server();
	assert.equal(applyEdit(EDIT_START, doc, (d) => setCollapsed(d, 'g_reading', false)).send, undefined);
	let ran = false;
	const none = applyEdit(EDIT_START, null, (d) => {
		ran = true;
		return { doc: d };
	});
	assert.equal(ran, false);
	assert.equal(none.send, undefined);
});

test('a layout that may not be written is never sent', () => {
	const doc = server();
	const step = applyEdit(EDIT_START, doc, (d) => ({ doc: { ...d, groups: d.groups.slice(1) } }));
	assert.equal(step.send, undefined);
	assert.equal(step.state, EDIT_START);
});

test('a delete shows its sentence', () => {
	const step = applyEdit(EDIT_START, server(), (d) => deleteGroup(d, 'g_reading'));
	assert.equal(step.toast, 'Deleted Reading. Its apps are in My apps.');
});

test('a failed save drops the own copy, so the server\'s layout shows, with one message', () => {
	const doc = server();
	const step = applyEdit(EDIT_START, doc, (d) => renameGroup(d, 'g_reading', 'Books'));
	const after = settle(step.state, 'failed', doc);
	assert.equal(shownLayout(after.state, doc), doc);
	assert.equal(after.state.busy, false);
	assert.equal(after.toast, "Couldn't save that change. Try again.");
});

test('a landed save keeps the own copy until the server catches up, and the next change sends the new rev', () => {
	const doc = server(7);
	const step = applyEdit(EDIT_START, doc, (d) => renameGroup(d, 'g_reading', 'Books'));
	const saved = settle(step.state, 'saved', doc, 8);
	assert.equal(saved.toast, undefined);
	assert.equal(saved.state.savedRev, 8);
	assert.ok(saved.state.local, 'the own copy stays until the push');
	assert.equal(applyEdit(saved.state, doc, (d) => setCollapsed(d, 'g_tools', true)).send?.rev, 8);

	// the push arrives: the server's layout shows
	const pushed = server(8);
	assert.equal(reconcile(saved.state, pushed).local, null);
	// another device went past it: the server's layout shows too
	assert.equal(reconcile(saved.state, server(9)).local, null);
	// a push that came before the answer: dropped on settle
	assert.equal(settle(step.state, 'saved', pushed, 8).state.local, null);
});

test('the own copy is kept while a save is in flight, whatever the server says', () => {
	const doc = server(7);
	const step = applyEdit(EDIT_START, doc, (d) => renameGroup(d, 'g_reading', 'Books'));
	const state: EditState = step.state;
	assert.equal(reconcile(state, server(9)), state);
});
