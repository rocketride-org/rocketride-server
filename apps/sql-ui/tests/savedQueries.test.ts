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
// SAVED QUERIES — the `sql.savedQueries` pref: survives a reload, merges per entry
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_SAVED_QUERIES, MAX_SAVED_SQL_CHARS, SAVED_QUERIES_PREF, editSavedQueries, newSavedQuery, savedQueriesFor } from '../src/sql/savedQueries';

const KEY = 'acme.p1:db_1';

/**
 * The workspace prefs file as realms see it: a write replaces the whole key,
 * and every read parses the stored JSON, as a read after a reload does.
 */
function prefsFile(initial: Record<string, unknown> = {}) {
	let file = JSON.stringify(initial);
	const realm = () => ({
		getPref: (key: string): unknown => (JSON.parse(file) as Record<string, unknown>)[key],
		setPref: (key: string, value: unknown): void => {
			file = JSON.stringify({ ...(JSON.parse(file) as Record<string, unknown>), [key]: value });
		},
	});
	return { realm };
}

/** One connection's saved queries as a freshly loaded realm reads them. */
const reloaded = (file: ReturnType<typeof prefsFile>, key = KEY) => savedQueriesFor(file.realm().getPref(SAVED_QUERIES_PREF), key);

describe('saved queries', () => {
	it('survives a reload: saved, renamed and deleted through the pref', () => {
		const file = prefsFile();
		const prefs = file.realm();
		const query = newSavedQuery('Open orders', 'SELECT * FROM orders WHERE open', 1);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query }), null);
		assert.deepEqual(reloaded(file), [query]);

		assert.equal(editSavedQueries(prefs, KEY, { action: 'rename', id: query.id, name: `  Still\nopen${String.fromCodePoint(0x202e)} ` }), null);
		assert.equal(reloaded(file)[0].name, 'Still open');

		assert.equal(editSavedQueries(prefs, KEY, { action: 'remove', id: query.id }), null);
		assert.deepEqual(reloaded(file), []);
	});

	it('merges per entry: another realm\'s saves made in between are kept', () => {
		const file = prefsFile();
		const here = file.realm();
		const there = file.realm();
		const first = newSavedQuery('A', 'SELECT 1', 1);
		editSavedQueries(here, KEY, { action: 'add', query: first });
		editSavedQueries(there, KEY, { action: 'add', query: newSavedQuery('B', 'SELECT 2', 2) });
		editSavedQueries(there, 'other:db', { action: 'add', query: newSavedQuery('C', 'SELECT 3', 3) });

		editSavedQueries(here, KEY, { action: 'rename', id: first.id, name: 'A2' });
		assert.deepEqual(reloaded(file).map((q) => q.name), ['B', 'A2']);
		assert.deepEqual(reloaded(file, 'other:db').map((q) => q.name), ['C']);
	});

	it('does not bring back a query another realm deleted', () => {
		const file = prefsFile();
		const query = newSavedQuery('A', 'SELECT 1', 1);
		editSavedQueries(file.realm(), KEY, { action: 'add', query });
		editSavedQueries(file.realm(), KEY, { action: 'remove', id: query.id });
		assert.match(editSavedQueries(file.realm(), KEY, { action: 'rename', id: query.id, name: 'B' }) ?? '', /no longer exists/);
		assert.deepEqual(reloaded(file), []);
	});

	it('refuses past a bound with a sentence and writes nothing', () => {
		const prefs = prefsFile().realm();
		const big = 'x'.repeat(MAX_SAVED_SQL_CHARS + 1);
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('Big', big) }) ?? '', /at most 16,384 characters/);
		assert.equal(prefs.getPref(SAVED_QUERIES_PREF), undefined);

		for (let i = 0; i < MAX_SAVED_QUERIES; i++) editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery(`Q${i}`, 'SELECT 1') });
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('One more', 'SELECT 1') }) ?? '', /already keeps 50/);
		assert.equal(savedQueriesFor(prefs.getPref(SAVED_QUERIES_PREF), KEY).length, MAX_SAVED_QUERIES);
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('   ', 'SELECT 1') }) ?? '', /give the query a name/);
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('n'.repeat(121), 'SELECT 1') }) ?? '', /at most 120 characters/);

		// The whole key is capped too, across connections.
		const near = 'x'.repeat(MAX_SAVED_SQL_CHARS);
		const results = Array.from({ length: 20 }, (_, i) => editSavedQueries(prefs, `c${i}`, { action: 'add', query: newSavedQuery('Near', near) }));
		assert.match(results.find(Boolean) ?? '', /saved queries are full/);
	});

	it('keeps entries this build cannot read when it writes', () => {
		const unknown = { id: 'n1', title: 'from a newer build' };
		const prefs = prefsFile({ [SAVED_QUERIES_PREF]: { [KEY]: [unknown] } }).realm();
		editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('A', 'SELECT 1', 1) });
		const stored = prefs.getPref(SAVED_QUERIES_PREF) as Record<string, unknown[]>;
		assert.deepEqual(stored[KEY][1], unknown);
		assert.equal(savedQueriesFor(stored, KEY).length, 1);
	});
	it('says so when the prefs drop the write (no provider mounted), instead of reporting a save', () => {
		const dropped = { getPref: (): unknown => undefined, setPref: (): void => undefined };
		const query = newSavedQuery('Open orders', 'SELECT 1', 1);
		assert.equal(editSavedQueries(dropped, KEY, { action: 'add', query }), 'Not saved: preferences are not available here.');
		const file = prefsFile();
		const kept = file.realm();
		assert.equal(editSavedQueries(kept, KEY, { action: 'add', query }), null);
		const readOnly = { getPref: kept.getPref, setPref: (): void => undefined };
		assert.equal(editSavedQueries(readOnly, KEY, { action: 'rename', id: query.id, name: 'Other' }), 'Not renamed: preferences are not available here.');
		assert.equal(editSavedQueries(readOnly, KEY, { action: 'remove', id: query.id }), 'Not deleted: preferences are not available here.');
	});
});
