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
// SESSION — read_query on the frame's own client, and the Cypher probe
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient } from 'shared/explorer';
import { createGraphSession, endpointForOpenTool, probeGraphEndpoint } from '../src/connect';
import { createGraphEnv } from '../src/graphEnv';

/** One recorded `client.tool()` call. */
interface IToolCall {
	address: string;
	nodeId: string;
	tool: string;
	input: Record<string, unknown>;
}

/**
 * A fake client whose `tool()` answers by tool name; an Error answer is thrown.
 *
 * @param answers - The answer per tool.
 * @returns The client and its recorded calls.
 */
function fakeClient(answers: Record<string, unknown>) {
	const calls: IToolCall[] = [];
	const client = {
		tool: async (call: IToolCall) => {
			calls.push(call);
			const answer = answers[call.tool];
			if (answer instanceof Error) throw answer;
			return answer;
		},
	} as unknown as ExplorerClient;
	return { client, calls };
}

const ENDPOINT = endpointForOpenTool('acme.movies.chat_1', 'neo4j_1');
// What the engine answers when the targeted node has no such tool.
const NO_TOOL = new Error('No handler found for tool "dialect" on node "neo4j_1"');

describe('read_query', () => {
	it('runs on the env\'s own client, on the endpoint\'s address and node', async () => {
		const reply = { valid: true, query: 'MATCH (n) RETURN n', rows: [{ n: { kind: 'node', id: '1' } }], nodes: [{ id: '1', labels: ['Movie'], properties: {} }], relationships: [], row_limit: 50, truncated: true, truncated_by: 'rows' };
		const frame = fakeClient({ read_query: reply });
		const other = fakeClient({});
		// Another realm caches a session for the same endpoint first.
		createGraphEnv(other.client).getSession(ENDPOINT);
		const session = createGraphEnv(frame.client).getSession(ENDPOINT);
		const result = await session.readQuery('MATCH (n) RETURN n', { limit: 50 });
		assert.deepEqual(frame.calls, [{ address: 'acme.movies.chat_1', nodeId: 'neo4j_1', tool: 'read_query', input: { query: 'MATCH (n) RETURN n', limit: 50 } }]);
		assert.deepEqual(other.calls, []);
		assert.equal(result.truncated, true);
		assert.equal(result.truncated_by, 'rows');
	});

	it('hands a refusal back as a value, not a thrown call', async () => {
		const refusal = { valid: false, error: 'read_query runs reads only; the query contains write or admin clauses: CREATE', query: 'CREATE (n)', rows: [], nodes: [], relationships: [] };
		const { client } = fakeClient({ read_query: refusal });
		const result = await createGraphSession(client, ENDPOINT).readQuery('CREATE (n)');
		assert.equal(result.valid, false);
		assert.equal(result.error, refusal.error);
	});

	it('an env with no client refuses to make a session', () => {
		assert.equal(createGraphEnv(null).ready, false);
		assert.throws(() => createGraphEnv(null).getSession(ENDPOINT), /Not connected/);
	});
});

describe('the Cypher probe', () => {
	for (const dialect of ['neo4j', 'falkordb', 'age']) {
		it(`says ${dialect} speaks Cypher`, async () => {
			const { client } = fakeClient({ dialect: { dialect } });
			assert.deepEqual(await probeGraphEndpoint(createGraphSession(client, ENDPOINT)), { kind: 'cypher', dialect });
		});
	}

	it('says a node with another dialect does not speak Cypher', async () => {
		const { client } = fakeClient({ dialect: { dialect: 'aql' } });
		assert.deepEqual(await probeGraphEndpoint(createGraphSession(client, ENDPOINT)), { kind: 'not-cypher', dialect: 'aql' });
	});

	it('says a node without a dialect tool that answers get_schema does not speak Cypher (Arango, HydraDB)', async () => {
		const { client, calls } = fakeClient({ dialect: NO_TOOL, get_schema: { collections: [] } });
		assert.deepEqual(await probeGraphEndpoint(createGraphSession(client, ENDPOINT)), { kind: 'not-cypher', dialect: null });
		assert.deepEqual(calls.map((c) => c.tool), ['dialect', 'get_schema']);
	});

	it('reports a Cypher node whose dialect call fails for another reason as an error, not as no-Cypher', async () => {
		const { client, calls } = fakeClient({ dialect: new Error('request timed out'), get_schema: { labels: ['Movie'] } });
		assert.deepEqual(await probeGraphEndpoint(createGraphSession(client, ENDPOINT)), { kind: 'error', message: 'request timed out' });
		assert.deepEqual(calls.map((c) => c.tool), ['dialect']);
	});

	it('reports a node without a dialect tool whose get_schema fails with get_schema\'s error', async () => {
		const { client, calls } = fakeClient({ dialect: NO_TOOL, get_schema: new Error('ArangoDB connection refused') });
		assert.deepEqual(await probeGraphEndpoint(createGraphSession(client, ENDPOINT)), { kind: 'error', message: 'ArangoDB connection refused' });
		assert.deepEqual(calls.map((c) => c.tool), ['dialect', 'get_schema']);
	});
});
