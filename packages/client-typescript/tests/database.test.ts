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

import { describe, it, expect, jest } from '@jest/globals';
import { DatabaseApi, DatabaseDialect, type DatabaseTransaction } from '../src/client/database';
import { PipeException } from '../src/client/exceptions';

// Compile-time regression check (CodeRabbit, PR #1908): a caller holding a
// union-typed rowMode must be able to call query() — never executed.
async function _rowModeUnionCompiles(db: DatabaseApi, tx: DatabaseTransaction, rowMode: 'object' | 'array'): Promise<void> {
	void (await db.query({ token: 't', sql: 'select 1', rowMode }));
	void (await tx.query({ sql: 'select 1', rowMode }));
}
void _rowModeUnionCompiles;

/** One fake data pipe: what was sent on it, and how often it was opened and closed. */
interface FakePipe {
	token: string;
	mimeType: string | undefined;
	calls: Array<{ tool: string; nodeId: string; input: Record<string, unknown> }>;
	opens: number;
	closes: number;
}

/**
 * A fake client: standalone tool calls on `tool`, and pipes that record their tool calls.
 *
 * @param fail - Tools whose call on a pipe rejects with the given error.
 * @param held - Tools whose answer on a pipe waits for the given promise; `close` holds the pipe's close the same way.
 * @param beginNode - The node id `begin` answers with, as a server that names it does.
 * @returns The client and every pipe it made.
 */
function fakeClient(fail: Record<string, Error> = {}, held: Partial<Record<string, Promise<void>>> = {}, beginNode?: string) {
	const pipes: FakePipe[] = [];
	const tool = jest.fn(async (a: unknown) => ({ ok: true, a }));
	const pipe = jest.fn(async (token: string, _objinfo: Record<string, unknown>, mimeType?: string) => {
		// Each pipe records its tool calls, its open and its closes
		const record: FakePipe = { token, mimeType, calls: [], opens: 0, closes: 0 };
		pipes.push(record);
		return {
			open: async () => {
				record.opens += 1;
			},
			tool: async (name: string, nodeId: string, input: Record<string, unknown>) => {
				// Recorded first, a failing or held call too; begin names its node when the fake was given one
				record.calls.push({ tool: name, nodeId, input });
				if (held[name]) await held[name];
				if (fail[name]) throw fail[name];
				if (name === 'begin' && beginNode !== undefined) return { ok: true, nodeId: beginNode };
				return name === 'execute' ? { rows: [{ n: 1 }], affected_rows: 0 } : { ok: true };
			},
			close: async () => {
				// A held close is counted once it has ended
				if (held.close) await held.close;
				record.closes += 1;
				return {};
			},
		};
	});
	return { client: { tool, pipe } as any, tool, pipe, pipes };
}

/**
 * A promise the test settles by hand, to hold a fake's call under way while it checks what waits for it.
 *
 * @returns The promise, and `release()` that resolves it.
 */
function deferred() {
	let release: () => void = () => undefined;
	const promise = new Promise<void>((resolve) => {
		release = resolve;
	});
	return { promise, release };
}

/** Let every promise the code under test can settle without the fake settle. */
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

/** The tool names called on a fake pipe, in order. */
const toolsOf = (p: FakePipe) => p.calls.map((c) => c.tool);

/** A client whose `dialect` tool answers `answer`; returns the API and the recorded calls. */
function dialectClient(answer: unknown) {
	const tool = jest.fn(async (_args: { token: string; tool: string; nodeId?: string }) => answer);
	return { db: new DatabaseApi({ tool } as any), tool };
}

describe('DatabaseApi.dialectName', () => {
	it.each(['postgres', 'mysql', 'neo4j', 'arango'])("returns '%s' as the node names it", async (name) => {
		const { db, tool } = dialectClient({ dialect: name });
		await expect(db.dialectName({ token: 't', nodeId: 'n1' })).resolves.toBe(name);
		expect(tool.mock.calls[0][0]).toEqual({ token: 't', tool: 'dialect', nodeId: 'n1' });
	});

	it('passes through an identifier no SDK type lists', async () => {
		const { db } = dialectClient({ dialect: 'cockroach' });
		await expect(db.dialectName({ token: 't' })).resolves.toBe('cockroach');
	});

	it.each([[{ dialect: '' }], [{ dialect: '   ' }], [{ dialect: 7 }], [{}], [undefined]])('refuses an answer with no identifier: %j', async (answer) => {
		const { db } = dialectClient(answer);
		await expect(db.dialectName({ token: 't' })).rejects.toThrow('Unexpected dialect response from pipeline');
	});

	it('refuses an empty token before any call', async () => {
		const { db, tool } = dialectClient({ dialect: 'arango' });
		await expect(db.dialectName({ token: ' ' })).rejects.toThrow('token must be a non-empty string');
		expect(tool).not.toHaveBeenCalled();
	});
});

