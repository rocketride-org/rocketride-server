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
// SAVED QUERIES — the `graph.savedQueries` pref as stored, a dropped write, the load guard
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { replacesUnrunText } from '../src/views/QueryView';
import { savedQueries } from '../src/userData/savedQueries';
import { prefsFile } from './prefsFile';

const KEY = 'acme.movies:neo4j_1';
const { editSavedQueries, newSavedQuery } = savedQueries;

describe('saved queries', () => {
	it('stores each query under graph.savedQueries as { id, name, cypher, at }, named from a leading // comment', () => {
		const prefs = prefsFile().realm();
		const query = newSavedQuery('Actors', 'MATCH (p:Person) RETURN p', 1);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query }), null);
		const stored = JSON.stringify({ [KEY]: [{ id: query.id, name: 'Actors', cypher: 'MATCH (p:Person) RETURN p', at: 1 }] });
		assert.equal(JSON.stringify(prefs.getPref('graph.savedQueries')), stored);
		assert.equal(savedQueries.suggestQueryName('// Actors\nMATCH (p) RETURN p'), 'Actors');
	});

	it('says so when the prefs drop the write (no provider mounted), instead of reporting a save', () => {
		const dropped = { getPref: (): unknown => undefined, setPref: (): void => undefined };
		const query = newSavedQuery('Actors', 'RETURN 1', 1);
		assert.equal(editSavedQueries(dropped, KEY, { action: 'add', query }), 'Not saved: preferences are not available here.');
		const kept = prefsFile().realm();
		assert.equal(editSavedQueries(kept, KEY, { action: 'add', query }), null);
		const readOnly = { getPref: kept.getPref, setPref: (): void => undefined };
		assert.equal(editSavedQueries(readOnly, KEY, { action: 'rename', id: query.id, name: 'Other' }), 'Not renamed: preferences are not available here.');
		assert.equal(editSavedQueries(readOnly, KEY, { action: 'remove', id: query.id }), 'Not deleted: preferences are not available here.');
	});

	it('opening a saved query asks first only when the editor holds text that has not been run', () => {
		assert.equal(replacesUnrunText('MATCH (n) RETURN n', 'MATCH (n) RETURN n'), false);
		assert.equal(replacesUnrunText('  ', 'RETURN 1'), false);
		assert.equal(replacesUnrunText('MATCH (p:Person) RETURN p', 'MATCH (n) RETURN n'), true);
	});
});
