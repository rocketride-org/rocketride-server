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
	it('keeps a stored false off, reads the levels as stored, and anything else as default', () => {
		assert.equal(readSafetyLevel(false), 'off');
		assert.equal(readSafetyLevel('off'), 'off');
		assert.equal(readSafetyLevel('strict'), 'strict');
		for (const stored of [true, undefined]) assert.equal(readSafetyLevel(stored), 'default', String(stored));
	});
});

describe('confirmMessage', () => {
	it('strict confirms every write and schema change, and no read', () => {
		assert.equal(asks('strict', 'INSERT INTO t VALUES (1)'), true);
		assert.equal(asks('strict', 'CREATE TABLE t (id int)'), true);
		assert.equal(asks('strict', 'SELECT 1'), false);
	});

	it('strict confirms statements it cannot tell are reads, except session statements', () => {
		assert.equal(asks('strict', 'DO $$ BEGIN DELETE FROM orders; END $$'), true);
		for (const sql of ['SET search_path TO app', 'BEGIN', '-- note']) {
			assert.equal(asks('strict', sql), false, sql);
		}
		for (const sql of ['RESET MASTER', 'SET GLOBAL autocommit = 0', 'SET\n GLOBAL max_connections = 1', 'SET PERSIST max_connections = 1', "SET PASSWORD FOR 'app'@'%' = 'x'", 'SET DEFAULT ROLE app TO u']) {
			assert.equal(asks('strict', sql, 'mysql'), true, sql);
		}
	});

	it('default confirms pattern hits only', () => {
		assert.equal(asks('default', 'DELETE FROM t'), true);
		assert.equal(asks('default', 'INSERT INTO t VALUES (1)'), false);
	});

	it('off confirms nothing', () => {
		assert.equal(asks('off', 'DELETE FROM t'), false);
	});

	it('treats EXPLAIN ANALYSE and DESCRIBE ANALYZE as the statement they run', () => {
		assert.equal(asks('default', 'EXPLAIN ANALYSE DELETE FROM t'), true);
		assert.equal(asks('default', 'DESC ANALYZE UPDATE t JOIN u ON t.id = u.id SET t.x = 1', 'mysql'), true);
		assert.equal(asks('strict', 'DESCRIBE ANALYZE DELETE t FROM t JOIN u ON t.id = u.id WHERE u.x = 1', 'mysql'), true);
	});
});
