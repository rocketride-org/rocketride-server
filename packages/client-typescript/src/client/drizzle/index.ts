/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Drizzle ORM over RocketRide pipes — the `rocketride/drizzle` entry point.
 *
 * This module (and only this module) imports drizzle-orm at runtime; it is a
 * separate package export so apps that never use the ORM pay nothing for it.
 */

import { DefaultLogger } from 'drizzle-orm/logger';
import { PgDatabase, PgDialect } from 'drizzle-orm/pg-core';
import { createTableRelationsHelpers, extractTablesRelationalConfig, type RelationalSchemaConfig, type TablesRelationalConfig } from 'drizzle-orm/relations';
import type { DrizzleConfig } from 'drizzle-orm/utils';
import type { DatabaseTransaction, DrizzleDatabaseLike } from '../database.js';
import { PipesSession, type PipesQueryResultHKT, type PipesTransactionTransport, type PipesTransport } from './session.js';

export * from './session.js';

/** A Drizzle database instance whose SQL transports over a RocketRide pipe. */
export type RocketRideDrizzle<TSchema extends Record<string, unknown> = Record<string, never>> = PgDatabase<PipesQueryResultHKT, TSchema>;

export interface DrizzleOverPipesOptions {
	/** The SDK transport — pass `client.database` (or any `DrizzleDatabaseLike`). */
	client: DrizzleDatabaseLike;
	/** Pipeline token for authentication and resource access. */
	token: string;
	/** Target database node id; pins queries and transactions to one node. */
	nodeId?: string;
}

/**
 * Reject object rows where positional rows were requested.
 *
 * An engine that predates `row_mode` ignores the unknown argument and answers
 * with object rows and the correct row count. Drizzle reads those positionally,
 * so every column resolves to `undefined` and `select()` yields `[{}, {}, ...]`
 * — the right number of empty records, with no error anywhere. The SDK and the
 * engine ship on separate trains and there is no capability negotiation, so
 * fail loudly on the skew instead of returning silently wrong data.
 */
function assertPositionalRows(rows: readonly unknown[]): asserts rows is unknown[][] {
	if (rows.length > 0 && !Array.isArray(rows[0])) {
		throw new Error(
			'The database node returned object rows for a positional query, which means it does not '
			+ 'support `row_mode`. rocketride/drizzle requires it; upgrade the RocketRide engine '
			+ 'serving this database node.',
		);
	}
}

/** What `db.transaction()` answers when the transport handed to `drizzle()` cannot open a transaction. */
const NO_TRANSACTION =
	'This database transport has no transaction(): a transaction runs on a pipe of its own, which ' +
	'client.database.transaction() opens. Pass client.database as drizzle({ client }).';

/** What a begin on a transaction's own transport answers: Drizzle nests with savepoints, never a second begin. */
const ALREADY_IN_TRANSACTION =
	'A transaction is already open on this pipe: nest with tx.transaction(), which takes a savepoint.';

/** One statement as both transports send it: the SQL, its bind values, and positional rows when asked for. */
type StatementRunner = (options: { sql: string; params?: unknown[]; rowMode?: 'array' }) => Promise<{ rows: unknown[]; affected_rows: number }>;

/**
 * Run one Drizzle statement through either transport, in the row shape the statement's mapper reads.
 *
 * @param run - Sends the statement: standalone (`db.query`) or on a transaction's pipe (`tx.query`).
 * @param sqlText - The statement.
 * @param params - Its bind values.
 * @param method - `'all'` for positional rows (selects), `'execute'` for object rows.
 * @returns The rows and the affected-row count.
 */
async function runStatement(run: StatementRunner, sqlText: string, params: unknown[], method: 'all' | 'execute'): Promise<{ rows: unknown[]; affectedRows: number }> {
	// Step 1: no params key when there is nothing to bind
	const options = { sql: sqlText, params: params.length > 0 ? params : undefined };

	// Step 2: selects map positionally, so their rows must come back as arrays (and an engine that ignores
	// row_mode must fail loudly, not map every column to undefined)
	if (method === 'all') {
		const res = await run({ ...options, rowMode: 'array' });
		assertPositionalRows(res.rows);
		return { rows: res.rows, affectedRows: res.affected_rows ?? 0 };
	}

	// Step 3: everything else reads object rows and the affected count
	const res = await run(options);
	return { rows: res.rows, affectedRows: res.affected_rows ?? 0 };
}

