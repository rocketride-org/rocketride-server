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
// DIRECT PIPE — the setting a direct database's node holds its database in
// =============================================================================
//
// The database node's own schema says which setting holds the database it
// opens: the setting its connection narrows, else the one the schema names
// for the database. A node whose schema gives none is opened directly only
// when its connection type has a database field and it runs SQL statements
// (ClickHouse): the node is then given no database.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { DirectDatabase } from '../src/connect';
import { databaseOnConnection, databaseSettingOf, directNodeConfig } from '../src/connect/directPipe';

// =============================================================================
// FIXTURES
// =============================================================================

/** A login database node, as the catalogue serves it: its connection narrows `database`. */
const POSTGRES = {
	credentials: { type: 'postgres', scopes: [{ field: 'database' }] },
	properties: [
		{ name: 'database', path: 'database', type: 'string' },
		{ name: 'table', path: 'table', type: 'string' },
	],
};

/** Hotdata, as the catalogue serves it: its connection narrows nothing; the schema names `database_id`. */
const HOTDATA = {
	credentials: { type: 'hotdata' },
	properties: [
		{ name: 'database_id', path: 'database_id', type: 'string' },
		{ name: 'ttl', path: 'ttl', type: 'string' },
	],
};

/**
 * ClickHouse, as the catalogue serves it from
 * nodes/src/nodes/db_clickhouse/services.json: no setting of its own for the
 * database, and a connection that narrows nothing.
 */
const CLICKHOUSE = {
	credentials: { type: 'clickhouse', label: 'ClickHouse' },
	properties: [
		{ name: 'clickhouse.db_description', path: 'db_description', type: 'string' },
		{ name: 'clickhouse.table', path: 'table', type: 'string' },
		{ name: 'clickhouse.max_attempts', path: 'max_attempts', type: 'integer' },
		{ name: 'clickhouse.allow_execute', path: 'allow_execute', type: 'boolean' },
	],
};

/** The ClickHouse connection type's fields, as the server resolves them: the database is one. */
const CLICKHOUSE_FIELDS = ['host', 'port', 'user', 'password', 'tls', 'database'].map((name) => ({ name, path: name, type: 'string' }));

/** A connection type with no field for the database (Postgres's: its node holds the database). */
const POSTGRES_FIELDS = ['host', 'port', 'user', 'password'].map((name) => ({ name, path: name, type: 'string' }));

/**
 * HydraDB, as the catalogue serves it from
 * nodes/src/nodes/graph_hydradb/services.json: a `database` node too, whose
 * connection names the database, but it runs no SQL statements (no
 * allow_execute setting).
 */
const HYDRADB = {
	credentials: { type: 'hydradb', label: 'HydraDB' },
	properties: [
		{ name: 'hydradb.collection', path: 'collection', type: 'string' },
		{ name: 'hydradb.max_results', path: 'max_results', type: 'integer' },
	],
};

/** The HydraDB connection type's fields, as the server resolves them. */
const HYDRADB_FIELDS = ['database', 'apikey', 'customEndpoint', 'caCertificate'].map((name) => ({ name, path: name, type: 'string' }));

/** A node with no setting for a database. */
const NONE = { credentials: { type: 'acme' }, properties: [{ name: 'table', path: 'table', type: 'string' }] };

/**
 * A direct record on a provider.
 *
 * @param provider - The database node's provider.
 * @returns The record.
 */
const record = (provider: string): DirectDatabase => ({
	id: 'r1',
	name: 'Sales',
	mode: 'direct',
	provider,
	connection: { type: 'postgres', name: 'Sales DB', level: 'user' },
	database: 'sales',
});

// =============================================================================
// TESTS
// =============================================================================

describe('the setting a direct database node holds its database in', () => {
	it('a login database node writes the setting its connection narrows: database', () => {
		assert.equal(databaseSettingOf(POSTGRES), 'database');
		const config = directNodeConfig(record('rocketride.db_postgres'), 'database');
		assert.deepEqual(config, { connection: 'Sales DB', database: 'sales', allow_execute: true });
	});

	it('Hotdata writes the database under database_id, at the path its schema gives', () => {
		assert.equal(databaseSettingOf(HOTDATA), 'database_id');
		const config = directNodeConfig(record('rocketride.db_hotdata'), 'database_id');
		assert.deepEqual(config, { connection: 'Sales DB', database_id: 'sales', allow_execute: true });
	});

	it('a node whose schema gives no such setting is not offered', () => {
		assert.equal(databaseSettingOf(NONE), null);
		assert.equal(databaseSettingOf(undefined), null);
	});

	it('ClickHouse has no such setting; its connection names the database, and the node is given none', () => {
		assert.equal(databaseSettingOf(CLICKHOUSE), null);
		assert.equal(databaseOnConnection(CLICKHOUSE, CLICKHOUSE_FIELDS), true);
		const { database: _dropped, ...bare } = record('rocketride.db_clickhouse');
		const config = directNodeConfig({ ...bare, connection: { type: 'clickhouse', name: 'Analytics', level: 'user' } }, null);
		assert.deepEqual(config, { connection: 'Analytics', allow_execute: true });
	});

	it('a node does not open its connection\'s database when the connection type has no database field, or its fields are not resolved yet', () => {
		assert.equal(databaseOnConnection(CLICKHOUSE, POSTGRES_FIELDS), false);
		assert.equal(databaseOnConnection(CLICKHOUSE, null), false);
		assert.equal(databaseOnConnection(CLICKHOUSE, undefined), false);
	});

	it('a node with a database setting of its own holds the database itself, whatever its connection has', () => {
		assert.equal(databaseOnConnection(POSTGRES, CLICKHOUSE_FIELDS), false);
		assert.equal(databaseOnConnection(undefined, CLICKHOUSE_FIELDS), false);
	});

	it('HydraDB, whose connection names the database but which runs no SQL statements, is not opened directly', () => {
		assert.equal(databaseSettingOf(HYDRADB), null);
		assert.equal(databaseOnConnection(HYDRADB, HYDRADB_FIELDS), false);
	});
});
