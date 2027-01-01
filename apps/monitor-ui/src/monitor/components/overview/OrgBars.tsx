// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TASKS BY ORG — one bar per org; the filled part is the tasks with pipes open
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { Chip, commonStyles } from 'shell';
import { inFlightOf, orgLabel, plural } from '../../engineMap/model';
import type { IEngineMapView, ITaskView, NavigateHandler } from '../../engineMap/model';

// =============================================================================
// CONSTANTS AND STYLES
// =============================================================================

/** Orgs drawn at most; the rest are counted. */
const MAX_ORGS = 6;

/** Longest org name drawn in full. */
const MAX_NAME = 22;

const styles = {
	head: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: '2px 12px',
		alignItems: 'baseline',
		marginBottom: 8,
	} as CSSProperties,
	title: {
		fontWeight: 600,
	} as CSSProperties,
	rows: {
		display: 'grid',
		gridTemplateColumns: 'max-content minmax(80px, 1fr) max-content',
		gap: '4px 10px',
		alignItems: 'center',
		minWidth: 260,
	} as CSSProperties,
	name: {
		justifySelf: 'start',
	} as CSSProperties,
	track: {
		display: 'block',
	} as CSSProperties,
	bar: (percent: number): CSSProperties => ({
		display: 'block',
		boxSizing: 'border-box',
		width: `${percent}%`,
		height: 11,
		border: '1.5px solid var(--rr-color-success)',
		borderRadius: 2,
		overflow: 'hidden',
	}),
	fill: (percent: number): CSSProperties => ({
		display: 'block',
		width: `${percent}%`,
		height: '100%',
		background: 'var(--rr-color-success)',
	}),
	count: {
		...commonStyles.textMuted,
		whiteSpace: 'nowrap',
		fontVariantNumeric: 'tabular-nums',
	} as CSSProperties,
	more: {
		...commonStyles.textMuted,
		gridColumn: '1 / -1',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link OrgBars}. */
export interface IOrgBarsProps {
	/** The map view (ready). */
	view: IEngineMapView;
	/** Switch page with a filter. */
	onNavigate: NavigateHandler;
}

/**
 * Tasks by org, most first: each bar's length is the org's tasks against the
 * busiest org's, and its filled part the share with pipes open; the numbers
 * are written beside it.
 *
 * @param props - {@link IOrgBarsProps}.
 */
export const OrgBars: React.FC<IOrgBarsProps> = ({ view, onNavigate }) => {
	// Tasks by org, keyed by the label a page shows (the Tasks filter matches it)
	const byOrg = new Map<string, ITaskView[]>();
	for (const task of view.tasks) {
		const label = orgLabel(task.control);
		const list = byOrg.get(label);
		if (list) list.push(task);
		else byOrg.set(label, [task]);
	}
	const rows = [...byOrg.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
	const most = Math.max(1, rows[0]?.[1].length ?? 0);

	return (
		<div>
			<div style={styles.head}>
				<span style={styles.title}>Tasks by org</span>
				<span style={commonStyles.textMuted}>filled: with pipes open</span>
			</div>
			{rows.length === 0 ? (
				<div style={commonStyles.textMuted}>No tasks.</div>
			) : (
				<div style={styles.rows}>
					{rows.slice(0, MAX_ORGS).map(([org, tasks]) => {
						const busy = tasks.filter((task) => inFlightOf(task.control) > 0).length;
						const name = org.length > MAX_NAME ? `${org.slice(0, MAX_NAME - 1)}…` : org;
						return (
							<React.Fragment key={org}>
								<span style={styles.name}>
									<Chip label={name} onClick={() => onNavigate('tasks', org === '-' ? {} : { query: org })} />
								</span>
								<span style={styles.track} title={`${plural(tasks.length, 'task')}, ${busy} with pipes open`}>
									{/* Raw spans: the shell has no bar chart; the bar is the org's tasks, the fill those with pipes open */}
									<span style={styles.bar(Math.max(4, (tasks.length / most) * 100))}>
										<span style={styles.fill((busy / tasks.length) * 100)} />
									</span>
								</span>
								<span style={styles.count}>
									{tasks.length} {'·'} {busy} busy
								</span>
							</React.Fragment>
						);
					})}
					{rows.length > MAX_ORGS && <div style={styles.more}>{plural(rows.length - MAX_ORGS, 'more org')}</div>}
				</div>
			)}
		</div>
	);
};
