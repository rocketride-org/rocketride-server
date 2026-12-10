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
// CANVAS — EDGE LAYER (every relationship in ONE svg, behind the nodes)
// =============================================================================
//
// React Flow gives each edge its own svg, wrapper and store subscription; at
// hundreds of relationships that dominates a drag and a first paint. This
// layer draws them all into one svg inside React Flow's viewport, so it pans
// and zooms with the nodes for free. Each relationship is memoised on the
// numbers it draws from, so it re-renders only when one of its ends moves.
// Relationships are not focusable: the keyboard path is node to neighbour, the
// inspector lists a node's relationships, and the Table lists them all. Each
// is still named "TYPE from A to B" for assistive technology.
// =============================================================================

import React, { memo } from 'react';
import { ViewportPortal } from '@xyflow/react';
import { edgeShape } from '../graph/geometry';
import type { IEdgeSlot } from '../graph/geometry';
import type { GraphId } from '../graph/types';
import type { Point } from '../layout/gridFallback';
import { ACCENT_TOKEN, EDGE_TOKEN } from './canvasStyle';

/** One relationship as the layer draws it. */
export interface IEdgeDraw {
	id: string;
	source: GraphId;
	target: GraphId;
	/** Accessible name: `TYPE from A to B`. */
	ariaLabel: string;
	slot: IEdgeSlot;
	type: string;
	/** An end is open in the inspector. */
	highlighted: boolean;
}

/** A drawn node's centre and radius. */
export interface INodeCircle extends Point {
	r: number;
}

interface IEdgeProps {
	ax: number;
	ay: number;
	ar: number;
	bx: number;
	by: number;
	br: number;
	slot: IEdgeSlot;
	type: string;
	ariaLabel: string;
	highlighted: boolean;
}

/**
 * One relationship.
 *
 * @param props - Its two end circles and what it shows.
 * @returns The `<g>`.
 */
function EdgeShapeImpl({ ax, ay, ar, bx, by, br, slot, type, ariaLabel, highlighted }: IEdgeProps): React.ReactElement {
	const shape = edgeShape({ x: ax, y: ay }, { x: bx, y: by }, slot, ar, br);
	const stroke = highlighted ? `var(${ACCENT_TOKEN})` : `var(${EDGE_TOKEN})`;
	return (
		<g role="img" aria-label={ariaLabel}>
			<title>{type}</title>
			<path d={shape.path} fill="none" stroke={stroke} strokeWidth={highlighted ? 2 : 1.4} />
			<polygon points={shape.arrow} fill={stroke} />
			<text className="graph-ui-edge-label" x={shape.label.x} y={shape.label.y} transform={`rotate(${shape.labelAngle} ${shape.label.x} ${shape.label.y})`} textAnchor="middle" dominantBaseline="central">
				{type}
			</text>
		</g>
	);
}

const sameSlot = (a: IEdgeSlot, b: IEdgeSlot): boolean => a.index === b.index && a.count === b.count && a.reversed === b.reversed && a.loop === b.loop;

const EdgeShape = memo(
	EdgeShapeImpl,
	(a, b) => a.ax === b.ax && a.ay === b.ay && a.ar === b.ar && a.bx === b.bx && a.by === b.by && a.br === b.br && a.type === b.type && a.ariaLabel === b.ariaLabel && a.highlighted === b.highlighted && sameSlot(a.slot, b.slot)
);

/** Props of {@link EdgeLayer}. */
export interface IEdgeLayerProps {
	edges: readonly IEdgeDraw[];
	/** Every drawn node's circle as it is on screen now (a drag included). */
	circles: ReadonlyMap<GraphId, INodeCircle>;
}

/**
 * Every relationship, in one svg behind the nodes.
 *
 * @param props - See {@link IEdgeLayerProps}.
 * @returns The layer, rendered into React Flow's viewport.
 */
export function EdgeLayer({ edges, circles }: IEdgeLayerProps): React.ReactElement {
	return (
		<ViewportPortal>
			<svg className="graph-ui-edge-layer" style={{ position: 'absolute', left: 0, top: 0, width: 1, height: 1, overflow: 'visible' }}>
				{edges.map((edge) => {
					const a = circles.get(edge.source);
					const b = circles.get(edge.target);
					if (!a || !b) return null;
					return <EdgeShape key={edge.id} ax={a.x} ay={a.y} ar={a.r} bx={b.x} by={b.y} br={b.r} slot={edge.slot} type={edge.type} ariaLabel={edge.ariaLabel} highlighted={edge.highlighted} />;
				})}
			</svg>
		</ViewportPortal>
	);
}
