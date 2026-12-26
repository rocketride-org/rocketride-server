// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * CollectionMap: the points of a map as marks, a legend of their paths, and a
 * line that names the chunk under the pointer. All marks of a path are one SVG
 * path, so 5,000 of them are nine elements and follow the theme by themselves.
 * The picture is for the pointer; the page lists the same chunks in a table.
 */

import React, { memo, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import type { MapPoint } from '../connect';
import { DOT, groupsOf, layoutOf, nearestTo } from './mapLayout';
import type { Group, Place } from './mapLayout';

const styles = {
	// As wide as the page, but never so tall that it does not fit on the screen; the page's column would shrink it to nothing.
	picture: (ratio: number): CSSProperties => ({ display: 'block', flex: 'none', boxSizing: 'border-box', width: `min(100%, ${(ratio * 60).toFixed(1)}vh)`, aspectRatio: ratio, border: '1px solid var(--rr-border)', borderRadius: 6, background: 'var(--rr-bg-paper)' }),
	line: { minHeight: 36, overflowWrap: 'anywhere', color: 'var(--rr-text-primary)' } as CSSProperties,
	legend: { display: 'flex', flexWrap: 'wrap', gap: '4px 16px', listStyle: 'none', margin: 0, padding: 0 } as CSSProperties,
	entry: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0, overflowWrap: 'anywhere' } as CSSProperties,
	sign: { flex: 'none' } as CSSProperties,
};

/** How far from a mark the pointer still counts as on it, in screen pixels. */
const REACH = 12;

/** The marks. They are drawn once per map, not on every move of the pointer. */
const Marks = memo<{ groups: Group[]; places: Place[] }>(({ groups, places }) => (
	<>
		{/* The dots go under the marks that have a name, and those of a large path under those of a small one. */}
		{[...groups].sort((a, b) => Number(b.shape === DOT) - Number(a.shape === DOT)).map(({ color, shape, members }) => (
			<path key={shape} fill={color} fillOpacity={0.75} d={members.map((i) => `M${places[i]!.x.toFixed(1)} ${places[i]!.y.toFixed(1)}${shape}`).join('')} />
		))}
	</>
));
Marks.displayName = 'Marks';

/** What the line says of a point, and of how many more lie exactly under it. */
function sentenceOf(points: MapPoint[], at: number): string {
	const { parent, object_id: id, chunk_id: chunk, x, y } = points[at]!;
	const more = points.filter((point) => point.x === x && point.y === y).length - 1;
	return `${parent || 'No path'}, object ID ${id}, chunk ${chunk}${more > 0 ? `, and ${more.toLocaleString()} more at the same spot` : ''}`;
}

/**
 * The picture of a map.
 *
 * @param props.points - Its points, at least one.
 * @param props.onOpen - A click on a mark.
 */
const CollectionMap: React.FC<{ points: MapPoint[]; onOpen: (point: MapPoint) => void }> = ({ points, onOpen }) => {
	const { width, height, places } = useMemo(() => layoutOf(points), [points]);
	const groups = useMemo(() => groupsOf(points), [points]);
	// Kept with its map, so that a new map does not start with a point of the one before.
	const [pointed, setPointed] = useState<{ points: MapPoint[]; at: number | undefined }>();
	const at = pointed?.points === points ? pointed.at : undefined;

	/** The point under the pointer. */
	const under = (event: React.MouseEvent<SVGSVGElement>): number | undefined => {
		const box = event.currentTarget.getBoundingClientRect();
		const unit = width / box.width;
		return nearestTo(places, (event.clientX - box.left) * unit, (event.clientY - box.top) * unit, REACH * unit);
	};
	const open = (event: React.MouseEvent<SVGSVGElement>): void => {
		const clicked = under(event);
		if (clicked !== undefined) onOpen(points[clicked]!);
	};

	return (
		<>
			<svg
				role="img"
				aria-label={`Map of ${points.length.toLocaleString()} sampled chunks. The table after it lists the same chunks.`}
				viewBox={`0 0 ${width} ${height}`}
				style={{ ...styles.picture(width / height), cursor: at === undefined ? 'default' : 'pointer' }}
				onPointerMove={(event) => setPointed({ points, at: under(event) })}
				onPointerLeave={() => setPointed(undefined)}
				onClick={open}
			>
				<Marks groups={groups} places={places} />
				{at !== undefined && <circle cx={places[at]!.x} cy={places[at]!.y} r={10} fill="none" stroke="var(--rr-text-primary)" strokeWidth={2} />}
			</svg>
			<div style={styles.line}>{at === undefined ? 'Point at a mark to see its chunk; click it to open the document.' : sentenceOf(points, at)}</div>
			<ul aria-label="Paths on the map" style={styles.legend}>
				{groups.map(({ name, color, shape, members }) => (
					<li key={shape} style={styles.entry}>
						<svg aria-hidden="true" width={14} height={14} viewBox="-8 -8 16 16" style={styles.sign}><path fill={color} d={`M0 0${shape}`} /></svg>
						<span>{name} ({members.length.toLocaleString()})</span>
					</li>
				))}
			</ul>
		</>
	);
};

export default CollectionMap;
