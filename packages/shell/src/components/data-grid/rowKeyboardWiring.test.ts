// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for the DataGrid's keyboard-row handlers, driven with fake rows the
// way the grid drives them with Tabulator rows: the keydown dispatch, the
// focus kept across a redraw, the selection kept and reported across a data
// replace, and the selected-row formatter.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRowFocusKeeper, createSelectionSync, decideRowKey, focusRow, rowFocusOf, runRowKey, selectableRowFormatter } from './rowKeyboardWiring';
import type { IKeyRow, IRowKeyContext, RememberedRowFocus } from './rowKeyboardWiring';

// ── Fakes ───────────────────────────────────────────────────────────────────

interface IFakeElement {
	name: string;
	tabIndex: number;
	focused: number;
	attrs: Record<string, string>;
	/** The options of the last focus() call. */
	focusOptions: { preventScroll?: boolean } | undefined;
	focus(options?: { preventScroll?: boolean }): void;
	setAttribute(name: string, value: string): void;
}

interface IFakeRow extends IKeyRow {
	el: IFakeElement;
	key: unknown;
	selected: boolean;
	getElement(): IFakeElement;
	isSelected(): boolean;
	/** How many times scrollTo was called. */
	scrolled: number;
	scrollTo(): Promise<void>;
}

function fakeElement(name: string): IFakeElement {
	return {
		name,
		tabIndex: 0,
		focused: 0,
		attrs: {},
		focusOptions: undefined,
		focus(options?: { preventScroll?: boolean }) {
			this.focused++;
			this.focusOptions = options;
		},
		setAttribute(attr: string, value: string) {
			this.attrs[attr] = value;
		},
	};
}

function fakeRow(key: unknown, selected = false): IFakeRow {
	const row: IFakeRow = {
		el: fakeElement(`row:${String(key)}`),
		key,
		selected,
		getElement: () => row.el,
		getIndex: () => row.key,
		getData: () => ({ id: row.key }),
		toggleSelect: () => {
			row.selected = !row.selected;
		},
		isSelected: () => row.selected,
		scrolled: 0,
		scrollTo: () => {
			row.scrolled++;
			return Promise.resolve();
		},
	};
	return row;
}

function fakeRows(...keys: unknown[]): IFakeRow[] {
	return keys.map((key) => fakeRow(key));
}

const holder = fakeElement('holder');

function onRow(rows: IFakeRow[], index: number, extra: Partial<IRowKeyContext<IFakeRow>> = {}): IRowKeyContext<IFakeRow> {
	return { rows, target: rows[index].el, isRow: true, isHolder: false, remembered: null, activatable: true, selectable: true, step: 3, ...extra };
}

function onHolder(rows: IFakeRow[], remembered: RememberedRowFocus | null, extra: Partial<IRowKeyContext<IFakeRow>> = {}): IRowKeyContext<IFakeRow> {
	return { rows, target: holder, isRow: false, isHolder: true, remembered, activatable: true, selectable: true, step: 3, ...extra };
}

// ── decideRowKey ────────────────────────────────────────────────────────────

test('ArrowDown on a focused row focuses the next row', () => {
	const rows = fakeRows(1, 2, 3, 4);
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onRow(rows, 1)), { kind: 'focus', index: 2 });
	assert.deepEqual(decideRowKey({ key: 'ArrowUp' }, onRow(rows, 1)), { kind: 'focus', index: 0 });
});

test('Page Up/Down move by the step, Home/End go to the ends', () => {
	const rows = fakeRows(1, 2, 3, 4, 5, 6, 7, 8);
	assert.deepEqual(decideRowKey({ key: 'PageDown' }, onRow(rows, 1)), { kind: 'focus', index: 4 });
	assert.deepEqual(decideRowKey({ key: 'PageUp' }, onRow(rows, 6)), { kind: 'focus', index: 3 });
	assert.deepEqual(decideRowKey({ key: 'End' }, onRow(rows, 1)), { kind: 'focus', index: 7 });
	assert.deepEqual(decideRowKey({ key: 'Home', ctrlKey: true }, onRow(rows, 5)), { kind: 'focus', index: 0 });
});

