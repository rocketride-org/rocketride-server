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
 * @returns The context for `makePgShim`, the standalone query mock, and every transaction made.
 */
function ctx() {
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
				fake.events.push('commit');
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
				fake.events.push('close');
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
 * Hold the next `transaction()` open until the test answers it, so statements can be submitted while BEGIN is pending.
 *
 * @param c - The fake context whose next `transaction()` is held.
 * @returns `open()` lets the open answer with its transaction; `fail(err)` rejects it, making no transaction.
 */
function deferBegin(c: ReturnType<typeof ctx>) {
	// Step 1: the fake's own open, run only when the test lets the held open answer
	const makeTx = c._db.transaction.getMockImplementation()!;
	let answer: (err?: Error) => void = () => {
		throw new Error('transaction() was not called');
	};

	// Step 2: the next call returns a promise the test settles: with a recording transaction, or with an error
	c._db.transaction.mockImplementationOnce(
		(opts) =>
			new Promise<DatabaseTransaction>((resolve, reject) => {
				answer = (err) => (err ? reject(err) : void makeTx(opts).then(resolve));
			})
	);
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

	it('the forms without the SAVEPOINT keyword are rewritten too, as the node maps them', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query('BEGIN');
		await client.query('SAVEPOINT "x-1"');
		await client.query('ROLLBACK TO "x-1"');
		await client.query('RELEASE "x-1";');
		const name = 'sp_x_00002d1';
		expect(c.txs[0].statements.map((s) => s.sql)).toEqual([`SAVEPOINT ${name}`, `ROLLBACK TO ${name}`, `RELEASE ${name}`]);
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

	it('a write sent after a COMMIT that was sent while BEGIN is opening is standalone, and the COMMIT ends the transaction', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// Submitted without waiting: BEGIN, an insert, COMMIT, then another insert, before the open answers
		const began = client.query('BEGIN');
		const first = client.query('INSERT INTO t (v) VALUES (1)');
		const committed = client.query('COMMIT');
		const second = client.query('INSERT INTO t (v) VALUES (2)');
		begin.open();
		await Promise.all([began, first, committed, second]);
		// The first insert ran inside the transaction, which committed; the second ran standalone, after the COMMIT
		expect(c.txs[0].statements).toEqual([{ sql: 'INSERT INTO t (v) VALUES (1)' }]);
		expect(c.txs[0].events).toEqual(['commit']);
		expect(c._db.query).toHaveBeenCalledTimes(1);
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'INSERT INTO t (v) VALUES (2)', nodeId: 'n1' });
		// The COMMIT took the transaction over: it is never installed on the connection afterwards
		expect((client as any)._tx).toBeUndefined();
	});

	it('an insert sent while BEGIN is opening fails with the open error when the open fails, and never runs standalone', async () => {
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
		expect(c._db.query).not.toHaveBeenCalled();
		expect((client as any)._tx).toBeUndefined();
		// The connection is usable again: a later statement is standalone
		await client.query('SELECT 1');
		expect(c._db.query).toHaveBeenCalledWith({ token: 'tok', sql: 'SELECT 1', nodeId: 'n1' });
	});

	it('a second BEGIN while the first is still opening is refused, and only one transaction opens', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
		const begin = deferBegin(c);
		const { Client } = makePgShim(c);
		const client = new Client({});
		// The second BEGIN is refused while the first is still opening, so no second pipe opens and none leaks
		const began = client.query('BEGIN');
		await expect(client.query('BEGIN')).rejects.toThrow('already open');
		begin.open();
		await began;
		expect(c._db.transaction).toHaveBeenCalledTimes(1);
		expect(c.txs).toHaveLength(1);
		expect((client as any)._tx).toBe(c.txs[0].tx);
	});

	it('end() while BEGIN is opening waits for the open and closes the transaction before it completes', async () => {
		// A connection whose BEGIN stays unanswered until the test answers it
		const c = ctx();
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
		begin.open();
		await Promise.all([began, ended]);
		// The transaction the open began is closed, once, and never installed on the ended connection
		expect(c.txs).toHaveLength(1);
		expect(c.txs[0].events).toEqual(['close']);
		expect(c.txs[0].closes).toBe(1);
		expect((client as any)._tx).toBeUndefined();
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
