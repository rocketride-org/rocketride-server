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
// GRAPH MODEL — budgets, merges and stable ids
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_NEW_NEIGHBORS, MAX_NODES, MAX_RELATIONSHIPS } from '../src/graph/budgets';
import { collapseNode, connectNodes, dismissNodes, expandNode, isExpanded, mergePath, modelFromResult, neighborIds, relationshipsOf, revealMore } from '../src/graph/model';
import { deepFreeze, entitiesOf, generateGraph, node, rel } from './support/generate';

/** A star: center `c` with `count` leaves, relationships stored c -> leaf (leaf -> c when `inward`). */
function star(count: number, inward = false) {
	const leaves = Array.from({ length: count }, (_, i) => node(`leaf${i}`));
	const spokes = leaves.map((n, i) => (inward ? rel(`r${i}`, 'T', n.id, 'c') : rel(`r${i}`, 'T', 'c', n.id)));
	return entitiesOf([node('c'), ...leaves], spokes);
}

describe('a fresh result', () => {
	it('draws the first 300 nodes in result order, only relationships with both ends drawn, and never more than the caps', () => {
		const { nodes, relationships } = generateGraph({ nodes: 1000, relationships: 1500, seed: 7 });
		const model = modelFromResult(entitiesOf(nodes, relationships));
		const first300 = nodes.slice(0, 300).map((n) => n.id);
		assert.deepEqual([...model.nodes.keys()], first300);
		assert.equal(model.hiddenNodes, 700);
		for (const r of model.relationships.values()) assert.ok(model.nodes.has(r.start) && model.nodes.has(r.end));
		const dense = generateGraph({ nodes: 1500, relationships: 5000, seed: 11 });
		const full = modelFromResult(entitiesOf(dense.nodes, dense.relationships), 5000);
		assert.deepEqual([full.nodes.size, full.relationships.size], [MAX_NODES, MAX_RELATIONSHIPS]);
		const denseResult = entitiesOf(dense.nodes, dense.relationships);
		const revealed = revealMore(modelFromResult(denseResult), denseResult, 5000);
		assert.deepEqual([revealed.nodes.size, revealed.relationships.size], [MAX_NODES, MAX_RELATIONSHIPS], 'revealMore keeps both caps');
		const [d0, d1] = [dense.nodes[0].id, dense.nodes[1].id];
		const capped = mergePath(revealed, { nodes: [node('p1')], relationships: [rel('pp', 'T', 'p1', d0), rel('qq', 'T', d0, d1)] });
		assert.deepEqual([capped.model.nodes.size, capped.budget, capped.addedNodes, capped.addedRelationships], [MAX_NODES, 'nodes', [], []], 'a path on a full canvas adds nothing');
		const orphan = modelFromResult(entitiesOf([node('a')], [rel('r1', 'T', 'a', 'ghost')]));
		assert.deepEqual([orphan.relationships.size, orphan.hiddenRelationships], [0, 1], 'a relationship with a missing end is hidden');
	});

	it('revealMore draws more of the same result, keeps expansions, and counts a result node an expansion drew as shown', () => {
		const entities = entitiesOf(generateGraph({ nodes: 600, relationships: 0, seed: 3 }).nodes, []);
		const more = revealMore({ ...modelFromResult(entities), expansions: new Map([['x', new Set(['y'])]]) }, entities, 500);
		assert.deepEqual([more.nodes.size, more.hiddenNodes, more.expansions.get('x')?.has('y')], [500, 100, true]);
		const result = entitiesOf([node('a'), node('b')], [rel('ab', 'T', 'a', 'b')]);
		const expanded = revealMore(expandNode(modelFromResult(result, 1), 'a', result).model, result, 1000);
		assert.deepEqual([[...expanded.roots].sort(), expanded.hiddenNodes], [['a', 'b'], 0]);
		assert.deepEqual(collapseNode(expanded, 'a').removed, [], 'a result node stays on collapse');
		const abcd = entitiesOf([node('a'), node('b'), node('c'), node('d')], [rel('ad', 'T', 'a', 'd'), rel('ab', 'T', 'a', 'b'), rel('ba', 'T', 'b', 'a')]);
		const shown = revealMore(dismissNodes(modelFromResult(abcd, 3), ['b']), abcd, 3);
		assert.deepEqual([[...shown.nodes.keys()], [...shown.relationships.keys()], shown.hiddenNodes, shown.hiddenRelationships], [['a', 'c', 'd'], ['ad'], 0, 0], 'a dismissed node (and its relationships, either direction) stays dismissed and is not counted as hidden');
		const [grown, pathed] = [expandNode(modelFromResult(abcd, 3), 'a', abcd).model, mergePath(modelFromResult(abcd, 3), { nodes: [node('c'), node('d')], relationships: [] }).model];
		assert.deepEqual([grown.hiddenNodes, grown.hiddenRelationships, pathed.hiddenNodes, pathed.hiddenRelationships], [0, 0, 0, 1], 'the hidden counts follow expansions and paths');
	});
});

