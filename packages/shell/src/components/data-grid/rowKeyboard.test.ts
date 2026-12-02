// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for the DataGrid's keyboard-row rules: which keys move, activate or
// toggle; where each move lands; where focus goes when its row disappears;
// and which selected rows survive a data replace.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classifyRowKey, focusAfterRemoval, keyboardGridAttributes, nextRowIndex, pageStep, resolveFocusIndex, resolveRefocus, retainedRowIndexes } from './rowKeyboard';

const both = { activatable: true, selectable: true };

// ── keyboardGridAttributes ───────────────────────────────────────────────────

test('a grid without keyboard props adds no container attributes', () => {
	assert.deepEqual(keyboardGridAttributes({ activatable: false, selectable: false, label: 'People' }), {});
});

test('an activate handler names the grid by its title', () => {
	assert.deepEqual(keyboardGridAttributes({ activatable: true, selectable: false, label: 'People' }), { 'aria-label': 'People' });
	assert.deepEqual(keyboardGridAttributes({ activatable: true, selectable: false }), {});
});

test('a selectable grid is multiselectable', () => {
	assert.deepEqual(keyboardGridAttributes({ activatable: false, selectable: true }), { 'aria-multiselectable': true });
});

test('the attributes never set role: Tabulator owns role="grid", and React removing it would strip the grid role', () => {
	for (const activatable of [false, true]) {
		for (const selectable of [false, true]) {
			assert.equal('role' in keyboardGridAttributes({ activatable, selectable, label: 'People' }), false);
		}
	}
});

// ── classifyRowKey ───────────────────────────────────────────────────────────

test('arrow, page and home/end keys move', () => {
	for (const key of ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'] as const) {
		assert.deepEqual(classifyRowKey({ key }, both), { kind: 'move', key });
	}
});

test('Ctrl+Home and Ctrl+End move like Home and End', () => {
	assert.deepEqual(classifyRowKey({ key: 'Home', ctrlKey: true }, both), { kind: 'move', key: 'Home' });
	assert.deepEqual(classifyRowKey({ key: 'End', ctrlKey: true }, both), { kind: 'move', key: 'End' });
});

test('Enter activates only when the grid has an activate handler', () => {
	assert.deepEqual(classifyRowKey({ key: 'Enter' }, both), { kind: 'activate' });
	assert.equal(classifyRowKey({ key: 'Enter' }, { activatable: false, selectable: true }), null);
});

test('Space toggles selection only on a selectable grid', () => {
	assert.deepEqual(classifyRowKey({ key: ' ' }, both), { kind: 'toggle' });
	assert.equal(classifyRowKey({ key: ' ' }, { activatable: true, selectable: false }), null);
});

test('modified keys are left to the browser', () => {
	assert.equal(classifyRowKey({ key: 'ArrowDown', altKey: true }, both), null);
	assert.equal(classifyRowKey({ key: 'ArrowDown', metaKey: true }, both), null);
	assert.equal(classifyRowKey({ key: 'ArrowDown', shiftKey: true }, both), null);
	assert.equal(classifyRowKey({ key: 'ArrowDown', ctrlKey: true }, both), null);
	assert.equal(classifyRowKey({ key: 'Enter', ctrlKey: true }, both), null);
	assert.equal(classifyRowKey({ key: ' ', shiftKey: true }, both), null);
});

test('other keys are not grid keys', () => {
	for (const key of ['Tab', 'Escape', 'ArrowLeft', 'ArrowRight', 'a', 'F2']) {
		assert.equal(classifyRowKey({ key }, both), null, key);
	}
});

// ── nextRowIndex ─────────────────────────────────────────────────────────────

test('ArrowDown and ArrowUp move one row and stop at the ends', () => {
	assert.equal(nextRowIndex('ArrowDown', 0, 5, 3), 1);
	assert.equal(nextRowIndex('ArrowDown', 4, 5, 3), 4);
	assert.equal(nextRowIndex('ArrowUp', 3, 5, 3), 2);
	assert.equal(nextRowIndex('ArrowUp', 0, 5, 3), 0);
});

test('PageDown and PageUp move by the page step and clamp', () => {
	assert.equal(nextRowIndex('PageDown', 0, 20, 5), 5);
	assert.equal(nextRowIndex('PageDown', 17, 20, 5), 19);
	assert.equal(nextRowIndex('PageUp', 12, 20, 5), 7);
	assert.equal(nextRowIndex('PageUp', 2, 20, 5), 0);
});

test('a page step larger than the row count lands on the last or first row', () => {
	assert.equal(nextRowIndex('PageDown', 0, 3, 50), 2);
	assert.equal(nextRowIndex('PageUp', 2, 3, 50), 0);
});

test('a page step below one still moves one row', () => {
	assert.equal(nextRowIndex('PageDown', 1, 5, 0), 2);
	assert.equal(nextRowIndex('PageUp', 1, 5, -4), 0);
});

test('Home and End go to the first and last row from anywhere', () => {
	for (let current = 0; current < 4; current++) {
		assert.equal(nextRowIndex('Home', current, 4, 2), 0);
		assert.equal(nextRowIndex('End', current, 4, 2), 3);
	}
});

test('with no focused row, End goes last and every other key goes first', () => {
	assert.equal(nextRowIndex('ArrowDown', -1, 6, 3), 0);
	assert.equal(nextRowIndex('ArrowUp', -1, 6, 3), 0);
	assert.equal(nextRowIndex('PageDown', -1, 6, 3), 0);
	assert.equal(nextRowIndex('PageUp', -1, 6, 3), 0);
	assert.equal(nextRowIndex('Home', -1, 6, 3), 0);
	assert.equal(nextRowIndex('End', -1, 6, 3), 5);
});

