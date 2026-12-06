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
// SQL — ROW ESTIMATE (a table's size from catalog statistics)
// =============================================================================
//
// A catalog read is cheap where COUNT(*) scans. The figure is the engine's
// own statistic: PostgreSQL's planner reltuples, MySQL's information_schema
// TABLE_ROWS (approximate for InnoDB) and ClickHouse's system.tables
// total_rows. Other dialects have none. The table name is bound.
// =============================================================================

import type { SqlDialect } from '../connect';

/** A catalog statement and its bind values. */
export interface EstimateStatement {
	sql: string;
	params: unknown[];
}

/**
 * The catalog statement that reads a table's estimated row count.
 *
 * @param dialect - The engine dialect.
 * @param table - The table name (in the connection's current schema/database).
 * @returns The statement, or null when the dialect has no cheap estimate.
 */
export function buildEstimateStatement(dialect: SqlDialect, table: string): EstimateStatement | null {
	let sql: string;
	if (dialect === 'postgres') {
		sql =
			'SELECT CAST(c.reltuples AS BIGINT) AS estimate FROM pg_class c ' +
			'JOIN pg_namespace n ON n.oid = c.relnamespace ' +
			'WHERE c.relname = $1 AND n.nspname = current_schema()';
	} else if (dialect === 'mysql') {
		sql = 'SELECT TABLE_ROWS AS estimate FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = $1';
	} else if (dialect === 'clickhouse') {
		sql = 'SELECT total_rows AS estimate FROM system.tables WHERE database = currentDatabase() AND name = $1';
	} else {
		return null;
	}
	return { sql, params: [table] };
}

/**
 * Read the estimate from the catalog answer. PostgreSQL reports -1 (or 0)
 * for a table never analysed and ClickHouse NULL for a view, so only a
 * positive figure counts.
 *
 * @param rows - The rows the estimate statement returned.
 * @returns The estimated row count, or null when there is none.
 */
export function readEstimate(rows: unknown[]): number | null {
	const value = Number((rows[0] as { estimate?: unknown } | undefined)?.estimate ?? NaN);
	return Number.isFinite(value) && value > 0 ? Math.round(value) : null;
}
