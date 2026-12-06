// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classifyRowKey, keyboardGridAttributes, nextRowIndex, pageStep, resolveFocusIndex, resolveRefocus, retainedRowIndexes } from './rowKeyboard';

const both = { activatable: true, selectable: true };

test('keyboardGridAttributes: none for a plain grid, a label when activatable, multiselectable when selectable, never a role', () => {
	assert.deepEqual(keyboardGridAttributes({ activatable: false, selectable: false, label: 'People' }), {});
	assert.deepEqual(keyboardGridAttributes({ activatable: true, selectable: false, label: 'People' }), { 'aria-label': 'People' });
	assert.deepEqual(keyboardGridAttributes({ activatable: false, selectable: true }), { 'aria-multiselectable': true });
	assert.deepEqual(keyboardGridAttributes({ activatable: true, selectable: true, label: 'People' }), { 'aria-label': 'People', 'aria-multiselectable': true });
});

test('classifyRowKey: move keys, Ctrl only with Home/End, Enter and Space gated by the grid, other keys and modifiers ignored', () => {
	for (const key of ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'] as const) {
		assert.deepEqual(classifyRowKey({ key }, both), { kind: 'move', key });
	}
	assert.deepEqual(classifyRowKey({ key: 'End', ctrlKey: true }, both), { kind: 'move', key: 'End' });
	assert.deepEqual(classifyRowKey({ key: 'Enter' }, both), { kind: 'activate' });
	assert.deepEqual(classifyRowKey({ key: ' ' }, both), { kind: 'toggle' });
	assert.equal(classifyRowKey({ key: 'Enter' }, { activatable: false, selectable: true }), null);
	assert.equal(classifyRowKey({ key: ' ' }, { activatable: true, selectable: false }), null);
	const ignored = [{ key: 'ArrowDown', altKey: true }, { key: 'ArrowDown', metaKey: true }, { key: 'ArrowDown', shiftKey: true }, { key: 'ArrowDown', ctrlKey: true }, { key: 'Enter', ctrlKey: true }, { key: 'Tab' }, { key: 'ArrowLeft' }];
	for (const event of ignored) assert.equal(classifyRowKey(event, both), null, JSON.stringify(event));
});

test('nextRowIndex: moves clamp at both ends, pages by the step (at least one), and handles no focus, stale and empty', () => {
	const cases: [Parameters<typeof nextRowIndex>, number][] = [
		[['ArrowDown', 0, 5, 3], 1],
		[['ArrowDown', 4, 5, 3], 4],
		[['ArrowUp', 0, 5, 3], 0],
		[['PageDown', 0, 20, 5], 5],
		[['PageDown', 17, 20, 5], 19],
		[['PageUp', 12, 20, 5], 7],
		[['PageUp', 2, 20, 5], 0],
		[['PageDown', 1, 5, 0], 2],
		[['Home', 3, 4, 2], 0],
		[['End', 0, 4, 2], 3],
		[['ArrowUp', -1, 6, 3], 0],
		[['End', -1, 6, 3], 5],
		[['ArrowUp', 9, 4, 2], 2],
		[['ArrowDown', 0, 0, 3], -1],
	];
	for (const [args, want] of cases) assert.equal(nextRowIndex(...args), want, args.join(' '));
});

test('pageStep: whole rows in the viewport, one when a size is unknown', () => {
	assert.equal(pageStep(310, 30), 10);
	assert.equal(pageStep(20, 30), 1);
	assert.equal(pageStep(0, 30), 1);
	assert.equal(pageStep(300, 0), 1);
});

test('resolveFocusIndex: same row by key, else the neighbour by position; a missing key never matches', () => {
	assert.equal(resolveFocusIndex({ index: 1, key: 'b' }, ['x', 'a', 'c', 'b']), 3);
	assert.equal(resolveFocusIndex({ index: 1, key: 'b' }, ['a', 'c', 'd']), 1);
	assert.equal(resolveFocusIndex({ index: 2, key: 'c' }, ['a', 'b']), 1);
	assert.equal(resolveFocusIndex({ index: 0, key: undefined }, ['a', undefined]), 0);
	assert.equal(resolveFocusIndex({ index: -1, key: 'z' }, ['a', 'b']), 0);
	assert.equal(resolveFocusIndex({ index: 0, key: 'a' }, []), -1);
});

/** Keys from..to inclusive. */
function range(from: number, to: number): number[] {
	return Array.from({ length: to - from + 1 }, (_, i) => from + i);
}

test('resolveRefocus: the neighbour in the whole row order across pages, waiting while the page shown is empty', () => {
	// 21 rows, 10 a page: row 21 (order 20) removed, page 2 now shows 11-20.
	assert.equal(resolveRefocus({ index: 0, key: 21, order: 20 }, range(11, 20), range(1, 20)), 9);
	assert.equal(resolveRefocus({ index: 4, key: 15, order: 14 }, [...range(11, 14), ...range(16, 21)], [...range(1, 14), ...range(16, 21)]), 4);
	assert.equal(resolveRefocus({ index: 0, key: 21, order: 20 }, [], range(1, 20)), 'wait');
	assert.equal(resolveRefocus({ index: 0, key: 1, order: 0 }, [], []), -1);
	assert.equal(resolveRefocus({ index: 3, key: 4, order: 3 }, [9, 4, 7], range(1, 9)), 1);
	assert.equal(resolveRefocus({ index: 2, key: undefined, order: 12 }, [undefined, undefined], [undefined, undefined]), 1);
});

test('retainedRowIndexes: selected keys that survive, in row order; keyless rows never kept', () => {
	assert.deepEqual(retainedRowIndexes(['c', 'z', 'a'], ['a', 'b', 'c']), [0, 2]);
	assert.deepEqual(retainedRowIndexes([undefined, null], [undefined, null, 'a']), []);
});
