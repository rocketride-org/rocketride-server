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
// ROW LINKS — foreign-key filters for the record drawer
// =============================================================================
//
// A foreign key opens its parent row by a bound lookup on the referenced
// columns; "Referencing rows" filters the child table on every key column.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { SqlSchemaTable } from '../src/connect';
import type { RelationEdge, RelationGraph } from '../src/schema/relations';
import { keyFilter, rowLinks } from '../src/schema/relations';
import { buildPageStatements, buildRowLookup, holdToFilters } from '../src/sql/paging';

/** order_items.order_id -> orders.id */
const SINGLE: RelationEdge = { id: 0, table: 'order_items', columns: ['order_id'], refTable: 'orders', refColumns: ['id'] };

/** shipments(region, order_no) -> orders(region, number) */
const COMPOSITE: RelationEdge = { id: 1, table: 'shipments', columns: ['region', 'order_no'], refTable: 'orders', refColumns: ['region', 'number'] };

const ORDERS: SqlSchemaTable = {
	columns: [
		{ column: 'id', type: 'INTEGER' },
		{ column: 'region', type: 'TEXT' },
		{ column: 'number', type: 'INTEGER' },
	],
	primary_key: ['id'],
};

const SHIPMENTS: SqlSchemaTable = {
	columns: [
		{ column: 'id', type: 'INTEGER' },
		{ column: 'region', type: 'TEXT' },
		{ column: 'order_no', type: 'INTEGER' },
	],
	primary_key: ['id'],
};

describe('keyFilter toward the parent', () => {
	it('looks the parent row up by its key, bound', () => {
		const filter = keyFilter(SINGLE, { id: 5, order_id: 4711 }, 'parent');
		assert.deepEqual(filter, { id: ['4711'] });
		const lookup = buildRowLookup('postgres', 'orders', ORDERS, filter ?? {});
		assert.equal(lookup.sql, 'SELECT * FROM "orders" WHERE "id" IN ($1) ORDER BY "id" ASC LIMIT 2 OFFSET 0');
		assert.deepEqual(lookup.params, ['4711']);
	});

	it('matches every column of a composite key', () => {
		const filter = keyFilter(COMPOSITE, { region: 'eu', order_no: 0 }, 'parent');
		assert.deepEqual(filter, { region: ['eu'], number: ['0'] });
		const lookup = buildRowLookup('mysql', 'orders', ORDERS, filter ?? {});
		assert.match(lookup.sql, /WHERE `region` IN \(\$1\) AND `number` IN \(\$2\)/);
		assert.deepEqual(lookup.params, ['eu', '0']);
		assert.doesNotMatch(lookup.sql, /'eu'/);
	});

	it('gives no link when a key value is NULL, missing or not a plain value', () => {
		assert.equal(keyFilter(SINGLE, { id: 1 }, 'parent'), null);
		assert.equal(keyFilter(COMPOSITE, { region: 'eu', order_no: null }, 'parent'), null);
		assert.equal(keyFilter(SINGLE, { order_id: { nested: 1 } }, 'parent'), null);
	});

	it('gives no link for a number JSON may have rounded', () => {
		// 2^53 + 1 parses as 2^53: a lookup would read a different row.
		assert.equal(keyFilter(SINGLE, JSON.parse('{"order_id":9007199254740993}'), 'parent'), null);
		assert.equal(keyFilter(SINGLE, { order_id: 12.5 }, 'parent'), null);
		assert.equal(keyFilter(SINGLE, JSON.parse('{"id":1234567890123456789}'), 'children'), null);
		assert.deepEqual(keyFilter(SINGLE, { order_id: Number.MAX_SAFE_INTEGER }, 'parent'), { id: ['9007199254740991'] });
	});
});

describe('keyFilter toward the referencing rows', () => {
	it('filters the child table on every key column, bound', () => {
		assert.deepEqual(keyFilter(SINGLE, { id: 42, region: 'eu', number: 7 }, 'children'), { order_id: ['42'] });
		const filter = keyFilter(COMPOSITE, { id: 42, region: 'eu', number: 7 }, 'children');
		assert.deepEqual(filter, { region: ['eu'], order_no: ['7'] });
		const stmts = buildPageStatements('postgres', 'shipments', SHIPMENTS, { page: 1, size: 50, sort: [], filters: filter ?? {} });
		assert.match(stmts.count, /WHERE "region" IN \(\$1\) AND "order_no" IN \(\$2\)$/);
		assert.deepEqual(stmts.params, ['eu', '7']);
		assert.equal(keyFilter(COMPOSITE, { region: null, number: 7 }, 'children'), null);
	});
});

describe('holdToFilters', () => {
	const req = { page: 1, size: 50, sort: [], filters: {} };

	it('holds every page of the child table to the key', () => {
		const stmts = buildPageStatements('postgres', 'shipments', SHIPMENTS, holdToFilters(req, { order_no: ['7'] }));
		assert.match(stmts.select, /WHERE "order_no" IN \(\$1\)/);
		assert.deepEqual(stmts.params, ['7']);
	});

	it('ANDs the key with a filter the user sets on the same column', () => {
		const user = { ...req, filters: { order_no: ['1', '2'] } };
		const stmts = buildPageStatements('postgres', 'shipments', SHIPMENTS, holdToFilters(user, { order_no: ['7'] }));
		assert.match(stmts.count, /WHERE "order_no" IN \(\$1, \$2\) AND "order_no" IN \(\$3\)$/);
		assert.deepEqual(stmts.params, ['1', '2', '7']);
	});
});

describe('rowLinks', () => {
	const ITEMS: SqlSchemaTable = { columns: [{ column: 'id', type: 'INTEGER' }, { column: 'order_id', type: 'INTEGER' }] };
	const graph: RelationGraph = { tables: ['orders', 'order_items'], edges: [SINGLE] };
	const tables = { orders: ORDERS, order_items: ITEMS };

	it('links a foreign-key row to its parent and a parent row to its children', () => {
		assert.deepEqual(rowLinks(graph, tables, 'order_items', { id: 1, order_id: 4711 }, 'parent'), [{ edge: SINGLE, filter: { id: ['4711'] } }]);
		assert.deepEqual(rowLinks(graph, tables, 'orders', { id: 42 }, 'children'), [{ edge: SINGLE, filter: { order_id: ['42'] } }]);
		// No link into a table the snapshot does not hold.
		assert.deepEqual(rowLinks(graph, { order_items: ITEMS }, 'order_items', { order_id: 4711 }, 'parent'), []);
	});

	it('gives no link on a binary key: its value arrives as text that cannot match', () => {
		const binary = (type: string): Record<string, SqlSchemaTable> => ({
			orders: { columns: [{ column: 'id', type }] },
			order_items: { columns: [{ column: 'order_id', type }] },
		});
		for (const type of ['BINARY(16)', 'VARBINARY(32)', 'BLOB', 'bytea']) {
			assert.deepEqual(rowLinks(graph, binary(type), 'order_items', { order_id: '<memory at 0x1>' }, 'parent'), [], type);
			assert.deepEqual(rowLinks(graph, binary(type), 'orders', { id: '\ufffd:' }, 'children'), [], type);
		}
	});
});
