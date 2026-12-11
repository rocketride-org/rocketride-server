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
 * node:test suite for the Agent Connections stand-in: the server's rules as
 * the seam states them — who may write which level, a level choosing only its
 * own connections, delete sending choices back to their default, used-by
 * counts, and secrets kept apart. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ServiceProperty } from 'rocketride';

import type { IConnectionType } from './api';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { buildConnectionCreate } from './model';
import { CONNECTIONS, DEV, DS, TYPES, seedFor } from './testSeed';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * One node's choices as the stand-in now holds them.
 *
 * @param api - The stand-in.
 * @param agentKey - The agent.
 * @param nodeId - The node.
 * @returns Its choices.
 */
async function choicesOf(api: ReturnType<typeof createMemoryAgentConnectionsApi>, agentKey: string, nodeId: string) {
	const agents = await api.listAgents();
	return agents.find((agent) => agent.key === agentKey)?.nodes.find((node) => node.nodeId === nodeId)?.choices;
}

const RAG = 'dev:rag/my-rag.pipe';

/** A Qdrant connection's fields and key, as the server takes them: every required one. */
const QDRANT_FIELDS = { url: 'https://q:6333' };
const QDRANT_KEY = { apikey: 'secret-abcd' };

/** The seed's types with Qdrant as the server answers it: its collections a field, what a connection allows. */
const SCOPED_TYPES = TYPES.map((type) => (type.type === 'qdrant' ? { ...type, fields: [...type.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] } as ServiceProperty] } : type));

// =============================================================================
// TESTS
// =============================================================================

test('a member writes their own level only', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('member'));
	// Their own choice, of their own connection
	await api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'user' }, connectionId: 'c3' }]);
	assert.equal((await choicesOf(api, RAG, 'r3'))?.user, 'c3');
	// A team's or the workspace's: refused, and nothing changes
	await assert.rejects(api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'team', teamId: DEV.id }, connectionId: null }]), /team admin/);
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'org' }, name: 'w', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /workspace admin/);
	assert.equal((await choicesOf(api, RAG, 'r3'))?.teams[DEV.id], 'c4');
});

test('a level chooses only its own connections of the node’s type', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	// The workspace's connection at Me: refused (each level its own)
	await assert.rejects(api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'user' }, connectionId: 'c5' }]), /cannot be chosen/);
	// Another type's connection: refused
	await assert.rejects(api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'user' }, connectionId: 'c6' }]), /cannot be chosen/);
	// A refused batch changes nothing, even its valid part
	await assert.rejects(api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'user' }, connectionId: 'c3' }, { level: { kind: 'org' }, connectionId: 'c4' }]));
	assert.equal((await choicesOf(api, RAG, 'r3'))?.user, undefined);
	// Each level its own: accepted, and null goes back to the default
	await api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'org' }, connectionId: 'c5' }, { level: { kind: 'team', teamId: DS.id }, connectionId: null }]);
	const choices = await choicesOf(api, RAG, 'r3');
	assert.equal(choices?.org, 'c5');
	assert.equal(choices?.teams[DS.id], undefined);
});

test('a choice of an id that names no connection is refused, and its batch changes nothing', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	await assert.rejects(api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'user' }, connectionId: 'no-such' }]), /No connection no-such/);
	// Checked before any change applies: the valid part of the batch is not kept
	await assert.rejects(api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'team', teamId: DS.id }, connectionId: null }, { level: { kind: 'user' }, connectionId: 'no-such' }]));
	assert.equal((await choicesOf(api, RAG, 'r3'))?.teams[DS.id], 'c9');
	// Null still goes back to the default
	await api.setNodeChoices(RAG, 'r3', [{ level: { kind: 'team', teamId: DS.id }, connectionId: null }]);
	assert.equal((await choicesOf(api, RAG, 'r3'))?.teams[DS.id], undefined);
});

