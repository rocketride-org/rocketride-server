// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LOAD FLOW — "Where the load is": agent to engine to state, band width = tasks
// =============================================================================
//
// Draws the layout flowLayout.ts computes. Hovering or focusing a node traces
// its bands; every node opens what it names (an engine in the detail pane, an
// agent in Tasks, a state or a group of engines on the Engines page) by click
// or by Enter.
// =============================================================================

import React, { useMemo, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { EmptyState } from 'shell';
import { ENGINE_KIND_TITLE, TASK_CELL_HELP, TASK_CELL_LABEL, plural, shapeLabel } from '../../engineMap/model';
import type { IEngineMapView, NavigateHandler } from '../../engineMap/model';
import type { PickHandler } from '../../engineMap/visuals';
import { AGENT_COLOR, ENGINE_COLOR, ENGINE_KIND_WORD, NEUTRAL_COLOR, PAPER_COLOR, activateOnKey, cpuShade, engineSummary, meanCpu, statePaint, useElementWidth, usePrefersReducedMotion } from './common';
import { CHAR_W, LINE_H, NODE_W, clip, isUnsettled, layoutFlow } from './flowLayout';
import type { IFlowLayout, IFlowLink, IFlowNode } from './flowLayout';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	wrap: {
		padding: '10px 16px 4px',
	} as CSSProperties,
	svg: {
		display: 'block',
		width: '100%',
		height: 'auto',
		fontFamily: 'var(--rr-font-family-widget)',
		fontSize: 12,
	} as CSSProperties,
	text: {
		fill: 'var(--rr-text-primary)',
		paintOrder: 'stroke',
		stroke: PAPER_COLOR,
		strokeWidth: 4,
		strokeLinejoin: 'round',
	} as CSSProperties,
	muted: {
		fill: 'var(--rr-text-secondary)',
		fontSize: 11,
	} as CSSProperties,
	mono: {
		fill: 'var(--rr-text-secondary)',
		fontFamily: 'var(--rr-font-mono, monospace)',
		fontSize: 10.5,
	} as CSSProperties,
	caption: (warn: boolean): CSSProperties => ({
		fill: warn ? 'var(--rr-color-warning)' : 'var(--rr-text-secondary)',
		fontSize: 10.5,
		letterSpacing: '0.08em',
		fontWeight: 600,
	}),
	node: {
		cursor: 'pointer',
		outline: 'none',
	} as CSSProperties,
	rib: (color: string, opacity: number, animate: boolean): CSSProperties => ({
		fill: color,
		opacity,
		transition: animate ? 'opacity 0.15s' : undefined,
	}),
};

// =============================================================================
// WORDS
// =============================================================================

/**
 * A node's name, as its aria label and its band tooltips say it.
 *
 * @param item - The node.
 * @param layout - The chart (whether any agent is drawn by name).
 * @returns The name.
 */
function nodeName(item: IFlowNode, layout: IFlowLayout): string {
	switch (item.kind) {
		case 'agent':
			return item.agent?.name ?? 'Agent';
		case 'agents': {
			const anyNamed = layout.columns[0].some((other) => other.kind === 'agent');
			return `${item.mergedAgents ?? 0} ${anyNamed ? 'more ' : ''}agents`;
		}
		case 'engine': {
			const engine = item.engines?.[0]?.engine;
			return engine ? `${ENGINE_KIND_TITLE[engine.kind]} ${engine.id.slice(0, 8)}` : 'Engine';
		}
		case 'group':
			return `${item.engines?.length ?? 0} ${item.engineKind ? ENGINE_KIND_WORD[item.engineKind] : ''} engines`;
		case 'none':
			return 'No engine';
		case 'state':
			return item.state ? TASK_CELL_LABEL[item.state] : 'State';
	}
}

/**
 * Keep as many detail parts as fit beside a bold name.
 *
 * @param name - The bold part.
 * @param parts - The details, most important first.
 * @param room - The width available (px).
 * @returns The details that fit, joined.
 */
function fitDetails(name: string, parts: string[], room: number): string {
	const kept = [...parts];
	while (kept.length > 1 && (name.length + 1 + kept.join(' · ').length) * CHAR_W > room) kept.pop();
	return kept.join(' · ');
}

