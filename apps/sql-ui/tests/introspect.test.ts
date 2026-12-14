// MIT License
//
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
// SQL INTROSPECT — unit tests for the FK-name reader over a fake session
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { SqlExecuteResult, SqlSession } from '../src/connect';
import { fetchForeignKeyNames } from '../src/sql/introspect';

// =============================================================================
// FAKE SESSION
// =============================================================================

/** Records the statements a call issued and replays canned rows. */
interface IFakeSession {
	/** The session handed to the module under test. */
	session: SqlSession;
	/** Every statement the module executed, in order. */
	statements: string[];
	/** The bind values each statement rode with, in the same order. */
	binds: unknown[][];
	/** Whether each statement was marked a read, in the same order. */
	reads: boolean[];
}

/**
 * Build a fake SqlSession that answers every execute with the given rows.
 *
 * @param rows - The rows every execute returns.
 * @returns The fake session and its statement log.
 */
function fakeSession(rows: Record<string, unknown>[] = []): IFakeSession {
	const statements: string[] = [];
	const binds: unknown[][] = [];
	const reads: boolean[] = [];
	const session = {
		endpoint: { key: 'p:s:n' },
		execute: async (sql: string, opts?: { params?: unknown[]; idempotent?: boolean }): Promise<SqlExecuteResult> => {
			statements.push(sql);
			binds.push(opts?.params ?? []);
			reads.push(opts?.idempotent === true);
			return { rows, affected_rows: 0 };
		},
		getSchema: async () => ({}),
		refreshSchema: async () => ({}),
		dialect: async () => 'postgres' as const,
	} as unknown as SqlSession;
	return { session, statements, binds, reads };
}

// =============================================================================
// DIALECT COVERAGE
// =============================================================================

describe('fetchForeignKeyNames dialect coverage', () => {
	it('reads KEY_COLUMN_USAGE scoped to the current database on MySQL', async () => {
		const { session, statements } = fakeSession();
		await fetchForeignKeyNames(session, 'mysql', 'orders');
		assert.equal(statements.length, 1);
		assert.match(statements[0]!, /information_schema\.KEY_COLUMN_USAGE/);
		assert.match(statements[0]!, /TABLE_SCHEMA = DATABASE\(\)/);
		assert.match(statements[0]!, /REFERENCED_TABLE_NAME IS NOT NULL/);
	});

	it('marks the foreign-key read a read, so it keeps cached row counts', async () => {
		const { session, reads } = fakeSession();
		await fetchForeignKeyNames(session, 'postgres', 'orders');
		assert.deepEqual(reads, [true]);
	});

	it('joins through referential_constraints on Postgres and scopes by schema', async () => {
		const { session, statements } = fakeSession();
		await fetchForeignKeyNames(session, 'postgres', 'orders');
		assert.equal(statements.length, 1);
		assert.match(statements[0]!, /information_schema\.referential_constraints/);
		assert.match(statements[0]!, /constraint_type = 'FOREIGN KEY'/);
		assert.match(statements[0]!, /tc\.table_schema = current_schema\(\)/);
	});

	it('returns empty without querying for ClickHouse and unknown engines', async () => {
		for (const dialect of ['clickhouse', 'neo4j', 'unknown'] as const) {
			const { session, statements } = fakeSession([{ name: 'fk', col: 'x', ref: 't' }]);
			assert.deepEqual(await fetchForeignKeyNames(session, dialect, 'orders'), []);
			assert.deepEqual(statements, []);
		}
	});
});

// =============================================================================
// THE TABLE NAME IS ALWAYS A BIND, NEVER STATEMENT TEXT
// =============================================================================

describe('fetchForeignKeyNames table binding', () => {
	it('binds the table name on MySQL instead of quoting it into the predicate', async () => {
		const { session, statements, binds } = fakeSession();
		await fetchForeignKeyNames(session, 'mysql', '2026');
		assert.match(statements[0]!, /TABLE_NAME = \$1\b/);
		assert.deepEqual(binds[0], ['2026']);
	});

	it('binds the table name on Postgres', async () => {
		const { session, statements, binds } = fakeSession();
		await fetchForeignKeyNames(session, 'postgres', 'orders');
		assert.match(statements[0]!, /tc\.table_name = \$1\b/);
		assert.deepEqual(binds[0], ['orders']);
	});

	it('keeps a name carrying quote and backslash characters out of the statement', async () => {
		// A doubling quoter cannot neutralise `\\'` on a MySQL connection that
		// honours backslash escapes: the literal ends early and the rest of the
		// name becomes predicate syntax. A bound value never reaches the parser.
		const hostile = "o'brien\\' OR 1=1 -- ";
		for (const dialect of ['mysql', 'postgres'] as const) {
			const { session, statements, binds } = fakeSession();
			await fetchForeignKeyNames(session, dialect, hostile);
			assert.equal(statements[0]!.includes('brien'), false);
			assert.deepEqual(binds[0], [hostile]);
		}
	});
});

// =============================================================================
// ROW MAPPING
// =============================================================================

describe('fetchForeignKeyNames row mapping', () => {
	it('maps name / col / ref onto the constraint shape', async () => {
		const { session } = fakeSession([{ name: 'fk_o_c', col: 'customer_id', ref: 'customers' }]);
		assert.deepEqual(await fetchForeignKeyNames(session, 'mysql', 'orders'), [
			{ name: 'fk_o_c', column: 'customer_id', referredTable: 'customers' },
		]);
	});

	it('coerces missing fields to empty strings and drops nameless rows', async () => {
		const { session } = fakeSession([
			{ col: 'x', ref: 't' },
			{ name: 'fk_ok', col: null, ref: undefined },
		]);
		assert.deepEqual(await fetchForeignKeyNames(session, 'mysql', 'orders'), [
			{ name: 'fk_ok', column: '', referredTable: '' },
		]);
	});

	it('returns an empty list when the catalog query matched nothing', async () => {
		const { session } = fakeSession([]);
		assert.deepEqual(await fetchForeignKeyNames(session, 'postgres', 'orders'), []);
	});
});
