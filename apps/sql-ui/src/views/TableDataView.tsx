// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// SQL-UI — TABLE DATA VIEW (server-paged data browser for one table)
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import type { GridCellComponent } from 'shell';
import { Banner, Button, Card, ContentHeader, DataGrid, EmptyState, monoEl, mutedEl } from 'shell';
import type { GridColumnDefinition, IDataGridPage, IDataGridPageRequest } from 'shell';
import { commonStyles } from 'shell';
import type { SqlEndpoint } from '../connect';
import { useSchema } from '../schema/schemaStore';
import { useSqlEnv } from '../sqlEnv';
import { fetchPageWithTotal } from '../sql/countCache';
import { buildEstimateStatement, readEstimate } from '../sql/estimate';
import { buildRowLookup, holdToFilters } from '../sql/paging';
import { buildRelationGraph } from '../schema/relations';
import type { KeyFilter, RelationEdge } from '../schema/relations';
import RowRecordDrawer from '../components/RowRecordDrawer';
import { announce } from '../a11y/announce';
import { DatabaseIcon } from '../icons';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link TableDataView} component. */
export interface TableDataViewProps {
	/** The connection the table lives on. */
	endpoint: SqlEndpoint;
	/** The table to browse. */
	table: string;
	/** Exact-match filters every page is held to (the referencing rows of one row). */
	fixedFilters?: KeyFilter;
	/** Opens another table's data page; absent hides the referencing-rows links. */
	onOpenTable?: (table: string, filters?: KeyFilter) => void;
}

/** One open row drawer. */
interface DrawerEntry {
	/** Stable id (React key, and the target of a late lookup). */
	id: number;
	/** The row's table. */
	table: string;
	/** The row. */
	row: Record<string, unknown>;
	/** Where the row came from. */
	subtitle: string;
	/** A note on the last link followed from this drawer. */
	notice: string | null;
}

/** Most row drawers stacked at once; following a key past it drops the outermost. */
const MAX_DRAWERS = 8;

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	root: {
		...commonStyles.columnFill,
	} as CSSProperties,

	// Grid region below the header — the grid pages internally.
	body: {
		flex: 1,
		minHeight: 0,
		display: 'flex',
		flexDirection: 'column',
		padding: '16px 24px 24px',
	} as CSSProperties,

	// One-line notes above the grid: no stable page order, the row estimate.
	note: {
		margin: '0 0 8px',
		fontSize: 12,
		opacity: 0.7,
	} as CSSProperties,

	// The load-failure banner sits above the grid, inside the body padding.
	banner: {
		marginBottom: 8,
	} as CSSProperties,

	filterRow: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: 8,
	} as CSSProperties,
};

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Render one data cell: NULL muted, objects as JSON, everything else mono.
 *
 * @param value - The raw cell value.
 * @returns The formatted cell element.
 */
function dataCellEl(value: unknown): HTMLElement {
	if (value === null || value === undefined) return mutedEl('NULL');
	if (typeof value === 'object') return monoEl(JSON.stringify(value));
	return monoEl(String(value));
}

// =============================================================================
// ROW DRAWERS
// =============================================================================

/**
 * The data view's row drawers, outermost first: a row click opens one, and
 * following a foreign key pushes the parent row on top (the shell's back
 * arrow returns).
 *
 * @param endpoint - The connection the rows come from.
 * @param table - The table the view browses.
 * @returns The drawers, the key graph, and the actions on them.
 */