test('from the row holder with no row focused yet, End goes last and other keys go first', () => {
	const rows = fakeRows(1, 2, 3);
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(rows, null)), { kind: 'focus', index: 0 });
	assert.deepEqual(decideRowKey({ key: 'End' }, onHolder(rows, null)), { kind: 'focus', index: 2 });
});

test('tabbing back to the grid resumes after the row focused last', () => {
	const rows = fakeRows(1, 2, 3, 4, 5, 6);
	const remembered = { el: rows[3].el, index: 3, key: 4 };
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(rows, remembered)), { kind: 'focus', index: 4 });
	assert.deepEqual(decideRowKey({ key: 'ArrowUp' }, onHolder(rows, remembered)), { kind: 'focus', index: 2 });
});

test('the row focused last is followed by key when the rows were re-sorted', () => {
	const rows = fakeRows(6, 5, 4, 3, 2, 1);
	const remembered = { el: fakeElement('gone'), index: 3, key: 4 };
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(rows, remembered)), { kind: 'focus', index: 3 });
});

test('the row focused last falls back to its neighbour once it is gone', () => {
	const rows = fakeRows(1, 2, 3);
	const remembered = { el: fakeElement('gone'), index: 5, key: 99 };
	assert.deepEqual(decideRowKey({ key: 'ArrowUp' }, onHolder(rows, remembered)), { kind: 'focus', index: 1 });
});

test('Enter activates and Space toggles the focused row', () => {
	const rows = fakeRows(1, 2, 3);
	assert.deepEqual(decideRowKey({ key: 'Enter' }, onRow(rows, 2)), { kind: 'activate', index: 2 });
	assert.deepEqual(decideRowKey({ key: ' ' }, onRow(rows, 0)), { kind: 'toggle', index: 0 });
});

test('Enter and Space on the row holder do nothing: no row is focused there', () => {
	const rows = fakeRows(1, 2, 3);
	const remembered = { el: rows[1].el, index: 1, key: 2 };
	assert.equal(decideRowKey({ key: 'Enter' }, onHolder(rows, remembered)), null);
	assert.equal(decideRowKey({ key: ' ' }, onHolder(rows, remembered)), null);
});

test('keys on a control inside a row are left alone', () => {
	const rows = fakeRows(1, 2);
	assert.equal(decideRowKey({ key: 'ArrowDown' }, { ...onRow(rows, 0), target: fakeElement('button'), isRow: false }), null);
	assert.equal(decideRowKey({ key: 'Enter' }, { ...onRow(rows, 0), target: fakeElement('button'), isRow: false }), null);
});

test('a row element that is not displayed is ignored', () => {
	const rows = fakeRows(1, 2);
	assert.equal(decideRowKey({ key: 'ArrowDown' }, { ...onRow(rows, 0), target: fakeElement('detached') }), null);
});

test('Enter without an activate handler and Space on a grid without selection are not handled', () => {
	const rows = fakeRows(1, 2);
	assert.equal(decideRowKey({ key: 'Enter' }, onRow(rows, 0, { activatable: false })), null);
	assert.equal(decideRowKey({ key: ' ' }, onRow(rows, 0, { selectable: false })), null);
});

test('a move key on an empty grid has no target row', () => {
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder([], null)), { kind: 'focus', index: -1 });
});

// ── runRowKey ───────────────────────────────────────────────────────────────

function keyEvent(key: string, extra: Record<string, boolean> = {}) {
	const event = {
		key,
		...extra,
		prevented: 0,
		preventDefault() {
			event.prevented++;
		},
	};
	return event;
}

function effects() {
	const calls: string[] = [];
	return {
		calls,
		focus: (row: IFakeRow) => calls.push(`focus:${String(row.key)}`),
		activate: (row: IFakeRow) => calls.push(`activate:${String(row.key)}`),
	};
}

test('a move key focuses the target row and keeps the key from scrolling', () => {
	const rows = fakeRows(1, 2, 3);
	const event = keyEvent('ArrowDown');
	const fx = effects();
	runRowKey(event, onRow(rows, 0), fx);
	assert.deepEqual(fx.calls, ['focus:2']);
	assert.equal(event.prevented, 1);
});

test('Enter calls the activate handler with the focused row', () => {
	const rows = fakeRows(1, 2, 3);
	const event = keyEvent('Enter');
	const fx = effects();
	runRowKey(event, onRow(rows, 2), fx);
	assert.deepEqual(fx.calls, ['activate:3']);
	assert.equal(event.prevented, 1);
});

