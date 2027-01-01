// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TASKS PAGE — every task (TaskControl) the engine map carries
// =============================================================================

/**
 * TasksPanel — a row is one task: the server's TaskControl, a caller's run
 * of a pipeline. The page is fed by the engine map, which the server pushes,
 * so it neither pages from the server nor polls; a local clock moves the
 * elapsed and idle cells on.
 *
 * Two views over the same filter:
 *  - "By agent" (default): one row per agent (pipeline address), so a
 *    hundred callers of one agent are one line; a row opens to its tasks.
 *  - "All tasks": the flat task grid (the shell CardDataGrid, LOCAL mode).
 *
 * Clicking a task or an engine hands it to the host's detail pane
 * (`onPick`). Another page can hand a filter over (`filter`); it is applied
 * each time it changes.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, CardDataGrid, Chip, EmptyState, InputField, SelectMenu, ToggleGroup } from 'shell';
import type { IMonitorFilter, IEngineMapView, TaskCellState } from '../engineMap/model';
import { TASK_CELL_STATES, plural } from '../engineMap/model';
import { StateTag } from '../engineMap/visuals';
import type { MonitorPick, PickHandler } from '../engineMap/visuals';
import { AgentTable } from './tasks/AgentTable';
import type { IAgentRow } from './tasks/taskRows';
import { agentRows, taskMatches, toTaskRow } from './tasks/taskRows';
import type { ITaskRow } from './tasks/taskRows';
import { taskColumns } from './tasks/taskColumns';
import { useNow } from './tasks/useNow';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link TasksPanel} component. */
export interface ITasksPanelProps {
	/** The engine map view (from useEngineMap().view). */
	map: IEngineMapView;
	/** Open a task or an engine in the detail pane. */
	onPick: PickHandler;
	/** A filter handed over by another page ("show these tasks"); applied when it changes. */
	filter?: IMonitorFilter;
	/** Why the engine map could not be subscribed (from useEngineMap().error), or null. */
	mapError?: string | null;
}

/** The page's two views. */
type TasksView = 'agents' | 'all';

/** Why the page has no rows to show: the map was refused, no map yet, no tasks, or none that match. */
export type TasksEmptyReason = 'unavailable' | 'waiting' | 'none' | 'nomatch';

/**
 * Why the page has no rows to show, or null when it has some.
 *
 * A refused subscription comes first, as on the Engines page: after a refusal
 * no snapshot is on its way, so "waiting" would never end.
 *
 * @param map - The engine map view.
 * @param mapError - Why the engine map could not be subscribed, or null.
 * @param matching - How many tasks pass the filter.
 * @returns The reason, or null.
 */
