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
 * The chapters a source section holds, mounted: a run it sees start live shows
 * its level without waiting for the slow refresh, with one fetch per run.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

import type { TaskChapter, TaskEventMessage, TaskTimeline } from './useTaskEvents';

const load = createRequire(__filename);

/** The task's begin as the server announces it live: it names its chapter by beginSeq and no level. */
function taskBegin(beginSeq: number | undefined, eventTime: number): TaskEventMessage {
	return { event: 'apaevt_task', body: { action: 'begin', eventTime, logSeq: (beginSeq ?? 90) + 1, ...(beginSeq === undefined ? {} : { beginSeq }) } };
}

/** The server's chapters. */
function timelineOf(...chapters: TaskChapter[]): TaskTimeline {
	return { chapters, segments: [], horizonSeq: 0, completed: false };
}

const LAST: TaskChapter = { beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' };
const RUN: TaskChapter = { beginTime: 20, beginSeq: 11, endTime: null, outcome: null, traceLevel: 'full' };

/** Installs the smallest document react-dom/client works against for a tree that draws nothing. */
function installDom(): { container: unknown; uninstall: () => void } {
	const listeners = { addEventListener() {}, removeEventListener() {} };
	const document = { nodeType: 9, activeElement: null, ...listeners };
	const globals = globalThis as unknown as Record<string, unknown>;
	globals.window = { document, event: undefined, HTMLIFrameElement: class {} };
	globals.document = document;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		container: { nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', ownerDocument: document, textContent: '', ...listeners },
		uninstall: () => {
			delete globals.window;
			delete globals.document;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
		},
	};
}

test('a run seen to start live shows its level at once, with one fetch of the chapters per run and one at a time', async () => {
	const dom = installDom();
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const { useChapters } = load('./useChapters') as typeof import('./useChapters');
	const { trackAt } = load('./useTaskEvents') as typeof import('./useTaskEvents');
	const root = createRoot(dom.container as HTMLElement);
	// step: each fetch waits until the test answers it with what the server holds then
	const asked: Array<(timeline: TaskTimeline) => void> = [];
	const fetchTimeline = () => new Promise<TaskTimeline>((resolve) => asked.push(resolve));
	const answer = async (timeline: TaskTimeline) => React.act(async () => asked[asked.length - 1](timeline));
	let hook: ReturnType<typeof useChapters> | null = null;
	let stream = 'chat_1.dev.proj-1';
	/** Draws nothing; keeps what the hook returned. */
	function Probe(): null {
		hook = useChapters(fetchTimeline, stream);
		return null;
	}
	const now = () => hook as unknown as ReturnType<typeof useChapters>;
	const announce = async (message: TaskEventMessage) => React.act(async () => now().announce(message));
	try {
		// step: mounted, the chapters are fetched once; the server holds the last run
		await React.act(async () => root.render(React.createElement(Probe)));
		assert.equal(asked.length, 1);
		await answer(timelineOf(LAST));

		// step: the next run's begin, live. The bar shows the run at once, without a level; one fetch brings the
		// server's chapter with it, long before the 30-second refresh
		await announce(taskBegin(11, 20));
		assert.deepEqual(now().timeline?.chapters, [LAST, { beginTime: 20, beginSeq: 11, endTime: null, outcome: null }]);
		assert.equal(asked.length, 2, 'the begin fetched the chapters');
		await answer(timelineOf(LAST, RUN));
		assert.equal(trackAt(now().timeline!.chapters, [], 25)!.chapter.traceLevel, 'full');

		// step: the same begin again (a replayed feed), and a begin of a run whose chapter is held, fetch nothing
		await announce(taskBegin(11, 20));
		await announce(taskBegin(3, 10));
		// A begin that names no chapter (a control that keeps no run log) has none on the server to fetch
		await announce(taskBegin(undefined, 21));
		assert.equal(asked.length, 2);

		// step: begins while a fetch is in flight wait for it and then fetch once more, together
		await announce(taskBegin(30, 40));
		assert.equal(asked.length, 3);
		await announce(taskBegin(40, 50));
		await announce(taskBegin(45, 55));
		assert.equal(asked.length, 3, 'one fetch at a time');
		await answer(timelineOf(LAST, RUN));
		assert.equal(asked.length, 4, 'one more after it, for both begins');
		await answer(timelineOf(LAST, RUN, { ...RUN, beginTime: 40, beginSeq: 30 }));
		assert.equal(asked.length, 4);

		// step: an answer that comes after the stream changed is the old stream's: it is dropped, and the new one is fetched
		await announce(taskBegin(60, 70));
		assert.equal(asked.length, 5);
		stream = 'chat_2.dev.proj-1';
		await React.act(async () => root.render(React.createElement(Probe)));
		await answer(timelineOf({ ...RUN, beginTime: 70, beginSeq: 60, traceLevel: 'loud' }));
		assert.equal(asked.length, 6, 'the new stream is fetched after the old answer');
		assert.ok(!now().timeline!.chapters.some((c) => c.traceLevel === 'loud'), "the old stream's answer was dropped");
		await answer(timelineOf(LAST));

		// step: the same begin twice in one pass of the feed, before the section draws again, fetches once
		await React.act(async () => {
			now().announce(taskBegin(80, 90));
			now().announce(taskBegin(80, 90));
		});
		assert.equal(asked.length, 7);
		await answer(timelineOf(LAST));
		assert.equal(asked.length, 7, 'one fetch for the run');
	} finally {
		await React.act(async () => root.unmount());
		dom.uninstall();
	}
});