describe('DatabaseApi.dialect', () => {
	it('keeps its three members', async () => {
		const { db } = dialectClient({ dialect: 'neo4j' });
		await expect(db.dialect({ token: 't' })).resolves.toBe(DatabaseDialect.NEO4J);
	});

	it('refuses a database its enum does not list, pointing to dialectName()', async () => {
		const { db } = dialectClient({ dialect: 'arango' });
		await expect(db.dialect({ token: 't' })).rejects.toThrow('call dialectName()');
	});

	it('refuses no answer without pointing to dialectName()', async () => {
		const { db } = dialectClient({});
		await expect(db.dialect({ token: 't' })).rejects.toThrow(/^Unexpected dialect response from pipeline: \{\}$/);
	});
});

describe('DatabaseApi.query (standalone)', () => {
	it('forwards sql, params and nodeId as one tool call, with no pipe', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await db.query({ token: 't', sql: 'SELECT $1', params: [1], nodeId: 'n1' });
		expect(f.tool).toHaveBeenCalledWith({ token: 't', tool: 'execute', nodeId: 'n1', input: { sql: 'SELECT $1', params: [1] } });
		expect(f.pipe).not.toHaveBeenCalled();
	});

	it('forwards named params for graph nodes', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const rows = [{ id: 1, name: 'a "b"' }];
		await db.query({ token: 't', sql: 'UNWIND $rows AS r CREATE (:Item {id: r.id})', params: { rows }, nodeId: 'g1' });
		expect(f.tool).toHaveBeenCalledWith({
			token: 't',
			tool: 'execute',
			nodeId: 'g1',
			input: { sql: 'UNWIND $rows AS r CREATE (:Item {id: r.id})', params: { rows } },
		});
	});

	it('named params do not type-check with rowMode array', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		// Graph nodes return row objects, so named params never yield positional rows.
		// @ts-expect-error named (graph) params pair with rowMode 'object' only
		await db.query({ token: 't', sql: 'MATCH (n) RETURN n', params: { a: 1 }, rowMode: 'array' });
	});

	it('omits params and row_mode when not provided', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await db.query({ token: 't', sql: 'SELECT 1' });
		expect(f.tool).toHaveBeenCalledWith({ token: 't', tool: 'execute', nodeId: undefined, input: { sql: 'SELECT 1' } });
	});

	it('forwards row_mode: array in the tool input', async () => {
		const f = fakeClient();
		f.tool.mockResolvedValueOnce({ rows: [[1, 'x']], affected_rows: 0 } as any);
		const db = new DatabaseApi(f.client);
		const res = await db.query({ token: 't', sql: 'SELECT 1', rowMode: 'array' });
		expect(f.tool).toHaveBeenCalledWith({ token: 't', tool: 'execute', nodeId: undefined, input: { sql: 'SELECT 1', row_mode: 'array' } });
		expect(res.rows).toEqual([[1, 'x']]);
	});
});

describe('the removed session-id API is refused client-side', () => {
	it('query with a sessionId rejects naming transaction(), and sends nothing', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await expect(db.query({ token: 't', sql: 'SELECT 1', sessionId: 's1' })).rejects.toThrow(/sessionId.*client\.database\.transaction/);
		expect(f.tool).not.toHaveBeenCalled();
		expect(f.pipe).not.toHaveBeenCalled();
	});

	it('beginTransaction rejects naming transaction(), and opens nothing', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await expect(db.beginTransaction({ token: 't', nodeId: 'n1' })).rejects.toThrow('client.database.transaction');
		expect(f.tool).not.toHaveBeenCalled();
		expect(f.pipe).not.toHaveBeenCalled();
	});

	it('commit and rollback by session id reject naming tx.commit() / tx.rollback()', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await expect(db.commit({ token: 't', sessionId: 's1', nodeId: 'n1' })).rejects.toThrow('tx.commit()');
		await expect(db.rollback({ token: 't', sessionId: 's1', nodeId: 'n1' })).rejects.toThrow('tx.rollback()');
		expect(f.tool).not.toHaveBeenCalled();
		expect(f.pipe).not.toHaveBeenCalled();
	});
});

