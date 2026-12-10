// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createTabFocus, fitTabs, measureKey } from './tabFit';

test('an active tab past the fit stays visible in place of a leading tab', () => {
	// Five 50px tabs need 258px (four 2px gaps); the chevron takes 24px.
	assert.deepEqual(fitTabs([50, 50, 50, 50, 50], 180, 1), [0, 1, 2]);
	assert.deepEqual(fitTabs([50, 50, 50, 50, 50], 180, 3), [0, 1, 3]);
	assert.deepEqual(fitTabs([50, 50, 50, 50, 50], 180, 4), [0, 1, 4]);
});

test('the tabs are re-measured when close or add buttons come or go, not only when the entries change', () => {
	const keys = [measureKey('a', false, false), measureKey('a', true, false), measureKey('a', false, true), measureKey('b', false, false)];
	assert.equal(new Set(keys).size, 4);
});

// A document whose focus each test drops to the body, and focusable stand-ins that record focus into it.
const doc: { activeElement: unknown; body: unknown } = { activeElement: null, body: {} };
const el = (): { focus: () => void } => {
	const node = { focus: () => (doc.activeElement = node) };
	return node;
};

test('after a close removes the focused tab, focus goes to the active tab, or the add button when none is left', () => {
	const [a, b, add] = [el(), el(), el()];
	const focus = createTabFocus();
	doc.activeElement = doc.body;
	focus.markClosing('c');
	focus.afterEntriesChange(['a', 'b'], [a, b], 1, add, doc);
	assert.equal(doc.activeElement, b);

	doc.activeElement = doc.body;
	focus.markClosing('b');
	focus.afterEntriesChange([], [], -1, add, doc);
	assert.equal(doc.activeElement, add);
});

test('a declined close (the host kept the entry) or one after which the host moved focus moves no focus', () => {
	const focus = createTabFocus();
	doc.activeElement = doc.body;
	focus.markClosing('b');
	focus.afterEntriesChange(['a', 'b'], [el(), el()], 1, el(), doc);
	assert.equal(doc.activeElement, doc.body);

	const host = el();
	host.focus();
	focus.markClosing('c');
	focus.afterEntriesChange(['a', 'b'], [el(), el()], 1, el(), doc);
	assert.equal(doc.activeElement, host);
});

test('an arrow onto a tab that only shows after the render gets focus then', () => {
	const [a, b] = [el(), el()];
	const focus = createTabFocus();
	a.focus();
	focus.focusTab(['a', 'b'], [a, null], 1);
	focus.afterRender(['a', 'b'], [a, b], doc);
	assert.equal(doc.activeElement, b);

	// The re-render hid the tab that had focus, so focus fell to the body.
	focus.focusTab(['a', 'b'], [a, null], 1);
	doc.activeElement = doc.body;
	focus.afterRender(['a', 'b'], [a, b], doc);
	assert.equal(doc.activeElement, b);
});
