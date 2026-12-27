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
 * there yet: it says a trace level only when the run's begin does. And the
 * level of any chapter they hold, raised by the requests recorded since.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { trackAt, trimFold, type TaskEventMessage, type Trimmed } from './useTaskEvents';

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
	// Kept by trimming, it is not the next run's begin either
	const [rest, trimmed] = trim(held, 1);
	assert.deepEqual(trackAt([ended], rest, 40, trimmed.raises), { chapter: { beginTime: 30, beginSeq: 9, endTime: null, outcome: null }, active: true });
});

test("the level of one request is not taken for the run's", () => {
	for (const traceLevel of ['none', 'full']) {
		assert.ok(!('traceLevel' in chapter(event('apaevt_sse', { traceId: '1.0.3', type: 'thinking', traceLevel }))));
		assert.ok(!('traceLevel' in chapter(event('apaevt_flow', { traceId: '1.0.3', op: 'enter', traceLevel }))));
	}
});

/** A run that began without tracing, and the events of its requests, each at its own level. */
const UNTRACED = event('apaevt_log_lifecycle', { action: 'run-begin', traceLevel: 'none' });
const ROWS = ['metadata', 'Full', 'loud', 'none', 'summary'].map((traceLevel, i) => event('apaevt_flow', { eventTime: 20 + i, logSeq: 4 + i, traceId: `1.0.${i}`, traceLevel }));
const LEVELS = [
	[19, 'none'],
	[20, 'metadata'],
	[21, 'Full'],
	[40, 'Full'],
] as const;

test("a request recorded at a higher level raises the run's, as on the server, and none lowers it", () => {
	for (const [position, level] of LEVELS) {
		assert.equal(trackAt([], [UNTRACED, ...ROWS], position)!.chapter.traceLevel, level);
	}
});

test('a chapter held from before the request is raised too, and stays the one held where nothing raises it', () => {
	for (const traceLevel of ['none', null]) {
		const held = { beginTime: 10, beginSeq: 3, endTime: null, outcome: null, traceLevel };
		for (const [position, level] of LEVELS) {
			assert.equal(trackAt([held], [UNTRACED, ...ROWS], position)!.chapter.traceLevel, level === 'none' ? traceLevel : level);
		}
		assert.equal(trackAt([held], [UNTRACED, ...ROWS], 19)!.chapter, held);
		assert.equal(held.traceLevel, traceLevel);
	}
});

