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

/**
 * node:test suite for the Agent Connections stand-in's secret updates: an
 * update replaces only the secret fields it names. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { IConnectionType } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { TYPES, seedFor } from './testSeed';

// =============================================================================
// HELPERS
// =============================================================================

/** A database login with four optional secret fields, and a type requiring both of its two. */
const SECRET_TYPES: IConnectionType[] = [
	{
		type: 'pglogin',
		label: 'Database login',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string' },
			...['password', 'readPassword', 'sslkey', 'sslpassword'].map((name) => ({ name, path: name, title: name, type: 'string', secret: true })),
		],
	},
	{
		type: 'twokey',
		label: 'Two keys',
		fields: [
			{ name: 'url', path: 'url', title: 'URL', type: 'string' },
			{ name: 'apikey', path: 'apikey', title: 'Key', type: 'string', secret: true, required: true },
			{ name: 'signing', path: 'signing', title: 'Signing', type: 'string', secret: true, required: true },
		],
	},
] as IConnectionType[];

// =============================================================================
// TESTS
// =============================================================================

test('changing a database password keeps its read password and client key', async () => {
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), types: [...TYPES, ...SECRET_TYPES] });
	const held = { password: 'pw-1111', readPassword: 'read-2222', sslkey: 'key-3333', sslpassword: 'kp-4444' };
	const created = await api.createConnection({ type: 'pglogin', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: held });
	// The form sends only the field typed: the others stay held
	const updated = await api.updateConnection(created.id, { secretFields: { password: 'pw-5555' } });
	assert.deepEqual(api.secretsOf(created.id), { ...held, password: 'pw-5555' });
	assert.deepEqual([...updated.secretsSet].sort(), ['password', 'readPassword', 'sslkey', 'sslpassword']);
});

test('changing one of two required secrets needs no retyping of the other', async () => {
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), types: [...TYPES, ...SECRET_TYPES] });
	const created = await api.createConnection({ type: 'twokey', level: { kind: 'user' }, name: 'k', fields: { url: 'https://k.example.com' }, secretFields: { apikey: 'key-1111', signing: 'sign-2222' } });
	await api.updateConnection(created.id, { secretFields: { apikey: 'key-3333' } });
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'key-3333', signing: 'sign-2222' });
	// A create still needs both
	await assert.rejects(api.createConnection({ type: 'twokey', level: { kind: 'user' }, name: 'k2', fields: { url: 'https://k.example.com' }, secretFields: { apikey: 'key-1111' } }), /A twokey connection needs signing in secretFields/);
});
