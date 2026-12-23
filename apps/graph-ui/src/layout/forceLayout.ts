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
// LAYOUT — SEEDED FORCE SIMULATION (pure, synchronous, deterministic)
// =============================================================================
//
// A static force layout on d3-force 3:
//
//   - The same request and seed give the same positions. Nodes are deduplicated
//     (the first copy of an id wins) and sorted by id, links sorted by their
//     ends, so the order the caller listed them in does not matter: unplaced
//     nodes start on a spiral by index and forces apply in index order.
//   - One seeded random source (mulberry32) jitters that spiral (d3's own
//     spiral ignores the seed) and feeds all of d3's jiggle.
//   - d3 mutates the objects it is handed and rewrites link ends to objects, so
//     it gets fresh copies and the request is never touched.
//   - The simulation is stopped as it is made, so d3's own timer never ticks it;
//     it is ticked a fixed number of times, and cools fully over those ticks.
//     Then a few collision-only ticks push apart circles still overlapping
//     (a large graph gets few main ticks). There is no clock and no deadline.
//   - Collision cannot move a pinned node, so when some nodes are pinned a new
//     node still on top of another steps out along a spiral to a free spot.
//   - Pinned nodes are held with fx/fy and keep their exact coordinates. A start
//     position that is not finite, or lies past MAX_COORDINATE, is ignored:
//     d3's quadtree cannot cover a span that wide.
//   - Links to ids not in the node list are dropped (d3 would throw); parallel
//     and self links are kept, they are harmless.
// =============================================================================

import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY } from 'd3-force';
import type { ForceCollide, SimulationLinkDatum, SimulationNodeDatum } from 'd3-force';
import { NODE_RADIUS } from './gridFallback';
import type { Point } from './gridFallback';

// =============================================================================
// TYPES
// =============================================================================

/** One node to place. */
export interface ILayoutNode {
	id: string;
	/** Start position (both or neither; ignored unless {@link isUsablePoint}). */
	x?: number;
	y?: number;
	/** Keep exactly `x`,`y` (a node already placed). */
	pinned?: boolean;
}

/** One relationship, as the pair of node ids it joins. */
export interface ILayoutLink {
	source: string;
	target: string;
}

/** A static layout to compute. */
export interface ILayoutRequest {
	nodes: readonly ILayoutNode[];
	links: readonly ILayoutLink[];
	/** Seed for the random source. */
	seed: number;
	/** Simulation ticks to run (d3's own static default is 300). */
	ticks: number;
	/** Node radius, so overlapping circles are pushed apart (default 28). */
	radius?: number;
}

/** The simulation's own copy of a node. */
interface ISimNode extends SimulationNodeDatum {
	id: string;
}

/** The simulation's own copy of a link. */
type ISimLink = SimulationLinkDatum<ISimNode>;

/** Radius used when the request gives none. */
const DEFAULT_RADIUS = NODE_RADIUS;

/** d3's starting spiral: ring spacing and the golden angle. */
const SPIRAL_RADIUS = 10;
const SPIRAL_ANGLE = Math.PI * (3 - Math.sqrt(5));

/** The collision-only pass after the main ticks: ticks, and collision passes per tick. */
const SEPARATE_TICKS = 10;
const SEPARATE_ITERATIONS = 4;

// =============================================================================
// RANDOM SOURCE
// =============================================================================

/** Largest coordinate taken from a caller; further out a position counts as unplaced. */
export const MAX_COORDINATE = 1e6;

/**
 * Whether a caller's position can be used as given.
 *
 * @param x - The x coordinate, if any.
 * @param y - The y coordinate, if any.
 * @returns True when both are finite and within {@link MAX_COORDINATE}.
 */
export function isUsablePoint(x: number | undefined, y: number | undefined): boolean {
	return Number.isFinite(x) && Number.isFinite(y) && Math.abs(x as number) <= MAX_COORDINATE && Math.abs(y as number) <= MAX_COORDINATE;
}

/**
 * Fold a seed into 32 bits, keeping the bits past 32 and after the point, so
 * seeds that differ only there stay different. A non-finite seed counts as 0.
 *
 * @param seed - The caller's seed.
 * @returns The initial 32-bit state.
 */
function seedState(seed: number): number {
	const n = Number.isFinite(seed) ? seed : 0;
	const whole = Math.trunc(n);
	const high = Math.trunc(whole / 4294967296) | 0;
	const fraction = Math.trunc((n - whole) * 4294967296) | 0;
	return ((whole | 0) ^ Math.imul(high, 0x9e3779b1) ^ Math.imul(fraction, 0x85ebca6b)) | 0;
}

/**
 * A small seeded PRNG (mulberry32) for d3's random source.
 *
 * @param seed - Any number; see {@link seedState}.
 * @returns A function returning numbers in [0, 1).
 */
export function seededRandom(seed: number): () => number {
	let state = seedState(seed);
	return () => {
		state = (state + 0x6d2b79f5) | 0;
		let t = Math.imul(state ^ (state >>> 15), 1 | state);
		t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
		return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
	};
}

