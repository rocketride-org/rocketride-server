// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for the CSV export text (formula guard + RFC-4180 quoting) and the
// width floor applied to a saved column layout when it is read back.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { floorSavedWidths, readSavedWidths, rowsToCsv, SAVED_WIDTH_FLOOR } from './defaults';

/** Export one value in a one-column grid and return its data line. */
function exportCell(value: unknown): string {
	return rowsToCsv([{ v: value }], [{ field: 'v', title: 'V' }]).split('\r\n')[1];
}

test('a string cell starting with a formula character exports with a leading quote', () => {
	assert.equal(exportCell('=1+1'), "'=1+1");
	assert.equal(exportCell('+cmd|'), "'+cmd|");
	assert.equal(exportCell('-1+1'), "'-1+1");
	assert.equal(exportCell('@SUM(A1:A2)'), "'@SUM(A1:A2)");
	assert.equal(exportCell('\tx'), "'\tx");
	assert.equal(exportCell('-'), "'-");
});

test('the guard runs before quoting, so a guarded cell is still RFC-4180 quoted', () => {
	assert.equal(exportCell('=HYPERLINK("http://x","y")'), `"'=HYPERLINK(""http://x"",""y"")"`);
	assert.equal(exportCell('\rx'), `"'\rx"`);
});

test('numbers, and strings that read as plain numbers, export unchanged', () => {
	assert.equal(exportCell(-5), '-5');
	assert.equal(exportCell('-5.00'), '-5.00');
	assert.equal(exportCell('+3'), '+3');
	assert.equal(exportCell('-.5'), '-.5');
	assert.equal(exportCell('-1.5e-3'), '-1.5e-3');
	assert.equal(exportCell(-1e21), '-1e+21');
});

test('ordinary text, nulls, arrays and objects keep their existing export text', () => {
	assert.equal(exportCell('hello'), 'hello');
	assert.equal(exportCell('a,b'), '"a,b"');
	assert.equal(exportCell(null), '');
	assert.equal(exportCell({ a: 1 }), '"{""a"":1}"');
	assert.equal(exportCell(['=1', 'b']), "'=1; b");
});

test('a long signed digit run is checked in linear time', () => {
	const cell = '-' + '1'.repeat(100_000) + 'x';
	const started = performance.now();
	assert.equal(exportCell(cell), `'${cell}`);
	assert.ok(performance.now() - started < 1000, 'export of one long cell took over a second');
});

test('header titles are guarded like cells', () => {
	const csv = rowsToCsv([], [{ field: 'v', title: '=cmd' }]);
	assert.equal(csv, "'=cmd");
});

test('a saved 40 px width reads back at the minimum the column declares', () => {
	const saved = [
		{ field: 'id', width: 40, visible: true },
		{ field: 'name', width: 200, visible: true },
	];
	const out = floorSavedWidths(saved, [
		{ title: 'Id', field: 'id', minWidth: 120 },
		{ title: 'Name', field: 'name', minWidth: 120 },
	]);
	assert.deepEqual(out, [
		{ field: 'id', width: 120, visible: true },
		{ field: 'name', width: 200, visible: true },
	]);
});

test('with no declared minimum, the grid default applies, then the platform floor', () => {
	const saved = [{ field: 'a', width: 40 }];
	assert.deepEqual(floorSavedWidths(saved, [{ title: 'A', field: 'a' }], 90), [{ field: 'a', width: 90 }]);
	assert.deepEqual(floorSavedWidths(saved, [{ title: 'A', field: 'a' }]), [{ field: 'a', width: SAVED_WIDTH_FLOOR }]);
	// A column the grid did not declare (an auto column) gets the floor too.
	assert.deepEqual(floorSavedWidths(saved, []), [{ field: 'a', width: SAVED_WIDTH_FLOOR }]);
});

test('with no declared minimum, only a width crushed to Tabulator\'s 40 px minimum is raised', () => {
	// 41-59 px is a width the user can drag a header to (Tabulator's own
	// minimum is 40), so it comes back as saved.
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 50 }], [{ title: 'A', field: 'a' }]), [{ field: 'a', width: 50 }]);
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 45 }], [{ title: 'A', field: 'a', width: 200 }]), [{ field: 'a', width: 45 }]);
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 41 }], []), [{ field: 'a', width: 41 }]);
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 40 }], [{ title: 'A', field: 'a', width: 200 }]), [{ field: 'a', width: SAVED_WIDTH_FLOOR }]);
});

test('the platform floor never widens a column past its own declared width', () => {
	const out = floorSavedWidths([{ field: 'icon', width: 30 }], [{ title: '', field: 'icon', width: 32 }]);
	assert.deepEqual(out, [{ field: 'icon', width: 32 }]);
});

test('a declared width given as a pixel string caps the platform floor like a number', () => {
	for (const width of [32, '32', '32px']) {
		assert.deepEqual(floorSavedWidths([{ field: 'icon', width: 30 }], [{ title: '', field: 'icon', width }]), [{ field: 'icon', width: 32 }], String(width));
	}
	assert.deepEqual(floorSavedWidths([{ field: 'a', width: 40 }], [{ title: 'A', field: 'a', width: '20%' }]), [{ field: 'a', width: SAVED_WIDTH_FLOOR }]);
});

test('group children are floored, and the stored blob is not mutated', () => {
	const saved = [{ title: 'G', columns: [{ field: 'a', width: 40 }] }];
	const out = floorSavedWidths(saved, [{ title: 'A', field: 'a', minWidth: 100 }]);
	assert.deepEqual(out, [{ title: 'G', columns: [{ field: 'a', width: 100 }] }]);
	assert.equal(saved[0].columns[0].width, 40);
});

test('the width floor reads the column list the grid builds with: options.columns over the columns prop', () => {
	const saved = [{ field: 'a', width: 60 }];
	const prop = [{ title: 'A', field: 'a', minWidth: 100 }];
	assert.deepEqual(readSavedWidths(saved, prop, { columns: [{ title: 'A', field: 'a', minWidth: 20 }] }), [{ field: 'a', width: 60 }]);
	assert.deepEqual(readSavedWidths(saved, prop, undefined), [{ field: 'a', width: 100 }]);
	assert.deepEqual(readSavedWidths([{ field: 'a', width: 40 }], [{ title: 'A', field: 'a' }], { columnDefaults: { minWidth: 90 } }), [{ field: 'a', width: 90 }]);
});

test('anything that is not a saved column list passes through untouched', () => {
	assert.equal(floorSavedWidths(false, []), false);
	assert.deepEqual(floorSavedWidths({ x: 1 }, []), { x: 1 });
});
