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
import { LogEventStream, flowCalls } from '../src/client/log-stream';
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

describe('flowCalls', () => {
	it("pairs an agent run's calls with their time and tokens", () => {
		// The same events and rows as test_flow_calls_pairs_an_agent_runs_calls_with_their_time_and_tokens
		const flow = (op: string, component: string, t: number, trace: Record<string, unknown> = {}, traceId = 'n.e.1') => ({
			type: 'event',
			event: 'apaevt_flow',
			body: { id: 3, traceId, op, component, eventTime: t, trace },
		});
		const ask = { lane: 'invoke', data: { param: { type: 'IInvokeLLM.Ask' } } };
		const tokens = { input: 100, output: 20 };
		const answered = { result: 'continue', data: { result: { tokens } } };
		const capped = { truncated: true };
		const cut = { __truncated: true };
		const events = [flow('enter', 'agent_1', 10.0, capped), flow('enter', 'llm_1', 10.5, ask), flow('enter', 'tool_1', 10.75, { lane: 'invoke' }), flow('enter', 'tool_1', 10.75, { lane: 'invoke' }), flow('leave', 'tool_1', 11.0, { result: 'continue' }), flow('leave', 'llm_1', 12.0, answered), flow('leave', 'tool_1', 12.5, { result: 'error', error: 'boom', data: cut }), flow('enter', 'llm_1', 13.0, ask), flow('leave', 'llm_1', 13.5, { result: 'continue' }, 'n.e.2'), flow('leave', 'agent_1', 14.0, { lane: 'questions', result: 'continue' })];
		const row = (component: string, lane: string, start: number, end: number | null = null, result: string | null = null, rest: Record<string, unknown> = {}) => ({
			pipe: 3,
			component,
			lane,
			type: null,
			start,
			end,
			seconds: end === null ? null : end - start,
			result,
			error: null,
			tokens: null,
			truncated: false,
			...rest,
		});

		expect(flowCalls(events)).toEqual([row('agent_1', 'questions', 10.0, 14.0, 'continue', { truncated: true }), row('llm_1', 'invoke', 10.5, 12.0, 'continue', { type: 'IInvokeLLM.Ask', tokens }), row('tool_1', 'invoke', 10.75, 12.5, 'error', { error: 'boom', truncated: true }), row('tool_1', 'invoke', 10.75, 11.0, 'continue'), row('llm_1', 'invoke', 13.0, null, null, { type: 'IInvokeLLM.Ask' })]);
	});
});