test('Space toggles the focused row', () => {
	const rows = fakeRows(1, 2);
	const event = keyEvent(' ');
	runRowKey(event, onRow(rows, 1), effects());
	assert.equal(rows[1].selected, true);
	assert.equal(event.prevented, 1);
	runRowKey(keyEvent(' '), onRow(rows, 1), effects());
	assert.equal(rows[1].selected, false);
});

test('a key the grid does not handle keeps its default', () => {
	const rows = fakeRows(1, 2);
	const event = keyEvent('a');
	const fx = effects();
	runRowKey(event, onRow(rows, 0), fx);
	runRowKey(keyEvent('ArrowDown', { shiftKey: true }), onRow(rows, 0), fx);
	assert.deepEqual(fx.calls, []);
	assert.equal(event.prevented, 0);
});

test('a move key on an empty grid is swallowed without focusing anything', () => {
	const event = keyEvent('ArrowDown');
	const fx = effects();
	runRowKey(event, onHolder([], null), fx);
	assert.deepEqual(fx.calls, []);
	assert.equal(event.prevented, 1);
});

// ── rowFocusOf / focusRow ───────────────────────────────────────────────────

test('a focused row element is remembered with its position on the page, its key and its order among all rows', () => {
	const all = fakeRows('x', 'y', 'a', 'b', 'c');
	const page = all.slice(2);
	assert.deepEqual(rowFocusOf(page[1].el, page, all), { el: page[1].el, index: 1, key: 'b', order: 3 });
	assert.equal(rowFocusOf(holder, page, all), null);
});

test('focusRow scrolls the row in, then focuses it without making it a tab stop', async () => {
	const row = fakeRow(1);
	focusRow(row);
	assert.equal(row.el.focused, 0);
	await Promise.resolve();
	await Promise.resolve();
	assert.equal(row.el.focused, 1);
	assert.equal(row.el.tabIndex, -1);
	assert.equal(row.scrolled, 1);
});

test('focusRow with scroll off focuses the row where it is, without scrolling it in', () => {
	const row = fakeRow(1);
	focusRow(row, { scroll: false });
	assert.equal(row.scrolled, 0);
	assert.equal(row.el.focused, 1);
	assert.deepEqual(row.el.focusOptions, { preventScroll: true });
	assert.equal(row.el.tabIndex, -1);
});

// ── createRowFocusKeeper ────────────────────────────────────────────────────

/**
 * A grid showing `initial` (all of its rows unless `all` is given) with the
 * row at `focusedIndex` focused; `order` is that row's position in `all`.
 */
