// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * OverviewPanel — the Monitor Overview page: a picture of the running server.
 *
 * Top to bottom: the pulse (the model's verdict and five live numbers, each
 * with its recent line), where the load is (every task traced from its agent
 * to its engine to its state), every engine as one mark, tasks by org, what
 * needs attention grouped by why, and the last hour of activity. Every node,
 * mark, chip and cell that names a task, engine or agent opens it.
 *
 * Data arrives entirely by props (data-in, callbacks-out): the host owns the
 * dashboard snapshot, the activity feed and the engine map. The only timers
 * here are local: they sample the props for the sparklines and tick the
 * uptime, and never ask the server for anything.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { Banner, Card, commonStyles } from 'shell';
import type { IEngineMapView, NavigateHandler } from '../engineMap/model';
import type { PickHandler } from '../engineMap/visuals';
import type { IEngineMapData } from '../useEngineMap';
import type { ActivityEvent, DashboardResponse } from '../types';
import { AttentionCard } from './overview/AttentionCard';
import { CPU_FULL_SHADE, ENGINE_COLOR } from './overview/common';
import { EngineField } from './overview/EngineField';
import { useOverviewHistory } from './overview/history';
import type { IOverviewReading } from './overview/history';
import { LastHour } from './overview/LastHour';
import { LoadFlow } from './overview/LoadFlow';
import { OrgBars } from './overview/OrgBars';
import { LiveLine, PulseStrip } from './overview/PulseStrip';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	banner: {
		marginBottom: 12,
	} as CSSProperties,
	section: {
		marginBottom: 16,
	} as CSSProperties,
	key: {
		...commonStyles.textMuted,
		display: 'inline-flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		justifyContent: 'flex-end',
		gap: '4px 16px',
		fontWeight: 400,
	} as CSSProperties,
	ramp: {
		display: 'inline-block',
		width: 56,
		height: 9,
		margin: '0 6px',
		verticalAlign: -1,
		boxSizing: 'border-box',
		border: `1px solid ${ENGINE_COLOR}`,
		borderRadius: 2,
		background: `linear-gradient(90deg, color-mix(in srgb, ${ENGINE_COLOR} 18%, transparent), ${ENGINE_COLOR})`,
	} as CSSProperties,
	loading: {
		...commonStyles.textMuted,
		padding: 16,
	} as CSSProperties,
	foot: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: '14px 40px',
		padding: '12px 16px 16px',
		borderTop: '1px solid var(--rr-border)',
	} as CSSProperties,
	footWide: {
		flex: '2 1 420px',
		minWidth: 0,
	} as CSSProperties,
	footNarrow: {
		flex: '1 1 280px',
		minWidth: 0,
	} as CSSProperties,
	columns: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))',
		gap: 16,
		alignItems: 'start',
	} as CSSProperties,
};

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Read the pulse numbers off the current props, for the history sampler.
 *
 * @param view - The engine map view.
 * @param data - The dashboard snapshot.
 * @returns One reading; map numbers are null until the map arrived.
 */
function readPulse(view: IEngineMapView, data: DashboardResponse): IOverviewReading {
	const measured = view.engines.filter((engine) => engine.engine.cpuPercent != null && engine.engine.memoryMb != null);
	return {
		pipes: view.ready ? view.inFlight : null,
		completedByTask: view.ready ? Object.fromEntries(view.tasks.map((task) => [task.control.controlId, task.control.stats.completed])) : null,
		cpu: view.ready && measured.length > 0 ? measured.reduce((sum, engine) => sum + (engine.engine.cpuPercent ?? 0), 0) : null,
		memory: view.ready && measured.length > 0 ? measured.reduce((sum, engine) => sum + (engine.engine.memoryMb ?? 0), 0) : null,
		connections: data.overview.totalConnections,
	};
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for the {@link OverviewPanel} component. */
export interface IOverviewPanelProps {
	/** Dashboard snapshot: uptime, connection count. */
	data: DashboardResponse;
	/** Activity, newest first (server events merged with engine map changes). */
	events: ActivityEvent[];
	/** The engine map (from useEngineMap). */
	map: IEngineMapData;
	/** Open a task, engine, IGlobal set or connection in the detail pane. */
	onPick: PickHandler;
	/** Switch page, optionally with a filter (e.g. onNavigate('engines', { attentionOnly: true })). */
	onNavigate: NavigateHandler;
	/** Manual refresh of the dashboard snapshot. */
	onRefresh?: () => void;
}

/**
 * The Overview page body.
 *
 * @param props - {@link IOverviewPanelProps}.
 * @returns The overview page content.
 */
export const OverviewPanel: React.FC<IOverviewPanelProps> = ({ data, events, map, onPick, onNavigate, onRefresh }) => {
	const { view, error } = map;

	// The sparklines' history: sampled locally from these props, no request
	const samples = useOverviewHistory(() => readPulse(view, data));

	const flowKey = (
		<span style={styles.key}>
			<span>band width: tasks</span>
			<span>
				engine shade: CPU
				{/* Raw span: the shell has no colour-ramp legend */}
				<span style={styles.ramp} aria-hidden />0 to {CPU_FULL_SHADE}%+, outline only without a figure
			</span>
			<span>hover a node to trace it, click to open</span>
		</span>
	);

	return (
		<div>
			{error && (
				<div style={styles.banner}>
					<Banner variant="warning">{error}</Banner>
				</div>
			)}

			<LiveLine uptime={data.overview.serverUptime} onRefresh={onRefresh} />

			<PulseStrip view={view} mapError={error} data={data} samples={samples} onNavigate={onNavigate} />

			<div style={styles.section}>
				<Card header="Where the load is" headerActions={flowKey} noBodyPadding>
					{view.ready ? (
						<>
							<LoadFlow view={view} onPick={onPick} onNavigate={onNavigate} />
							<div style={styles.foot}>
								<div style={styles.footWide}>
									<EngineField view={view} onPick={onPick} />
								</div>
								<div style={styles.footNarrow}>
									<OrgBars view={view} onNavigate={onNavigate} />
								</div>
							</div>
						</>
					) : (
						<div style={styles.loading}>{error ? 'The engine map is not available.' : 'Loading the engine map...'}</div>
					)}
				</Card>
			</div>

			<div style={styles.columns}>
				<AttentionCard view={view} mapError={error} onPick={onPick} onNavigate={onNavigate} />
				<LastHour events={events} view={view} onPick={onPick} onNavigate={onNavigate} />
			</div>
		</div>
	);
};
