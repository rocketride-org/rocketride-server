// MIT License
//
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
// ENGINE MAP VISUALS — the small pieces every monitor page draws a task with
// =============================================================================
//
// One look for a task's state across the Overview, Engines and Tasks pages
// and the detail pane. State is never shown by colour alone: a cell is
// filled, outlined or dashed, and every cell and tag carries its label.
// =============================================================================

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Button } from 'shell';
import { ENGINE_KIND_TITLE, TASK_CELL_HELP, TASK_CELL_LABEL, callerLabel } from './model';
import type { EngineMapEngine, ITaskView, TaskCellState } from './model';

// =============================================================================
// PICKS — what a click on any page opens
// =============================================================================

/** What the detail pane shows: a task, an engine, an IGlobal set or a connection. */
export type MonitorPick = { type: 'task'; id: string } | { type: 'engine'; id: string } | { type: 'set'; id: string } | { type: 'connection'; id: number };

/** Fired with what the user picked. */
export type PickHandler = (pick: MonitorPick) => void;

// =============================================================================
// STATE COLOURS AND SHAPES
// =============================================================================

const OK = 'var(--rr-color-success)';
const WARN = 'var(--rr-color-warning)';
const ERR = 'var(--rr-color-error)';
const IDLE = 'var(--rr-text-disabled)';

/** The colour each state is drawn in. */
export const TASK_CELL_COLOR: Record<TaskCellState, string> = {
	failing: ERR,
	draining: WARN,
	releasing: WARN,
	awaiting: WARN,
	starting: OK,
	inflight: OK,
	idle: OK,
	dormant: IDLE,
};

/** How each state's cell is drawn: filled, outlined or dashed, so the shape says the state too. */
const CELL_SHAPE: Record<TaskCellState, { filled: boolean; dashed: boolean }> = {
	failing: { filled: true, dashed: false },
	draining: { filled: true, dashed: false },
	releasing: { filled: false, dashed: false },
	awaiting: { filled: false, dashed: true },
	starting: { filled: false, dashed: true },
	inflight: { filled: true, dashed: false },
	idle: { filled: false, dashed: false },
	dormant: { filled: false, dashed: false },
};

/**
 * The box of one state cell.
 *
 * @param state - The task's one-word state.
 * @param size - The cell's edge in pixels.
 * @returns Its style.
 */
export function cellBoxStyle(state: TaskCellState, size = 11): CSSProperties {
	const color = TASK_CELL_COLOR[state];
	const shape = CELL_SHAPE[state];
	return {
		display: 'inline-block',
		boxSizing: 'border-box',
		width: size,
		height: size,
		padding: 0,
		borderRadius: 2,
		border: `1.5px ${shape.dashed ? 'dashed' : 'solid'} ${color}`,
		background: shape.filled ? color : 'transparent',
		flex: '0 0 auto',
	};
}

const styles = {
	cellButton: (dim: boolean, selected: boolean): CSSProperties => ({
		cursor: 'pointer',
		opacity: dim && !selected ? 0.13 : 1,
		outline: selected ? '2px solid var(--rr-border-focus)' : undefined,
		outlineOffset: 1,
	}),
	tag: (color: string): CSSProperties => ({
		display: 'inline-flex',
		alignItems: 'center',
		gap: 6,
		color,
		whiteSpace: 'nowrap',
	}),
	meter: {
		display: 'inline-grid',
		gridTemplateColumns: 'minmax(40px, 1fr) max-content',
		gap: 8,
		alignItems: 'center',
		minWidth: 0,
	} as CSSProperties,
	meterTrack: {
		display: 'block',
		height: 5,
		background: 'color-mix(in srgb, var(--rr-border) 45%, transparent)',
		borderRadius: 3,
		overflow: 'hidden',
	} as CSSProperties,
	meterFill: (pct: number, color: string): CSSProperties => ({
		display: 'block',
		height: '100%',
		borderRadius: 3,
		background: color,
		width: `${Math.max(2, Math.min(100, pct))}%`,
	}),
	meterLabel: {
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		fontVariantNumeric: 'tabular-nums',
		whiteSpace: 'nowrap',
	} as CSSProperties,
	kind: {
		fontSize: 11,
		border: '1px solid var(--rr-border)',
		borderRadius: 3,
		padding: '0 5px',
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'nowrap',
	} as CSSProperties,
	mono: {
		fontFamily: 'var(--rr-font-family-mono, monospace)',
		fontSize: 12,
	} as CSSProperties,
	legend: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: '6px 18px',
		alignItems: 'center',
		color: 'var(--rr-text-secondary)',
		fontSize: 12,
	} as CSSProperties,
	legendItem: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: 6,
	} as CSSProperties,
};

// =============================================================================
// COMPONENTS
// =============================================================================

