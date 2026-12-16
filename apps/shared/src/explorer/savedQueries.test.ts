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
// EXPLORER — SAVED QUERIES: survives a reload, merges per entry, bounds what it shows
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { IPrefsApi } from 'shell';
import { MAX_SAVED_BAG_CHARS, MAX_SAVED_NAME_CHARS, MAX_SAVED_QUERIES, MAX_SAVED_TEXT_CHARS, createSavedQueriesStore } from './savedQueries';

const KEY = 'acme.movies:neo4j_1';
const SAVED_QUERIES_PREF = 'graph.savedQueries';
const graph = createSavedQueriesStore({ prefKey: SAVED_QUERIES_PREF, textField: 'cypher', noun: 'query', comment: '//', sizeAcross: 'connection' });
const sql = createSavedQueriesStore({ prefKey: 'sql.savedQueries', textField: 'sql', noun: 'statement', comment: '--', sizeAcross: 'all' });
const { editSavedQueries, newSavedQuery, savedQueriesFor } = graph;

/** The workspace prefs file as realms see it: a write replaces the whole key, and every read parses the stored JSON. */
function prefsFile(initial: Record<string, unknown> = {}): { realm: () => IPrefsApi } {
	let file = JSON.stringify(initial);
	const realm = (): IPrefsApi => ({
		getPref: (key) => (JSON.parse(file) as Record<string, unknown>)[key],
		setPref: (key, value) => {
			file = JSON.stringify({ ...(JSON.parse(file) as Record<string, unknown>), [key]: value });
		},
	});
	return { realm };
}

/** One connection's saved queries as a freshly loaded realm reads them. */
const reloaded = (file: ReturnType<typeof prefsFile>, key = KEY) => savedQueriesFor(file.realm().getPref(SAVED_QUERIES_PREF), key);
const names = (file: ReturnType<typeof prefsFile>, key = KEY) => reloaded(file, key).map((q) => q.name);

