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
// GRAPH RESULTS — a read_query reply resolved into table rows and model input
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ReadQueryResult } from '../src/connect';
import { EMPTY_MODEL, mergePath, modelFromResult } from '../src/graph/model';
import { cellText, countText, emptyText, resolveResult, truncationOf, truncationText } from '../src/graph/results';
import { deepFreeze, node, rel } from './support/generate';

/** A valid reply in the shape graph_result.collect_graph sends. */
function reply(fields: Partial<Omit<ReadQueryResult, 'nodes' | 'relationships'>> & { nodes?: object[]; relationships?: object[] }): ReadQueryResult {
	return { valid: true, query: 'MATCH p RETURN p', rows: [], nodes: [], relationships: [], truncated: false, truncated_by: null, ...fields } as ReadQueryResult;
}

const ada = node('1', ['Person'], { name: 'Ada' });
const bob = node('2', ['Person']);
const acme = node('3', ['Company']);
// Stored 2 -> 1, so a path 1 -> 2 walks it backwards.
const knows = rel('10', 'KNOWS', '2', '1');
const works = rel('11', 'WORKS_AT', '2', '3');

describe('resolving a read_query reply', () => {
	it('turns node, relationship and path cells into entities, model nodes and edges with the wire ids', () => {
		const resolved = resolveResult(reply({
			rows: [{ a: { kind: 'node', id: '1' }, r: { kind: 'relationship', id: '11' }, p: { kind: 'path', nodes: ['1', '2', '3'], relationships: ['10', '11'] } }],
			nodes: [ada, bob, acme],
			relationships: [knows, works],
		}));
		assert.deepEqual(resolved.columns, ['a', 'r', 'p']);
		assert.deepEqual(resolved.rows[0].a, { kind: 'node', node: ada });
		assert.deepEqual(resolved.rows[0].r, { kind: 'relationship', relationship: works });
		const model = modelFromResult(resolved.entities);
		assert.deepEqual([[...model.nodes.keys()], [...model.relationships.keys()]], [['1', '2', '3'], ['10', '11']]);
		assert.equal(resolved.paths.length, 1);
		assert.deepEqual(resolved.paths[0].nodes.map((n) => n.id), ['1', '2', '3'], 'traversal order');
		assert.deepEqual([resolved.paths[0].relationships[0].start, resolved.paths[0].relationships[0].end], ['2', '1'], 'stored direction');
		const merged = mergePath(EMPTY_MODEL, resolved.paths[0]);
		assert.deepEqual([merged.addedNodes, merged.addedRelationships], [['1', '2', '3'], ['10', '11']]);
		assert.equal(cellText(resolved.rows[0].p), '(Person 1)<-[KNOWS 10]-(Person 2)-[WORKS_AT 11]->(Company 3)');
	});

	it('resolves references nested in lists and wrapped maps, and keeps data maps as data', () => {
		const resolved = resolveResult(reply({
			rows: [{
				friends: [{ kind: 'node', id: '1' }, [{ kind: 'node', id: '2' }]],
				wrapped: { kind: 'map', value: { kind: 'Person', who: { kind: 'node', id: '1' } } },
				// A returned map that looks like a reference: the driver wraps it, and its fields are plain cells.
				lookalike: { kind: 'map', value: { kind: 'node', id: '2' } },
				plain: { name: 'Ada', n: 1 },
			}],
			nodes: [ada, bob],
		}));
		const row = resolved.rows[0];
		assert.deepEqual(row.friends, [{ kind: 'node', node: ada }, [{ kind: 'node', node: bob }]]);
		assert.deepEqual(row.wrapped, { kind: 'map', value: { kind: 'Person', who: { kind: 'node', node: ada } } });
		assert.deepEqual(row.lookalike, { kind: 'map', value: { kind: 'node', id: '2' } });
		assert.deepEqual(row.plain, { kind: 'map', value: { name: 'Ada', n: 1 } });
		assert.equal(cellText(row.friends), '[(Person 1), [(Person 2)]]');
		assert.equal(cellText(row.lookalike), '{kind: "node", id: "2"}');
	});

	it('marks and counts a dangling reference instead of throwing', () => {
		const resolved = resolveResult(reply({
			rows: [{ n: { kind: 'node', id: '99' }, r: { kind: 'relationship', id: '77' }, p: { kind: 'path', nodes: ['1', '98'], relationships: ['10', '76'] }, q: { kind: 'path', nodes: ['98'], relationships: [] } }],
			nodes: [ada],
			relationships: [knows],
		}));
		const row = resolved.rows[0];
		assert.deepEqual(row.n, { kind: 'missing', ref: 'node', ids: ['99'] });
		assert.deepEqual(row.r, { kind: 'missing', ref: 'relationship', ids: ['77'] });
		assert.deepEqual(row.p, { kind: 'missing', ref: 'path', ids: ['98', '76'] });
		assert.deepEqual([resolved.paths, resolved.missing], [[], { nodes: 2, relationships: 2 }]);
		assert.deepEqual([cellText(row.n), cellText(row.r), cellText(row.p), cellText(row.q)], ['(missing node 99)', '(missing relationship 77)', '(path with 2 missing elements)', '(path with 1 missing element)']);
	});

	it('keeps ids past 2^53 verbatim, keeps node and relationship ids apart, and never changes the reply', () => {
		const big = '11821949021847553123';
		const input = deepFreeze(reply({
			rows: [{ n: { kind: 'node', id: '0' }, r: { kind: 'relationship', id: '0' }, b: { kind: 'node', id: big }, id: 9007199254740993 }],
			nodes: [node('0', ['A']), node(big, ['B'])],
			relationships: [rel('0', 'T', '0', big)],
		}));
		const resolved = resolveResult(input);
		const row = resolved.rows[0];
		assert.deepEqual([cellText(row.n), cellText(row.r), cellText(row.b)], ['(A 0)', '[T 0]', `(B ${big})`]);
		assert.equal(row.id, 9007199254740993, 'a plain number cell is left as sent');
		assert.deepEqual([...modelFromResult(resolved.entities).relationships.keys()], ['0']);
	});

	it('draws a relationship whose ends the reply does not list, with id-only end nodes', () => {
		// MATCH ()-[r]->() RETURN r lists r but not its ends.
		const resolved = resolveResult(reply({ rows: [{ r: { kind: 'relationship', id: '10' } }, { a: { kind: 'node', id: '1' }, r: { kind: 'relationship', id: '11' } }], nodes: [ada], relationships: [knows, works] }));
		const model = modelFromResult(resolved.entities);
		assert.deepEqual([[...model.nodes.keys()], [...model.relationships.keys()], model.hiddenRelationships], [['1', '2', '3'], ['10', '11'], 0]);
		assert.deepEqual([model.nodes.get('1'), model.nodes.get('3')], [ada, { id: '3', labels: [], properties: {} }], 'a listed node is kept as sent');
		assert.equal(resolved.missing.nodes, 0);
	});
});

