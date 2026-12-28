// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TASK COLUMNS — the task grid's columns and their DOM cells
// =============================================================================
//
// The shell grid renders its cells outside React (DOM formatters), so the
// engine map visuals cannot be mounted in a cell. Each cell here is the DOM
// twin of the visual the rest of the monitor draws: the state tag is built
// from the same cell box and colours (`cellBoxStyle`, `TASK_CELL_COLOR`), the
// engine link carries the same kind label and short id, and the meters use
// the same scale (`MEMORY_METER_FULL_MB`). In-cell links are the grid's own
// cell buttons (`buttonEl`), which the grid keeps from also clicking the row.
// =============================================================================

import type { CSSProperties } from 'react';
import { buttonEl, formatNumber, formatUptime, monoEl, mutedEl } from 'shell';
import type { GridCellComponent as CellComponent, GridColumnDefinition } from 'shell';
import { ENGINE_KIND_TITLE, TASK_CELL_HELP, TASK_CELL_LABEL, TASK_CELL_STATES } from '../../engineMap/model';
import type { TaskCellState } from '../../engineMap/model';
import { MEMORY_METER_FULL_MB, TASK_CELL_COLOR, cellBoxStyle } from '../../engineMap/visuals';
import type { PickHandler } from '../../engineMap/visuals';
import { engineKindLabel, stateRank } from './taskRows';
import type { ITaskEngineRef, ITaskRow } from './taskRows';

// =============================================================================
// STYLES
// =============================================================================

/** DOM styles for the cell formatters (cells render outside React). */
const domStyles = {
	// Primary line of the two-line Task cell.
	cellTitle: {
		fontWeight: '500',
		color: 'var(--rr-text-primary)',
	} as Partial<CSSStyleDeclaration>,

	// Secondary line of the two-line Task cell.
	cellSub: {
		fontSize: '11px',
		color: 'var(--rr-text-disabled)',
		marginTop: '2px',
	} as Partial<CSSStyleDeclaration>,

	// The engine links of one Engine cell, side by side.
	engineList: {
		display: 'inline-flex',
		flexWrap: 'wrap',
		gap: '4px',
	} as Partial<CSSStyleDeclaration>,

	// The bordered kind label inside an engine link (EngineLink's kind label).
	kind: {
		fontSize: '11px',
		border: '1px solid var(--rr-border)',
		borderRadius: '3px',
		padding: '0 5px',
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'nowrap',
		marginRight: '4px',
	} as Partial<CSSStyleDeclaration>,

	// The state tag: its cell, then its label, in the state's colour.
	tag: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: '6px',
		whiteSpace: 'nowrap',
	} as Partial<CSSStyleDeclaration>,

	// Fixed-width gauge block (bar + trailing value label).
	gaugeWrap: {
		display: 'inline-flex',
		flexDirection: 'column',
		width: '80px',
	} as Partial<CSSStyleDeclaration>,

	// Right-aligned value label above the gauge bar.
	gaugeLabel: {
		fontSize: '10px',
		color: 'var(--rr-text-disabled)',
		marginBottom: '2px',
		textAlign: 'right',
	} as Partial<CSSStyleDeclaration>,

	// Gauge track (background).
	gaugeTrack: {
		display: 'block',
		height: '4px',
		background: 'color-mix(in srgb, var(--rr-border) 30%, transparent)',
		borderRadius: '2px',
		overflow: 'hidden',
	} as Partial<CSSStyleDeclaration>,

	// Gauge fill (width and colour set per cell from the value).
	gaugeFill: {
		display: 'block',
		height: '100%',
		borderRadius: '2px',
	} as Partial<CSSStyleDeclaration>,

	// Warning tint for a TTL / Idle pair past 80% of its timeout.
	ttlWarning: {
		color: 'var(--rr-color-warning)',
	} as Partial<CSSStyleDeclaration>,
};

/** Style properties React writes without a unit; every other number is pixels. */
const UNITLESS = new Set(['opacity', 'flex', 'flexGrow', 'flexShrink', 'fontWeight', 'lineHeight', 'order', 'zIndex']);

/** Share of the TTL past which the TTL / Idle pair is tinted as a warning. */
const TTL_WARNING_SHARE = 0.8;

// =============================================================================
// DOM CELL BUILDERS
// =============================================================================

