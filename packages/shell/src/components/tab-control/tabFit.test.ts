// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createTabFocus, fitTabs, measureKey, visibleTabs } from './tabFit';

// Five 50px tabs: all five need 258px (four 2px gaps); the chevron takes 24px.
const widths = [50, 50, 50, 50, 50];

test('every tab shows when the strip is wide enough', () => {
	assert.deepEqual(fitTabs(widths, 258, 4), [0, 1, 2, 3, 4]);
});

test('an overflowing strip shows the leading tabs that fit beside the chevron', () => {
	assert.deepEqual(fitTabs(widths, 180, 1), [0, 1, 2]);
	assert.deepEqual(fitTabs(widths, 180, -1), [0, 1, 2]);
});

test('an active tab past the fit stays visible in place of a leading tab', () => {
	assert.deepEqual(fitTabs(widths, 180, 4), [0, 1, 4]);
	assert.deepEqual(fitTabs([50, 50, 120], 180, 2), [2]);
});

test('one tab always shows, even when nothing fits', () => {
	assert.deepEqual(fitTabs(widths, 30, -1), [0]);
	assert.deepEqual(fitTabs(widths, 30, 3), [3]);
});

// =============================================================================
// TabControl's fit: the active entry by id, nothing hidden until measured
// =============================================================================

const entries = ['a', 'b', 'c', 'd', 'e'].map((id) => ({ id }));

test('the strip keeps the active entry, found by its id, in view', () => {
	assert.deepEqual([...visibleTabs(entries, 'e', widths, 180)!], [0, 1, 4]);
	assert.deepEqual([...visibleTabs(entries, 'none', widths, 180)!], [0, 1, 2]);
});

test('every tab shows (no fit) on the measure pass or with stale widths', () => {
	assert.equal(visibleTabs(entries, 'e', widths, null), null);
	assert.equal(visibleTabs(entries, 'e', [50, 50], 180), null);
});

test('the tabs are re-measured when close or add buttons come or go, not only when the entries change', () => {
	const keys = [measureKey('a', false, false), measureKey('a', true, false), measureKey('a', false, true), measureKey('b', false, false)];
	assert.equal(new Set(keys).size, 4);
	assert.equal(measureKey('a', true, true), measureKey('a', true, true));
});

// =============================================================================
// Focus after a close
// =============================================================================

/** A focusable stand-in that records focus into `doc`. */
function el(name: string, doc: { activeElement: unknown; body: unknown }): { name: string; focus: () => void } {
	const node = { name, focus: () => (doc.activeElement = node) };
	return node;
}

test('after a close removes the focused tab, focus goes to the active tab, or the add button when none is left', () => {
	const doc = { activeElement: null as unknown, body: {} };
	const [a, b, add] = [el('a', doc), el('b', doc), el('add', doc)];
	const focus = createTabFocus();
	focus.markClosing('c');
	doc.activeElement = doc.body;
	focus.afterEntriesChange(['a', 'b'], [a, b], 1, add, doc);
	assert.equal(doc.activeElement, b);

	focus.markClosing('b');
	doc.activeElement = doc.body;
	focus.afterEntriesChange([], [], -1, add, doc);
	assert.equal(doc.activeElement, add);
});

test('focus stays put when the entries change without a close, or the host moved focus itself', () => {
	const doc = { activeElement: null as unknown, body: {} };
	const [a, add, elsewhere] = [el('a', doc), el('add', doc), el('elsewhere', doc)];
	const focus = createTabFocus();
	doc.activeElement = doc.body;
	focus.afterEntriesChange(['a'], [a], 0, add, doc);
	assert.equal(doc.activeElement, doc.body);

	focus.markClosing('b');
	doc.activeElement = elsewhere;
	focus.afterEntriesChange(['a'], [a], 0, add, doc);
	assert.equal(doc.activeElement, elsewhere);
});

test('a declined close (the host kept the entry) moves no focus when the entries later change', () => {
	const doc = { activeElement: null as unknown, body: {} };
	const [a, b, add] = [el('a', doc), el('b', doc), el('add', doc)];
	const focus = createTabFocus();
	focus.markClosing('b');
	doc.activeElement = doc.body;
	focus.afterEntriesChange(['a', 'b', 'c'], [a, b, el('c', doc)], 1, add, doc);
	assert.equal(doc.activeElement, doc.body);
});