describe('countText', () => {
	it('uses the singular for one only', () => {
		assert.deepEqual([0, 1, 2].map((n) => countText(n, 'row')), ['0 rows', '1 row', '2 rows']);
	});
});

describe('truncation', () => {
	it('flags a cut result and names the cap that cut it', () => {
		const rows = truncationOf(reply({ rows: [{ n: 1 }, { n: 2 }], truncated: true, truncated_by: 'rows', row_limit: 2 }));
		assert.deepEqual(rows, { truncated: true, by: 'rows', shown: 2 });
		assert.equal(truncationText(rows), 'Only the first 2 rows are shown.');
		// The server's own reply cap (FalkorDB RESULTSET_SIZE) stopped below the requested limit.
		const serverCut = resolveResult(reply({ rows: [{ n: 1 }, { n: 2 }, { n: 3 }], truncated: true, truncated_by: 'rows', row_limit: 100 }));
		assert.equal(truncationText(serverCut.truncation), 'Only the first 3 rows are shown.');
		assert.deepEqual(
			['nodes', 'relationships', 'bytes'].map((by) => truncationText(truncationOf(reply({ truncated: true, truncated_by: by })))),
			['graph node', 'relationship', 'bytes'].map((noun) => `The result was cut at the node's ${noun} cap, so the rows after it are not shown.`)
		);
		assert.equal(truncationOf(reply({ truncated_by: 'nodes' })).truncated, true, 'truncated_by alone counts');
		assert.equal(truncationText(truncationOf(reply({ truncated: true }))), "The result was cut at the node's size cap, so the rows after it are not shown.", 'the flag alone counts');
	});

	it('says a first row past a cap was dropped, not that the query returned none', () => {
		const dropped = ['nodes', 'relationships'].map((by) => emptyText(resolveResult(reply({ rows: [], truncated: true, truncated_by: by })).truncation));
		assert.deepEqual(dropped, ['graph node', 'relationship'].map((noun) => `The first row alone passed the node's ${noun} cap, so it was dropped.`));
		assert.equal(emptyText(resolveResult(reply({ rows: [] })).truncation), 'The query returned no rows.');
		// The grid shows the same sentence when a search hides every row of a cut result.
		const kept = resolveResult(reply({ rows: [{ n: 1 }], truncated: true, truncated_by: 'nodes' }));
		assert.equal(emptyText(kept.truncation), 'The query returned no rows.');
	});

	it('does not flag a whole result', () => {
		const whole = truncationOf(reply({ truncated: false, truncated_by: null }));
		assert.deepEqual([whole.truncated, truncationText(whole), truncationOf({}).truncated], [false, null, false]);
	});
});
