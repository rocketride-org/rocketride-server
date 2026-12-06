// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRowFocusKeeper, createSelectionSync, decideRowKey, focusRow, rowFocusOf, runRowKey, selectableRowFormatter } from './rowKeyboardWiring';
import type { IKeyRow, IRowKeyContext, RememberedRowFocus } from './rowKeyboardWiring';

interface IFakeElement {
	tabIndex: number;
	focused: number;
	attrs: Record<string, string>;
	focusOptions?: { preventScroll?: boolean };
	focus(options?: { preventScroll?: boolean }): void;
	setAttribute(name: string, value: string): void;
}

interface IFakeRow extends IKeyRow {
	el: IFakeElement;
	key: unknown;
	selected: boolean;
	scrolled: number;
	getElement(): IFakeElement;
	isSelected(): boolean;
	scrollTo(): Promise<void>;
}

function fakeElement(): IFakeElement {
	return {
		tabIndex: 0,
		focused: 0,
		attrs: {},
		focus(options) {
			this.focused++;
			this.focusOptions = options;
		},
		setAttribute(attr, value) {
			this.attrs[attr] = value;
		},
	};
}

function fakeRow(key: unknown, selected = false): IFakeRow {
	const row: IFakeRow = {
		el: fakeElement(),
		key,
		selected,
		scrolled: 0,
		getElement: () => row.el,
		getIndex: () => row.key,
		getData: () => ({ id: row.key }),
		toggleSelect: () => {
			row.selected = !row.selected;
		},
		isSelected: () => row.selected,
		scrollTo: () => {
			row.scrolled++;
			return Promise.resolve();
		},
	};
	return row;
}

const fakeRows = (...keys: unknown[]): IFakeRow[] => keys.map((key) => fakeRow(key));
const holder = fakeElement();

function onRow(rows: IFakeRow[], index: number, extra: Partial<IRowKeyContext<IFakeRow>> = {}): IRowKeyContext<IFakeRow> {
	return { rows, target: rows[index].el, isRow: true, isHolder: false, remembered: null, activatable: true, selectable: true, step: 3, ...extra };
}

function onHolder(rows: IFakeRow[], remembered: RememberedRowFocus | null): IRowKeyContext<IFakeRow> {
	return { rows, target: holder, isRow: false, isHolder: true, remembered, activatable: true, selectable: true, step: 3 };
}

// ── decideRowKey / runRowKey ────────────────────────────────────────────────

test('decideRowKey: keys move from the focused row, or from the holder resume the row focused last (by key)', () => {
	const rows = fakeRows(1, 2, 3, 4, 5, 6, 7, 8);
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onRow(rows, 1)), { kind: 'focus', index: 2 });
	assert.deepEqual(decideRowKey({ key: 'PageDown' }, onRow(rows, 1)), { kind: 'focus', index: 4 });
	assert.deepEqual(decideRowKey({ key: 'End' }, onHolder(rows, null)), { kind: 'focus', index: 7 });
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(rows, null)), { kind: 'focus', index: 0 });
	const resorted = fakeRows(6, 5, 4, 3, 2, 1);
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(resorted, { el: fakeElement(), index: 0, key: 4 })), { kind: 'focus', index: 3 });
});

test('decideRowKey: Enter and Space need a focused row; controls inside a row and undisplayed rows are ignored', () => {
	const rows = fakeRows(1, 2, 3);
	assert.deepEqual(decideRowKey({ key: 'Enter' }, onRow(rows, 2)), { kind: 'activate', index: 2 });
	assert.deepEqual(decideRowKey({ key: ' ' }, onRow(rows, 0)), { kind: 'toggle', index: 0 });
	const remembered = { el: rows[1].el, index: 1, key: 2 };
	assert.equal(decideRowKey({ key: 'Enter' }, onHolder(rows, remembered)), null);
	assert.equal(decideRowKey({ key: ' ' }, onHolder(rows, remembered)), null);
	assert.equal(decideRowKey({ key: 'ArrowDown' }, { ...onRow(rows, 0), target: fakeElement(), isRow: false }), null);
	assert.equal(decideRowKey({ key: 'ArrowDown' }, { ...onRow(rows, 0), target: fakeElement() }), null);
});

function keyEvent(key: string) {
	const event = { key, prevented: 0, preventDefault: () => void event.prevented++ };
	return event;
}

test('runRowKey: focuses, activates or toggles the row and prevents the default only for grid keys', () => {
	const rows = fakeRows(1, 2, 3);
	const calls: string[] = [];
	const fx = { focus: (row: IFakeRow) => calls.push(`focus:${String(row.key)}`), activate: (row: IFakeRow) => calls.push(`activate:${String(row.key)}`) };
	const prevented = (key: string, ctx: IRowKeyContext<IFakeRow>): number => {
		const event = keyEvent(key);
		runRowKey(event, ctx, fx);
		return event.prevented;
	};
	assert.equal(prevented('ArrowDown', onRow(rows, 0)), 1);
	assert.equal(prevented('Enter', onRow(rows, 2)), 1);
	assert.equal(prevented(' ', onRow(rows, 1)), 1);
	assert.equal(prevented('a', onRow(rows, 0)), 0);
	assert.equal(prevented('ArrowDown', onHolder([], null)), 1);
	assert.deepEqual(calls, ['focus:2', 'activate:3']);
	assert.equal(rows[1].selected, true);
});

// ── rowFocusOf / focusRow ───────────────────────────────────────────────────

test('rowFocusOf remembers position on the page, key and order among all rows', () => {
	const all = fakeRows('x', 'y', 'a', 'b', 'c');
	const page = all.slice(2);
	assert.deepEqual(rowFocusOf(page[1].el, page, all), { el: page[1].el, index: 1, key: 'b', order: 3 });
	assert.equal(rowFocusOf(holder, page, all), null);
});

