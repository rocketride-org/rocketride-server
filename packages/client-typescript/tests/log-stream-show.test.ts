/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * LogEventStream.show() — "show this time, and play forward". No server required.
 *
 * The DVR session runs against a HARNESS client: canned chapters and segment
 * text stand in for the server's log reads, and `push()` stands in for the
 * connection's live events. Covered: the one snapshot then the later events,
 * in order; a stream that never logged; a position before the first run; a
 * shown stream going live where its recording ends (where play() pauses); a
 * server that is not reachable yet; a later show replacing an earlier one; a
 * live event arriving while the session is still catching up from the disk
 * (it waits its turn); and which of the connection's events a session takes
 * as its own stream's.
 *
 * The cases that let the delivery loop run on the real clock (a settle of 30 ms, or of
 * 1.3 s past a retry) run under client-typescript:test-full, from
 * log-stream-show.full.test.ts; the ones here need no real time.
 */

import { describe, it, expect, afterEach, jest } from '@jest/globals';
import { LogEventStream } from '../src/client/log-stream';
import type { RocketRideClient } from '../src/client';
import type { LogChaptersResult, LogShowItem, LogStreamRef } from '../src/client/types/log';

// =============================================================================
// HARNESS
// =============================================================================

type Listener = (message: { event?: unknown; body?: unknown }) => void;

/** What the session needs of a client, served from memory. */
class HarnessClient {
	/** The chapters read's answer. */
	timeline: LogChaptersResult = { chapters: [], segments: [], horizonSeq: 0, completed: true };
	/** Raw JSONL per segment id (ASCII, so characters are bytes). */
	segments = new Map<number, string>();
	/** While true every log read fails, as before a connection exists. */
	unreachable = false;
	listeners = new Set<Listener>();
	monitors: unknown[] = [];
	/** Every log read asked of the server (chapters and segments), answered or not. */
	reads = 0;
	/** The same reads by name, in the order asked: `'chapters'`, or `'segment <id>'`. */
	readLog: string[] = [];
	/** What the NEXT log read waits for (see {@link stall}). */
	private held: Promise<void> | null = null;

	log = {
		chapters: async (): Promise<LogChaptersResult> => {
			// The answer is what the server held when it was ASKED: a stalled
			// read that answers late still carries the older catalog
			const reply = JSON.parse(JSON.stringify(this.timeline)) as LogChaptersResult;
			this.readLog.push('chapters');
			const held = this.hold();
			if (held) await held;
			if (this.unreachable) throw new Error('Not connected to server');
			return reply;
		},
		segment: async (_stream: LogStreamRef, id: number, params?: { offset?: number }) => {
			const text = this.segments.get(id) ?? '';
			this.readLog.push(`segment ${id}`);
			const held = this.hold();
			if (held) await held;
			if (this.unreachable) throw new Error('Not connected to server');
			const offset = params?.offset ?? 0;
			return { segment: id, offset, data: text.slice(offset), size: text.length, nextOffset: null, final: true };
		},
	};

	/** Count one read, and take the stall when one is set: only this read waits, later ones answer at once. */
	private hold(): Promise<void> | null {
		this.reads += 1;
		const held = this.held;
		this.held = null;
		return held;
	}

	/** While true the server refuses a subscription: the client hands the count back and throws, so nothing is registered. */
	refuseMonitors = false;

	addMonitor = async (key: unknown): Promise<void> => {
		if (this.refuseMonitors) throw new Error('the subscription was refused');
		this.monitors.push(key);
	};

	/** Every monitor key released, in order. */
	released: unknown[] = [];

	removeMonitor = async (key: unknown): Promise<void> => {
		this.released.push(key);
	};

	subscribeEvents(listener: Listener): () => void {
		this.listeners.add(listener);
		return () => {
			this.listeners.delete(listener);
		};
	}

	connectListeners = new Set<() => void>();

	subscribeConnected(listener: () => void): () => void {
		this.connectListeners.add(listener);
		return () => {
			this.connectListeners.delete(listener);
		};
	}

