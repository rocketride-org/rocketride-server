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
// GRAPH — OVERVIEW COUNTS FROM get_schema
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { overviewOf } from '../src/graph/overview';
import { parseSchema } from '../src/graph/schemaView';

/** A get_schema answer as the graph base sends it, with repeats and a malformed entry. */
const ANSWER = {
	labels: ['Person', 'Movie', 'Person'],
	nodes: {
		Person: [{ property: 'name', type: 'STRING' }, { property: 'born', type: 'INTEGER' }],
		Movie: [{ property: 'title', type: 'STRING' }, { property: 'name', type: 'STRING' }],
	},
	relationships: [
		{ type: 'ACTED_IN', start: 'Person', end: 'Movie' },
		{ type: 'ACTED_IN', start: 'Person', end: 'Person' },
		{ type: 'ACTED_IN', start: 'Person', end: 'Movie' },
		{ type: 'FOLLOWS', start: 'Person', end: 'Person' },
		{ type: 'DIRECTED', start: 'Person', end: 'Movie' },
		{ start: 'Person', end: 'Movie' },
	],
};

const tiles = (answer: unknown): Record<string, number> => Object.fromEntries(overviewOf(parseSchema(answer)).tiles.map((t) => [t.id, t.value]));

describe('overview', () => {
	it('counts what get_schema lists, each once', () => {
		assert.deepEqual(tiles(ANSWER), { labels: 2, types: 3, keys: 3, patterns: 4 });
		assert.deepEqual(tiles('not a schema'), { labels: 0, types: 0, keys: 0, patterns: 0 });
		const none = overviewOf(parseSchema('not a schema'));
		assert.deepEqual([none.labels, none.types], [[], []]);
	});

	it('lists labels and relationship types in the answer order', () => {
		const view = overviewOf(parseSchema(ANSWER));
		assert.deepEqual(view.labels, [
			{ name: 'Person', properties: 'name (STRING), born (INTEGER)' },
			{ name: 'Movie', properties: 'title (STRING), name (STRING)' },
		]);
		assert.deepEqual(view.types, [
			{ type: 'ACTED_IN', ends: 'Person -> Movie, Person -> Person' },
			{ type: 'FOLLOWS', ends: 'Person -> Person' },
			{ type: 'DIRECTED', ends: 'Person -> Movie' },
		]);
	});
});
