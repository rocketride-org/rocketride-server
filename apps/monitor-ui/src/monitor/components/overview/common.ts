// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// OVERVIEW COMMON — small helpers every Overview section shares
// =============================================================================
//
// Engine shading, the paint of a state in SVG (read off the shared cell look,
// never restated), the engine a task is drawn on, keyboard activation, the
// reduced-motion preference and an element's width.
// =============================================================================

import { useEffect, useState } from 'react';
import type { KeyboardEvent, RefObject } from 'react';
import { TASK_CELL_COLOR, cellBoxStyle } from '../../engineMap/visuals';
import { ENGINE_KIND_TITLE, plural, shapeLabel } from '../../engineMap/model';
import type { AttentionReason, EngineMapEngine, IEngineMapView, IEngineView, IMonitorFilter, ITaskView, TaskCellState } from '../../engineMap/model';

// =============================================================================
// COLOURS
// =============================================================================

/** The colour an engine is drawn in (node, mark, legend ramp). */
export const ENGINE_COLOR = 'var(--rr-brand)';

/** The colour an agent node is drawn in. */
export const AGENT_COLOR = 'var(--rr-chart-blue)';

/** The colour of a neutral band or bar (no state of its own). */
export const NEUTRAL_COLOR = 'var(--rr-text-disabled)';

/** The background cards are drawn on: what an unfilled node of the load map is filled with. */
export const PAPER_COLOR = 'var(--rr-bg-paper)';

/** The CPU percent at which an engine is drawn at full shade. */
export const CPU_FULL_SHADE = 80;

/** One short word per engine kind ("listener" for a self-driven engine). */
export const ENGINE_KIND_WORD: Record<EngineMapEngine['kind'], string> = {
	shared: 'shared',
	private: 'private',
	'self-driven': 'listener',
};

/** Engine kinds in the order they are listed. */
export const ENGINE_KINDS: EngineMapEngine['kind'][] = ['shared', 'private', 'self-driven'];

/**
 * How strongly an engine is shaded for its CPU: 0.18 at idle, 1 at
 * {@link CPU_FULL_SHADE} percent and above.
 *
 * @param cpu - CPU use, whole percent.
 * @returns The opacity of the fill, 0.18 to 1.
 */
export function cpuShade(cpu: number): number {
	const share = Math.min(1, Math.max(0, cpu) / CPU_FULL_SHADE);
	return Math.round((0.18 + 0.82 * share) * 100) / 100;
}

/**
 * The mean CPU of the engines whose figures the viewer is sent.
 *
 * A shared engine's figures go to operators only, so for anyone else they
 * are absent; those engines are left out, and when none is left the result
 * is null (the caller draws the mark unshaded).
 *
 * @param engines - The engines.
 * @returns The mean CPU percent, rounded, or null.
 */
export function meanCpu(engines: readonly IEngineView[]): number | null {
	const known = engines.map((view) => view.engine.cpuPercent).filter((cpu): cpu is number => cpu != null);
	if (known.length === 0) return null;
	return Math.round(known.reduce((sum, cpu) => sum + cpu, 0) / known.length);
}

/**
 * CPU percent summed over engines, as the share of the host it is.
 *
 * The server already divides each engine's CPU by the host's logical CPU
 * count (task_metrics.py, `_apply_process_tree`), so an engine's figure is
 * its share of the whole host and the sum is the engines' share together:
 * four busy CPUs of eight arrive as 50, never as 400.
 *
 * @param percent - The summed CPU percent.
 * @returns Whole percent, with its sign.
 */
export const hostCpuText = (percent: number): string => `${Math.round(percent)}%`;

// =============================================================================
// LINKS — the filter an Overview link hands the Engines page
// =============================================================================

/**
 * The filter a "Needs attention" group's "Show on Engines" link hands over:
 * the group's own reason, so the link shows the tasks the group counts. A
 * task's one-word state cannot say it: a releasing task in a young drain
 * shows 'draining'.
 *
 * @param reason - The group's reason.
 * @param tasks - The group's tasks.
 * @returns The filter.
 */
export function attentionGroupFilter(reason: AttentionReason, tasks: readonly ITaskView[]): IMonitorFilter {
	const filter: IMonitorFilter = { attentionOnly: true, attention: reason };
	// The state narrows too when every task in the group shows it, so the page's state selector agrees with the group
	return tasks.every((task) => task.cell === reason) ? { ...filter, state: reason } : filter;
}

/** The filter the "Pipes open" card hands over: every task with a pipe open, whatever its one-word state. */
export const OPEN_PIPES_FILTER: IMonitorFilter = { openPipesOnly: true };

// =============================================================================
// STATE PAINT — a task state as an SVG fill and stroke
// =============================================================================

/** How a state is painted on an SVG shape. */
export interface IStatePaint {
	/** The state's colour. */
	color: string;
	/** True when the shape is filled with it (false: outlined only). */
	filled: boolean;
	/** True when the outline is dashed. */
	dashed: boolean;
}

/**
 * How a task state is painted in SVG: the same fill, outline and dash as its
 * cell, read off {@link cellBoxStyle} so the two can never disagree.
 *
 * @param state - The task state.
 * @returns Its colour, and whether it is filled and dashed.
 */
