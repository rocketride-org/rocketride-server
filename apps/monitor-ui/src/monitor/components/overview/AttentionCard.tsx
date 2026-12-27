// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// NEEDS ATTENTION — the tasks that need a look, grouped by why
// =============================================================================
//
// Groups by the model's AttentionReason (failing, draining too long,
// releasing too long): which tasks need attention, and why, is decided once
// in engineMap/model.ts and only read here.
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, Chip, EmptyState, commonStyles } from 'shell';
import { ATTENTION_HELP, ATTENTION_LABEL, plural } from '../../engineMap/model';
import type { AttentionReason, IEngineMapView, IMonitorFilter, NavigateHandler, TaskCellState } from '../../engineMap/model';
import { TaskCell, cellBoxStyle } from '../../engineMap/visuals';
import type { PickHandler } from '../../engineMap/visuals';
import { enginesOfTasks, groupByAgent } from './common';

// =============================================================================
// CONSTANTS AND STYLES
// =============================================================================

/** The reasons, most pressing first. */
const REASONS: AttentionReason[] = ['failing', 'draining', 'releasing'];

/** The cell drawn beside each reason: the state of the same name. */
const REASON_CELL: Record<AttentionReason, TaskCellState> = {
	failing: 'failing',
	draining: 'draining',
	releasing: 'releasing',
};

/** Task cells drawn per group at most; the rest are counted. */
const MAX_CELLS = 48;

/** Agent chips per group at most. */
const MAX_AGENTS = 4;

const styles = {
	headCount: {
		...commonStyles.textMuted,
		display: 'inline-flex',
		alignItems: 'center',
		gap: 8,
		fontWeight: 400,
	} as CSSProperties,
	row: (last: boolean): CSSProperties => ({
		padding: '10px 0',
		borderBottom: last ? undefined : '1px solid var(--rr-border)',
	}),
	rowHead: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: '4px 8px',
	} as CSSProperties,
	rowLabel: {
		fontWeight: 600,
	} as CSSProperties,
	rowCount: {
		fontWeight: 700,
		fontSize: 15,
		fontVariantNumeric: 'tabular-nums',
	} as CSSProperties,
	rowAction: {
		marginLeft: 'auto',
	} as CSSProperties,
	rowBody: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: '6px 14px',
		marginTop: 6,
	} as CSSProperties,
	cells: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: 3,
		maxWidth: '100%',
	} as CSSProperties,
	chips: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: 6,
	} as CSSProperties,
	muted: {
		...commonStyles.textMuted,
		whiteSpace: 'nowrap',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link AttentionCard}. */
export interface IAttentionCardProps {
	/** The map view. */
	view: IEngineMapView;
	/** Why the engine map is not available, or null. */
	mapError: string | null;
	/** Open a task. */
	onPick: PickHandler;
	/** Switch page with a filter. */
	onNavigate: NavigateHandler;
}

/**
 * The tasks that need attention, one group per reason: what the reason
 * means, a cell per task, the agents they belong to and the engines they are
 * on, and a way to see them on the Engines page.
 *
 * @param props - {@link IAttentionCardProps}.
 */
export const AttentionCard: React.FC<IAttentionCardProps> = ({ view, mapError, onPick, onNavigate }) => {
	const count = view.attention.length;
	const groups = REASONS.map((reason) => ({ reason, tasks: view.attention.filter((task) => task.attention === reason) })).filter((group) => group.tasks.length > 0);

	const actions = view.ready ? (
		<span style={styles.headCount}>
			{count} of {plural(view.tasks.length, 'task')}
			{count > 0 && (
				<Button variant="ghost" small onClick={() => onNavigate('engines', { attentionOnly: true })}>
					All on Engines
				</Button>
			)}
		</span>
	) : undefined;

	return (
		<Card header="Needs attention" headerActions={actions}>
			{!view.ready ? (
				<div style={commonStyles.textMuted}>{mapError ? 'The engine map is not available.' : 'Waiting for the engine map.'}</div>
			) : groups.length === 0 ? (
				<EmptyState title="Nothing needs attention" description="No task is failing, and no drain or release has gone on too long." />
			) : (
				groups.map(({ reason, tasks }, index) => {
					// Show on Engines narrows to the state too when every task in the group shows it
					const filter: IMonitorFilter = tasks.every((task) => task.cell === REASON_CELL[reason]) ? { attentionOnly: true, state: REASON_CELL[reason] } : { attentionOnly: true };
					const agents = groupByAgent(tasks);
					const engines = enginesOfTasks(tasks, view).size;
					return (
						<div key={reason} style={styles.row(index === groups.length - 1)}>
							<div style={styles.rowHead}>
								<span style={cellBoxStyle(REASON_CELL[reason])} aria-hidden />
								<span style={styles.rowLabel}>{ATTENTION_LABEL[reason]}</span>
								<span style={styles.rowCount}>{tasks.length}</span>
								<span style={commonStyles.textMuted}>{ATTENTION_HELP[reason]}</span>
								<span style={styles.rowAction}>
									<Button variant="ghost" small onClick={() => onNavigate('engines', filter)}>
										Show on Engines
									</Button>
								</span>
							</div>
							<div style={styles.rowBody}>
								<span style={styles.cells}>
									{tasks.slice(0, MAX_CELLS).map((task) => (
										<TaskCell key={task.control.controlId} task={task} onPick={onPick} />
									))}
									{tasks.length > MAX_CELLS && <span style={styles.muted}>+{tasks.length - MAX_CELLS}</span>}
								</span>
								<span style={styles.chips}>
									{agents.slice(0, MAX_AGENTS).map((agent) => (
										<Chip key={agent.address} label={`${agent.name} ${agent.tasks.length}`} onClick={() => onNavigate('tasks', { query: agent.address })} />
									))}
									{agents.length > MAX_AGENTS && <span style={styles.muted}>+{plural(agents.length - MAX_AGENTS, 'agent')}</span>}
									<span style={styles.muted}>{engines > 0 ? `on ${plural(engines, 'engine')}` : 'holding no engine'}</span>
								</span>
							</div>
						</div>
					);
				})
			)}
		</Card>
	);
};