	/** The connection came back after a drop. */
	reconnect(): void {
		for (const listener of [...this.connectListeners]) listener();
	}

	/** What the client's debug channel was told. */
	debug: string[] = [];

	/** While true the caller's own debug callback throws, as a broken `onDebugMessage` would. */
	debugThrows = false;

	debugMessage(message: string): void {
		if (this.debugThrows) throw new Error('the debug callback failed');
		this.debug.push(message);
	}

	/**
	 * Make the next log read (chapters or segment) hang until the returned
	 * function is called: a slow server answer, so a second call, or a live
	 * arrival, can overtake it.
	 */
	stall(): () => void {
		let release: () => void = () => undefined;
		this.held = new Promise<void>((resolve) => {
			release = resolve;
		});
		return release;
	}

	/** One event arriving on the connection. */
	push(event: string, body: Record<string, unknown>): void {
		for (const listener of [...this.listeners]) listener({ event, body });
	}
}

const STREAM: LogStreamRef = { projectId: 'myPipe', source: 'dropper_1' };

/** A run that began 100 seconds ago: the times below are offsets from it. */
const BASE = Date.now() / 1000 - 100;

/** One recorded event line. */
function line(event: string, seq: number, at: number, extra: Record<string, unknown> = {}): string {
	return JSON.stringify({ type: 'event', event, body: { project_id: 'myPipe', source: 'dropper_1', runKind: 'dev', eventTime: BASE + at, logSeq: seq, ...extra } });
}

/** A client holding ONE finished run: seq 1..6, a status at seq 1, 3 and 5 (done 0, 1, 2). */
function recordedRun(): HarnessClient {
	const client = new HarnessClient();
	client.segments.set(
		0,
		[
			JSON.stringify({ type: 'keyframe', ver: 2, status: {}, byPipe: {}, openFrames: [], closedRecent: [], console: { lines: [], truncated: false } }),
			line('apaevt_status_update', 1, 0, { completedCount: 0 }),
			line('output', 2, 1, { output: 'started\n' }),
			line('apaevt_status_update', 3, 2, { completedCount: 1 }),
			line('output', 4, 3, { output: 'one done\n' }),
			line('apaevt_status_update', 5, 4, { completedCount: 2 }),
			line('output', 6, 5, { output: 'two done\n' }),
		].join('\n') + '\n',
	);
	client.timeline = {
		chapters: [{ beginTime: BASE, beginSeq: 1, endTime: BASE + 5, outcome: 'ok' }] as LogChaptersResult['chapters'],
		segments: [{ id: 0, seq: 1, startTime: BASE, endTime: BASE + 5, chapterStart: true }],
		horizonSeq: 0,
		completed: true,
	};
	return client;
}

/** A session over the harness, with everything its show() delivers. */
function open(client: HarnessClient, stream: LogStreamRef = STREAM): { session: LogEventStream; items: LogShowItem[]; seqs: () => number[]; snapshots: () => LogShowItem[] } {
	const session = new LogEventStream(client as unknown as RocketRideClient, stream);
	const items: LogShowItem[] = [];
	return {
		session,
		items,
		seqs: () => items.filter((item) => item.event).map((item) => item.event!.body.logSeq),
		snapshots: () => items.filter((item) => item.snapshot),
	};
}

/** A live event of the dev stream, stamped now. */
function live(seq: number, extra: Record<string, unknown> = {}): Record<string, unknown> {
	return { project_id: 'myPipe', source: 'dropper_1', runKind: 'dev', eventTime: Date.now() / 1000, logSeq: seq, ...extra };
}

// =============================================================================
// OWNERSHIP: THE LAST TRANSPORT CALL WINS (the matrix in the class comment)
// =============================================================================