/** A node's label: its first line, and its second when the node is tall enough. */
interface INodeLabel {
	/** A bold name and quiet details. */
	first: ReactNode;
	/** The quiet second line, or null. */
	second: ReactNode | null;
}

/**
 * A node's label.
 *
 * @param item - The node.
 * @param layout - The chart.
 * @returns Its lines' contents.
 */
function nodeLabel(item: IFlowNode, layout: IFlowLayout): INodeLabel {
	const line = (name: string, detail: string): ReactNode => (
		<>
			<tspan fontWeight={600}>{name}</tspan>
			<tspan style={styles.muted}>{` ${detail}`}</tspan>
		</>
	);
	const quiet = (text: string, mono = false): ReactNode => <tspan style={mono ? styles.mono : styles.muted}>{text}</tspan>;
	const two = item.lines === 2;

	switch (item.kind) {
		case 'agent': {
			const room = layout.room.agents;
			return { first: line(clip(item.agent?.name ?? '', room - 40), String(item.count)), second: two ? quiet(clip(item.agent?.address ?? '', room), true) : null };
		}
		case 'agents':
			return { first: line(nodeName(item, layout), String(item.count)), second: two ? quiet(item.allUnderCut ? `each under ${layout.cut} tasks` : 'the smaller ones') : null };
		case 'state': {
			const state = item.state ?? 'idle';
			return { first: line(TASK_CELL_LABEL[state], String(item.count)), second: two ? quiet(clip(TASK_CELL_HELP[state], layout.room.states)) : null };
		}
		case 'none': {
			const name = 'No engine';
			return { first: line(name, fitDetails(name, [`${plural(item.count, 'task')}: dormant or awaiting a request`], layout.room.engines)), second: null };
		}
		case 'group': {
			const engines = item.engines ?? [];
			const name = nodeName(item, layout);
			const cpu = meanCpu(engines);
			const pipes = engines.reduce((sum, engine) => sum + engine.pipes.length, 0);
			const parts = [plural(item.count, 'task'), plural(pipes, 'pipe'), ...(cpu != null ? [`${cpu}% CPU avg`] : [])];
			return { first: line(name, fitDetails(name, parts, layout.room.engines)), second: null };
		}
		case 'engine': {
			const view = item.engines?.[0];
			if (!view) return { first: nodeName(item, layout), second: null };
			const engine = view.engine;
			const word = ENGINE_KIND_WORD[engine.kind];
			const name = layout.narrow ? word.charAt(0).toUpperCase() + word.slice(1) : ENGINE_KIND_TITLE[engine.kind];
			const parts = [plural(item.count, 'task'), plural(view.pipes.length, 'pipe'), ...(engine.cpuPercent != null ? [`${engine.cpuPercent}% CPU`] : [])];
			return { first: line(name, fitDetails(name, parts, layout.room.engines)), second: two ? quiet(clip(`${engine.id.slice(0, 8)} · ${shapeLabel(engine)}`, layout.room.engines), true) : null };
		}
	}
}

/**
 * A node's tooltip: what it is, its counts, and what a click does.
 *
 * @param item - The node.
 * @param layout - The chart.
 * @returns The lines, joined by newlines.
 */
function nodeTip(item: IFlowNode, layout: IFlowLayout): string {
	const name = nodeName(item, layout);
	switch (item.kind) {
		case 'agent':
			return [name, plural(item.count, 'task'), item.agent?.address ?? '', 'Click: show in Tasks'].join('\n');
		case 'agents':
			return [name, plural(item.count, 'task'), item.allUnderCut ? `Each has fewer than ${layout.cut} tasks` : 'The agents with the fewest tasks', 'Click: show in Tasks'].join('\n');
		case 'engine': {
			const view = item.engines?.[0];
			if (!view) return name;
			const drawnHere = item.count === view.tasks.length ? [] : [`${plural(item.count, 'task')} drawn here; the others point to another engine and only drain or have a pipe here`];
			return [...engineSummary(view), ...drawnHere, 'Click: open the engine'].join('\n');
		}
		case 'group':
			return [name, `${plural(item.count, 'task')}`, 'Click: show on Engines'].join('\n');
		case 'none':
			return [name, `${plural(item.count, 'task')}: dormant, or restarted and awaiting a request`, 'Click: show on Engines'].join('\n');
		case 'state': {
			const state = item.state ?? 'idle';
			return [`${name}: ${plural(item.count, 'task')}`, TASK_CELL_HELP[state], 'Each task counts once, as the most pressing thing true of it', 'Click: show on Engines'].join('\n');
		}
	}
}