test('the list holds the caller’s own, their home and administered teams’, and the workspace’s connections', async () => {
	const ids = async (caller: Parameters<typeof seedFor>[0]): Promise<string[]> => (await createMemoryAgentConnectionsApi(seedFor(caller)).listConnections()).map((connection) => connection.id).sort();
	// A member of Development who administers nothing: never Data Science's
	assert.deepEqual(await ids('member'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8']);
	// An admin of Development only: the same
	assert.deepEqual(await ids('teamAdmin'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8']);
	// An admin of both teams sees Data Science's too
	assert.deepEqual(await ids('admin'), ['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8', 'c9']);
});

test('the scopes field and what a connection allows stay one list', async () => {
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), types: SCOPED_TYPES });
	// A create that lists scopes allows exactly them; an empty list allows none; none listed is unscoped
	const scoped = await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'docs-vectors', fields: { url: 'https://q:6333', scopes: ['docs'] }, secretFields: QDRANT_KEY });
	assert.deepEqual(scoped.grants, ['docs']);
	assert.deepEqual((await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'none-vectors', fields: { ...QDRANT_FIELDS, scopes: [] }, secretFields: QDRANT_KEY })).grants, []);
	assert.equal((await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'open-vectors', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY })).grants, undefined);
	// An update that lists scopes replaces both; one that lists none keeps both
	const replaced = await api.updateConnection(scoped.id, { fields: { url: 'https://q:6333', scopes: ['docs', 'tickets'] } });
	assert.deepEqual([replaced.grants, replaced.fields.scopes], [['docs', 'tickets'], ['docs', 'tickets']]);
	const kept = await api.updateConnection(scoped.id, { fields: { url: 'https://r:6333' } });
	assert.deepEqual([kept.grants, kept.fields], [['docs', 'tickets'], { url: 'https://r:6333', scopes: ['docs', 'tickets'] }]);
	// Allow widens both
	const allowed = await api.allowAccess(scoped.id, ['invoices']);
	assert.deepEqual([allowed.grants, allowed.fields.scopes], [['docs', 'tickets', 'invoices'], ['docs', 'tickets', 'invoices']]);
});

test('a form save with what it loaded keeps a scope allowed since and drops only its own removal (R254)', async () => {
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), types: SCOPED_TYPES });
	const scoped = await api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'docs-vectors', fields: { url: 'https://q:6333', scopes: ['docs', 'payroll'] }, secretFields: QDRANT_KEY });
	// The form loaded docs and payroll; a run's allow adds invoices after that
	await api.allowAccess(scoped.id, ['invoices']);
	// The form saves docs and reports: payroll removed, reports added; invoices stays
	const saved = await api.updateConnection(scoped.id, { fields: { url: 'https://q:6333', scopes: ['docs', 'reports'] }, scopesLoaded: ['docs', 'payroll'] });
	assert.deepEqual([saved.grants, saved.fields.scopes], [['docs', 'invoices', 'reports'], ['docs', 'invoices', 'reports']]);
});

test('a connection seeded with a problem is listed with it until it is deleted', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const api = createMemoryAgentConnectionsApi({ ...seedFor('admin'), connections: [...CONNECTIONS.filter((connection) => connection.id !== 'c4'), { ...CONNECTIONS.find((connection) => connection.id === 'c4')!, problem }] });
	const listed = async () => (await api.listConnections()).find((connection) => connection.id === 'c4');
	assert.equal((await listed())?.problem, problem);
	// A rename keeps it: only the server says when it is cleared
	await api.updateConnection('c4', { name: 'old-vectors' });
	assert.equal((await listed())?.problem, problem);
	// Deleted, it is gone, and the team's choice of it goes back to the default
	await api.deleteConnection('c4');
	assert.equal(await listed(), undefined);
	assert.equal((await choicesOf(api, RAG, 'r3'))?.teams[DEV.id], undefined);
});

