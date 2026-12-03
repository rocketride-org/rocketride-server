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
import type { DatabaseLike, DatabaseTransaction } from '../src/client/database';
import { makePgShim } from '../src/client/database/sequelize/pg-shim';

// Object-mode call shape the shim uses (DatabaseLike['query'] is overloaded,
// which jest.fn cannot infer; the shim never passes rowMode).
type DbQuery = (options: { token: string; sql: string; nodeId?: string; params?: unknown[] }) => Promise<{ rows: Record<string, unknown>[]; affected_rows: number }>;

/** One fake transaction: what was sent on its pipe, and how often the pipe was closed. */
interface FakeTx {
	tx: DatabaseTransaction;
	statements: Array<{ sql: string; params?: unknown[] }>;
	events: string[];
	closes: number;
}

/**
 * A fake `DatabaseLike` whose `transaction()` hands out recording transactions.
 *
 * @param held - A transaction's `commit` or `close` that is recorded when it starts, then waits for the given promise before it ends the transaction.
 * @returns The context for `makePgShim`, the standalone query mock, and every transaction made.
 */
function ctx(held: { commit?: Promise<void>; close?: Promise<void> } = {}) {
	const txs: FakeTx[] = [];
	const transaction = jest.fn(async (_opts: { token: string; nodeId?: string }): Promise<DatabaseTransaction> => {
		// Each transaction records its statements, its end and its pipe's closes
		const fake: FakeTx = { tx: undefined as unknown as DatabaseTransaction, statements: [], events: [], closes: 0 };
		let open = true;
		fake.tx = {
			get isOpen() {
				return open;
			},
			query: (async (options: { sql: string; params?: unknown[] }) => {
				// An ended transaction refuses a statement, as the SDK's does, so one sent after its end shows
				if (!open) throw new Error('This transaction has ended');
				fake.statements.push(options);
				return { rows: [], affected_rows: 1 };
			}) as DatabaseTransaction['query'],
			commit: async () => {
				// Recorded when it starts, so a test holding it can see it under way
				fake.events.push('commit');
				await held.commit;
				open = false;
				fake.closes += 1;
				return { ok: true };
			},
			rollback: async () => {
				fake.events.push('rollback');
				open = false;
				fake.closes += 1;
				return { ok: true };
			},
			close: async () => {
				// Recorded when it starts, so a test holding it can see it under way
				fake.events.push('close');
				await held.close;
				open = false;
				fake.closes += 1;
			},
		};
		txs.push(fake);
		return fake.tx;
	});
	const query = jest.fn<DbQuery>(async (_opts) => ({ rows: [], affected_rows: 1 }));
	const db = { query, transaction, beginTransaction: jest.fn(), commit: jest.fn(), rollback: jest.fn() };
	return { db: db as unknown as DatabaseLike, token: 'tok', nodeId: 'n1', _db: db, txs };
}

/** Let the shim's callback-form promises settle. */
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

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

/**
 * Hold the next `transaction()` open until the test answers it, so statements can be submitted while BEGIN is pending.
 *
 * The answer may come before the shim calls `transaction()`: BEGIN runs in its turn on the connection's queue, a
 * microtask after `query('BEGIN')` returns, so the call takes whatever answer the test has given by then.
 *
 * @param c - The fake context whose next `transaction()` is held.
 * @returns `open()` lets the open answer with its transaction; `fail(err)` rejects it, making no transaction.
 */
function deferBegin(c: ReturnType<typeof ctx>) {
	// Step 1: the fake's own open, run only when the test lets the held open answer
	const makeTx = c._db.transaction.getMockImplementation()!;
	let answer: (err?: Error) => void = () => undefined;
	const answered = new Promise<Error | undefined>((resolve) => {
		answer = resolve;
	});

	// Step 2: the next call waits for the test's answer, given before or after it: a recording transaction, or the error
	c._db.transaction.mockImplementationOnce(async (opts) => {
		const err = await answered;
		if (err) throw err;
		return makeTx(opts);
	});
	return { open: () => answer(), fail: (err: Error) => answer(err) };
}

