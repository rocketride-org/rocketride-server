// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * EarningsPanel — the publisher's Earnings tab on the Billing pane.
 *
 * Shown to an org admin of an org that has a developer id. Three blocks:
 *
 *  - totals: earned, paid and still owed (MiniCard tiles);
 *  - earnings by month and publication: requests, tokens, net value, share
 *    of net, earned, state and pay date, one row per month, publication and
 *    kind (usage share or subscription);
 *  - payouts: the monthly transfers, with what each covers.
 *
 * Every figure is NET (after the card fee, refunds and disputes). No row
 * names a customer: the server sends none and the panel adds none.
 *
 * Both tables follow the DataGrid standard (the grid IS the card).
 */

import React, { useMemo } from 'react';
import type { CSSProperties } from 'react';
import type { CellComponent } from 'tabulator-tables';
import { Card } from '../../../components/card/Card';
import { Banner } from '../../../components/banner/Banner';
import { MiniCard, MiniContainer } from '../../../components/mini-card/MiniCard';
import { CardDataGrid } from '../../../components/data-grid/CardDataGrid';
import { badgeEl, monoEl, mutedEl } from '../../../components/data-grid/defaults';
import type { CellBadgeVariant, GridColumnDefinition } from '../../../components/data-grid/defaults';
import { earningsGridRows, formatCents, formatCount, payoutRows, periodOfDay, shiftPeriod } from './billingReads';
import type { EarningsGridRow, EarningsReply, EarningsState, IBillingReads, Payout, PayoutRow } from './billingReads';
import { useBillingRead } from './useBillingRead';
import { useUtcToday } from './useUtcToday';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Vertical stack of the panel's cards (standard 16px rhythm). */
	stack: {
		display: 'flex',
		flexDirection: 'column',
		gap: 16,
	} as CSSProperties,

	/** Inset for a failed-read Banner inside an edge-to-edge card. */
	error: {
		padding: '12px 16px 0',
	} as CSSProperties,

	/** Explanation under a grid or the tiles. */
	note: {
		margin: 0,
		padding: '10px 16px 14px',
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Explanation under the totals tiles (the card pads its own body). */
	totalsNote: {
		margin: '12px 0 0',
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Publication cell: the name, then the "App" badge (DOM style for the grid formatter). */
	publicationCell: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: '8px',
	} as Partial<CSSStyleDeclaration>,
};

// =============================================================================
// CONSTANTS
// =============================================================================

/** Months of earnings the panel lists. */
const MONTHS_SHOWN = 12;

/** Badge colour per earnings state. */
const STATE_BADGES: Record<EarningsState, CellBadgeVariant> = {
	accruing: 'info',
	held: 'warning',
	payable: 'muted',
	paid: 'success',
};

/** Badge colour per payout status. */
const PAYOUT_BADGES: Record<string, CellBadgeVariant> = {
	draft: 'info',
	approved: 'info',
	sent: 'success',
	failed: 'error',
	held: 'warning',
};