describe('merging an expansion', () => {
	it('adds at most 100 new neighbours, never duplicates a drawn one, and a repeat adds the next batch', () => {
		const batch = (from: number) => Array.from({ length: MAX_NEW_NEIGHBORS }, (_, i) => `leaf${i + from}`);
		const base = modelFromResult(star(30));
		const first = expandNode(base, 'c', star(250));
		assert.deepEqual([first.alreadyShown, first.skippedNeighbors], [30, 120]);
		assert.deepEqual(first.addedNodes, batch(30));
		assert.equal(first.addedRelationships.length, 100, 'the 30 drawn relationships are not added again');
		assert.deepEqual([...first.model.nodes.keys()].slice(0, 31), [...base.nodes.keys()], 'drawn ids keep their place');
		const again = expandNode(first.model, 'c', star(250));
		assert.deepEqual(again.addedNodes, batch(130));
		const collapsed = collapseNode(again.model, 'c');
		assert.deepEqual([isExpanded(again.model, 'c'), collapsed.removed.length, collapsed.model.nodes.size], [true, 200, 31], 'collapse removes both batches');
	});

	it('replaces drawn nodes and relationships with the fresher copy under the same id and place', () => {
		const base = modelFromResult(entitiesOf([node('c', ['A'], { v: 1 }), node('d', ['A'], { v: 1 })], [rel('cd', 'T', 'c', 'd', { v: 1 }), rel('dc', 'T', 'd', 'c')]));
		const answer = entitiesOf([node('c', ['A'], { v: 2 }), node('x'), node('d', ['A'], { v: 2 })], [rel('cx', 'T', 'c', 'x'), rel('cd', 'T', 'c', 'd', { v: 2 })]);
		const { model } = expandNode(base, 'c', answer);
		assert.deepEqual([...model.nodes.keys(), ...model.relationships.keys()], ['c', 'd', 'x', 'cd', 'dc', 'cx'], 'same ids, same places');
		assert.deepEqual([model.nodes.get('c')?.properties.v, model.nodes.get('d')?.properties.v, model.relationships.get('cd')?.properties.v], [2, 2, 2]);
	});

	it('keeps stored direction, self loops and parallel relationships', () => {
		const answer = entitiesOf([node('c'), node('x'), node('y')], [rel('loop', 'T', 'c', 'c'), rel('p1', 'T', 'c', 'x'), rel('p2', 'T', 'c', 'x'), rel('in', 'T', 'y', 'c')]);
		const { model, addedNodes, alreadyShown } = expandNode(modelFromResult(entitiesOf([node('c')], [])), 'c', answer);
		assert.deepEqual([addedNodes, alreadyShown], [['x', 'y'], 0], 'an incoming-only neighbour is added; the loop and the parallel are not counted as shown');
		const drawn = [...model.relationships.values()].map((r) => `${r.id}:${r.start}>${r.end}`);
		assert.deepEqual(drawn, ['loop:c>c', 'p1:c>x', 'p2:c>x', 'in:y>c']);
	});

	it('stops at the node and relationship budgets', () => {
		const full = modelFromResult(entitiesOf([...generateGraph({ nodes: 995, relationships: 0, seed: 1 }).nodes, node('c')], []), 1000);
		const outcome = expandNode(full, 'c', star(50, true));
		assert.deepEqual([outcome.model.nodes.size, outcome.budget, outcome.skippedNeighbors, outcome.addedRelationships.length], [MAX_NODES, 'nodes', 46, 4], "a skipped neighbour's relationship is not drawn");
		const rels = Array.from({ length: MAX_RELATIONSHIPS }, (_, i) => rel(`p${i}`, 'T', 'm0', 'm1'));
		const blocked = expandNode(modelFromResult(entitiesOf([node('m0'), node('m1')], rels)), 'm0', entitiesOf([node('m0'), node('m2')], [rel('one-more', 'T', 'm0', 'm2')]));
		assert.deepEqual([blocked.budget, blocked.model.relationships.size], ['relationships', MAX_RELATIONSHIPS]);
		assert.equal(connectNodes(blocked.model, entitiesOf([], [rel('one-more', 'T', 'm0', 'm2')])).budget, 'relationships');
	});

	it('never mutates the previous model or the wire objects', () => {
		const entities = deepFreeze(star(10));
		const base = deepFreeze(modelFromResult(entitiesOf([node('c')], [])));
		const outcome = expandNode(base, 'c', entities);
		assert.equal(outcome.model.nodes.get('leaf1'), entities.nodes.get('leaf1'));
		assert.deepEqual([base.nodes.size, dismissNodes(deepFreeze(outcome.model), ['leaf0']).nodes.size], [1, 10]);
	});
});

