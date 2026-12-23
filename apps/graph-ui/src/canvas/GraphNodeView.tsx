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
// CANVAS — NODE (a coloured circle with its caption underneath)
// =============================================================================
//
// Memoised and module-level, so a node re-renders only when its own data
// changes. The label's initial sits in a small inner disc drawn in the paper
// and text tokens, so it reads on any fill without computing a contrast colour.
// The node has no handles: React Flow draws no edges here (see EdgeLayer.tsx).
// =============================================================================

import React, { memo } from 'react';
import type { CSSProperties } from 'react';
import type { Node, NodeProps } from '@xyflow/react';

/** What a node renders. */
export interface IGraphNodeData extends Record<string, unknown> {
	caption: string;
	/** A CSS colour. */
	fill: string;
	/** First character of the first label: a cue that does not rely on colour. */
	initial: string;
	diameter: number;
	/** The node is open in the inspector. */
	selected: boolean;
}

/** The React Flow node type of a graph node. */
export type GraphFlowNode = Node<IGraphNodeData, 'graphNode'>;

const styles = {
	root: (d: number): CSSProperties => ({ position: 'relative', width: d, height: d }),
	circle: (d: number, fill: string): CSSProperties => ({ width: d, height: d, borderRadius: '50%', background: fill, display: 'flex', alignItems: 'center', justifyContent: 'center', boxSizing: 'border-box', userSelect: 'none' }),
	initial: (d: number): CSSProperties => ({
		width: Math.round(d * 0.5),
		height: Math.round(d * 0.5),
		borderRadius: '50%',
		background: 'var(--rr-bg-paper)',
		color: 'var(--rr-text-primary)',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		fontSize: Math.round(d * 0.25),
		fontWeight: 700,
	}),
};

/**
 * One node of the graph canvas.
 *
 * @param props - React Flow node props carrying {@link IGraphNodeData}.
 * @returns The node.
 */
function GraphNodeViewImpl({ data }: NodeProps<GraphFlowNode>): React.ReactElement {
	const d = data.diameter;
	return (
		<div className="graph-ui-node" data-selected={data.selected ? 'true' : 'false'} style={styles.root(d)}>
			<div className="graph-ui-circle" style={styles.circle(d, data.fill)} aria-hidden="true">
				<span style={styles.initial(d)}>{data.initial}</span>
			</div>
			<div className="graph-ui-caption" aria-hidden="true">
				{data.caption}
			</div>
		</div>
	);
}

/** The memoised node component handed to React Flow's `nodeTypes`. */
export const GraphNodeView = memo(GraphNodeViewImpl);