/** Right-aligned, sortable cents column pieces shared by both grids. */
const CENTS_COLUMN = {
	rrType: 'number',
	rrDefault: true,
	hozAlign: 'right',
	headerHozAlign: 'right',
	headerSort: true,
	sorter: 'number',
	formatter: (cell: CellComponent) => formatCents(cell.getValue() as number),
} as const;

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link EarningsPanel}. */
export interface IEarningsPanelProps {
	/** The host's billing reads. */
	reads: IBillingReads;
	/** Changes whenever earnings may have changed; the panel re-reads then. */
	refreshKey?: unknown;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The Earnings tab.
 *
 * @param props - See {@link IEarningsPanelProps}.
 * @returns The panel.
 */
export const EarningsPanel: React.FC<IEarningsPanelProps> = ({ reads, refreshKey }) => {
	// The last twelve months, the current one included (UTC). The UTC day is
	// re-read at midnight, so a panel left open moves into a new month.
	const thisPeriod = periodOfDay(useUtcToday(refreshKey));
	const earnings = useBillingRead<EarningsReply>(() => reads.earnings(shiftPeriod(thisPeriod, 1 - MONTHS_SHOWN), thisPeriod), [reads, refreshKey, thisPeriod]);
	const payouts = useBillingRead<Payout[]>(() => reads.payouts(), [reads, refreshKey]);

	const earningRows = useMemo<EarningsGridRow[]>(() => earningsGridRows(earnings.data?.rows ?? []), [earnings.data]);
	const payoutGridRows = useMemo<PayoutRow[]>(() => payoutRows(payouts.data ?? []), [payouts.data]);
	const totals = earnings.data?.totals ?? null;

	// ── Earnings columns ────────────────────────────────────────────────────
	// No default sort: earningsGridRows orders newest month first.
	const earningColumns = useMemo<GridColumnDefinition[]>(
		() => [
			{ title: 'Month', field: 'month', rrType: 'enum', rrDefault: true, rrDescription: 'Calendar month (UTC) the earnings belong to.', headerSort: true, sorter: (_a: unknown, _b: unknown, rowA, rowB) => (rowA.getData() as EarningsGridRow).period - (rowB.getData() as EarningsGridRow).period },
			{
				title: 'Publication',
				field: 'publication',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'Your published agent or app that earned, as developerId.name. Apps are marked App.',
				headerSort: true,
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as EarningsGridRow;
					if (!row.isApp) return row.publication;
					const el = document.createElement('span');
					Object.assign(el.style, styles.publicationCell);
					el.appendChild(document.createTextNode(row.publication));
					el.appendChild(badgeEl('muted', 'App'));
					return el;
				},
			},
			{ title: 'Kind', field: 'kind', rrType: 'enum', rrDefault: true, rrDescription: 'Usage share: your share of the net value of the tokens customers used. Subscription: the net of the subscription payments for your work.', headerSort: true },
			{ title: 'Requests', field: 'requests', rrType: 'number', rrDefault: true, rrDescription: 'Requests customers made to the publication in the month (usage rows).', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCount(cell.getValue() as number) },
			{ title: 'Units', field: 'units', rrType: 'number', rrDefault: true, rrDescription: 'Units the publication used for customers in the month (usage rows), every resource added up: tokens, and minutes of video or audio.',hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCount(cell.getValue() as number) },
			{ ...CENTS_COLUMN, title: 'Net value', field: 'valueCents', rrDescription: 'What customers paid for the tokens used (or for the subscription), less the card fee and refunds. The raw value is USD cents. Tokens a customer got free are worth $0.' },
			{ title: 'Share of net', field: 'sharePct', rrType: 'number', rrDefault: true, rrDescription: 'Your share of the net value, in force when it was earned. Set by RocketRide.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => `${cell.getValue() as number}%` },
			{ ...CENTS_COLUMN, title: 'Earned', field: 'earnedCents', rrDescription: 'What you earned: your share of the net value, less anything a refund or dispute took back. The raw value is USD cents.' },
			{
				title: 'State',
				field: 'stateLabel',
				rrType: 'enum',
				rrDefault: true,
				rrDescription: 'Accruing while the month is open, Held for 30 days after it ends, then Payable, then Paid when the transfer is sent.',
				headerSort: true,
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as EarningsGridRow;
					return badgeEl(STATE_BADGES[row.state] ?? 'muted', row.stateLabel);
				},
			},
			{ title: 'Pay date', field: 'payDate', rrType: 'string', rrDefault: true, rrDescription: 'The day the month is paid: 30 days after the month ends.', formatter: (cell: CellComponent) => ((cell.getValue() as string) === '--' ? mutedEl('--') : (cell.getValue() as string)) },
		],
		[]
	);