test('deleting a connection sends its choices back to their default; used-by counts them', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	// team-key is chosen by Development for two nodes
	const before = (await api.listConnections()).find((connection) => connection.id === 'c7');
	assert.equal(before?.usedBy, 2);
	await api.deleteConnection('c7');
	assert.equal((await api.listConnections()).some((connection) => connection.id === 'c7'), false);
	assert.equal((await choicesOf(api, RAG, 'r6'))?.teams[DEV.id], undefined);
	assert.equal((await choicesOf(api, 'dev:email/email.pipe', 'r7'))?.teams[DEV.id], undefined);
});

test('a created connection keeps its secrets apart, with only their paths and a hint', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('teamAdmin'));
	const created = await api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, name: 'dev-vectors', fields: { url: 'https://q:6333' }, secretFields: { apikey: 'secret-abcd' } });
	assert.equal(created.ownerName, 'Development');
	assert.deepEqual(created.secretsSet, ['apikey']);
	assert.equal(created.secretHint, 'abcd');
	assert.equal(JSON.stringify(created).includes('secret-abcd'), false);
	assert.deepEqual(api.secretsOf(created.id), { apikey: 'secret-abcd' });
	// A team the caller does not administer is refused
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'team', teamId: DS.id }, name: 'x', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /team admin/);
	// A name the keyring would refuse is refused here too
	await assert.rejects(api.createConnection({ type: 'qdrant', level: { kind: 'user' }, name: 'bad name', fields: QDRANT_FIELDS, secretFields: QDRANT_KEY }), /letters, digits/);
});

test('a create is refused as the server refuses it: non-empty secret fields, only declared fields, every required one', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const create = (fields: Record<string, unknown>, secretFields: Record<string, string>, type = 'qdrant') => api.createConnection({ type, level: { kind: 'user' }, name: 'vectors', fields, secretFields });
	// Secret fields of non-empty text (several allowed, each declared): an empty one is refused, and none is refused
	// only for a type that requires its key
	await assert.rejects(create(QDRANT_FIELDS, {}), /A qdrant connection needs apikey in secretFields/);
	await assert.rejects(create(QDRANT_FIELDS, { apikey: '' }), /each non-empty text/);
	// Several are one secret, but each must be one the type declares (the seed postgres declares only password)
	await assert.rejects(create({ host: 'h' }, { password: 'pw-1111', token: 'tk-2222' }, 'postgres'), /secretFields names token: no secret field of a postgres connection/);
	// A field is secret or not, never both
	await assert.rejects(create({ ...QDRANT_FIELDS, apikey: 'x' }, QDRANT_KEY), /apikey cannot be both a secret field and a field/);
	// Only what the type declares, under its paths and kind
	await assert.rejects(create({ 'qdrant.url': 'https://q:6333' }, QDRANT_KEY), /fields names qdrant\.url: no field of a qdrant connection, which takes url/);
	await assert.rejects(create(QDRANT_FIELDS, { token: 'secret-abcd' }), /secretFields names token: no secret field of a qdrant connection, which takes apikey/);
	await assert.rejects(create({ apikey: 'k' }, { url: 'secret-abcd' }), /names apikey: no field/);
	// Every required one of each kind
	await assert.rejects(create({}, QDRANT_KEY), /A qdrant connection needs url in fields/);
	await assert.rejects(create({}, { apikey: 'k' }, 'nosuch'), /nosuch is no credential type this server serves/);
	// Nothing was added by any of them
	assert.equal((await api.listConnections()).some((connection) => connection.name === 'vectors'), false);
	// Well formed, it is added
	assert.equal((await create(QDRANT_FIELDS, QDRANT_KEY)).name, 'vectors');
});

