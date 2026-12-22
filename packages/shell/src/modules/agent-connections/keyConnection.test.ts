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
 * node:test suite for a connection that is nothing but its key: which types
 * take a key alone (`keyFieldOf`), and what adding one sends
 * (`addKeyConnectionTo`). Run via `./builder shell:test-run`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ServiceProperty } from 'rocketride';

import type { AgentConnectionsApi, IConnectionRecord, IConnectionType, ICreateConnectionInput } from './api';
import { addKeyConnectionTo, keyFieldOf } from './keyConnection';
import { createAgentConnectionsStore } from './store';

// =============================================================================
// FIXTURES
// =============================================================================

/** An API key field, as the catalog resolves it. */
const APIKEY: ServiceProperty = { name: 'apikey', path: 'llm_anthropic.apikey', type: 'string', title: 'API key', secret: true, required: true } as ServiceProperty;

/** Anthropic: its key and nothing else. */
const ANTHROPIC: IConnectionType = { type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', fields: [APIKEY], scopes: [{ field: 'model' } as never] };

/** Moonshot: a key and a region that starts on its default. */
const MOONSHOT: IConnectionType = {
	type: 'moonshot',
	label: 'Moonshot AI',
	standardName: 'Moonshot AI',
	fields: [
		{ name: 'apikey', path: 'llm_kimi.apikey', type: 'string', secret: true, required: true } as ServiceProperty,
		{ name: 'region', path: 'llm_kimi.region', type: 'string', required: true, default: 'global', enum: [['global', 'Global'], ['cn', 'China']] } as ServiceProperty,
	],
};

/** An OpenAI-compatible server: its URL has no default, so a key is not enough. */
const COMPATIBLE: IConnectionType = {
	type: 'openai_compatible',
	label: 'OpenAI-compatible server',
	standardName: 'OpenAI-compatible server',
	fields: [
		{ name: 'url', path: 'llm_openai_api.url', type: 'string', required: true } as ServiceProperty,
		{ name: 'apikey', path: 'llm_openai_api.apikey', type: 'string', secret: true } as ServiceProperty,
	],
};

/** Amazon Bedrock: two secrets. */
const BEDROCK: IConnectionType = {
	type: 'bedrock',
	label: 'Amazon Bedrock',
	standardName: 'Amazon Bedrock',
	fields: [
		{ name: 'accessKey', path: 'llm_bedrock_connection.accessKey', type: 'string', secret: true, required: true } as ServiceProperty,
		{ name: 'secretKey', path: 'llm_bedrock_connection.secretKey', type: 'string', secret: true, required: true } as ServiceProperty,
	],
};

/** A sign-in type: its grant is the provider's, never pasted. */
const GOOGLE: IConnectionType = { type: 'google', label: 'Google', standardName: 'Google', fields: [{ name: 'grant', path: 'grant', type: 'oauth2' } as ServiceProperty] };

/**
 * A seam that records each create and answers it as the server would.
 *
 * @returns The seam and what it was asked to create.
 */
function recordingApi(): { api: AgentConnectionsApi; created: ICreateConnectionInput[] } {
	const created: ICreateConnectionInput[] = [];
	const rows: IConnectionRecord[] = [];
	const api = {
		context: async () => ({ user: { id: 'u1', name: 'Rod' }, homeTeam: null, teamsAdministered: [], workspace: { id: 'o1', name: 'Acme' }, workspaceAdmin: false }),
		connectionTypes: async () => [ANTHROPIC],
		listConnections: async () => rows,
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			const row: IConnectionRecord = { id: `c${created.length}`, type: input.type, name: input.name, level: input.level, ownerName: 'Rod', status: 'active', fields: input.fields, scopes: { model: '*' }, canEdit: true, used: true };
			rows.push(row);
			return row;
		},
	} as unknown as AgentConnectionsApi;
	return { api, created };
}

// =============================================================================
// WHICH TYPES TAKE A KEY ALONE
// =============================================================================

test('a type takes a key alone when its one secret is the only field without a default; a URL, a second secret or a sign-in needs the connection screen', () => {
	assert.equal(keyFieldOf(ANTHROPIC), 'llm_anthropic.apikey');
	assert.equal(keyFieldOf(MOONSHOT), 'llm_kimi.apikey', 'a region with a default needs nothing typed');
	assert.equal(keyFieldOf(COMPATIBLE), null);
	assert.equal(keyFieldOf(BEDROCK), null);
	assert.equal(keyFieldOf(GOOGLE), null);
	assert.equal(keyFieldOf({ ...ANTHROPIC, fields: null }), null, 'fields the catalog has not resolved are not known to be a key');
	assert.equal(keyFieldOf({ ...ANTHROPIC, standardName: null }), null, 'a type with no standard name gives a new connection no name');
});

// =============================================================================
// ADDING ONE
// =============================================================================

test("adding a key makes the person's own connection under the type's standard name, the key sealed apart and trimmed, the other fields at their defaults, and what it allows left to the server", async () => {
	const { api, created } = recordingApi();
	const store = createAgentConnectionsStore({ getApi: () => api });
	const added = await addKeyConnectionTo(store, ANTHROPIC, '  sk-ant-pasted-key-0123456789  ');
	assert.deepEqual(created, [{ type: 'anthropic', level: { kind: 'user' }, name: 'Anthropic', fields: {}, secretFields: { 'llm_anthropic.apikey': 'sk-ant-pasted-key-0123456789' } }]);
	assert.equal(added.name, 'Anthropic');
	assert.ok(store.getState().data?.connections.some((connection) => connection.id === added.id), 'the store reloads, so every screen shows it');

	await addKeyConnectionTo(store, MOONSHOT, 'mk-1');
	assert.deepEqual(created[1], { type: 'moonshot', level: { kind: 'user' }, name: 'Moonshot AI', fields: { 'llm_kimi.region': 'global' }, secretFields: { 'llm_kimi.apikey': 'mk-1' } });
});

test('a key that is empty, or a type that needs more than a key, adds nothing and says why without the key', async () => {
	const { api, created } = recordingApi();
	const store = createAgentConnectionsStore({ getApi: () => api });
	await assert.rejects(addKeyConnectionTo(store, ANTHROPIC, '   '), /Paste your Anthropic key/);
	await assert.rejects(addKeyConnectionTo(store, COMPATIBLE, 'sk-secret-value'), (error: Error) => /OpenAI-compatible server connection needs more than a key/.test(error.message) && !error.message.includes('sk-secret-value'));
	assert.equal(created.length, 0);
});