function useRowDrawers(endpoint: SqlEndpoint, table: string) {
	const env = useSqlEnv();
	const snapshot = useSchema(endpoint.key);
	const dialect = snapshot.dialect;
	const [drawers, setDrawers] = useState<DrawerEntry[]>([]);
	const drawerIdRef = useRef(0);
	const graph = useMemo(() => buildRelationGraph(snapshot.schema), [snapshot.schema]);

	/**
	 * Open one row of this table, replacing any open drawers.
	 *
	 * @param row - The row.
	 */
	const openRow = useCallback((row: Record<string, unknown>): void => {
		setDrawers([{ id: ++drawerIdRef.current, table, row, subtitle: `selected in ${table}`, notice: null }]);
	}, [table]);

	/**
	 * Close a drawer and every drawer stacked on it.
	 *
	 * @param depth - The drawer's index, outermost first.
	 */
	const closeFrom = useCallback((depth: number): void => {
		setDrawers((cur) => cur.slice(0, depth));
	}, []);

	/**
	 * Read the parent row along one key, by bound values, and stack it on
	 * the drawer it was opened from. A missing or failed read becomes that
	 * drawer's notice.
	 *
	 * @param from - The drawer the link was followed from.
	 * @param edge - The foreign key.
	 * @param filter - The parent's key values.
	 */
	const openParent = useCallback(async (from: DrawerEntry, edge: RelationEdge, filter: KeyFilter): Promise<void> => {
		const def = snapshot.schema?.tables?.[edge.refTable];
		if (!env.ready || !def) return;
		const note = (notice: string | null): void => {
			setDrawers((cur) => cur.map((d) => (d.id === from.id ? { ...d, notice } : d)));
		};
		note(null);
		const lookup = buildRowLookup(dialect, edge.refTable, def, filter);
		let rows: Record<string, unknown>[];
		try {
			rows = (await env.getSession(endpoint).execute(lookup.sql, { params: lookup.params, idempotent: true })).rows;
		} catch (err) {
			note(`Could not read the parent row: ${err instanceof Error ? err.message : String(err)}`);
			return;
		}
		const parent = rows[0];
		if (!parent) {
			note(`No row in ${edge.refTable} has this key; it may have been deleted.`);
			announce(`No parent row in ${edge.refTable}`);
			return;
		}
		const next: DrawerEntry = {
			id: ++drawerIdRef.current,
			table: edge.refTable,
			row: parent,
			subtitle: `parent of ${from.table} via ${edge.columns.join(', ')}`,
			notice: rows.length > 1 ? `More than one row in ${edge.refTable} has this key; showing the first.` : null,
		};
		// The drawer may have closed while the read ran.
		setDrawers((cur) => {
			const at = cur.findIndex((d) => d.id === from.id);
			return at < 0 ? cur : [...cur.slice(0, at + 1), next].slice(-MAX_DRAWERS);
		});
		announce(`Opened the parent row in ${edge.refTable}`);
	}, [env, endpoint, dialect, snapshot.schema]);

	return { drawers, graph, tables: snapshot.schema?.tables ?? {}, openRow, closeFrom, openParent };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Server-paged browser for one table: a REMOTE-mode DataGrid whose fetchPage
 * turns each page request into SELECT + COUNT statements (LIMIT/OFFSET,
 * ORDER BY from the grid's sorters, WHERE from search + column filters) and
 * executes them through the connection's session. A row click opens the row
 * in a drawer with its foreign-key links.
 */
export const TableDataView: React.FC<TableDataViewProps> = ({ endpoint, table, fixedFilters, onOpenTable }) => {
	const env = useSqlEnv();
	const snapshot = useSchema(endpoint.key);

	// Last page-load failure, surfaced as a banner. The grid keeps showing the
	// previous rows on failure, so without this the error is invisible.
	const [loadError, setLoadError] = useState<string | null>(null);

	// Whether the grid is currently sorted by the user. Read from the page
	// requests themselves — remote sorting is the only way sorters reach here.
	const [gridSorted, setGridSorted] = useState(false);

	// Stale-response guard. Two page requests can be in flight (a fast typist
	// on the search box, a double page click), and the grid applies whichever
	// resolves LAST — so a slow earlier answer can overwrite a newer one. Each
	// request takes a sequence number; a request that has been superseded by
	// the time it resolves adopts the newest answer instead of landing its own.
	const seqRef = useRef(0);
	const newestRef = useRef<Promise<IDataGridPage<Record<string, unknown>>> | null>(null);

	// The connection and table the last page was read for. The first page of
	// an open counts afresh, so a total cached before rows were written
	// elsewhere does not outlive the tab.
	const openedRef = useRef<string | null>(null);

	// The table's reflected schema drives columns, search targets, and the
	// default sort (primary key).
	const tableDef = snapshot.schema?.tables?.[table] ?? null;
	const dialect = snapshot.dialect;

	// The table's size from catalog statistics, read once; none on failure
	// or for a dialect without one.
	const [estimate, setEstimate] = useState<number | null>(null);
	useEffect(() => {
		setEstimate(null);
		const stmt = env.ready ? buildEstimateStatement(dialect, table) : null;
		if (!stmt) return;
		let live = true;
		env.getSession(endpoint).execute(stmt.sql, { params: stmt.params, idempotent: true }).then(
			(result) => {
				if (live) setEstimate(readEstimate(result.rows));
			},
			() => undefined,
		);
		return () => {
			live = false;
		};
	}, [env, endpoint, table, dialect]);

	// Grid columns straight from the reflected schema.
	const columns = useMemo<GridColumnDefinition[]>(() => {
		if (!tableDef) return [];
		const pk = new Set(tableDef.primary_key ?? []);
		return tableDef.columns.map((col) => ({
			title: col.column,
			field: col.column,
			rrType: /int|dec|num|float|double/i.test(col.type) ? 'number' : 'string',
			rrDefault: true,
			rrDescription: `${col.type}${pk.has(col.column) ? ' - primary key' : ''}`,
			headerSort: true,
			formatter: (cell: GridCellComponent) => dataCellEl(cell.getValue()),
		} satisfies GridColumnDefinition));
	}, [tableDef]);

	/**
	 * REMOTE page fetcher: SELECT per request through the session, plus a
	 * COUNT on the first page of an open and when no cached total matches
	 * the table and filter. Every filter and search value is bound as a `$n`
	 * parameter.
	 *
	 * @param req - The grid's page request.
	 * @returns The page rows and the matching total.
	 */
	const fetchPage = useCallback((req: IDataGridPageRequest): Promise<IDataGridPage<Record<string, unknown>>> => {
		setGridSorted(req.sort.length > 0);
		const seq = ++seqRef.current;
		// The banner describes ONE request. A new search, sort or page is a
		// different question, so the previous answer's failure stops being
		// shown the moment this one starts rather than the moment it lands.
		setLoadError(null);

		const run = (async (): Promise<IDataGridPage<Record<string, unknown>>> => {
			if (!env.ready || !tableDef) return { rows: [], total: 0 };
			const session = env.getSession(endpoint);
			const opened = `${endpoint.key}\0${table}`;
			const fresh = openedRef.current !== opened;
			openedRef.current = opened;
			// Page rows + total over the same WHERE (drives the pager), counted
			// on open and when no cached total fits (see fetchPageWithTotal).
			// Both statements are SELECTs: safe to re-run, so they opt in to the
			// session's one retry with a re-resolved token (the task may have
			// restarted since this view last paged).
			const request = fixedFilters ? holdToFilters(req, fixedFilters) : req;
			return fetchPageWithTotal(session, dialect, table, tableDef, request, fresh);
		})();

		// `newest` is assigned BEFORE any await settles, so a superseded
		// request always finds the newer chain here — which in turn resolves
		// to the newest of all (each link applies the same rule).
		const chain = run.then(
			(page) => {
				if (seq !== seqRef.current) return newestRef.current ?? page;
				setLoadError(null);
				return page;
			},
			(err: unknown) => {
				// A superseded request's failure is not the user's problem; the
				// request that replaced it reports its own outcome.
				if (seq !== seqRef.current && newestRef.current) return newestRef.current;
				throw err;
			},
		);
		newestRef.current = chain;
		return chain;
	}, [env, endpoint, table, tableDef, dialect, fixedFilters]);

	const rowDrawers = useRowDrawers(endpoint, table);

	/**
	 * Surface a page-load failure (the grid itself only shows a transient
	 * toast and keeps the previous rows on screen).
	 *
	 * @param error - The error the page fetcher rejected with.
	 */
	const handleLoadError = useCallback((error: Error): void => {
		setLoadError(error.message || String(error));
	}, []);

	// ── Framing states ───────────────────────────────────────────────────────

	if (snapshot.status !== 'ready') {
		return (
			<div style={styles.root}>
				<ContentHeader title={table} subtitle="data" />
				<div style={styles.body}>
					<EmptyState icon={<DatabaseIcon />} title="Reading schema" description="The table's schema is still loading..." />
				</div>
			</div>
		);
	}

	if (!tableDef) {
		return (
			<div style={styles.root}>
				<ContentHeader title={table} subtitle="data" />
				<div style={styles.body}>
					<Banner variant="warning">
						Table {table} is not in the current schema snapshot. Refresh the schema from the connection overview.
					</Banner>
				</div>
			</div>
		);
	}

	// Without a primary key AND without a user sort, the page SELECT carries no
	// ORDER BY at all, and SQL does not promise a stable row order between
	// calls — rows can repeat or vanish across pages. Say so rather than let
	// the pager look authoritative.
	const unordered = (tableDef.primary_key ?? []).length === 0 && !gridSorted;
	const fixed = Object.entries(fixedFilters ?? {});

	return (
		<div style={styles.root}>
			<ContentHeader
				title={table}
				subtitle={`${snapshot.schema?.database ?? ''} - browsing via ${endpoint.pipelineName} / ${endpoint.nodeId}`}
			/>

			<div style={styles.body}>
				{loadError && (
					<div style={styles.banner}>
						{/* Clears itself on the next page that loads. */}
						<Banner variant="error">Could not load this page: {loadError}</Banner>
					</div>
				)}
				{fixed.length > 0 && (
					<div style={styles.banner}>
						<Banner variant="info">
							<div style={styles.filterRow}>
								<span>Rows where {fixed.map(([column, values]) => `${column} = ${values.join(', ')}`).join(' and ')}</span>
								{onOpenTable && (
									<Button variant="ghost" small onClick={() => onOpenTable(table)}>Show all rows</Button>
								)}
							</div>
						</Banner>
					</div>
				)}
				{unordered && (
					<div style={styles.note}>No primary key: page order is not guaranteed by the database</div>
				)}
				{estimate !== null && (
					<div style={styles.note}>About {estimate.toLocaleString()} rows in the table (catalog estimate)</div>
				)}
				<Card noBodyPadding fill>
					<DataGrid<Record<string, unknown>>
						title={table}
						columns={columns}
						fetchPage={env.ready ? fetchPage : undefined}
						remoteSort
						onLoadError={handleLoadError}
						onRowClick={rowDrawers.openRow}
						onRowActivate={rowDrawers.openRow}
						tableId={`sql-data-${endpoint.provider ?? 'database'}`}
						height="100%"
						emptyTitle="No rows"
						emptyDescription="The table is empty (or nothing matches the current search/filters)."
					/>
				</Card>
			</div>

			{rowDrawers.drawers.map((entry, depth) => (
				<RowRecordDrawer
					key={entry.id}
					table={entry.table}
					row={entry.row}
					subtitle={entry.subtitle}
					notice={entry.notice}
					graph={rowDrawers.graph}
					tables={rowDrawers.tables}
					onClose={() => rowDrawers.closeFrom(depth)}
					onOpenParent={(edge, filter) => void rowDrawers.openParent(entry, edge, filter)}
					onOpenReferencing={onOpenTable ? (edge, filter) => onOpenTable(edge.table, filter) : undefined}
				/>
			))}
		</div>
	);
};

export default TableDataView;