test('a stale index past the end is clamped before moving', () => {
	assert.equal(nextRowIndex('ArrowUp', 9, 4, 2), 2);
	assert.equal(nextRowIndex('ArrowDown', 9, 4, 2), 3);
});

test('a single row stays put', () => {
	for (const key of ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'] as const) {
		assert.equal(nextRowIndex(key, 0, 1, 10), 0, key);
	}
});

test('an empty grid has no target row', () => {
	assert.equal(nextRowIndex('ArrowDown', 0, 0, 3), -1);
	assert.equal(nextRowIndex('End', -1, 0, 3), -1);
});

// ── pageStep ─────────────────────────────────────────────────────────────────

test('the page step is the number of whole rows the viewport shows', () => {
	assert.equal(pageStep(300, 30), 10);
	assert.equal(pageStep(310, 30), 10);
	assert.equal(pageStep(20, 30), 1);
});

test('the page step is one when either size is unknown', () => {
	assert.equal(pageStep(0, 30), 1);
	assert.equal(pageStep(300, 0), 1);
	assert.equal(pageStep(Number.NaN, 30), 1);
});

// ── focusAfterRemoval ────────────────────────────────────────────────────────

test('removing a middle row focuses the row that moved into its place', () => {
	assert.equal(focusAfterRemoval(2, 4), 2);
});

test('removing the first row focuses the new first row', () => {
	assert.equal(focusAfterRemoval(0, 4), 0);
});

test('removing the last row focuses the row before it', () => {
	assert.equal(focusAfterRemoval(4, 4), 3);
});

test('removing the only row leaves nothing to focus', () => {
	assert.equal(focusAfterRemoval(0, 0), -1);
});

test('an unknown removed index focuses the first row', () => {
	assert.equal(focusAfterRemoval(-1, 3), 0);
});

// ── resolveFocusIndex ────────────────────────────────────────────────────────

test('focus follows its row by key when the row survives', () => {
	assert.equal(resolveFocusIndex({ index: 1, key: 'b' }, ['x', 'a', 'c', 'b']), 3);
});

test('focus moves to the neighbour when its keyed row is gone', () => {
	assert.equal(resolveFocusIndex({ index: 1, key: 'b' }, ['a', 'c', 'd']), 1);
	assert.equal(resolveFocusIndex({ index: 2, key: 'c' }, ['a', 'b']), 1);
});

test('rows without keys are followed by position', () => {
	assert.equal(resolveFocusIndex({ index: 2, key: undefined }, [undefined, undefined, undefined]), 2);
	assert.equal(resolveFocusIndex({ index: 2, key: null }, [undefined, undefined]), 1);
});

test('a missing key never matches a keyless row', () => {
	assert.equal(resolveFocusIndex({ index: 0, key: undefined }, ['a', undefined]), 0);
});

test('focus has no target once every row is gone', () => {
	assert.equal(resolveFocusIndex({ index: 0, key: 'a' }, []), -1);
});

// ── resolveRefocus ───────────────────────────────────────────────────────────

/** Keys from..to inclusive. */
function range(from: number, to: number): number[] {
	return Array.from({ length: to - from + 1 }, (_, i) => from + i);
}

test('a removed row alone on the last page hands focus to the row before it once the grid falls back a page', () => {
	// 21 rows, 10 a page: row 21 (order 20) is removed and page 2 shows 11-20.
	assert.equal(resolveRefocus({ index: 0, key: 21, order: 20 }, range(11, 20), range(1, 20)), 9);
});

test('a removed row hands focus to the row now in its place, even when that row came from the next page', () => {
	const page2 = [...range(11, 14), ...range(16, 21)];
	assert.equal(resolveRefocus({ index: 4, key: 15, order: 14 }, page2, [...range(1, 14), ...range(16, 21)]), 4);
});

test('while the page shown is empty but rows remain, refocus waits for the page fallback', () => {
	assert.equal(resolveRefocus({ index: 0, key: 21, order: 20 }, [], range(1, 20)), 'wait');
});

test('refocus has no target once every row is gone', () => {
	assert.equal(resolveRefocus({ index: 0, key: 1, order: 0 }, [], []), -1);
});

test('a surviving row is followed by key, on whatever page it is shown', () => {
	assert.equal(resolveRefocus({ index: 3, key: 4, order: 3 }, [9, 4, 7], range(1, 9)), 1);
});

test('without a known order, or without keys, refocus falls back to the position on the page', () => {
	assert.equal(resolveRefocus({ index: 1, key: 'b' }, ['a', 'c', 'd'], ['a', 'c', 'd']), 1);
	assert.equal(resolveRefocus({ index: 2, key: undefined, order: 12 }, [undefined, undefined], [undefined, undefined]), 1);
});

// ── retainedRowIndexes ───────────────────────────────────────────────────────

test('selected rows whose keys survive are kept, in row order', () => {
	assert.deepEqual(retainedRowIndexes(['c', 'a'], ['a', 'b', 'c']), [0, 2]);
});

test('selected rows whose keys are gone are dropped', () => {
	assert.deepEqual(retainedRowIndexes(['a', 'z'], ['a', 'b']), [0]);
});

test('keyless rows are never kept', () => {
	assert.deepEqual(retainedRowIndexes([undefined, null], [undefined, null, 'a']), []);
});

test('an empty selection keeps nothing', () => {
	assert.deepEqual(retainedRowIndexes([], ['a', 'b']), []);
});
