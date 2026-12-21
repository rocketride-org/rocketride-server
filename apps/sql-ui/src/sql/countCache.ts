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
// SQL — COUNT CACHE (data-browser totals per connection, table and filter)
// =============================================================================
//
// The data browser's COUNT(*) depends only on the table, the column filters
// and the search term, not on the page, page size or sort. Caching it saves
// one statement per page turn and sort. Every statement this app sends that
// is not a known read drops the connection's counts (see SqlSession.execute).
// Opening a table counts afresh. A count is kept for 30 seconds, so rows
// written elsewhere show in the total within that time, or sooner when a page
// disagrees with the cached total (see fetchPageWithTotal).
// =============================================================================

import type { IDataGridPageRequest } from 'shell';
import type { SqlDialect, SqlSchemaTable, SqlSession } from '../connect';
import { buildPageStatements } from './paging';

/** Most counts kept per connection; the oldest goes first. */
const MAX_PER_ENDPOINT = 200;

/** How long a count is kept: rows written elsewhere show in the total within this time. */
const COUNT_TTL_MS = 30_000;

/** endpoint key -> (table + filter key -> total and when it was counted). */
const counts = new Map<string, Map<string, { total: number; at: number }>>();

/** Bumped by every invalidation: a count started before it is not stored. */
let generation = 0;

/**
 * The part of a page request the count depends on, as a stable string.
 *
 * @param table - The table name.
 * @param req - The grid's page request.
 * @returns The key within one connection.
 */
function filterKey(table: string, req: Pick<IDataGridPageRequest, 'filters' | 'search'>): string {
	const filters = Object.entries(req.filters ?? {}).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
	return JSON.stringify([table, filters, req.search ?? '']);
}

/**
 * The cached total for a table and filter on one connection.
 *
 * @param endpointKey - The connection's endpoint key.
 * @param table - The table name.
 * @param req - The grid's page request.
 * @returns The total, or undefined when it must be counted (none kept, or kept for 30 seconds).
 */
export function getCachedCount(endpointKey: string, table: string, req: Pick<IDataGridPageRequest, 'filters' | 'search'>): number | undefined {
	const entry = counts.get(endpointKey)?.get(filterKey(table, req));
	if (!entry) return undefined;
	// A clock set back leaves a count dated in the future: that one is counted again too.
	const age = Date.now() - entry.at;
	return age >= 0 && age < COUNT_TTL_MS ? entry.total : undefined;
}

/**
 * Start a count: the returned function stores its total unless counts were
 * dropped while it ran, since it may then predate a write.
 *
 * @param endpointKey - The connection's endpoint key.
 * @param table - The table name.
 * @param req - The grid's page request.
 * @returns A function that stores the total.
 */
export function countRecorder(endpointKey: string, table: string, req: Pick<IDataGridPageRequest, 'filters' | 'search'>): (total: number) => void {
	const started = generation;
	const key = filterKey(table, req);
	return (total) => {
		if (generation !== started) return;
		let byKey = counts.get(endpointKey);
		if (!byKey) {
			byKey = new Map();
			counts.set(endpointKey, byKey);
		}
		byKey.delete(key);
		byKey.set(key, { total, at: Date.now() });
		if (byKey.size > MAX_PER_ENDPOINT) byKey.delete(byKey.keys().next().value as string);
	};
}

/**
 * Drop every cached count of one connection.
 *
 * @param endpointKey - The connection's endpoint key.
 */
export function invalidateCounts(endpointKey: string): void {
	generation += 1;
	counts.delete(endpointKey);
}

/** Drop every cached total for one table on one connection. */
function forgetTable(endpointKey: string, table: string): void {
	const byKey = counts.get(endpointKey);
	if (!byKey) return;
	for (const k of [...byKey.keys()]) if ((JSON.parse(k) as unknown[])[0] === table) byKey.delete(k);
}

/**
 * Whether a page agrees with a cached total: a full page ends at or before
 * the total, a short one ends at it.
 *
 * @param total - The cached total.
 * @param offset - The page's first row.
 * @param got - Rows returned, at most the page size.
 * @param size - The page size.
 * @returns True when the total still fits the page.
 */
function pageFits(total: number, offset: number, got: number, size: number): boolean {
	return got < size ? offset + got === total : offset + got <= total;
}

/**
 * Fetch one data-browser page and its total. The COUNT runs beside the page
 * when `fresh` is set or no cached total matches the table and filter, and
 * after it when the page disagrees with the cached one. Both are reads, sent
 * with their binds.
 *
 * @param session - The connection's session.
 * @param dialect - The engine dialect.
 * @param table - The table name.
 * @param tableDef - The table's reflected schema.
 * @param req - The grid's page request.
 * @param fresh - Count even when a total is cached (the view just opened).
 * @returns The page rows and the matching total.
 */
export async function fetchPageWithTotal(
	session: SqlSession,
	dialect: SqlDialect,
	table: string,
	tableDef: SqlSchemaTable,
	req: IDataGridPageRequest,
	fresh = false,
): Promise<{ rows: Record<string, unknown>[]; total: number }> {
	const key = session.endpoint.key;
	const stmts = buildPageStatements(dialect, table, tableDef, req);
	const count = async (): Promise<number | null> => {
		const record = countRecorder(key, table, req);
		const result = await session.execute(stmts.count, { params: stmts.params, idempotent: true });
		const total = Number((result.rows[0] as { total?: unknown } | undefined)?.total ?? NaN);
		if (!Number.isFinite(total)) return null;
		record(total);
		return total;
	};

	// An open drops every total cached for this table, filtered or not, so a
	// filter used in an earlier open is counted again too.
	if (fresh) forgetTable(key, table);
	const cached = getCachedCount(key, table, req);
	const [page, counted] = await Promise.all([
		session.execute(stmts.select, { params: stmts.params, idempotent: true }),
		cached === undefined ? count() : null,
	]);
	const offset = (req.page - 1) * req.size;
	const rows = page.rows;
	if (cached !== undefined && pageFits(cached, offset, rows.length, req.size)) return { rows, total: cached };
	const total = cached === undefined ? counted : await count();
	return { rows, total: total ?? rows.length };
}
