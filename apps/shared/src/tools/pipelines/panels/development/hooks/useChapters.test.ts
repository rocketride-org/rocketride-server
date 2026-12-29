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
 * its level without waiting for the slow refresh, with one fetch per run; the
 * slow refresh goes on whatever a fetch does; and the merge and the fix-up by
 * the task's announcements.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test, type TestContext } from 'node:test';
import React from 'react';

import type { TaskChapter, TaskEventMessage, TaskTimeline } from './useTaskEvents';

const load = createRequire(__filename);

/** The task's begin as the server announces it live: it names its chapter by beginSeq and no level. */
function taskBegin(beginSeq: number | undefined, eventTime: number): TaskEventMessage {
	return { event: 'apaevt_task', body: { action: 'begin', eventTime, logSeq: (beginSeq ?? 90) + 1, ...(beginSeq === undefined ? {} : { beginSeq }) } };
}

/** The task's end as the server announces it live. */
function taskEnd(eventTime: number): TaskEventMessage {
	return { event: 'apaevt_task', body: { action: 'end', eventTime, logSeq: 500 } };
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

type Chapters = ReturnType<typeof import('./useChapters').useChapters>;

/**
 * Mounts the hook. Each fetch waits until the test answers it (by its number, from 0), or for ever.
 * The slow refresh runs on the test's clock: setInterval is mocked, so a timer left behind cannot hold the run.
 */
async function mount(t: TestContext) {
	t.mock.timers.enable({ apis: ['setInterval'] });
	const dom = installDom();
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const { useChapters } = load('./useChapters') as typeof import('./useChapters');
	const root = createRoot(dom.container as HTMLElement);
	const asked: Array<(timeline: TaskTimeline) => void> = [];
	const fetchTimeline = () => new Promise<TaskTimeline>((resolve) => asked.push(resolve));
	let hook: Chapters | null = null;
	const view = { stream: 'chat_1.dev.proj-1' };
	/** Draws nothing; keeps what the hook returned. */
	function Probe(): null {
		hook = useChapters(fetchTimeline, view.stream);
		return null;
	}
	const draw = () => React.act(async () => root.render(React.createElement(Probe)));
	await draw();
	return {
		asked,
		view,
		draw,
		now: () => hook as unknown as Chapters,
		answer: (i: number, timeline: TaskTimeline) => React.act(async () => asked[i](timeline)),
		announce: (...messages: TaskEventMessage[]) => React.act(async () => messages.forEach((m) => (hook as unknown as Chapters).announce(m))),
		tick: (ms: number) => React.act(async () => t.mock.timers.tick(ms)),
		unmount: async () => {
			await React.act(async () => root.unmount());
			dom.uninstall();
		},
	};
}

test('a run seen to start live shows its level at once, with one fetch of the chapters per run and one at a time', async (t) => {
	const { trackAt } = load('./useTaskEvents') as typeof import('./useTaskEvents');
	const p = await mount(t);
	try {
		// step: mounted, the chapters are fetched once; the server holds the last run
		assert.equal(p.asked.length, 1);
		await p.answer(0, timelineOf(LAST));

		// step: the next run's begin, live. The bar shows the run at once, without a level; one fetch brings the
		// server's chapter with it, long before the 30-second refresh
		await p.announce(taskBegin(11, 20));
		assert.deepEqual(p.now().timeline?.chapters, [LAST, { beginTime: 20, beginSeq: 11, endTime: null, outcome: null }]);
		assert.equal(p.asked.length, 2, 'the begin fetched the chapters');
		await p.answer(1, timelineOf(LAST, RUN));
		assert.equal(trackAt(p.now().timeline!.chapters, [], 25)!.chapter.traceLevel, 'full');

		// step: the same begin again (a replayed feed), and a begin of a run whose chapter is held, fetch nothing
		await p.announce(taskBegin(11, 20));
		await p.announce(taskBegin(3, 10));
		assert.equal(p.asked.length, 2);

		// step: begins while a begin's fetch is in flight wait for it and then fetch once more, together
		await p.announce(taskBegin(30, 40));
		assert.equal(p.asked.length, 3);
		await p.announce(taskBegin(40, 50), taskBegin(45, 55));
		assert.equal(p.asked.length, 3, "one begin's fetch at a time");
		await p.answer(2, timelineOf(LAST, RUN));
		assert.equal(p.asked.length, 4, 'one more after it, for both begins');
		await p.answer(3, timelineOf(LAST, RUN, { ...RUN, beginTime: 40, beginSeq: 30 }));
		assert.equal(p.asked.length, 4);

		// step: the same begin twice in one pass of the feed, before the section draws again, fetches once
		await p.announce(taskBegin(80, 90), taskBegin(80, 90));
		assert.equal(p.asked.length, 5);
		await p.answer(4, timelineOf(LAST));
		assert.equal(p.asked.length, 5, 'one fetch for the run');
	} finally {
		await p.unmount();
	}
});

test('a begin that names no chapter is placed at its own logSeq, and fetches nothing', async (t) => {
	const p = await mount(t);
	try {
		await p.answer(0, timelineOf(LAST));
		// A control that keeps no run log names no chapter: there is none on the server to fetch
		await p.announce(taskBegin(undefined, 21));
		assert.deepEqual(p.now().timeline?.chapters, [LAST, { beginTime: 21, beginSeq: 91, endTime: null, outcome: null }]);
		assert.equal(p.asked.length, 1);
	} finally {
		await p.unmount();
	}
});

test('a fetch that is never answered stops neither the slow refresh nor a later run', async (t) => {
	const { TIMELINE_REFRESH_MS } = load('./useChapters') as typeof import('./useChapters');
	const p = await mount(t);
	try {
		// step: the first fetch is never answered (a request has no time limit), and neither is the begin's
		await p.announce(taskBegin(11, 20));
		assert.equal(p.asked.length, 2);
		// step: the refresh goes on every 30 seconds, and its answer brings the run's level
		await p.tick(TIMELINE_REFRESH_MS - 1);
		assert.equal(p.asked.length, 2);
		await p.tick(1);
		assert.equal(p.asked.length, 3);
		await p.tick(TIMELINE_REFRESH_MS);
		assert.equal(p.asked.length, 4);
		await p.answer(3, timelineOf(LAST, RUN));
		assert.deepEqual(p.now().timeline?.chapters, [LAST, RUN]);
	} finally {
		await p.unmount();
	}
});

test('a section that goes asks for nothing more: no fetch after a begin left waiting, and no refresh', async (t) => {
	const { TIMELINE_REFRESH_MS } = load('./useChapters') as typeof import('./useChapters');
	const p = await mount(t);
	await p.answer(0, timelineOf(LAST));
	await p.announce(taskBegin(11, 20), taskBegin(30, 40));
	assert.equal(p.asked.length, 2, "the second begin waits for the first one's fetch");
	await p.unmount();
	await React.act(async () => p.asked[1](timelineOf(LAST, RUN)));
	assert.equal(p.asked.length, 2, 'the begin left waiting fetches nothing');
	t.mock.timers.tick(3 * TIMELINE_REFRESH_MS);
	assert.equal(p.asked.length, 2, 'the refresh stopped');
});

test("a new stream drops the old one's answer, fetches its own, and fetches again for a run the old one fetched for", async (t) => {
	const p = await mount(t);
	try {
		await p.answer(0, timelineOf(LAST));
		// step: on the old stream a begin fetches for run 11; its chapter on the server is under another seq (an older
		// server), so the announced one gives way to it
		await p.announce(taskBegin(11, 20));
		await p.answer(1, timelineOf(LAST, { ...RUN, beginSeq: 12, beginTime: 20.5 }));
		assert.ok(!p.now().timeline!.chapters.some((c) => c.beginSeq === 11));
		// step: a begin of the old stream waits on a fetch when the stream changes
		await p.announce(taskBegin(60, 70));
		assert.equal(p.asked.length, 3);
		p.view.stream = 'chat_2.dev.proj-1';
		await p.draw();
		assert.equal(p.asked.length, 4, 'the new stream is fetched at once');
		await p.answer(2, timelineOf({ ...RUN, beginTime: 70, beginSeq: 60, traceLevel: 'loud' }));
		assert.ok(!p.now().timeline!.chapters.some((c) => c.traceLevel === 'loud'), "the old stream's answer was dropped");
		assert.equal(p.asked.length, 4);
		// step: on the new stream a begin of run 11 is a run of its own: it fetches
		await p.announce(taskBegin(11, 80));
		assert.equal(p.asked.length, 5);
	} finally {
		await p.unmount();
	}
});

test("an answer asked for before the run's end does not open the run again; one with an end of its own replaces the end held", async (t) => {
	const { TIMELINE_REFRESH_MS } = load('./useChapters') as typeof import('./useChapters');
	const { trackAt } = load('./useTaskEvents') as typeof import('./useTaskEvents');
	const p = await mount(t);
	try {
		await p.answer(0, timelineOf(LAST));
		// step: the run begins live, and its begin fetches the chapters
		await p.announce(taskBegin(11, 20));
		assert.equal(p.asked.length, 2);
		// step: the run ends live before that fetch is answered; the answer has the run still open
		await p.announce(taskEnd(30));
		await p.answer(1, timelineOf(LAST, RUN));
		assert.deepEqual(p.now().timeline, { ...timelineOf(LAST, { ...RUN, endTime: 30 }), completed: true });
		assert.equal(trackAt(p.now().timeline!.chapters, [], 30)!.active, false, 'the run is not under way again');
		// step: the next refresh brings the server's own end and outcome
		await p.tick(TIMELINE_REFRESH_MS);
		await p.answer(2, { ...timelineOf(LAST, { ...RUN, endTime: 30.2, outcome: 'ok' }), completed: true });
		assert.deepEqual(p.now().timeline!.chapters[1], { ...RUN, endTime: 30.2, outcome: 'ok' });
	} finally {
		await p.unmount();
	}
});

test('an answer asked for before the newest answer merged is dropped, and no fetch waits for another', async (t) => {
	const { TIMELINE_REFRESH_MS } = load('./useChapters') as typeof import('./useChapters');
	const p = await mount(t);
	try {
		// step: the mount's fetch is slow; the refresh asks again meanwhile and is answered first: the run rose to full and ended
		await p.tick(TIMELINE_REFRESH_MS);
		assert.equal(p.asked.length, 2, "the refresh did not wait for the mount's fetch");
		const ended = { ...RUN, endTime: 30, outcome: 'ok' };
		await p.answer(1, timelineOf(LAST, ended));
		// step: the mount's answer comes last, from before: the run open, at summary. It is dropped
		await p.answer(0, timelineOf(LAST, { ...RUN, traceLevel: 'summary' }));
		assert.deepEqual(p.now().timeline!.chapters, [LAST, ended]);
		// step: an answer asked for after it is merged
		const next = { beginTime: 40, beginSeq: 30, endTime: null, outcome: null, traceLevel: 'metadata' };
		await p.tick(TIMELINE_REFRESH_MS);
		await p.answer(2, timelineOf(LAST, ended, next));
		assert.deepEqual(p.now().timeline!.chapters, [LAST, ended, next]);
	} finally {
		await p.unmount();
	}
});

test('an end closes the last chapter only, if it is open, and says the stream is complete', async (t) => {
	const p = await mount(t);
	try {
		const dangling = { beginTime: 1, beginSeq: 1, endTime: null, outcome: null };
		await p.answer(0, timelineOf(dangling, LAST, { ...RUN, traceLevel: 'none' }));
		await p.announce(taskEnd(30));
		assert.deepEqual(p.now().timeline, { ...timelineOf(dangling, LAST, { ...RUN, traceLevel: 'none', endTime: 30 }), completed: true });
		// An end with the last chapter closed changes no chapter
		await p.announce(taskEnd(40));
		assert.deepEqual(p.now().timeline!.chapters[2].endTime, 30);
	} finally {
		await p.unmount();
	}
});

test("the server's chapters replace those held, and keep a local one it has not caught up to", () => {
	const { mergeChapters } = load('./useChapters') as typeof import('./useChapters');
	const server = timelineOf(LAST);
	assert.equal(mergeChapters(null, server), server);
	assert.equal(mergeChapters(timelineOf(LAST), server), server);
	// A chapter announced and not on the server yet is kept, and the stream is not complete
	const local = { beginTime: 20, beginSeq: 11, endTime: null, outcome: null };
	assert.deepEqual(mergeChapters(timelineOf(LAST, local), { ...server, completed: true }), { ...timelineOf(LAST, local), completed: false });
	// The server's chapter for the same run replaces it: by its seq, or on an older server within 2 seconds of its begin
	assert.equal(mergeChapters(timelineOf(LAST, local), timelineOf(LAST, RUN)).chapters[1], RUN);
	const older = { ...RUN, beginSeq: 12, beginTime: 21.9 };
	assert.deepEqual(mergeChapters(timelineOf(LAST, local), timelineOf(LAST, older)).chapters, [LAST, older]);
	assert.deepEqual(mergeChapters(timelineOf(LAST, local), timelineOf(LAST, { ...older, beginTime: 22 })).chapters, [LAST, { ...older, beginTime: 22 }, local]);
});

test('a fetched chapter keeps the end and the trace level held for its run, unless it brings its own', () => {
	const { mergeChapters } = load('./useChapters') as typeof import('./useChapters');
	const closed = { beginTime: 20, beginSeq: 11, endTime: 30, outcome: 'ok', traceLevel: 'summary' };
	const open = { beginTime: 20, beginSeq: 11, endTime: null, outcome: null };
	// An open chapter that names no level: the end, its outcome and the level held stay, and so does a complete stream
	assert.deepEqual(mergeChapters({ ...timelineOf(LAST, closed), completed: true }, timelineOf(LAST, open)), { ...timelineOf(LAST, closed), completed: true });
	// A level of its own, null too (tracing off), and an end of its own are the server's
	assert.deepEqual(mergeChapters(timelineOf(LAST, closed), timelineOf(LAST, { ...open, traceLevel: null })).chapters[1], { ...closed, traceLevel: null });
	const later = { ...closed, endTime: 31, outcome: 'failed', traceLevel: 'full' };
	assert.deepEqual(mergeChapters(timelineOf(LAST, closed), timelineOf(LAST, later)).chapters[1], later);
	// On an older server the run's chapter has another seq, within 2 seconds of the one held: it keeps the end held too
	const older = { ...open, beginTime: 21, beginSeq: 12 };
	assert.deepEqual(mergeChapters(timelineOf(LAST, closed), timelineOf(LAST, older)).chapters[1], { ...older, endTime: 30, outcome: 'ok', traceLevel: 'summary' });
	// The next run, begun within 2 seconds of a run the server has under its own seq, keeps nothing of that run
	const next = { ...older, traceLevel: 'none' };
	assert.deepEqual(mergeChapters(timelineOf(LAST, closed), timelineOf(LAST, closed, next)).chapters, [LAST, closed, next]);
});

test('on an older server two runs begun within 2 seconds are paired each with its own, and keep each its own end', () => {
	const { mergeChapters } = load('./useChapters') as typeof import('./useChapters');
	const first = { beginTime: 20, beginSeq: 11, endTime: 20.5, outcome: 'ok' };
	const second = { beginTime: 21, beginSeq: 21, endTime: null, outcome: null };
	// The server has both under other seqs (its run-begin markers), at the same times; neither has an end yet
	const firstThere = { beginTime: 20, beginSeq: 10, endTime: null, outcome: null };
	const secondThere = { beginTime: 21, beginSeq: 20, endTime: null, outcome: null };
	const merged = mergeChapters(timelineOf(LAST, first, second), timelineOf(LAST, firstThere, secondThere)).chapters;
	// The first keeps the end held; the second, still under way, ends nowhere before its begin
	assert.deepEqual(merged, [LAST, { ...firstThere, endTime: 20.5, outcome: 'ok' }, secondThere]);
	// Also when the first is the nearer to both: the chapter it held is the first one's only
	const near = [
		{ ...firstThere, beginTime: 20.4 },
		{ ...secondThere, beginTime: 20.6 },
	];
	const paired = mergeChapters(timelineOf(LAST, first, { ...second, beginTime: 21.5 }), timelineOf(LAST, ...near)).chapters;
	assert.deepEqual(paired, [LAST, { ...near[0], endTime: 20.5, outcome: 'ok' }, near[1]]);
});
