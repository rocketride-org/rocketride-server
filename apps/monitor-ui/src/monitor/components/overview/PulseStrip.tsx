// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PULSE STRIP — the verdict and five live numbers, each with its recent line
// =============================================================================
//
// The verdict is the model's (`view.verdict`), never re-judged here. The five
// numbers are read live from the props; their lines come from the samples the
// browser keeps (history.ts), so a line appears once two samples exist.
// =============================================================================

import React, { useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, StatusDot, commonStyles, formatNumber, formatTime, formatUptime } from 'shell';
import { plural } from '../../engineMap/model';
import type { IEngineMapView, IVerdict, NavigateHandler } from '../../engineMap/model';
import type { DashboardResponse } from '../../types';
import { ENGINE_COLOR } from './common';
import { completionRate, seriesOf } from './history';
import type { IOverviewSample, ISeriesPoint } from './history';
import { Sparkline } from './Sparkline';

// =============================================================================
// STYLES
// =============================================================================

const VERDICT_COLOR: Record<IVerdict['level'], string> = {
	healthy: 'var(--rr-color-success)',
	attention: 'var(--rr-color-warning)',
	problem: 'var(--rr-color-error)',
};

const VERDICT_TITLE: Record<IVerdict['level'], string> = {
	healthy: 'Healthy',
	attention: 'Attention',
	problem: 'Problem',
};

const styles = {
	live: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: '4px 10px',
		marginBottom: 12,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	liveStrong: {
		color: 'var(--rr-text-primary)',
		fontWeight: 600,
	} as CSSProperties,
	liveRefresh: {
		marginLeft: 'auto',
	} as CSSProperties,
	mono: {
		...commonStyles.fontMono,
		fontVariantNumeric: 'tabular-nums',
	} as CSSProperties,
	strip: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 12,
		marginBottom: 16,
	} as CSSProperties,
	verdictSlot: {
		flex: '2 1 340px',
		minWidth: 0,
		display: 'grid',
	} as CSSProperties,
	kpiSlot: {
		flex: '1 1 150px',
		minWidth: 0,
		display: 'grid',
	} as CSSProperties,
	verdict: {
		display: 'flex',
		gap: 14,
		alignItems: 'center',
	} as CSSProperties,
	verdictIcon: (color: string): CSSProperties => ({
		flex: '0 0 40px',
		width: 40,
		height: 40,
		fill: 'none',
		stroke: color,
		strokeWidth: 3,
		strokeLinecap: 'round',
		strokeLinejoin: 'round',
	}),
	verdictTitle: (color: string): CSSProperties => ({
		fontSize: 22,
		fontWeight: 700,
		lineHeight: 1.2,
		color,
	}),
	verdictLine: {
		marginTop: 2,
		fontSize: 13,
	} as CSSProperties,
	verdictMuted: {
		...commonStyles.textMuted,
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: '4px 8px',
		marginTop: 4,
	} as CSSProperties,
	kpiLabel: {
		...commonStyles.labelUppercase,
		display: 'block',
	} as CSSProperties,
	kpiValueRow: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'baseline',
		gap: '0 8px',
	} as CSSProperties,
	kpiValue: {
		fontSize: 22,
		fontWeight: 700,
		lineHeight: 1.3,
		fontVariantNumeric: 'tabular-nums',
	} as CSSProperties,
	kpiUnit: {
		fontSize: 12,
		fontWeight: 400,
		color: 'var(--rr-text-secondary)',
		marginLeft: 3,
	} as CSSProperties,
	kpiDelta: {
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'nowrap',
	} as CSSProperties,
	kpiSub: {
		...commonStyles.textMuted,
		...commonStyles.textEllipsis,
		display: 'block',
	} as CSSProperties,
	kpiNoLine: {
		display: 'block',
		height: 34,
	} as CSSProperties,
};

// =============================================================================
// LIVE LINE — uptime, ticking
// =============================================================================

