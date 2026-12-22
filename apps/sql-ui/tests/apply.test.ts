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
// APPLY — the five outcomes of a statement batch, against a fake transaction
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { DatabaseTransaction } from 'rocketride';
import type { SqlSession } from '../src/connect';
import { applyBatch } from '../src/sql/apply';

/** What the fake does: the statement that fails and how, the counts it answers, what commit throws. */
interface IScript {
	failAt?: number;
	failWith?: Error;
	affected?: Array<number | undefined>;
	commitError?: Error;
}

/** A session whose transaction and execute record every call in `log`. */
function fake(script: IScript = {}): { session: Pick<SqlSession, 'transaction' | 'execute'>; log: string[] } {
	const log: string[] = [];
	let sent = 0;
	const run = async (verb: string, sql: string, params?: unknown[]) => {
		log.push(`${verb} ${sql}${params ? ` ${JSON.stringify(params)}` : ''}`);
		const index = sent++;
		if (index === script.failAt) throw script.failWith ?? new Error('duplicate key');
		return { rows: [], affected_rows: (script.affected ? script.affected[index] : 1) as number };
	};
	const tx = {
		query: ({ sql, params }: { sql: string; params?: unknown[] }) => run('query', sql, params),
		commit: async () => {
			log.push('commit');
			if (script.commitError) throw script.commitError;
			return { ok: true };
		},
		rollback: async () => (log.push('rollback'), { ok: true }),
		close: async () => void log.push('close'),
	} as unknown as DatabaseTransaction;
	const session = {
		transaction: async () => (log.push('begin'), tx),
		execute: (sql: string, opts?: { params?: unknown[] }) => run('execute', sql, opts?.params),
	};
	return { session, log };
}

const INSERT = { sql: 'INSERT INTO t (a) VALUES ($1)', params: [7] };
const UPDATE = { sql: 'UPDATE t SET a = 2 WHERE a = 1' };
const DELETE = { sql: 'DELETE FROM t WHERE a = 3' };

describe('applying a batch in one transaction', () => {
	it('success clears the batch', async () => {
		const { session, log } = fake();
		const result = await applyBatch([INSERT, UPDATE], 'postgres', session);
		assert.deepEqual(log, ['begin', 'query INSERT INTO t (a) VALUES ($1) [7]', `query ${UPDATE.sql}`, 'commit']);
		assert.equal(result.outcome, 'applied');
		assert.deepEqual(result.remaining, []);
	});

	it('a failure or a count mismatch rolls back and keeps the batch, marked', async () => {
		for (const script of [{ failAt: 1 }, { affected: [1, 0] }]) {
			const { session, log } = fake(script);
			const result = await applyBatch([INSERT, { ...UPDATE, expectedRows: 1 }, DELETE], 'postgres', session);
			assert.deepEqual(log.slice(-1), ['rollback']);
			assert.ok(!log.includes('commit'));
			assert.equal(result.outcome, 'nothing-saved');
			assert.deepEqual(result.remaining, [INSERT, { ...UPDATE, expectedRows: 1 }, DELETE]);
			assert.deepEqual(result.marks, ['affected', 'error', 'skipped']);
		}
	});

	it('a commit refused with TRANSACTION_NOT_COMMITTED saved nothing', async () => {
		const refused = Object.assign(new Error('commit refused'), { code: 'TRANSACTION_NOT_COMMITTED' });
		const result = await applyBatch([INSERT, UPDATE], 'mysql', fake({ commitError: refused }).session);
		assert.equal(result.outcome, 'nothing-saved');
		assert.deepEqual(result.remaining, [INSERT, UPDATE]);
	});

	it('any other commit failure leaves the outcome unknown and clears nothing', async () => {
		const result = await applyBatch([INSERT, UPDATE], 'postgres', fake({ commitError: new Error('Connection lost') }).session);
		assert.equal(result.outcome, 'unknown');
		assert.deepEqual(result.remaining, [INSERT, UPDATE]);
	});
});

describe('applying a batch one statement at a time', () => {
	const CREATE = { sql: 'CREATE TABLE t (a INT)' };

	it('a MySQL batch mixing DDL and DML: applied statements leave the batch, a failure or mismatch stops it', async () => {
		const failed = fake({ failAt: 2 });
		const stopped = await applyBatch([CREATE, INSERT, UPDATE], 'mysql', failed.session);
		assert.deepEqual(
			failed.log.map((line) => line.split(' ')[0]),
			['execute', 'execute', 'execute']
		);
		assert.equal(stopped.outcome, 'stopped');
		assert.deepEqual(stopped.remaining, [UPDATE]);
		assert.deepEqual(stopped.marks, ['affected', 'affected', 'error']);

		// The INSERT committed although its count was wrong: it is not offered again
		const mismatched = fake({ affected: [0, 0] });
		const counted = await applyBatch([CREATE, { ...INSERT, expectedRows: 1 }, UPDATE], 'mysql', mismatched.session);
		assert.equal(mismatched.log.length, 2);
		assert.equal(counted.outcome, 'stopped');
		assert.deepEqual(counted.remaining, [UPDATE]);
	});

	it('a statement with no answer, or an unreadable one, is neither cleared nor called unsaved', async () => {
		for (const script of [{ failAt: 1, failWith: new Error('Request timed out after 30000ms') }, { affected: [1, undefined] }]) {
			const result = await applyBatch([INSERT, UPDATE, DELETE], 'clickhouse', fake(script).session);
			assert.equal(result.outcome, 'unknown');
			assert.deepEqual(result.remaining, [UPDATE, DELETE]);
		}
	});

	it('ClickHouse, and a MySQL batch with TRUNCATE, never open a transaction', async () => {
		const { session, log } = fake();
		assert.equal((await applyBatch([INSERT, DELETE], 'clickhouse', session)).outcome, 'applied');
		await applyBatch([INSERT, { sql: 'TRUNCATE t' }], 'mysql', session);
		assert.ok(!log.includes('begin'));
	});
});
