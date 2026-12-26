// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Map layout: where the points of a map go in the picture, and which of them
 * share a mark. The server has done the projection; this only scales it.
 */

import type { MapPoint } from '../connect';

/** A place in the picture, in its own units. */
export interface Place { x: number; y: number }

/** A picture's size and the place of each point in it. */
export interface Layout { width: number; height: number; places: Place[] }

/** The chunks of one path, or of all the paths that share the last mark. */
export interface Group {
	name: string;
	color: string;
	/** The outline of its mark, as path commands from the middle of the mark. */
	shape: string;
	/** Its points, by their place in the list. */
	members: number[];
}

const WIDTH = 1000;
const LEAST_HEIGHT = 300;
/** Room for a whole mark at the edges. */
const MARGIN = 20;

/** Each path's mark differs in shape as well as in colour. The outlines all turn the same way, so marks that overlap stay filled. */
const SHAPES = [
	'm-5 0a5 5 0 0 1 10 0a5 5 0 0 1 -10 0z', // a disc
	'm-4.5 -4.5h9v9h-9z', // a square
	'm0 -6l6 10.5h-12z', // a triangle
	'm0 -6.5l6.5 6.5l-6.5 6.5l-6.5 -6.5z', // a diamond
	'm-2 -6h4v4h4v4h-4v4h-4v-4h-4v-4h4z', // a plus
	'm0 6l-6 -10.5h12z', // a triangle on its tip
	'm-7 -2h14v4h-14z', // a flat bar
	'm-2 -7h4v14h-4z', // a tall bar
];

/** What the other paths share: a dot. */
export const DOT = 'm-2.5 0a2.5 2.5 0 0 1 5 0a2.5 2.5 0 0 1 -5 0z';

/**
 * Scales points to a picture. Both axes keep one scale, because a distance
 * along either means the same.
 *
 * @param points - At least one point.
 * @returns The layout, with the first axis across and the second one up.
 */
export function layoutOf(points: MapPoint[]): Layout {
	let [left, right, bottom, top] = [Infinity, -Infinity, Infinity, -Infinity];
	for (const { x, y } of points) {
		left = Math.min(left, x);
		right = Math.max(right, x);
		bottom = Math.min(bottom, y);
		top = Math.max(top, y);
	}
	const unit = (WIDTH - 2 * MARGIN) / (Math.max(right - left, top - bottom) || 1);
	const height = Math.max(LEAST_HEIGHT, (top - bottom) * unit + 2 * MARGIN);
	return {
		width: WIDTH,
		height,
		places: points.map(({ x, y }) => ({
			x: WIDTH / 2 + (x - (left + right) / 2) * unit,
			y: height / 2 - (y - (bottom + top) / 2) * unit,
		})),
	};
}

/**
 * Groups points by the exact path of their document. The paths with the most
 * points get a mark of their own and the others share one.
 *
 * @param points - The points.
 * @returns The groups, the largest path first and the shared one last.
 */
export function groupsOf(points: MapPoint[]): Group[] {
	const byPath = new Map<string, number[]>();
	points.forEach(({ parent }, i) => {
		const path = parent ?? '';
		const members = byPath.get(path);
		if (members) members.push(i);
		else byPath.set(path, [i]);
	});
	const paths = [...byPath]
		.map(([path, members]) => ({ name: path || 'No path', members }))
		.sort((a, b) => b.members.length - a.members.length || a.name.localeCompare(b.name, undefined, { numeric: true }));
	const groups = paths.slice(0, SHAPES.length).map((group, i) => ({ ...group, color: `var(--rr-chart-${i + 1})`, shape: SHAPES[i]! }));
	const others = paths.slice(SHAPES.length);
	if (others.length === 0) return groups;
	return [...groups, {
		name: `${others.length.toLocaleString()} other ${others.length === 1 ? 'path' : 'paths'}`,
		color: 'var(--rr-text-secondary)',
		shape: DOT,
		members: others.flatMap(({ members }) => members),
	}];
}

/**
 * Finds the point closest to a place.
 *
 * @param places - The places of the points.
 * @param x - The place across.
 * @param y - The place down.
 * @param reach - How far off a point may be.
 * @returns Its place in the list, or undefined when none is within reach.
 */
export function nearestTo(places: Place[], x: number, y: number, reach: number): number | undefined {
	let found: number | undefined;
	let least = reach;
	places.forEach((place, i) => {
		const away = Math.hypot(place.x - x, place.y - y);
		if (away >= least) return;
		least = away;
		found = i;
	});
	return found;
}
