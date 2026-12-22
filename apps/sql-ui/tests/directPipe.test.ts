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
// for the database. A node whose schema gives none is not opened directly.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { DirectDatabase } from '../src/connect';
import { databaseSettingOf, directNodeConfig } from '../src/connect/directPipe';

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
});
