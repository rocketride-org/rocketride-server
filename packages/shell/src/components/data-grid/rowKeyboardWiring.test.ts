// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createSelectionSync, decideRowKey, focusRow, rowFocusOf, runRowKey, selectableRowFormatter } from './rowKeyboardWiring';
import type { IRowKeyContext, RememberedRowFocus } from './rowKeyboardWiring';
import { fakeElement, fakeRow, fakeRows } from './testRowFakes';
import type { FakeRow } from './testRowFakes';

const holder = fakeElement();

function onRow(rows: FakeRow[], index: number, extra: Partial<IRowKeyContext<FakeRow>> = {}): IRowKeyContext<FakeRow> {
	return { rows, target: rows[index].el, isRow: true, isHolder: false, remembered: null, activatable: true, selectable: true, step: 3, ...extra };
}

function onHolder(rows: FakeRow[], remembered: RememberedRowFocus | null): IRowKeyContext<FakeRow> {
	return { rows, target: holder, isRow: false, isHolder: true, remembered, activatable: true, selectable: true, step: 3 };
}

test('decideRowKey: the holder resumes the row focused last (by key); Enter and Space need a focused row; controls inside a row and undisplayed rows are ignored', () => {
	const rows = fakeRows(1, 2, 3, 4, 5, 6, 7, 8);
	assert.deepEqual(decideRowKey({ key: 'End' }, onHolder(rows, null)), { kind: 'focus', index: 7 });
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(rows, null)), { kind: 'focus', index: 0 });
	const resorted = fakeRows(6, 5, 4, 3, 2, 1);
	assert.deepEqual(decideRowKey({ key: 'ArrowDown' }, onHolder(resorted, { el: fakeElement(), index: 0, key: 4 })), { kind: 'focus', index: 3 });
	assert.deepEqual(decideRowKey({ key: 'PageDown' }, onRow(rows, 1)), { kind: 'focus', index: 4 });
	assert.deepEqual(decideRowKey({ key: 'Enter' }, onRow(rows, 2)), { kind: 'activate', index: 2 });
	assert.deepEqual(decideRowKey({ key: ' ' }, onRow(rows, 0)), { kind: 'toggle', index: 0 });
	const remembered = { el: rows[1].el, index: 1, key: 2 };
	assert.equal(decideRowKey({ key: 'Enter' }, onHolder(rows, remembered)), null);
	assert.equal(decideRowKey({ key: ' ' }, onHolder(rows, remembered)), null);
	assert.equal(decideRowKey({ key: 'ArrowDown' }, { ...onRow(rows, 0), target: fakeElement(), isRow: false }), null);
	assert.equal(decideRowKey({ key: 'ArrowDown' }, { ...onRow(rows, 0), target: fakeElement() }), null);
});

test('runRowKey: focuses, activates or toggles the row and prevents the default only for grid keys', () => {
	const rows = fakeRows(1, 2, 3);
	const calls: string[] = [];
	const fx = { focus: (row: FakeRow) => calls.push(`focus:${String(row.key)}`), activate: (row: FakeRow) => calls.push(`activate:${String(row.key)}`) };
	const prevented = (key: string, ctx: IRowKeyContext<FakeRow>): number => {
		let count = 0;
		runRowKey({ key, preventDefault: () => void count++ }, ctx, fx);
		return count;
	};
	assert.equal(prevented('ArrowDown', onRow(rows, 0)), 1);
	assert.equal(prevented('Enter', onRow(rows, 2)), 1);
	assert.equal(prevented(' ', onRow(rows, 1)), 1);
	assert.equal(prevented('a', onRow(rows, 0)), 0);
	assert.equal(prevented('ArrowDown', onHolder([], null)), 1);
	assert.deepEqual(calls, ['focus:2', 'activate:3']);
	assert.equal(rows[1].selected, true);
});

test('rowFocusOf remembers position on the page, key and order among all rows', () => {
	const all = fakeRows('x', 'y', 'a', 'b', 'c');
	const page = all.slice(2);
	assert.deepEqual(rowFocusOf(page[1].el, page, all), { el: page[1].el, index: 1, key: 'b', order: 3 });
	assert.equal(rowFocusOf(holder, page, all), null);
});

test('focusRow scrolls in then focuses (no tab stop); with scroll off it focuses in place', async () => {
	const row = fakeRow(1);
	focusRow(row);
	assert.equal(row.el.focused.length, 0);
	await Promise.resolve();
	await Promise.resolve();
	assert.deepEqual([row.el.focused.length, row.el.tabIndex, row.scrolled], [1, -1, 1]);
	const still = fakeRow(2);
	focusRow(still, { scroll: false });
	assert.deepEqual([still.el.focused, still.el.tabIndex, still.scrolled], [[{ preventScroll: true }], -1, 0]);
});

test('selection: a data replace re-selects surviving keyed rows and a delete reports, each only when the selected set changed', () => {
	const rows = fakeRows(1, 2, 3);
	let shown = rows;
	const reports: unknown[][] = [];
	const sync: ReturnType<typeof createSelectionSync<FakeRow>> = createSelectionSync({
		selectedRows: () => shown.filter((r) => r.selected),
		allRows: () => shown,
		// Tabulator fires rowSelectionChanged from inside selectRow.
		select: (keep: FakeRow[]) => {
			for (const r of keep) r.selected = true;
			sync.selectionChanged();
		},
		report: (selected: readonly FakeRow[]) => reports.push(selected.map((r) => r.key)),
	});
	const replace = (next: FakeRow[]): void => {
		sync.dataProcessing();
		shown = next;
		sync.dataProcessed();
	};
	rows[0].selected = true;
	rows[1].selected = true;
	sync.selectionChanged();
	shown = [rows[0], rows[1]];
	sync.rowDeleted();
	assert.deepEqual(reports, [[1, 2]]);
	shown = [rows[0]];
	sync.rowDeleted();
	assert.deepEqual(reports, [[1, 2], [1]]);
	replace(fakeRows(3, 2, 1));
	assert.deepEqual(reports, [[1, 2], [1]]);
	replace(fakeRows(3));
	assert.deepEqual(reports, [[1, 2], [1], []]);
	// A user selection after a replace still reports; keyless rows are never kept.
	shown = fakeRows(undefined, undefined);
	shown[0].selected = true;
	sync.selectionChanged();
	replace(fakeRows(undefined, undefined));
	assert.deepEqual(reports.slice(3), [[undefined], []]);
});

test('selectable rows carry aria-selected from their first render, and the caller formatter still runs', () => {
	const seen: unknown[] = [];
	const row = fakeRow(7, true);
	selectableRowFormatter<FakeRow>((r) => seen.push(r.key))(row);
	assert.equal(row.el.attrs['aria-selected'], 'true');
	assert.deepEqual(seen, [7]);
	const plain = fakeRow(8);
	selectableRowFormatter<FakeRow>(undefined)(plain);
	assert.equal(plain.el.attrs['aria-selected'], 'false');
});