/**
 * Apply a React style object to a DOM element (numbers become pixels, as
 * React writes them). Used to draw the state cell from the same
 * `cellBoxStyle` the React visuals use.
 *
 * @param el - The element.
 * @param css - The style object.
 */
function applyCss(el: HTMLElement, css: CSSProperties): void {
	const target = el.style as unknown as Record<string, string>;
	for (const [key, value] of Object.entries(css)) {
		if (value == null) continue;
		target[key] = typeof value === 'number' && !UNITLESS.has(key) ? `${value}px` : String(value);
	}
}

/**
 * The state tag in DOM form (StateTag's twin): the state's cell, filled,
 * outlined or dashed, then its label, so the state is never colour alone.
 *
 * @param state - The task's one-word state.
 * @returns The tag element.
 */
function stateTagEl(state: TaskCellState): HTMLElement {
	const tag = document.createElement('span');
	Object.assign(tag.style, domStyles.tag);
	tag.style.color = TASK_CELL_COLOR[state];
	tag.title = TASK_CELL_HELP[state];
	const box = document.createElement('span');
	applyCss(box, cellBoxStyle(state, 9));
	box.setAttribute('aria-hidden', 'true');
	tag.append(box, TASK_CELL_LABEL[state]);
	return tag;
}

/**
 * One engine as a link in DOM form (EngineLink's twin): its kind label and
 * short id inside a grid cell button. The button's action names the engine,
 * which {@link pickFromCell} opens.
 *
 * @param ref - The engine.
 * @returns The link element.
 */
function engineLinkEl(ref: ITaskEngineRef): HTMLElement {
	// An engine the map does not carry (yet) has no kind: its id alone, not a link
	if (!ref.engine) return monoEl(ref.id.slice(0, 8));
	const button = buttonEl('ghost', '', `engine:${ref.id}`);
	const kind = document.createElement('span');
	Object.assign(kind.style, domStyles.kind);
	kind.textContent = engineKindLabel(ref.engine.kind);
	button.append(kind, monoEl(ref.id.slice(0, 8)));
	const title = `${ENGINE_KIND_TITLE[ref.engine.kind]} ${ref.id}`;
	button.setAttribute('aria-label', ref.draining ? `${title}, draining` : title);
	button.title = ref.draining ? `${title}. Draining: requests are finishing on this engine.` : title;
	return button;
}

/**
 * The Engine cell: the engine the task points to, then any it drains on;
 * "none" when it is on no engine.
 *
 * @param row - The task row.
 * @returns The cell element.
 */
function engineCellEl(row: ITaskRow): HTMLElement {
	if (row.engines.length === 0) return mutedEl('none');
	const wrap = document.createElement('span');
	Object.assign(wrap.style, domStyles.engineList);
	for (const ref of row.engines) wrap.appendChild(engineLinkEl(ref));
	return wrap;
}

/**
 * A mini gauge (value label over a tinted fill bar), the DOM twin of Meter.
 *
 * @param pct - Fill percentage (clamped to 0..100).
 * @param label - Value label rendered above the bar.
 * @param color - CSS colour of the fill (a theme token).
 * @returns The gauge element.
 */
function gaugeEl(pct: number, label: string, color: string): HTMLElement {
	const wrap = document.createElement('span');
	Object.assign(wrap.style, domStyles.gaugeWrap);
	const text = document.createElement('span');
	Object.assign(text.style, domStyles.gaugeLabel);
	text.textContent = label;
	const track = document.createElement('span');
	Object.assign(track.style, domStyles.gaugeTrack);
	const fill = document.createElement('span');
	Object.assign(fill.style, domStyles.gaugeFill);
	fill.style.background = color;
	fill.style.width = `${Math.max(2, Math.min(100, pct))}%`;
	track.appendChild(fill);
	wrap.append(text, track);
	return wrap;
}

/**
 * A CPU or Memory cell. The figures show only for the task's own engine
 * (private or listener) when its row carries them; a shared engine's are
 * every holder's work, so the cell links to the engine instead; with no
 * engine, a dash.
 *
 * @param row - The task row.
 * @param which - 'cpu' or 'mem'.
 * @returns The cell element.
 */