test('only the requests of that run raise it, and an old chapter that names no level stays without one', () => {
	const first = { beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' };
	const second = { beginTime: 30, beginSeq: 20, endTime: null, outcome: null, traceLevel: 'none' };
	assert.equal(trackAt([first, second], [UNTRACED, ...ROWS], 12)!.chapter.traceLevel, 'none');
	assert.equal(trackAt([first, second], [UNTRACED, ...ROWS], 40)!.chapter.traceLevel, 'none');
	assert.ok(!('traceLevel' in trackAt([{ beginTime: 10, beginSeq: 3, endTime: null, outcome: null }], ROWS, 40)!.chapter));
	// As on the server, an event that belongs to no request raises nothing
	assert.equal(trackAt([second], [event('output', { eventTime: 35, traceLevel: 'full' })], 40)!.chapter, second);
});

test("a request whose event opened the run's log raises it, though its time is from before the begin", () => {
	// Its time is from when the engine sent it, the begin's from when the log opened for it; the numbers are in that order
	const early = event('apaevt_flow', { eventTime: 9.5, logSeq: 4, traceId: '1.0.1', traceLevel: 'full' });
	const later = event('apaevt_flow', { eventTime: 11, logSeq: 5, traceId: '1.0.2', traceLevel: 'none' });
	const held = { beginTime: 10, beginSeq: 3, endTime: null, outcome: null, traceLevel: 'none' };
	for (const fold of [
		[UNTRACED, early, later],
		[STATUS, UNTRACED, early, later],
	]) {
		assert.equal(trackAt([], fold, 20)!.chapter.traceLevel, 'full');
		assert.equal(trackAt([held], fold, 20)!.chapter.traceLevel, 'full');
	}
	// The run before it is not raised by it
	const before = { beginTime: 2, beginSeq: 1, endTime: 9, outcome: 'ok', traceLevel: 'none' };
	assert.equal(trackAt([before, held], [STATUS, UNTRACED, early, later], 5)!.chapter, before);
});

/** The events held after the oldest `count` were trimmed, and what trimming kept. */
function trim(fold: TaskEventMessage[], ...counts: number[]): [TaskEventMessage[], Trimmed] {
	const held = [...fold];
	const trimmed: Trimmed = { raises: [], rank: 0 };
	for (const count of counts) trimFold(held, count, trimmed);
	return [held, trimmed];
}

test('a request trimmed from the events held still raises its run, up to the position', () => {
	const chapter = { beginTime: 10, beginSeq: 3, endTime: null, outcome: null, traceLevel: 'none' };
	for (const counts of [[3], [1, 1, 1], [2, 4]]) {
		const [held, trimmed] = trim([UNTRACED, ...ROWS], ...counts);
		assert.equal(held.length, 6 - counts.reduce((a, b) => a + b));
		for (const [position, level] of LEVELS) {
			assert.equal(trackAt([chapter], held, position, trimmed.raises)!.chapter.traceLevel, level === 'none' ? 'none' : level);
		}
		assert.equal(chapter.traceLevel, 'none');
	}
	// Only those that raised are kept, after the begin of their run: of the five rows, metadata and Full
	assert.deepEqual(trim([UNTRACED, ...ROWS], 6)[1].raises, [UNTRACED, ...ROWS.slice(0, 2)]);
});

test('what was trimmed raises only its own run, and each run is kept from its own begin', () => {
	const first = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 10, logSeq: 3, traceLevel: 'none' });
	const second = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 30, logSeq: 20, traceLevel: 'none' });
	const fold = [first, event('apaevt_flow', { eventTime: 11, logSeq: 4, traceId: '1.0.1', traceLevel: 'full' }), second, event('apaevt_flow', { eventTime: 31, logSeq: 21, traceId: '1.0.2', traceLevel: 'metadata' }), event('output', { eventTime: 32, logSeq: 22 })];
	const chapters = [
		{ beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' },
		{ beginTime: 30, beginSeq: 20, endTime: null, outcome: null, traceLevel: 'none' },
	];
	for (const counts of [[4], [2, 2], [3, 1]]) {
		const [held, trimmed] = trim(fold, ...counts);
		assert.equal(trackAt(chapters, held, 12, trimmed.raises)!.chapter.traceLevel, 'full');
		assert.equal(trackAt(chapters, held, 40, trimmed.raises)!.chapter.traceLevel, 'metadata');
	}
});

