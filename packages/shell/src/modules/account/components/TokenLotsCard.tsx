// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TokenLotsCard — "Your tokens" on the Billing pane.
 *
 * One row per grant (a top-up, a plan allowance, a promo, a trial) of every
 * resource: tokens, and minutes of video or audio. Each row says what it
 * holds and in which unit, what was received, what was paid for it and per
 * unit, how much is left, and the order the lots of its resource are drawn
 * in. Free lots are marked. The customer sees what it paid, never the net
 * after the card fee.
 *
 * The grid IS the card (DataGrid standard): a CardDataGrid in a headerless
 * Card shell, with the explanation as a footnote under it.
 */

import React, { useMemo } from 'react';
import type { CSSProperties } from 'react';
import type { CellComponent } from 'tabulator-tables';
import { Card } from '../../../components/card/Card';
import { Banner } from '../../../components/banner/Banner';
import { CardDataGrid } from '../../../components/data-grid/CardDataGrid';
import { badgeEl, mutedEl } from '../../../components/data-grid/defaults';
import type { GridColumnDefinition } from '../../../components/data-grid/defaults';
import { formatCents, formatUnits, lotRows, lotsTitle } from './billingReads';
import type { IBillingReads, LotRow, TokenLot } from './billingReads';
import { useBillingRead } from './useBillingRead';
import { parseWireDate } from './shared';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Inset for the failed-read Banner inside the edge-to-edge card. */
	error: {
		padding: '12px 16px 0',
	} as CSSProperties,

	/** Explanation under the grid. */
	note: {
		margin: 0,
		padding: '10px 16px 14px',
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Source cell: the "Free" badge beside the source name (DOM style for the grid formatter). */
	sourceCell: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: '8px',
	} as Partial<CSSStyleDeclaration>,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link TokenLotsCard}. */
export interface ITokenLotsCardProps {
	/** The host's billing reads. */
	reads: IBillingReads;
	/** Changes whenever the balance may have changed; the card re-reads then. */
	refreshKey?: unknown;
	/** Labels per resource from the balance reply: what each resource's units are called. */
	labels?: Record<string, string> | null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The "Your tokens" card.
 *
 * @param props - See {@link ITokenLotsCardProps}.
 * @returns The card.
 */
export const TokenLotsCard: React.FC<ITokenLotsCardProps> = ({ reads, refreshKey, labels }) => {
	// Lots of every resource: each row names its unit, and is priced per unit (a token, a minute).
	const { data, error, loading } = useBillingRead<TokenLot[]>(() => reads.lots(), [reads, refreshKey]);
	const rows = useMemo<LotRow[]>(() => lotRows(data ?? [], labels), [data, labels]);

	// Typed columns per the DataGrid standard; no default sort, so the draw
	// order the rows arrive in (lotRows) holds.
	const columns = useMemo<GridColumnDefinition[]>(
		() => [
			{
				title: 'Received',
				field: 'grantedAt',
				rrType: 'date',
				rrDefault: true,
				rrDescription: 'When the grant was added to your balance (UTC on the wire, shown in your local time).',
				headerSort: true,
				// parseWireDate applies the platform contract: a zone-less wire datetime is UTC.
				formatter: (cell: CellComponent) => {
					const iso = cell.getValue() as string | null;
					return iso ? parseWireDate(iso).toLocaleDateString() : '--';
				},
			},
			{
				title: 'Source',
				field: 'source',
				rrType: 'enum',
				rrDefault: true,
				rrDescription: 'Where the grant came from: a top-up you bought, a plan allowance, a promo, a trial, or sign-up credit. Grants that cost nothing are marked Free.',
				headerSort: true,
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as LotRow;
					if (!row.free) return row.source;
					const el = document.createElement('span');
					Object.assign(el.style, styles.sourceCell);
					el.appendChild(document.createTextNode(row.source));
					el.appendChild(badgeEl('success', 'Free'));
					return el;
				},
			},
			{ title: 'Unit', field: 'unit', rrType: 'enum', rrDefault: true, rrDescription: 'What the grant holds: tokens, or minutes of video or audio. Each is used from its own grants and never counted as another.', headerSort: true },
			{
				title: 'Amount',
				field: 'units',
				rrType: 'number',
				rrDefault: true,
				rrDescription: 'Units received in this grant: tokens, or minutes.',
				hozAlign: 'right',
				headerHozAlign: 'right',
				headerSort: true,
				sorter: 'number',
				formatter: (cell: CellComponent) => formatUnits((cell.getRow().getData() as LotRow).resource, cell.getValue() as number),
			},
			{
				title: 'Price per unit',
				field: 'pricePerUnit',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'What you paid divided by the units received: per token for tokens, per minute for video or audio; "free" for grants that cost nothing.',
				hozAlign: 'right',
				headerHozAlign: 'right',
				formatter: (cell: CellComponent) => {
					const text = cell.getValue() as string;
					return text === 'free' ? mutedEl(text) : text;
				},
			},
			{ title: 'Paid', field: 'paidCents', rrType: 'number', rrDefault: true, rrDescription: 'What you were charged for this grant. The raw value is USD cents; free grants cost $0.00.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCents(cell.getValue() as number) },
			{
				title: 'Remaining',
				field: 'remaining',
				rrType: 'number',
				rrDefault: true,
				rrDescription: 'Units of this grant not used yet, in its own unit.',
				hozAlign: 'right',
				headerHozAlign: 'right',
				headerSort: true,
				sorter: 'number',
				formatter: (cell: CellComponent) => formatUnits((cell.getRow().getData() as LotRow).resource, cell.getValue() as number),
			},
			{
				title: 'Order used',
				field: 'orderLabel',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'The order the grants of each unit are used in: plan allowance and trial grants first (soonest expiry first), then the rest oldest first.',
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as LotRow;
					if (row.remaining <= 0) return mutedEl(row.orderLabel);
					return row.order === 1 ? badgeEl('info', row.orderLabel) : row.orderLabel;
				},
			},
			{
				title: 'Expires',
				field: 'expiresAt',
				rrType: 'date',
				rrDescription: 'When a plan allowance or trial grant expires; what you bought does not expire.',
				headerSort: true,
				formatter: (cell: CellComponent) => {
					const iso = cell.getValue() as string | null;
					return iso ? parseWireDate(iso).toLocaleDateString() : '--';
				},
			},
		],
		[]
	);

	return (
		<Card noBodyPadding>
			{error && (
				<div style={styles.error}>
					<Banner variant="error">{error}</Banner>
				</div>
			)}
			<CardDataGrid<LotRow> title={lotsTitle(rows)} columns={columns} data={rows} noSearch emptyTitle={error ? 'Your tokens could not be loaded' : loading ? 'Loading your tokens…' : 'No tokens yet'} />
			<p style={styles.note}>Plan allowance and trial grants are used first, soonest expiry first. After that, what you bought is used oldest first, so each run costs what you paid for what it used. Tokens and minutes of video or audio are each used from their own grants. Paid is what you were charged for each purchase. Free grants cost $0.</p>
		</Card>
	);
};
