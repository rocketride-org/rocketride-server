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
// SESSION — the database tool surface of one endpoint, by address (plan 3.6)
//
// The calls are the shared explorer session's: a standalone tool borrow on
// the endpoint's address. This wrapper names the database tools and passes
// the resolver's hooks — a direct database's temp pipeline is the one
// thing that can vanish (its idle ttl, or the server ending it when its
// connection is deleted, disabled or signed out). It is started again, and
// the call retried once when that is safe (shared/explorer/session.ts). A
// transaction opens through the SDK's `database.transaction` on the same
// address, and a pipe that did not open is opened once more after a revival.
// =============================================================================

import type { DatabaseTransaction, RocketRideClient } from 'rocketride';
import { createExplorerSession } from 'shared/explorer';
import type { ExplorerSession } from 'shared/explorer';
import { invalidateCounts } from '../sql/countCache';
import { directAddressFor, revivalFor } from './resolver';
import type {
	SqlEndpoint,
	SqlExecuteResult,
	SqlGetSqlResult,
	SqlProbeResult,
	SqlSchemaResponse,
	SqlSession,
	SqlDialect,
} from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Dialects the editor knows; anything else is `unknown`. */
const KNOWN_DIALECTS: ReadonlySet<string> = new Set(['mysql', 'postgres', 'clickhouse', 'neo4j']);

/** The read tools, safe to re-run after a revival; `execute` decides per statement. */
const IDEMPOTENT_TOOLS = ['get_schema', 'refresh_schema', 'dialect'];

/**
 * Normalise a `dialect` tool answer.
 *
 * @param value - The tool's `dialect` field.
 * @returns A known dialect or `unknown`.
 */
function toDialect(value: unknown): SqlDialect {
	return typeof value === 'string' && KNOWN_DIALECTS.has(value) ? (value as SqlDialect) : 'unknown';
}

// =============================================================================
// SESSION
// =============================================================================

/**
 * The database tool surface of one endpoint over the shared explorer session.
 */
class SqlToolSession implements SqlSession {
	readonly endpoint: SqlEndpoint;
	private readonly client: RocketRideClient;
	private readonly tools: ExplorerSession;

	constructor(client: RocketRideClient, endpoint: SqlEndpoint) {
		this.endpoint = endpoint;
		this.client = client;
		this.tools = createExplorerSession(client, endpoint, {
			addressFor: directAddressFor,
			reviveFor: revivalFor,
			idempotentTools: IDEMPOTENT_TOOLS,
		});
	}

	async execute(sql: string, opts?: { params?: unknown[]; idempotent?: boolean }): Promise<SqlExecuteResult> {
		const params = opts?.params;
		const input = params && params.length > 0 ? { sql, params } : { sql };
		try {
			return await this.tools.invoke<SqlExecuteResult>('execute', input, { idempotent: opts?.idempotent === true });
		} finally {
			// Anything not marked a read may have changed row counts, even when
			// it failed (part of a batch or DDL can commit before the error).
			if (opts?.idempotent !== true) invalidateCounts(this.endpoint.key);
		}
	}

	async getSchema(table?: string): Promise<SqlSchemaResponse> {
		return this.tools.invoke<SqlSchemaResponse>('get_schema', table ? { table } : {});
	}

	async refreshSchema(): Promise<SqlSchemaResponse> {
		try {
			return await this.tools.invoke<SqlSchemaResponse>('refresh_schema', {});
		} catch {
			// Older nodes without refresh_schema: the cached schema, marked stale
			const schema = await this.getSchema();
			return { ...schema, stale: true };
		}
	}

	async dialect(): Promise<SqlDialect> {
		const result = await this.tools.invoke<{ dialect?: string }>('dialect', {});
		return toDialect(result?.dialect);
	}

	async getSql(question: string): Promise<SqlGetSqlResult> {
		return this.tools.invoke<SqlGetSqlResult>('get_sql', { question });
	}

	async transaction(): Promise<DatabaseTransaction> {
		const open = () => this.client.database.transaction({ token: directAddressFor(this.endpoint.key) ?? this.endpoint.address, nodeId: this.endpoint.nodeId });
		try {
			return await open();
		} catch (err) {
			const revive = revivalFor(this.endpoint.key);
			if (!revive) throw err;
			await revive();
			return open();
		}
	}
}

// =============================================================================
// FACTORY + PROBE
// =============================================================================

/**
 * A session for one endpoint.
 *
 * @param client - The realm's client.
 * @param endpoint - The endpoint to talk to.
 * @returns The session.
 */
export function createSqlSession(client: RocketRideClient, endpoint: SqlEndpoint): SqlSession {
	return new SqlToolSession(client, endpoint);
}

/**
 * Try the endpoint: dialect and schema in one round. The first call on a
 * dormant pipe starts its engine, so this is also what warms an endpoint.
 *
 * @param client - The realm's client.
 * @param endpoint - The endpoint to probe.
 * @returns The outcome, never thrown.
 */
export async function probeSqlEndpoint(client: RocketRideClient, endpoint: SqlEndpoint): Promise<SqlProbeResult> {
	const session = createSqlSession(client, endpoint);
	try {
		const dialect = await session.dialect();
		const schema = await session.getSchema();
		if (schema.error) {
			return { ok: false, dialect, error: schema.error };
		}
		return {
			ok: true,
			dialect,
			database: schema.database,
			tableCount: schema.tables ? Object.keys(schema.tables).length : 0,
		};
	} catch (err) {
		return { ok: false, dialect: 'unknown', error: err instanceof Error ? err.message : String(err) };
	}
}