describe('pg-shim transactions', () => {
	// -------------------------------------------------------------------------
	// START TRANSACTION / BEGIN → a pipe of its own; statements run on it
	// -------------------------------------------------------------------------

	it('START TRANSACTION opens a transaction and later statements run on its pipe', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('START TRANSACTION');
		expect(c._db.transaction).toHaveBeenCalledWith({ token: 'tok', nodeId: 'n1' });
		await client.query({ text: 'INSERT INTO t (v) VALUES ($1)', values: ['x'] });
		await client.query('COMMIT');
		expect(c.txs).toHaveLength(1);
		expect(c.txs[0].statements).toEqual([{ sql: 'INSERT INTO t (v) VALUES ($1)', params: ['x'] }]);
		expect(c.txs[0].events).toEqual(['commit']);
		// Inside the transaction nothing went out as a standalone statement, and no session member was called
		expect(c._db.query).not.toHaveBeenCalled();
		expect(c._db.beginTransaction).not.toHaveBeenCalled();
		expect(c._db.commit).not.toHaveBeenCalled();
	});

	it('BEGIN (alias) also opens a transaction', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		expect(c._db.transaction).toHaveBeenCalledWith({ token: 'tok', nodeId: 'n1' });
		expect((client as any)._tx).toBe(c.txs[0].tx);
	});

	it('BEGIN without transaction() on the DatabaseLike is refused, naming client.database', async () => {
		const c = ctx();
		delete (c._db as Partial<typeof c._db>).transaction;
		const { Client } = makePgShim(c);
		const client = new Client({});
		await expect(client.query('BEGIN')).rejects.toThrow('client.database.transaction()');
		expect(c._db.beginTransaction).not.toHaveBeenCalled();
	});

	it('a second BEGIN on one connection is refused and leaves the first transaction open', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await expect(client.query('BEGIN')).rejects.toThrow('already open');
		expect(c.txs).toHaveLength(1);
		expect((client as any)._tx).toBe(c.txs[0].tx);
	});

	// -------------------------------------------------------------------------
	// COMMIT / ROLLBACK → end the transaction (closing its pipe), clear it
	// -------------------------------------------------------------------------

	it('COMMIT ends the transaction and a later statement is standalone', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.query('COMMIT');
		expect(c.txs[0].events).toEqual(['commit']);
		expect(c.txs[0].closes).toBe(1);
		expect((client as any)._tx).toBeUndefined();
		await client.query('SELECT 1');
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'SELECT 1', nodeId: 'n1' });
	});

	it('ROLLBACK ends the transaction and a later statement is standalone', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.query('ROLLBACK');
		expect(c.txs[0].events).toEqual(['rollback']);
		expect(c.txs[0].closes).toBe(1);
		expect((client as any)._tx).toBeUndefined();
		await client.query('SELECT 1');
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'SELECT 1', nodeId: 'n1' });
	});

	it('COMMIT and ROLLBACK without a prior BEGIN are no-ops (no error)', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await expect(client.query('COMMIT')).resolves.toBeDefined();
		await expect(client.query('ROLLBACK')).resolves.toBeDefined();
		expect(c.txs).toHaveLength(0);
	});

	it('each transaction on a connection gets a pipe of its own', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.query('COMMIT');
		await client.query('BEGIN');
		await client.query('ROLLBACK');
		expect(c.txs).toHaveLength(2);
		expect(c.txs.map((t) => t.closes)).toEqual([1, 1]);
	});

	// -------------------------------------------------------------------------
	// Transaction control result shape and callback mode
	// -------------------------------------------------------------------------

	it('transaction-control SQL returns the expected empty result shape', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		const res = await client.query('BEGIN');
		expect(res).toEqual({ rows: [], rowCount: 0, fields: [], command: 'BEGIN' });
	});

	it('COMMIT callback-style invokes cb(null, result) and commits', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		let cbErr: unknown = 'UNSET';
		let cbResult: unknown = 'UNSET';
		const returnVal = (client as any).query('COMMIT', (err: unknown, res: unknown) => {
			cbErr = err;
			cbResult = res;
		});
		// Must return undefined, not a Promise
		expect(returnVal).toBeUndefined();
		await flush();
		expect(cbErr).toBeNull();
		expect((cbResult as any).command).toBe('COMMIT');
		expect(c.txs[0].events).toEqual(['commit']);
	});

	it('BEGIN callback-style invokes cb(null, result) and opens a transaction', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		let cbErr: unknown = 'UNSET';
		let cbResult: unknown = 'UNSET';
		const returnVal = (client as any).query('BEGIN', (err: unknown, res: unknown) => {
			cbErr = err;
			cbResult = res;
		});
		expect(returnVal).toBeUndefined();
		await flush();
		expect(cbErr).toBeNull();
		expect((cbResult as any).command).toBe('BEGIN');
		expect(c._db.transaction).toHaveBeenCalledWith({ token: 'tok', nodeId: 'n1' });
	});

	// -------------------------------------------------------------------------
	// end() closes a still-open transaction's pipe (which rolls it back)
	// -------------------------------------------------------------------------

	it('end() closes a still-open transaction (promise mode)', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.end();
		expect(c.txs[0].events).toEqual(['close']);
		expect((client as any)._tx).toBeUndefined();
	});

	it('end(cb) closes a still-open transaction and then calls cb', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		let cbCalled = false;
		const returnVal = (client as any).end(() => {
			cbCalled = true;
		});
		expect(returnVal).toBeUndefined();
		await flush();
		expect(c.txs[0].events).toEqual(['close']);
		expect(cbCalled).toBe(true);
	});

	it('end() without an open transaction resolves cleanly', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await expect(client.end()).resolves.toBeUndefined();
		expect(c.txs).toHaveLength(0);
	});

	// -------------------------------------------------------------------------
	// Savepoints and SET TRANSACTION run on the transaction's pipe
	// -------------------------------------------------------------------------

	it('an unquoted savepoint name is folded to lower case and rewritten as a quoted one is', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		// PostgreSQL folds an unquoted name, so SP1, sp1 and "sp1" are one savepoint, and one identifier
		await client.query('SAVEPOINT SP1');
		await client.query('ROLLBACK TO SAVEPOINT sp1');
		await client.query('RELEASE SAVEPOINT "sp1"');
		expect(c.txs[0].statements.map((s) => s.sql)).toEqual(['SAVEPOINT sp_sp1', 'ROLLBACK TO SAVEPOINT sp_sp1', 'RELEASE SAVEPOINT sp_sp1']);
	});

	it('a quoted name and an unquoted name that would read alike stay two savepoints', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		// "a" and sp_a are distinct savepoints: rolling back to "a" must reach the older one, never sp_a
		await client.query('SAVEPOINT "a"');
		await client.query('INSERT INTO t (v) VALUES (1)');
		await client.query('SAVEPOINT sp_a');
		await client.query('ROLLBACK TO SAVEPOINT "a"');
		const sent = c.txs[0].statements.map((s) => s.sql);
		const [quoted, unquoted, rolledBackTo] = [sent[0], sent[2], sent[3]].map((sql) => sql.split(' ').pop());
		expect(quoted).not.toBe(unquoted);
		expect(rolledBackTo).toBe(quoted);
	});

	it('every form of a savepoint statement is sent in its canonical form, the one the node maps', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		// Without the SAVEPOINT keyword, and with PostgreSQL's optional WORK or TRANSACTION after ROLLBACK
		await client.query('SAVEPOINT "x-1"');
		await client.query('ROLLBACK TO "x-1"');
		await client.query('ROLLBACK WORK TO SAVEPOINT "x-1"');
		await client.query('rollback transaction to x');
		await client.query('RELEASE "x-1";');
		const name = 'sp_x_00002d1';
		expect(c.txs[0].statements.map((s) => s.sql)).toEqual([`SAVEPOINT ${name}`, `ROLLBACK TO SAVEPOINT ${name}`, `ROLLBACK TO SAVEPOINT ${name}`, 'ROLLBACK TO SAVEPOINT sp_x', `RELEASE SAVEPOINT ${name}`]);
		// A rollback to a savepoint is a statement, never the transaction's end
		expect(c.txs[0].events).toEqual([]);
	});

	it('BEGIN WORK, COMMIT TRANSACTION, END and ABORT are transaction control, never statements on the pipe', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		// PostgreSQL's other spellings of BEGIN, COMMIT and ROLLBACK
		await client.query('BEGIN WORK');
		await client.query('COMMIT TRANSACTION;');
		await client.query('begin transaction');
		await client.query('ABORT');
		await client.query('START TRANSACTION');
		await client.query('END WORK');
		// Three transactions, ended by a commit, a rollback and a commit; nothing ran as a statement
		expect(c.txs.map((t) => t.events)).toEqual([['commit'], ['rollback'], ['commit']]);
		expect(c.txs.every((t) => t.statements.length === 0)).toBe(true);
		expect(c._db.query).not.toHaveBeenCalled();
	});

	it("Sequelize's quoted savepoint names are rewritten to the identifier the node maps", async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.query('SAVEPOINT "0f8e-41aa-sp-1";');
		await client.query('ROLLBACK TO SAVEPOINT "0f8e-41aa-sp-1";');
		// The same quoted name maps to the same identifier in both statements
		const name = 'sp_0f8e_00002d41aa_00002dsp_00002d1';
		expect(c.txs[0].statements.map((s) => s.sql)).toEqual([`SAVEPOINT ${name}`, `ROLLBACK TO SAVEPOINT ${name}`]);
		// A rollback to a savepoint is a statement: the transaction stays open
		expect(c.txs[0].events).toEqual([]);
		expect((client as any)._tx).toBe(c.txs[0].tx);
	});

	it('distinct quoted savepoint names never map to one identifier, whatever their case or punctuation', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		// The node matches names ignoring case and resolves the newest of a name: each must stay its own
		const quoted = ['a-b', 'a_b', 'A-b', 'a b', 'a""b'];
		for (const name of quoted) {
			await client.query(`SAVEPOINT "${name}"`);
			await client.query(`RELEASE SAVEPOINT "${name}"`);
		}
		const sent = c.txs[0].statements.map((s) => s.sql);
		const created = sent.filter((sql) => sql.startsWith('SAVEPOINT ')).map((sql) => sql.slice('SAVEPOINT '.length));
		expect(new Set(created.map((name) => name.toLowerCase())).size).toBe(quoted.length);
		expect(created.every((name) => /^[a-z_][a-z0-9_]*$/.test(name))).toBe(true);
		// RELEASE names the identifier its SAVEPOINT took
		expect(sent.filter((sql) => sql.startsWith('RELEASE SAVEPOINT ')).map((sql) => sql.slice('RELEASE SAVEPOINT '.length))).toEqual(created);
	});

	it('SET TRANSACTION runs on the pipe as a statement', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.query('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE');
		expect(c.txs[0].statements).toEqual([{ sql: 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE' }]);
	});

	// -------------------------------------------------------------------------
	// Statements and end() submitted while BEGIN is still opening the transaction
	// -------------------------------------------------------------------------

	it('an insert sent while BEGIN is opening runs on the transaction, and a write after the rollback is standalone', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// Submitted without waiting, as a pg connection takes them: BEGIN, an insert, then ROLLBACK
		const began = client.query('BEGIN');
		const inserted = client.query('INSERT INTO t (v) VALUES (1)');
		const rolledBack = client.query('ROLLBACK');
		expect(c._db.query).not.toHaveBeenCalled();
		begin.open();
		await Promise.all([began, inserted, rolledBack]);
		// The insert ran on the transaction's pipe before the rollback (an ended fake refuses statements), never standalone
		expect(c.txs).toHaveLength(1);
		expect(c.txs[0].statements).toEqual([{ sql: 'INSERT INTO t (v) VALUES (1)' }]);
		expect(c.txs[0].events).toEqual(['rollback']);
		expect(c._db.query).not.toHaveBeenCalled();
		expect((client as any)._tx).toBeUndefined();
		// A write after the completed rollback is standalone
		await client.query('INSERT INTO t (v) VALUES (2)');
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'INSERT INTO t (v) VALUES (2)', nodeId: 'n1' });
		expect(c.txs[0].statements).toHaveLength(1);
	});

	it('a write sent after a COMMIT that was sent while BEGIN is opening waits for the COMMIT, then runs standalone', async () => {
		// A connection whose BEGIN stays unanswered, and whose commit stays under way, until the test answers each
		const commit = deferred();
		const c = ctx({ commit: commit.promise });
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// Submitted without waiting: BEGIN, an insert, COMMIT, then another insert, before the open answers
		const began = client.query('BEGIN');
		const first = client.query('INSERT INTO t (v) VALUES (1)');
		const committed = client.query('COMMIT');
		const second = client.query('INSERT INTO t (v) VALUES (2)');
		begin.open();
		// The commit is under way and held: the write sent after it has not started on any transport
		await flush();
		expect(c.txs[0].events).toEqual(['commit']);
		expect(c._db.query).not.toHaveBeenCalled();
		// Once the commit has ended, the write runs once, standalone
		commit.release();
		await Promise.all([began, first, committed, second]);
		expect(c.txs[0].statements).toEqual([{ sql: 'INSERT INTO t (v) VALUES (1)' }]);
		expect(c._db.query).toHaveBeenCalledTimes(1);
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'INSERT INTO t (v) VALUES (2)', nodeId: 'n1' });
		expect((client as any)._tx).toBeUndefined();
	});

	it('when the open fails, every statement up to the ROLLBACK fails with its error and none runs standalone', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// The insert waits behind BEGIN; the open fails, and both report its error
		const began = client.query('BEGIN');
		const inserted = client.query('INSERT INTO t (v) VALUES (1)');
		begin.fail(new Error('begin refused'));
		await Promise.all([expect(began).rejects.toThrow('begin refused'), expect(inserted).rejects.toThrow('begin refused')]);
		// A statement sent after the failure is still inside the failed block, as in an aborted PostgreSQL transaction
		await expect(client.query('INSERT INTO t (v) VALUES (2)')).rejects.toThrow('begin refused');
		expect(c._db.query).not.toHaveBeenCalled();
		expect((client as any)._tx).toBeUndefined();
		// ROLLBACK closes the block and the connection is usable again: a later statement is standalone
		await client.query('ROLLBACK');
		await client.query('SELECT 1');
		expect(c._db.query).toHaveBeenCalledTimes(1);
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'SELECT 1', nodeId: 'n1' });
	});

	it('a COMMIT of a transaction whose open failed fails with the open error, and closes the block', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// Nothing was committed, so the COMMIT says why rather than succeeding
		const began = client.query('BEGIN');
		const committed = client.query('COMMIT');
		begin.fail(new Error('begin refused'));
		await Promise.all([expect(began).rejects.toThrow('begin refused'), expect(committed).rejects.toThrow('begin refused')]);
		// The COMMIT closed the block: a later statement is standalone
		await client.query('SELECT 1');
		expect(c._db.query).toHaveBeenCalledTimes(1);
	});

	it('a second BEGIN sent while the first is opening waits its turn and is refused, and only one transaction opens', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// The second BEGIN runs after the first has opened, finds it open and is refused, so no second pipe opens
		const began = client.query('BEGIN');
		const again = client.query('BEGIN');
		begin.open();
		await Promise.all([began, expect(again).rejects.toThrow('already open')]);
		expect(c._db.transaction).toHaveBeenCalledTimes(1);
		expect(c.txs).toHaveLength(1);
		expect((client as any)._tx).toBe(c.txs[0].tx);
	});

	it('end() while BEGIN is opening completes only after the open answers and the close of its transaction ends', async () => {
		// A connection whose BEGIN stays unanswered, and whose close stays under way, until the test answers each
		const close = deferred();
		const c = ctx({ close: close.promise });
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// end() is called while the open is still unanswered
		const began = client.query('BEGIN');
		let endedYet = false;
		const ended = client.end().then(() => {
			endedYet = true;
		});
		// end() has not completed while the open is unanswered
		await flush();
		expect(endedYet).toBe(false);
		// The open answers and the close of its transaction starts, held: end() has still not completed
		begin.open();
		await flush();
		expect(c.txs[0].events).toEqual(['close']);
		expect(endedYet).toBe(false);
		// Once the close has ended, so has end(); the transaction closed once and was never left on the connection
		close.release();
		await Promise.all([began, ended]);
		expect(endedYet).toBe(true);
		expect(c.txs).toHaveLength(1);
		expect(c.txs[0].closes).toBe(1);
		expect((client as any)._tx).toBeUndefined();
	});

	it('end() after a COMMIT sent while BEGIN is opening completes only once the commit has ended', async () => {
		// A connection whose BEGIN stays unanswered, and whose commit stays under way, until the test answers each
		const commit = deferred();
		const c = ctx({ commit: commit.promise });
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// BEGIN, COMMIT and end(), all before the open answers
		const began = client.query('BEGIN');
		const committed = client.query('COMMIT');
		let endedYet = false;
		const ended = client.end().then(() => {
			endedYet = true;
		});
		begin.open();
		// The commit is under way and held: end() has not completed
		await flush();
		expect(c.txs[0].events).toEqual(['commit']);
		expect(endedYet).toBe(false);
		// Once the commit has ended (closing its pipe), end() completes with nothing left to close
		commit.release();
		await Promise.all([began, committed, ended]);
		expect(endedYet).toBe(true);
		expect(c.txs[0].events).toEqual(['commit']);
		expect(c.txs[0].closes).toBe(1);
	});

	it('a BEGIN sent after end() has started is refused, so only the transaction begun before it opens, and it is closed', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// BEGIN, end() while its open is unanswered, then another BEGIN
		const began = client.query('BEGIN');
		const ended = client.end();
		await expect(client.query('BEGIN')).rejects.toThrow('has ended');
		begin.open();
		await Promise.all([began, ended]);
		// The first transaction opened and end() closed it; the late BEGIN opened none and left none attached
		expect(c._db.transaction).toHaveBeenCalledTimes(1);
		expect(c.txs[0].events).toEqual(['close']);
		expect((client as any)._tx).toBeUndefined();
		// The ended connection takes nothing more, and Sequelize's pool sees it as ended
		await expect(client.query('SELECT 1')).rejects.toThrow('has ended');
		expect(c._db.query).not.toHaveBeenCalled();
		expect((client as any)._ending).toBe(true);
	});

	it('end(cb) while BEGIN is opening completes without a close when the open fails', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// end(cb) is called while the open is still unanswered, then the open fails
		const began = client.query('BEGIN');
		let cbCalled = false;
		const returnVal = (client as any).end(() => {
			cbCalled = true;
		});
		expect(returnVal).toBeUndefined();
		begin.fail(new Error('begin refused'));
		await expect(began).rejects.toThrow('begin refused');
		await flush();
		// The callback ran; the failed open made no transaction, so there was nothing to close
		expect(cbCalled).toBe(true);
		expect(c.txs).toHaveLength(0);
		expect((client as any)._tx).toBeUndefined();
	});
});
