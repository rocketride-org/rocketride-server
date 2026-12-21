// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for the CSV export formula guard.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { rowsToCsv } from './defaults';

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
	assert.equal(exportCell(['=1', 'b']), `"'=1; b"`);
	for (const ch of ['\uFF1D', '\uFF0B', '\uFF0D', '\uFF20']) {
		assert.equal(exportCell(ch + '1+1'), "'" + ch + '1+1', ch);
	}
	assert.equal(rowsToCsv([], [{ field: 'v', title: '=cmd' }]), "'=cmd");
});

test('the guard runs before quoting, so a guarded cell is still RFC-4180 quoted', () => {
	assert.equal(exportCell('=HYPERLINK("http://x","y")'), `"'=HYPERLINK(""http://x"",""y"")"`);
	assert.equal(exportCell('\rx'), `"'\rx"`);
	assert.equal(exportCell('\n=1+1'), `"'\n=1+1"`);
	assert.equal(exportCell('x;=cmd'), '"x;=cmd"');
	assert.equal(rowsToCsv([], [{ field: 'v', title: 'a;b' }]), '"a;b"');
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
