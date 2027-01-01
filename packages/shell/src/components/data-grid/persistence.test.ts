// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// Tests for writeMeasuredLayout: a column layout Tabulator measured while
// the grid had no width (inside a hidden panel) is not saved, and what was
// stored before stays as it was.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { copyLayout, createWorkspaceGridPersistence, writeMeasuredLayout } from './persistence';

/**
 * A grid store over a plain prefs object, as the workspace gives one.
 *
 * @returns The store and the prefs it writes to.
 */
function storeOverPrefs() {
	const prefs: Record<string, unknown> = {};
	const persistence = createWorkspaceGridPersistence(
		() => prefs,
		(patch) => Object.assign(prefs, patch)
	);
	return { persistence, prefs };
}

test('writeMeasuredLayout: a column layout measured at no width is dropped and the stored layout is unchanged', () => {
	const { persistence, prefs } = storeOverPrefs();
	const good = [{ field: 'name', width: 220, visible: true }];
	writeMeasuredLayout(persistence, 'tasks', 'columns', good, { clientWidth: 1164 });
	assert.deepEqual(persistence.read('tasks', 'columns'), good);

	// The grid's page is hidden: Tabulator lays out at width 0 and asks to save every column at its minimum
	writeMeasuredLayout(persistence, 'tasks', 'columns', [{ field: 'name', width: 40, visible: true }], { clientWidth: 0 });
	assert.deepEqual(persistence.read('tasks', 'columns'), good);
	assert.deepEqual(prefs.tableLayouts, { tasks: { columns: good } });
});

test('writeMeasuredLayout: a grid first laid out hidden stores no column layout at all', () => {
	const { persistence, prefs } = storeOverPrefs();
	writeMeasuredLayout(persistence, 'tasks', 'columns', [{ field: 'name', width: 40, visible: true }], { clientWidth: 0 });
	assert.equal(persistence.read('tasks', 'columns'), false);
	assert.equal(prefs.tableLayouts, undefined);
});

test('writeMeasuredLayout: sort and page do not depend on the width and are saved while hidden', () => {
	const { persistence } = storeOverPrefs();
	const sort = [{ column: 'time', dir: 'desc' }];
	writeMeasuredLayout(persistence, 'tasks', 'sort', sort, { clientWidth: 0 });
	writeMeasuredLayout(persistence, 'tasks', 'page', { paginationSize: 25 }, { clientWidth: 0 });
	assert.deepEqual(persistence.read('tasks', 'sort'), sort);
	assert.deepEqual(persistence.read('tasks', 'page'), { paginationSize: 25 });
});

test('writeMeasuredLayout: a grid whose container is gone has no width to measure', () => {
	const { persistence } = storeOverPrefs();
	writeMeasuredLayout(persistence, 'tasks', 'columns', [{ field: 'name', width: 40, visible: true }], null);
	assert.equal(persistence.read('tasks', 'columns'), false);
});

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