/**
 * The transport of one transaction: its statements run on the transaction's pipe.
 *
 * @param tx - The begun transaction.
 * @returns A transport whose `commit`/`rollback` end the transaction and close its pipe.
 */
function makeTransactionTransport(tx: DatabaseTransaction): PipesTransactionTransport {
	return {
		query: (sqlText, params, method) => runStatement((options) => tx.query(options), sqlText, params, method),
		async begin() {
			// Drizzle's nested transactions are savepoints (PipesTransaction.transaction); a second begin is a bug
			throw new Error(ALREADY_IN_TRANSACTION);
		},
		async commit() {
			await tx.commit();
		},
		async rollback() {
			await tx.rollback();
		},
	};
}

/**
 * The transport of a Drizzle database: standalone statements, and a pipe of its own per transaction.
 *
 * @param db - The SDK transport (`client.database`).
 * @param token - Pipeline token every statement and transaction targets.
 * @param nodeId - Target database node id ('' or undefined broadcasts).
 * @returns The transport.
 */
function makeTransport(db: DrizzleDatabaseLike, token: string, nodeId?: string): PipesTransport {
	return {
		query: (sqlText, params, method) => runStatement((options) => db.query({ token, nodeId, ...options }), sqlText, params, method),
		async begin() {
			// Step 1: only a transport that opens transactions on a pipe can begin one; the session-id members are refused
			if (typeof db.transaction !== 'function') {
				throw new Error(NO_TRANSACTION);
			}

			// Step 2: the transaction's own pipe, begun; its statements ride the transport returned
			return makeTransactionTransport(await db.transaction({ token, nodeId }));
		},
	};
}

/**
 * Build a Drizzle ORM instance that transports its SQL over a RocketRide
 * pipeline (via the `execute` tool function) instead of a TCP socket. Full
 * transaction support: each `db.transaction()` runs on a pipe of its own
 * (`client.database.transaction()`: `begin`, its statements, then `commit` or
 * `rollback`, then the pipe's close), with isolation/access-mode config and
 * nested savepoints, which the database node maps onto nested transactions.
 * A transaction's pipe is reaped by the server after 60 seconds without a
 * call, rolling it back; the driver sends no keepalive.
 *
 * The target database node must have `allow_execute: true` in its pipeline
 * configuration; the same flag gates transactions.
 *
 * `drizzle-orm` is an optional peer dependency with zero Node-builtin
 * requirements, so this entry point is browser-bundle safe.
 *
 * @param options.client - The SDK transport — pass `client.database`.
 * @param options.token - Pipeline token for authentication.
 * @param options.nodeId - Target database node id (pins transactions to one node).
 * @returns A Drizzle `PgDatabase` ready for queries and transactions.
 */
export function drizzle<TSchema extends Record<string, unknown> = Record<string, never>>(
	options: DrizzleOverPipesOptions & DrizzleConfig<TSchema>,
): RocketRideDrizzle<TSchema> {
	const { client, token, nodeId, ...config } = options;
	const dialect = new PgDialect({ casing: config.casing });
	let logger;
	if (config.logger === true) {
		logger = new DefaultLogger();
	} else if (config.logger !== false) {
		logger = config.logger;
	}

	let schema: RelationalSchemaConfig<TablesRelationalConfig> | undefined;
	if (config.schema) {
		const tablesConfig = extractTablesRelationalConfig(config.schema, createTableRelationsHelpers);
		schema = {
			fullSchema: config.schema,
			schema: tablesConfig.tables,
			tableNamesMap: tablesConfig.tableNamesMap,
		};
	}

	const transport = makeTransport(client, token, nodeId);
	const session = new PipesSession(transport, dialect, schema, { logger, cache: config.cache });
	return new PgDatabase(dialect, session, schema) as RocketRideDrizzle<TSchema>;
}
