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
// CANVAS — THE GRAPH (React Flow over the force layout)
// =============================================================================
//
// Loaded lazily (GraphView.tsx), so the query view opens without React Flow.
// It takes plain props and imports nothing from the shell.
//
//   - Positions come from layout/graphLayout.ts, run once per model. After
//     Show more, nodes already drawn keep their place, a dropped one included.
//   - Each new layout fits the view once, after React Flow has measured every
//     node and the pane has a size in the DOM, so a layout that arrives while
//     the document is hidden fits when it is shown (fit.ts). No timer.
//   - One node is tabbable (the focused one). Arrow keys move focus to a
//     connected node, Home/End and the page keys walk every node, Enter or a
//     click opens the inspector, Escape closes it (graph/keynav.ts). React
//     Flow's own keyboard handling is off.
//   - Under reduced motion the view moves without animation.
//   - An export reads the drawn nodes and relationships through `picture`.
// =============================================================================

import React, { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Controls, ReactFlow, ReactFlowProvider, applyNodeChanges, useNodesInitialized, useReactFlow, useStoreApi } from '@xyflow/react';
import type { NodeChange, ReactFlowProps } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { edgeSlots } from '../graph/geometry';
import { KeyboardMove, keyAction } from '../graph/keynav';
import type { IGraphModel } from '../graph/model';
import { captionOf, diameterOf, fillOf, styleOf } from '../graph/nodeStyle';
import type { GraphId, IEntities } from '../graph/types';
import { layoutModel } from '../layout/graphLayout';
import type { Point } from '../layout/gridFallback';
import type { LabelStyle } from '../userData/styles';
import { ensureCanvasStyle, useReducedMotion, useThemeMode } from './canvasStyle';
import { EdgeLayer } from './EdgeLayer';
import type { IEdgeDraw, INodeCircle } from './EdgeLayer';
import { pictureOf } from './exportImage';
import type { PictureSource } from './exportImage';
import { fitDue, nextDrawn, nodesMeasured, paneSized } from './fit';
import type { IDrawn } from './fit';
import { GraphNodeView } from './GraphNodeView';
import type { GraphFlowNode } from './GraphNodeView';

/** Props of the canvas. */
export interface IGraphCanvasProps {
	model: IGraphModel;
	/** The connection's label styles. */
	styles: Readonly<Record<string, LabelStyle>>;
	focusedId: GraphId | null;
	/** The node open in the inspector. */
	selectedId: GraphId | null;
	onFocus(id: GraphId): void;
	onInspect(id: GraphId): void;
	onClear(): void;
	onHelp(): void;
	/** Set to a function that hands out the drawn graph, for an export. */
	picture?: PictureSource;
}

/**
 * React Flow settings at 12.3: `disableKeyboardA11y` turns off its node
 * keyboard handling entirely (arrow moves, Enter/Space/Escape selection);
 * `nodesFocusable` off with one node marked `focusable` keeps exactly one node
 * in the tab order; the key codes are released so no key is React Flow's.
 */
const FLOW_PROPS = {
	disableKeyboardA11y: true,
	nodesFocusable: false,
	edgesFocusable: false,
	nodesConnectable: false,
	elementsSelectable: false,
	panActivationKeyCode: null,
	deleteKeyCode: null,
	selectionKeyCode: null,
	multiSelectionKeyCode: null,
	zoomActivationKeyCode: null,
	nodesDraggable: true,
	zoomOnDoubleClick: false,
	minZoom: 0.1,
	maxZoom: 2.5,
	proOptions: { hideAttribution: true },
} satisfies Partial<ReactFlowProps>;

/** Fit leaves this share of the pane around the graph, and never magnifies past 1. */
const FIT_OPTIONS = { padding: 0.2, maxZoom: 1 };

/** The same seed for every layout, so the same result is drawn the same way. */
const LAYOUT_SEED = 1;

const NODE_TYPES = { graphNode: GraphNodeView };
/** React Flow draws no edges: EdgeLayer does. */
const NO_EDGES: never[] = [];

const VISUALLY_HIDDEN: CSSProperties = { position: 'absolute', width: 1, height: 1, margin: -1, padding: 0, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 };

/**
 * The canvas proper (inside the React Flow provider).
 *
 * @param props - See {@link IGraphCanvasProps}.
 * @returns The view.
 */
