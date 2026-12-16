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
// CYPHER EDITOR — a failure mark reaches Monaco: a marker and the caret
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { showFailureMark } from '../src/components/CypherEditor';

describe('showFailureMark', () => {
	it('sets an error marker on the word and moves the caret there, focusing the editor only when asked; null clears it', () => {
		const query = 'MATCH (n) RETRUN n';
		const calls: unknown[][] = [];
		const model = { getValueLength: () => query.length, getPositionAt: (o: number) => ({ lineNumber: 1, column: o + 1 }) };
		const editor = { getModel: () => model, setPosition: (p: unknown) => calls.push(['caret', p]), revealPositionInCenterIfOutsideViewport: () => {}, focus: () => calls.push(['focus']) };
		const monaco = { MarkerSeverity: { Error: 8 }, editor: { setModelMarkers: (_m: unknown, _o: string, markers: unknown[]) => calls.push(['markers', markers]) } };
		const show = showFailureMark as (e: unknown, m: unknown, mark: unknown, focus?: boolean) => void;
		const mark = { start: 10, end: 16, caret: 16, message: 'bad' };
		const marked = [
			['markers', [{ severity: 8, message: 'bad', startLineNumber: 1, startColumn: 11, endLineNumber: 1, endColumn: 17 }]],
			['caret', { lineNumber: 1, column: 17 }],
		];
		show(editor, monaco, mark);
		assert.deepEqual(calls, [...marked, ['focus']]);
		// A query tab shown again remounts its editor: the mark comes back, focus stays on the tab strip.
		calls.length = 0;
		show(editor, monaco, mark, false);
		assert.deepEqual(calls, marked);
		calls.length = 0;
		show(editor, monaco, null);
		assert.deepEqual(calls, [['markers', []]]);
	});
});
