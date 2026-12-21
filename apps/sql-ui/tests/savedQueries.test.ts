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
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// SAVED QUERIES — the `sql.savedQueries` pref as stored, SQL's own sentences (the store is shared/explorer's)
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { savedQueries } from '../src/sql/savedQueries';

const KEY = 'acme.p1:db_1';
const { editSavedQueries, newSavedQuery } = savedQueries;

function prefsFile() {
	const values: Record<string, unknown> = {};
	return { values, getPref: (key: string): unknown => values[key], setPref: (key: string, value: unknown): void => void (values[key] = JSON.parse(JSON.stringify(value))) };
}

describe('saved queries', () => {
	it('stores each query under sql.savedQueries as { id, name, sql, at }', () => {
		const prefs = prefsFile();
		const query = newSavedQuery('Open orders', 'SELECT * FROM orders WHERE open', 1);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query }), null);
		const stored = JSON.stringify({ [KEY]: [{ id: query.id, name: 'Open orders', sql: 'SELECT * FROM orders WHERE open', at: 1 }] });
		assert.equal(JSON.stringify(prefs.values['sql.savedQueries']), stored);
	});

	it('caps the whole key across connections, and names a save from a leading -- comment', () => {
		const prefs = prefsFile();
		const near = newSavedQuery('Near', 'x'.repeat(16 * 1024));
		const results = Array.from({ length: 20 }, (_, i) => editSavedQueries(prefs, `c${i}`, { action: 'add', query: near }));
		assert.equal(results.find(Boolean), 'Not saved: saved queries are full (256 KB across all connections). Delete some to save more.');
		assert.equal(savedQueries.suggestQueryName('-- Open orders\nSELECT 1'), 'Open orders');
	});

	it('says so when the prefs drop the write (no provider mounted), instead of reporting a save', () => {
		const dropped = { getPref: (): unknown => undefined, setPref: (): void => undefined };
		const query = newSavedQuery('Open orders', 'SELECT 1', 1);
		assert.equal(editSavedQueries(dropped, KEY, { action: 'add', query }), 'Not saved: preferences are not available here.');
		const kept = prefsFile();
		assert.equal(editSavedQueries(kept, KEY, { action: 'add', query }), null);
		const readOnly = { getPref: kept.getPref, setPref: (): void => undefined };
		assert.equal(editSavedQueries(readOnly, KEY, { action: 'rename', id: query.id, name: 'Other' }), 'Not renamed: preferences are not available here.');
		assert.equal(editSavedQueries(readOnly, KEY, { action: 'remove', id: query.id }), 'Not deleted: preferences are not available here.');
	});
});
