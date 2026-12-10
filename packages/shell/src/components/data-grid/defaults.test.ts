// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for the CSV export formula guard and the width floor applied to a
// saved column layout when it is read back.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { floorSavedWidths, readSavedWidths, rowsToCsv, SAVED_WIDTH_FLOOR } from './defaults';

/** Export one value in a one-column grid and return its data line. */
function exportCell(value: unknown): string {
	return rowsToCsv([{ v: value }], [{ field: 'v', title: 'V' }]).split('\r\n')[1];
}

test('a cell starting with a formula character exports with a leading quote', () => {
	assert.equal(exportCell('=1+1'), "'=1+1");
	assert.equal(exportCell('+cmd|'), "'+cmd|");
	assert.equal(exportCell('-1+1'), "'-1+1");
	assert.equal(exportCell('@SUM(A1:A2)'), "'@SUM(A1:A2)");
	assert.equal(exportCell('\tx'), "'\tx");
	assert.equal(exportCell('-'), "'-");
	assert.equal(exportCell(['=1', 'b']), "'=1; b");
	assert.equal(rowsToCsv([], [{ field: 'v', title: '=cmd' }]), "'=cmd");
});

test('the guard runs before quoting, so a guarded cell is still RFC-4180 quoted', () => {
	assert.equal(exportCell('=HYPERLINK("http://x","y")'), `"'=HYPERLINK(""http://x"",""y"")"`);
	assert.equal(exportCell('\rx'), `"'\rx"`);
});

test('numbers, and strings that read as plain numbers, export unchanged', () => {
	assert.equal(exportCell(-5), '-5');
	assert.equal(exportCell('-5.00'), '-5.00');
	assert.equal(exportCell('-.5'), '-.5');
	assert.equal(exportCell('-1.5e-3'), '-1.5e-3');
});

test('a long signed digit run is checked in linear time', () => {
	const cell = '-' + '1'.repeat(100_000) + 'x';
	const started = performance.now();
	assert.equal(exportCell(cell), `'${cell}`);
	assert.ok(performance.now() - started < 1000, 'export of one long cell took over a second');
});

test('a saved 40 px width reads back at the minimum the column declares', () => {
	const out = floorSavedWidths(
		[
			{ field: 'id', width: 40, visible: true },
			{ field: 'name', width: 200, visible: true },
		],
		[
			{ title: 'Id', field: 'id', minWidth: 120 },
			{ title: 'Name', field: 'name', minWidth: 120 },
		],
	);
	assert.deepEqual(out, [
		{ field: 'id', width: 120, visible: true },
		{ field: 'name', width: 200, visible: true },
	]);
});

test('with no minimum declared, only a width crushed to 40 px is raised, capped at the declared pixel width', () => {
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 41 }], []), [{ field: 'a', width: 41 }]);
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 40 }], []), [{ field: 'a', width: SAVED_WIDTH_FLOOR }]);
	for (const width of [32, '32px']) {
		assert.deepEqual(floorSavedWidths([{ field: 'icon', width: 30 }], [{ title: '', field: 'icon', width }]), [{ field: 'icon', width: 32 }], String(width));
	}
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 40 }], [{ title: 'A', field: 'a', width: '20%' }]), [{ field: 'a', width: SAVED_WIDTH_FLOOR }]);
});

test('group children are floored, and the stored blob is not mutated', () => {
	const saved = [{ title: 'G', columns: [{ field: 'a', width: 40 }] }];
	const out = floorSavedWidths(saved, [{ title: 'G', columns: [{ title: 'A', field: 'a', minWidth: 100 }] }]);
	assert.deepEqual(out, [{ title: 'G', columns: [{ field: 'a', width: 100 }] }]);
	assert.equal(saved[0].columns[0].width, 40);
});

test('the floor reads options.columns over the columns prop, and columnDefaults.minWidth', () => {
	const saved = [{ field: 'a', width: 60 }];
	const prop = [{ title: 'A', field: 'a', minWidth: 100 }];
	assert.deepEqual(readSavedWidths(saved, prop, { columns: [{ title: 'A', field: 'a', minWidth: 20 }] }), [{ field: 'a', width: 60 }]);
	assert.deepEqual(readSavedWidths(saved, prop, undefined), [{ field: 'a', width: 100 }]);
	const cols = [
		{ title: 'A', field: 'a', minWidth: 50 },
		{ title: 'B', field: 'b' },
	];
	const crushed = ['a', 'b'].map((field) => ({ field, width: 40 }));
	assert.deepEqual(readSavedWidths(crushed, cols, { columnDefaults: { minWidth: 90 } }), [
		{ field: 'a', width: 50 },
		{ field: 'b', width: 90 },
	]);
	assert.equal(readSavedWidths(false, prop), false);
});