test('a request of the next run, sent before the last one ended, does not raise the last one', () => {
	// On a shared engine the next run's first request can reach it while the last run's log still closes: its time is
	// before the last run's end, its logSeq after the next run's begin, and the server raises the next run with it
	const lastBegin = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 10, logSeq: 3, traceLevel: 'none' });
	const lastEnd = event('apaevt_log_lifecycle', { action: 'run-end', eventTime: 15, logSeq: 10 });
	const nextBegin = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 15.1, logSeq: 11, traceLevel: 'none' });
	const early = event('apaevt_flow', { eventTime: 14.9, logSeq: 12, traceId: '2.0.1', traceLevel: 'full' });
	const after = [16, 17, 18].map((eventTime, i) => event('output', { eventTime, logSeq: 13 + i }));
	const fold = [lastBegin, lastEnd, nextBegin, early, ...after];
	const last = { beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' };
	const next = { beginTime: 15.1, beginSeq: 11, endTime: null, outcome: null, traceLevel: 'none' };
	// With the next run's chapter held, and before it is (the chapters are refreshed slowly). Trimmed by three, the next
	// run's begin is kept by trimming and its request is still held: the begin ends the last run there too
	for (const chapters of [[last, next], [last]]) {
		for (const counts of [[], [3], [4], [2, 2], [3, 1]]) {
			const [held, trimmed] = trim(fold, ...counts);
			assert.equal(trackAt(chapters, held, 14.95, trimmed.raises)!.chapter.traceLevel, 'none', `${chapters.length} chapters, trims ${counts}`);
			// The next run is raised by it. Unheld, its chapter is made from its begin, held or kept by trimming
			const at = trackAt(chapters, held, 20, trimmed.raises)!;
			assert.equal(at.chapter.traceLevel, 'full', `${chapters.length} chapters, trims ${counts}`);
			if (chapters.length === 1) assert.deepEqual(at, { chapter: { ...next, traceLevel: 'full' }, active: true }, `trims ${counts}`);
		}
	}
	// With no chapter held, the request held is the next run's by its logSeq, though its time is before the begin's
	for (const counts of [[], [3]]) {
		const [held, trimmed] = trim(fold, ...counts);
		assert.deepEqual(trackAt([], held, 14.95, trimmed.raises), { chapter: { ...next, traceLevel: 'full' }, active: true }, `trims ${counts}`);
	}
	// A kept begin that names no level leaves it out, though a request raised the run
	const unsaid = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 15.1, logSeq: 11 });
	for (const counts of [[], [3], [4]]) {
		const [held, trimmed] = trim([lastBegin, lastEnd, unsaid, early, ...after], ...counts);
		assert.deepEqual(trackAt([last], held, 20, trimmed.raises), { chapter: { beginTime: 15.1, beginSeq: 11, endTime: null, outcome: null }, active: true }, `trims ${counts}`);
	}
});

test("the task's own begin, after the run's begin marker, neither ends the run nor begins another", () => {
	const marker = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 10, logSeq: 3, traceLevel: 'none' });
	const task = event('apaevt_task', { action: 'begin', eventTime: 10.1, logSeq: 4 });
	const request = event('apaevt_flow', { eventTime: 11, logSeq: 5, traceId: '1.0.1', traceLevel: 'full' });
	const run = { beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' };
	for (const counts of [[], [2], [3]]) {
		const [held, trimmed] = trim([marker, task, request, event('output', { eventTime: 16, logSeq: 6 })], ...counts);
		assert.equal(trackAt([run], held, 12, trimmed.raises)!.chapter.traceLevel, 'full');
	}
	// Past the run's end, the events after it are the next run's, and its task begin is not
	assert.deepEqual(trackAt([run], [marker, task, request, event('output', { eventTime: 16, logSeq: 6 })], 20)!.chapter, { beginTime: 16, beginSeq: 6, endTime: null, outcome: null });
});