	// ── Payout columns ──────────────────────────────────────────────────────
	const payoutColumns = useMemo<GridColumnDefinition[]>(
		() => [
			{ title: 'Pay date', field: 'payDate', rrType: 'string', rrDefault: true, rrDescription: 'The day the transfer is due or was sent.' },
			{ title: 'Covers', field: 'covers', rrType: 'enum', rrDefault: true, rrDescription: 'The month of earnings the transfer pays.', headerSort: true, sorter: (_a: unknown, _b: unknown, rowA, rowB) => (rowA.getData() as PayoutRow).period - (rowB.getData() as PayoutRow).period },
			{ ...CENTS_COLUMN, title: 'Subscriptions', field: 'subscriptionCents', rrDescription: 'Subscription earnings in the transfer. The raw value is USD cents.' },
			{ ...CENTS_COLUMN, title: 'Usage share', field: 'usageCents', rrDescription: 'Usage share in the transfer. The raw value is USD cents.' },
			{
				...CENTS_COLUMN,
				title: 'Carried',
				field: 'carriedCents',
				rrDescription: 'Carried from earlier runs: money already paid to you on a payment later refunded or disputed (negative), or a transfer that failed (positive).',
				formatter: (cell: CellComponent) => {
					const cents = cell.getValue() as number;
					return cents ? formatCents(cents) : mutedEl('--');
				},
			},
			{ ...CENTS_COLUMN, title: 'Amount', field: 'amountCents', rrDescription: 'The amount of the transfer. The raw value is USD cents.' },
			{
				title: 'Status',
				field: 'statusLabel',
				rrType: 'enum',
				rrDefault: true,
				rrDescription: 'Scheduled until the pay date, then Sent; Held or Failed when a transfer could not go out (it carries into the next run).',
				headerSort: true,
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as PayoutRow;
					return badgeEl(PAYOUT_BADGES[row.status] ?? 'muted', row.statusLabel);
				},
			},
			{ title: 'Transfer', field: 'transferId', rrType: 'string', rrDescription: 'Stripe transfer id, once the transfer is sent.', formatter: (cell: CellComponent) => ((cell.getValue() as string) ? monoEl(cell.getValue() as string) : mutedEl('--')) },
		],
		[]
	);

	return (
		<div style={styles.stack}>
			{/* Totals — stock MiniCards. */}
			<Card header="Earnings">
				{earnings.error && <Banner variant="error">{earnings.error}</Banner>}
				<MiniContainer>
					<MiniCard value={totals ? formatCents(totals.earnedCents) : '--'} label="earned" />
					<MiniCard value={totals ? formatCents(totals.paidCents) : '--'} label="paid" />
					<MiniCard value={totals ? formatCents(totals.owedCents) : '--'} label="owed" />
				</MiniContainer>
				<p style={styles.totalsNote}>All amounts are net: what customers paid, less the card fee, refunds and disputes. Owed is what is earned and not yet paid. The table lists the last {MONTHS_SHOWN} months. One transfer a month pays subscriptions and usage together, 30 days after the month ends. There is no minimum.</p>
			</Card>

			{/* Earnings by month and publication — the grid IS the card. */}
			<Card noBodyPadding>
				<CardDataGrid<EarningsGridRow> title="Earnings by month and publication" columns={earningColumns} data={earningRows} noSearch emptyTitle={earnings.error ? 'Earnings could not be loaded' : earnings.loading ? 'Loading earnings…' : 'No earnings yet'} />
				<p style={styles.note}>Usage paid with free tokens earns $0. You earn nothing on usage by your own organization. When your own app calls your own agent you earn one share, not two.</p>
			</Card>

			{/* Payouts. */}
			<Card noBodyPadding>
				{payouts.error && (
					<div style={styles.error}>
						<Banner variant="error">{payouts.error}</Banner>
					</div>
				)}
				<CardDataGrid<PayoutRow> title="Payouts" columns={payoutColumns} data={payoutGridRows} noSearch emptyTitle={payouts.error ? 'Payouts could not be loaded' : payouts.loading ? 'Loading payouts…' : 'No payouts yet'} />
				<p style={styles.note}>Carried is money already paid to you on a payment that was later refunded or disputed, or a transfer that failed. It is settled in the next run.</p>
			</Card>
		</div>
	);
};