function meterCellEl(row: ITaskRow, which: 'cpu' | 'mem'): HTMLElement {
	if (row.meterMode === 'shared' && row.meterEngineId) {
		// The grid's cell button, holding the muted words: a link that says the figures are not this task's
		const button = buttonEl('ghost', '', `engine:${row.meterEngineId}`);
		button.append(mutedEl('see engine'));
		button.title = 'A shared engine: its CPU and memory are every holder’s work. Open the engine.';
		return button;
	}
	if (which === 'cpu' && row.cpu != null) return gaugeEl(row.cpu, `${row.cpu}%`, 'var(--rr-border-focus)');
	if (which === 'mem' && row.mem != null) return gaugeEl((row.mem / MEMORY_METER_FULL_MB) * 100, `${row.mem} MB`, 'var(--rr-accent)');
	return mutedEl('-');
}

/**
 * The TTL / Idle cell: idle time over the time-to-live, warning-tinted past
 * 80% of it; "none" when the task has no time-to-live.
 *
 * @param row - The task row.
 * @returns The cell element.
 */
function ttlCellEl(row: ITaskRow): HTMLElement {
	if (row.ttl === 0) return mutedEl('none');
	const idle = row.idle == null ? '-' : formatUptime(row.idle);
	const el = monoEl(`${idle} / ${formatUptime(row.ttl)}`);
	if (row.idle != null && row.idle / row.ttl > TTL_WARNING_SHARE) Object.assign(el.style, domStyles.ttlWarning);
	return el;
}

/**
 * The two-line Task cell: name over the address (or caller over the control
 * id inside an agent).
 *
 * @param row - The task row.
 * @returns The cell element.
 */
function taskCellEl(row: ITaskRow): HTMLElement {
	const wrap = document.createElement('div');
	const title = document.createElement('div');
	Object.assign(title.style, domStyles.cellTitle);
	title.textContent = row.name;
	const sub = document.createElement('div');
	Object.assign(sub.style, domStyles.cellSub);
	sub.className = 'rr-cell-mono';
	sub.textContent = row.detail;
	wrap.append(title, sub);
	return wrap;
}

/**
 * Open the engine a clicked in-cell link names.
 *
 * @param event - The click.
 * @param onPick - The pick handler.
 */
function pickFromCell(event: UIEvent, onPick: PickHandler): void {
	const action = (event.target as HTMLElement | null)?.closest<HTMLElement>('[data-action]')?.dataset.action;
	if (action?.startsWith('engine:')) onPick({ type: 'engine', id: action.slice('engine:'.length) });
}

// =============================================================================
// COLUMNS
// =============================================================================

/**
 * The task grid's columns: Task, Source, Caller, Rung, Engine, Elapsed, CPU,
 * Memory, Completions, TTL / Idle, Status (plus Org and Control ID, hidden
 * by default). The same set serves the "All tasks" grid and the task list
 * inside an agent; only the Task cell's lines differ, and they come from the
 * row ({@link ITaskRow.name} / {@link ITaskRow.detail}).
 *
 * @param inAgent - True for the task list inside an agent (only the Task column's description differs).
 * @param onPick - Opens an engine when an in-cell link is clicked (read at click time).
 * @returns The column definitions.
 */
