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
// ROW ESTIMATE — catalog statistics per dialect
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { buildEstimateStatement, readEstimate } from '../src/sql/estimate';

describe('row estimate', () => {
	it('reads each dialect catalog with the table name bound, never in the text', () => {
		const name = "o'rders; DROP TABLE x";
		const catalogs = { postgres: /pg_class/, mysql: /information_schema\.TABLES/, clickhouse: /system\.tables/ };
		for (const [dialect, catalog] of Object.entries(catalogs)) {
			const stmt = buildEstimateStatement(dialect as 'postgres' | 'mysql' | 'clickhouse', name);
			assert.ok(stmt, dialect);
			assert.match(stmt.sql, catalog);
			assert.match(stmt.sql, /\$1/);
			assert.ok(!stmt.sql.includes('rders'), dialect);
			assert.deepEqual(stmt.params, [name]);
		}
	});

	it('has no estimate for dialects without a cheap catalog figure', () => {
		assert.equal(buildEstimateStatement('neo4j', 'orders'), null);
		assert.equal(buildEstimateStatement('unknown', 'orders'), null);
	});

	it('shows a positive figure only', () => {
		assert.equal(readEstimate([{ estimate: '12345' }]), 12345);
		assert.equal(readEstimate([{ estimate: 7 }]), 7);
		// PostgreSQL reports -1 for a table never analysed; ClickHouse NULL for a view.
		for (const rows of [[{ estimate: -1 }], [{ estimate: 0 }], [{ estimate: null }], [], [{ estimate: 'n/a' }]]) {
			assert.equal(readEstimate(rows), null);
		}
	});
});
