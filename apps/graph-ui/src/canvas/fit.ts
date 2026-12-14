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
// CANVAS — WHEN TO FIT THE VIEW
// =============================================================================
//
// The view fits once per layout, as soon as React Flow has measured every
// drawn node and the pane has a size. Measures are store state React Flow sets
// from its own ResizeObservers; the pane size is read from the DOM, because
// React Flow stores a 0 by 0 pane (an inactive document, display: none) as
// 500 by 500 while fitView measures the DOM. A ResizeObserver on the pane
// re-renders the canvas when it is shown, so no timer or retry is needed. A
// node counts as measured once React Flow has read its handle bounds; hidden
// nodes are skipped, as useNodesInitialized does. Pure: no React Flow import,
// so it runs under node.
// =============================================================================

/** The part of a React Flow internal node the measure check reads. */
export interface IMeasurable {
	hidden?: boolean;
	internals: { handleBounds?: unknown };
}

/**
 * Whether React Flow has measured every visible node.
 *
 * @param nodes - The store's internal nodes.
 * @returns False while there are none or one is still unmeasured.
 */
export function nodesMeasured(nodes: Iterable<IMeasurable>): boolean {
	let any = false;
	for (const node of nodes) {
		if (node.hidden) continue;
		if (node.internals.handleBounds === undefined) return false;
		any = true;
	}
	return any;
}

/** The part of the pane element {@link paneSized} reads. */
export interface IPaneBox {
	clientWidth: number;
	clientHeight: number;
}

/**
 * Whether the pane is laid out with a size.
 *
 * @param pane - The canvas element, null before it mounts.
 * @returns False while it is unmounted or hidden.
 */
export function paneSized(pane: IPaneBox | null): boolean {
	return pane !== null && pane.clientWidth > 0 && pane.clientHeight > 0;
}

/** What the fit decision reads. */
export interface IFitState {
	/** Every visible node is measured. */
	measured: boolean;
	/** The pane has a width and a height. */
	sized: boolean;
	/** Bumped each time a new layout reaches React Flow (0: none yet). */
	layoutVersion: number;
	/** The layout version last fitted. */
	fittedVersion: number;
}

/**
 * Whether the view should fit now.
 *
 * @param state - See {@link IFitState}.
 * @returns True once per layout version, when its nodes are measured and the pane is sized.
 */
export function fitDue(state: IFitState): boolean {
	return state.measured && state.sized && state.layoutVersion > 0 && state.fittedVersion !== state.layoutVersion;
}

/** The part of a drawn node {@link nextDrawn} reads. */
export interface IDrawnNode {
	id: string;
	position: { x: number; y: number };
	measured?: { width?: number; height?: number };
	data: { diameter: number };
}

/** What React Flow holds, and the layout it came from. */
export interface IDrawn<N extends IDrawnNode> {
	nodes: N[];
	positions: ReadonlyMap<string, unknown> | null;
	/** Bumped when a new layout reaches React Flow. */
	version: number;
}

/**
 * The next node list for React Flow. A node already drawn keeps its measured
 * size; unless a new layout placed it, it also keeps its centre, so a drag
 * survives a focus or style change.
 *
 * @param prev - What React Flow holds now.
 * @param nodes - The nodes built for this render.
 * @param positions - The layout they were built from.
 * @returns The new state; its version moves only with a new layout.
 */
export function nextDrawn<N extends IDrawnNode>(prev: IDrawn<N>, nodes: N[], positions: ReadonlyMap<string, unknown>): IDrawn<N> {
	const fresh = prev.positions !== positions;
	const old = new Map(prev.nodes.map((n) => [n.id, n]));
	const list = nodes.map((n) => {
		const was = old.get(n.id);
		if (!was) return n;
		const d = n.data.diameter;
		const half = was.data.diameter / 2;
		const position = fresh ? n.position : { x: was.position.x + half - d / 2, y: was.position.y + half - d / 2 };
		return { ...n, position, measured: was.measured };
	});
	return { nodes: list, positions, version: fresh ? prev.version + 1 : prev.version };
}