function keeperHost(initial: IFakeRow[], focusedIndex: number, all: IFakeRow[] = initial) {
	const focused = focusedIndex >= 0 ? initial[focusedIndex] : null;
	const state = {
		rows: initial,
		all,
		remembered: (focused ? { el: focused.el, index: focusedIndex, key: focused.key, order: all.indexOf(focused) } : null) as RememberedRowFocus | null,
		active: (focused ? focused.el : null) as unknown,
		calls: [] as string[],
		focusOptions: [] as ({ scroll?: boolean } | undefined)[],
		/** Rows the virtual renderer has not drawn: they cannot take focus. */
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
	return { state, host };
}

/**
 * A redraw as Tabulator runs it: the old row elements leave the DOM, so focus
 * drops to the body. `all` is every row after it (default: the rows shown).
 */
function redraw(keeper: ReturnType<typeof createRowFocusKeeper>, state: { rows: IFakeRow[]; all: IFakeRow[]; active: unknown }, rows: IFakeRow[], all: IFakeRow[] = rows): void {
	keeper.capture();
	keeper.renderStarted();
	state.rows = rows;
	state.all = all;
	state.active = null;
	keeper.renderComplete();
}

/** 21 rows, 10 a page, page 3 shown: row 21 alone, focused. */
function lastPageAlone() {
	const all = fakeRows(...Array.from({ length: 21 }, (_, i) => i + 1));
	return { all, ...keeperHost([all[20]], 0, all) };
}

test('replacing the rows without the row alone on the last page focuses the row before it on the page shown next', () => {
	const { all, state, host } = lastPageAlone();
	// The replace falls back to page 2 in the same render.
	redraw(createRowFocusKeeper(host), state, all.slice(10, 20), all.slice(0, 20));
	assert.deepEqual(state.calls, ['row:20']);
});

test('the keeper refocuses a row after a redraw without scrolling it, so a user who scrolled away keeps the viewport', () => {
	const { state, host } = keeperHost(fakeRows(1, 2, 3), 1);
	redraw(createRowFocusKeeper(host), state, fakeRows(1, 2, 3));
	assert.deepEqual(state.calls, ['row:2']);
	assert.deepEqual(state.focusOptions, [{ scroll: false }]);
});

test('when the row to refocus is not drawn (scrolled far off), the keeper focuses the row holder instead', () => {
	const { state, host } = keeperHost(fakeRows(1, 2, 3), 1);
	const next = fakeRows(1, 2, 3);
	state.undrawn = [next[1]];
	redraw(createRowFocusKeeper(host), state, next);
	assert.deepEqual(state.calls, ['row:2', 'holder']);
});

test('deleting the row alone on the last page waits for the page fallback, then focuses the row before it', () => {
	const { all, state, host } = lastPageAlone();
	const keeper = createRowFocusKeeper(host);
	// deleteRow: Tabulator drops the row from its lists, then redraws the emptied page.
	state.all = all.slice(0, 20);
	keeper.renderStarted();
	state.rows = [];
	state.active = null;
	keeper.renderComplete();
	assert.deepEqual(state.calls, []);
	// Then it falls back to page 2.
	keeper.renderStarted();
	state.rows = all.slice(10, 20);
	keeper.renderComplete();
	assert.deepEqual(state.calls, ['row:20']);
});

test('a page that stays empty after the one wait sends focus to the row holder', () => {
	const { all, state, host } = lastPageAlone();
	const keeper = createRowFocusKeeper(host);
	state.all = all.slice(0, 20);
	keeper.renderStarted();
	state.rows = [];
	state.active = null;
	keeper.renderComplete();
	keeper.renderStarted();
	keeper.renderComplete();
	assert.deepEqual(state.calls, ['holder']);
});

test('removing the focused middle row focuses the row that moved into its place', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, host } = keeperHost(rows, 1);
	redraw(createRowFocusKeeper(host), state, [rows[0], rows[2]]);
	assert.deepEqual(state.calls, ['row:3']);
});

test('removing the focused last row focuses the row before it', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, host } = keeperHost(rows, 2);
	redraw(createRowFocusKeeper(host), state, [rows[0], rows[1]]);
	assert.deepEqual(state.calls, ['row:2']);
});

test('removing the only row moves focus to the row holder', () => {
	const rows = fakeRows(1);
	const { state, host } = keeperHost(rows, 0);
	redraw(createRowFocusKeeper(host), state, []);
	assert.deepEqual(state.calls, ['holder']);
});

test('a re-sort keeps focus on the same row by key', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, host } = keeperHost(rows, 0);
	redraw(createRowFocusKeeper(host), state, [rows[2], rows[1], rows[0]]);
	assert.deepEqual(state.calls, ['row:1']);
});

test('nested renders refocus once, when the outermost completes', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, host } = keeperHost(rows, 1);
	const keeper = createRowFocusKeeper(host);
	keeper.renderStarted();
	keeper.renderStarted();
	state.active = null;
	state.rows = [rows[0], rows[2]];
	keeper.renderComplete();
	assert.deepEqual(state.calls, []);
	keeper.renderComplete();
	assert.deepEqual(state.calls, ['row:3']);
});

test('a redraw while no row has focus leaves focus alone', () => {
	const rows = fakeRows(1, 2);
	const { state, host } = keeperHost(rows, -1);
	redraw(createRowFocusKeeper(host), state, [rows[1]]);
	assert.deepEqual(state.calls, []);
});

test('a redraw after focus left the grid does not pull it back', () => {
	const rows = fakeRows(1, 2);
	const { state, host } = keeperHost(rows, 0);
	const keeper = createRowFocusKeeper(host);
	keeper.renderStarted();
	state.active = fakeElement('search box');
	keeper.renderComplete();
	assert.deepEqual(state.calls, []);
});