describe('LogEventStream transport ownership', () => {
	it('a later seek supersedes a seek still reading', async () => {
		const client = recordedRun();
		const { session } = open(client);
		const release = client.stall();
		const first = session.seek(BASE - 50);
		await session.seek(BASE + 2.5);
		release();
		await first;
		expect(session.position()).toBeCloseTo(BASE + 2.5, 3);
		expect(await session.getStatus()).toMatchObject({ completedCount: 1 });
		session.closeEventStream();
	});

	it('an older catalog answer never replaces a newer one', async () => {
		const client = recordedRun();
		const { session } = open(client);
		// The first seek asks for the catalog while the stream holds one run, and is answered late
		const release = client.stall();
		const first = session.seek(BASE + 2.5);
		// A second run is recorded, and a second seek reads the newer catalog
		client.timeline.chapters.push({ beginTime: BASE + 50, beginSeq: 7, endTime: BASE + 55, outcome: 'ok' } as LogChaptersResult['chapters'][number]);
		await session.seek(BASE + 2.5);
		release();
		await first;
		expect(await session.getChapters()).toHaveLength(2);
		session.closeEventStream();
	});
});

// =============================================================================
// DISK FIRST: THE CATALOG'S ORDER, AND THE WIRE NEVER TRUSTED TO BE COMPLETE
// =============================================================================