test('a connection of a type whose secret is optional may hold none, as the server keeps {}', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	// Created with no secret field: kept with none, and no hint
	const keyless = await api.createConnection({ type: 'postgres', level: { kind: 'user' }, name: 'local-db', fields: { host: 'localhost' }, secretFields: {} });
	assert.deepEqual(keyless.secretsSet, []);
	assert.equal(keyless.secretHint, undefined);
	assert.deepEqual(api.secretsOf(keyless.id), {});
	// Given one later; {} on an update is refused, whatever the type requires, since a field left out is kept
	await api.updateConnection(keyless.id, { secretFields: { password: 'pw-12345678' } });
	assert.deepEqual(api.secretsOf(keyless.id), { password: 'pw-12345678' });
	await assert.rejects(api.updateConnection(keyless.id, { secretFields: {} }), /secretFields names at least one secret field: a secret field left out of an update is kept/);
	await assert.rejects(api.updateConnection('c3', { secretFields: {} }), /secretFields names at least one secret field/);
	assert.deepEqual(api.secretsOf(keyless.id), { password: 'pw-12345678' });
	assert.deepEqual(api.secretsOf('c3'), { apikey: 'prod-key-7c2e' });
});

test('a sign-in’s grant is a secret field, as the form sends it', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const google = TYPES.find((type) => type.type === 'google')!;
	// The form's own create for Google's user sign-in: the grant goes among the secret fields
	const input = buildConnectionCreate('google', { kind: 'user' }, 'mine', google.fields!, { authType: 'user', user: { userAuth: 'grant-token' } });
	assert.deepEqual(input.secretFields, { 'user.userAuth': 'grant-token' });
	const created = await api.createConnection(input);
	assert.deepEqual(created.secretsSet, ['user.userAuth']);
	assert.deepEqual(api.secretsOf(created.id), { 'user.userAuth': 'grant-token' });
	// Sent in the clear instead, it is no plain field of the type
	await assert.rejects(api.createConnection({ ...input, name: 'mine-2', fields: { authType: 'user', 'user.userAuth': 'grant-token' }, secretFields: { 'user.userAuth': 'x' } }), /cannot be both a secret field and a field/);
	await assert.rejects(api.createConnection({ type: 'google', level: { kind: 'user' }, name: 'mine-3', fields: { authType: 'user', 'user.userAuth': 'grant-token' }, secretFields: { 'service.adminEmail': 'a@b.c' } }), /fields names user\.userAuth: no field of a google connection/);
});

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

test('an update edits the secret, and is checked as a create is', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const created = await api.createConnection({ type: 'postgres', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: { password: 'pw-1111' } });
	const updated = await api.updateConnection(created.id, { name: 'db-2', secretFields: { password: 'pw-3333' } });
	assert.equal(updated.name, 'db-2');
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-3333' });
	// Nothing to change, an undeclared secret beside a declared one, an undeclared one, a required field left out: refused, nothing changed
	await assert.rejects(api.updateConnection(created.id, {}), /update changes at least one of/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { password: 'a', token: 'b' } }), /secretFields names token: no secret field of a postgres connection/);
	await assert.rejects(api.updateConnection(created.id, { secretFields: { token: 'tk-2222' } }), /no secret field of a postgres connection/);
	await assert.rejects(api.updateConnection('c3', { fields: {} }), /A qdrant connection needs url in fields/);
	// A field may not become what the kept secret already is
	await assert.rejects(api.updateConnection(created.id, { fields: { host: 'h', password: 'x' } }), /no field of a postgres connection|cannot be both/);
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-3333' });
	assert.equal((await api.listConnections()).find((connection) => connection.id === 'c3')?.fields.url, 'https://qdrant.acme.io:6333');
});

test('tests: a saved one passes by default and records its last test; one not added yet has none', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	assert.equal((await api.testConnection({ connectionId: 'c3' })).ok, true);
	assert.equal((await api.listConnections()).find((connection) => connection.id === 'c3')?.lastTest?.ok, true);
	const draft = await api.testConnection({ input: { type: 'qdrant', level: { kind: 'user' }, name: 'x', fields: {}, secretFields: {} } });
	assert.equal(draft.available, false);
});

test('allowing access widens the grant', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const allowed = await api.allowAccess('c1', ['sheets']);
	assert.deepEqual(allowed.grants, ['gmail.send', 'sheets']);
	// A sign-in's grant is not a field: its fields are untouched
	assert.deepEqual(allowed.fields, { authType: 'user' });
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
