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
// HISTORY — the `graph.history` pref: survives a reload, never keeps results
// =============================================================================

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import { createRunTickets, runStatementBatch } from 'shared/explorer';
import type { ReadQueryResult } from '../src/connect';
import type { IGraphRun } from '../src/graph/runConfig';
import { createGraphHistory, entrySummary, historyCutText, recordedRunHooks, toHistoryEntry } from '../src/userData/history';
import type { GraphHistoryEntry } from '../src/userData/history';
import { prefsFile } from './prefsFile';

const KEY = 'acme.movies:neo4j_1';
const detach: (() => void)[] = [];

/** One realm's history over the file, attached. */
function realm(file: ReturnType<typeof prefsFile>) {
	const history = createGraphHistory();
	detach.push(history.store.attachPrefs(file.realm()));
	return history;
}

const entry = (id: string, cypher = 'MATCH (n) RETURN n'): GraphHistoryEntry => ({ id, cypher, at: 1, ms: 5, outcome: 'rows', rows: 1, kind: 'read' });
const stored = (file: ReturnType<typeof prefsFile>): GraphHistoryEntry[] => (file.realm().getPref('graph.history') as Record<string, GraphHistoryEntry[]> | undefined)?.[KEY] ?? [];
/** Runs the store's 300 ms write batch. */
const settle = (): void => mock.timers.tick(300);

describe('query history', () => {
	beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
	afterEach(() => {
		detach.splice(0).forEach((off) => off());
		mock.timers.reset();
	});

	it('keeps a run after a reload, newest first, with its Cypher under `cypher`', () => {
		const file = prefsFile();
		realm(file).emitRun(KEY, entry('first'));
		settle();
		detach.splice(0).forEach((off) => off());

		realm(file).emitRun(KEY, entry('second', 'MATCH (m:Movie) RETURN m'));
		settle();
		assert.deepEqual(
			stored(file).map((e) => [e.id, e.cypher]),
			[
				['second', 'MATCH (m:Movie) RETURN m'],
				['first', 'MATCH (n) RETURN n'],
			]
		);
	});

	it('records each run the hooks send, under `graph.history`; a switch-off under `graph.historyRecording`', async () => {
		const file = prefsFile();
		const history = realm(file);
		const session = { readQuery: async (): Promise<ReadQueryResult> => ({ valid: true, query: 'RETURN 1', rows: [{ n: 1 }], nodes: [], relationships: [] }) };
		const sink = { started: () => undefined, runs: () => undefined, active: () => undefined, failed: () => undefined, finished: () => undefined };
		await runStatementBatch([{ text: 'RETURN 1' }], recordedRunHooks(session, KEY, history.emitRun), sink, createRunTickets().next());
		history.store.setRecording('other', false);
		settle();
		assert.deepEqual(
			stored(file).map((e) => [e.cypher, e.outcome, e.rows]),
			[['RETURN 1', 'rows', 1]]
		);
		assert.deepEqual(file.realm().getPref('graph.historyRecording'), { other: false });
	});

	it('cuts Cypher past 8,192 characters, marks it, and says so', () => {
		const file = prefsFile();
		realm(file).emitRun(KEY, entry('long', 'x'.repeat(9000)));
		settle();
		const [kept] = stored(file);
		assert.equal(kept.cypher.length, 8192);
		assert.equal(kept.truncated, true);
		assert.match(historyCutText(kept) ?? '', /cut at 8,192 characters/);
		assert.equal(historyCutText(entry('short')), null);
	});
});

describe('toHistoryEntry', () => {
	const run = (fields: Partial<IGraphRun>): IGraphRun => ({ index: 0, kind: 'read', verb: 'MATCH', cypher: 'MATCH (n) RETURN n', outcome: 'rows', ms: 40, ...fields });

	it('keeps the Cypher, row count and limit, never the reply', () => {
		const reply = { valid: true, query: '', rows: [{ n: 1 }], nodes: [], relationships: [], row_limit: 1000 };
		const kept = toHistoryEntry(run({ rowCount: 1, reply }), 1_000);
		assert.deepEqual({ ...kept, id: '' }, { id: '', cypher: 'MATCH (n) RETURN n', at: 960, ms: 40, outcome: 'rows', rows: 1, limit: 1000, kind: 'read' });
		assert.equal(entrySummary(kept), '1 row (limit 1,000)');
	});

	it('records a refusal with the node sentence, and an abandoned run as such', () => {
		const failed = toHistoryEntry(run({ outcome: 'error', error: 'Write clauses are refused\nat line 1' }));
		assert.equal(failed.outcome, 'error');
		assert.equal(entrySummary(failed), 'failed: Write clauses are refused');
		assert.equal(entrySummary(toHistoryEntry(run({ outcome: 'abandoned' }))), 'answer dropped; the node may have finished it');
	});
});
