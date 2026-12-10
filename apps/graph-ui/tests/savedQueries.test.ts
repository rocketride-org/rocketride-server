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
// SAVED QUERIES — the `graph.savedQueries` pref: survives a reload, merges per entry
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { replacesUnrunText } from '../src/views/QueryView';
import { MAX_SAVED_CONNECTION_CHARS, MAX_SAVED_CYPHER_CHARS, MAX_SAVED_NAME_CHARS, MAX_SAVED_QUERIES, SAVED_QUERIES_PREF, editSavedQueries, newSavedQuery, savedQueriesFor, suggestQueryName } from '../src/userData/savedQueries';
import { prefsFile } from './prefsFile';

const KEY = 'acme.movies:neo4j_1';

/** One connection's saved queries as a freshly loaded realm reads them. */
const reloaded = (file: ReturnType<typeof prefsFile>, key = KEY) => savedQueriesFor(file.realm().getPref(SAVED_QUERIES_PREF), key);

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
		assert.deepEqual(reloaded(file).map((q) => q.name), ['B', 'A2']);
		assert.deepEqual(reloaded(file, 'other:age_1').map((q) => q.name), ['C']);

		editSavedQueries(there, KEY, { action: 'remove', id: first.id });
		assert.match(editSavedQueries(here, KEY, { action: 'rename', id: first.id, name: 'A3' }) ?? '', /no longer exists/);
		assert.deepEqual(reloaded(file).map((q) => q.name), ['B']);
	});

	it('refuses past a bound with a sentence and writes nothing', () => {
		const prefs = prefsFile().realm();
		const big = 'x'.repeat(MAX_SAVED_CYPHER_CHARS + 1);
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
		const stored = { [KEY]: [entry(0, 'x'.repeat(MAX_SAVED_CYPHER_CHARS + 1)), ...Array.from({ length: 60 }, (_, i) => entry(i + 1))] };
		const read = savedQueriesFor(stored, KEY);
		assert.equal(read.length, MAX_SAVED_QUERIES);
		assert.equal(read[0].id, 'q1');
		assert.ok(read.every((q) => q.name.length <= MAX_SAVED_NAME_CHARS && q.name.startsWith('evil name')));
	});

	it('counts toward the per-connection cap only what the drawer shows', () => {
		const entry = (i: number, cypher = 'RETURN 1') => ({ id: `q${i}`, name: `Q${i}`, cypher, at: i });
		const over = Array.from({ length: 5 }, (_, i) => entry(100 + i, 'x'.repeat(MAX_SAVED_CYPHER_CHARS + 1)));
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
		assert.ok(JSON.stringify(savedQueriesFor(prefs.getPref(SAVED_QUERIES_PREF), 'c2')).length > MAX_SAVED_CONNECTION_CHARS);
		assert.equal(editSavedQueries(prefs, 'c2', { action: 'rename', id: 'q0', name: 'x' }), null);
		const full = /^Not (saved|renamed): this connection's saved queries are full \(256 KB\)\. Delete some to save more\.$/;
		assert.match(editSavedQueries(prefs, 'c2', { action: 'rename', id: 'q1', name: 'A much longer name' }) ?? '', full);
		assert.match(editSavedQueries(prefs, 'c2', { action: 'add', query: newSavedQuery('A', 'RETURN 1') }) ?? '', full);
		for (const id of ['q2', 'q3', 'q4', 'q5']) editSavedQueries(prefs, 'c2', { action: 'remove', id });
		assert.equal(editSavedQueries(prefs, 'c2', { action: 'add', query: newSavedQuery('A', 'RETURN 1') }), null);
	});

	it('opening a saved query asks first only when the editor holds text that has not been run', () => {
		assert.equal(replacesUnrunText('MATCH (n) RETURN n', 'MATCH (n) RETURN n'), false);
		assert.equal(replacesUnrunText('  ', 'RETURN 1'), false);
		assert.equal(replacesUnrunText('MATCH (p:Person) RETURN p', 'MATCH (n) RETURN n'), true);
	});

	it('suggests a name from the first line, the text of a // comment when it is one', () => {
		assert.equal(suggestQueryName('\n  // Top actors\nMATCH (p) RETURN p'), 'Top actors');
		assert.equal(suggestQueryName('   '), 'Untitled query');
	});
});
