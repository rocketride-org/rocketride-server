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
// Every call is a standalone tool borrow on the endpoint's ADDRESS: the
// server resolves the publication (or the caller's own run) that answers it,
// starts a dormant engine, runs the one call on the node and releases. There
// is no token to resolve and nothing to keep alive; a direct database's
// temp pipeline is the one thing that can vanish (its idle ttl, or the server
// ending it when its connection is deleted, disabled or signed out). It is
// started again, and the call retried once when that is safe.
// =============================================================================

import type { RocketRideClient } from 'rocketride';
import { directAddressFor, revivalFor } from './resolver';
import type {
	SqlEndpoint,
	SqlExecuteResult,
	SqlProbeResult,
	SqlSchemaResponse,
	SqlSession,
	SqlDialect,
} from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The server's code for a call whose run no longer exists: it never reached a node. */
const TASK_NOT_REGISTERED = 'TASK_NOT_REGISTERED';

/** The server's code for a call whose run was stopped: it may have been under way. */
const TASK_STOPPED = 'TASK_STOPPED';

/**
 * Whether a failed call was refused because its run is gone (the server ends
 * a run whose connection was deleted, disabled or signed out), and how.
 *
 * @param err - What the call threw.
 * @returns The code, or null for any other failure.
 */
function goneRunOf(err: unknown): typeof TASK_NOT_REGISTERED | typeof TASK_STOPPED | null {
	const code = typeof err === 'object' && err !== null ? (err as { code?: unknown }).code : undefined;
	return code === TASK_NOT_REGISTERED || code === TASK_STOPPED ? code : null;
}

/** Dialects the editor knows; anything else is `unknown`. */
const KNOWN_DIALECTS: ReadonlySet<string> = new Set(['mysql', 'postgres', 'clickhouse', 'neo4j']);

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
 * The tool surface of one endpoint over the SDK's standalone tool call.
 */
class SqlToolSession implements SqlSession {
	readonly endpoint: SqlEndpoint;
	private readonly client: RocketRideClient;

	constructor(client: RocketRideClient, endpoint: SqlEndpoint) {
		this.client = client;
		this.endpoint = endpoint;
	}

	/**
	 * One tool borrow on the endpoint's address.
	 *
	 * A failed idempotent call on a direct database revives its temp
	 * pipeline once and retries: the 15-minute idle ttl can have ended it
	 * between two statements. A call refused because its run is gone (the
	 * server ends a run whose connection was deleted, disabled or signed
	 * out) revives it too, whatever the call: the fresh start looks the
	 * connection's name up again. Such a call is sent once more only when its
	 * run was gone before it reached the node (`TASK_NOT_REGISTERED`); one
	 * stopped under it is not sent twice. Anything else surfaces as thrown.
	 *
	 * A direct endpoint's address is a control id, and a revival mints a
	 * new one, so every call reads the resolver's CURRENT id for the key
	 * rather than the one this session was created with; a pipeline-bound
	 * endpoint has no entry there and keeps its pipe address.
	 *
	 * @param tool - Tool name (execute / get_schema / refresh_schema / dialect).
	 * @param input - Tool arguments.
	 * @param retryAfterRevival - Whether a revival retry is safe for this call.
	 * @returns The tool's answer.
	 */
	private async invoke<T>(tool: string, input: Record<string, unknown>, retryAfterRevival: boolean): Promise<T> {
		const call = (): Promise<T> => {
			const address = directAddressFor(this.endpoint.key) ?? this.endpoint.address;
			return this.client.tool<T>({ address, tool, nodeId: this.endpoint.nodeId, input });
		};
		try {
			return await call();
		} catch (err) {
			// Step 1: a pipeline-bound endpoint, or no revival: the failure stands
			const revive = revivalFor(this.endpoint.key);
			const gone = goneRunOf(err);
			if (!revive || (!retryAfterRevival && !gone)) throw err;

			// Step 2: the run started again (a fresh start looks the connection's name up again, and says when it
			// now finds another owner's); an idempotent call, or one whose run was gone before it reached the node,
			// is sent once more; one whose run was stopped under it is not sent twice
			await revive();
			if (!retryAfterRevival && gone !== TASK_NOT_REGISTERED) throw err;
			return await call();
		}
	}

	async execute(sql: string, opts?: { params?: unknown[]; idempotent?: boolean }): Promise<SqlExecuteResult> {
		const params = opts?.params;
		const input = params && params.length > 0 ? { sql, params } : { sql };
		return this.invoke<SqlExecuteResult>('execute', input, opts?.idempotent === true);
	}

	async getSchema(table?: string): Promise<SqlSchemaResponse> {
		return this.invoke<SqlSchemaResponse>('get_schema', table ? { table } : {}, true);
	}

	async refreshSchema(): Promise<SqlSchemaResponse> {
		try {
			return await this.invoke<SqlSchemaResponse>('refresh_schema', {}, true);
		} catch {
			// Older nodes without refresh_schema: the cached schema, marked stale
			const schema = await this.getSchema();
			return { ...schema, stale: true };
		}
	}

	async dialect(): Promise<SqlDialect> {
		const result = await this.invoke<{ dialect?: string }>('dialect', {}, true);
		return toDialect(result?.dialect);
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