/** Code-point order, the same in every locale. */
export const byCodePoint = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);

// =============================================================================
// LAYOUT
// =============================================================================

/**
 * Move each unpinned node whose circle is over another out along a spiral from
 * where it is, to the first spot clear of every other node. Pinned nodes stay.
 * The spiral ends just past the farthest node, where every spot is clear.
 *
 * @param nodes - The simulation's nodes, in id order (moved in place).
 * @param radius - The node radius.
 */
function moveToFreeSpots(nodes: ISimNode[], radius: number): void {
	// Squared distances: this runs for every spiral step against every node.
	const clear = (node: ISimNode, x: number, y: number, gap: number): boolean => nodes.every((other) => other === node || (x - (other.x as number)) ** 2 + (y - (other.y as number)) ** 2 >= gap * gap);
	for (const node of nodes) {
		const [x, y] = [node.x as number, node.y as number];
		if (node.fx != null || clear(node, x, y, 2 * radius)) continue;
		const reach = Math.max(...nodes.map((other) => Math.hypot(x - (other.x as number), y - (other.y as number)))) + 2 * (radius + 6);
		for (let step = 1, r = radius; r <= reach + radius; r = radius * Math.sqrt(++step)) {
			const [sx, sy] = [x + r * Math.cos(step * SPIRAL_ANGLE), y + r * Math.sin(step * SPIRAL_ANGLE)];
			// The same spacing the collide force keeps.
			if (!clear(node, sx, sy, 2 * (radius + 6))) continue;
			node.x = sx;
			node.y = sy;
			break;
		}
	}
}

/**
 * Run a static force layout.
 *
 * @param request - What to place (never mutated).
 * @returns A finite position for every distinct node id, in id order.
 */
export function runLayout(request: ILayoutRequest): Map<string, Point> {
	const byId = new Map<string, ISimNode>();
	for (const input of request.nodes) {
		if (byId.has(input.id)) continue;
		const node: ISimNode = { id: input.id };
		if (isUsablePoint(input.x, input.y)) {
			node.x = input.x;
			node.y = input.y;
			if (input.pinned) {
				node.fx = input.x;
				node.fy = input.y;
			}
		}
		byId.set(input.id, node);
	}
	const nodes = [...byId.values()].sort((a, b) => byCodePoint(a.id, b.id));
	const random = seededRandom(request.seed);
	nodes.forEach((node, index) => {
		if (node.x !== undefined) return;
		const r = SPIRAL_RADIUS * Math.sqrt(0.5 + index);
		const angle = index * SPIRAL_ANGLE;
		node.x = r * Math.cos(angle) + (random() - 0.5) * SPIRAL_RADIUS;
		node.y = r * Math.sin(angle) + (random() - 0.5) * SPIRAL_RADIUS;
	});
	const links: ISimLink[] = request.links
		.filter((link) => byId.has(link.source) && byId.has(link.target))
		.sort((a, b) => byCodePoint(a.source, b.source) || byCodePoint(a.target, b.target))
		.map((link) => ({ source: byId.get(link.source) as ISimNode, target: byId.get(link.target) as ISimNode }));

	const radius = request.radius !== undefined && Number.isFinite(request.radius) && request.radius > 0 ? request.radius : DEFAULT_RADIUS;
	const ticks = Number.isFinite(request.ticks) ? Math.max(0, Math.floor(request.ticks)) : 0;
	const simulation = forceSimulation<ISimNode>(nodes).stop().randomSource(random);
	// Reach alphaMin on the last tick (300 ticks is d3's own default decay).
	if (ticks > 0) simulation.alphaDecay(1 - Math.pow(simulation.alphaMin(), 1 / ticks));
	simulation
		.force('charge', forceManyBody<ISimNode>().strength(-260).distanceMax(500))
		.force('link', forceLink<ISimNode, ISimLink>(links).distance(110).strength(0.6))
		.force('x', forceX<ISimNode>(0).strength(0.03))
		.force('y', forceY<ISimNode>(0).strength(0.03))
		.force('collide', forceCollide<ISimNode>(radius + 6));
	if (ticks > 0) {
		simulation.tick(ticks);
		// Collision only, so the few ticks a large graph gets do not leave circles on top of each other.
		simulation.force('charge', null).force('link', null).force('x', null).force('y', null);
		(simulation.force('collide') as ForceCollide<ISimNode>).iterations(SEPARATE_ITERATIONS);
		simulation.tick(SEPARATE_TICKS);
		if (nodes.some((node) => node.fx != null)) moveToFreeSpots(nodes, radius);
	}

	const out = new Map<string, Point>();
	nodes.forEach((node, index) => {
		if (Number.isFinite(node.x) && Number.isFinite(node.y)) {
			out.set(node.id, { x: node.x as number, y: node.y as number });
			return;
		}
		// A position that went non-finite (it should not) takes a spiral slot instead of poisoning the canvas.
		const angle = index * SPIRAL_ANGLE;
		const r = 40 * Math.sqrt(index + 1);
		out.set(node.id, { x: Math.cos(angle) * r, y: Math.sin(angle) * r });
	});
	return out;
}