/** Props for {@link LiveLine}. */
export interface ILiveLineProps {
	/** Seconds since the server started, as the last snapshot said. */
	uptime: number;
	/** Manual refresh of the snapshot. */
	onRefresh?: () => void;
}

/**
 * "Live", the server's uptime (counted on locally between snapshots) and when
 * it started, with a refresh button when the host offers one.
 *
 * @param props - {@link ILiveLineProps}.
 */
export const LiveLine: React.FC<ILiveLineProps> = ({ uptime, onRefresh }) => {
	// The snapshot's uptime and the moment it arrived; a local second tick counts on from it (no request)
	const base = useMemo(() => ({ uptime, at: Date.now() }), [uptime]);
	const [now, setNow] = useState(() => Date.now());
	useEffect(() => {
		const timer = setInterval(() => setNow(Date.now()), 1000);
		return () => clearInterval(timer);
	}, []);
	const upNow = base.uptime + Math.max(0, (now - base.at) / 1000);

	return (
		<div style={styles.live}>
			<StatusDot variant="success" />
			<span style={styles.liveStrong}>Live</span>
			<span>
				up <span style={styles.mono}>{formatUptime(upNow)}</span>
			</span>
			<span>since {formatTime(base.at / 1000 - base.uptime)}</span>
			{onRefresh && (
				<span style={styles.liveRefresh}>
					<Button variant="ghost" small onClick={() => onRefresh()}>
						Refresh
					</Button>
				</span>
			)}
		</div>
	);
};

// =============================================================================
// HELPERS
// =============================================================================

/** One of the five numbers. */
interface IKpi {
	/** Stable key. */
	id: string;
	/** Its label. */
	label: string;
	/** The value now, formatted; '-' when it cannot be seen. */
	value: string;
	/** Its unit, drawn small. */
	unit?: string;
	/** Its recent history. */
	points: ISeriesPoint[];
	/** Formats a value of the history (for the change and the range). */
	format: (value: number) => string;
	/** The line's colour. */
	color: string;
	/** The line under it. */
	sub: string;
	/** Where a click goes. */
	onClick: () => void;
}

/**
 * The change across a series, in words: "+17 in 12 min", "flat in 3 min".
 *
 * @param points - The series.
 * @param format - Formats a value.
 * @returns The words, or null with fewer than two points.
 */
function changeText(points: readonly ISeriesPoint[], format: (value: number) => string): string | null {
	if (points.length < 2) return null;
	const first = points[0];
	const last = points[points.length - 1];
	const minutes = Math.max(1, Math.round((last.at - first.at) / 60000));
	const delta = last.value - first.value;
	const size = format(Math.abs(delta));
	const flat = size === format(0);
	return `${flat ? 'flat' : `${delta > 0 ? '+' : '-'}${size}`} in ${minutes} min`;
}

/** CPU percent summed over engines, as cores. */
const asCores = (percent: number): string => (percent / 100).toFixed(1);

/** Memory in MB, as GB once it is at least a gigabyte. */
const asMemory = (mb: number): { value: string; unit: string } => (mb >= 1024 ? { value: (mb / 1024).toFixed(1), unit: 'GB' } : { value: String(Math.round(mb)), unit: 'MB' });

/** A per-minute rate: one decimal under ten, whole above. */
const asRate = (rate: number): string => (rate < 10 ? rate.toFixed(1) : String(Math.round(rate)));

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link PulseStrip}. */
export interface IPulseStripProps {
	/** The engine map view. */
	view: IEngineMapView;
	/** Why the engine map is not available, or null. */
	mapError: string | null;
	/** The dashboard snapshot (connections). */
	data: DashboardResponse;
	/** The sampled history. */
	samples: readonly IOverviewSample[];
	/** Switch page. */
	onNavigate: NavigateHandler;
}

/**
 * The verdict, then Pipes open, Completions per minute, CPU, Memory and
 * Connections, each a clickable card with its recent line.
 *
 * @param props - {@link IPulseStripProps}.
 */