describe('DatabaseApi.transaction', () => {
	it('opens one pipe, sends begin, the statements and commit on it, then closes it', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't', nodeId: 'n1' });
		expect(tx.isOpen).toBe(true);
		const res = await tx.query({ sql: 'INSERT INTO t VALUES ($1)', params: [42] });
		expect(res).toEqual({ rows: [{ n: 1 }], affected_rows: 0 });
		await expect(tx.commit()).resolves.toEqual({ ok: true });

		// One pipe on the token, opened as text, carrying all three calls with no session id, closed once
		expect(f.pipes).toHaveLength(1);
		const p = f.pipes[0];
		expect(p.token).toBe('t');
		expect(p.mimeType).toBe('text/plain');
		expect(p.opens).toBe(1);
		expect(toolsOf(p)).toEqual(['begin', 'execute', 'commit']);
		expect(p.calls.every((c) => c.nodeId === 'n1')).toBe(true);
		expect(p.calls.map((c) => c.input)).toEqual([{}, { sql: 'INSERT INTO t VALUES ($1)', params: [42] }, {}]);
		expect(p.closes).toBe(1);
		expect(f.tool).not.toHaveBeenCalled();
		expect(tx.isOpen).toBe(false);
	});

	it('forwards row_mode: array on the pipe', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await tx.query({ sql: 'SELECT 1', rowMode: 'array' });
		expect(f.pipes[0].calls[1]).toEqual({ tool: 'execute', nodeId: '', input: { sql: 'SELECT 1', row_mode: 'array' } });
		await tx.close();
	});

	it('rollback is sent on the pipe, which is then closed', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await expect(tx.rollback()).resolves.toEqual({ ok: true });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'rollback']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it('the callback form commits when the callback resolves and returns its result', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const out = await db.transaction({ token: 't' }, async (tx) => {
			await tx.query({ sql: 'INSERT INTO t VALUES (1)' });
			return 'done';
		});
		expect(out).toBe('done');
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'execute', 'commit']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it('an error in a statement rolls back, closes the pipe, and reaches the caller', async () => {
		const f = fakeClient({ execute: new Error('duplicate key value') });
		const db = new DatabaseApi(f.client);
		await expect(
			db.transaction({ token: 't' }, async (tx) => {
				await tx.query({ sql: 'INSERT INTO t VALUES (1)' });
			})
		).rejects.toThrow('duplicate key value');
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'execute', 'rollback']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it("a failing rollback never replaces the callback's error, and the pipe is still closed", async () => {
		const f = fakeClient({ rollback: new Error('Pipe 3 is not open') });
		const db = new DatabaseApi(f.client);
		await expect(
			db.transaction({ token: 't' }, async () => {
				throw new Error('the callback failed');
			})
		).rejects.toThrow('the callback failed');
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'rollback']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it('a refused begin closes the pipe before the error is thrown', async () => {
		const f = fakeClient({ begin: new Error('execute tool is disabled for this node') });
		const db = new DatabaseApi(f.client);
		await expect(db.transaction({ token: 't' })).rejects.toThrow('execute tool is disabled');
		expect(toolsOf(f.pipes[0])).toEqual(['begin']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it('a commit refused before the database applied it closes the pipe; a later rollback resolves ok without a call', async () => {
		// The server answers the commit with a refusal it made before COMMIT reached the database
		const refused = new PipeException({ message: 'commit refused: an earlier statement failed', code: 'TRANSACTION_NOT_COMMITTED' });
		const f = fakeClient({ commit: refused });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await expect(tx.commit()).rejects.toThrow('commit refused');
		expect(f.pipes[0].closes).toBe(1);
		await expect(tx.rollback()).resolves.toEqual({ ok: true });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'commit']);
	});

	it.each(['execute', 'commit', 'rollback'])('a transaction whose idle pipe was reaped ended rolled back (first call after it: %s)', async (call) => {
		const reaped = new PipeException({ message: 'Tool pipe with id 1 not found', code: 'PIPE_RECLAIMED' });
		const f = fakeClient({ [call]: reaped });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		if (call !== 'rollback') {
			await expect(call === 'execute' ? tx.query({ sql: 'select 1' }) : tx.commit()).rejects.toThrow('not found');
			expect(tx.isOpen).toBe(false);
		}
		await expect(tx.rollback()).resolves.toEqual({ ok: true });
		expect(tx.isOpen).toBe(false);
		expect(toolsOf(f.pipes[0])).toEqual(['begin', call]);
		expect(f.pipes[0].closes).toBe(1);
	});

	it.each(['execute', 'commit'])('a callback that swallows the reclaim still rejects with it (call: %s)', async (call) => {
		// The callback's earlier statements were rolled back: resolving would read as a commit
		const reaped = new PipeException({ message: 'Tool pipe with id 1 not found', code: 'PIPE_RECLAIMED' });
		const f = fakeClient({ [call]: reaped });
		const db = new DatabaseApi(f.client);
		let wentOn = false;
		await expect(
			db.transaction({ token: 't' }, async (tx) => {
				await (call === 'execute' ? tx.query({ sql: 'select 1' }) : tx.commit()).catch(() => undefined);
				wentOn = true;
				return 'done';
			})
		).rejects.toBe(reaped);
		expect(wentOn).toBe(true);
		expect(toolsOf(f.pipes[0])).toEqual(['begin', call]);
		expect(f.pipes[0].closes).toBe(1);
	});

	it.each(['rollback', 'close'] as const)('a callback that gives a reclaimed transaction up resolves (with %s)', async (end) => {
		const f = fakeClient({ execute: new PipeException({ message: 'Tool pipe with id 1 not found', code: 'PIPE_RECLAIMED' }) });
		const db = new DatabaseApi(f.client);
		await expect(
			db.transaction({ token: 't' }, async (tx) => {
				await expect(tx.query({ sql: 'select 1' })).rejects.toThrow('not found');
				await tx[end]();
				return 'given up';
			})
		).resolves.toBe('given up');
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'execute']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it.each([undefined, 'TASK_ENGINE_UNAVAILABLE'])('any other commit failure the server reports leaves the outcome unknown (code %s)', async (code) => {
		// A commit failure without the not-committed code: a lost acknowledgement looks like this
		const packet: Record<string, unknown> = { message: 'commit failed: server closed the connection unexpectedly' };
		if (code !== undefined) packet.code = code;
		const f = fakeClient({ commit: new PipeException(packet) });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await expect(tx.commit()).rejects.toThrow('commit failed');

		// The pipe is closed, and the rollback says the commit may have been applied, sending nothing
		expect(f.pipes[0].closes).toBe(1);
		await expect(tx.rollback()).resolves.toEqual({ ok: false });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'commit']);
	});

	it('a commit whose answer never came is never reported as not committed', async () => {
		// The connection drops during the commit: the server may have applied it
		const f = fakeClient({ commit: new Error('connection lost') });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await expect(tx.commit()).rejects.toThrow('connection lost');
		expect(f.pipes[0].closes).toBe(1);
		await expect(tx.rollback()).resolves.toEqual({ ok: false });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'commit']);
	});

	it('a rollback while the commit awaits its answer does not say nothing was committed', async () => {
		// The commit's answer is held until released; a rollback runs meanwhile
		let release: () => void = () => undefined;
		const answered = new Promise<void>((resolve) => {
			release = resolve;
		});
		const f = fakeClient({}, { commit: answered });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		const commit = tx.commit();
		await expect(tx.rollback()).resolves.toEqual({ ok: false });
		release();
		await expect(commit).resolves.toEqual({ ok: true });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'commit']);
	});

	it('a rollback while another rollback awaits its answer resolves only once the first has ended and closed the pipe', async () => {
		// The first rollback's answer is held until released; a second rollback is called meanwhile
		const answer = deferred();
		const f = fakeClient({}, { rollback: answer.promise });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		const first = tx.rollback();
		let secondDone = false;
		const second = tx.rollback().then((result) => {
			secondDone = true;
			return result;
		});
		// The server has not answered the first: the second has not said the transaction ended
		await flush();
		expect(secondDone).toBe(false);
		// Once the first is answered and the pipe closed, both say it ended without a commit, with one rollback sent
		answer.release();
		await expect(first).resolves.toEqual({ ok: true });
		await expect(second).resolves.toEqual({ ok: true });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'rollback']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it('a rollback while a close is under way resolves only once the pipe has closed', async () => {
		// The pipe's close is held until released; a rollback is called meanwhile
		const closed = deferred();
		const f = fakeClient({}, { close: closed.promise });
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		const closing = tx.close();
		let rolledBack = false;
		const rollback = tx.rollback().then((result) => {
			rolledBack = true;
			return result;
		});
		// The pipe has not closed: the rollback has not said the transaction ended
		await flush();
		expect(rolledBack).toBe(false);
		// Once the pipe has closed, the rollback says it ended without a commit, sending nothing
		closed.release();
		await closing;
		await expect(rollback).resolves.toEqual({ ok: true });
		expect(toolsOf(f.pipes[0])).toEqual(['begin']);
		expect(f.pipes[0].closes).toBe(1);
	});

	it('named bind values are refused before anything is sent: only SQL nodes hold transactions, and they bind positionally', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		// The object form does not type-check on any overload; passed without the types, it is refused at run time
		// @ts-expect-error a transaction's params are a positional array only
		await expect(tx.query({ sql: 'SELECT :id', params: { id: 7 } })).rejects.toThrow('positional bind values');
		expect(toolsOf(f.pipes[0])).toEqual(['begin']);
		// Positional values still bind, and the transaction is still open
		await tx.query({ sql: 'SELECT $1', params: [7] });
		expect(f.pipes[0].calls[1].input).toEqual({ sql: 'SELECT $1', params: [7] });
		expect(tx.isOpen).toBe(true);
		await tx.close();
	});

	it('a transaction without a node sends its later calls to the node that took begin', async () => {
		// A server whose begin names its node, and a transaction opened without one
		const f = fakeClient({}, {}, 'db_postgres_1');
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await tx.query({ sql: 'SELECT 1' });
		await tx.commit();
		expect(f.pipes[0].calls.map((c) => [c.tool, c.nodeId])).toEqual([
			['begin', ''],
			['execute', 'db_postgres_1'],
			['commit', 'db_postgres_1'],
		]);
	});

	it('a node the caller named is kept whatever begin names; a begin naming none leaves the calls broadcast', async () => {
		// A pinned transaction on a server that names a node, and an unpinned one on a server that names none
		const named = fakeClient({}, {}, 'db_postgres_1');
		const pinned = await new DatabaseApi(named.client).transaction({ token: 't', nodeId: 'db_mysql_1' });
		await pinned.query({ sql: 'SELECT 1' });
		const unnamed = fakeClient();
		const open = await new DatabaseApi(unnamed.client).transaction({ token: 't' });
		await open.query({ sql: 'SELECT 1' });
		expect(named.pipes[0].calls.map((c) => c.nodeId)).toEqual(['db_mysql_1', 'db_mysql_1']);
		expect(unnamed.pipes[0].calls.map((c) => c.nodeId)).toEqual(['', '']);
	});

	it('close() without a commit sends nothing more and closes the pipe once', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await tx.close();
		await tx.close();
		expect(toolsOf(f.pipes[0])).toEqual(['begin']);
		expect(f.pipes[0].closes).toBe(1);
		expect(tx.isOpen).toBe(false);
	});

	it('an ended transaction refuses statements and a second commit; rollback says it committed', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		const tx = await db.transaction({ token: 't' });
		await tx.commit();
		await expect(tx.query({ sql: 'SELECT 1' })).rejects.toThrow('has ended');
		await expect(tx.commit()).rejects.toThrow('has ended');
		await expect(tx.rollback()).resolves.toEqual({ ok: false });
		expect(toolsOf(f.pipes[0])).toEqual(['begin', 'commit']);
	});

	it('each transaction has a pipe of its own; a standalone query between them opens none', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await db.transaction({ token: 't' }, async () => undefined);
		await db.query({ token: 't', sql: 'SELECT 1' });
		await db.transaction({ token: 't' }, async () => undefined);
		expect(f.pipes).toHaveLength(2);
		expect(f.pipes.map((p) => p.closes)).toEqual([1, 1]);
		expect(f.tool).toHaveBeenCalledTimes(1);
	});

	it('rejects an empty token before any pipe is opened', async () => {
		const f = fakeClient();
		const db = new DatabaseApi(f.client);
		await expect(db.transaction({ token: '   ' })).rejects.toThrow('token must be a non-empty string');
		expect(f.pipe).not.toHaveBeenCalled();
	});
});
