// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classifyRowKey, keyboardGridAttributes, nextRowIndex, pageStep, resolveFocusIndex } from './rowKeyboard';

const on = { activatable: true };

test('keyboardGridAttributes: none for a plain grid, a label when activatable, never a role', () => {
	assert.deepEqual(keyboardGridAttributes({ activatable: false, label: 'People' }), {});
	assert.deepEqual(keyboardGridAttributes({ activatable: true, label: 'People' }), { 'aria-label': 'People' });
	assert.deepEqual(keyboardGridAttributes({ activatable: true }), {});
});

test('classifyRowKey: move keys, Ctrl only with Home/End, Enter gated by the grid, other keys, modifiers and a repeated Enter ignored', () => {
	for (const key of ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'] as const) {
		assert.deepEqual(classifyRowKey({ key }, on), { kind: 'move', key });
	}
	assert.deepEqual(classifyRowKey({ key: 'End', ctrlKey: true }, on), { kind: 'move', key: 'End' });
	assert.deepEqual(classifyRowKey({ key: 'Enter' }, on), { kind: 'activate' });
	assert.equal(classifyRowKey({ key: 'Enter' }, { activatable: false }), null);
	const ignored = [{ key: 'ArrowDown', altKey: true }, { key: 'ArrowDown', metaKey: true }, { key: 'ArrowDown', shiftKey: true }, { key: 'ArrowDown', ctrlKey: true }, { key: 'Enter', ctrlKey: true }, { key: 'Enter', repeat: true }, { key: 'Tab' }, { key: 'ArrowLeft' }, { key: ' ' }];
	for (const event of ignored) assert.equal(classifyRowKey(event, on), null, JSON.stringify(event));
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

test('resolveFocusIndex: same row by key (by its rank among rows repeating the key), else the neighbour by position; a missing key never matches', () => {
	assert.equal(resolveFocusIndex({ index: 1, key: 'b' }, ['x', 'a', 'c', 'b']), 3);
	assert.equal(resolveFocusIndex({ index: 1, key: 'b' }, ['a', 'c', 'd']), 1);
	assert.equal(resolveFocusIndex({ index: 2, key: 'c' }, ['a', 'b']), 1);
	assert.equal(resolveFocusIndex({ index: 0, key: undefined }, ['a', undefined]), 0);
	assert.equal(resolveFocusIndex({ index: 3, key: 7 }, [0, 7, 2, 7, 4]), 3);
	assert.equal(resolveFocusIndex({ index: 2, key: 7, rank: 1 }, [9, 1, 7, 7, 3]), 3);
	assert.equal(resolveFocusIndex({ index: 2, key: 7, rank: 1 }, [1, 7, 3]), 1);
	assert.equal(resolveFocusIndex({ index: -1, key: 'z' }, ['a', 'b']), 0);
	assert.equal(resolveFocusIndex({ index: 0, key: 'a' }, []), -1);
});
