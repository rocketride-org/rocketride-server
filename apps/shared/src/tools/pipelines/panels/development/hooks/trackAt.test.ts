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
 * The chapter the development panes make for a run whose own chapter is not
 * there yet: it says a trace level only when the run's begin does.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { trackAt, type TaskEventMessage } from './useTaskEvents';

/** One event of a run, as the panes hold it. */
function event(name: string, body: Record<string, unknown>): TaskEventMessage {
	return { event: name, body: { eventTime: 10, logSeq: 3, ...body } };
}

/** The chapter made when the cursor stands behind all of these. */
function chapter(...fold: TaskEventMessage[]) {
	return trackAt([], fold, 100)!.chapter;
}

const STATUS = event('apaevt_status_update', { eventTime: 4, logSeq: 1 });
const BEGINS = [
	['apaevt_log_lifecycle', 'run-begin'],
	['apaevt_task', 'begin'],
] as const;

for (const [name, action] of BEGINS) {
	test(`the begin (${name}) says when the run began and the level it was started with`, () => {
		const held = [STATUS, event(name, { action, traceLevel: 'full' }), event('apaevt_flow', { eventTime: 20, logSeq: 4, traceLevel: 'none' })];
		assert.deepEqual(chapter(...held), { beginTime: 10, beginSeq: 3, endTime: null, outcome: null, traceLevel: 'full' });
	});

	test(`a begin (${name}) that names no level leaves it out`, () => {
		for (const body of [{}, { traceLevel: null }]) {
			assert.ok(!('traceLevel' in chapter(event(name, { action, ...body }))));
		}
	});
}

test('of two runs the one at the cursor counts', () => {
	const held = [1, 2].map((run) => event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: run * 10, logSeq: run, traceLevel: `level ${run}` }));
	for (const [position, level] of [
		[10, 'level 1'],
		[19, 'level 1'],
		[20, 'level 2'],
		[25, 'level 2'],
	] as const) {
		assert.equal(trackAt([], held, position)!.chapter.traceLevel, level);
	}
	assert.equal(trackAt([], held, 9), null);
});

test('a begin from before the end of the last chapter is not the begin of the next run', () => {
	const ended = { beginTime: 10, beginSeq: 1, endTime: 20, outcome: 'ok', traceLevel: 'full' };
	const held = [event('apaevt_log_lifecycle', { action: 'run-begin', logSeq: 1, traceLevel: 'full' }), event('apaevt_flow', { eventTime: 30, logSeq: 9, traceLevel: 'full' })];
	assert.deepEqual(trackAt([ended], held, 40), { chapter: { beginTime: 30, beginSeq: 9, endTime: null, outcome: null }, active: true });
	assert.deepEqual(trackAt([ended], held, 25), { chapter: ended, active: false });
	assert.deepEqual(trackAt([ended], held, 15), { chapter: ended, active: true });
});

test("the level of one request is not taken for the run's", () => {
	for (const traceLevel of ['none', 'full']) {
		assert.ok(!('traceLevel' in chapter(event('apaevt_sse', { traceId: '1.0.3', type: 'thinking', traceLevel }))));
		assert.ok(!('traceLevel' in chapter(event('apaevt_flow', { traceId: '1.0.3', op: 'enter', traceLevel }))));
	}
});