/**
 * A node's fill and outline.
 *
 * @param item - The node.
 * @returns SVG paint attributes.
 */
function nodePaint(item: IFlowNode): { fill: string; fillOpacity: number; stroke: string; strokeDasharray?: string } {
	switch (item.kind) {
		case 'agent':
		case 'agents':
			return { fill: AGENT_COLOR, fillOpacity: 1, stroke: AGENT_COLOR };
		case 'engine':
		case 'group': {
			// Shade by CPU only when the viewer is sent the figure; otherwise outline only
			const cpu = meanCpu(item.engines ?? []);
			return { fill: ENGINE_COLOR, fillOpacity: cpu == null ? 0 : cpuShade(cpu), stroke: ENGINE_COLOR };
		}
		case 'none':
			return { fill: PAPER_COLOR, fillOpacity: 1, stroke: NEUTRAL_COLOR, strokeDasharray: '3 2' };
		case 'state': {
			const paint = statePaint(item.state ?? 'idle');
			return { fill: paint.filled ? paint.color : PAPER_COLOR, fillOpacity: 1, stroke: paint.color, strokeDasharray: paint.dashed ? '3 2' : undefined };
		}
	}
}

/**
 * A band's colour and resting opacity: by the state it ends in.
 *
 * @param row - The band.
 * @returns Its colour and opacity.
 */
function ribTone(row: IFlowLink): { color: string; opacity: number } {
	const state = row.target.state;
	if (!state) return { color: NEUTRAL_COLOR, opacity: 0.34 };
	if (state === 'inflight') return { color: 'var(--rr-color-success)', opacity: 0.3 };
	if (state === 'failing') return { color: 'var(--rr-color-error)', opacity: 0.45 };
	if (isUnsettled(state)) return { color: 'var(--rr-color-warning)', opacity: 0.5 };
	return { color: NEUTRAL_COLOR, opacity: 0.34 };
}

/**
 * A band's outline: a ribbon from its source's right edge to its target's left edge.
 *
 * @param row - The band.
 * @returns The path.
 */
function ribPath(row: IFlowLink): string {
	const f = (value: number): string => value.toFixed(1);
	const x1 = row.source.x + NODE_W;
	const x2 = row.target.x;
	const m = (x1 + x2) / 2;
	return `M${f(x1)} ${f(row.y0)}C${f(m)} ${f(row.y0)} ${f(m)} ${f(row.z0)} ${f(x2)} ${f(row.z0)}L${f(x2)} ${f(row.z1)}C${f(m)} ${f(row.z1)} ${f(m)} ${f(row.y1)} ${f(x1)} ${f(row.y1)}Z`;
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link LoadFlow}. */
export interface ILoadFlowProps {
	/** The map view (ready). */
	view: IEngineMapView;
	/** Open an engine. */
	onPick: PickHandler;
	/** Switch page with a filter. */
	onNavigate: NavigateHandler;
}

/**
 * Every task traced from its agent, to its engine, to its state.
 *
 * @param props - {@link ILoadFlowProps}.
 */
