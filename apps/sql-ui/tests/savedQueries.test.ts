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
// SAVED QUERIES — the `sql.savedQueries` pref as stored (the store is shared/explorer's)
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { editSavedQueries, newSavedQuery } from '../src/sql/savedQueries';

const KEY = 'acme.p1:db_1';

describe('saved queries', () => {
	it('stores each query under sql.savedQueries as { id, name, sql, at }', () => {
		const values: Record<string, unknown> = {};
		const prefs = { getPref: (key: string): unknown => values[key], setPref: (key: string, value: unknown): void => void (values[key] = JSON.parse(JSON.stringify(value))) };
		const query = newSavedQuery('Open orders', 'SELECT * FROM orders WHERE open', 1);
		assert.equal(editSavedQueries(prefs, KEY, { action: 'add', query }), null);
		const stored = JSON.stringify({ [KEY]: [{ id: query.id, name: 'Open orders', sql: 'SELECT * FROM orders WHERE open', at: 1 }] });
		assert.equal(JSON.stringify(values['sql.savedQueries']), stored);
	});
});
