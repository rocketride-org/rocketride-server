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
// ASK — get_query's Cypher is handed back to review; only Run sends read_query
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRunTickets, runStatementBatch } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { createGraphSession, endpointForOpenTool } from '../src/connect';
import { askDraftText, askForDraft, askOutcome, runAsk } from '../src/graph/ask';
import { graphRunHooks } from '../src/graph/runConfig';

/** A fake client answering by tool name and recording `{ tool, input }`; an Error answer is thrown. */
function fakeClient(answers: Record<string, unknown>) {
	const calls: { tool: string; input: Record<string, unknown> }[] = [];
	const client = {
		tool: async ({ tool, input }: { tool: string; input: Record<string, unknown> }) => {
			calls.push({ tool, input });
			const answer = answers[tool];
			if (answer instanceof Error) throw answer;
			return answer;
		},
	} as unknown as ExplorerClient;
	return { client, calls };
}

const ENDPOINT = endpointForOpenTool('acme.movies.chat_1', 'neo4j_1');
const CYPHER = 'MATCH (m:Movie) RETURN m LIMIT 10';

describe('ask', () => {
	it("offers Cypher only when the node marked it valid; otherwise the node's text", () => {
		assert.deepEqual(askOutcome({ query: ` ${CYPHER}\n`, valid: true }), { kind: 'cypher', cypher: CYPHER });
		assert.equal(askOutcome({ query: CYPHER }).kind, 'refused');
		assert.deepEqual(askOutcome({ error: 'Write clauses are refused', query: 'CREATE (n)', valid: false }), { kind: 'refused', text: 'Write clauses are refused' });
		assert.deepEqual(askOutcome({ answer: 'This graph has no prices.', valid: false }), { kind: 'answer', text: 'This graph has no prices.' });
	});

	it('shows the Cypher in the editor after get_query only; Run sends it through read_query', async () => {
		const { client, calls } = fakeClient({
			get_query: { query: CYPHER, valid: true },
			read_query: { valid: true, query: CYPHER, rows: [], nodes: [], relationships: [] },
		});
		const session = createGraphSession(client, ENDPOINT);
		const drafts: string[][] = [];
		assert.equal(
			await askForDraft(
				session,
				'ten movies',
				() => true,
				(cypher, asked) => drafts.push([cypher, asked])
			),
			null
		);
		assert.deepEqual(drafts, [[CYPHER, 'ten movies']]);
		assert.deepEqual(calls, [{ tool: 'get_query', input: { question: 'ten movies' } }]);

		const sink = { started: () => undefined, runs: () => undefined, active: () => undefined, failed: () => undefined, finished: () => undefined };
		await runStatementBatch([{ text: drafts[0][0] }], graphRunHooks(session), sink, createRunTickets().next());
		assert.deepEqual(calls.slice(1), [{ tool: 'read_query', input: { query: CYPHER } }]);
	});

	it('drops a stale answer and shows a refusal without drafting', async () => {
		const drafts: string[][] = [];
		const onDraft = (cypher: string, asked: string) => drafts.push([cypher, asked]);
		const valid = fakeClient({ get_query: { query: CYPHER, valid: true } });
		assert.equal(await askForDraft(createGraphSession(valid.client, ENDPOINT), 'q', () => false, onDraft), null);
		const refused = fakeClient({ get_query: { error: 'Write clauses are refused', valid: false } });
		assert.deepEqual(await askForDraft(createGraphSession(refused.client, ENDPOINT), 'q', () => true, onDraft), { kind: 'refused', text: 'Write clauses are refused' });
		assert.deepEqual(drafts, []);
	});

	it('turns a failed call (no LLM connected) into its message', async () => {
		const { client } = fakeClient({ get_query: new Error('No control listeners registered for llm') });
		assert.deepEqual(await runAsk(createGraphSession(client, ENDPOINT), 'q'), { kind: 'failed', text: 'No control listeners registered for llm' });
	});

	it('quotes the question on one line, cut to 100 characters', () => {
		assert.match(askDraftText('ten\n  movies ' + 'x'.repeat(300)), /^“ten movies x{88}…”/);
	});
});
