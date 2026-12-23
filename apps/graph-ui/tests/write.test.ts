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
// WRITE CONSOLE — execute is confirmed first, and a refusal closes the gate
// =============================================================================
//
// The execute gate is module-level and keyed by endpoint key, so every test
// uses its own node id.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRunTickets, executeGate, gatedControl, runStatementBatch } from 'shared/explorer';
import type { ExplorerClient, IBatchEnd, IFailureState, IRunTarget } from 'shared/explorer';
import { createGraphSession, endpointForOpenTool } from '../src/connect';
import { requestWrite, writeRunHooks, writeSummary } from '../src/graph/writeConfig';
import type { IWriteRun } from '../src/graph/writeConfig';
import type { IGraphFailureNotice } from '../src/graph/runConfig';

const REFUSAL = 'execute tool is disabled for this node (set allow_execute=true)';
const CYPHER = "CREATE (n:Person {name: 'Ada'})";

/** A node whose `execute` answers `answer` (thrown when an Error), and a write to it whose confirm answers `ok`. */
function node(nodeId: string, answer: unknown) {
	const endpoint = endpointForOpenTool('acme.people.chat_1', nodeId);
	const calls: Array<Record<string, unknown>> = [];
	const asked: string[] = [];
	const client = {
		tool: async ({ tool, input }: { tool: string; input: Record<string, unknown> }) => {
			if (tool !== 'execute') throw new Error(`unexpected ${tool}`);
			calls.push(input);
			if (answer instanceof Error) throw answer;
			return answer;
		},
	} as unknown as ExplorerClient;
	const hooks = writeRunHooks(createGraphSession(client, endpoint), endpoint.key);
	const seen: { failed: IGraphFailureNotice[]; finished: Array<IBatchEnd<IWriteRun>> } = { failed: [], finished: [] };
	const view = {
		started: () => undefined,
		runs: () => undefined,
		active: () => undefined,
		failed: (state: IFailureState<IGraphFailureNotice>) => seen.failed.push(state.notice),
		finished: (end: IBatchEnd<IWriteRun>) => seen.finished.push(end),
	};
	const send = async (targets: IRunTarget[]): Promise<void> => {
		await runStatementBatch(targets, hooks, view, createRunTickets().next());
	};
	const confirm = (ok: boolean) => async (cypher: string) => {
		asked.push(cypher);
		return ok;
	};
	const write = (ok: boolean): Promise<void> => requestWrite(endpoint.key, CYPHER, confirm(ok), send);
	return { key: endpoint.key, calls, asked, seen, write };
}

describe('write console', () => {
	it('asks first: a declined write sends nothing, an accepted one sends the Cypher shown', async () => {
		const { calls, asked, write } = node('w_ask', { rows: [], affected_rows: 1 });
		await write(false);
		assert.deepEqual(calls, []);
		await write(true);
		assert.deepEqual(asked, [CYPHER, CYPHER]);
		assert.deepEqual(calls, [{ query: CYPHER }]);
	});

	it("disables the button with the node's sentence after one refusal, and asks nothing more", async () => {
		const refused = node('w_refused', new Error(REFUSAL));
		await refused.write(true);
		assert.deepEqual(gatedControl(executeGate(refused.key), false), { disabled: true, disabledReason: REFUSAL });
		await refused.write(true);
		assert.equal(refused.asked.length, 1);
		assert.equal(refused.calls.length, 1);

		const other = node('w_failed', new Error("Invalid input 'X': expected a clause"));
		await other.write(true);
		assert.equal(executeGate(other.key).off, false);
	});

	it('keeps a saved-but-cut reply, and never shows an unreadable or unanswered one as nothing changed', async () => {
		const cut = node('w_cut', { rows: [{ n: 1 }], affected_rows: 2, truncated: true });
		await cut.write(true);
		const shown = cut.seen.finished[0].shown;
		assert.equal(shown?.outcome, 'affected');
		assert.equal(shown?.affected, 2);
		assert.equal(shown?.reply?.truncated, true);

		const odd = node('w_odd', { rows: [] });
		await odd.write(true);
		assert.equal(odd.seen.failed[0]?.kind, 'malformed');
		assert.equal(odd.seen.finished[0].shown, null);

		// No answer is not "nothing happened": sending it again could write twice.
		const lost = node('w_lost', new Error('Request timed out after 30000ms'));
		await lost.write(true);
		assert.match(lost.seen.failed[0]?.headline ?? '', /may still have run/);
	});

	it('states no changed count on AGE, whose node sends its row count as affected_rows', async () => {
		const age = node('w_age', { rows: [], affected_rows: 0 });
		await age.write(true);
		const shown = age.seen.finished[0].shown!;
		assert.equal(writeSummary(shown, 'age'), '0 rows returned · this node does not count changed items');
		assert.equal(writeSummary(shown, 'neo4j'), '0 affected · 0 rows returned');
		assert.equal(writeSummary({ affected: 1, rowCount: 1 }, 'neo4j'), '1 affected · 1 row returned');
	});
});
