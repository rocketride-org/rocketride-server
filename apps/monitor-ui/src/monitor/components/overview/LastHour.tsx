// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LAST HOUR — activity per minute, then the latest events
// =============================================================================

import React, { useId } from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, StatusBadge, commonStyles, formatTime } from 'shell';
import type { StatusVariant } from 'shell';
import { plural } from '../../engineMap/model';
import type { IEngineMapView, NavigateHandler } from '../../engineMap/model';
import { EngineLink } from '../../engineMap/visuals';
import type { PickHandler } from '../../engineMap/visuals';
import type { ActivityEvent } from '../../types';
import { getEventDisplay } from '../ActivityPanel';
import type { EventTone, IEventDisplay } from '../ActivityPanel';

// =============================================================================
// CONSTANTS AND STYLES
// =============================================================================

/** Minutes charted. */
const MINUTES = 60;

/** The chart's own coordinates (stretched to its box): one bar per minute. */
const BAR_W = 10;
const CHART_W = MINUTES * BAR_W;
const CHART_H = 64;
const BASE_Y = 62;

/** The latest events listed. */
const LATEST = 6;

/** The badge each event tone is drawn with (as the Activity page draws it). */
const TONE_BADGE: Record<EventTone, StatusVariant> = {
	connection: 'success',
	task: 'info',
	warning: 'warning',
	system: 'muted',
};

const BAR_COLOR = 'var(--rr-text-disabled)';
const NOW_COLOR = 'var(--rr-border-focus)';
const WARN_COLOR = 'var(--rr-color-warning)';

const styles = {
	key: {
		...commonStyles.textMuted,
		display: 'inline-flex',
		alignItems: 'center',
		gap: 12,
		fontWeight: 400,
	} as CSSProperties,
	keyItem: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: 5,
	} as CSSProperties,
	swatch: (warn: boolean): CSSProperties => ({
		display: 'inline-block',
		width: 10,
		height: 10,
		borderRadius: 1,
		background: warn ? `repeating-linear-gradient(45deg, ${WARN_COLOR} 0 2px, color-mix(in srgb, ${WARN_COLOR} 30%, transparent) 2px 4px)` : BAR_COLOR,
	}),
	chart: {
		display: 'block',
		width: '100%',
		height: CHART_H,
	} as CSSProperties,
	axis: {
		display: 'flex',
		justifyContent: 'space-between',
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		margin: '2px 0 10px',
	} as CSSProperties,
	event: {
		display: 'grid',
		gridTemplateColumns: 'max-content max-content minmax(0, 1fr) max-content',
		gap: 10,
		alignItems: 'center',
		borderTop: '1px solid var(--rr-border)',
		padding: '5px 0',
		fontSize: 12,
	} as CSSProperties,
	time: {
		...commonStyles.fontMono,
		color: 'var(--rr-text-secondary)',
		fontVariantNumeric: 'tabular-nums',
	} as CSSProperties,
	message: {
		...commonStyles.textEllipsis,
		minWidth: 0,
	} as CSSProperties,
};

// =============================================================================
// HELPERS
// =============================================================================

/** One event, displayed, with a key for React and what it names. */
interface IEventRow {
	/** Unique among the rows. */
	key: string;
	/** Its display fields. */
	display: IEventDisplay;
	/** The task it names (map events only). */
	controlId?: string;
	/** The engine it names (map events only). */
	engineId?: string;
}

/**
 * Display every event and give each a key: a map event has its own id; any
 * other is keyed by what it says and when, with a counter on repeats.
 *
 * @param events - The events, newest first.
 * @returns The rows.
 */
function eventRows(events: readonly ActivityEvent[]): IEventRow[] {
	const seen = new Map<string, number>();
	return events.map((event) => {
		const display = getEventDisplay(event);
		const base = event.source === 'map' ? event.body.id : `${event.source}:${display.timestamp}:${display.label}:${display.message}`;
		const repeat = seen.get(base) ?? 0;
		seen.set(base, repeat + 1);
		return {
			key: repeat === 0 ? base : `${base}#${repeat}`,
			display,
			controlId: event.source === 'map' ? event.body.controlId : undefined,
			engineId: event.source === 'map' ? event.body.engineId : undefined,
		};
	});
}

/**
 * A clock time to the minute.
 *
 * @param ms - Epoch ms.
 * @returns "14:29".
 */
function minuteText(ms: number): string {
	return new Date(ms).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link LastHour}. */
export interface ILastHourProps {
	/** Activity, newest first. */
	events: readonly ActivityEvent[];
	/** The map view: an event's task or engine is offered only while it is on the map. */
	view: IEngineMapView;
	/** Open a task or an engine. */
	onPick: PickHandler;
	/** Switch page. */
	onNavigate: NavigateHandler;
}

/**
 * Events per minute over the last hour (warnings hatched on top), then the
 * latest six with a way to open the task or engine a map event names.
 *
 * @param props - {@link ILastHourProps}.
 */
