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
// GRAPH VIEW — one result on the canvas, with its legend, keys and inspector
// =============================================================================
//
// The first 300 distinct nodes of the result are drawn (graph/model.ts), with
// a notice and Show more when the result holds more. Colours, sizes and
// captions follow the connection's label styles. The canvas is a separate
// chunk loaded on first use, so this module (and the query view importing it)
// never loads React Flow; if the chunk fails, the view says so and points at
// the Table, and Try again (or a new result) loads it again. A new result
// starts a new model, with nothing focused or open. Export saves the drawn
// nodes as SVG or PNG (ExportMenu.tsx).
// =============================================================================

import React, { Component, Suspense, useMemo, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Button, EmptyState, Modal, usePrefs } from 'shell';
import { announce } from 'shared/explorer';
import type { ICanvasPicture } from '../canvas/exportImage';
import { MAX_NODES } from '../graph/budgets';
import { inspectNode } from '../graph/inspector';
import { KEY_HELP } from '../graph/keynav';
import { modelFromResult, relationshipsOf, revealMore } from '../graph/model';
import type { IGraphModel } from '../graph/model';
import { captionOf, legendOf, styleOf } from '../graph/nodeStyle';
import type { GraphId, IEntities } from '../graph/types';
import { GraphIcon } from '../icons';
import { STYLES_PREF, stylesFor } from '../userData/styles';
import { ExportMenu } from './ExportMenu';
import { InspectorPanel } from './InspectorPanel';
import { retryableLazy } from './retryableLazy';

const canvasChunk = retryableLazy(() => import('../canvas/GraphCanvas'));

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, border: '1px solid var(--rr-border)', borderRadius: 4 } as CSSProperties,
	bar: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, padding: '6px 10px', borderBottom: '1px solid var(--rr-border)', fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
	spacer: { flex: 1 } as CSSProperties,
	canvas: { flex: 1, minHeight: 0, position: 'relative' } as CSSProperties,
	legend: { display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center', padding: '6px 10px', borderTop: '1px solid var(--rr-border)', fontSize: 12, maxHeight: 76, overflowY: 'auto' } as CSSProperties,
	swatch: (fill: string): CSSProperties => ({ display: 'inline-block', width: 12, height: 12, borderRadius: '50%', background: fill, border: '1px solid var(--rr-text-primary)', marginRight: 6, verticalAlign: 'middle' }),
	keyName: { textAlign: 'left', padding: '4px 12px 4px 0', whiteSpace: 'nowrap' } as CSSProperties,
};

/** Props of {@link CanvasBoundary}. */
interface ICanvasBoundaryProps {
	/** A new value (a new result) clears a failure and tries again. */
	resetKey: unknown;
	/** Drops a failed chunk load, so the next render loads it again. */
	onRetry(): void;
	/** Called on each render, so a retry renders the fresh chunk. */
	children(): ReactNode;
}

/** Catches a canvas chunk that fails to load, or a canvas crash, and offers the Table instead. */
class CanvasBoundary extends Component<ICanvasBoundaryProps, { failed: string | null }> {
	state = { failed: null as string | null };

	static getDerivedStateFromError(error: unknown): { failed: string } {
		return { failed: error instanceof Error ? error.message : String(error) };
	}

	componentDidUpdate(prev: ICanvasBoundaryProps): void {
		if (this.state.failed !== null && prev.resetKey !== this.props.resetKey) this.retry();
	}

	retry = (): void => {
		this.props.onRetry();
		this.setState({ failed: null });
	};

	render(): ReactNode {
		if (this.state.failed === null) return this.props.children();
		return (
			<EmptyState
				icon={<GraphIcon />}
				title="The graph view could not load"
				description={`${this.state.failed}. The Table tab lists every returned row.`}
				action={<Button variant="primary" onClick={this.retry}>Try again</Button>}
			/>
		);
	}
}

/** What the view holds for one result. */
interface IViewState {
	entities: IEntities;
	model: IGraphModel;
	focusedId: GraphId | null;
	inspectedId: GraphId | null;
}

const freshState = (entities: IEntities): IViewState => ({ entities, model: modelFromResult(entities), focusedId: null, inspectedId: null });

/**
 * The sentence for what the canvas leaves out of the result.
 *
 * @param model - The canvas model.
 * @returns The sentence, or null when everything is drawn.
 */
function budgetText(model: IGraphModel): string | null {
	if (model.hiddenNodes === 0 && model.hiddenRelationships === 0) return null;
	return `Showing ${model.nodes.size} of ${model.resultNodes} nodes and ${model.relationships.size} of ${model.resultRelationships} relationships.`;
}