export function taskColumns(inAgent: boolean, onPick: PickHandler): GridColumnDefinition[] {
	const cellClick = (event: UIEvent): void => pickFromCell(event, onPick);
	const row = (cell: CellComponent): ITaskRow => cell.getRow().getData() as ITaskRow;
	return [
		{
			title: 'Task',
			field: 'name',
			minWidth: 200,
			widthGrow: 3,
			rrType: 'string',
			rrDefault: true,
			rrDescription: inAgent ? 'The caller the task runs for, over its control id.' : 'The pipeline the task runs (its name, else its address), over its address developerId.pipelineId.source.',
			headerSort: true,
			formatter: (cell: CellComponent) => taskCellEl(row(cell)),
		},
		{
			title: 'Source',
			field: 'source',
			minWidth: 118,
			rrType: 'string',
			rrDefault: true,
			rrDescription: 'The entry source component id the task runs from.',
			headerSort: true,
		},
		{
			title: 'Caller',
			field: 'caller',
			minWidth: 140,
			rrType: 'string',
			rrDefault: true,
			rrDescription: 'Who the task runs for: the caller, else the user; "no caller" for a schedule or a listener.',
			headerSort: true,
		},
		{
			title: 'Rung',
			field: 'rung',
			width: 102,
			rrType: 'enum',
			rrDefault: true,
			rrDescription: 'The rung that answered the request: @me, @team, @org or @public.',
			headerSort: true,
			formatter: (cell: CellComponent) => monoEl(String(cell.getValue() ?? '')),
		},
		{
			title: 'Engine',
			field: 'engine',
			width: 150,
			rrType: 'string',
			rrDefault: true,
			rrDescription: 'The engine process the task points to, then any it is still draining on (kind and short id); none when it is on no engine. Click one to open it.',
			headerSort: true,
			formatter: (cell: CellComponent) => engineCellEl(row(cell)),
			cellClick,
		},
		{
			title: 'Elapsed',
			field: 'elapsed',
			width: 126,
			rrType: 'number',
			rrDefault: true,
			rrDescription: 'Seconds since the task’s engine started, as a compact duration; a dash when it has not started.',
			hozAlign: 'right',
			headerHozAlign: 'right',
			headerSort: true,
			sorter: 'number',
			formatter: (cell: CellComponent) => {
				const elapsed = cell.getValue() as number | null;
				return elapsed == null ? mutedEl('-') : monoEl(formatUptime(elapsed));
			},
		},
		{
			title: 'CPU',
			field: 'cpu',
			width: 104,
			rrType: 'number',
			rrDefault: true,
			rrDescription: 'CPU percent of the task’s own engine (private or listener). A shared engine’s CPU is every holder’s work, so the cell links to the engine instead.',
			hozAlign: 'right',
			headerHozAlign: 'right',
			headerSort: true,
			sorter: 'number',
			formatter: (cell: CellComponent) => meterCellEl(row(cell), 'cpu'),
			cellClick,
		},
		{
			title: 'Memory',
			field: 'mem',
			width: 124,
			rrType: 'number',
			rrDefault: true,
			rrDescription: `Memory in MB of the task’s own engine (private or listener); the gauge fills at ${MEMORY_METER_FULL_MB} MB. A shared engine’s memory is every holder’s, so the cell links to the engine instead.`,
			hozAlign: 'right',
			headerHozAlign: 'right',
			headerSort: true,
			sorter: 'number',
			formatter: (cell: CellComponent) => meterCellEl(row(cell), 'mem'),
			cellClick,
		},
		{
			title: 'Completions',
			field: 'completions',
			width: 158,
			rrType: 'number',
			rrDefault: true,
			rrDescription: 'Requests of this task that finished without failure (its own, never its engine’s total).',
			hozAlign: 'right',
			headerHozAlign: 'right',
			headerSort: true,
			sorter: 'number',
			formatter: (cell: CellComponent) => {
				const count = cell.getValue() as number;
				return count > 0 ? monoEl(formatNumber(count)) : mutedEl('0');
			},
		},
		{
			title: 'TTL / Idle',
			field: 'idle',
			width: 150,
			rrType: 'number',
			rrDefault: true,
			rrDescription: 'Seconds since the task’s last activity, over its idle time-to-live (none when it has no limit); warning-tinted past 80% of the limit.',
			hozAlign: 'right',
			headerHozAlign: 'right',
			headerSort: true,
			sorter: 'number',
			formatter: (cell: CellComponent) => ttlCellEl(row(cell)),
		},
		{
			title: 'Status',
			field: 'status',
			width: 150,
			rrType: 'enum',
			rrDefault: true,
			rrOptions: TASK_CELL_STATES.map((state) => TASK_CELL_LABEL[state]),
			rrDescription: 'The task’s one-word state: the most pressing thing true of it (failing, draining, releasing, awaiting request, starting, pipes open, idle, dormant). Sorts most pressing first.',
			headerSort: true,
			sorter: (_a: unknown, _b: unknown, aRow: { getData(): unknown }, bRow: { getData(): unknown }) => stateRank((aRow.getData() as ITaskRow).cell) - stateRank((bRow.getData() as ITaskRow).cell),
			formatter: (cell: CellComponent) => stateTagEl(row(cell).cell),
		},
		// Hidden by default: available from the header popup and the gear's column list
		{
			title: 'Org',
			field: 'org',
			minWidth: 140,
			rrType: 'string',
			rrDescription: 'The org the task belongs to (its name, else its id).',
			headerSort: true,
		},
		{
			title: 'Control ID',
			field: 'id',
			minWidth: 280,
			rrType: 'string',
			rrDescription: 'The task’s control id: the id every command names, unique per task.',
			headerSort: true,
			formatter: (cell: CellComponent) => monoEl(String(cell.getValue() ?? '')),
		},
	];
}
