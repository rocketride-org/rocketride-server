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
// COUNT CACHE — data-browser totals per connection, table and filter
// =============================================================================

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { IDataGridPageRequest } from 'shell';
import type { SqlSession } from '../src/connect';
import { countRecorder, fetchPageWithTotal, getCachedCount, invalidateCounts } from '../src/sql/countCache';
import { createLocalSqlEnv, createRemoteSqlEnv } from '../src/sqlEnv';
import type { ISqlOpsClient } from '../src/ops';

/** A page request: page 1 of 50, with `over` applied. */
const req = (over: Partial<IDataGridPageRequest> = {}): IDataGridPageRequest => ({ page: 1, size: 50, sort: [], filters: {}, ...over });

beforeEach(() => {
	invalidateCounts('a');
	invalidateCounts('b');
});

describe('count cache', () => {
	it('reuses a count across pages, page sizes, sorts and filter order', () => {
		countRecorder('a', 'orders', req({ filters: { code: 'x', note: 'y' }, search: 's' }))(42);
		const turned = req({ page: 3, size: 100, sort: [{ field: 'id', dir: 'desc' }], filters: { note: 'y', code: 'x' }, search: 's' });
		assert.equal(getCachedCount('a', 'orders', turned), 42);
	});

	it('keeps a count per connection, table, filter and search', () => {
		countRecorder('a', 'orders', req({ filters: { code: 'x' } }))(42);
		assert.equal(getCachedCount('b', 'orders', req({ filters: { code: 'x' } })), undefined);
		assert.equal(getCachedCount('a', 'items', req({ filters: { code: 'x' } })), undefined);
		assert.equal(getCachedCount('a', 'orders', req({ filters: { code: 'xy' } })), undefined);
		assert.equal(getCachedCount('a', 'orders', req({ filters: { code: 'x' }, search: 's' })), undefined);
	});

	it('does not store a count that started before a write finished', () => {
		const record = countRecorder('a', 'orders', req());
		invalidateCounts('a');
		record(10);
		assert.equal(getCachedCount('a', 'orders', req()), undefined);
	});
});

describe('data browser page fetch', () => {
	const ORDERS = { columns: [{ column: 'id', type: 'INT' }, { column: 'code', type: 'TEXT' }], primary_key: ['id'] };

	/** A session over `size.rows` rows (change it to write elsewhere); `sent` logs each statement and its read flag. */
	const tableSession = (size: { rows: number }) => {
		const sent: { sql: string; params: unknown[]; idempotent?: boolean }[] = [];
		const session = {
			endpoint: { key: 'a' },
			execute: async (sql: string, opts?: { params?: unknown[]; idempotent?: boolean }) => {
				sent.push({ sql, params: opts?.params ?? [], idempotent: opts?.idempotent });
				if (sql.includes('COUNT(*)')) return { rows: [{ total: size.rows }], affected_rows: 0 };
				const [, limit, offset] = /LIMIT (\d+) OFFSET (\d+)/.exec(sql)!.map(Number);
				const n = Math.max(0, Math.min(limit!, size.rows - offset!));
				return { rows: Array.from({ length: n }, (_, i) => ({ id: offset! + i })), affected_rows: 0 };
			},
		} as unknown as SqlSession;
		return { session, sent };
	};
	const fetch = (session: SqlSession, r: IDataGridPageRequest, fresh = false) => fetchPageWithTotal(session, 'postgres', 'orders', ORDERS, r, fresh);
	const countsSent = (sent: { sql: string }[]) => sent.filter((s) => s.sql.includes('COUNT(*)')).length;

	it('counts once per filter and binds the filter value on the page and the count', async () => {
		const { session, sent } = tableSession({ rows: 120 });
		const filters = { code: "x'; DROP TABLE orders; --" };
		assert.equal((await fetch(session, req({ filters }))).total, 120);
		assert.equal((await fetch(session, req({ filters, page: 2, sort: [{ field: 'id', dir: 'desc' }] }))).total, 120);
		assert.equal(countsSent(sent), 1);
		for (const s of sent) {
			// The real session drops cached counts after any statement not sent as a read.
			assert.equal(s.idempotent, true, s.sql);
			assert.ok(!s.sql.includes('DROP'), s.sql);
			assert.deepEqual(s.params, ["%x'; DROP TABLE orders; --%"]);
		}
	});

	it('keeps a count for 30 seconds, so rows added elsewhere show in the total', async (t) => {
		t.mock.timers.enable({ apis: ['Date'] });
		const size = { rows: 1000 };
		const { session, sent } = tableSession(size);
		assert.equal((await fetch(session, req())).total, 1000);
		size.rows = 1200;
		t.mock.timers.tick(29_999);
		assert.equal((await fetch(session, req({ page: 2 }))).total, 1000);
		assert.equal(countsSent(sent), 1);
		t.mock.timers.tick(1);
		assert.equal((await fetch(session, req({ page: 2 }))).total, 1200);
		// A clock set back does not keep a count alive.
		t.mock.timers.setTime(10_000);
		await fetch(session, req({ page: 2 }));
		assert.equal(countsSent(sent), 3);
	});

	it('reads no row past the page, so a node whose row cap is the page size serves it', async () => {
		const { session, sent } = tableSession({ rows: 120 });
		assert.equal((await fetch(session, req({ size: 50 }))).rows.length, 50);
		assert.match(sent[0]!.sql, /LIMIT 50 OFFSET 0$/);
	});

	it('counts again when a page disagrees with the cached total, and when the table opens', async () => {
		const size = { rows: 1200 };
		const { session } = tableSession(size);
		assert.equal((await fetch(session, req({ size: 100 }))).total, 1200);
		size.rows = 1150;
		assert.equal((await fetch(session, req({ page: 12, size: 100 }))).total, 1150);
		// A full page with rows past the cached total counts again too.
		size.rows = 1300;
		assert.equal((await fetch(session, req({ page: 12, size: 100 }))).total, 1300);
		await fetch(session, req({ filters: { code: 'a' } }));
		// Opening the table again counts afresh, filtered totals included.
		size.rows = 5000;
		assert.equal((await fetch(session, req({ page: 5, size: 100 }), true)).total, 5000);
		assert.equal((await fetch(session, req({ filters: { code: 'a' } }))).total, 5000);
	});

	it('does not count again for a full page that ends exactly at the cached total', async () => {
		const { session, sent } = tableSession({ rows: 100 });
		for (let i = 0; i < 2; i++) {
			const result = await fetch(session, req({ size: 100 }));
			assert.deepEqual([result.rows.length, result.total], [100, 100]);
		}
		assert.equal(countsSent(sent), 1);
	});

	it('drops the counts of a connection when it is released', () => {
		const ops = { releaseEndpoint: () => undefined } as unknown as ISqlOpsClient;
		for (const env of [createLocalSqlEnv(null), createRemoteSqlEnv(ops, null)]) {
			countRecorder('a', 'orders', req())(7);
			env.releaseEndpoint('a');
			assert.equal(getCachedCount('a', 'orders', req()), undefined);
		}
	});
});
