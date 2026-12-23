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
// SESSION — tool calls by address, and the revival retry of direct databases
// =============================================================================

import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'shell';
import type { DirectDatabase, SqlEndpoint } from '../src/connect';
import { createSqlSession } from '../src/connect/session';
import { resolveEndpoint } from '../src/connect/resolver';
import { setDirectAppId } from '../src/connect';
import { applySavedDatabases, resetSavedDatabases } from '../src/connect/savedDatabases';
import { countRecorder, getCachedCount } from '../src/sql/countCache';
import { applyStatements, createLocalSqlEnv } from '../src/sqlEnv';

// =============================================================================
// FAKES
// =============================================================================

/** One recorded `client.tool()` call. */
interface IToolCall {
	address: string;
	nodeId: string;
	tool: string;
	input: Record<string, unknown>;
}

/** The fake client and what it recorded. */
interface IFakeClient {
	client: RocketRideClient;
	calls: IToolCall[];
	/** How many times `use()` started (or revived) a temp pipeline. */
	starts: number;
}

/** A pipeline-bound endpoint: no revival exists for it. */
const ENDPOINT: SqlEndpoint = {
	key: 'acme.p1:db_1',
	address: 'acme.p1',
	pipelineName: 'Pipeline A',
	nodeId: 'db_1',
	nodeName: 'Orders DB',
};

/** A direct database: its temp pipeline can be revived. */
const DIRECT: DirectDatabase = {
	id: 'c1',
	name: 'Shop',
	mode: 'direct',
	provider: 'rocketride.db_mysql',
	connection: { type: 'mysql', name: 'Shop DB', level: 'user' },
	database: 'shop',
};

/** What a fake start answers of its run: started, its database node on the person's own connection the record names. */
const BOUND = { converged: 'started', credentials: { db_mysql_1: { id: 'db-k1', name: 'Shop DB', level: 'user' } } };

/** The signed-in account a fake client answers: its organization's developer id names a temp pipeline's namespace. */
const ACCOUNT = () => ({ organization: { developerId: 'acme' } });

// A revival starts the record as the realm's list holds it now, and refuses
// one the list no longer holds: the realm resolving a direct database
// holds its record, so these tests do too.
before(() => applySavedDatabases({ databases: [DIRECT], outdated: [] }));
after(() => resetSavedDatabases());

/**
 * Build a fake client whose `tool()` answers through `behave` and whose
 * `use()` starts a temp pipeline at the address `acme.sqldb-c1.tools_1`.
 *
 * @param behave - Answer (or throw) per recorded call and its index.
 * @returns The fake and its records.
 */
function fakeClient(behave: (call: IToolCall, index: number) => unknown): IFakeClient {
	const calls: IToolCall[] = [];
	const state = { starts: 0 };
	const client = {
		getAccountInfo: ACCOUNT,
		getService: async () => ({ properties: [{ name: 'database', path: 'database' }] }),
		use: async () => {
			state.starts += 1;
			return { token: 'acme.sqldb-c1.tools_1', ...BOUND };
		},
		terminate: async () => undefined,
		tool: async ({ address, nodeId, tool, input }: { address: string; nodeId: string; tool: string; input: Record<string, unknown> }) => {
			const call: IToolCall = { address, nodeId, tool, input };
			calls.push(call);
			return behave(call, calls.length - 1);
		},
	} as unknown as RocketRideClient;
	return {
		client,
		calls,
		get starts() {
			return state.starts;
		},
	};
}

/** Fail the first call, answer `result` afterwards. */
const failFirst = (result: unknown) => (_call: IToolCall, index: number): unknown => {
	if (index === 0) throw new Error('tool call failed');
	return result;
};

// =============================================================================
// ADDRESSING
// =============================================================================