describe('LogEventStream disk first', () => {
	const seqsOf = (items: LogShowItem[]): number[] => items.filter((item) => item.event).map((item) => item.event!.body.logSeq);

	/** A test that takes the fake clock gives it back, passed or failed. */
	afterEach(() => {
		jest.useRealTimers();
	});

	it('a run of gaps is paced: the second catch-up waits, and nothing is lost meanwhile', async () => {
		// The pacing is timed: on a fake clock, time passes only where the test says, so a slow runner cannot use up the wait
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await jest.advanceTimersByTimeAsync(30);
		client.push('output', live(8, { output: 'first gap\n' }));
		await jest.advanceTimersByTimeAsync(30);
		expect(seqsOf(items)).toEqual([8]);

		// Another gap right after: its catch-up is not made at once
		const reads = client.reads;
		client.push('output', live(10, { output: 'second gap\n' }));
		client.push('output', live(11, { output: 'behind it\n' }));
		await jest.advanceTimersByTimeAsync(30);
		expect(seqsOf(items)).toEqual([8]);
		expect(client.reads).toBe(reads);
		// A quarter of a second after the first one began
		await jest.advanceTimersByTimeAsync(400);
		expect(seqsOf(items)).toEqual([8, 10, 11]);
		session.closeEventStream();
	});

	it('getTraces preserves true beginSeq, beginTime, and calls for traces open across a segment seal (R14-C03-03-b2)', async () => {
		const client = new HarnessClient();
		client.segments.set(
			1,
			[
				JSON.stringify({
					type: 'keyframe',
					ver: 2,
					status: {},
					byPipe: {},
					openTraces: [
						{ id: 7, doc: 'loader', beginSeq: 55, beginTime: BASE + 1, calls: 3, touched: [0] },
						{ id: 9, doc: 'between', beginSeq: 80, beginTime: BASE + 2, calls: 2, touched: [0] },
					],
					openFrames: [
						{ id: 7, component: 'qa_1', doc: 'loader', beginSeq: 55, beginTime: BASE + 1, calls: 3, enterSeq: 60, enterTime: BASE + 2, touched: [0] },
						{ id: 8, component: 'legacy_1', doc: 'legacy', enterSeq: 75, enterTime: BASE + 4, touched: [0] },
					],
					closedRecent: [],
					console: { lines: [], truncated: false },
				}),
				line('apaevt_flow', 100, 5, { op: 'enter', id: 7, component: 'parser' }),
				line('apaevt_flow', 101, 6, { op: 'end', id: 7, component: 'loader' }),
			].join('\n') + '\n',
		);
		client.timeline = {
			chapters: [{ beginTime: BASE, beginSeq: 1, endTime: BASE + 6, outcome: 'ok' }] as LogChaptersResult['chapters'],
			segments: [{ id: 1, seq: 100, startTime: BASE + 5, endTime: BASE + 6, chapterStart: false }],
			horizonSeq: 0,
			completed: true,
		};
		const { session } = open(client);
		await session.seek(BASE + 5);
		const mid = await session.getTraces(50);
		expect(mid.open.find((t) => t.id === 7)).toMatchObject({ beginSeq: 55, beginTime: BASE + 1, calls: 4, open: true, touched: [0, 1] });
		// Between-frames openTraces-only entry survives without an openFrames entry.
		expect(mid.open.find((t) => t.id === 9)).toMatchObject({ beginSeq: 80, beginTime: BASE + 2, calls: 2, open: true, touched: [0] });
		// Legacy openFrames entry without beginSeq/beginTime/calls falls back cleanly and omits calls.
		const legacy = mid.open.find((t) => t.id === 8);
		expect(legacy).toMatchObject({ beginSeq: 75, beginTime: BASE + 4, open: true, touched: [0] });
		expect(legacy?.calls).toBeUndefined();

		// Seeking before any interior event must not see segment 1 leaked into cached keyframe touched.
		await session.seek(BASE + 4.5);
		const before = await session.getTraces(50);
		expect(before.open.find((t) => t.id === 7)?.touched).toEqual([0]);

		await session.seek(BASE + 6);
		const end = await session.getTraces(50);
		expect(end.closed.find((t) => t.id === 7)).toMatchObject({ beginSeq: 55, beginTime: BASE + 1, calls: 4, elapsed: 5, open: false });
		session.closeEventStream();
	});

	it('getTraces includes SSE-only segments in touched without incrementing calls', async () => {
		const client = new HarnessClient();
		client.segments.set(
			1,
			[
				JSON.stringify({
					type: 'keyframe',
					ver: 2,
					status: {},
					byPipe: {},
					openTraces: [{ id: 9, doc: 'between', beginSeq: 80, beginTime: BASE + 2, calls: 2, touched: [0] }],
					openFrames: [],
					closedRecent: [],
					console: { lines: [], truncated: false },
				}),
				line('apaevt_sse', 100, 5, { pipeId: 9, text: 'narration' }),
			].join('\n') + '\n',
		);
		client.timeline = {
			chapters: [{ beginTime: BASE, beginSeq: 1, endTime: BASE + 6, outcome: 'ok' }] as LogChaptersResult['chapters'],
			segments: [{ id: 1, seq: 100, startTime: BASE + 5, endTime: BASE + 6, chapterStart: false }],
			horizonSeq: 0,
			completed: true,
		};
		const { session } = open(client);
		await session.seek(BASE + 5);
		const res = await session.getTraces(50);
		expect(res.open.find((t) => t.id === 9)).toMatchObject({ id: 9, beginSeq: 80, calls: 2, open: true, touched: [0, 1] });
		session.closeEventStream();
	});

	it('getStatus folds status deltas (counts, message, error, warning, object) between snapshots', async () => {
		const client = new HarnessClient();
		client.timeline = {
			chapters: [{ beginTime: BASE, beginSeq: 1, endTime: BASE + 15, outcome: 'ok' } as LogChaptersResult['chapters'][number]],
			segments: [{ id: 0, startTime: BASE, endTime: BASE + 15, seq: 1, chapterStart: true }],
			horizonSeq: 1,
			completed: true,
		};
		const lines = [
			JSON.stringify({ type: 'keyframe', ver: 2, status: {}, openFrames: [], closedRecent: [], console: { lines: [] } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_message', body: { eventTime: BASE + 0.5, logSeq: 1, message: 'Too early' } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_update', body: { eventTime: BASE + 1, logSeq: 2, state: 3, status: 'Starting', completedCount: 0, failedCount: 0, errors: [], warnings: [] } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_message', body: { eventTime: BASE + 2, logSeq: 3, message: 'Webhook ready' } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_counts', body: { eventTime: BASE + 3, logSeq: 4, completedCount: 4, failedCount: 1, totalCount: 5 } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_error', body: { eventTime: BASE + 4, logSeq: 5, message: 'bad json' } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_warning', body: { eventTime: BASE + 5, logSeq: 6, message: 'slow' } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_object', body: { eventTime: BASE + 6, logSeq: 7, object: 'q3.txt', size: 42 } }),
			JSON.stringify({ type: 'event', event: 'apaevt_status_update', body: { eventTime: BASE + 10, logSeq: 8, state: 3, status: 'Webhook ready', completedCount: 5, failedCount: 1, errors: ['bad json'], warnings: ['slow'] } }),
		];
		client.segments.set(0, lines.join('\n') + '\n');
		const { session } = open(client);

		// Delta before the first status_update snapshot still yields null
		await session.seek(BASE + 0.5);
		expect(await session.getStatus()).toBeNull();

		await session.seek(BASE + 3);
		expect(await session.getStatus()).toMatchObject({ status: 'Webhook ready', completedCount: 4, failedCount: 1, totalCount: 5 });

		await session.seek(BASE + 6);
		expect(await session.getStatus()).toMatchObject({ errors: ['bad json'], warnings: ['slow'], currentObject: 'q3.txt', currentSize: 42 });

		// Subsequent full snapshot replaces folded state without duplicating errors/warnings
		await session.seek(BASE + 10);
		expect(await session.getStatus()).toMatchObject({ completedCount: 5, errors: ['bad json'], warnings: ['slow'] });

		// Seeking back proves the cached initial snapshot was not mutated
		await session.seek(BASE + 1);
		expect(await session.getStatus()).toMatchObject({ status: 'Starting', completedCount: 0, errors: [] });
		session.closeEventStream();
	});

	it('getStatus preserves folded status carried across segment rollover and keeps status delta decoding consistent', async () => {
		const client = new HarnessClient();
		client.timeline = {
			chapters: [{ beginTime: BASE, beginSeq: 1, endTime: BASE + 25, outcome: 'ok' } as LogChaptersResult['chapters'][number]],
			segments: [
				{ id: 0, startTime: BASE, endTime: BASE + 5, seq: 1, chapterStart: true },
				{ id: 1, startTime: BASE + 6, endTime: BASE + 25, seq: 4, chapterStart: false },
			],
			horizonSeq: 1,
			completed: true,
		};
		client.segments.set(
			0,
			[
				JSON.stringify({ type: 'keyframe', ver: 2, status: {}, openFrames: [], closedRecent: [], console: { lines: [] } }),
				JSON.stringify({ type: 'event', event: 'apaevt_status_update', body: { eventTime: BASE + 1, logSeq: 1, state: 3, status: 'Running', completedCount: 0, failedCount: 0 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_status_counts', body: { eventTime: BASE + 2, logSeq: 2, completedCount: 4, failedCount: 0, totalCount: 4 } }),
				JSON.stringify({ type: 'event', event: 'output', body: { eventTime: BASE + 3, logSeq: 3, output: 'done seg 0' } }),
			].join('\n') + '\n',
		);
		// Segment 1's keyframe carries the folded status (completedCount: 4), and its next status_update delta encodes against that base.
		client.segments.set(
			1,
			[
				JSON.stringify({ type: 'keyframe', ver: 2, status: { eventTime: BASE + 1, logSeq: 1, state: 3, status: 'Running', completedCount: 4, failedCount: 0, totalCount: 4 }, openFrames: [], closedRecent: [], console: { lines: ['done seg 0'] } }),
				JSON.stringify({ type: 'event', event: 'output', body: { eventTime: BASE + 6, logSeq: 4, output: 'in seg 1' } }),
				JSON.stringify({ type: 'event', event: 'apaevt_status_update', body: { __delta__: { eventTime: BASE + 16, logSeq: 5, status: 'Still running' } } }),
			].join('\n') + '\n',
		);
		const { session } = open(client);

		await session.seek(BASE + 6);
		expect(await session.getStatus()).toMatchObject({ completedCount: 4, status: 'Running' });

		await session.seek(BASE + 16);
		expect(await session.getStatus()).toMatchObject({ completedCount: 4, status: 'Still running' });
		session.closeEventStream();
	});

	it('getTraces and getTrace close unended traces at run boundaries and never stitch the next run', async () => {
		const client = new HarnessClient();
		client.timeline = {
			chapters: [
				{ beginTime: BASE, beginSeq: 1, endTime: BASE + 3, outcome: 'error' } as LogChaptersResult['chapters'][number],
				{ beginTime: BASE + 10, beginSeq: 6, endTime: BASE + 13, outcome: 'ok' } as LogChaptersResult['chapters'][number],
			],
			segments: [
				{ id: 0, startTime: BASE, endTime: BASE + 3, seq: 1, chapterStart: true },
				{ id: 1, startTime: BASE + 10, endTime: BASE + 13, seq: 6, chapterStart: true },
			],
			horizonSeq: 1,
			completed: true,
		};
		const kf = JSON.stringify({ type: 'keyframe', ver: 2, status: {}, openFrames: [], closedRecent: [], console: { lines: [] } });
		client.segments.set(
			0,
			[
				kf,
				JSON.stringify({ type: 'event', event: 'apaevt_log_lifecycle', body: { action: 'run-begin', logSeq: 1, eventTime: BASE } }),
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'begin', component: 'a.txt', pipes: ['a.txt'], controlId: '=control/1', logSeq: 2, eventTime: BASE + 1 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'enter', component: 'n1', pipes: ['a.txt', 'n1'], controlId: '=control/1', logSeq: 3, eventTime: BASE + 2 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'end', component: 'other.txt', pipes: ['other.txt'], controlId: '=control/other', logSeq: 4, eventTime: BASE + 2.5 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_log_lifecycle', body: { action: 'run-end', outcome: 'error', logSeq: 5, eventTime: BASE + 3 } }),
			].join('\n') + '\n',
		);
		client.segments.set(
			1,
			[
				kf,
				JSON.stringify({ type: 'event', event: 'apaevt_log_lifecycle', body: { action: 'run-begin', logSeq: 6, eventTime: BASE + 10 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'begin', component: 'b.txt', pipes: ['b.txt'], controlId: '=control/2', logSeq: 7, eventTime: BASE + 11 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'end', component: 'b.txt', pipes: ['b.txt'], controlId: '=control/2', logSeq: 8, eventTime: BASE + 12 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_log_lifecycle', body: { action: 'run-end', outcome: 'ok', logSeq: 9, eventTime: BASE + 13 } }),
			].join('\n') + '\n',
		);
		const { session } = open(client);

		await session.seek(BASE + 2);
		const mid = await session.getTraces(50);
		expect(mid.open).toHaveLength(1);
		expect(mid.open[0].beginSeq).toBe(2);

		await session.seek(BASE + 3);
		const after = await session.getTraces(50);
		expect(after.open).toEqual([]);
		expect(after.closed).toHaveLength(1);
		expect(after.closed[0]).toMatchObject({ beginSeq: 2, open: false, elapsed: 2 });

		const detail = await session.getTrace(2);
		expect(detail.summary).toMatchObject({ id: 2, open: false, elapsed: 2, calls: 1 });
		expect(detail.events.map((e) => e.body.logSeq)).toEqual([2, 3]);
		session.closeEventStream();
	});

	it('reconciles a bare-slot keyframe entry when a control-scoped begin reuses the slot', async () => {
		const client = new HarnessClient();
		client.timeline = {
			chapters: [{ beginTime: BASE, beginSeq: 1 } as LogChaptersResult['chapters'][number]],
			segments: [{ id: 0, startTime: BASE, endTime: BASE + 2, seq: 1, chapterStart: true }],
			horizonSeq: 1,
			completed: false,
		};
		const kf = JSON.stringify({
			type: 'keyframe',
			ver: 2,
			status: {},
			openFrames: [{ id: 0, enterSeq: 1, doc: 'stale.txt', enterTime: BASE }],
			closedRecent: [],
			console: { lines: [] },
		});
		client.segments.set(
			0,
			[
				kf,
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'begin', component: 'fresh.txt', pipes: ['fresh.txt'], controlId: '=control/1', logSeq: 2, eventTime: BASE + 1 } }),
				JSON.stringify({ type: 'event', event: 'apaevt_flow', body: { id: 0, op: 'end', component: 'fresh.txt', pipes: ['fresh.txt'], controlId: '=control/1', logSeq: 3, eventTime: BASE + 2 } }),
			].join('\n') + '\n',
		);
		const { session } = open(client);

		await session.seek(BASE + 2);
		const traces = await session.getTraces(50);
		expect(traces.open).toEqual([]);
		expect(traces.closed).toHaveLength(1);
		expect(traces.closed[0]).toMatchObject({ beginSeq: 2, open: false, elapsed: 1 });
		session.closeEventStream();
	});

	it('keyframe-seeded traces close with elapsed from the trace begin, and none when only the enter is known', async () => {
		// Trace 1 begins at BASE and entered its component at BASE + 10; trace 2 is from an old keyframe (enter only)
		const kf = JSON.stringify({
			type: 'keyframe',
			ver: 2,
			status: {},
			openFrames: [
				{ id: 1, beginSeq: 1, beginTime: BASE, enterSeq: 2, enterTime: BASE + 10, doc: 'a' },
				{ id: 2, enterSeq: 3, enterTime: BASE + 10, doc: 'b' },
			],
			closedRecent: [],
			console: { lines: [] },
		});
		const runEnd = JSON.stringify({ type: 'event', event: 'apaevt_log_lifecycle', body: { action: 'run-end', logSeq: 4, eventTime: BASE + 20 } });
		const harness = (data: string, chapterEnd: number | null): HarnessClient => {
			const client = new HarnessClient();
			client.timeline = {
				chapters: [{ beginSeq: 1, beginTime: BASE, endTime: chapterEnd, outcome: 'ok' } as LogChaptersResult['chapters'][number]],
				segments: [{ id: 0, startTime: BASE, endTime: BASE + 20, seq: 1, chapterStart: true }],
				horizonSeq: 1,
				completed: true,
			};
			client.segments.set(0, data);
			return client;
		};

		// Closed by the chapter's end (getTraces)
		const atChapterEnd = open(harness(kf + '\n', BASE + 20)).session;
		await atChapterEnd.seek(BASE + 20);
		const first = await atChapterEnd.getTraces(50);
		expect(first.open).toEqual([]);
		const firstById = new Map(first.closed.map((entry) => [entry.id, entry]));
		expect(firstById.get(1)).toMatchObject({ beginSeq: 1, beginTime: BASE, elapsed: 20 });
		expect(firstById.get(2)?.elapsed).toBeUndefined();
		atChapterEnd.closeEventStream();

		// Closed by the run-end lifecycle event (foldTraces)
		const atRunEnd = open(harness(kf + '\n' + runEnd + '\n', null)).session;
		await atRunEnd.seek(BASE + 20);
		const second = await atRunEnd.getTraces(50);
		expect(second.open).toEqual([]);
		const secondById = new Map(second.closed.map((entry) => [entry.id, entry]));
		expect(secondById.get(1)).toMatchObject({ beginSeq: 1, beginTime: BASE, elapsed: 20 });
		expect(secondById.get(2)?.elapsed).toBeUndefined();
		atRunEnd.closeEventStream();
	});

	it('getChapters() rejects after closeEventStream() without sending RPCs', async () => {
		// Cold closed session: no chapters RPC sent
		const coldClient = recordedRun();
		const { session: cold } = open(coldClient);
		cold.closeEventStream();
		await expect(cold.getChapters()).rejects.toThrow('LogEventStream is closed');
		expect(coldClient.readLog).toEqual([]);

		// Warm closed session: cached timeline does not bypass closed guard
		const warmClient = recordedRun();
		const { session: warm } = open(warmClient);
		expect(await warm.getChapters()).toHaveLength(1);
		warm.closeEventStream();
		await expect(warm.getChapters()).rejects.toThrow('LogEventStream is closed');
		expect(warmClient.readLog).toEqual(['chapters']);

		// Close during an in-flight refresh: late reply does not populate timeline and call rejects
		const inflightClient = recordedRun();
		const release = inflightClient.stall();
		const { session: inflight } = open(inflightClient);
		const pending = inflight.getChapters();
		await Promise.resolve();
		inflight.closeEventStream();
		release();
		await expect(pending).rejects.toThrow('LogEventStream is closed');
		expect((inflight as unknown as { timeline: unknown }).timeline).toBeNull();
	});
});
