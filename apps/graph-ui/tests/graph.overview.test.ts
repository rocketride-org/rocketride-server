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
import type { CypherDialect } from '../src/connect';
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

const tiles = (answer: unknown): Record<string, number> => Object.fromEntries(overviewOf(parseSchema(answer), 'neo4j').tiles.map((t) => [t.id, t.value]));

describe('overview', () => {
	it('counts what get_schema lists, each once', () => {
		assert.deepEqual(tiles(ANSWER), { labels: 2, types: 3, keys: 3, patterns: 4 });
		assert.deepEqual(tiles('not a schema'), { labels: 0, types: 0, keys: 0, patterns: 0 });
		const none = overviewOf(parseSchema('not a schema'), 'neo4j');
		assert.deepEqual([none.labels, none.types], [[], []]);
	});

	it('lists labels and relationship types in the answer order', () => {
		const view = overviewOf(parseSchema(ANSWER), 'neo4j');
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

	it('says when a count is the most the node lists', () => {
		const notes = (dialect: CypherDialect, labels: number, types: number, ends = 1): string[] =>
			overviewOf(parseSchema({
				labels: Array.from({ length: labels }, (_, i) => `L${i}`),
				relationships: Array.from({ length: types * ends }, (_, i) => ({ type: `T${i % types}`, start: 'L0', end: `L${Math.floor(i / types)}` })),
			}), dialect).capped;
		const labels = 'The node lists at most 200 labels, so there may be more.';
		assert.deepEqual(notes('age', 200, 100), [labels, 'The node lists at most 100 relationship types, so there may be more.']);
		assert.deepEqual(notes('age', 199, 99), []);
		// FalkorDB caps the patterns, so a few types can use up the list.
		assert.deepEqual(notes('falkordb', 200, 4, 25), [labels, 'The node lists at most 100 patterns, so there may be more patterns and relationship types.']);
		assert.deepEqual(notes('falkordb', 199, 99), []);
		assert.deepEqual(notes('neo4j', 200, 100), []);
	});

	it('counts a FalkorDB pattern with an unlabelled end towards the cap', () => {
		const rows = Array.from({ length: 100 }, (_, i) => ({ type: 'T', start: i === 0 ? '' : 'A', end: `B${i}` }));
		const view = overviewOf(parseSchema({ labels: ['A'], relationships: rows }), 'falkordb');
		assert.equal(view.tiles.find((t) => t.id === 'patterns')?.value, 99);
		assert.deepEqual(view.capped, ['The node lists at most 100 patterns, so there may be more patterns and relationship types.']);
	});
});