test('a remembered row that no longer has focus is not restored', () => {
	const rows = fakeRows(1, 2);
	const { state, host } = keeperHost(rows, 0);
	state.active = holder;
	const keeper = createRowFocusKeeper(host);
	keeper.renderStarted();
	state.active = null;
	keeper.renderComplete();
	assert.deepEqual(state.calls, []);
});

// ── createSelectionSync ─────────────────────────────────────────────────────

function selectionHarness(rows: IFakeRow[]) {
	const state = { rows, reports: [] as unknown[][] };
	let sync: ReturnType<typeof createSelectionSync<IFakeRow>> | null = null;
	const host = {
		selectedRows: () => state.rows.filter((r) => r.selected),
		allRows: () => state.rows,
		// Tabulator fires rowSelectionChanged from inside selectRow.
		select: (keep: IFakeRow[]) => {
			for (const r of keep) r.selected = true;
			sync!.selectionChanged();
		},
		report: (selected: readonly IFakeRow[]) => state.reports.push(selected.map((r) => r.key)),
	};
	sync = createSelectionSync(host);
	/** A data replace: Tabulator drops the selection, swaps the rows, then the grid re-selects. */
	const replace = (next: IFakeRow[]): void => {
		sync!.dataProcessing();
		state.rows = next;
		sync!.dataProcessed();
	};
	return { state, sync, replace };
}

test('a selection change reports the selected rows', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync } = selectionHarness(rows);
	rows[1].toggleSelect();
	sync.selectionChanged();
	assert.deepEqual(state.reports, [[2]]);
});

test('a data replace keeps the selected rows whose key survives and stays quiet when nothing changed', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync, replace } = selectionHarness(rows);
	rows[0].selected = true;
	sync.selectionChanged();
	replace(fakeRows(3, 2, 1));
	assert.deepEqual(state.reports, [[1]]);
	assert.deepEqual(
		state.rows.filter((r) => r.selected).map((r) => r.key),
		[1]
	);
});

test('a data replace that drops a selected row reports the rows kept, once', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync, replace } = selectionHarness(rows);
	rows[0].selected = true;
	rows[2].selected = true;
	sync.selectionChanged();
	replace(fakeRows(1, 2));
	assert.deepEqual(state.reports, [[1, 3], [1]]);
});

test('a remote page turn replaces the rows, so a selection on the old page is reported empty', () => {
	const { state, sync, replace } = selectionHarness(fakeRows(1, 2, 3));
	state.rows[1].selected = true;
	sync.selectionChanged();
	replace(fakeRows(4, 5, 6));
	replace(fakeRows(1, 2, 3));
	assert.deepEqual(state.reports, [[2], []]);
});

test('a data replace with nothing selected reports nothing', () => {
	const { state, replace } = selectionHarness(fakeRows(1, 2));
	replace(fakeRows(3));
	assert.deepEqual(state.reports, []);
});

test('deleting a selected row reports the smaller selection', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync } = selectionHarness(rows);
	rows[0].selected = true;
	rows[1].selected = true;
	sync.selectionChanged();
	state.rows = [rows[0], rows[2]];
	sync.rowDeleted();
	assert.deepEqual(state.reports, [[1, 2], [1]]);
});

test('deleting an unselected row reports nothing', () => {
	const rows = fakeRows(1, 2, 3);
	const { state, sync } = selectionHarness(rows);
	rows[0].selected = true;
	sync.selectionChanged();
	state.rows = [rows[0], rows[1]];
	sync.rowDeleted();
	assert.deepEqual(state.reports, [[1]]);
});

// ── selectableRowFormatter ──────────────────────────────────────────────────

test('selectable rows carry aria-selected from their first render, and the caller formatter still runs', () => {
	const seen: unknown[] = [];
	const format = selectableRowFormatter<IFakeRow>((row) => seen.push(row.key));
	const row = fakeRow(7, true);
	format(row);
	assert.equal(row.el.attrs['aria-selected'], 'true');
	assert.deepEqual(seen, [7]);
	const plain = fakeRow(8);
	selectableRowFormatter<IFakeRow>(undefined)(plain);
	assert.equal(plain.el.attrs['aria-selected'], 'false');
});