export function statePaint(state: TaskCellState): IStatePaint {
	const box = cellBoxStyle(state);
	return {
		color: TASK_CELL_COLOR[state],
		filled: box.background !== 'transparent',
		dashed: String(box.border ?? '').includes('dashed'),
	};
}

// =============================================================================
// TASKS AND ENGINES
// =============================================================================

/**
 * The one engine a task is drawn on when every task is counted once: the one
 * it points to, else the first it drains on, else the first it has a pipe
 * open on. Null for a task on no engine (the view's `loose` tasks).
 *
 * @param task - The task.
 * @param view - The map view.
 * @returns The engine id, or null.
 */
export function primaryEngineId(task: ITaskView, view: IEngineMapView): string | null {
	const control = task.control;
	if (control.engineId && view.engineById[control.engineId]) return control.engineId;
	for (const drain of control.draining) {
		if (view.engineById[drain.engineId]) return drain.engineId;
	}
	for (const pipe of control.openPipes) {
		if (view.engineById[pipe.engineId]) return pipe.engineId;
	}
	return null;
}

/**
 * Every engine a set of tasks is on (points to, drains on, has a pipe open on).
 *
 * @param tasks - The tasks.
 * @param view - The map view.
 * @returns The distinct engine ids.
 */
export function enginesOfTasks(tasks: readonly ITaskView[], view: IEngineMapView): Set<string> {
	const ids = new Set<string>();
	for (const task of tasks) {
		const control = task.control;
		const candidates = [control.engineId, ...control.draining.map((drain) => drain.engineId), ...control.openPipes.map((pipe) => pipe.engineId)];
		for (const id of candidates) {
			if (id && view.engineById[id]) ids.add(id);
		}
	}
	return ids;
}

/**
 * An engine in a few lines, for a tooltip: its name, its tasks and pipes (from
 * the view, never from `holders`), its figures when the viewer is sent them,
 * its shape, and how many of its tasks need attention.
 *
 * @param view - The engine.
 * @returns The lines.
 */
export function engineSummary(view: IEngineView): string[] {
	const engine = view.engine;
	const lines = [`${ENGINE_KIND_TITLE[engine.kind]} ${engine.id.slice(0, 8)}`, `${plural(view.tasks.length, 'task')} on it · ${plural(view.inFlight, 'pipe')} open`];
	if (engine.cpuPercent != null && engine.memoryMb != null) lines.push(`CPU ${engine.cpuPercent}% · ${engine.memoryMb} MB`);
	lines.push(shapeLabel(engine));
	if (view.attention > 0) lines.push(`${view.attention} ${view.attention === 1 ? 'needs' : 'need'} attention`);
	return lines;
}

/**
 * Tasks grouped by agent (pipeline address), most tasks first.
 *
 * @param tasks - The tasks.
 * @returns One entry per address: its display name and its tasks.
 */
export function groupByAgent(tasks: readonly ITaskView[]): { address: string; name: string; tasks: ITaskView[] }[] {
	const byAddress = new Map<string, { address: string; name: string; tasks: ITaskView[] }>();
	for (const task of tasks) {
		const address = task.control.address;
		let entry = byAddress.get(address);
		if (!entry) {
			entry = { address, name: task.control.name, tasks: [] };
			byAddress.set(address, entry);
		}
		entry.tasks.push(task);
	}
	return [...byAddress.values()].sort((a, b) => b.tasks.length - a.tasks.length || a.address.localeCompare(b.address));
}

// =============================================================================
// INTERACTION
// =============================================================================

/**
 * A key handler that does what a click does on Enter or Space, for an SVG
 * shape given button semantics (a native button handles both itself).
 *
 * @param action - What a click does.
 * @returns The keydown handler.
 */
export function activateOnKey(action: () => void): (event: KeyboardEvent<Element>) => void {
	return (event) => {
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			action();
		}
	};
}

/**
 * Whether the viewer asked for reduced motion; follows the setting live.
 *
 * @returns True when transitions should be skipped.
 */
export function usePrefersReducedMotion(): boolean {
	const query = '(prefers-reduced-motion: reduce)';
	const [reduced, setReduced] = useState(() => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(query).matches);
	useEffect(() => {
		if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
		const list = window.matchMedia(query);
		const onChange = (): void => setReduced(list.matches);
		list.addEventListener('change', onChange);
		return () => list.removeEventListener('change', onChange);
	}, []);
	return reduced;
}

/**
 * The content width of an element, following resizes.
 *
 * @param ref - The element.
 * @param fallback - The width used until the element is measured.
 * @returns The width in pixels.
 */
export function useElementWidth(ref: RefObject<HTMLElement>, fallback: number): number {
	const [width, setWidth] = useState(fallback);
	useEffect(() => {
		const element = ref.current;
		if (!element) return;
		const measure = (): void => {
			const next = Math.round(element.clientWidth);
			if (next > 0) setWidth(next);
		};
		measure();
		if (typeof ResizeObserver === 'undefined') return;
		const observer = new ResizeObserver(measure);
		observer.observe(element);
		return () => observer.disconnect();
	}, [ref]);
	return width;
}