test("a run begins at its begin marker, not at the task's begin the server records after it", () => {
	// The server records the run's begin marker, then the task's own begin, which names the marker by its logSeq and no level
	const lastBegin = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 10, logSeq: 3, traceLevel: 'none' });
	const lastEnd = event('apaevt_log_lifecycle', { action: 'run-end', eventTime: 15, logSeq: 10 });
	const marker = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 20, logSeq: 11, traceLevel: 'summary' });
	const task = event('apaevt_task', { action: 'begin', eventTime: 20.01, logSeq: 12, beginSeq: 11 });
	const request = event('apaevt_flow', { eventTime: 22, logSeq: 14, traceId: '2.0.1', traceLevel: 'full' });
	const last = { beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' };
	const next = { beginTime: 20, beginSeq: 11, endTime: null, outcome: null };
	const fold = [lastBegin, lastEnd, marker, task, event('output', { eventTime: 21, logSeq: 13 }), request];
	// Held, and kept by trimming; the request raises the level the marker names
	for (const counts of [[], [3], [2, 1]]) {
		const [held, trimmed] = trim(fold, ...counts);
		assert.deepEqual(trackAt([last], held, 21, trimmed.raises), { chapter: { ...next, traceLevel: 'summary' }, active: true }, `trims ${counts}`);
		assert.deepEqual(trackAt([last], held, 25, trimmed.raises), { chapter: { ...next, traceLevel: 'full' }, active: true }, `trims ${counts}`);
		assert.deepEqual(trackAt([], held, 25, trimmed.raises), { chapter: { ...next, traceLevel: 'full' }, active: true }, `trims ${counts}, no chapters`);
	}
	// A marker that names no level leaves it out, held or kept
	const unsaid = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 20, logSeq: 11 });
	for (const counts of [[], [3]]) {
		const [held, trimmed] = trim([lastBegin, lastEnd, unsaid, task, request], ...counts);
		assert.deepEqual(trackAt([last], held, 25, trimmed.raises), { chapter: next, active: true }, `trims ${counts}`);
	}
	// With no marker for it (a stream from before markers), the task's begin still begins the run
	const alone = event('apaevt_task', { action: 'begin', eventTime: 20.01, logSeq: 12, beginSeq: 11 });
	assert.deepEqual(trackAt([last], [lastBegin, lastEnd, alone, request], 25), { chapter: { beginTime: 20.01, beginSeq: 12, endTime: null, outcome: null }, active: true });
	// A task's begin that names the last chapter's marker does not reopen that chapter
	const stale = event('apaevt_task', { action: 'begin', eventTime: 20.01, logSeq: 12, beginSeq: 3 });
	assert.notEqual(trackAt([last], [lastBegin, lastEnd, stale, request], 25)!.chapter.beginSeq, 3);
});

test("the task's begin is taken for its own marker only: the one it names by beginSeq, and only a marker", () => {
	const lastBegin = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 10, logSeq: 3, traceLevel: 'none' });
	const lastEnd = event('apaevt_log_lifecycle', { action: 'run-end', eventTime: 15, logSeq: 10 });
	const last = { beginTime: 10, beginSeq: 3, endTime: 15, outcome: 'ok', traceLevel: 'none' };
	const older = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 20, logSeq: 11, traceLevel: 'summary' });
	const newer = event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: 20.005, logSeq: 12, traceLevel: 'full' });
	// Of two markers before it, the one it names, though the other is newer
	const namesOlder = event('apaevt_task', { action: 'begin', eventTime: 20.01, logSeq: 13, beginSeq: 11 });
	assert.deepEqual(trackAt([last], [lastBegin, lastEnd, older, newer, namesOlder], 25)!.chapter, { beginTime: 20, beginSeq: 11, endTime: null, outcome: null, traceLevel: 'summary' });
	// A marker it does not name, held or kept by trimming, is not its run's begin: it begins the run itself, with no level
	const after = [namesOlder, event('output', { eventTime: 21, logSeq: 14 })];
	for (const counts of [[], [3]]) {
		const [held, trimmed] = trim([lastBegin, lastEnd, newer, ...after], ...counts);
		assert.deepEqual(trackAt([last], held, 25, trimmed.raises)!.chapter, { beginTime: 20.01, beginSeq: 13, endTime: null, outcome: null }, `trims ${counts}`);
	}
	// An event numbered as it names that is not a marker is not its run's begin either
	const output = event('output', { eventTime: 16, logSeq: 11 });
	const namesOutput = event('apaevt_task', { action: 'begin', eventTime: 16.5, logSeq: 12, beginSeq: 11 });
	assert.deepEqual(trackAt([last], [lastBegin, lastEnd, output, namesOutput], 25)!.chapter, { beginTime: 16.5, beginSeq: 12, endTime: null, outcome: null });
});

