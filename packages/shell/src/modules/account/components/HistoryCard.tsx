// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * HistoryCard — the org's billing history on the Billing pane.
 *
 * Payments, grants of tokens and usage, newest first. A month older than the
 * 180-day detail window comes as one line per kind (payments, tokens added,
 * usage): a rollup, named by its month and marked "Monthly total".
 *
 * A line that carries its amount per resource shows each resource other
 * than tokens in a column of its own (minutes of video, minutes of audio);
 * a line without one shows its tokens. Usage shows as used (negative).
 *
 * The server pages by cursor, so the card keeps the lines it has loaded and
 * a "Load older" button asks for the next page; the grid is a LOCAL
 * CardDataGrid over the loaded lines (the grid IS the card).
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import type { CellComponent } from 'tabulator-tables';
import { Card } from '../../../components/card/Card';
import { Banner } from '../../../components/banner/Banner';
import { Button } from '../../../components/button/Button';
import { CardDataGrid } from '../../../components/data-grid/CardDataGrid';
import { badgeEl, mutedEl } from '../../../components/data-grid/defaults';
import type { GridColumnDefinition } from '../../../components/data-grid/defaults';
import { DETAIL_DAYS, TOKEN_RESOURCE, dayLabel, extraResources, formatCents, formatUnits, historyRows, isDayOnly, resourceField, resourceTitle } from './billingReads';
import type { HistoryItem, HistoryRow, IBillingReads } from './billingReads';
import { parseWireDate } from './shared';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Inset for the failed-read Banner inside the edge-to-edge card. */
	error: {
		padding: '12px 16px 0',
	} as CSSProperties,

	/** Footer under the grid: the explanation, then "Load older". */
	footer: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
		padding: '10px 16px 14px',
	} as CSSProperties,

	/** Explanation in the footer. */
	note: {
		flex: 1,
		margin: 0,
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Tokens added (DOM style for the grid formatter). */
	positive: {
		color: 'var(--rr-color-success)',
	} as Partial<CSSStyleDeclaration>,
};

// =============================================================================
// CONSTANTS
// =============================================================================

/** Lines asked for per page. */
const PAGE_SIZE = 50;

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A signed amount cell: added in the success color with a plus, used with a
 * minus, "--" when the line moves none of the resource.
 *
 * @param resource - The resource the cell counts (tokens are counted whole).
 * @param value - The signed amount, or null.
 * @returns The cell content.
 */
