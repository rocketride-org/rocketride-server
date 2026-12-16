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
// EXPLORER — SAVED QUERIES: merges per entry, never trims what is stored, bounds what it shows
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { IPrefsApi } from 'shell';
import { MAX_SAVED_NAME_CHARS, MAX_SAVED_QUERIES, MAX_SAVED_TEXT_CHARS, createSavedQueriesStore } from './savedQueries';

const KEY = 'acme.movies:neo4j_1';
const { editSavedQueries, newSavedQuery, savedQueriesFor } = createSavedQueriesStore({ prefKey: 'saved', textField: 'text', noun: 'query', comment: '//', sizeAcross: 'connection' });

/** The prefs file, JSON round-tripped like the real one. */
function prefsFile(initial: Record<string, unknown> = {}): IPrefsApi {
	const values = JSON.parse(JSON.stringify(initial)) as Record<string, unknown>;
	return { getPref: (key) => values[key], setPref: (key, value) => void (values[key] = JSON.parse(JSON.stringify(value))) };
}
const names = (prefs: IPrefsApi, key = KEY) => savedQueriesFor(prefs.getPref('saved'), key).map((q) => q.name);

describe('saved queries', () => {
	it('merges per entry, and never brings back what another realm deleted', () => {
		const prefs = prefsFile();
		const first = newSavedQuery('A', 'RETURN 1', 1);
		editSavedQueries(prefs, KEY, { action: 'add', query: first });
		editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('B', 'RETURN 2', 2) });
		editSavedQueries(prefs, 'other:age_1', { action: 'add', query: newSavedQuery('C', 'RETURN 3', 3) });
		editSavedQueries(prefs, KEY, { action: 'rename', id: first.id, name: 'A2' });
		assert.deepEqual(names(prefs), ['B', 'A2']);
		assert.deepEqual(names(prefs, 'other:age_1'), ['C']);

		editSavedQueries(prefs, KEY, { action: 'remove', id: first.id });
		assert.match(editSavedQueries(prefs, KEY, { action: 'rename', id: first.id, name: 'A3' }) ?? '', /no longer exists/);
		assert.deepEqual(names(prefs), ['B']);
	});

	it('never trims what is stored: keeps entries it cannot read, refuses past the count cap, and reads within the caps', () => {
		const unknown = { id: 'n1', title: 'from a newer build' };
		const known = { id: 'k', name: 'K', text: 'RETURN 1', at: 0, tags: ['newer'] };
		const prefs = prefsFile({ saved: { [KEY]: [unknown, 42, known] } });
		editSavedQueries(prefs, KEY, { action: 'add', query: newSavedQuery('A', 'RETURN 1', 1) });
		assert.equal(editSavedQueries(prefs, KEY, { action: 'rename', id: 'k', name: 'K2' }), null);
		assert.deepEqual((prefs.getPref('saved') as Record<string, unknown[]>)[KEY].slice(1), [unknown, 42, { ...known, name: 'K2' }]);

		for (let i = 0; i < MAX_SAVED_QUERIES; i++) editSavedQueries(prefs, 'full', { action: 'add', query: newSavedQuery(`Q${i}`, 'RETURN 1') });
		assert.match(editSavedQueries(prefs, 'full', { action: 'add', query: newSavedQuery('One more', 'RETURN 1') }) ?? '', /already keeps 50/);
		assert.equal(names(prefs, 'full').length, MAX_SAVED_QUERIES);

		const entry = (i: number, text = 'RETURN 1') => ({ id: `q${i}`, name: `${String.fromCodePoint(0x202e)}evil\nname${'x'.repeat(300)}`, text, at: i });
		const read = savedQueriesFor({ [KEY]: [entry(0, 'x'.repeat(MAX_SAVED_TEXT_CHARS + 1)), ...Array.from({ length: 60 }, (_, i) => entry(i + 1))] }, KEY);
		assert.equal(read.length, MAX_SAVED_QUERIES);
		assert.equal(read[0].id, 'q1');
		assert.ok(read.every((q) => q.name.length <= MAX_SAVED_NAME_CHARS && q.name.startsWith('evil name')));
	});
});
