// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FLOW LAYOUT — where every node and band of "Where the load is" goes
// =============================================================================
//
// Pure: a view and a width in, coordinates out. Every task is traced once,
// from its agent, to the one engine it is drawn on, to its one-word state;
// a band's width counts tasks. Busy agents and engines are drawn one by one;
// the rest are merged ("44 more agents", "6 listener engines") so dozens of
// either stay readable. Nothing here divides by a count that can be zero:
// with no task at all the layout is null and the caller draws an empty state.
// =============================================================================

import type { EngineMapEngine, IAgentView, IEngineMapView, IEngineView, ITaskView, TaskCellState } from '../../engineMap/model';
import { ENGINE_KINDS, primaryEngineId } from './common';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Engines drawn one by one at most; the rest are one node per kind. */
const MAX_SOLO_ENGINES = 8;

/** Up to this many engines, every one is drawn by itself. */
const DRAW_ALL_ENGINES = MAX_SOLO_ENGINES + 1;

/** A node's width, the space above the columns for their captions, and a label line's height. */
export const NODE_W = 12;
const TOP = 30;
export const LINE_H = 14;

/** Gaps between nodes in a column, and between state groups. */
const GAP = 8;
const GROUP_GAP = 24;

/** A label character's width, roughly, for clipping (px). */
export const CHAR_W = 6.3;

/** The states in the order the right column lists them: settled, then failing or changing, then dormant. */
export const FLOW_STATES: TaskCellState[] = ['inflight', 'starting', 'idle', 'failing', 'draining', 'releasing', 'awaiting', 'dormant'];

/** Which group each state is listed in (a gap separates groups). */
const STATE_GROUP: Record<TaskCellState, number> = { inflight: 0, starting: 0, idle: 0, failing: 1, draining: 1, releasing: 1, awaiting: 1, dormant: 2 };

/**
 * Whether a state is in the "failing or changing" group (captioned on the chart).
 *
 * @param state - The state.
 * @returns True for failing, draining, releasing and awaiting.
 */
export function isUnsettled(state: TaskCellState): boolean {
	return STATE_GROUP[state] === 1;
}

// =============================================================================
// TYPES
// =============================================================================

/** What a node stands for. */
export type FlowNodeKind = 'agent' | 'engine' | 'group' | 'none' | 'state';

/** One node: a bar in one of the three columns. */
export interface IFlowNode {
	/** Unique within the chart. */
	id: string;
	/** What it stands for. */
	kind: FlowNodeKind;
	/** 0 agents, 1 engines, 2 states. */
	column: 0 | 1 | 2;
	/** Tasks traced through it. */
	count: number;
	/** Those tasks. */
	tasks: ITaskView[];
	/** The agent ('agent'). */
	agent?: IAgentView;
	/** The engines it stands for: one ('engine') or several of one kind ('group'). */
	engines?: IEngineView[];
	/** The kind of a group ('group'). */
	engineKind?: EngineMapEngine['kind'];
	/** The state ('state'). */
	state?: TaskCellState;
	/** Left edge. */
	x: number;
	/** Top edge. */
	y: number;
	/** Height. */
	h: number;
	/** The vertical centre of its label, nudged so neighbours never overlap. */
	labelY: number;
	/** Its label's lines: two when the node is tall enough for its second line. */
	lines: 1 | 2;
}

/** One band: the tasks that go from one node to the next. */
export interface IFlowLink {
	/** Unique within the chart. */
	id: string;
	/** Where it starts. */
	source: IFlowNode;
	/** Where it ends. */
	target: IFlowNode;
	/** Tasks in it. */
	count: number;
	/** Its top and bottom at the source. */
	y0: number;
	y1: number;
	/** Its top and bottom at the target. */
	z0: number;
	z1: number;
}