describe('tool calls by address', () => {
	it('makes every call on the endpoint address and node, with no token lookup', async () => {
		const fake = fakeClient(() => ({ rows: [], affected_rows: 0 }));
		const session = createSqlSession(fake.client, ENDPOINT);
		await session.execute('SELECT 1');
		await session.getSchema('orders');
		assert.deepEqual(
			fake.calls.map((c) => [c.address, c.nodeId, c.tool]),
			[['acme.p1', 'db_1', 'execute'], ['acme.p1', 'db_1', 'get_schema']],
		);
		assert.deepEqual(fake.calls[1]!.input, { table: 'orders' });
	});

	it('forwards bind params and omits the field entirely when there is nothing to bind', async () => {
		const fake = fakeClient(() => ({ rows: [], affected_rows: 0 }));
		const session = createSqlSession(fake.client, ENDPOINT);
		await session.execute('SELECT * FROM t WHERE a = $1', { params: ['x'] });
		await session.execute('SELECT 1', { params: [] });
		await session.execute('SELECT 2');
		assert.deepEqual(fake.calls[0]!.input, { sql: 'SELECT * FROM t WHERE a = $1', params: ['x'] });
		assert.deepEqual(fake.calls[1]!.input, { sql: 'SELECT 1' });
		assert.deepEqual(fake.calls[2]!.input, { sql: 'SELECT 2' });
	});

	it('maps an unrecognised dialect string to unknown', async () => {
		const fake = fakeClient(() => ({ dialect: 'duckdb' }));
		assert.equal(await createSqlSession(fake.client, ENDPOINT).dialect(), 'unknown');
	});
});

// =============================================================================
// RETRY POLICY
// =============================================================================

describe('retry policy', () => {
	it('never retries on a pipeline-bound endpoint: the server starts a dormant engine itself', async () => {
		const fake = fakeClient(failFirst({ rows: [], affected_rows: 0 }));
		const session = createSqlSession(fake.client, ENDPOINT);
		await assert.rejects(session.execute('SELECT 1', { idempotent: true }), /tool call failed/);
		assert.equal(fake.calls.length, 1);
	});

	it('does NOT re-send a statement that was not marked idempotent, even with a revival at hand', async () => {
		const fake = fakeClient(failFirst({ rows: [], affected_rows: 1 }));
		const endpoint = await resolveEndpoint(fake.client, DIRECT);
		const session = createSqlSession(fake.client, endpoint);
		await assert.rejects(session.execute("INSERT INTO orders (id) VALUES ('x')"), /tool call failed/);
		assert.equal(fake.calls.length, 1);
		assert.equal(fake.starts, 1);
	});

	it('a statement refused because its run is gone (the server ended it) starts the run again and is sent once more: it never ran', async () => {
		const gone = (_call: IToolCall, index: number): unknown => {
			if (index === 0) throw Object.assign(new Error('the task is not registered'), { code: 'TASK_NOT_REGISTERED' });
			return { rows: [], affected_rows: 1 };
		};
		const fake = fakeClient(gone);
		const endpoint = await resolveEndpoint(fake.client, DIRECT);
		const result = await createSqlSession(fake.client, endpoint).execute("INSERT INTO orders (id) VALUES ('x')").catch((error: unknown) => (error as Error).message);
		assert.deepEqual(result, { rows: [], affected_rows: 1 });
		assert.deepEqual([fake.calls.length, fake.starts], [2, 2]);
	});

	it('a statement whose run was stopped under it starts the run again for the next one, and is not sent twice', async () => {
		const stopped = (_call: IToolCall, index: number): unknown => {
			if (index === 0) throw Object.assign(new Error('the task was stopped'), { code: 'TASK_STOPPED' });
			return { rows: [], affected_rows: 1 };
		};
		const fake = fakeClient(stopped);
		const endpoint = await resolveEndpoint(fake.client, DIRECT);
		await assert.rejects(createSqlSession(fake.client, endpoint).execute("INSERT INTO orders (id) VALUES ('x')"), /stopped/);
		assert.deepEqual([fake.calls.length, fake.starts], [1, 2]);
	});

	it('revives a direct database once and retries an idempotent statement on the same address', async () => {
		const fake = fakeClient(failFirst({ rows: [{ id: 1 }], affected_rows: 0 }));
		const endpoint = await resolveEndpoint(fake.client, DIRECT);
		assert.equal(endpoint.address, 'acme.sqldb-c1.tools_1');
		const session = createSqlSession(fake.client, endpoint);
		const result = await session.execute('SELECT * FROM orders', { idempotent: true });
		assert.deepEqual(result, { rows: [{ id: 1 }], affected_rows: 0 });
		assert.deepEqual(fake.calls.map((c) => c.address), ['acme.sqldb-c1.tools_1', 'acme.sqldb-c1.tools_1']);
		assert.equal(fake.starts, 2);
	});

	it('retries get_schema and dialect after a revival', async () => {
		for (const run of [
			{ call: (s: ReturnType<typeof createSqlSession>) => s.getSchema(), tool: 'get_schema', result: { tables: {} } },
			{ call: (s: ReturnType<typeof createSqlSession>) => s.dialect(), tool: 'dialect', result: { dialect: 'mysql' } },
		]) {
			const fake = fakeClient(failFirst(run.result));
			const endpoint = await resolveEndpoint(fake.client, DIRECT);
			await run.call(createSqlSession(fake.client, endpoint));
			assert.deepEqual(fake.calls.map((c) => c.tool), [run.tool, run.tool]);
			assert.equal(fake.starts, 2);
		}
	});

	it('revives a direct database under the app that opened it, after the shell switched apps', async () => {
		const appIds: Array<string | undefined> = [];
		let toolCalls = 0;
		const client = {
			getAccountInfo: ACCOUNT,
			getService: async () => ({ properties: [{ name: 'database', path: 'database' }] }),
			use: async (spec: { appId?: string }) => {
				appIds.push(spec.appId);
				return { token: 'acme.sqldb-c1.tools_1', ...BOUND };
			},
			terminate: async () => undefined,
			tool: async () => {
				toolCalls += 1;
				if (toolCalls === 1) throw new Error('tool call failed');
				return { rows: [], affected_rows: 0 };
			},
		} as unknown as RocketRideClient;
		try {
			setDirectAppId('acme.appA');
			const endpoint = await resolveEndpoint(client, DIRECT);
			setDirectAppId('acme.appB');
			await createSqlSession(client, endpoint).execute('SELECT 1', { idempotent: true });
			assert.deepEqual(appIds, ['acme.appA', 'acme.appA']);
		} finally {
			setDirectAppId(undefined);
		}
	});
});