function signedAmountEl(resource: string, value: number | null | undefined): HTMLElement {
	if (value == null) return mutedEl('--');
	const el = document.createElement('span');
	if (value > 0) Object.assign(el.style, styles.positive);
	el.textContent = `${value > 0 ? '+' : value < 0 ? '-' : ''}${formatUnits(resource, Math.abs(value))}`;
	return el;
}

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link HistoryCard}. */
export interface IHistoryCardProps {
	/** The host's billing reads. */
	reads: IBillingReads;
	/** Changes whenever the history may have changed; the card starts over then. */
	refreshKey?: unknown;
	/** Labels per resource from the balance reply: what each resource's units are called. */
	labels?: Record<string, string> | null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The History card.
 *
 * @param props - See {@link IHistoryCardProps}.
 * @returns The card.
 */
export const HistoryCard: React.FC<IHistoryCardProps> = ({ reads, refreshKey, labels }) => {
	const [items, setItems] = useState<HistoryItem[]>([]);
	const [next, setNext] = useState<string | null>(null);
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState<string | null>(null);
	// Only the newest request may commit: a refresh retires a page still in flight.
	const generation = useRef(0);

	/**
	 * Loads one page: the first (replacing the list) or the one after `cursor`.
	 *
	 * @param cursor - The page to ask for; absent for the first.
	 */
	const load = useCallback(
		(cursor?: string): void => {
			const mine = ++generation.current;
			setLoading(true);
			reads.history(cursor, PAGE_SIZE).then(
				(reply) => {
					if (mine !== generation.current) return;
					setItems((held) => (cursor ? [...held, ...reply.items] : reply.items));
					setNext(reply.next ?? null);
					setError(null);
					setLoading(false);
				},
				(err: unknown) => {
					console.log('billing history read failed:', err);
					if (mine !== generation.current) return;
					setError(err instanceof Error && err.message ? err.message : String(err));
					setLoading(false);
				}
			);
		},
		[reads]
	);

	// Start over on mount and whenever the host says the history changed.
	useEffect(() => {
		load();
	}, [load, refreshKey]);

	const rows = useMemo<HistoryRow[]>(() => historyRows(items), [items]);
	// The resources besides tokens that the loaded lines moved: one column each.
	const extras = useMemo<string[]>(() => extraResources(rows.map((row) => row.amounts)), [rows]);

	// Typed columns per the DataGrid standard; no default sort, so the
	// server's order (newest first, rollups after the detail) holds.
	const columns = useMemo<GridColumnDefinition[]>(
		() => [
			{
				title: 'Date',
				field: 'when',
				rrType: 'string',
				rrDefault: true,
				rrDescription: `When the line happened (UTC on the wire, shown in your local time; a day of usage is its UTC day). A month older than ${DETAIL_DAYS} days shows as one line per kind, named by the month.`,
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as HistoryRow;
					// A rollup's `when` is already its month in words.
					if (row.rollup || row.when === '--') return row.when;
					// A day of usage is a UTC day, not an instant: in the viewer's zone its midnight could fall on the day before.
					if (isDayOnly(row.when)) return dayLabel(row.when);
					return parseWireDate(row.when).toLocaleString();
				},
			},
			{
				title: 'Type',
				field: 'type',
				rrType: 'enum',
				rrDefault: true,
				rrDescription: 'What the line is: a payment, tokens added to your balance, usage, or the monthly total of one of those for an old month.',
				headerSort: true,
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as HistoryRow;
					return badgeEl(row.rollup ? 'muted' : 'info', row.type);
				},
			},
			{ title: 'Description', field: 'description', rrType: 'string', rrDefault: true, rrDescription: 'What was bought, granted or used.', headerSort: true },
			{
				title: 'Tokens',
				field: 'tokens',
				rrType: 'number',
				rrDefault: true,
				rrDescription: 'Tokens added to your balance (positive) or used (negative).',
				hozAlign: 'right',
				headerHozAlign: 'right',
				headerSort: true,
				sorter: 'number',
				formatter: (cell: CellComponent) => signedAmountEl(TOKEN_RESOURCE, cell.getValue() as number | null),
			},
			...extras.map(
				(resource): GridColumnDefinition => ({
					title: resourceTitle(resource, labels),
					field: resourceField(resource),
					rrType: 'number',
					rrDefault: true,
					rrDescription: `${resourceTitle(resource, labels)} added to your balance (positive) or used (negative), counted apart from the tokens.`,
					hozAlign: 'right',
					headerHozAlign: 'right',
					headerSort: true,
					sorter: 'number',
					formatter: (cell: CellComponent) => signedAmountEl(resource, cell.getValue() as number | null),
				})
			),
			{
				title: 'Charged',
				field: 'amountCents',
				rrType: 'number',
				rrDefault: true,
				rrDescription: 'What you were charged. The raw value is USD cents; lines that charge nothing show "--".',
				hozAlign: 'right',
				headerHozAlign: 'right',
				headerSort: true,
				sorter: 'number',
				formatter: (cell: CellComponent) => {
					const cents = cell.getValue() as number | null;
					return cents == null ? mutedEl('--') : formatCents(cents);
				},
			},
			{ title: 'Status', field: 'status', rrType: 'enum', rrDefault: true, rrDescription: 'Payment status: paid, refunded, partly refunded, or disputed. Empty on lines that are not payments.', headerSort: true, formatter: (cell: CellComponent) => (cell.getValue() as string) || mutedEl('--') },
		],
		[extras, labels]
	);

	return (
		<Card noBodyPadding>
			{error && (
				<div style={styles.error}>
					<Banner variant="error">{error}</Banner>
				</div>
			)}
			{/* Keyed by the resource columns: a page that brings a new resource brings its column. */}
			<CardDataGrid<HistoryRow> key={extras.join(',')} title="History" columns={columns} data={rows} emptyTitle={error ? 'History could not be loaded' : loading ? 'Loading history…' : 'No billing history yet'} />
			<div style={styles.footer}>
				<p style={styles.note}>Newest first. A month older than {DETAIL_DAYS} days shows as one line per kind: payments, tokens added, usage. Payment records are kept in full.</p>
				{next && (
					<Button variant="secondary" small disabled={loading} onClick={() => load(next)}>
						{loading ? 'Loading…' : 'Load older'}
					</Button>
				)}
			</div>
		</Card>
	);
};