/** The whole chart. */
export interface IFlowLayout {
	/** The drawing's width and height. */
	width: number;
	height: number;
	/** True below 1000 px: shorter words, tighter margins. */
	narrow: boolean;
	/** The left edge of each column. */
	x: { agents: number; engines: number; states: number };
	/** How wide each column's labels may run (px). */
	room: { agents: number; engines: number; states: number };
	/** The nodes, by column. */
	columns: [IFlowNode[], IFlowNode[], IFlowNode[]];
	/** Every band. */
	links: IFlowLink[];
	/** The top of the "failing or changing" group, and how many tasks are in it (null when empty). */
	unsettled: { top: number; count: number } | null;
	/** Tasks, agents and engines in the whole map (the captions). */
	total: number;
	agentCount: number;
	engineCount: number;
}

// =============================================================================
// LAYOUT
// =============================================================================

/**
 * The chart's height before labels: grows with the tasks, a few tasks stay
 * short, and a column with many nodes gets room for one label line each.
 *
 * @param total - Tasks (at least one).
 * @param mostNodes - Nodes in the fullest column.
 * @returns Pixels.
 */
function chartHeight(total: number, mostNodes: number): number {
	const byTasks = Math.min(40 + total * 24, Math.min(520, Math.max(340, 260 + total * 0.5)));
	return Math.round(Math.max(byTasks, mostNodes * (LINE_H + 4) + 16));
}

/**
 * The gap above node `index` of a column.
 *
 * @param column - The column's nodes.
 * @param index - The node.
 * @returns Pixels.
 */
function gapAbove(column: readonly IFlowNode[], index: number): number {
	if (index === 0) return 0;
	const a = column[index - 1].state;
	const b = column[index].state;
	return a && b && STATE_GROUP[a] !== STATE_GROUP[b] ? GROUP_GAP : GAP;
}

/**
 * Make a node, unplaced.
 *
 * @param fields - What it stands for.
 * @returns The node.
 */
function node(fields: Pick<IFlowNode, 'id' | 'kind' | 'column'> & Partial<IFlowNode>): IFlowNode {
	return { count: 0, tasks: [], x: 0, y: 0, h: 0, labelY: 0, lines: 1, ...fields };
}

/**
 * Lay out "Where the load is".
 *
 * @param view - The map view.
 * @param measuredWidth - The width available (px); the drawing is never narrower than 640.
 * @returns The layout, or null when there is no task to draw.
 */
