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
// ASK — get_sql's answer is shown for review, never run, and Run still confirms
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { RocketRideClient } from 'shell';
import type { SqlEndpoint } from '../src/connect';
import { createSqlSession } from '../src/connect/session';
import { WORDING } from '../src/components/AskBar';
import { ASK_DIRECT_TEXT, askOutcome, askRefusal, askSeed, runAsk } from '../src/sql/ask';
import { confirmMessage } from '../src/sql/safety';
import { splitStatements } from '../src/sql/split';

const ENDPOINT: SqlEndpoint = { key: 'acme.p1:db_1', address: 'acme.p1', pipelineName: 'P', nodeId: 'db_1', nodeName: 'Orders DB' };

describe('askOutcome', () => {
	it('opens SQL from a node that answers without `valid`', () => {
		assert.deepEqual(askOutcome({ sql: 'SELECT 1', dialect: 'datafusion' }), { kind: 'sql', sql: 'SELECT 1' });
	});

	it('never opens SQL the node marked invalid; shows its text instead', () => {
		assert.deepEqual(
			askOutcome({ error: 'Generated query contains unsafe SQL', sql: 'DELETE FROM t', valid: false }),
			{ kind: 'refused', text: 'Generated query contains unsafe SQL' },
		);
		assert.deepEqual(askOutcome({ answer: 'There is no such table.', valid: false }), { kind: 'answer', text: 'There is no such table.' });
		assert.deepEqual(askOutcome({ valid: false }), { kind: 'refused', text: 'The node returned no SQL and no answer.' });
		assert.deepEqual(askOutcome({ sql: 'SELECT 1', valid: false }), { kind: 'refused', text: 'The node marked its SQL invalid and gave no reason.' });
	});
});

describe('runAsk', () => {
	it('turns a failed call (no LLM, no get_sql tool) into a sentence', async () => {
		const outcome = await runAsk({ getSql: async () => { throw new Error('No LLM is connected to this node'); } }, 'q');
		assert.deepEqual(outcome, { kind: 'failed', text: 'No LLM is connected to this node' });
	});

	it('calls get_sql with the question and nothing else', async () => {
		const calls: { tool: string; input: Record<string, unknown> }[] = [];
		const client = {
			tool: async ({ tool, input }: { tool: string; input: Record<string, unknown> }) => {
				calls.push({ tool, input });
				return { sql: 'SELECT 1', valid: true };
			},
		} as unknown as RocketRideClient;
		const outcome = await runAsk(createSqlSession(client, ENDPOINT), 'how many orders?');
		assert.deepEqual(outcome, { kind: 'sql', sql: 'SELECT 1' });
		assert.deepEqual(calls, [{ tool: 'get_sql', input: { question: 'how many orders?' } }]);
	});
});

describe('askSeed', () => {
	it('is a generated preview, with the question as a one-line comment', () => {
		const seed = askSeed('orders\nlast week', 'SELECT 1');
		assert.equal(seed.origin, 'generated');
		assert.equal(seed.sql, '-- Asked: orders last week\nSELECT 1');
	});

	it('leaves the safety level to judge the SQL when Run sends it', () => {
		const sentByRun = (sql: string): string => {
			const statements = splitStatements(askSeed('remove; old rows', sql).sql ?? '', 'postgres');
			assert.equal(statements.length, 1);
			return statements[0].sql;
		};
		assert.notEqual(confirmMessage('default', sentByRun('DELETE FROM orders'), 'postgres'), null);
	});
});

describe('askRefusal', () => {
	it('says why a direct connection cannot ask, and lets a pipeline ask', () => {
		assert.equal(askRefusal({ ...ENDPOINT, key: 'sqlconn-c1:db_mysql_1' }, true), ASK_DIRECT_TEXT);
		assert.equal(askRefusal(ENDPOINT, true), null);
		assert.notEqual(askRefusal(ENDPOINT, false), null);
	});
});

describe('the Ask bar wording', () => {
	it('labels a failed call with a short prefix, before the node\'s own message', () => {
		assert.equal(WORDING.replyLabel.failed, 'Ask failed:');
	});
});