export const PulseStrip: React.FC<IPulseStripProps> = ({ view, mapError, data, samples, onNavigate }) => {
	const ready = view.ready;

	// Engines whose figures the viewer is sent (a shared engine's go to operators only)
	const measured = view.engines.filter((engine) => engine.engine.cpuPercent != null && engine.engine.memoryMb != null);
	const cpuNow = measured.reduce((sum, engine) => sum + (engine.engine.cpuPercent ?? 0), 0);
	const memoryNow = measured.reduce((sum, engine) => sum + (engine.engine.memoryMb ?? 0), 0);
	const largest = measured.reduce((max, engine) => Math.max(max, engine.engine.memoryMb ?? 0), 0);
	const completedNow = view.tasks.reduce((sum, task) => sum + task.control.stats.completed, 0);
	const rate = completionRate(samples);
	const authenticated = data.connections.filter((connection) => connection.authenticated).length;
	const waiting = mapError ? 'engine map unavailable' : 'waiting for the engine map';
	const memoryShown = asMemory(memoryNow);

	const kpis: IKpi[] = [
		{
			id: 'pipes',
			label: 'Pipes open',
			value: ready ? String(view.pipes.length) : '-',
			points: seriesOf(samples, (sample) => sample.pipes),
			format: (value) => String(Math.round(value)),
			color: 'var(--rr-color-success)',
			sub: ready ? `for ${plural(view.busyTasks, 'task')} on ${plural(view.busyEngines, 'engine')}` : waiting,
			onClick: () => onNavigate('engines', { state: 'inflight' }),
		},
		{
			id: 'rate',
			label: 'Completions',
			value: ready && rate.length > 0 ? asRate(rate[rate.length - 1].value) : '-',
			unit: '/ min',
			points: rate,
			format: asRate,
			color: 'var(--rr-border-focus)',
			sub: ready ? (rate.length > 0 ? `${formatNumber(completedNow)} by the tasks shown` : 'measuring') : waiting,
			onClick: () => onNavigate('tasks', {}),
		},
		{
			id: 'cpu',
			label: 'CPU',
			value: ready && measured.length > 0 ? asCores(cpuNow) : '-',
			unit: 'cores',
			points: seriesOf(samples, (sample) => sample.cpu),
			format: asCores,
			color: ENGINE_COLOR,
			sub: !ready ? waiting : measured.length > 0 ? `across ${measured.length} of ${plural(view.engines.length, 'engine')}` : 'shared engine figures go to operators',
			onClick: () => onNavigate('engines', {}),
		},
		{
			id: 'memory',
			label: 'Memory',
			value: ready && measured.length > 0 ? memoryShown.value : '-',
			unit: measured.length > 0 ? memoryShown.unit : undefined,
			points: seriesOf(samples, (sample) => sample.memory),
			format: (mb) => {
				const shown = asMemory(mb);
				return `${shown.value} ${shown.unit}`;
			},
			color: 'var(--rr-border-focus)',
			sub: !ready ? waiting : measured.length > 0 ? `largest engine ${formatNumber(largest)} MB` : 'shared engine figures go to operators',
			onClick: () => onNavigate('engines', {}),
		},
		{
			id: 'connections',
			label: 'Connections',
			value: String(data.overview.totalConnections),
			points: seriesOf(samples, (sample) => sample.connections),
			format: (value) => String(Math.round(value)),
			color: 'var(--rr-color-success)',
			sub: `${authenticated} authenticated`,
			onClick: () => onNavigate('connections'),
		},
	];

	return (
		<div style={styles.strip}>
			<div style={styles.verdictSlot}>
				<Card>
					<Verdict view={view} mapError={mapError} onNavigate={onNavigate} />
				</Card>
			</div>
			{kpis.map((kpi) => {
				const change = changeText(kpi.points, kpi.format);
				const values = kpi.points.map((point) => point.value);
				const minutes = kpi.points.length > 1 ? Math.max(1, Math.round((kpi.points[kpi.points.length - 1].at - kpi.points[0].at) / 60000)) : 0;
				const range = values.length > 1 ? `${kpi.label}, last ${minutes} min, from ${kpi.format(Math.min(...values))} to ${kpi.format(Math.max(...values))}` : kpi.label;
				return (
					<div key={kpi.id} style={styles.kpiSlot}>
						<Card onClick={kpi.onClick}>
							<span style={styles.kpiLabel}>{kpi.label}</span>
							<span style={styles.kpiValueRow}>
								<span style={styles.kpiValue}>
									{kpi.value}
									{kpi.unit && kpi.value !== '-' && <span style={styles.kpiUnit}>{kpi.unit}</span>}
								</span>
								{change && <span style={styles.kpiDelta}>{change}</span>}
							</span>
							{kpi.points.length > 1 ? <Sparkline points={kpi.points} color={kpi.color} label={range} /> : <span style={styles.kpiNoLine} />}
							<span style={styles.kpiSub}>{kpi.sub}</span>
						</Card>
					</div>
				);
			})}
		</div>
	);
};

