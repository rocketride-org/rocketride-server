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

	it('refuses a save past a bound with a sentence and writes nothing, and stores a name on one plain line', () => {
		const prefs = prefsFile();
		const refused = (name: string, sql: string) => editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery(name, sql) }) ?? '';
		assert.match(refused('Big', 'x'.repeat(16 * 1024 + 1)), /at most 16,384 characters/);
		assert.match(refused('   ', 'SELECT 1'), /give the query a name/);
		assert.match(refused('n'.repeat(121), 'SELECT 1'), /at most 120 characters/);
		assert.equal(prefs.values['sql.savedQueries'], undefined);

		const override = String.fromCodePoint(0x202e);
		const query = newSavedQuery(`  Open\norders${override} `, 'SELECT 1', 1);
		const stored = (): unknown => (prefs.values['sql.savedQueries'] as Record<string, { name: string }[]>)[KEY][0].name;
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query }), null);
		assert.equal(stored(), 'Open orders');
		assert.equal(editSavedQueries(prefs, KEY, { action: 'rename', id: query.id, name: `  Still\nopen${override} ` }), null);
		assert.equal(stored(), 'Still open');
	});

	it('still tidies a key already over 256 KB, and counts a connection stored past the 50 shown', () => {
		const prefs = prefsFile();
		const entry = (i: number, sql = 'SELECT 1') => ({ id: `q${i}`, name: `Q${i}`, sql, at: i });
		prefs.values['sql.savedQueries'] = { [KEY]: [entry(0)], big: Array.from({ length: 17 }, (_, i) => entry(i, 'x'.repeat(16 * 1024))), many: Array.from({ length: 52 }, (_, i) => entry(i)) };
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('More', 'SELECT 2') }) ?? '', /saved queries are full/);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'rename', id: 'q0', name: 'Q' }), null);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'remove', id: 'q0' }), null);
		assert.equal(editSavedQueries(prefs, 'many', { action: 'add', query: newSavedQuery('More', 'SELECT 2') }), 'Not saved: this connection keeps 52 saved queries, past the 50 shown. Delete 3 to save another.');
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