/** Props for {@link TaskCell}. */
export interface ITaskCellProps {
	/** The task the cell stands for. */
	task: ITaskView;
	/** Fired when the cell is clicked. */
	onPick: PickHandler;
	/** Draw it faint: it does not match the page's filter. */
	dim?: boolean;
	/** Draw it as the task the detail pane shows. */
	selected?: boolean;
	/** The cell's edge in pixels. */
	size?: number;
}

/**
 * One task as a small square: the unit of an engine tile and of every "tasks
 * that need attention" row. Its fill and outline say the state, and its label
 * and title say the task, its caller and the state in words.
 *
 * @param props - {@link ITaskCellProps}.
 */
export const TaskCell: React.FC<ITaskCellProps> = ({ task, onPick, dim = false, selected = false, size }) => {
	const label = `${task.control.name}, ${callerLabel(task.control)}, ${TASK_CELL_LABEL[task.cell]}`;
	return (
		// Raw button: the shell has no state-cell control (a few-pixel square that is itself the click target)
		<button type="button" style={{ ...cellBoxStyle(task.cell, size), ...styles.cellButton(dim, selected) }} aria-label={label} title={`${label}. ${TASK_CELL_HELP[task.cell]}.`} onClick={() => onPick({ type: 'task', id: task.control.controlId })} />
	);
};

/**
 * A task state in words, with its cell beside it.
 *
 * @param props - The state to show.
 */
export const StateTag: React.FC<{ state: TaskCellState }> = ({ state }) => (
	<span style={styles.tag(TASK_CELL_COLOR[state])} title={TASK_CELL_HELP[state]}>
		<span style={cellBoxStyle(state, 9)} aria-hidden />
		{TASK_CELL_LABEL[state]}
	</span>
);

/**
 * The legend of the cell states: one sample cell and its label per state.
 *
 * @param props - The states to list, in order.
 */
export const StateLegend: React.FC<{ states: readonly TaskCellState[] }> = ({ states }) => (
	<div style={styles.legend}>
		{states.map((state) => (
			<span key={state} style={styles.legendItem} title={TASK_CELL_HELP[state]}>
				<span style={cellBoxStyle(state)} aria-hidden />
				{TASK_CELL_LABEL[state]}
			</span>
		))}
	</div>
);

/** Props for {@link Meter}. */
export interface IMeterProps {
	/** Fill, 0 to 100. */
	percent: number;
	/** The value in words, drawn beside the bar. */
	label: string;
	/** The fill colour (a theme token). */
	color?: string;
}

/**
 * A value as a small bar with its number beside it (CPU, memory).
 *
 * @param props - {@link IMeterProps}.
 */
export const Meter: React.FC<IMeterProps> = ({ percent, label, color = 'var(--rr-accent)' }) => (
	<span style={styles.meter}>
		<span style={styles.meterTrack}>
			<span style={styles.meterFill(percent, color)} />
		</span>
		<span style={styles.meterLabel}>{label}</span>
	</span>
);

/** Memory in megabytes that fills a memory meter. */
export const MEMORY_METER_FULL_MB = 2048;

/**
 * An engine's CPU and memory, when the viewer is sent them.
 *
 * A shared engine's figures go to operators only, so for anyone else this
 * renders nothing: the caller decides what stands in their place.
 *
 * @param engine - The engine row.
 * @returns `{ cpu, memory }` meters, or null when the row carries no figures.
 */
export function engineMeters(engine: EngineMapEngine): { cpu: ReactNode; memory: ReactNode } | null {
	if (engine.cpuPercent == null || engine.memoryMb == null) return null;
	return {
		cpu: <Meter percent={engine.cpuPercent} label={`${engine.cpuPercent}%`} color="var(--rr-border-focus)" />,
		memory: <Meter percent={(engine.memoryMb / MEMORY_METER_FULL_MB) * 100} label={`${engine.memoryMb} MB`} />,
	};
}

/**
 * An engine as a link: its kind and its short id. Opens the engine in the
 * detail pane.
 *
 * @param props - The engine and the pick handler.
 */
export const EngineLink: React.FC<{ engine: EngineMapEngine; onPick: PickHandler }> = ({ engine, onPick }) => (
	<Button
		variant="ghost"
		mini
		ariaLabel={`${ENGINE_KIND_TITLE[engine.kind]} ${engine.id}`}
		onClick={(event) => {
			// Inside a clickable row: the engine opens, not the row
			event.stopPropagation();
			onPick({ type: 'engine', id: engine.id });
		}}
	>
		<span style={styles.kind}>{engine.kind === 'self-driven' ? 'listener' : engine.kind}</span> <span style={styles.mono}>{engine.id.slice(0, 8)}</span>
	</Button>
);

/** The small bordered label of an engine kind. */
export const KindLabel: React.FC<{ kind: EngineMapEngine['kind'] }> = ({ kind }) => <span style={styles.kind}>{kind === 'self-driven' ? 'listener' : kind}</span>;

/** Monospace text, as ids and keys are drawn. */
export const Mono: React.FC<{ children: ReactNode }> = ({ children }) => <span style={styles.mono}>{children}</span>;