describe('paths, connect and removal', () => {
	it('mergePath and connect add only what is not drawn, keep drawn ids in place and each relationship as stored', () => {
		const base = modelFromResult(entitiesOf([node('a'), node('b')], [rel('ab', 'T', 'a', 'b')]));
		const { model, addedNodes, addedRelationships } = mergePath(base, { nodes: [node('z'), node('b'), node('a')], relationships: [rel('zb', 'T', 'z', 'b'), rel('ab', 'T', 'a', 'b')] });
		assert.deepEqual([addedNodes, addedRelationships, [...model.nodes.keys()], [...model.relationships.keys()]], [['z'], ['zb'], ['a', 'b', 'z'], ['ab', 'zb']], 'drawn ids keep their place');
		assert.deepEqual([model.relationships.get('zb')?.start, model.relationships.get('zb')?.end, model.roots.has('z')], ['z', 'b', false]);
		const connected = connectNodes(base, entitiesOf([node('z')], [rel('ba', 'T', 'b', 'a'), rel('ab', 'T', 'a', 'b'), rel('az', 'T', 'a', 'z'), rel('za', 'T', 'z', 'a')]));
		assert.deepEqual([[...connected.model.relationships.keys()], connected.addedRelationships], [['ab', 'ba'], ['ba']], 'connect: drawn nodes only, already-drawn ids not reported');
	});

	it('dismiss removes nodes and every relationship touching them, and a late expansion of a dismissed node draws nothing', () => {
		const model = modelFromResult(entitiesOf([node('a'), node('b'), node('c')], [rel('ab', 'T', 'a', 'b'), rel('bc', 'T', 'b', 'c'), rel('ac', 'T', 'a', 'c'), rel('ca', 'T', 'c', 'a')]));
		const next = dismissNodes({ ...model, expansions: new Map([['a', new Set(['b', 'c'])]]) }, ['b']);
		assert.deepEqual([[...next.nodes.keys()], [...next.relationships.keys()], [...(next.expansions.get('a') ?? [])]], [['a', 'c'], ['ac', 'ca'], ['c']]);
		const late = expandNode(next, 'b', entitiesOf([node('b'), node('n')], [rel('bn', 'T', 'b', 'n')]));
		assert.deepEqual([late.model === next, late.addedNodes, isExpanded(late.model, 'b')], [true, [], false]);
	});

	it('collapse removes what hangs only from the collapsed node, chains included', () => {
		let model = modelFromResult(entitiesOf([node('c'), node('r'), node('d')], []));
		model = expandNode(model, 'c', entitiesOf([node('a'), node('b'), node('e'), node('f')], [rel('ca', 'T', 'c', 'a'), rel('cb', 'T', 'c', 'b'), rel('ce', 'T', 'c', 'e'), rel('ar', 'T', 'a', 'r')])).model;
		model = expandNode(model, 'd', entitiesOf([node('b')], [rel('db', 'T', 'd', 'b')])).model;
		model = expandNode(model, 'e', entitiesOf([node('f')], [rel('ef', 'T', 'e', 'f')])).model;
		const { model: collapsed, removed } = collapseNode(model, 'c');
		assert.deepEqual(removed.sort(), ['e', 'f'], 'a stays via r, b via d; f was added by e');
		assert.deepEqual([collapsed.relationships.has('ar'), isExpanded(collapsed, 'c'), collapsed.dismissed.size], [true, false, 0], 'a collapse is not a dismissal');
		assert.equal(isExpanded(collapseNode(model, 'd').model, 'd'), false, 'collapsing d (whose expansion added nothing: b was drawn) clears its record');
	});

	it('neighbour queries are deterministic and exclude the node itself', () => {
		const model = modelFromResult(entitiesOf([node('a'), node('b'), node('c')], [rel('1', 'T', 'a', 'b'), rel('2', 'T', 'c', 'a'), rel('3', 'T', 'a', 'a'), rel('4', 'T', 'b', 'a')]));
		assert.deepEqual([neighborIds(model, 'a'), relationshipsOf(model, 'a').length], [['b', 'c'], 4], 'a parallel neighbour is listed once');
	});
});
