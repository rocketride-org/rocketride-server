// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for the grid's stored layouts. Run via `./builder shell:test`. */

import assert from 'node:assert/strict';
import test from 'node:test';
import { copyLayout } from './persistence';

test('a layout is copied for Tabulator to write into, whatever else its store keeps in it', () => {
	const seen = new Date(0);
	const stored = [{ field: 'id', width: 100, metadata: 1n, seen, columns: [{ field: 'a' }] }];
	const copy = copyLayout(stored) as typeof stored;
	assert.deepEqual(copy, stored);
	copy[0].width = 1;
	copy[0].columns[0].field = 'b';
	assert.deepEqual([stored[0].width, stored[0].columns[0].field], [100, 'a']);
	assert.equal(copy[0].seen, seen);
	assert.equal(copyLayout(false), false);
});
