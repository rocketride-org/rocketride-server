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
// FORCE LAYOUT — seeded, deterministic, pinned merges
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_NODES } from '../src/graph/budgets';
import { expandNode, modelFromResult } from '../src/graph/model';
import { runLayout } from '../src/layout/forceLayout';
import type { ILayoutNode, ILayoutRequest } from '../src/layout/forceLayout';
import { layoutModel, layoutTicks, startPositions, TICK_BUDGET } from '../src/layout/graphLayout';
import { GRID_SPACING } from '../src/layout/gridFallback';
import type { Point } from '../src/layout/gridFallback';
import { deepFreeze, entitiesOf, generateGraph, node, rel } from './support/generate';

/** A ring of `count` nodes n0 -> n1 -> ... -> n0. */
function ring(count: number) {
	const nodes = Array.from({ length: count }, (_, i) => node(`n${i}`));
	return entitiesOf(
		nodes,
		nodes.map((n, i) => rel(`r${i}`, 'T', n.id, `n${(i + 1) % count}`))
	);
}

/** Every position is a finite number. */
function assertFinite(positions: ReadonlyMap<string, Point>): void {
	for (const [id, p] of positions) assert.ok(Number.isFinite(p.x) && Number.isFinite(p.y), `${id} is at ${p.x},${p.y}`);
}

