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
 * The Status pane's empty texts: a run that says it was traced is never told
 * that its missing rows need tracing (R03-C11-02-b1).
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { StatusPane } from './StatusPane';

type PaneProps = React.ComponentProps<typeof StatusPane>;

/** The pane of a run that recorded no component timing and no completion. */
function pane(chapter: Record<string, unknown>): string {
	const run = { runId: 'run-1', beginSeq: 0, startTime: 1, endTime: 2, ...chapter } as unknown as PaneProps['chapter'];
	return renderToStaticMarkup(<StatusPane status={{ state: 5 } as unknown as PaneProps['status']} chapter={run} position={2} />);
}

for (const traceLevel of ['metadata', 'summary', 'full', 'Full']) {
	test(`a run traced at ${traceLevel} is not told to turn tracing on`, () => {
		const html = pane({ traceLevel });
		assert.match(html, /No component timing recorded\./);
		assert.match(html, /No completions recorded yet\./);
		assert.doesNotMatch(html, /pipeline tracing/i);
	});
}

test('a run that was not traced is told how to turn tracing on, however its level is written', () => {
	for (const traceLevel of ['none', 'NONE', 'None', 'off', '', null]) {
		assert.match(pane({ traceLevel }), /Pipeline tracing is not enabled for this run\. Set the Trace level/);
	}
});

test('an old record that names no level keeps the hint', () => {
	const html = pane({});
	assert.match(html, /Component stats require pipeline tracing\./);
	assert.match(html, /\(requires pipeline tracing\)/);
});
