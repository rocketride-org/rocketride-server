// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRowFocusKeeper } from './rowKeyboardWiring';
import type { RememberedRowFocus } from './rowKeyboardWiring';
import { fakeElement, fakeRows } from './testRowFakes';
import type { FakeRow } from './testRowFakes';

/** A grid showing `initial` with the row at `focusedIndex` focused. */
function keeperHost(initial: FakeRow[], focusedIndex: number) {
	const focused = initial[focusedIndex];
	const state = {
		rows: initial,
		remembered: { el: focused.el, index: focusedIndex, key: focused.key } as RememberedRowFocus,
		active: focused.el as unknown,
		calls: [] as string[],
		focusOptions: [] as unknown[],
		undrawn: [] as FakeRow[],
	};
	const host = {
		remembered: () => state.remembered,
		hasFocus: (el: unknown) => state.active === el,
		focusIsFree: () => state.active === null,
		rows: () => state.rows,
		focusRow: (row: FakeRow, options?: { scroll?: boolean }) => {
			state.calls.push(`row:${String(row.key)}`);
			state.focusOptions.push(options);
			if (!state.undrawn.includes(row)) state.active = row.el;
		},
		focusHolder: () => state.calls.push('holder'),
		isDrawn: (el: unknown) => !state.undrawn.some((row) => row.el === el),
	};
	return { state, keeper: createRowFocusKeeper(host) };
}

/** A redraw: the old row elements leave the DOM, so focus drops to the body. */
function redraw(h: ReturnType<typeof keeperHost>, rows: FakeRow[]): void {
	h.keeper.capture();
	h.keeper.renderStarted();
	h.state.rows = rows;
	h.state.active = null;
	h.keeper.renderComplete();
}

test('the keeper refocuses the neighbour of a removed row, unscrolled, or the holder when none is left or drawn', () => {
	const rows = fakeRows(1, 2, 3);
	const h = keeperHost(rows, 1);
	redraw(h, [rows[0], rows[2]]);
	assert.deepEqual(h.state.calls, ['row:3']);
	assert.deepEqual(h.state.focusOptions, [{ scroll: false }]);
	const undrawn = keeperHost(fakeRows(1, 2, 3), 1);
	const next = fakeRows(1, 2, 3);
	undrawn.state.undrawn = [next[1]];
	redraw(undrawn, next);
	assert.deepEqual(undrawn.state.calls, ['row:2', 'holder']);
	const only = keeperHost(fakeRows(1), 0);
	redraw(only, []);
	assert.deepEqual(only.state.calls, ['holder']);
});

test('a row that survives the redraw keeps focus itself, even when another row repeats its id', () => {
	const rows = fakeRows(1, 7, 7, 3);
	const removed = keeperHost(rows, 2);
	redraw(removed, rows.slice(1));
	assert.equal(removed.state.active, rows[2].el);
	const sorted = keeperHost(rows, 1);
	redraw(sorted, [rows[3], rows[2], rows[1]]);
	assert.equal(sorted.state.active, rows[1].el);
});

test('the remembered row follows a redraw while the holder has focus, so a later data replace finds the same record', () => {
	const rows = fakeRows(1, 7, 7, 3);
	const h = keeperHost(rows, 2);
	h.state.remembered.rank = 1;
	h.state.active = fakeElement();
	h.keeper.renderStarted();
	h.state.rows = [rows[2], rows[1], rows[0], rows[3]];
	h.keeper.renderComplete();
	const replaced = fakeRows(7, 7, 1, 3);
	h.keeper.capture();
	h.keeper.renderStarted();
	h.state.rows = replaced;
	h.keeper.renderComplete();
	assert.equal(h.state.remembered.el, replaced[0].el);
	assert.deepEqual(h.state.calls, []);
});

test('a remembered row that is filtered out while focus is elsewhere stays remembered, so it is the row again once it is back', () => {
	const rows = fakeRows(1, 2, 3, 4);
	const h = keeperHost(rows, 1);
	h.state.active = fakeElement();
	h.keeper.renderStarted();
	h.state.rows = [rows[0], rows[2], rows[3]];
	h.keeper.renderComplete();
	assert.equal(h.state.remembered.key, 2);
});

test('nested renders refocus once, when the outermost completes', () => {
	const rows = fakeRows(1, 2, 3);
	const h = keeperHost(rows, 1);
	h.keeper.renderStarted();
	h.keeper.renderStarted();
	h.state.active = null;
	h.state.rows = [rows[0], rows[2]];
	h.keeper.renderComplete();
	assert.deepEqual(h.state.calls, []);
	h.keeper.renderComplete();
	assert.deepEqual(h.state.calls, ['row:3']);
});

test('the keeper leaves focus alone when no row had it or it moved elsewhere during the render', () => {
	const unfocused = keeperHost(fakeRows(1, 2), 0);
	unfocused.state.active = fakeElement();
	unfocused.keeper.renderStarted();
	unfocused.state.active = null;
	unfocused.keeper.renderComplete();
	assert.deepEqual(unfocused.state.calls, []);
	const left = keeperHost(fakeRows(1, 2), 0);
	left.keeper.renderStarted();
	left.state.active = fakeElement();
	left.keeper.renderComplete();
	assert.deepEqual(left.state.calls, []);
});

test('scrolling the focused row out of the drawn rows moves focus to the holder, and only then, never during a redraw', () => {
	const rows = fakeRows(1, 2, 3);
	const h = keeperHost(rows, 1);
	h.state.active = null;
	h.keeper.scrolled();
	h.state.undrawn = [rows[1]];
	h.state.active = fakeElement();
	h.keeper.scrolled();
	assert.deepEqual(h.state.calls, []);
	h.state.active = null;
	h.keeper.scrolled();
	assert.deepEqual(h.state.calls, ['holder']);
	const redrawing = keeperHost(rows, 1);
	redrawing.keeper.capture();
	redrawing.state.undrawn = [rows[1]];
	redrawing.state.active = null;
	redrawing.keeper.scrolled();
	assert.deepEqual(redrawing.state.calls, []);
});
