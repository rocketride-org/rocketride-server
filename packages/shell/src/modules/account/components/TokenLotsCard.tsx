// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TokenLotsCard — "Your tokens" on the Billing pane.
 *
 * One row per grant of tokens (a top-up, a plan allowance, a promo, a trial):
 * what was received, what was paid for it, how much is left, and the order
 * the lots are drawn in. Free lots are marked. The customer sees what it
 * paid, never the net after the card fee.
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
import { TOKEN_RESOURCE, formatCents, formatCount, lotRows } from './billingReads';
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
export const TokenLotsCard: React.FC<ITokenLotsCardProps> = ({ reads, refreshKey }) => {
	// Token lots only: lots of other resources (video or audio minutes) are not tokens and have no price per token.
	const { data, error, loading } = useBillingRead<TokenLot[]>(() => reads.lots(TOKEN_RESOURCE), [reads, refreshKey]);
	const rows = useMemo<LotRow[]>(() => lotRows(data ?? []), [data]);

	// Typed columns per the DataGrid standard; no default sort, so the draw
	// order the rows arrive in (lotRows) holds.
	const columns = useMemo<GridColumnDefinition[]>(
		() => [
			{
				title: 'Received',
				field: 'grantedAt',
				rrType: 'date',
				rrDefault: true,
				rrDescription: 'When the tokens were added to your balance (UTC on the wire, shown in your local time).',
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
				rrDescription: 'Where the tokens came from: a top-up you bought, a plan allowance, a promo, a trial, or sign-up credit. Tokens that cost nothing are marked Free.',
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
			{ title: 'Tokens', field: 'units', rrType: 'number', rrDefault: true, rrDescription: 'Tokens received in this grant.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCount(cell.getValue() as number) },
			{
				title: 'Price per token',
				field: 'pricePerToken',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'What you paid divided by the tokens received; "free" for tokens that cost nothing.',
				hozAlign: 'right',
				headerHozAlign: 'right',
				formatter: (cell: CellComponent) => {
					const text = cell.getValue() as string;
					return text === 'free' ? mutedEl(text) : text;
				},
			},
			{ title: 'Paid', field: 'paidCents', rrType: 'number', rrDefault: true, rrDescription: 'What you were charged for this grant. The raw value is USD cents; free tokens cost $0.00.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCents(cell.getValue() as number) },
			{ title: 'Remaining', field: 'remaining', rrType: 'number', rrDefault: true, rrDescription: 'Tokens of this grant not used yet.', hozAlign: 'right', headerHozAlign: 'right', headerSort: true, sorter: 'number', formatter: (cell: CellComponent) => formatCount(cell.getValue() as number) },
			{
				title: 'Order used',
				field: 'orderLabel',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'The order your tokens are used in: plan allowance and trial tokens first (soonest expiry first), then the rest oldest first.',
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
				rrDescription: 'When a plan allowance or trial grant expires; tokens you bought do not expire.',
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
			<CardDataGrid<LotRow> title="Your tokens" columns={columns} data={rows} noSearch emptyTitle={error ? 'Your tokens could not be loaded' : loading ? 'Loading your tokens…' : 'No tokens yet'} />
			<p style={styles.note}>Plan allowance and trial tokens are used first, soonest expiry first. After that, your tokens are used oldest first, so each run costs what you paid for the tokens it used. Paid is what you were charged for each purchase. Free tokens cost $0.</p>
		</Card>
	);
};
