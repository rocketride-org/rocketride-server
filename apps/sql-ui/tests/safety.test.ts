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
const asks = (level: SafetyLevel, sql: string, dialect: 'postgres' | 'mysql' = 'postgres'): boolean => confirmMessage(level, sql, dialect) !== null;

describe('readSafetyLevel', () => {
	it('keeps checks off for users who switched them off', () => {
		assert.equal(readSafetyLevel(false), 'off');
	});

	it('reads the three levels as stored, and anything else as default', () => {
		assert.equal(readSafetyLevel('strict'), 'strict');
		assert.equal(readSafetyLevel('off'), 'off');
		for (const stored of ['default', true, undefined, 'OFF']) {
			assert.equal(readSafetyLevel(stored), 'default', String(stored));
		}
	});
});

describe('confirmMessage', () => {
	it('strict confirms every write and schema change', () => {
		assert.equal(asks('strict', 'INSERT INTO t VALUES (1)'), true);
		assert.equal(asks('strict', 'CREATE TABLE t (id int)'), true);
	});

	it('strict confirms statements it cannot tell are reads, except session statements', () => {
		assert.equal(asks('strict', 'DO $$ BEGIN DELETE FROM orders; END $$'), true);
		for (const sql of ['SET search_path TO app', 'BEGIN', '-- note']) {
			assert.equal(asks('strict', sql), false, sql);
		}
		for (const sql of ['RESET MASTER', 'SET GLOBAL autocommit = 0', "SET PASSWORD FOR 'app'@'%' = 'x'"]) {
			assert.equal(asks('strict', sql, 'mysql'), true, sql);
		}
	});

	it('strict does not confirm reads', () => {
		assert.equal(asks('strict', 'SELECT 1'), false);
		assert.equal(asks('strict', 'EXPLAIN DELETE FROM t'), false);
	});

	it('default confirms pattern hits only', () => {
		assert.equal(asks('default', 'DELETE FROM t'), true);
		assert.equal(asks('default', 'INSERT INTO t VALUES (1)'), false);
	});

	it('off confirms nothing', () => {
		assert.equal(asks('off', 'DELETE FROM t'), false);
	});

	it('treats EXPLAIN ANALYZE, EXPLAIN ANALYSE and DESCRIBE ANALYZE as the statement they run', () => {
		assert.equal(asks('default', 'EXPLAIN ANALYZE DELETE FROM t'), true);
		assert.equal(asks('default', 'EXPLAIN ANALYSE DELETE FROM t'), true);
		assert.equal(asks('strict', 'EXPLAIN ANALYZE INSERT INTO t VALUES (1)'), true);
		assert.equal(asks('default', 'DESC ANALYZE UPDATE t JOIN u ON t.id = u.id SET t.x = 1', 'mysql'), true);
		assert.equal(asks('strict', 'DESCRIBE ANALYZE DELETE t FROM t JOIN u ON t.id = u.id WHERE u.x = 1', 'mysql'), true);
		assert.equal(asks('strict', 'DESCRIBE orders', 'mysql'), false);
	});

	it('names a pattern hit, and does not call a strict-only write one', () => {
		assert.match(confirmMessage('strict', 'TRUNCATE t', 'postgres') ?? '', /^Pattern check: TRUNCATE detected\./);
		assert.doesNotMatch(confirmMessage('strict', 'INSERT INTO t VALUES (1)', 'postgres') ?? '', /Pattern check/);
	});
});
