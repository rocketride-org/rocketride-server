// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// AGENT TABLE — the Tasks page's "By agent" view
// =============================================================================
//
// One row per agent (pipeline address): its tasks, the pipes they hold open,
// how many need attention, the engines they are on, completions and rungs. A
// row opens to list that agent's tasks in the shell grid, with the columns of
// the "All tasks" view, capped at a dozen with a way on to all of them.
// =============================================================================

import React, { useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { BxChevronDown, BxChevronRight, Button, DataGrid, commonStyles, formatNumber } from 'shell';
import type { GridColumnDefinition } from 'shell';
import type { IEngineMapView } from '../../engineMap/model';
import { EngineLink, Mono } from '../../engineMap/visuals';
import type { PickHandler } from '../../engineMap/visuals';
import { toTaskRow } from './taskRows';
import type { IAgentRow, ITaskRow } from './taskRows';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Tasks listed under an open agent before "Show all N tasks of this agent". */
export const AGENT_TASKS_SHOWN = 12;

/** Agents listed at first, and how many more each "Show more" adds. */
const AGENTS_PAGE = 25;

/** Engines linked in an agent's Engines cell before "+N". */
const AGENT_ENGINES_SHOWN = 2;

/** The agent columns: header, width, and whether the value is a count (right-aligned). */
const AGENT_COLUMNS: { id: string; label: string; width: string; count?: boolean }[] = [
	{ id: 'agent', label: 'Agent', width: '28%' },
	{ id: 'source', label: 'Source', width: '12%' },
	{ id: 'tasks', label: 'Tasks', width: '7%', count: true },
	{ id: 'pipes', label: 'Pipes open', width: '9%', count: true },
	{ id: 'attention', label: 'Need attention', width: '10%', count: true },
	{ id: 'engines', label: 'Engines', width: '16%' },
	{ id: 'completions', label: 'Completions', width: '9%', count: true },
	{ id: 'rungs', label: 'Rung', width: '9%' },
];

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// Fixed layout: the open row's grid takes the table's width instead of widening it.
	table: {
		width: '100%',
		borderCollapse: 'collapse',
		tableLayout: 'fixed',
	} as CSSProperties,

	/**
	 * A header cell.
	 *
	 * @param count - Right-aligned for a count.
	 */
	th: (count: boolean): CSSProperties => ({
		...commonStyles.tableHeader,
		textAlign: count ? 'right' : 'left',
	}),

	/**
	 * A body cell.
	 *
	 * @param count - Right-aligned, tabular figures for a count.
	 */
	td: (count: boolean): CSSProperties => ({
		...commonStyles.tableCell,
		textAlign: count ? 'right' : 'left',
		fontVariantNumeric: count ? 'tabular-nums' : undefined,
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	}),

	// An agent row: the whole row opens it.
	row: {
		cursor: 'pointer',
	} as CSSProperties,

	// The address under the agent's name.
	under: {
		marginTop: 2,
		paddingLeft: 16,
		color: 'var(--rr-text-disabled)',
		whiteSpace: 'nowrap',
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	} as CSSProperties,

	// The open agent's task list, set in under the row.
	openCell: {
		padding: '0 0 8px 24px',
		borderBottom: '1px solid var(--rr-border)',
	} as CSSProperties,

	// Engines of one agent, side by side.
	engines: {
		display: 'inline-flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: 4,
	} as CSSProperties,

	// A count that needs attention: tinted, and the number says it.
	attention: {
		color: 'var(--rr-color-warning)',
		fontWeight: 600,
	} as CSSProperties,

	// The line under a list: a count and the action that goes on.
	more: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
		padding: '8px 14px',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for the {@link AgentTable} component. */
export interface IAgentTableProps {
	/** The agents with at least one matching task, most tasks first. */
	agents: IAgentRow[];
	/** The engine map view (engines by id, for the task rows). */
	view: IEngineMapView;
	/** Unix time, seconds (elapsed and idle). */
	now: number;
	/** The addresses of the open agents. */
	expanded: ReadonlySet<string>;
	/** Open or close an agent. */
	onToggle: (address: string) => void;
	/** The task grid's columns, built for the rows inside an agent. */
	columns: GridColumnDefinition[];
	/** Open a task or an engine in the detail pane. */
	onPick: PickHandler;
	/** Switch to "All tasks", filtered to this agent. */
	onShowAll: (agent: IAgentRow) => void;
}

/**
 * The "By agent" view: one row per agent, each opening to its tasks.
 *
 * @param props - {@link IAgentTableProps}.
 * @returns The table, and a "Show more agents" line when some are not listed.
 */
export const AgentTable: React.FC<IAgentTableProps> = ({ agents, view, now, expanded, onToggle, columns, onPick, onShowAll }) => {
	const [limit, setLimit] = useState(AGENTS_PAGE);
	const shown = agents.slice(0, limit);

	// The rows of each open agent (only those: a closed agent of 200 tasks costs nothing)
	const openRows = useMemo(() => {
		const rows: Record<string, ITaskRow[]> = {};
		for (const agent of agents) {
			if (expanded.has(agent.address)) rows[agent.address] = agent.tasks.slice(0, AGENT_TASKS_SHOWN).map((task) => toTaskRow(task, view, now, true));
		}
		return rows;
	}, [agents, expanded, view, now]);

	return (
		<>
			{/* Raw table: the shell DataGrid has no expandable rows (its row-grouping and data-tree modules are not registered) */}
			<table style={styles.table}>
				<colgroup>
					{AGENT_COLUMNS.map((column) => (
						<col key={column.id} style={{ width: column.width }} />
					))}
				</colgroup>
				<thead>
					<tr>
						{AGENT_COLUMNS.map((column) => (
							<th key={column.id} style={styles.th(Boolean(column.count))}>
								{column.label}
							</th>
						))}
					</tr>
				</thead>
				<tbody>
					{shown.map((agent) => {
						const open = expanded.has(agent.address);
						const bodyId = `agent-tasks-${agent.address}`;
						const hidden = agent.engines.length - AGENT_ENGINES_SHOWN;
						return (
							<React.Fragment key={agent.address}>
								<tr style={styles.row} onClick={() => onToggle(agent.address)}>
									<td style={styles.td(false)}>
										<Button
											variant="ghost"
											small
											ariaExpanded={open}
											aria-controls={open ? bodyId : undefined}
											title={agent.address}
											onClick={(event) => {
												// The row toggles too: one toggle per click
												event.stopPropagation();
												onToggle(agent.address);
											}}
										>
											{open ? <BxChevronDown size={14} /> : <BxChevronRight size={14} />}
											{agent.name}
										</Button>
										<div style={styles.under}>
											<Mono>{agent.address}</Mono>
										</div>
									</td>
									<td style={styles.td(false)}>{agent.source}</td>
									<td style={styles.td(true)}>{formatNumber(agent.tasks.length)}</td>
									<td style={styles.td(true)}>{formatNumber(agent.pipes)}</td>
									<td style={styles.td(true)}>
										{agent.attention > 0 ? (
											<span style={styles.attention} title="Failing, or draining or releasing for too long">
												{formatNumber(agent.attention)}
											</span>
										) : (
											<span style={commonStyles.textMuted}>0</span>
										)}
									</td>
									<td style={styles.td(false)}>
										{agent.engines.length === 0 ? (
											<span style={commonStyles.textMuted}>none</span>
										) : (
											<span style={styles.engines}>
												{agent.engines.slice(0, AGENT_ENGINES_SHOWN).map((engine) => (
													<EngineLink key={engine.id} engine={engine} onPick={onPick} />
												))}
												{hidden > 0 && <span style={commonStyles.textMuted}>+{hidden}</span>}
											</span>
										)}
									</td>
									<td style={styles.td(true)}>{formatNumber(agent.completions)}</td>
									<td style={styles.td(false)}>
										<Mono>{agent.rungs}</Mono>
									</td>
								</tr>
								{open && (
									<tr id={bodyId}>
										<td colSpan={AGENT_COLUMNS.length} style={styles.openCell}>
											<DataGrid<ITaskRow> columns={columns} data={openRows[agent.address] ?? []} paginate={false} noSearch noExport emptyTitle="No tasks" onRowClick={(row) => onPick({ type: 'task', id: row.id })} />
											{agent.tasks.length > AGENT_TASKS_SHOWN && (
												<div style={styles.more}>
													<span style={commonStyles.textMuted}>
														{AGENT_TASKS_SHOWN} of {formatNumber(agent.tasks.length)} shown
													</span>
													<Button variant="secondary" small onClick={() => onShowAll(agent)}>
														Show all {formatNumber(agent.tasks.length)} tasks of this agent
													</Button>
												</div>
											)}
										</td>
									</tr>
								)}
							</React.Fragment>
						);
					})}
				</tbody>
			</table>
			{agents.length > shown.length && (
				<div style={styles.more}>
					<span style={commonStyles.textMuted}>
						{shown.length} of {formatNumber(agents.length)} agents
					</span>
					<Button variant="secondary" small onClick={() => setLimit((current) => current + AGENTS_PAGE)}>
						Show {Math.min(AGENTS_PAGE, agents.length - shown.length)} more agents
					</Button>
				</div>
			)}
		</>
	);
};