test('focusRow scrolls in then focuses (no tab stop); with scroll off it focuses in place', async () => {
	const row = fakeRow(1);
	focusRow(row);
	assert.equal(row.el.focused, 0);
	await Promise.resolve();
	await Promise.resolve();
	assert.deepEqual([row.el.focused, row.el.tabIndex, row.scrolled], [1, -1, 1]);
	const still = fakeRow(2);
	focusRow(still, { scroll: false });
	assert.deepEqual([still.el.focused, still.el.tabIndex, still.scrolled], [1, -1, 0]);
	assert.deepEqual(still.el.focusOptions, { preventScroll: true });
});

// ── createRowFocusKeeper ────────────────────────────────────────────────────

/** A grid showing `initial` (of `all`) with the row at `focusedIndex` focused. */
function keeperHost(initial: IFakeRow[], focusedIndex: number, all: IFakeRow[] = initial) {
	const focused = focusedIndex >= 0 ? initial[focusedIndex] : null;
	const state = {
		rows: initial,
		all,
		remembered: (focused ? { el: focused.el, index: focusedIndex, key: focused.key, order: all.indexOf(focused) } : null) as RememberedRowFocus | null,
		active: (focused ? focused.el : null) as unknown,
		calls: [] as string[],
		focusOptions: [] as unknown[],
		undrawn: [] as IFakeRow[],
	};
	const host = {
		remembered: () => state.remembered,
		hasFocus: (el: unknown) => state.active === el,
		focusIsFree: () => state.active === null,
		rows: () => state.rows,
		activeRows: () => state.all,
		focusRow: (row: IFakeRow, options?: { scroll?: boolean }) => {
			state.calls.push(`row:${String(row.key)}`);
			state.focusOptions.push(options);
			if (!state.undrawn.includes(row)) state.active = row.el;
		},
		focusHolder: () => state.calls.push('holder'),
	};
	return { state, host, keeper: createRowFocusKeeper(host) };
}

/** A redraw: the old row elements leave the DOM, so focus drops to the body. */
function redraw(h: ReturnType<typeof keeperHost>, rows: IFakeRow[], all: IFakeRow[] = rows): void {
	h.keeper.capture();
	h.keeper.renderStarted();
	h.state.rows = rows;
	h.state.all = all;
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

/** 21 rows, 10 a page, page 3 shown: row 21 alone, focused. */
function lastPageAlone() {
	const all = fakeRows(...Array.from({ length: 21 }, (_, i) => i + 1));
	return { all, h: keeperHost([all[20]], 0, all) };
}

test('replacing the rows without the last page\'s only row focuses the row before it on the page shown next', () => {
	const { all, h } = lastPageAlone();
	redraw(h, all.slice(10, 20), all.slice(0, 20));
	assert.deepEqual(h.state.calls, ['row:20']);
});

test('deleting the last page\'s only row waits one render for the page fallback, then the holder if it stays empty', () => {
	for (const fallsBack of [true, false]) {
		const { all, h } = lastPageAlone();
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
	unfocused.state.active = holder;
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

// ── createSelectionSync ─────────────────────────────────────────────────────

function selectionHarness(rows: IFakeRow[]) {
	const state = { rows, reports: [] as unknown[][] };
	const sync: ReturnType<typeof createSelectionSync<IFakeRow>> = createSelectionSync({
		selectedRows: () => state.rows.filter((r) => r.selected),
		allRows: () => state.rows,
		// Tabulator fires rowSelectionChanged from inside selectRow.
		select: (keep: IFakeRow[]) => {
			for (const r of keep) r.selected = true;
			sync.selectionChanged();
		},
		report: (selected: readonly IFakeRow[]) => state.reports.push(selected.map((r) => r.key)),
	});
	const replace = (next: IFakeRow[]): void => {
		sync.dataProcessing();
		state.rows = next;
		sync.dataProcessed();
	};
	return { state, sync, replace };
}

test('a data replace re-selects surviving keys, reporting once only when the selected set changed', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync, replace } = selectionHarness(rows);
	rows[0].selected = true;
	rows[2].selected = true;
	sync.selectionChanged();
	replace(fakeRows(3, 2, 1));
	assert.deepEqual(state.reports, [[1, 3]]);
	replace(fakeRows(1, 2));
	assert.deepEqual(state.reports, [[1, 3], [1]]);
	assert.deepEqual(
		state.rows.filter((r) => r.selected).map((r) => r.key),
		[1]
	);
	const empty = selectionHarness(fakeRows(1, 2));
	empty.replace(fakeRows(3));
	assert.deepEqual(empty.state.reports, []);
});

test('deleting a row reports only when it was selected', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync } = selectionHarness(rows);
	rows[0].selected = true;
	rows[1].selected = true;
	sync.selectionChanged();
	state.rows = [rows[0], rows[1]];
	sync.rowDeleted();
	assert.deepEqual(state.reports, [[1, 2]]);
	state.rows = [rows[0], rows[2]];
	sync.rowDeleted();
	assert.deepEqual(state.reports, [[1, 2], [1]]);
});

test('selectable rows carry aria-selected from their first render, and the caller formatter still runs', () => {
	const seen: unknown[] = [];
	const row = fakeRow(7, true);
	selectableRowFormatter<IFakeRow>((r) => seen.push(r.key))(row);
	assert.equal(row.el.attrs['aria-selected'], 'true');
	assert.deepEqual(seen, [7]);
	const plain = fakeRow(8);
	selectableRowFormatter<IFakeRow>(undefined)(plain);
	assert.equal(plain.el.attrs['aria-selected'], 'false');
});
