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
// SAFETY — unit tests for the per-connection safety level
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { confirmMessage, readSafetyLevel } from '../src/sql/safety';
import type { SafetyLevel } from '../src/sql/safety';

/** Whether the level asks before running `sql`. */
const asks = (level: SafetyLevel, sql: string): boolean => confirmMessage(level, sql, 'postgres') !== null;

describe('readSafetyLevel', () => {
	it('keeps checks off for users who switched them off', () => {
		assert.equal(readSafetyLevel(false), 'off');
	});

	it('reads the three levels as stored', () => {
		assert.equal(readSafetyLevel('strict'), 'strict');
		assert.equal(readSafetyLevel('default'), 'default');
		assert.equal(readSafetyLevel('off'), 'off');
	});

	it('reads anything else as default', () => {
		for (const stored of [true, undefined, null, 0, '', 'OFF', 'none', {}]) {
			assert.equal(readSafetyLevel(stored), 'default', String(stored));
		}
	});
});

describe('confirmMessage', () => {
	it('strict confirms every write and schema change', () => {
		for (const sql of [
			'INSERT INTO t VALUES (1)',
			'UPDATE t SET a = 1 WHERE id = 2',
			'DELETE FROM t WHERE id = 2',
			'MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE',
			'CREATE TABLE t (id int)',
			'DROP TABLE t',
		]) {
			assert.equal(asks('strict', sql), true, sql);
		}
	});

	it('strict confirms statements it cannot tell are reads, except session statements', () => {
		const strictAsks = (sql: string, dialect: 'postgres' | 'mysql'): boolean => confirmMessage('strict', sql, dialect) !== null;
		assert.equal(strictAsks('DO $$ BEGIN DELETE FROM orders; END $$', 'postgres'), true);
		assert.equal(strictAsks("COPY orders FROM '/tmp/x.csv'", 'postgres'), true);
		assert.equal(strictAsks("LOAD DATA INFILE '/x' INTO TABLE orders", 'mysql'), true);
		assert.equal(strictAsks('CALL purge_orders()', 'postgres'), true);
		for (const sql of ["SET search_path TO app", 'USE shop', 'RESET ALL', 'BEGIN', '-- note']) {
			assert.equal(strictAsks(sql, 'postgres'), false, sql);
		}
		for (const sql of ['RESET MASTER', 'RESET PERSIST', 'SET GLOBAL read_only = 0', 'SET GLOBAL autocommit = 0', 'SET PERSIST max_connections = 1', "SET PASSWORD FOR 'app'@'%' = 'x'"]) {
			assert.equal(strictAsks(sql, 'mysql'), true, sql);
		}
	});

	it('strict does not confirm reads', () => {
		for (const sql of ['SELECT 1', 'EXPLAIN DELETE FROM t', 'SHOW TABLES']) {
			assert.equal(asks('strict', sql), false, sql);
		}
	});

	it('default confirms pattern hits only', () => {
		assert.equal(asks('default', 'DELETE FROM t'), true);
		assert.equal(asks('default', 'DROP TABLE t'), true);
		assert.equal(asks('default', 'INSERT INTO t VALUES (1)'), false);
		assert.equal(asks('default', 'UPDATE t SET a = 1 WHERE id = 2'), false);
	});

	it('off confirms nothing', () => {
		for (const sql of ['DROP TABLE t', 'TRUNCATE t', 'DELETE FROM t', 'EXPLAIN ANALYZE DELETE FROM t']) {
			assert.equal(asks('off', sql), false, sql);
		}
	});

	it('treats EXPLAIN ANALYZE as the statement it runs', () => {
		assert.equal(asks('default', 'EXPLAIN ANALYZE DELETE FROM t'), true);
		assert.equal(asks('strict', 'EXPLAIN ANALYZE INSERT INTO t VALUES (1)'), true);
		assert.equal(asks('default', 'EXPLAIN ANALYZE INSERT INTO t VALUES (1)'), false);
		assert.equal(asks('default', 'EXPLAIN ANALYSE DELETE FROM t'), true);
	});

	it('treats MySQL DESCRIBE ANALYZE and DESC ANALYZE as the statement they run', () => {
		const ask = (level: SafetyLevel, sql: string): boolean => confirmMessage(level, sql, 'mysql') !== null;
		assert.equal(ask('default', 'DESC ANALYZE UPDATE t JOIN u ON t.id = u.id SET t.x = 1'), true);
		assert.equal(ask('strict', 'DESCRIBE ANALYZE DELETE t FROM t JOIN u ON t.id = u.id WHERE u.x = 1'), true);
		assert.equal(ask('strict', 'DESCRIBE orders'), false);
		assert.equal(ask('strict', 'DESC UPDATE t SET x = 1'), false);
	});

	it('names a pattern hit, and does not call a strict-only write one', () => {
		assert.match(confirmMessage('strict', 'TRUNCATE t', 'postgres') ?? '', /^Pattern check: TRUNCATE detected\./);
		const strictOnly = confirmMessage('strict', 'INSERT INTO t VALUES (1)', 'postgres') ?? '';
		assert.doesNotMatch(strictOnly, /Pattern check/);
		assert.match(strictOnly, /not a database safeguard/);
	});
});
