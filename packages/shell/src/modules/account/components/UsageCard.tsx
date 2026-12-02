// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * UsageCard — the org's usage, by day or by month, on the Billing pane.
 *
 * By day answers one question: "who used N tokens on that day?". A date
 * picker (yesterday UTC to begin with, the newest complete day) picks the
 * day, and the grid lists one row per user, team, publication and app,
 * largest first with its requests; a toggle totals the day by user, team,
 * publication or app instead. Above it a chart draws
 * every day of the picked day's month; a bar picks its day. Daily detail is
 * kept for 180 days: an older day says so and points at By month.
 *
 * By month lists the last twelve months with the same groupings; monthly
 * totals are kept without limit.
 *
 * Every resource is shown in its own units: the grids carry a column per
 * resource used beside the tokens (minutes of video, minutes of audio),
 * and the chart draws one resource at a time, picked in its header when the
 * month used more than one. Minutes are never added to tokens.
 *
 * Both grids follow the DataGrid standard (the grid IS the card); the
 * toggles and the date picker ride the grid header as `actions`.
 */

import React, { useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import type { CellComponent } from 'tabulator-tables';
import { Card } from '../../../components/card/Card';
import { Banner } from '../../../components/banner/Banner';
import { Button } from '../../../components/button/Button';
import { InputField } from '../../../components/input-field/InputField';
import { ToggleGroup } from '../../../components/toggle-group/ToggleGroup';
import { CardDataGrid } from '../../../components/data-grid/CardDataGrid';
import { mutedEl } from '../../../components/data-grid/defaults';
import type { GridColumnDefinition } from '../../../components/data-grid/defaults';
import { DETAIL_DAYS, chartResource, dayBarText, dayBars, dayLabel, dayResources, daySummary, extraResources, formatCount, formatUnits, groupTitle, hasViaApp, isBeforeDetail, monthOfDay, oldestDetailDay, periodLabel, periodOfDay, resourceField, resourceTitle, shiftPeriod, usageGridRows, yesterdayUtc } from './billingReads';
import type { DayBar, IBillingReads, UsageDayReply, UsageDaysReply, UsageGridRow, UsageGroupBy, UsageMonthReply } from './billingReads';
import { useBillingRead } from './useBillingRead';
import { useUtcToday } from './useUtcToday';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The header's controls: period toggle, grouping toggle, date picker. */
	actions: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 8,
	} as CSSProperties,

	/** Width of the date picker in the grid header. */
	dayInput: {
		width: 150,
	} as CSSProperties,

	/** Inset for a Banner inside the edge-to-edge card. */
	banner: {
		padding: '12px 16px 0',
	} as CSSProperties,

	/** Row inside the detail-window Banner: the sentence, then its button. */
	bannerRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
	} as CSSProperties,

	/** The sentence of a Banner row. */
	bannerText: {
		flex: 1,
	} as CSSProperties,

	/** The day's summary sentence above the grid. */
	summary: {
		margin: 0,
		padding: '12px 16px 0',
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** Explanation under a grid. */
	note: {
		margin: 0,
		padding: '10px 16px 14px',
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The chart: one column per day of the month. */
	chart: {
		display: 'flex',
		alignItems: 'stretch',
		gap: 3,
		height: 120,
	} as CSSProperties,

	/**
	 * One day's column: a bar that picks the day.
	 *
	 * @param selected - Whether this is the day the grid shows.
	 */
	barButton: (selected: boolean): CSSProperties => ({
		flex: 1,
		minWidth: 0,
		display: 'flex',
		flexDirection: 'column',
		justifyContent: 'flex-end',
		padding: 0,
		border: 'none',
		borderBottom: `2px solid ${selected ? 'var(--rr-brand)' : 'var(--rr-border)'}`,
		background: selected ? 'var(--rr-bg-surface-alt)' : 'transparent',
		cursor: 'pointer',
	}),

	/**
	 * The bar itself, as tall as the day's share of the month's largest day.
	 *
	 * @param percent - Height, 0 to 100.
	 * @param selected - Whether this is the day the grid shows.
	 */
	bar: (percent: number, selected: boolean): CSSProperties => ({
		height: `${percent}%`,
		// A day with usage always shows, however small beside the peak.
		minHeight: percent > 0 ? 2 : 0,
		borderRadius: '2px 2px 0 0',
		background: selected ? 'var(--rr-brand)' : 'color-mix(in srgb, var(--rr-brand) 45%, transparent)',
	}),

	/** The day numbers under the chart. */
	axis: {
		display: 'flex',
		gap: 3,
		marginTop: 4,
	} as CSSProperties,

	/** One day number (every seventh day is written). */
	axisTick: {
		flex: 1,
		minWidth: 0,
		textAlign: 'center',
		fontSize: 10,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Caption under the chart. */
	chartNote: {
		margin: '10px 0 0',
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// CONSTANTS
// =============================================================================

/** The two views of the card. */
type UsageMode = 'day' | 'month';

/** Months the By month view lists. */
const MONTHS_SHOWN = 12;

/** The groupings, in the toggle's order. */
const GROUP_OPTIONS: Array<{ id: UsageGroupBy; label: string }> = [
	{ id: 'detail', label: 'Who used it' },
	{ id: 'user', label: 'By User' },
	{ id: 'team', label: 'By Team' },
	{ id: 'subject', label: 'By Publication' },
	{ id: 'app', label: 'By App' },
];

/** What the first column means, per grouping (the column's description). */
const GROUP_DESCRIPTIONS: Record<UsageGroupBy, string> = {
	detail: 'The person whose runs used the tokens. A run with no caller (a schedule, a webhook, a listener) is listed as "Scheduled and unattended runs".',
	user: 'The person whose runs used the tokens. A run with no caller (a schedule, a webhook, a listener) is listed as "Scheduled and unattended runs".',
	team: 'The team the usage belongs to. Usage with no team is listed as "No team (organization)".',
	subject: 'The published agent or app that served the requests, as developerId.name. Runs of your own agents name no publication.',
	app: 'The app the run was started for (the app passed its id with the run). Runs started outside an app name none.',
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link UsageCard}. */
export interface IUsageCardProps {
	/** The host's billing reads. */
	reads: IBillingReads;
	/** Changes whenever usage may have changed; the card re-reads then. */
	refreshKey?: unknown;
	/** Labels per resource from the balance reply: what each resource's units are called. */
	labels?: Record<string, string> | null;
}

// =============================================================================
// DAILY CHART
// =============================================================================

/**
 * The month's days as bars in one resource's units; a bar picks its day.
 *
 * @param props - The bars, what they measure, the day shown, the labels, and the pick handler.
 * @returns The chart.
 */
const DailyChart: React.FC<{ bars: DayBar[]; measure: string; day: string; labels?: Record<string, string> | null; onPick: (day: string) => void }> = ({ bars, measure, day, labels, onPick }) => (
	<>
		<div style={styles.chart} role="group" aria-label={`${measure} used per day`}>
			{bars.map((bar) => {
				const text = dayBarText(bar, labels);
				return (
					// Raw button: the shell has no chart control; each bar is a custom tile that picks its day.
					<button key={bar.day} type="button" style={styles.barButton(bar.day === day)} title={text} aria-label={text} aria-pressed={bar.day === day} onClick={() => onPick(bar.day)}>
						<div style={styles.bar(bar.percent, bar.day === day)} />
					</button>
				);
			})}
		</div>
		<div style={styles.axis} aria-hidden="true">
			{bars.map((bar) => (
				<span key={bar.day} style={styles.axisTick}>
					{bar.dayOfMonth % 7 === 1 ? bar.dayOfMonth : ''}
				</span>
			))}
		</div>
	</>
);

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The usage card: the daily chart and the by-day or by-month grid.
 *
 * @param props - See {@link IUsageCardProps}.
 * @returns The chart card (By day only) and the grid card.
 */
export const UsageCard: React.FC<IUsageCardProps> = ({ reads, refreshKey, labels }) => {
	// The UTC day, read again on each refresh and at midnight UTC, so a card
	// left open across a day or a month's end asks for the new one. The day
	// picked stays the user's: only the clock moves.
	const today = useUtcToday(refreshKey);
	const now = useMemo(() => new Date(`${today}T00:00:00Z`), [today]);
	const [mode, setMode] = useState<UsageMode>('day');
	// One row per user, team, publication and app answers "who used it" outright.
	const [groupBy, setGroupBy] = useState<UsageGroupBy>('detail');
	const [day, setDay] = useState<string>(() => yesterdayUtc(now));
	// The resource the chart draws, once picked; null draws the first the month used.
	const [pickedResource, setPickedResource] = useState<string | null>(null);

	// ── Reads ───────────────────────────────────────────────────────────────
	// Each view asks only for what it shows; the other view's read is held.
	// The grouped reads carry the grouping they were asked with: the hook
	// keeps the last answer while the next loads, and rows of one grouping
	// must never be drawn under another's columns.
	const month = useMemo(() => monthOfDay(day), [day]);
	const thisPeriod = periodOfDay(today);
	const dayRead = useBillingRead<{ groupBy: UsageGroupBy; reply: UsageDayReply }>(mode === 'day' ? () => reads.usageDay(day, groupBy).then((reply) => ({ groupBy, reply })) : null, [reads, refreshKey, mode, day, groupBy]);
	const daysRead = useBillingRead<UsageDaysReply>(mode === 'day' ? () => reads.usageDays(month.since, month.until) : null, [reads, refreshKey, mode, month.since]);
	const monthRead = useBillingRead<{ groupBy: UsageGroupBy; reply: UsageMonthReply }>(mode === 'month' ? () => reads.usageMonth(shiftPeriod(thisPeriod, 1 - MONTHS_SHOWN), thisPeriod, groupBy).then((reply) => ({ groupBy, reply })) : null, [reads, refreshKey, mode, groupBy, thisPeriod]);

	// ── Derived rows ────────────────────────────────────────────────────────
	// A reply for another day or grouping (the one being replaced) is not this answer.
	const dayReply = dayRead.data && dayRead.data.groupBy === groupBy && dayRead.data.reply.day.slice(0, 10) === day && !dayRead.error ? dayRead.data.reply : null;
	const monthReply = monthRead.data && monthRead.data.groupBy === groupBy && !monthRead.error ? monthRead.data.reply : null;
	const dayRows = useMemo<UsageGridRow[]>(() => usageGridRows(dayReply?.rows ?? [], groupBy), [dayReply, groupBy]);
	const monthRows = useMemo<UsageGridRow[]>(() => usageGridRows(monthReply?.rows ?? [], groupBy), [monthReply, groupBy]);
	// The chart draws one resource at a time: a bar never adds minutes to tokens.
	const chartResources = useMemo<string[]>(() => dayResources(daysRead.data?.days ?? []), [daysRead.data]);
	const drawn = chartResource(pickedResource, chartResources);
	const bars = useMemo<DayBar[]>(() => dayBars(daysRead.data?.days ?? [], day, drawn), [daysRead.data, day, drawn]);
	// The day is older than the server keeps in daily detail.
	const detailUntil = dayRead.data?.reply.detailUntil ?? daysRead.data?.detailUntil;
	const beforeDetail = isBeforeDetail(day, now, detailUntil);
	const rows = mode === 'day' ? dayRows : monthRows;
	const viaApp = hasViaApp(rows);
	// The resources besides tokens that the rows used: one column each.
	const extras = useMemo<string[]>(() => extraResources(rows.map((row) => row.amounts)), [rows]);

	// ── Columns ─────────────────────────────────────────────────────────────
	// Typed per the DataGrid standard. "Via app" shows only when a row names
	// an app; tokens descending is the default, so the largest user of the
	// day is the first row. Each other resource used gets its own column, in
	// its own units.
	const columns = useMemo<GridColumnDefinition[]>(() => {
		const list: GridColumnDefinition[] = [];
		if (mode === 'month') {
			list.push({ title: 'Month', field: 'month', rrType: 'enum', rrDefault: true, rrDescription: 'Calendar month (UTC) the usage fell in. Monthly totals are kept without limit.', headerSort: true, sorter: (_a: unknown, _b: unknown, rowA, rowB) => (rowA.getData() as UsageGridRow).period - (rowB.getData() as UsageGridRow).period });
		}
		list.push({ title: groupTitle(groupBy), field: 'name', rrType: 'string', rrDefault: true, rrDescription: GROUP_DESCRIPTIONS[groupBy], headerSort: true });
		if (groupBy === 'detail') {
			list.push(
				{ title: 'Team', field: 'team', rrType: 'enum', rrDefault: true, rrDescription: GROUP_DESCRIPTIONS.team, headerSort: true },
				{ title: 'Publication', field: 'publication', rrType: 'string', rrDefault: true, rrDescription: GROUP_DESCRIPTIONS.subject, headerSort: true }
			);
		}
		// The who-used-it table always names the app column; a grouped one only when a row carries an app.
		if (viaApp || groupBy === 'detail') {
			list.push({
				title: 'Via app',
				field: 'viaApp',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'The app that started the run and passed its id with it; "none" when your own code or a tool called directly.',
				headerSort: true,
				formatter: (cell: CellComponent) => (cell.getValue() as string) || mutedEl('none'),
			});
		}
		list.push(
			{ title: 'Requests', field: 'requests', rrType: 'number', rrDefault: true, rrDescription: 'Requests served for this row in the period.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCount(cell.getValue() as number) },
			{ title: 'Tokens', field: 'tokens', rrType: 'number', rrDefault: true, rrDefaultSort: mode === 'day' ? 'desc' : undefined, rrDescription: 'Tokens used by this row in the period.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCount(cell.getValue() as number) },
			...extras.map(
				(resource): GridColumnDefinition => ({
					title: resourceTitle(resource, labels),
					field: resourceField(resource),
					rrType: 'number',
					rrDefault: true,
					rrDescription: `${resourceTitle(resource, labels)} used by this row in the period, counted apart from the tokens.`,
					hozAlign: 'right',
					headerHozAlign: 'right',
					headerSort: true,
					sorter: 'number',
					formatter: (cell: CellComponent) => formatUnits(resource, cell.getValue() as number),
				})
			)
		);
		return list;
	}, [mode, groupBy, viaApp, extras, labels]);

	// ── Header controls ─────────────────────────────────────────────────────
	const actions = (
		<div style={styles.actions}>
			<ToggleGroup<UsageMode>
				options={[
					{ id: 'day', label: 'By day' },
					{ id: 'month', label: 'By month' },
				]}
				value={mode}
				onChange={setMode}
				small
			/>
			<ToggleGroup<UsageGroupBy> options={GROUP_OPTIONS} value={groupBy} onChange={setGroupBy} small />
			{mode === 'day' && (
				<InputField
					type="date"
					aria-label="Day (UTC)"
					style={styles.dayInput}
					value={day}
					max={today}
					// A cleared picker keeps the day it had: the grid always shows one day.
					onChange={(event) => {
						if (event.target.value) setDay(event.target.value);
					}}
				/>
			)}
		</div>
	);

	const read = mode === 'day' ? dayRead : monthRead;
	const emptyTitle = read.error ? 'Usage could not be loaded' : read.loading ? 'Loading usage…' : mode === 'day' ? (beforeDetail ? 'No daily detail for this day' : 'No usage on this day') : 'No usage in these months';

	return (
		<>
			{/* Daily chart for the picked day's month (By day only). */}
			{mode === 'day' && (
				<Card
					header={`Daily usage, ${periodLabel(periodOfDay(day))}`}
					headerActions={
						// One resource at a time; the pick shows only when the month used more than one.
						chartResources.length > 1 ? <ToggleGroup<string> options={chartResources.map((resource) => ({ id: resource, label: resourceTitle(resource, labels) }))} value={drawn} onChange={setPickedResource} small /> : undefined
					}
				>
					{daysRead.error && <Banner variant="error">{daysRead.error}</Banner>}
					<DailyChart bars={bars} measure={resourceTitle(drawn, labels)} day={day} labels={labels} onPick={setDay} />
					<p style={styles.chartNote}>{resourceTitle(drawn, labels)} used per day (UTC). Pick a bar to see who used them.</p>
				</Card>
			)}

			{/* The grid IS the card; one grid per view and grouping, keyed apart (its own columns). */}
			<Card noBodyPadding>
				{read.error && (
					<div style={styles.banner}>
						<Banner variant="error">{read.error}</Banner>
					</div>
				)}
				{mode === 'day' && beforeDetail && (
					<div style={styles.banner}>
						<Banner variant="info">
							<div style={styles.bannerRow}>
								<span style={styles.bannerText}>
									Daily detail is kept for {DETAIL_DAYS} days, and {dayLabel(day)} is older than that: it starts on {dayLabel(detailUntil ?? oldestDetailDay(now))}. Older months show monthly totals under By month.
								</span>
								<Button variant="secondary" small onClick={() => setMode('month')}>
									Show by month
								</Button>
							</div>
						</Banner>
					</div>
				)}
				{mode === 'day' && dayReply && !beforeDetail && <p style={styles.summary}>{daySummary(dayReply, groupBy, labels)}</p>}
				<CardDataGrid<UsageGridRow> key={`${mode}:${groupBy}:${viaApp ? 'app' : 'plain'}:${extras.join(',')}`} title={mode === 'day' ? `Usage, ${dayLabel(day)}` : `Usage by month, last ${MONTHS_SHOWN} months`} actions={actions} columns={columns} data={rows} noSearch emptyTitle={emptyTitle} />
				<p style={styles.note}>
					{mode === 'day'
						? `Sorted by tokens, largest first. Days are UTC. Daily detail is kept for ${DETAIL_DAYS} days; older months show monthly totals under By month.`
						: 'Monthly totals, newest month first. Months are UTC and are kept without limit.'}
				</p>
			</Card>
		</>
	);
};
