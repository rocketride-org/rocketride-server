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
// LAYOUT — POSITIONS FOR THE GRAPH MODEL
// =============================================================================
//
// Turns the canvas model into a force layout request and back into a position
// per drawn node. Pure: the caller keeps the previous positions and passes them
// in again, so the same model, previous positions and seed give the same answer.
//
//   - A node that already has a position is pinned, so expanding or merging
//     never shuffles what the user is looking at.
//   - New nodes start on a ring around the expanded node, and any others on a
//     wider ring around the centroid of what is placed; the simulation then
//     places them, moving any left on top of another node to a free spot.
//     A first layout starts from nothing and runs longer.
//   - Every node costs per tick, pinned ones too, so past 200 nodes the tick
//     count shrinks to keep the run within TICK_BUDGET node-ticks.
//   - Positions of nodes no longer in the model are dropped.
//   - Over the canvas node budget (the model never gets there) nodes go on the
//     grid instead of into the simulation.
// =============================================================================

import { MAX_NODES } from '../graph/budgets';
import type { IGraphModel } from '../graph/model';
import type { GraphId } from '../graph/types';
import { byCodePoint, isUsablePoint, runLayout } from './forceLayout';
import type { ILayoutNode } from './forceLayout';
import { gridLayout, ringAround } from './gridFallback';
import type { Point } from './gridFallback';

/** Ticks for a first layout, and for one that only places new nodes. */
const FRESH_TICKS = 300;
const MERGE_TICKS = 150;

/** Most node-ticks one layout runs (every node, pinned ones too, costs per tick). */
export const TICK_BUDGET = 60_000;

/**
 * Ticks to run for a layout of `nodeCount` nodes: the full count for small
 * graphs, fewer for large ones so the synchronous run stays short.
 *
 * @param nodeCount - Nodes in the simulation, pinned ones included.
 * @param merging - Whether some nodes are already placed.
 * @returns A tick count of at least 1.
 */
export function layoutTicks(nodeCount: number, merging: boolean): number {
	const full = merging ? MERGE_TICKS : FRESH_TICKS;
	return Math.max(1, Math.min(full, Math.floor(TICK_BUDGET / Math.max(1, nodeCount))));
}

/** What the layout follows besides the model. */
export interface IModelLayoutOptions {
	/** Seed for the simulation (the same seed gives the same layout). */
	seed: number;
	/** Positions from the last layout; these nodes stay where they are (one past ±1e6 is placed again). */
	previous?: ReadonlyMap<GraphId, Point>;
	/** The node just expanded, so its new neighbours start around it. */
	expanded?: GraphId | null;
	/** Node radius (default: the force layout's). */
	radius?: number;
}

/**
 * Lay out the model's nodes.
 *
 * @param model - The canvas model.
 * @param options - Seed, previous positions, the expanded node and node radius.
 * @returns A position for every drawn node, in id order.
 */
export function layoutModel(model: IGraphModel, options: IModelLayoutOptions): Map<GraphId, Point> {
	const ids = [...model.nodes.keys()].sort(byCodePoint);
	const placed = new Map<GraphId, Point>();
	for (const id of ids) {
		const at = options.previous?.get(id);
		if (at && isUsablePoint(at.x, at.y)) placed.set(id, { x: at.x, y: at.y });
	}
	if (ids.length > MAX_NODES) return gridLayout(ids, placed);
	const fresh = ids.filter((id) => !placed.has(id));
	if (fresh.length === 0) return placed;

	const starts = placed.size > 0 ? startPositions(model, placed, fresh, options.expanded) : new Map<GraphId, Point>();
	const nodes: ILayoutNode[] = ids.map((id) => {
		const at = placed.get(id);
		if (at) return { id, x: at.x, y: at.y, pinned: true };
		const start = starts.get(id);
		return start ? { id, x: start.x, y: start.y } : { id };
	});
	const links = [...model.relationships.values()].map((r) => ({ source: r.start, target: r.end }));
	return runLayout({ nodes, links, seed: options.seed, ticks: layoutTicks(ids.length, placed.size > 0), radius: options.radius });
}

/**
 * Start positions for nodes joining a drawing: the expanded node's new
 * neighbours on a ring around it, any others on a wider ring around the
 * centroid of what is placed.
 *
 * @param model - The canvas model (for the expansion's node set).
 * @param placed - Positions of nodes already drawn (at least one).
 * @param fresh - The nodes to start, in id order.
 * @param expanded - The node just expanded, if any.
 * @returns A start position per fresh id.
 */
export function startPositions(model: IGraphModel, placed: ReadonlyMap<GraphId, Point>, fresh: readonly GraphId[], expanded?: GraphId | null): Map<GraphId, Point> {
	const starts = new Map<GraphId, Point>();
	const center = expanded ? placed.get(expanded) : undefined;
	const added = expanded ? model.expansions.get(expanded) : undefined;
	if (center && added)
		for (const [id, p] of ringAround(
			center,
			fresh.filter((id) => added.has(id))
		))
			starts.set(id, p);
	let sx = 0;
	let sy = 0;
	for (const p of placed.values()) {
		sx += p.x;
		sy += p.y;
	}
	const centroid = { x: sx / placed.size, y: sy / placed.size };
	for (const [id, p] of ringAround(
		centroid,
		fresh.filter((id) => !starts.has(id)),
		220
	))
		starts.set(id, p);
	return starts;
}