/** `runs` short runs, then a long one: each a begin marker, requests that each raise it, and outputs. */
function manyRuns(runs: number): { events: TaskEventMessage[]; chapters: { beginTime: number; beginSeq: number; endTime: number | null; outcome: string | null; traceLevel: string }[] } {
	const events: TaskEventMessage[] = [];
	const chapters = [];
	for (let run = 0; run <= runs; run++) {
		const long = run === runs;
		const seq = events.length + 1;
		const time = run * 10 + 1;
		events.push(event('apaevt_log_lifecycle', { action: 'run-begin', eventTime: time, logSeq: seq, traceLevel: 'none', runId: `run ${run}`, payload: 'x'.repeat(200) }));
		const request = (traceLevel: string, at: number) => event('apaevt_flow', { eventTime: at, logSeq: events.length + 1, traceId: `${run}.${at}`, traceLevel, payload: 'y'.repeat(200) });
		if (!long) {
			['metadata', 'summary', 'full'].forEach((traceLevel, i) => events.push(request(traceLevel, time + 1 + i)));
			events.push(event('output', { eventTime: time + 5, logSeq: events.length + 1 }));
		} else {
			// The run under way: its begin and first request are trimmed, its outputs and a later request are held
			events.push(request('metadata', time + 1));
			for (let i = 0; i < 1500; i++) events.push(event('output', { eventTime: time + 2 + i / 1000, logSeq: events.length + 1 }));
			events.push(request('summary', time + 4));
		}
		// The server's copy, taken when the run began: its level is raised by its requests since
		chapters.push({ beginTime: time, beginSeq: seq, endTime: long ? null : time + 9, outcome: long ? null : 'ok', traceLevel: 'none' });
	}
	return { events, chapters };
}

test('what trimming keeps stays bounded across many runs, and the panes answer as with all of it kept', () => {
	const { events, chapters } = manyRuns(4000);
	// The panes' fold, trimmed by a fifth past its cap, as the hook does. The chapters held, by the runs begun so far:
	// the server's newest 100 (refreshed at each trim), none yet, or a list fetched long ago
	for (const [held, label] of [
		[(begun: number) => chapters.slice(Math.max(0, begun - 100), begun), 'the newest 100'],
		[() => [], 'none'],
		[(begun: number) => chapters.slice(0, Math.min(40, begun)), 'stale'],
	] as const) {
		const fold: TaskEventMessage[] = [];
		const every: TaskEventMessage[] = [];
		const kept: Trimmed = { raises: [], rank: 0 };
		const all: Trimmed = { raises: [], rank: 0 };
		let begun = 0;
		let most = 0;
		for (const message of events) {
			if (message.body.action === 'run-begin') begun++;
			fold.push(message);
			every.push(message);
			if (fold.length > 1000) {
				trimFold(fold, 200, kept, held(begun));
				trimFold(every, 200, all);
				most = Math.max(most, kept.raises.length);
			}
		}
		// Bounded: with the chapters refreshed, or none held, it keeps only what a run the panes can show may ask for
		if (label !== 'stale') assert.ok(most <= 4 * 100 + 4, `${label}: ${most} kept`);
		assert.ok(all.raises.length > 10_000, `${label}: without the chapters, ${all.raises.length}`);
		// Of each event kept, only what the panes read
		for (const message of kept.raises)
			assert.deepEqual(
				Object.keys(message.body).filter((key) => key === 'payload' || key === 'runId'),
				[]
			);
		// And every position answers as it did with all of it kept; in the run under way its trimmed begin and request count
		const now = held(begun);
		const open = chapters[chapters.length - 1];
		assert.deepEqual(trackAt(now, fold, open.beginTime + 3, kept.raises)?.chapter.traceLevel, 'metadata', label);
		for (const chapter of [...now, chapters[0], open]) {
			for (const position of [chapter.beginTime, chapter.beginTime + 2.5, chapter.beginTime + 5, chapter.beginTime + 9.5]) {
				assert.deepEqual(trackAt(now, fold, position, kept.raises), trackAt(now, fold, position, all.raises), `${label} at ${position}`);
			}
		}
	}
});