// =============================================================================
// refreshSchema FALLBACK
// =============================================================================

describe('refreshSchema fallback', () => {
	it('returns the refresh tool result unflagged when the node has the tool', async () => {
		const fake = fakeClient(() => ({ database: 'shop', tables: { orders: { columns: [] } } }));
		const schema = await createSqlSession(fake.client, ENDPOINT).refreshSchema();
		assert.equal(schema.stale, undefined);
		assert.deepEqual(fake.calls.map((c) => c.tool), ['refresh_schema']);
	});

	it('falls back to get_schema and flags the result stale, whatever the error says', async () => {
		for (const message of ['tool.invoke: refresh_schema not owned', 'socket hang up', '']) {
			const fake = fakeClient((call) => {
				if (call.tool === 'refresh_schema') throw new Error(message);
				return { database: 'shop', tables: {} };
			});
			const schema = await createSqlSession(fake.client, ENDPOINT).refreshSchema();
			assert.equal(schema.stale, true);
			assert.equal(schema.database, 'shop');
			assert.deepEqual(fake.calls.map((c) => c.tool), ['refresh_schema', 'get_schema']);
		}
	});

	it('spends the revival retry on refresh_schema before falling back', async () => {
		const fake = fakeClient((call) => {
			if (call.tool === 'refresh_schema') throw new Error('tool call failed');
			return { database: 'shop', tables: {} };
		});
		const endpoint = await resolveEndpoint(fake.client, DIRECT);
		const schema = await createSqlSession(fake.client, endpoint).refreshSchema();
		assert.equal(schema.stale, true);
		assert.deepEqual(fake.calls.map((c) => c.tool), ['refresh_schema', 'refresh_schema', 'get_schema']);
	});

	it('surfaces the fallback failure when get_schema fails too', async () => {
		const fake = fakeClient((call) => {
			throw new Error(call.tool === 'get_schema' ? 'reflection is down' : 'no such tool');
		});
		await assert.rejects(createSqlSession(fake.client, ENDPOINT).refreshSchema(), /reflection is down/);
	});
});