export function layoutFlow(view: IEngineMapView, measuredWidth: number): IFlowLayout | null {
	const total = view.tasks.length;
	if (total === 0) return null;

	const width = Math.max(640, Math.round(measuredWidth) || 0);
	const narrow = width < 1000;
	const cut = Math.max(5, Math.ceil(total * 0.015));

	// Step 1: the engine each task is drawn on, and how many are drawn on each
	const engineOf = new Map<ITaskView, string | null>();
	const drawnOn = new Map<string, number>();
	for (const task of view.tasks) {
		const id = primaryEngineId(task, view);
		engineOf.set(task, id);
		if (id) drawnOn.set(id, (drawnOn.get(id) ?? 0) + 1);
	}

	// Step 2: agents, every one by name however many there are (most tasks first; ties are ordered in step 3b): the
	// chart grows a label line for each, and the page scrolls it when it is taller than its frame
	const agents = view.agents;
	const agentColumn: IFlowNode[] = agents.map((agent) => node({ id: `a:${agent.address}`, kind: 'agent', column: 0, agent }));

	// Step 3: engines with tasks drawn on them; all when few, else the busy ones alone and the rest per kind
	const drawn = view.engines.filter((engine) => (drawnOn.get(engine.engine.id) ?? 0) > 0).sort((a, b) => (drawnOn.get(b.engine.id) ?? 0) - (drawnOn.get(a.engine.id) ?? 0));
	const solo = drawn.length <= DRAW_ALL_ENGINES ? drawn : drawn.filter((engine) => (drawnOn.get(engine.engine.id) ?? 0) >= cut).slice(0, MAX_SOLO_ENGINES);
	const soloSet = new Set(solo.map((engine) => engine.engine.id));
	const engineColumn: IFlowNode[] = solo.map((engine) => node({ id: `e:${engine.engine.id}`, kind: 'engine', column: 1, engines: [engine] }));
	for (const kind of ENGINE_KINDS) {
		const left = drawn.filter((engine) => engine.engine.kind === kind && !soloSet.has(engine.engine.id));
		if (left.length === 1) engineColumn.push(node({ id: `e:${left[0].engine.id}`, kind: 'engine', column: 1, engines: left }));
		else if (left.length > 1) engineColumn.push(node({ id: `k:${kind}`, kind: 'group', column: 1, engines: left, engineKind: kind }));
	}
	if (view.loose.length > 0 || [...engineOf.values()].some((id) => id == null)) {
		engineColumn.push(node({ id: 'none', kind: 'none', column: 1 }));
	}
	const engineNodeOf = new Map<string, IFlowNode>();
	for (const item of engineColumn) for (const engine of item.engines ?? []) engineNodeOf.set(engine.engine.id, item);

	// Step 3b: agents with the same number of tasks are listed engine by engine (the engine most of their tasks
	// are drawn on, in the engine column's order), so their bands run side by side instead of crossing
	const engineRow = new Map<IFlowNode, number>(engineColumn.map((item, index) => [item, index]));
	const rowOf = (agent: IAgentView): number => {
		const tally = new Map<number, number>();
		for (const task of agent.tasks) {
			const id = engineOf.get(task) ?? null;
			const item = id ? engineNodeOf.get(id) : engineColumn.find((other) => other.kind === 'none');
			const row = item ? (engineRow.get(item) ?? engineColumn.length) : engineColumn.length;
			tally.set(row, (tally.get(row) ?? 0) + 1);
		}
		let best = engineColumn.length;
		let most = 0;
		for (const [row, count] of tally) {
			if (count > most || (count === most && row < best)) {
				best = row;
				most = count;
			}
		}
		return best;
	};
	const agentRow = new Map<IFlowNode, number>(agentColumn.map((item) => [item, item.agent ? rowOf(item.agent) : engineColumn.length]));
	agentColumn.sort((a, b) => (b.agent?.tasks.length ?? 0) - (a.agent?.tasks.length ?? 0) || (agentRow.get(a) ?? 0) - (agentRow.get(b) ?? 0) || (a.agent?.address ?? '').localeCompare(b.agent?.address ?? ''));

	// Step 4: states, in their listed order
	const stateNodes = new Map<TaskCellState, IFlowNode>(FLOW_STATES.map((state) => [state, node({ id: `s:${state}`, kind: 'state', column: 2, state })]));

	// Step 5: trace every task; count nodes and bands
	const byId = new Map<string, IFlowNode>();
	for (const item of [...agentColumn, ...engineColumn, ...stateNodes.values()]) byId.set(item.id, item);
	const linkByKey = new Map<string, IFlowLink>();
	const link = (source: IFlowNode, target: IFlowNode): void => {
		const id = `${source.id}|${target.id}`;
		let row = linkByKey.get(id);
		if (!row) {
			row = { id, source, target, count: 0, y0: 0, y1: 0, z0: 0, z1: 0 };
			linkByKey.set(id, row);
		}
		row.count += 1;
	};
	for (const task of view.tasks) {
		const agentNode = byId.get(`a:${task.control.address}`);
		const engineId = engineOf.get(task) ?? null;
		const engineNode = engineId ? engineNodeOf.get(engineId) : byId.get('none');
		const stateNode = stateNodes.get(task.cell);
		if (!agentNode || !engineNode || !stateNode) continue;
		for (const item of [agentNode, engineNode, stateNode]) {
			item.count += 1;
			item.tasks.push(task);
		}
		link(agentNode, engineNode);
		link(engineNode, stateNode);
	}
	const stateColumn = FLOW_STATES.map((state) => stateNodes.get(state)).filter((item): item is IFlowNode => item != null && item.count > 0);
	const columns: [IFlowNode[], IFlowNode[], IFlowNode[]] = [agentColumn.filter((item) => item.count > 0), engineColumn.filter((item) => item.count > 0), stateColumn];

	// Step 6: vertical scale: the tightest column decides how many pixels a task gets
	const height = chartHeight(total, Math.max(...columns.map((column) => column.length)));
	const gapsOf = (column: IFlowNode[]): number => column.reduce((sum, _item, index) => sum + gapAbove(column, index), 0);
	const perTask = Math.max(0.1, Math.min(...columns.map((column) => (height - gapsOf(column)) / total)));

	// Step 7: columns across, nodes down, each column centred
	const xA = narrow ? 150 : 196;
	const xS = width - (narrow ? 172 : 224) - NODE_W;
	const xE = Math.round(xA + NODE_W + (xS - xA - NODE_W) * 0.36);
	const xs = [xA, xE, xS];
	let bottom = TOP;
	columns.forEach((column, ci) => {
		for (const item of column) {
			item.h = Math.max(3, item.count * perTask);
			item.x = xs[ci];
		}
		const used = column.reduce((sum, item, index) => sum + item.h + gapAbove(column, index), 0);
		let y = TOP + Math.max(0, (height - used) / 2);
		column.forEach((item, index) => {
			y += gapAbove(column, index);
			item.y = y;
			y += item.h;
		});
		bottom = Math.max(bottom, y);
	});

	// Step 8: bands stack at each end in the order of the node at their other end
	const links = [...linkByKey.values()];
	for (const item of byId.values()) {
		if (item.count === 0) continue;
		let offset = 0;
		for (const row of links.filter((l) => l.source === item).sort((p, q) => p.target.y - q.target.y)) {
			row.y0 = item.y + offset;
			offset += (row.count * item.h) / item.count;
			row.y1 = item.y + offset;
		}
		offset = 0;
		for (const row of links.filter((l) => l.target === item).sort((p, q) => p.source.y - q.source.y)) {
			row.z0 = item.y + offset;
			offset += (row.count * item.h) / item.count;
			row.z1 = item.y + offset;
		}
	}

	// Step 9: labels: two lines on a tall node, nudged apart, kept above the bottom
	let labelBottom = bottom;
	for (const column of columns) {
		for (const item of column) item.lines = item.h >= 30 && item.kind !== 'group' && item.kind !== 'none' ? 2 : 1;
		const heights = column.map((item) => item.lines * LINE_H);
		const centres = column.map((item) => item.y + item.h / 2);
		for (let i = 1; i < centres.length; i++) centres[i] = Math.max(centres[i], centres[i - 1] + (heights[i - 1] + heights[i]) / 2 + 1);
		const last = centres.length - 1;
		const over = last >= 0 ? centres[last] + heights[last] / 2 - (bottom + 6) : 0;
		if (over > 0) {
			centres[last] -= over;
			for (let i = last - 1; i >= 0; i--) centres[i] = Math.min(centres[i], centres[i + 1] - (heights[i + 1] + heights[i]) / 2 - 1);
		}
		column.forEach((item, i) => {
			item.labelY = centres[i];
			labelBottom = Math.max(labelBottom, centres[i] + heights[i] / 2);
		});
	}

	// Step 10: the "failing or changing" group's top, for its caption
	const unsettledNodes = stateColumn.filter((item) => item.state != null && isUnsettled(item.state));
	const unsettled = unsettledNodes.length > 0 ? { top: unsettledNodes[0].y, count: unsettledNodes.reduce((sum, item) => sum + item.count, 0) } : null;

	return {
		width,
		height: Math.ceil(labelBottom + 12),
		narrow,
		x: { agents: xA, engines: xE, states: xS },
		room: { agents: xA - 14, engines: xS - xE - NODE_W - 22, states: width - xS - NODE_W - 12 },
		columns,
		links: links.filter((row) => row.count > 0),
		unsettled,
		total,
		agentCount: agents.length,
		engineCount: view.engines.length,
	};
}

/**
 * Shorten text to fit a width, with an ellipsis.
 *
 * @param text - The text.
 * @param px - The width (px).
 * @returns The text, shortened when it would not fit.
 */
export function clip(text: string, px: number): string {
	const max = Math.max(8, Math.floor(px / CHAR_W));
	return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}