/** Props for the {@link GraphView} component. */
export interface GraphViewProps {
	/** The result's distinct entities. */
	entities: IEntities;
	/** The connection's endpoint key, for its label styles. */
	endpointKey: string;
}

/**
 * A result drawn as a graph.
 *
 * @param props - {@link GraphViewProps}.
 * @returns The view.
 */
export const GraphView: React.FC<GraphViewProps> = ({ entities, endpointKey }) => {
	const prefs = usePrefs();
	const labelStyles = useMemo(() => stylesFor(prefs.getPref(STYLES_PREF), endpointKey), [prefs, endpointKey]);
	const [helpOpen, setHelpOpen] = useState(false);
	const [held, setState] = useState(() => freshState(entities));
	// Show more goes away once pressed; focus moves to the count it changed.
	const status = useRef<HTMLSpanElement | null>(null);
	// The canvas fills this with what it draws; Export reads it on click.
	const picture = useRef<(() => ICanvasPicture | null) | null>(null);
	// A new result replaces the model: ids are live handles, never carried across runs.
	const state = held.entities === entities ? held : freshState(entities);
	if (state !== held) setState(state);
	const { model, focusedId, inspectedId } = state;

	const legend = useMemo(() => legendOf(model, labelStyles), [model, labelStyles]);
	const view = useMemo(() => {
		const node = inspectedId === null ? undefined : model.nodes.get(inspectedId);
		if (!node) return null;
		const captionFor = (id: GraphId): string => {
			const n = model.nodes.get(id);
			return n ? captionOf(n, styleOf(labelStyles, n.labels[0] ?? '').caption) : id;
		};
		return inspectNode(node, captionFor(node.id), relationshipsOf(model, node.id), captionFor, entities.stubs?.has(node.id) ?? false);
	}, [model, inspectedId, labelStyles, entities]);

	if (model.nodes.size === 0) {
		return <EmptyState icon={<GraphIcon />} title="Nothing to draw" description="This result has no nodes. The Table tab lists every returned row." />;
	}

	const budget = budgetText(model);
	const showMore = (): void => {
		const next = revealMore(model, entities);
		setState({ ...state, model: next });
		announce(`Showing ${next.nodes.size} nodes`);
		status.current?.focus();
	};

	return (
		<div style={styles.root}>
			<div style={styles.bar}>
				<span ref={status} role="status" tabIndex={-1}>{budget ?? `${model.nodes.size} nodes · ${model.relationships.size} relationships`}</span>
				{model.hiddenNodes > 0 && model.nodes.size < MAX_NODES && <Button variant="ghost" small onClick={showMore}>Show more nodes</Button>}
				<span style={styles.spacer} />
				<ExportMenu picture={picture} result={entities} />
				<Button variant="ghost" small ariaExpanded={helpOpen} title="Keyboard keys of the canvas (?)" onClick={() => setHelpOpen(true)}>Keys</Button>
			</div>

			<div style={styles.canvas}>
				<CanvasBoundary resetKey={entities} onRetry={canvasChunk.retry}>
					{() => {
						const GraphCanvas = canvasChunk.get();
						return (
							<Suspense fallback={<EmptyState icon={<GraphIcon />} title="Loading the graph view" description="The canvas loads on first use." />}>
								<GraphCanvas
									model={model}
									styles={labelStyles}
									focusedId={focusedId}
									selectedId={inspectedId}
									onFocus={(id) => setState((s) => ({ ...s, focusedId: id }))}
									onInspect={(id) => setState((s) => ({ ...s, inspectedId: id }))}
									onClear={() => setState((s) => ({ ...s, inspectedId: null }))}
									onHelp={() => setHelpOpen(true)}
									picture={picture}
								/>
							</Suspense>
						);
					}}
				</CanvasBoundary>
			</div>

			<div style={styles.legend} aria-label="Legend">
				{legend.map((entry) => (
					<span key={entry.label}>
						<span style={styles.swatch(entry.fill)} aria-hidden="true" />
						{`${entry.name} (${entry.count})`}
					</span>
				))}
			</div>

			<InspectorPanel view={view} onClose={() => setState((s) => ({ ...s, inspectedId: null }))} />

			{helpOpen && (
				<Modal title="Graph keyboard" onClose={() => setHelpOpen(false)}>
					<table style={{ borderCollapse: 'collapse', fontSize: 13 }}>
						<tbody>
							{KEY_HELP.map((row) => (
								<tr key={row.keys}>
									<th scope="row" style={styles.keyName}>{row.keys}</th>
									<td>{row.does}</td>
								</tr>
							))}
						</tbody>
					</table>
				</Modal>
			)}
		</div>
	);
};

export default GraphView;
