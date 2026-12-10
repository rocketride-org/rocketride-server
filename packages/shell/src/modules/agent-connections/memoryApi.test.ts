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
 * update replaces or removes only the secret fields it names, and get says
 * which are held. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { IConnectionType } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { CONNECTIONS, DS, TYPES, seedFor } from './testSeed';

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

test('a held optional secret is removed by name, the others kept, and get says which are held', async () => {
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), types: [...TYPES, ...SECRET_TYPES] });
	const held = { password: 'pw-1111', readPassword: 'read-2222', sslkey: 'key-3333', sslpassword: 'kp-4444' };
	const created = await api.createConnection({ type: 'pglogin', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: held });
	assert.deepEqual((await api.getConnection!(created.id)).secretFieldsHeld, ['password', 'readPassword', 'sslkey', 'sslpassword']);

	// Removed with another set in the same edit; one not held removes nothing
	await api.updateConnection(created.id, { secretFields: { password: 'pw-5555' }, clearSecretFields: ['readPassword', 'sslkey'] });
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-5555', sslpassword: 'kp-4444' });
	await api.updateConnection(created.id, { clearSecretFields: ['readPassword'] });
	const read = await api.getConnection!(created.id);
	assert.deepEqual(read.secretFieldsHeld, ['password', 'sslpassword']);
	assert.equal(read.heldUnknown, undefined);
});

test('a removal the type does not allow is refused, naming it, and nothing changes', async () => {
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), types: [...TYPES, ...SECRET_TYPES] });
	const created = await api.createConnection({ type: 'twokey', level: { kind: 'user' }, name: 'k', fields: { url: 'https://k.example.com' }, secretFields: { apikey: 'key-1111', signing: 'sign-2222' } });
	await assert.rejects(api.updateConnection(created.id, { clearSecretFields: ['apikey'] }), /A twokey connection requires apikey: a required secret field can be replaced, never removed/);
	await assert.rejects(api.updateConnection(created.id, { clearSecretFields: ['token'] }), /clearSecretFields names token: no secret field of a twokey connection/);
	await assert.rejects(api.updateConnection(created.id, { clearSecretFields: [] }), /clearSecretFields is a list of the secret fields to remove/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { signing: 'sign-3333' }, clearSecretFields: ['signing'] }), /signing cannot be both given in secretFields and removed/);
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'key-1111', signing: 'sign-2222' });
});

test('get answers an unknown or unseen connection alike, and a disabled one as not known', async () => {
	const off = { id: 'c-off', name: 'off-db', type: 'postgres', level: { kind: 'user' as const }, ownerName: 'Rod', origin: '', fields: { host: 'h' }, secretsSet: ['password'], status: 'disabled' as const, secrets: { password: 'pw-1111' } };
	const api = createMemoryAgentConnectionsApi({ ...seedFor('member'), connections: [...CONNECTIONS, off] });
	// Unknown, and another team's the caller cannot see: one answer
	await assert.rejects(api.getConnection!('no-such-row'), /No credential with that id is yours to use/);
	const unseen = CONNECTIONS.find((row) => row.level.kind === 'team' && row.level.teamId === DS.id)!;
	await assert.rejects(api.getConnection!(unseen.id), /No credential with that id is yours to use/);
	// Disabled: which secret fields it holds is not known, and never read as none
	const read = await api.getConnection!('c-off');
	assert.equal(read.heldUnknown, true);
	assert.equal(read.secretFieldsHeld, undefined);
	assert.match(read.heldUnknownReason ?? '', /enable it to see which secret fields it holds/);
	// A listing says nothing of what is held
	assert.equal((await api.listConnections()).find((row) => row.id === 'c-off')?.secretFieldsHeld, undefined);
});