// =============================================================================
// DATA BROWSER — cached counts
// =============================================================================

describe('data browser counts', () => {
	const REQ = { page: 1, size: 50, sort: [], filters: { code: 'x' } };

	it('keeps cached counts across reads and drops them after a write, failed or not', async () => {
		let fail = false;
		const fake = fakeClient(() => {
			if (fail) throw new Error('lock timeout');
			return { rows: [], affected_rows: 1 };
		});
		const session = createSqlSession(fake.client, ENDPOINT);
		const otherKey = 'acme.p2:db_1';
		countRecorder(otherKey, 'orders', REQ)(9);

		countRecorder(ENDPOINT.key, 'orders', REQ)(5);
		await session.execute('SELECT 1', { idempotent: true });
		assert.equal(getCachedCount(ENDPOINT.key, 'orders', REQ), 5);
		await session.execute('DELETE FROM orders WHERE id = 1');
		assert.equal(getCachedCount(ENDPOINT.key, 'orders', REQ), undefined);

		countRecorder(ENDPOINT.key, 'orders', REQ)(4);
		fail = true;
		await assert.rejects(session.execute('ALTER TABLE orders ADD c INT'), /lock timeout/);
		assert.equal(getCachedCount(ENDPOINT.key, 'orders', REQ), undefined);
		assert.equal(getCachedCount(otherKey, 'orders', REQ), 9);
	});
});

// =============================================================================
// TRANSACTIONS
// =============================================================================

describe('transactions', () => {
	/** A record of its own for the hold test: earlier tests leave holds on DIRECT. */
	const TX: DirectDatabase = { ...DIRECT, id: 'c-tx' };

	before(() => applySavedDatabases({ databases: [DIRECT, TX], outdated: [] }));
	after(() => applySavedDatabases({ databases: [DIRECT], outdated: [] }));

	it('opens a pipe that failed to open once more after a revival', async () => {
		const opened: Array<{ token: string; nodeId?: string }> = [];
		const fake = fakeClient(() => undefined);
		Object.assign(fake.client, {
			database: {
				transaction: async (options: { token: string; nodeId?: string }) => {
					opened.push(options);
					if (opened.length === 1) throw new Error('pipe open failed');
					return {};
				},
			},
		});
		const endpoint = await resolveEndpoint(fake.client, DIRECT);
		await createSqlSession(fake.client, endpoint).transaction();
		assert.equal(fake.starts, 2);
		assert.deepEqual(opened, [
			{ token: 'acme.sqldb-c1.tools_1', nodeId: 'db_mysql_1' },
			{ token: 'acme.sqldb-c1.tools_1', nodeId: 'db_mysql_1' },
		]);
	});

	it('holds a direct database for the whole apply: a release meanwhile does not stop its pipeline', async () => {
		const terminated: string[] = [];
		let terminatedDuringApply: string[] | undefined;
		const fake = fakeClient(() => undefined);
		const env = createLocalSqlEnv(fake.client);
		const endpoint = await env.resolveEndpoint(TX);
		Object.assign(fake.client, {
			terminate: async (token: string) => void terminated.push(token),
			database: {
				transaction: async () => ({
					query: async () => {
						// The document closes, or the sidebar deletes the record, mid-apply
						env.releaseEndpoint(endpoint.key);
						terminatedDuringApply = [...terminated];
						return { rows: [], affected_rows: 1 };
					},
					commit: async () => ({ ok: true }),
				}),
			},
		});
		const result = await applyStatements(env, endpoint, 'postgres', [{ sql: 'INSERT INTO t VALUES (1)' }]);
		assert.equal(result.outcome, 'applied');
		assert.deepEqual(terminatedDuringApply, []);
		assert.deepEqual(terminated, ['acme.sqldb-c1.tools_1']);
	});
});
