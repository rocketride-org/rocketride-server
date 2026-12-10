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

/** A grid showing `initial` (of `all`) with the row at `focusedIndex` focused. */
function keeperHost(initial: FakeRow[], focusedIndex: number, all: FakeRow[] = initial) {
	const focused = initial[focusedIndex];
	const state = {
		rows: initial,
		all,
		remembered: { el: focused.el, index: focusedIndex, key: focused.key, order: all.indexOf(focused) } as RememberedRowFocus,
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
		activeRows: () => state.all,
		focusRow: (row: FakeRow, options?: { scroll?: boolean }) => {
			state.calls.push(`row:${String(row.key)}`);
			state.focusOptions.push(options);
			if (!state.undrawn.includes(row)) state.active = row.el;
		},
		focusHolder: () => state.calls.push('holder'),
	};
	return { state, keeper: createRowFocusKeeper(host) };
}

/** A redraw: the old row elements leave the DOM, so focus drops to the body. */
function redraw(h: ReturnType<typeof keeperHost>, rows: FakeRow[]): void {
	h.keeper.capture();
	h.keeper.renderStarted();
	h.state.rows = rows;
	h.state.all = rows;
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

test("deleting the last page's only row waits one render for the page fallback, then the holder if it stays empty", () => {
	for (const fallsBack of [true, false]) {
		// 21 rows, 10 a page, page 3 shown: row 21 alone, focused.
		const all = fakeRows(...Array.from({ length: 21 }, (_, i) => i + 1));
		const h = keeperHost([all[20]], 0, all);
		h.state.all = all.slice(0, 20);
		h.keeper.renderStarted();
		h.state.rows = [];
		h.state.active = null;
		h.keeper.renderComplete();
		assert.deepEqual(h.state.calls, []);
		h.keeper.renderStarted();
		if (fallsBack) h.state.rows = all.slice(10, 20);
		h.keeper.renderComplete();
		assert.deepEqual(h.state.calls, [fallsBack ? 'row:20' : 'holder']);
	}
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
