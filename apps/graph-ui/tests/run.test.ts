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
// RUN SURFACE — read_query on the shared runner, the result grid and a row
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRunTickets, runStatementBatch } from 'shared/explorer';
import type { IBatchEnd } from 'shared/explorer';
import type { ReadQueryResult } from '../src/connect';
import { resolveResult } from '../src/graph/results';
import { gridColumns, gridRows, inspectRow } from '../src/graph/rowInspect';
import { graphRunHooks } from '../src/graph/runConfig';
import type { IGraphFailureNotice, IGraphRun } from '../src/graph/runConfig';
import { node } from './support/generate';
// By path, not from 'shell': these tests run with that module stubbed, and this needs the real CSV writer.
import { rowsToCsv } from '../../../packages/shell/src/components/data-grid/defaults';

/** A reply in the shape read_query sends. */
function reply(fields: Partial<Omit<ReadQueryResult, 'nodes'>> & { nodes?: object[] }): ReadQueryResult {
	return { valid: true, query: '', rows: [], nodes: [], relationships: [], ...fields } as ReadQueryResult;
}

/** Runs one query through the shared runner with the graph hooks, and reports what the view saw. */
async function runOnce(answer: () => Promise<ReadQueryResult>) {
	const seen: { failed: IGraphFailureNotice[]; finished: Array<IBatchEnd<IGraphRun>> } = { failed: [], finished: [] };
	await runStatementBatch([{ text: 'match (n) return n' }], graphRunHooks({ readQuery: answer }), {
		started: () => undefined,
		runs: () => undefined,
		active: () => undefined,
		failed: (state) => seen.failed.push(state.notice),
		finished: (end) => seen.finished.push(end),
	}, createRunTickets().next());
	return seen;
}

describe('running read_query', () => {
	it('settles a valid reply as rows, with its reply and row count', async () => {
		const { failed, finished } = await runOnce(async () => reply({ rows: [{ x: 1 }, { x: 2 }] }));
		assert.deepEqual(failed, []);
		assert.equal(finished[0].shown?.rowCount, 2);
		assert.equal(finished[0].shown?.reply?.rows.length, 2);
	});

	it('fails a refusal sent as a value with the node sentence, so no grid is shown', async () => {
		const { failed, finished } = await runOnce(async () => reply({ valid: false, error: 'Write clauses are refused (line 1, column 1)' }));
		assert.deepEqual(failed, [{ kind: 'invalid', headline: 'Write clauses are refused (line 1, column 1)', verbatim: 'Write clauses are refused (line 1, column 1)' }]);
		assert.equal(finished[0].shown, null);
	});

	it('shows the kind sentence for a failed call, with the message kept verbatim', async () => {
		const { failed } = await runOnce(() => Promise.reject(Object.assign(new Error('task is stopping'), { code: 'TASK_STOPPED' })));
		assert.deepEqual(failed, [{ kind: 'unavailable', headline: 'The pipeline is not running, so the node cannot answer.', verbatim: 'task is stopping' }]);
		const lists = await runOnce(async () => ({ valid: true, query: '', rows: 'none' }) as unknown as ReadQueryResult);
		assert.equal(lists.failed[0]?.kind, 'malformed');
		assert.equal(lists.finished[0].shown, null);
		const timedOut = await runOnce(() => Promise.reject(new Error('Request timed out after 30000ms')));
		assert.deepEqual(timedOut.failed, [{ kind: 'timeout', headline: 'The server did not answer: the connection failed or the wait ran out.', verbatim: 'Request timed out after 30000ms' }]);
	});
});

describe('the result grid and the row inspector', () => {
	const resolved = resolveResult(reply({
		rows: [{ n: { kind: 'node', id: '1' }, 'n.name': 'Ada', age: 36 }, { n: { kind: 'node', id: '2' }, 'n.name': null, age: null }],
		nodes: [node('1', ['Person'], { name: 'Ada' }), node('2', ['Person'])],
	}));

	it('exports the grid rows as CSV through the shell formula guard', () => {
		const formula = resolveResult(reply({ rows: [{ 'n.name': '=HYPERLINK("x")', age: -1 }], nodes: [] }));
		const csv = rowsToCsv(gridRows(formula), gridColumns(formula).map((column) => ({ field: column.key, title: column.title })));
		assert.equal(csv, 'n.name,age\r\n"\'=HYPERLINK(""x"")",-1');
	});

	it('keys columns by position, so a dotted column name keeps its values', () => {
		assert.deepEqual(gridColumns(resolved), [
			{ key: 'c0', title: 'n', numeric: false },
			{ key: 'c1', title: 'n.name', numeric: false },
			{ key: 'c2', title: 'age', numeric: true },
		]);
		assert.deepEqual(gridRows(resolved)[0], { __row: 0, c0: '(Person 1)', c1: 'Ada', c2: 36 });
		assert.deepEqual(gridRows(resolved)[1], { __row: 1, c0: '(Person 2)', c1: null, c2: null });
	});

	it('opens a row with every cell in column order and a row JSON that parses', () => {
		const view = inspectRow(resolved, 0);
		assert.equal(view?.title, 'Row 1 of 2');
		assert.deepEqual(view?.fields.map((field) => field.label), ['n', 'n.name', 'age']);
		assert.deepEqual(JSON.parse(view!.json), { n: { id: '1', labels: ['Person'], properties: { name: 'Ada' } }, 'n.name': 'Ada', age: 36 });
		assert.equal(inspectRow(resolved, 2), null);
	});
});