export const LastHour: React.FC<ILastHourProps> = ({ events, view, onPick, onNavigate }) => {
	const hatchId = `ov-hatch-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
	const rows = eventRows(events);

	// One bin per minute, oldest first; bin 59 is the current minute
	const now = Date.now();
	const nowMinute = Math.floor(now / 60000);
	const bins = Array.from({ length: MINUTES }, (_unused, i) => ({ minute: nowMinute - (MINUTES - 1 - i), rows: [] as IEventRow[] }));
	for (const row of rows) {
		const minute = Math.floor(row.display.timestamp / 60000);
		const slot = MINUTES - 1 - (nowMinute - minute);
		if (slot >= 0 && slot < MINUTES) bins[slot].rows.push(row);
	}
	const inHour = bins.reduce((sum, bin) => sum + bin.rows.length, 0);
	const warnings = bins.reduce((sum, bin) => sum + bin.rows.filter((row) => row.display.tone === 'warning').length, 0);
	const unit = (BASE_Y - 6) / Math.max(3, ...bins.map((bin) => bin.rows.length));

	const actions = (
		<span style={styles.key}>
			<span style={styles.keyItem}>
				<span style={styles.swatch(false)} aria-hidden />
				events
			</span>
			<span style={styles.keyItem}>
				<span style={styles.swatch(true)} aria-hidden />
				warnings ({warnings})
			</span>
			<Button variant="ghost" small onClick={() => onNavigate('activity')}>
				Activity
			</Button>
		</span>
	);

	return (
		<Card header="Last hour" headerActions={actions}>
			{/* Raw SVG: the shell has no bar chart */}
			<svg style={styles.chart} viewBox={`0 0 ${CHART_W} ${CHART_H}`} preserveAspectRatio="none" role="img" aria-label={`Events per minute, last hour: ${plural(inHour, 'event')}, ${plural(warnings, 'warning')}`}>
				<defs>
					<pattern id={hatchId} width={5} height={5} patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
						<rect width={5} height={5} fill={WARN_COLOR} opacity={0.3} />
						<line x1={1} y1={0} x2={1} y2={5} stroke={WARN_COLOR} strokeWidth={2.2} />
					</pattern>
				</defs>
				<line x1={0} y1={BASE_Y + 0.5} x2={CHART_W} y2={BASE_Y + 0.5} stroke="var(--rr-border)" strokeWidth={1} />
				{bins.map((bin, i) => {
					const warn = bin.rows.filter((row) => row.display.tone === 'warning').length;
					const rest = bin.rows.length - warn;
					const x = i * BAR_W + 1.5;
					const lines = bin.rows.slice(0, 5).map((row) => `${row.display.label}${row.display.tone === 'warning' ? ' (warning)' : ''}: ${row.display.message.length > 64 ? `${row.display.message.slice(0, 63)}…` : row.display.message}`);
					const tip = [`${minuteText(bin.minute * 60000)}: ${plural(bin.rows.length, 'event')}`, ...lines, ...(bin.rows.length > 5 ? [`and ${bin.rows.length - 5} more`] : [])].join('\n');
					return (
						<g key={`m${bin.minute}`}>
							{warn > 0 && <rect x={x} y={BASE_Y - warn * unit} width={BAR_W - 3} height={warn * unit} fill={`url(#${hatchId})`} />}
							{rest > 0 && <rect x={x} y={BASE_Y - bin.rows.length * unit} width={BAR_W - 3} height={Math.max(0, rest * unit - (warn > 0 ? 1 : 0))} fill={i === MINUTES - 1 ? NOW_COLOR : BAR_COLOR} />}
							<rect x={i * BAR_W} y={0} width={BAR_W} height={BASE_Y} fill="transparent">
								<title>{tip}</title>
							</rect>
						</g>
					);
				})}
			</svg>
			<div style={styles.axis}>
				<span>{minuteText((nowMinute - (MINUTES - 1)) * 60000)}</span>
				<span>{minuteText((nowMinute - MINUTES / 2) * 60000)}</span>
				<span>now</span>
			</div>

			{rows.length === 0 ? (
				<div style={commonStyles.textMuted}>No activity yet.</div>
			) : (
				rows.slice(0, LATEST).map((row) => {
					const task = row.controlId ? view.taskById[row.controlId] : undefined;
					const engine = row.engineId ? view.engineById[row.engineId] : undefined;
					return (
						<div key={row.key} style={styles.event}>
							{/* formatTime takes Unix seconds; timestamps arrive as epoch ms */}
							<span style={styles.time}>{formatTime(row.display.timestamp / 1000)}</span>
							<StatusBadge variant={TONE_BADGE[row.display.tone]}>{row.display.label}</StatusBadge>
							<span style={styles.message} title={row.display.message}>
								{row.display.message}
							</span>
							<span>
								{task ? (
									<Button variant="ghost" mini ariaLabel={`Open task ${task.control.name}`} onClick={() => onPick({ type: 'task', id: task.control.controlId })}>
										task
									</Button>
								) : engine ? (
									<EngineLink engine={engine.engine} onPick={onPick} />
								) : null}
							</span>
						</div>
					);
				})
			)}
		</Card>
	);
};