export function tasksEmptyReason(map: Pick<IEngineMapView, 'ready' | 'tasks'>, mapError: string | null | undefined, matching: number): TasksEmptyReason | null {
	if (mapError) return 'unavailable';
	if (!map.ready) return 'waiting';
	if (map.tasks.length === 0) return 'none';
	if (matching === 0) return 'nomatch';
	return null;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** How often the elapsed and idle cells move on (ms). Local only: no request. */
const CLOCK_TICK_MS = 5000;

/** The view switch. */
const VIEW_OPTIONS: { id: TasksView; label: string; title: string }[] = [
	{ id: 'agents', label: 'By agent', title: 'One row per agent (pipeline address); open a row for its tasks' },
	{ id: 'all', label: 'All tasks', title: 'One row per task' },
];

/** The state selector's "any state" row id. */
const ANY_STATE = 'any';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The page: the tools row over the card.
	page: {
		display: 'flex',
		flexDirection: 'column',
		gap: 12,
	} as CSSProperties,

	// The tools row: view switch, text filter, state selector, active flags.
	tools: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: 12,
	} as CSSProperties,

	// Width of the text filter.
	query: {
		width: 320,
		maxWidth: '100%',
	} as CSSProperties,

	// Width of the state selector.
	state: {
		width: 200,
	} as CSSProperties,

	// Muted summary in the card header's action slot.
	headerCount: {
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// Room around the empty state inside the card.
	empty: {
		padding: 16,
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Tasks page — every task as a row, grouped by agent or flat, with the
 * engine each points to, its own completions, its idle time and its state.
 *
 * @param props - {@link ITasksPanelProps}.
 * @returns The tools row and the task card.
 */
export const TasksPanel: React.FC<ITasksPanelProps> = ({ map, onPick, filter, mapError }) => {
	// ── Filter and view state ─────────────────────────────────────────────
	const [viewMode, setViewMode] = useState<TasksView>('agents');
	const [query, setQuery] = useState(filter?.query ?? '');
	const [state, setState] = useState<TaskCellState | ''>(filter?.state ?? '');
	const [attentionOnly, setAttentionOnly] = useState(Boolean(filter?.attentionOnly));
	const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());

	// A filter handed over by another page replaces the page's own, each time it changes
	useEffect(() => {
		if (!filter) return;
		setQuery(filter.query ?? '');
		setState(filter.state ?? '');
		setAttentionOnly(Boolean(filter.attentionOnly));
	}, [filter]);

	// The clock for the elapsed and idle cells: re-renders only, asks the server for nothing
	const now = useNow(CLOCK_TICK_MS);

	// Columns are built once: in-cell links read the latest pick handler at click time
	const pickRef = useRef(onPick);
	pickRef.current = onPick;
	const pick = useCallback((target: MonitorPick) => pickRef.current(target), []);
	const columns = useMemo(() => taskColumns(false, pick), [pick]);
	const agentColumns = useMemo(() => taskColumns(true, pick), [pick]);

	// ── Rows ──────────────────────────────────────────────────────────────
	const matching = useMemo(() => map.tasks.filter((task) => taskMatches(task, { query, state, attentionOnly })), [map.tasks, query, state, attentionOnly]);
	const agents = useMemo(() => agentRows(matching, map), [matching, map]);
	const rows = useMemo<ITaskRow[]>(() => (viewMode === 'all' ? matching.map((task) => toTaskRow(task, map, now, false)) : []), [viewMode, matching, map, now]);

	/** Open or close one agent of the "By agent" view. */
	const toggleAgent = useCallback((address: string) => {
		setExpanded((current) => {
			const next = new Set(current);
			if (next.has(address)) next.delete(address);
			else next.add(address);
			return next;
		});
	}, []);

	/** "Show all N tasks of this agent": the flat view, filtered to that agent's address. */
	const showAllOf = useCallback((agent: IAgentRow) => {
		setQuery(agent.address);
		setViewMode('all');
	}, []);

	/** Clear every filter. */
	const clearFilter = (): void => {
		setQuery('');
		setState('');
		setAttentionOnly(false);
	};

	const summary = <span style={styles.headerCount}>{`${plural(matching.length, 'task')} in ${plural(agents.length, 'agent')}`}</span>;

	// ── Empty: the map refused, no snapshot yet, no tasks, or nothing matches ──
	const emptyReason = tasksEmptyReason(map, mapError, matching.length);
	let empty: React.ReactNode = null;
	if (emptyReason === 'unavailable') {
		empty = <EmptyState title="The engine map is not available" description={mapError ?? undefined} />;
	} else if (emptyReason === 'waiting') {
		empty = <EmptyState title="Waiting for the engine map" description="The server sends every task once this monitor subscribes." />;
	} else if (emptyReason === 'none') {
		empty = <EmptyState title="No tasks" description="No task is running on this server right now." />;
	} else if (emptyReason === 'nomatch') {
		empty = (
			<EmptyState
				title="No task matches the filter"
				description="Change the text or the state, or clear the filter."
				action={
					<Button variant="secondary" small onClick={clearFilter}>
						Clear filter
					</Button>
				}
			/>
		);
	}

	return (
		<div style={styles.page}>
			{/* ── Tools: view switch, text filter, state selector ─────────── */}
			<div style={styles.tools}>
				<ToggleGroup<TasksView> aria-label="View" options={VIEW_OPTIONS} value={viewMode} onChange={setViewMode} />
				<div style={styles.query}>
					<InputField type="search" placeholder="Filter by agent, caller, org or rung" aria-label="Filter tasks" value={query} onChange={(event) => setQuery(event.target.value)} />
				</div>
				<div style={styles.state}>
					<SelectMenu aria-label="State" placeholder="Any state" value={state ? <StateTag state={state} /> : undefined} options={[{ id: ANY_STATE, label: 'Any state', selected: state === '' }, ...TASK_CELL_STATES.map((option) => ({ id: option, label: <StateTag state={option} />, selected: state === option }))]} onSelect={(id) => setState(id === ANY_STATE ? '' : (id as TaskCellState))} />
				</div>
				{attentionOnly && <Chip label="Needs attention" onRemove={() => setAttentionOnly(false)} />}
			</div>

			{/* ── Tasks ──────────────────────────────────────────────────────
			    Empty: a card with the reason. "All tasks": the grid IS the
			    card (LOCAL rows, re-derived on each map change and clock
			    tick, applied silently). "By agent": a card holding the agent
			    table, each open agent listing its tasks in the same grid. */}
			{empty != null ? (
				<Card header="All Tasks" headerActions={summary}>
					<div style={styles.empty}>{empty}</div>
				</Card>
			) : viewMode === 'all' ? (
				<Card noBodyPadding>
					<CardDataGrid<ITaskRow> title="All Tasks" actions={summary} columns={columns} data={rows} tableId="server-task-controls" emptyTitle="No tasks" onRowClick={(row) => pick({ type: 'task', id: row.id })} />
				</Card>
			) : (
				<Card header="All Tasks" headerActions={summary} noBodyPadding>
					<AgentTable agents={agents} view={map} now={now} expanded={expanded} onToggle={toggleAgent} columns={agentColumns} onPick={pick} onShowAll={showAllOf} />
				</Card>
			)}
		</div>
	);
};