export const LoadFlow: React.FC<ILoadFlowProps> = ({ view, onPick, onNavigate }) => {
	const wrapRef = useRef<HTMLDivElement>(null);
	const measured = useElementWidth(wrapRef, 1032);
	const reduced = usePrefersReducedMotion();
	const [active, setActive] = useState<string | null>(null);

	// The wrapper's padding is not drawing room
	const layout = useMemo(() => layoutFlow(view, measured - 32), [view, measured]);

	if (!layout) {
		return (
			<div ref={wrapRef} style={styles.wrap}>
				<EmptyState title="No tasks right now" description="Tasks appear here, traced from their agent to their engine, as soon as a request starts one." />
			</div>
		);
	}

	/**
	 * What a click on a node does.
	 *
	 * @param item - The node.
	 */
	const open = (item: IFlowNode): void => {
		switch (item.kind) {
			case 'agent':
				onNavigate('tasks', { query: item.agent?.address });
				return;
			case 'agents':
				onNavigate('tasks', {});
				return;
			case 'engine': {
				const id = item.engines?.[0]?.engine.id;
				if (id) onPick({ type: 'engine', id });
				return;
			}
			case 'group':
				onNavigate('engines', item.engineKind ? { engineKind: item.engineKind } : {});
				return;
			case 'none':
				onNavigate('engines', {});
				return;
			case 'state':
				onNavigate('engines', item.state ? { state: item.state } : {});
				return;
		}
	};

	const lit = (row: IFlowLink): boolean => active != null && (row.id === active || row.source.id === active || row.target.id === active);
	const { width, height, x } = layout;

	return (
		<div ref={wrapRef} style={styles.wrap}>
			{/* Raw SVG: the shell has no flow (Sankey) chart */}
			<svg style={styles.svg} viewBox={`0 0 ${width} ${height}`} role="group" aria-label={`Where the load is: ${plural(layout.total, 'task')} from ${plural(layout.agentCount, 'agent')} onto ${plural(layout.engineCount, 'engine')}, by state`}>
				<text style={styles.caption(false)} x={x.agents + NODE_W} y={14} textAnchor="end">
					AGENTS {'·'} {layout.agentCount}
				</text>
				<text style={styles.caption(false)} x={x.engines} y={14}>
					ENGINES {'·'} {layout.engineCount}
				</text>
				<text style={styles.caption(false)} x={x.states} y={14}>
					TASK STATE {'·'} {layout.total} {layout.total === 1 ? 'TASK' : 'TASKS'}
				</text>

				{/* Bands first, so nodes and labels sit on top */}
				{layout.links.map((row) => {
					const tone = ribTone(row);
					const opacity = active == null ? tone.opacity : lit(row) ? 0.78 : 0.08;
					return (
						<path key={row.id} d={ribPath(row)} style={styles.rib(tone.color, opacity, !reduced)} onMouseEnter={() => setActive(row.id)} onMouseLeave={() => setActive(null)}>
							<title>{`${nodeName(row.source, layout)} to ${nodeName(row.target, layout)}: ${plural(row.count, 'task')}`}</title>
						</path>
					);
				})}

				{layout.unsettled && (
					<text style={styles.caption(true)} x={x.states + NODE_W + 8} y={(layout.unsettled.top - 9).toFixed(1)}>
						FAILING OR CHANGING {'·'} {layout.unsettled.count}
					</text>
				)}

				{layout.columns.map((column) =>
					column.map((item) => {
						const paint = nodePaint(item);
						const on = active === item.id;
						const label = nodeLabel(item, layout);
						const labelX = item.column === 0 ? item.x - 8 : item.x + NODE_W + 8;
						const anchor = item.column === 0 ? 'end' : undefined;
						const firstY = item.labelY - (label.second ? LINE_H / 2 : 0) + 4;
						const name = nodeName(item, layout);
						return (
							<g key={item.id} style={styles.node} tabIndex={0} role="button" aria-label={`${name}: ${plural(item.count, 'task')}`} onClick={() => open(item)} onKeyDown={activateOnKey(() => open(item))} onMouseEnter={() => setActive(item.id)} onMouseLeave={() => setActive(null)} onFocus={() => setActive(item.id)} onBlur={() => setActive(null)}>
								<title>{nodeTip(item, layout)}</title>
								<rect x={item.x} y={item.y.toFixed(1)} width={NODE_W} height={item.h.toFixed(1)} rx={2} fill={paint.fill} fillOpacity={paint.fillOpacity} stroke={on ? 'var(--rr-border-focus)' : paint.stroke} strokeWidth={on ? 2.5 : 1.5} strokeDasharray={on ? undefined : paint.strokeDasharray} />
								<text style={{ ...styles.text, textDecoration: on ? 'underline' : undefined }} x={labelX} y={firstY.toFixed(1)} textAnchor={anchor}>
									{label.first}
								</text>
								{label.second && (
									<text style={styles.text} x={labelX} y={(firstY + LINE_H).toFixed(1)} textAnchor={anchor}>
										{label.second}
									</text>
								)}
							</g>
						);
					})
				)}
			</svg>
		</div>
	);
};