describe('force layout', () => {
	it('gives the same positions for the same seed and model, and different ones for another seed', () => {
		const model = modelFromResult(ring(40));
		const a = layoutModel(model, { seed: 7 });
		assert.deepEqual(layoutModel(modelFromResult(ring(40)), { seed: 7 }), a);
		assert.equal(a.size, 40);
		assertFinite(a);
		assert.notDeepEqual(layoutModel(model, { seed: 8 }), a);
		// Seeds that differ only past 32 bits or after the point are different seeds.
		for (const seed of [7 + 2 ** 32, 7.5]) assert.notDeepEqual(layoutModel(model, { seed }), a);
	});

	it('does not depend on the order the model inserted nodes and relationships', () => {
		const forward = ring(30);
		const reversed = entitiesOf([...forward.nodes.values()].reverse(), [...forward.relationships.values()].reverse());
		const a = layoutModel(modelFromResult(forward), { seed: 3 });
		const b = layoutModel(modelFromResult(reversed), { seed: 3 });
		assert.deepEqual([...b.entries()], [...a.entries()]);
	});

	it("places earlier positions past d3's quadtree range again instead of stalling it", () => {
		const previous = new Map([
			['a', { x: -8e307, y: 0 }],
			['b', { x: 8e307, y: 1e300 }],
		]);
		assertFinite(layoutModel(modelFromResult(entitiesOf([node('a'), node('b'), node('c')], [])), { seed: 1, previous }));
	});

	it('never mutates its request, drops links to unknown ids and keeps the first copy of a duplicate id', () => {
		const request: ILayoutRequest = deepFreeze({
			nodes: [{ id: 'b' }, { id: 'a', x: 10, y: 20, pinned: true }, { id: 'a', x: 99, y: 99, pinned: true }, { id: 'c', x: NaN, y: 0, pinned: true }],
			links: [
				{ source: 'a', target: 'ghost' },
				{ source: 'ghost', target: 'b' },
				{ source: 'a', target: 'b' },
				{ source: 'b', target: 'c' },
			],
			seed: 1,
			ticks: 50,
		});
		const out = runLayout(request);
		assert.deepEqual([...out.keys()], ['a', 'b', 'c']);
		assert.deepEqual(out.get('a'), { x: 10, y: 20 });
		assertFinite(out);
		assert.ok(!('x' in request.nodes[0]), 'the request gained no coordinates');
	});

	it('keeps placed nodes exactly where they were and starts an expansion around the expanded node', () => {
		const first = modelFromResult(ring(20));
		const before = layoutModel(first, { seed: 5 });
		const leaves = Array.from({ length: 6 }, (_, i) => node(`leaf${i}`));
		const leafIds = leaves.map((leaf) => leaf.id);
		const spokes = leafIds.map((id, i) => rel(`x${i}`, 'T', 'n4', id));
		const { model } = expandNode(first, 'n4', entitiesOf([node('n4'), ...leaves], spokes));
		const after = layoutModel(model, { seed: 5, previous: before, expanded: 'n4' });
		assert.equal(after.size, 26);
		for (const [id, p] of before) assert.deepEqual(after.get(id), p, `${id} did not move`);
		assert.deepEqual(layoutModel(model, { seed: 5, previous: before, expanded: 'n4' }), after);
		const center = after.get('n4') as Point;
		const starts = startPositions(model, before, leafIds, 'n4');
		for (const id of leafIds) {
			const [p, s] = [after.get(id) as Point, starts.get(id) as Point];
			assert.ok(Math.hypot(p.x - center.x, p.y - center.y) < 200, `${id} landed near n4`);
			assert.ok(Math.abs(Math.hypot(s.x - center.x, s.y - center.y) - 110) < 1e-9, `${id} starts on the ring around n4`);
		}
	});

	it('leaves no new node circle over another when a node of a 100-node graph is expanded', () => {
		let overlapping = 0;
		for (let seed = 1; seed <= 10; seed++) {
			const { nodes, relationships } = generateGraph({ nodes: 100, relationships: 150, seed });
			const first = modelFromResult(entitiesOf(nodes, relationships));
			const before = layoutModel(first, { seed });
			const hub = nodes[seed].id;
			const leaves = Array.from({ length: 6 }, (_, i) => node(`leaf${i}`));
			const spokes = leaves.map((leaf, i) => rel(`x${i}`, 'T', hub, leaf.id));
			const { model } = expandNode(first, hub, entitiesOf([nodes[seed], ...leaves], spokes));
			const after = layoutModel(model, { seed, previous: before, expanded: hub });
			for (const [id, p] of before) assert.deepEqual(after.get(id), p, `${id} did not move`);
			// Two circles of the default radius (28) overlap when their centres are closer than 56.
			const over = leaves.filter(({ id }) => {
				const p = after.get(id) as Point;
				return [...after].some(([other, q]) => other !== id && Math.hypot(p.x - q.x, p.y - q.y) < 56);
			});
			if (over.length > 0) overlapping++;
		}
		assert.equal(overlapping, 0, `${overlapping} of 10 expansions left a new node over another`);
	});

	it('moves a new node out of a patch of placed nodes too wide for any fixed number of spiral steps', () => {
		// Placed nodes 70 apart leave no free spot between them; the patch is 1,400 across each way.
		const placed: ILayoutNode[] = [];
		for (let x = -1400; x <= 1400; x += 70) for (let y = -1400; y <= 1400; y += 70) if (Math.hypot(x, y) <= 1400) placed.push({ id: `p${x},${y}`, x, y, pinned: true });
		const out = runLayout({ nodes: [...placed, { id: 'new', x: 0, y: 0 }], links: [], seed: 1, ticks: 1 });
		const p = out.get('new') as Point;
		assert.ok(placed.every((q) => Math.hypot(p.x - (q.x as number), p.y - (q.y as number)) >= 56));
	});

	it('bounds the work at the canvas budget, and small graphs keep the full tick counts', () => {
		assert.equal(layoutTicks(40, false), 300);
		assert.equal(layoutTicks(40, true), 150);
		for (const merging of [false, true]) assert.ok(layoutTicks(MAX_NODES, merging) * MAX_NODES <= TICK_BUDGET, `merging=${merging}`);
	});

	it('lays out a full-size graph (1,000 nodes, 2,000 relationships) completely, finitely and with no node half over another', () => {
		const { nodes, relationships } = generateGraph({ nodes: 1000, relationships: 2000, seed: 21 });
		const self = rel('self', 'T', nodes[0].id, nodes[0].id);
		const model = modelFromResult(entitiesOf(nodes, [...relationships.slice(0, 1999), self]), 1000);
		const out = layoutModel(model, { seed: 1 });
		assert.equal(out.size, 1000);
		assertFinite(out);
		// No two centres closer than one default radius (28), so no circle covers half of another.
		const points = [...out.values()];
		const close = points.filter((p, i) => points.some((q, j) => j > i && Math.hypot(p.x - q.x, p.y - q.y) < 28));
		assert.equal(close.length, 0);
	});

	it('puts a model over the node budget on the grid', () => {
		const { nodes } = generateGraph({ nodes: MAX_NODES + 1, relationships: 0, seed: 2 });
		const model = { ...modelFromResult(entitiesOf([], [])), nodes: new Map(nodes.map((n) => [n.id, n])) };
		const out = layoutModel(model, { seed: 1 });
		assert.equal(out.size, MAX_NODES + 1);
		for (const p of out.values()) assert.ok(p.x % GRID_SPACING === 0 && p.y % GRID_SPACING === 0);
	});
});