function CanvasInner(props: IGraphCanvasProps): React.ReactElement {
	const { model, styles, focusedId, selectedId } = props;
	const flow = useReactFlow<GraphFlowNode>();
	const store = useStoreApi<GraphFlowNode>();
	const helpId = useId();
	const reduced = useReducedMotion();
	const mode = useThemeMode();
	const container = useRef<HTMLDivElement | null>(null);
	const keyboardMove = useRef(new KeyboardMove());
	// The latest props, for handlers that keep one identity.
	const latest = useRef(props);
	useLayoutEffect(() => {
		latest.current = props;
	});
	useEffect(ensureCanvasStyle, []);

	// Where each node of this result was last drawn; Show more pins them there. A new
	// result starts from nothing, so the same result is always drawn the same way.
	const placed = useRef<{ result: IEntities | null; at: Map<GraphId, Point> }>({ result: null, at: new Map() });
	// Collision uses the largest size's radius, so no two circles touch whatever sizes the styles pick, and a style change does not move nodes.
	const positions = useMemo(() => layoutModel(model, { seed: LAYOUT_SEED, previous: placed.current.result === model.result ? placed.current.at : undefined, radius: diameterOf('L') / 2 }), [model]);
	useEffect(() => {
		placed.current = { result: model.result, at: new Map(positions) };
	}, [positions, model.result]);

	const captions = useMemo(() => {
		const out = new Map<GraphId, string>();
		for (const [id, node] of model.nodes) out.set(id, captionOf(node, styleOf(styles, node.labels[0] ?? '').caption));
		return out;
	}, [model, styles]);

	const relationshipCounts = useMemo(() => {
		const out = new Map<GraphId, number>();
		for (const r of model.relationships.values()) {
			out.set(r.start, (out.get(r.start) ?? 0) + 1);
			if (r.end !== r.start) out.set(r.end, (out.get(r.end) ?? 0) + 1);
		}
		return out;
	}, [model]);

	const nodes = useMemo((): GraphFlowNode[] => {
		const first = model.nodes.keys().next();
		const tabbable = focusedId !== null && model.nodes.has(focusedId) ? focusedId : first.done ? null : first.value;
		const list: GraphFlowNode[] = [];
		for (const [id, node] of model.nodes) {
			const at = positions.get(id);
			if (!at) continue;
			const label = node.labels[0] ?? '';
			const style = styleOf(styles, label);
			const d = diameterOf(style.size);
			const caption = captions.get(id) ?? id;
			const shown = relationshipCounts.get(id) ?? 0;
			list.push({
				id,
				type: 'graphNode',
				position: { x: at.x - d / 2, y: at.y - d / 2 },
				width: d,
				height: d,
				focusable: id === tabbable,
				ariaLabel: `${caption}, ${node.labels.length > 0 ? node.labels.join(' ') : 'no label'}, ${shown} ${shown === 1 ? 'relationship' : 'relationships'} shown`,
				data: { caption, fill: fillOf(label, style), initial: (label[0] ?? '•').toUpperCase(), diameter: d, selected: id === selectedId },
			});
		}
		return list;
	}, [model, positions, styles, captions, relationshipCounts, focusedId, selectedId]);

	const [drawn, setDrawn] = useState<IDrawn<GraphFlowNode>>({ nodes: [], positions: null, version: 0 });
	useEffect(() => setDrawn((prev) => nextDrawn(prev, nodes, positions)), [nodes, positions]);

	// Each node's circle as drawn now, a drag included: edges, keys and centring read these.
	const circles = useMemo(() => {
		const out = new Map<GraphId, INodeCircle>();
		for (const n of drawn.nodes) {
			const r = n.data.diameter / 2;
			out.set(n.id, { x: n.position.x + r, y: n.position.y + r, r });
		}
		return out;
	}, [drawn.nodes]);

	const edges = useMemo((): IEdgeDraw[] => {
		const slots = edgeSlots([...model.relationships.values()].map((r) => ({ id: r.id, source: r.start, target: r.end })));
		const list: IEdgeDraw[] = [];
		for (const r of model.relationships.values()) {
			const slot = slots.get(r.id);
			if (!slot) continue;
			list.push({
				id: r.id,
				source: r.start,
				target: r.end,
				ariaLabel: `${r.type} from ${captions.get(r.start) ?? r.start} to ${captions.get(r.end) ?? r.end}`,
				slot,
				type: r.type,
				highlighted: selectedId !== null && (r.start === selectedId || r.end === selectedId),
			});
		}
		return list;
	}, [model, captions, selectedId]);

	// What an export draws: every drawn node where it is now, read only when asked.
	const { picture } = props;
	useEffect(() => {
		if (!picture) return undefined;
		picture.current = () => {
			const element = container.current;
			return element ? { ...pictureOf(drawn.nodes, circles, edges), element } : null;
		};
		return () => {
			picture.current = null;
		};
	}, [picture, drawn.nodes, circles, edges]);

	// Whether the pane has a size, kept by a ResizeObserver so the canvas re-renders
	// when a hidden document (display: none) is shown. React Flow's store cannot say:
	// it stores a 0 by 0 pane as 500 by 500.
	const [shown, setShown] = useState(false);
	useEffect(() => {
		const pane = container.current;
		if (!pane) return;
		const observer = new ResizeObserver(() => setShown(paneSized(pane)));
		observer.observe(pane);
		return () => observer.disconnect();
	}, []);

	// Fit once per layout. The render's `initialized` and `shown` only wake this
	// effect: the store is re-read because React Flow adopts a new node list in its
	// own effect, which runs before this one, so the value rendered may still
	// describe the old list; the pane is read from the DOM, as fitView reads it.
	const initialized = useNodesInitialized();
	const fitted = useRef(0);
	useEffect(() => {
		const state = store.getState();
		const version = drawn.version;
		if (!fitDue({ measured: nodesMeasured(state.nodeLookup.values()), sized: paneSized(container.current), layoutVersion: version, fittedVersion: fitted.current })) return;
		fitted.current = version;
		void flow.fitView({ ...FIT_OPTIONS, duration: reduced ? 0 : 300 }).then((done) => {
			if (!done && fitted.current === version) fitted.current = 0;
		});
	}, [initialized, shown, drawn.version, flow, store, reduced]);

	// A focus move from the keyboard puts DOM focus on the node and centres it. Ids are
	// not unique across nodes and relationships (FalkorDB), so the lookup is scoped to nodes.
	const moveTo = useCallback(
		(id: GraphId) => {
			const el = container.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`);
			if (!el) return;
			if (!el.hasAttribute('tabindex')) el.tabIndex = -1;
			el.focus({ preventScroll: true });
			const at = circles.get(id);
			if (at) void flow.setCenter(at.x, at.y, { zoom: flow.getZoom(), duration: reduced ? 0 : 200 });
		},
		[circles, flow, reduced]
	);
	const moveToRef = useRef(moveTo);
	useLayoutEffect(() => {
		moveToRef.current = moveTo;
	});
	// Runs on focus changes only: every change takes (and clears) the pending move.
	useEffect(() => {
		if (keyboardMove.current.take(focusedId) && focusedId !== null) moveToRef.current(focusedId);
	}, [focusedId]);

	// Tab or a click puts DOM focus on a node: keep the focused id in step.
	const onFocusCapture = useCallback((event: React.FocusEvent<HTMLDivElement>) => {
		const target = event.target as HTMLElement;
		if (!target.classList.contains('react-flow__node')) return;
		const id = target.getAttribute('data-id');
		if (id !== null && id !== latest.current.focusedId) latest.current.onFocus(id);
	}, []);

	const onKeyDown = useCallback(
		(event: React.KeyboardEvent<HTMLDivElement>) => {
			// Only keys pressed on a node or the canvas itself; never a control inside it.
			const target = event.target as HTMLElement;
			if (target !== event.currentTarget && !target.classList.contains('react-flow__node')) return;
			const p = latest.current;
			const action = keyAction({ model: p.model, positions: circles, focusedId: p.focusedId }, event);
			if (action.type === 'none') return;
			event.preventDefault();
			if (action.type === 'focus') {
				// The node already focused gets DOM focus now: no focus change will follow.
				if (keyboardMove.current.request(action.id, p.focusedId)) moveTo(action.id);
				else p.onFocus(action.id);
			} else if (action.type === 'inspect') p.onInspect(action.id);
			else if (action.type === 'clear') p.onClear();
			else p.onHelp();
		},
		[circles, moveTo]
	);

	const onNodesChange = useCallback((changes: NodeChange<GraphFlowNode>[]) => {
		// Drags and measurements; a drop pins the node where it landed.
		setDrawn((prev) => ({ ...prev, nodes: applyNodeChanges(changes, prev.nodes) }));
		for (const change of changes) {
			if (change.type !== 'position' || !change.position || change.dragging !== false) continue;
			const node = store.getState().nodeLookup.get(change.id);
			const r = (node?.data.diameter ?? 0) / 2;
			placed.current.at.set(change.id, { x: change.position.x + r, y: change.position.y + r });
		}
	}, [store]);

	const onNodeClick = useCallback((_event: React.MouseEvent, node: GraphFlowNode) => {
		latest.current.onFocus(node.id);
		latest.current.onInspect(node.id);
	}, []);

	return (
		<div ref={container} className="graph-ui-canvas" style={{ position: 'absolute', top: 0, right: 0, bottom: 0, left: 0 }} onKeyDown={onKeyDown} onFocus={onFocusCapture} role="group" aria-roledescription="graph" aria-label="Graph" aria-describedby={helpId}>
			<div id={helpId} style={VISUALLY_HIDDEN}>
				Arrow keys move between connected nodes, Home, End, Page Up and Page Down reach every node, Enter opens the inspector, Escape closes it, question mark lists the keys. The Table tab lists the same results.
			</div>
			<ReactFlow nodes={drawn.nodes} edges={NO_EDGES} nodeTypes={NODE_TYPES} colorMode={mode} onNodesChange={onNodesChange} onNodeClick={onNodeClick} {...FLOW_PROPS}>
				<EdgeLayer edges={edges} circles={circles} />
				<Controls showInteractive={false} position="bottom-left" fitViewOptions={FIT_OPTIONS} />
			</ReactFlow>
		</div>
	);
}

/**
 * The graph canvas.
 *
 * @param props - See {@link IGraphCanvasProps}.
 * @returns The canvas inside its own React Flow provider.
 */
export default function GraphCanvas(props: IGraphCanvasProps): React.ReactElement {
	return (
		<ReactFlowProvider>
			<CanvasInner {...props} />
		</ReactFlowProvider>
	);
}