describe('saved queries', () => {
	it('survives a reload: saved, renamed and deleted through the pref', () => {
		const file = prefsFile();
		const prefs = file.realm();
		const query = newSavedQuery('Actors', 'MATCH (p:Person) RETURN p', 1);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query }), null);
		assert.deepEqual(reloaded(file), [query]);

		assert.equal(editSavedQueries(prefs, KEY, { action: 'rename', id: query.id, name: '  All\nactors ' }), null);
		assert.equal(reloaded(file)[0].name, 'All actors');

		assert.equal(editSavedQueries(prefs, KEY, { action: 'remove', id: query.id }), null);
		assert.deepEqual(reloaded(file), []);
	});

	it('merges per entry, and never brings back what another realm deleted', () => {
		const file = prefsFile();
		const here = file.realm();
		const there = file.realm();
		const first = newSavedQuery('A', 'RETURN 1', 1);
		editSavedQueries(here, KEY, { action: 'add', query: first });
		editSavedQueries(there, KEY, { action: 'add', query: newSavedQuery('B', 'RETURN 2', 2) });
		editSavedQueries(there, 'other:age_1', { action: 'add', query: newSavedQuery('C', 'RETURN 3', 3) });

		editSavedQueries(here, KEY, { action: 'rename', id: first.id, name: 'A2' });
		assert.deepEqual(names(file), ['B', 'A2']);
		assert.deepEqual(names(file, 'other:age_1'), ['C']);

		editSavedQueries(there, KEY, { action: 'remove', id: first.id });
		assert.match(editSavedQueries(here, KEY, { action: 'rename', id: first.id, name: 'A3' }) ?? '', /no longer exists/);
		assert.deepEqual(names(file), ['B']);
	});

	it('refuses past a bound with a sentence and writes nothing', () => {
		const prefs = prefsFile().realm();
		const big = 'x'.repeat(MAX_SAVED_TEXT_CHARS + 1);
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('Big', big) }) ?? '', /^Not saved: a saved query holds at most 16,384 characters/);
		const long = 'n'.repeat(MAX_SAVED_NAME_CHARS + 1);
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery(long, 'RETURN 1') }) ?? '', /^Not saved: a name holds at most 120 characters/);
		assert.match(editSavedQueries(prefs, KEY, { action: 'rename', id: 'q', name: long }) ?? '', /^Not renamed: a name holds at most 120 characters/);
		assert.equal(prefs.getPref(SAVED_QUERIES_PREF), undefined);

		for (let i = 0; i < MAX_SAVED_QUERIES; i++) editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery(`Q${i}`, 'RETURN 1') });
		assert.match(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('One more', 'RETURN 1') }) ?? '', /already keeps 50/);
		assert.equal(savedQueriesFor(prefs.getPref(SAVED_QUERIES_PREF), KEY).length, MAX_SAVED_QUERIES);
	});

	it('reads a missing or malformed pref as empty and keeps entries this build cannot read', () => {
		assert.deepEqual(savedQueriesFor(undefined, KEY), []);
		assert.deepEqual(savedQueriesFor({ [KEY]: { id: 'x' } }, KEY), []);

		const unknown = { id: 'n1', title: 'from a newer build' };
		const known = { id: 'k', name: 'K', cypher: 'RETURN 1', at: 0, tags: ['newer'] };
		const prefs = prefsFile({ 'graph.savedQueries': { [KEY]: [unknown, 42, known] } }).realm();
		editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('A', 'RETURN 1', 1) });
		// A rename keeps the fields a newer build added to the entry.
		assert.equal(editSavedQueries(prefs, KEY, { action: 'rename', id: 'k', name: 'K2' }), null);
		const stored = prefs.getPref(SAVED_QUERIES_PREF) as Record<string, unknown[]>;
		assert.deepEqual(stored[KEY].slice(1), [unknown, 42, { ...known, name: 'K2' }]);
		assert.equal(savedQueriesFor(stored, KEY).length, 2);
	});

	it('reads a stored list within the caps: count, plain names, and no oversized Cypher', () => {
		const entry = (i: number, cypher = 'RETURN 1') => ({ id: `q${i}`, name: `\u202Eevil\nname${'x'.repeat(300)}`, cypher, at: i });
		const stored = { [KEY]: [entry(0, 'x'.repeat(MAX_SAVED_TEXT_CHARS + 1)), ...Array.from({ length: 60 }, (_, i) => entry(i + 1))] };
		const read = savedQueriesFor(stored, KEY);
		assert.equal(read.length, MAX_SAVED_QUERIES);
		assert.equal(read[0].id, 'q1');
		assert.ok(read.every((q) => q.name.length <= MAX_SAVED_NAME_CHARS && q.name.startsWith('evil name')));
	});

	it('counts toward the per-connection cap only what the drawer shows', () => {
		const entry = (i: number, cypher = 'RETURN 1') => ({ id: `q${i}`, name: `Q${i}`, cypher, at: i });
		const over = Array.from({ length: 5 }, (_, i) => entry(100 + i, 'x'.repeat(MAX_SAVED_TEXT_CHARS + 1)));
		const prefs = prefsFile({ [SAVED_QUERIES_PREF]: { [KEY]: [...over, ...Array.from({ length: 45 }, (_, i) => entry(i))], c2: Array.from({ length: 52 }, (_, i) => entry(i)) } }).realm();
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('New', 'RETURN 2') }), null);
		assert.equal(savedQueriesFor(prefs.getPref(SAVED_QUERIES_PREF), KEY).length, 46);

		// Past the cap, the refusal says how many deletes free a place.
		const add = () => editSavedQueries(prefs, 'c2', { action: 'add', query: newSavedQuery('New', 'RETURN 2') });
		assert.equal(add(), 'Not saved: this connection keeps 52 saved queries, past the 50 shown. Delete 3 to save another.');
		editSavedQueries(prefs, 'c2', { action: 'remove', id: 'q0' });
		assert.equal(add(), 'Not saved: this connection keeps 51 saved queries, past the 50 shown. Delete 2 to save another.');
	});

	it('caps the size of what this drawer shows, so a delete there always frees space', () => {
		// Stored data no drawer here shows (an over-long query, another or orphaned connection's) never blocks a save.
		const entry = (i: number, cypher = 'x'.repeat(16000)) => ({ id: `q${i}`, name: 'Long name', cypher, at: i });
		const hidden = entry(99, 'x'.repeat(300000));
		const orphan = Array.from({ length: 17 }, (_, i) => entry(i));
		const prefs = prefsFile({ [SAVED_QUERIES_PREF]: { [KEY]: [hidden], 'old-address:n': orphan, c2: Array.from({ length: 20 }, (_, i) => entry(i)) } }).realm();
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('A', 'RETURN 1') }), null);

		// Over this connection's cap: a change that does not grow it is written, one that grows it is refused.
		assert.ok(JSON.stringify(savedQueriesFor(prefs.getPref(SAVED_QUERIES_PREF), 'c2')).length > MAX_SAVED_BAG_CHARS);
		assert.equal(editSavedQueries(prefs, 'c2', { action: 'rename', id: 'q0', name: 'x' }), null);
		const full = /^Not (saved|renamed): this connection's saved queries are full \(256 KB\)\. Delete some to save more\.$/;
		assert.match(editSavedQueries(prefs, 'c2', { action: 'rename', id: 'q1', name: 'A much longer name' }) ?? '', full);
		assert.match(editSavedQueries(prefs, 'c2', { action: 'add', query: newSavedQuery('A', 'RETURN 1') }) ?? '', full);
		for (const id of ['q2', 'q3', 'q4', 'q5']) editSavedQueries(prefs, 'c2', { action: 'remove', id });
		assert.equal(editSavedQueries(prefs, 'c2', { action: 'add', query: newSavedQuery('A', 'RETURN 1') }), null);
	});

	it('can cap the whole key instead, across connections', () => {
		const prefs = prefsFile().realm();
		const near = sql.newSavedQuery('Near', 'x'.repeat(MAX_SAVED_TEXT_CHARS));
		const results = Array.from({ length: 20 }, (_, i) => sql.editSavedQueries(prefs, `c${i}`, { action: 'add', query: near }));
		assert.equal(results.find(Boolean), 'Not saved: saved queries are full (256 KB across all connections). Delete some to save more.');
	});

	it("suggests a name from the first line, the text of the app's line comment when it is one", () => {
		assert.equal(graph.suggestQueryName('\n  // Top actors\nMATCH (p) RETURN p'), 'Top actors');
		assert.equal(sql.suggestQueryName('-- Open orders\nSELECT 1'), 'Open orders');
		assert.equal(graph.suggestQueryName('   '), 'Untitled query');
	});
});