// =============================================================================
// VERDICT
// =============================================================================

/**
 * The verdict icon: a check in a circle, a warning triangle, or a cross in an
 * octagon, so the level reads by shape as well as by colour and word.
 *
 * @param props - The level.
 */
const VerdictIcon: React.FC<{ level: IVerdict['level'] }> = ({ level }) => (
	// Raw SVG: the shell has no verdict icon at this size
	<svg style={styles.verdictIcon(VERDICT_COLOR[level])} viewBox="0 0 40 40" aria-hidden>
		{level === 'healthy' && (
			<>
				<circle cx="20" cy="20" r="17" />
				<path d="M12.5 20.5l5 5 10-10.5" />
			</>
		)}
		{level === 'attention' && (
			<>
				<path d="M20 4.5 L37 34.5 H3 Z" />
				<path d="M20 15v9M20 29v.5" />
			</>
		)}
		{level === 'problem' && (
			<>
				<path d="M13 3.5h14l9.5 9.5v14L27 36.5H13L3.5 27V13Z" />
				<path d="M14 14l12 12M26 14L14 26" />
			</>
		)}
	</svg>
);

/**
 * The verdict: its word and reason (the model's), then what is running and
 * what needs a look.
 *
 * @param props - The view, any map error and the page switcher.
 */
const Verdict: React.FC<{ view: IEngineMapView; mapError: string | null; onNavigate: NavigateHandler }> = ({ view, mapError, onNavigate }) => {
	if (!view.ready) {
		return (
			<div style={styles.verdict}>
				<div>
					<div style={styles.verdictTitle('var(--rr-text-secondary)')}>{mapError ? 'No verdict' : 'Loading'}</div>
					<div style={styles.verdictLine}>{mapError ? 'The engine map is not available, so tasks and engines cannot be judged.' : 'Waiting for the engine map.'}</div>
				</div>
			</div>
		);
	}

	const { level, reason } = view.verdict;
	const attention = view.attention.length;
	const loose = view.loose.length;
	return (
		<div style={styles.verdict}>
			<VerdictIcon level={level} />
			<div>
				<div style={styles.verdictTitle(VERDICT_COLOR[level])}>{VERDICT_TITLE[level]}</div>
				<div style={styles.verdictLine}>{reason}</div>
				<div style={styles.verdictMuted}>
					<span>
						{plural(view.pipes.length, 'pipe')} open for {plural(view.busyTasks, 'task')} on {view.busyEngines} of {plural(view.engines.length, 'engine')}
					</span>
					{attention > 0 && (
						<Button variant="ghost" small onClick={() => onNavigate('engines', { attentionOnly: true })}>
							{`${plural(attention, 'task')} ${attention === 1 ? 'needs' : 'need'} attention`}
						</Button>
					)}
					<span>
						{plural(loose, 'task')} {loose === 1 ? 'holds' : 'hold'} no engine
					</span>
				</div>
			</div>
		</div>
	);
};
