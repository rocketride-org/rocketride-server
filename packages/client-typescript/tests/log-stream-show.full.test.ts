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
 * These are the cases whose verdict rides on real time: each lets the delivery loop run
 * on the real clock (settle(): 30 ms, or 1.3 s past a retry) and then expects it to have
 * delivered. They run under client-typescript:test-full; the ones that need no real time
 * are in log-stream-show.test.ts.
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

/** Let the delivery loop run (it yields to the event loop between reads). */
const settle = (ms = 30): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/** A live event of the dev stream, stamped now. */
function live(seq: number, extra: Record<string, unknown> = {}): Record<string, unknown> {
	return { project_id: 'myPipe', source: 'dropper_1', runKind: 'dev', eventTime: Date.now() / 1000, logSeq: seq, ...extra };
}

// =============================================================================
// THE ONE CALL
// =============================================================================

describe('LogEventStream.show', () => {
	it('delivers one snapshot of the position, then every later event in order', async () => {
		const { session, items, seqs, snapshots } = open(recordedRun());
		await session.show(BASE + 2.5, 0, (item) => items.push(item));
		await settle();

		// The snapshot comes first and is the state at the position: the status at seq 3
		expect(items[0].snapshot).toBeDefined();
		expect(snapshots()).toHaveLength(1);
		expect(items[0].snapshot!.position).toBeCloseTo(BASE + 2.5, 3);
		expect(items[0].snapshot!.status).toMatchObject({ completedCount: 1 });
		// Then only what came after it, in order, once each
		expect(seqs()).toEqual([4, 5, 6]);
		session.closeEventStream();
	});

	it('shows a stream that never logged: a null status, then the first run as it arrives', async () => {
		const client = new HarnessClient();
		const { session, items, seqs } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		expect(items).toHaveLength(1);
		expect(items[0].snapshot!.status).toBeNull();

		client.push('apaevt_task', live(1, { action: 'begin' }));
		client.push('apaevt_status_update', live(2, { completedCount: 0 }));
		expect(seqs()).toEqual([1, 2]);
		session.closeEventStream();
	});

	it('shows a position before the first run: a null status, then the whole run', async () => {
		const { session, items, seqs } = open(recordedRun());
		await session.show(BASE - 50, 0, (item) => items.push(item));
		await settle();
		expect(items[0].snapshot!.status).toBeNull();
		expect(seqs()).toEqual([1, 2, 3, 4, 5, 6]);
		session.closeEventStream();
	});

	it('goes live where a finished recording ends, so the next run is delivered', async () => {
		const client = recordedRun();
		const { session, items, seqs } = open(client);
		await session.show(BASE + 4.5, 0, (item) => items.push(item));
		await settle();
		expect(seqs()).toEqual([6]);

		// The next run starts: its events arrive on the connection
		client.push('apaevt_task', live(7, { action: 'begin' }));
		client.push('output', live(8, { output: 'second run\n' }));
		expect(seqs()).toEqual([6, 7, 8]);
		session.closeEventStream();
	});

	it('keeps trying while the server cannot be reached, and delivers nothing before the snapshot', async () => {
		const client = recordedRun();
		client.unreachable = true;
		const { session, items, seqs } = open(client);
		await session.show(BASE + 2.5, 0, (item) => items.push(item));
		// An arrival while the position is still unread is kept, not delivered
		client.push('output', live(7, { output: 'while offline\n' }));
		await settle();
		expect(items).toHaveLength(0);

		client.unreachable = false;
		await settle(1_300);
		expect(items[0].snapshot!.status).toMatchObject({ completedCount: 1 });
		expect(seqs()).toEqual([4, 5, 6, 7]);
		session.closeEventStream();
	});

	it('is replaced by a later show: the earlier callback hears nothing more', async () => {
		const client = recordedRun();
		const { session } = open(client);
		const first: LogShowItem[] = [];
		const second: LogShowItem[] = [];
		await session.show(BASE + 4.5, 0, (item) => first.push(item));
		await settle();
		const heardByFirst = first.length;

		await session.show(BASE - 50, 0, (item) => second.push(item));
		await settle();
		client.push('output', live(7, { output: 'after the re-show\n' }));

		expect(first).toHaveLength(heardByFirst);
		expect(second[0].snapshot!.status).toBeNull();
		expect(second.filter((item) => item.event).map((item) => item.event!.body.logSeq)).toEqual([1, 2, 3, 4, 5, 6, 7]);
		session.closeEventStream();
	});

	it('a superseded show never moves the position of the show that replaced it', async () => {
		const client = recordedRun();
		const { session } = open(client);
		const first: LogShowItem[] = [];
		const second: LogShowItem[] = [];

		// The first show is still reading its position when the second takes over
		const release = client.stall();
		const overtaken = session.show(BASE - 50, 0, (item) => first.push(item));
		await session.show(BASE + 4.5, 0, (item) => second.push(item));
		await settle();
		// The first show's read answers only now: it must not re-position the session
		release();
		await overtaken;
		await settle();

		// Still live at the second show's position: an arrival is delivered, nothing replays
		client.push('output', live(7, { output: 'after the late answer\n' }));
		expect(first).toHaveLength(0);
		expect(second.filter((item) => item.snapshot)).toHaveLength(1);
		expect(second.filter((item) => item.event).map((item) => item.event!.body.logSeq)).toEqual([6, 7]);
		session.closeEventStream();
	});

	it('a superseded play never takes the transport back from the show that replaced it', async () => {
		const client = recordedRun();
		const { session } = open(client);
		const played: number[] = [];
		const shown: LogShowItem[] = [];

		// The play is still reading its position when the show takes over
		const release = client.stall();
		const overtaken = session.play(BASE - 50, 0, (item) => played.push(item.event.body.logSeq));
		await session.show(BASE + 4.5, 0, (item) => shown.push(item));
		await settle();
		// The play's read answers only now: it must not start delivering
		release();
		await overtaken;
		await settle();

		client.push('output', live(7, { output: 'after the late answer\n' }));
		expect(played).toEqual([]);
		expect(shown.filter((item) => item.event).map((item) => item.event!.body.logSeq)).toEqual([6, 7]);
		session.closeEventStream();
	});

	it('a pause freezes the position: a show still reaching its own does not move it afterwards', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.seek(BASE + 2.5);

		// The show is still reading its position when the pause lands
		const release = client.stall();
		const pending = session.show('live', 0, (item) => items.push(item));
		session.pause();
		release();
		await pending;
		await settle();

		// Where the pause froze it, not pinned to now; and the show delivered nothing
		expect(session.position()).toBeCloseTo(BASE + 2.5, 3);
		client.push('output', live(7, { output: 'while paused\n' }));
		expect(items).toHaveLength(0);
		session.closeEventStream();
	});

	it('recovers from a read that fails after the snapshot, without a second snapshot', async () => {
		const client = recordedRun();
		const { session, items, seqs, snapshots } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			// The connection drops right after the snapshot is delivered
			if (item.snapshot) client.unreachable = true;
		});
		await settle();
		// What was already read is still delivered
		expect(seqs()).toEqual([1, 2, 3, 4, 5, 6]);

		// The run keeps writing, and the connection comes back
		client.segments.set(0, client.segments.get(0)! + line('output', 7, 6, { output: 'after the drop\n' }) + '\n');
		client.unreachable = false;
		await settle(1_300);
		expect(seqs()).toEqual([1, 2, 3, 4, 5, 6, 7]);
		expect(snapshots()).toHaveLength(1);
		session.closeEventStream();
	});

	it('stops at pause(), resumes with play(), and ends at closeEventStream()', async () => {
		const client = recordedRun();
		const { session, items, seqs } = open(client);
		await session.show(BASE + 4.5, 0, (item) => items.push(item));
		await settle();

		session.pause();
		client.push('output', live(7, { output: 'while paused\n' }));
		expect(seqs()).toEqual([6]);

		// A positionless play() resumes the shown stream where it stopped
		await session.play(undefined, 0, (item) => items.push(item));
		await settle();
		expect(seqs()).toEqual([6, 7]);
		client.push('output', live(8, { output: 'live again\n' }));
		expect(seqs()).toEqual([6, 7, 8]);

		session.closeEventStream();
		expect(client.listeners.size).toBe(0);
		client.push('output', live(9, { output: 'after close\n' }));
		expect(seqs()).toEqual([6, 7, 8]);
	});
});

// =============================================================================
// play() KEEPS ITS CONTRACT
// =============================================================================

describe('LogEventStream.play', () => {
	it('still pauses where a finished recording ends', async () => {
		const client = recordedRun();
		const session = new LogEventStream(client as unknown as RocketRideClient, STREAM);
		const got: number[] = [];
		await session.play(BASE - 50, 0, (item) => got.push(item.event.body.logSeq));
		await settle();
		expect(got).toEqual([1, 2, 3, 4, 5, 6]);

		client.push('output', live(7, { output: 'a later run\n' }));
		expect(got).toEqual([1, 2, 3, 4, 5, 6]);
		session.closeEventStream();
	});
});

// =============================================================================
// OWNERSHIP: THE LAST TRANSPORT CALL WINS (the matrix in the class comment)
// =============================================================================

describe('LogEventStream transport ownership', () => {
	const seqsOf = (items: LogShowItem[]): number[] => items.filter((item) => item.event).map((item) => item.event!.body.logSeq);

	// ---- a positioning still reading, and the call that lands meanwhile ----

	it('a seek supersedes a show still reaching its position', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		const release = client.stall();
		const overtaken = session.show(BASE - 50, 0, (item) => items.push(item));
		await session.seek(BASE + 2.5);
		release();
		await overtaken;
		await settle();
		expect(items).toHaveLength(0);
		expect(session.position()).toBeCloseTo(BASE + 2.5, 3);
		session.closeEventStream();
	});

	it('a positionless play() supersedes a play(pos) still reaching its position: nothing replays', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE + 4.5, 0, (item) => items.push(item));
		await settle();

		const release = client.stall();
		const rewound: number[] = [];
		const overtaken = session.play(BASE - 50, 0, (item) => rewound.push(item.event.body.logSeq));
		const resumed: number[] = [];
		await session.play(undefined, 0, (item) => resumed.push(item.event.body.logSeq));
		await settle();
		// The rewinding play's read answers only now: the position must stay where the resume found it
		release();
		await overtaken;
		await settle();

		client.push('output', live(7, { output: 'after the late answer\n' }));
		expect(rewound).toEqual([]);
		expect(resumed).toEqual([7]);
		expect(seqsOf(items)).toEqual([6]);
		session.closeEventStream();
	});

	it('a pause supersedes a play(pos) still reaching its position', async () => {
		const client = recordedRun();
		const { session } = open(client);
		await session.seek(BASE + 2.5);
		const release = client.stall();
		const played: number[] = [];
		const pending = session.play(BASE - 50, 0, (item) => played.push(item.event.body.logSeq));
		session.pause();
		release();
		await pending;
		await settle();
		expect(played).toEqual([]);
		expect(session.position()).toBeCloseTo(BASE + 2.5, 3);
		session.closeEventStream();
	});

	it('a close supersedes a show still reaching its position', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		const release = client.stall();
		const pending = session.show(BASE - 50, 0, (item) => items.push(item));
		session.closeEventStream();
		release();
		await pending;
		await settle();
		expect(items).toHaveLength(0);
	});

	// ---- a show past its position: the snapshot handler, and a pending retry ----

	it('a show replaced from its own snapshot handler delivers no events, whichever call replaces it', async () => {
		const replacements: Record<string, (session: LogEventStream) => void> = {
			'seek(pos)': (session) => void session.seek(BASE + 2.5),
			'show(pos)': (session) => void session.show(BASE + 4.5, 0, () => undefined),
			'play(pos)': (session) => void session.play(BASE + 4.5, 0, () => undefined),
			'play()': (session) => void session.play(undefined, 0, () => undefined),
			'pause()': (session) => session.pause(),
			close: (session) => session.closeEventStream(),
		};
		for (const [name, replace] of Object.entries(replacements)) {
			const { session, items } = open(recordedRun());
			await session.show(BASE - 50, 0, (item) => {
				items.push(item);
				if (item.snapshot) replace(session);
			});
			await settle();
			// Only the snapshot reached the show's own callback
			expect([name, items.length, seqsOf(items)]).toEqual([name, 1, []]);
			if (name !== 'close') session.closeEventStream();
		}
	});

	it('a pause cancels the retry of a show that could not reach the server', async () => {
		const client = recordedRun();
		client.unreachable = true;
		const { session, items } = open(client);
		await session.show(BASE + 2.5, 0, (item) => items.push(item));
		session.pause();
		client.unreachable = false;
		const reads = client.reads;
		await settle(1_300);
		expect(items).toHaveLength(0);
		// Cancelled, not merely silenced: the retry asked the server nothing
		expect(client.reads).toBe(reads);
		session.closeEventStream();
	});

	it('a later show replaces the retry of a show that could not reach the server', async () => {
		const client = recordedRun();
		client.unreachable = true;
		const { session } = open(client);
		const first: LogShowItem[] = [];
		const second: LogShowItem[] = [];
		await session.show(BASE + 2.5, 0, (item) => first.push(item));
		client.unreachable = false;
		await session.show(BASE + 4.5, 0, (item) => second.push(item));
		// The second show has made its own reads and gone live
		await settle();
		const reads = client.reads;
		await settle(1_300);
		expect(first).toHaveLength(0);
		expect(second.filter((item) => item.snapshot)).toHaveLength(1);
		expect(seqsOf(second)).toEqual([6]);
		// The first show's retry never fired: nothing was read in its window
		expect(client.reads).toBe(reads);
		session.closeEventStream();
	});

	it('every other call cancels that retry too: seek, play(pos), play() and close', async () => {
		const replacements: Record<string, (session: LogEventStream) => void> = {
			'seek(pos)': (session) => void session.seek(BASE + 4.5),
			'play(pos)': (session) => void session.play(BASE + 4.5, 0, () => undefined),
			'play()': (session) => void session.play(undefined, 0, () => undefined),
			close: (session) => session.closeEventStream(),
		};
		const shown: Array<{ name: string; client: HarnessClient; session: LogEventStream; items: LogShowItem[]; reads: number }> = [];
		for (const [name, replace] of Object.entries(replacements)) {
			const client = recordedRun();
			client.unreachable = true;
			const { session, items } = open(client);
			await session.show(BASE + 2.5, 0, (item) => items.push(item));
			// The server answers again, and another call takes the transport before the retry fires
			client.unreachable = false;
			replace(session);
			shown.push({ name, client, session, items, reads: 0 });
		}
		// Each replacement has made its own reads; the retry window follows
		await settle();
		for (const entry of shown) entry.reads = entry.client.reads;
		await settle(1_300);
		for (const { name, client, session, items, reads } of shown) {
			// Nothing reached the show's callback, and its retry asked the server nothing
			expect([name, items.length, client.reads - reads]).toEqual([name, 0, 0]);
			if (name !== 'close') session.closeEventStream();
		}
	});

	// ---- a delivery under way, and the call that lands on it ----

	it('a later show replaces a delivery whose read is being retried', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			if (item.snapshot) client.unreachable = true;
		});
		await settle();
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);

		// The read is waiting to be made again when a new show takes over
		client.segments.set(0, client.segments.get(0)! + line('output', 7, 6, { output: 'after the drop\n' }) + '\n');
		client.unreachable = false;
		const second: LogShowItem[] = [];
		await session.show(BASE + 4.5, 0, (item) => second.push(item));
		await settle(1_300);
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);
		expect(second.filter((item) => item.snapshot)).toHaveLength(1);
		expect(seqsOf(second)).toEqual([6, 7]);
		session.closeEventStream();
	});

	it("a play(pos) that replaces a live show stops it at once: an arrival during the wait is the play's", async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		const release = client.stall();
		const played: number[] = [];
		const pending = session.play(BASE + 2.5, 0, (item) => played.push(item.event.body.logSeq));
		// The play is still reading its position: the arrival must not reach the show it replaced
		client.push('output', live(7, { output: 'during the wait\n' }));
		expect(seqsOf(items)).toEqual([]);
		release();
		await pending;
		await settle();
		expect(seqsOf(items)).toEqual([]);
		expect(played).toEqual([4, 5, 6, 7]);
		session.closeEventStream();
	});

	it('a seek stops delivery until the next play()', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		await session.seek('live');
		client.push('output', live(7, { output: 'after the seek\n' }));
		expect(seqsOf(items)).toEqual([]);

		// The next play() delivers what arrived meanwhile, then follows live
		const resumed: number[] = [];
		await session.play(undefined, 0, (item) => resumed.push(item.event.body.logSeq));
		await settle();
		expect(resumed).toEqual([7]);
		client.push('output', live(8, { output: 'live again\n' }));
		expect(resumed).toEqual([7, 8]);
		expect(seqsOf(items)).toEqual([]);
		session.closeEventStream();
	});

	it('a positionless play() on a live show hands delivery to the new callback', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE + 4.5, 0, (item) => items.push(item));
		await settle();

		const resumed: number[] = [];
		await session.play(undefined, 0, (item) => resumed.push(item.event.body.logSeq));
		await settle();
		client.push('output', live(7, { output: 'to the new callback\n' }));
		expect(resumed).toEqual([7]);
		expect(seqsOf(items)).toEqual([6]);
		session.closeEventStream();
	});

	it('a pause cancels the retry of a read that failed mid-delivery', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			if (item.snapshot) client.unreachable = true;
		});
		await settle();
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);

		session.pause();
		client.segments.set(0, client.segments.get(0)! + line('output', 7, 6, { output: 'after the drop\n' }) + '\n');
		client.unreachable = false;
		const reads = client.reads;
		await settle(1_300);
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);
		// The read's retry was cancelled with the delivery: nothing was asked again
		expect(client.reads).toBe(reads);
		session.closeEventStream();
	});

	// ---- a pause from the snapshot handler, and two catalog answers out of order ----

	it('a show paused from its own snapshot handler is still a shown stream: the play() that resumes it goes live', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			if (item.snapshot) session.pause();
		});
		await settle();
		expect(seqsOf(items)).toEqual([]);

		// The resume delivers the recording and, where it ends, follows the next run
		const resumed: number[] = [];
		await session.play(undefined, 0, (item) => resumed.push(item.event.body.logSeq));
		await settle();
		expect(resumed).toEqual([1, 2, 3, 4, 5, 6]);
		client.push('output', live(7, { output: 'the next run\n' }));
		expect(resumed).toEqual([1, 2, 3, 4, 5, 6, 7]);
		session.closeEventStream();
	});
});

// =============================================================================
// LIVE ARRIVALS: DIRECT ONLY WHEN THE LOOP HAS NOTHING LEFT TO DELIVER
// =============================================================================

describe('LogEventStream live arrivals', () => {
	const seqsOf = (items: LogShowItem[]): number[] => items.filter((item) => item.event).map((item) => item.event!.body.logSeq);
	/** One more recorded line the wire never carried: only a disk read finds it. */
	const recordMore = (client: HarnessClient, seq: number): void => {
		client.segments.set(0, client.segments.get(0)! + line('output', seq, seq - 1, { output: `disk only ${seq}\n` }) + '\n');
	};

	it('an arrival while a failed read waits to be made again is delivered after what the disk holds', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => {
			items.push(item);
			// The connection drops right after the snapshot, with seq 7 recorded but never sent
			if (item.snapshot) {
				recordMore(client, 7);
				client.unreachable = true;
			}
		});
		await settle();
		// The read failed and waits; an arrival lands meanwhile: it is kept, 7 comes first
		client.push('output', live(8, { output: 'during the retry wait\n' }));
		expect(seqsOf(items)).toEqual([]);

		client.unreachable = false;
		await settle(1_300);
		expect(seqsOf(items)).toEqual([7, 8]);
		// Caught up: the next arrival is delivered as it lands
		client.push('output', live(9, { output: 'live\n' }));
		expect(seqsOf(items)).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('an arrival between a play() and its first read is delivered after what was kept', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		// A seek stops delivery: 7 is kept
		await session.seek('live');
		client.push('output', live(7, { output: 'kept by the seek\n' }));

		// The resume has started its loop, which has read nothing yet, when 8 lands
		const resumed: number[] = [];
		const started = session.play(undefined, 0, (item) => resumed.push(item.event.body.logSeq));
		client.push('output', live(8, { output: 'before the first read\n' }));
		await started;
		await settle();
		expect(resumed).toEqual([7, 8]);
		client.push('output', live(9, { output: 'live\n' }));
		expect(resumed).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('an arrival during a positioning read is delivered after the recording', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		// A rewinding show is still reading its position when 7 lands
		const release = client.stall();
		const rewound: LogShowItem[] = [];
		const pending = session.show(BASE + 2.5, 0, (item) => rewound.push(item));
		client.push('output', live(7, { output: 'during the positioning\n' }));
		expect(seqsOf(rewound)).toEqual([]);
		release();
		await pending;
		await settle();
		expect(seqsOf(rewound)).toEqual([4, 5, 6, 7]);
		expect(seqsOf(items)).toEqual([]);
		client.push('output', live(8, { output: 'live\n' }));
		expect(seqsOf(rewound)).toEqual([4, 5, 6, 7, 8]);
		session.closeEventStream();
	});

	it('an arrival during the history walk is delivered after what the disk holds', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		let release: () => void = () => undefined;
		await session.show('live', 0, (item) => {
			items.push(item);
			// Seq 7 is recorded but never sent, and the walk's read of it is slow
			if (item.snapshot) {
				recordMore(client, 7);
				release = client.stall();
			}
		});
		// The walk is still reading the disk when 8 lands
		client.push('output', live(8, { output: 'during the walk\n' }));
		expect(seqsOf(items)).toEqual([]);
		release();
		await settle();
		expect(seqsOf(items)).toEqual([7, 8]);
		session.closeEventStream();
	});

	it('an arrival during a rewound walk waits its turn behind the whole recording', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		let release: () => void = () => undefined;
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			if (item.snapshot) release = client.stall();
		});
		client.push('output', live(7, { output: 'during the walk\n' }));
		// The recording is delivered from what was read; the arrival waits for the slow read
		expect(seqsOf(items)).not.toContain(7);
		release();
		await settle();
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6, 7]);
		session.closeEventStream();
	});
});

// =============================================================================
// WHICH OF THE CONNECTION'S EVENTS ARE THIS STREAM'S
// =============================================================================

describe('LogEventStream live events', () => {
	/** Show a never-logged stream live and return what it takes of the pushed bodies. */
	async function taken(stream: LogStreamRef, bodies: Array<Record<string, unknown>>): Promise<number[]> {
		const client = new HarnessClient();
		const { session, items, seqs } = open(client, stream);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		for (const body of bodies) client.push('output', body);
		// The seqs this stream takes are not consecutive (the others' were
		// refused), so the session reads the disk before it crosses the gaps
		await settle();
		const result = seqs();
		session.closeEventStream();
		return result;
	}

	it("takes its own project and source's dev events, and nothing else's", async () => {
		const seqs = await taken(STREAM, [
			live(1),
			live(2, { project_id: 'otherPipe' }),
			live(3, { source: 'chat_1' }),
			live(4, { runKind: 'deploy', audience: '=team/t1' }),
			live(5, { version: 3, pinned: true }),
			{ project_id: 'myPipe', source: 'dropper_1', runKind: 'dev' },
			live(6),
		]);
		// The unstamped body (no eventTime/logSeq) is not a continuum event
		expect(seqs).toEqual([1, 6]);
	});

	it("a team stream takes that audience's deploy events only", async () => {
		const seqs = await taken({ ...STREAM, teamId: '=team/t1' }, [
			live(1),
			live(2, { runKind: 'deploy', audience: '=team/t1' }),
			live(3, { runKind: 'deploy', audience: '=team/t2' }),
			live(4, { runKind: 'deploy', audience: '=team/t1' }),
		]);
		expect(seqs).toEqual([2, 4]);
	});

	it("a team stream named by its bare team id takes that team's deploy events", async () => {
		const seqs = await taken({ ...STREAM, teamId: 't1' }, [
			live(1),
			live(2, { runKind: 'deploy', audience: '=team/t1' }),
			live(3, { runKind: 'deploy', audience: '=team/t2' }),
			live(4, { runKind: 'deploy', audience: '=user/u1' }),
			live(5, { runKind: 'deploy', audience: '=team/t1' }),
		]);
		expect(seqs).toEqual([2, 5]);
	});

	it("a personal deploy stream takes the caller's own deploy events, never a team's or an org's", async () => {
		const seqs = await taken({ ...STREAM, runKind: 'deploy' }, [
			live(1, { runKind: 'deploy', audience: '=user/u1' }),
			live(2, { runKind: 'deploy', audience: '=team/t1' }),
			live(3, { runKind: 'deploy', audience: '=org/o1' }),
			live(4),
			live(5, { runKind: 'deploy', audience: '=user/u1' }),
		]);
		expect(seqs).toEqual([1, 5]);
	});

	it("a pinned stream takes its version's pinned run only", async () => {
		const seqs = await taken({ ...STREAM, teamId: '=team/t1', version: 3 }, [
			live(1, { runKind: 'deploy', audience: '=team/t1', version: 3, pinned: true }),
			live(2, { runKind: 'deploy', audience: '=team/t1', version: 3 }),
			live(3, { runKind: 'deploy', audience: '=team/t1', version: 4, pinned: true }),
			live(4, { runKind: 'deploy', audience: '=team/t1', version: 3, pinned: true }),
		]);
		expect(seqs).toEqual([1, 4]);
	});

	it('a host feed of the same events (ingestLive) delivers nothing twice', async () => {
		const client = new HarnessClient();
		const { session, items, seqs } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		const body = live(1);
		client.push('output', body);
		session.ingestLive({ type: 'event', event: 'output', body: body as never });
		expect(seqs()).toEqual([1]);
		session.closeEventStream();
	});

	it("a host feed is tested as the client's is: another continuum's event of the same project and source is refused", async () => {
		const client = new HarnessClient();
		const { session, items, seqs } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		// A team's deploy event, fed in by the host: its seq is far ahead of this dev stream's
		session.ingestLive({ type: 'event', event: 'output', body: live(5, { runKind: 'deploy', audience: '=team/t1' }) as never });
		session.ingestLive({ type: 'event', event: 'output', body: live(6, { version: 3, pinned: true }) as never });
		// The stream's own event: it must not read as a duplicate of the refused ones
		session.ingestLive({ type: 'event', event: 'output', body: live(1) as never });
		// A host's feed is the stream's own: a body that names no stream is taken
		session.ingestLive({ type: 'event', event: 'output', body: { eventTime: Date.now() / 1000, logSeq: 2 } as never });
		expect(seqs()).toEqual([1, 2]);
		session.closeEventStream();
	});

	it("a pinned stream refuses, on the client's feed, a body that names no version: it is another run's (R402)", async () => {
		const refused = await taken({ ...STREAM, teamId: '=team/t1', version: 3 }, [
			live(1, { runKind: 'deploy', audience: '=team/t1', rung: 'spec' }),
			live(2, { runKind: 'deploy', audience: '=team/t1', rung: 'team', version: 3, pinned: true }),
		]);
		expect(refused).toEqual([2]);
	});

	it('a server that predates the stamps sends no rung and no version: a pinned stream takes its events, the monitor scope decides', async () => {
		const old = await taken({ ...STREAM, teamId: '=team/t1', version: 3 }, [live(1, { runKind: 'deploy', audience: '=team/t1' })]);
		expect(old).toEqual([1]);
	});

	it("a host's feed is the stream's own: a pinned stream takes an unversioned body from it", async () => {
		const client = new HarnessClient();
		const session = new LogEventStream(client as unknown as RocketRideClient, { ...STREAM, teamId: '=team/t1', version: 3 });
		const items: LogShowItem[] = [];
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		session.ingestLive({ type: 'event', event: 'output', body: live(1, { runKind: 'deploy' }) } as never);
		expect(items.filter((item) => item.event).map((item) => item.event!.body.logSeq)).toEqual([1]);
		session.closeEventStream();
	});

	it('a stamp sent as null reads as absent: a pinned stream refuses a null version as it refuses none, and a null project_id falls back to projectId', async () => {
		const pinned = await taken({ ...STREAM, teamId: '=team/t1', version: 3 }, [live(1, { runKind: 'deploy', audience: '=team/t1', rung: 'spec', version: null })]);
		expect(pinned).toEqual([]);
		const fallback = await taken(STREAM, [live(1, { project_id: null, projectId: 'myPipe' }), live(2, { project_id: null, projectId: 'otherPipe' })]);
		expect(fallback).toEqual([1]);
	});
});

// =============================================================================
// DISK FIRST: THE CATALOG'S ORDER, AND THE WIRE NEVER TRUSTED TO BE COMPLETE
// =============================================================================

describe('LogEventStream disk first', () => {
	const seqsOf = (items: LogShowItem[]): number[] => items.filter((item) => item.event).map((item) => item.event!.body.logSeq);
	const KEYFRAME = JSON.stringify({ type: 'keyframe', ver: 2, status: {}, byPipe: {}, openFrames: [], closedRecent: [], console: { lines: [], truncated: false } });
	/** One more recorded line the wire never carried. */
	const recordMore = (client: HarnessClient, seq: number): void => {
		client.segments.set(0, client.segments.get(0)! + line('output', seq, seq - 1, { output: `disk only ${seq}\n` }) + '\n');
	};

	/** A test that takes the fake clock gives it back, passed or failed. */
	afterEach(() => {
		jest.useRealTimers();
	});

	/** A finished run recorded over THREE segments: seq 1..3, 4..6 and 7..9, one event a second. */
	function threeSegments(): HarnessClient {
		const client = new HarnessClient();
		const spans: LogChaptersResult['segments'] = [];
		for (let seg = 0; seg < 3; seg++) {
			const first = seg * 3 + 1;
			const lines = [0, 1, 2].map((i) => line('output', first + i, first + i - 1, { output: `line ${first + i}\n` }));
			client.segments.set(seg, [KEYFRAME, ...lines].join('\n') + '\n');
			spans.push({ id: seg, seq: first, startTime: BASE + first - 1, endTime: BASE + first + 1, chapterStart: seg === 0 });
		}
		client.timeline = { chapters: [{ beginTime: BASE, beginSeq: 1, endTime: BASE + 8, outcome: 'ok' }] as LogChaptersResult['chapters'], segments: spans, horizonSeq: 0, completed: true };
		return client;
	}

	// ---- the catalog decides the order, never the cache ----

	it('a session shown live and then an earlier position delivers every segment between: the cache has a hole, the walk has none', async () => {
		const client = threeSegments();
		const { session } = open(client);
		// What the panes do on load: the live edge first (the newest segment is cached)
		await session.show('live', 0, () => undefined);
		await settle();
		// Then the user scrubs back into the FIRST segment, on the same session
		const scrubbed: LogShowItem[] = [];
		await session.show(BASE + 0.5, 0, (item) => scrubbed.push(item));
		await settle();
		expect(seqsOf(scrubbed)).toEqual([2, 3, 4, 5, 6, 7, 8, 9]);
		session.closeEventStream();
	});

	it('a cached copy of a segment that was still being written is read again where it ends', async () => {
		const client = threeSegments();
		// The session reads the middle segment while it holds only its first event
		const whole = client.segments.get(1)!;
		client.segments.set(1, whole.split('\n').slice(0, 2).join('\n') + '\n');
		client.timeline.segments = client.timeline.segments.slice(0, 2);
		const { session, items } = open(client);
		await session.show(BASE + 3.5, 0, (item) => items.push(item));
		await settle();
		expect(seqsOf(items)).toEqual([]);

		// It is written out and sealed, and a third segment follows
		client.segments.set(1, whole);
		client.timeline = threeSegments().timeline;
		const again: LogShowItem[] = [];
		await session.show(BASE + 3.5, 0, (item) => again.push(item));
		await settle();
		expect(seqsOf(again)).toEqual([5, 6, 7, 8, 9]);
		session.closeEventStream();
	});

	it('a position in a segment that holds nothing before it replays no earlier segment', async () => {
		const client = recordedRun();
		// The segment just rolled: the new one holds its keyframe and nothing else yet
		client.segments.set(1, KEYFRAME + '\n');
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 50, endTime: BASE + 50, chapterStart: false });
		const { session, items } = open(client);
		// The first segment is in the session's hands from an earlier look at it
		await session.show(BASE + 2.5, 0, () => undefined);
		await settle();
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		// Nothing of the first segment is "later" than now
		expect(seqsOf(items)).toEqual([]);
		client.push('output', live(7, { output: 'the next event\n' }));
		expect(seqsOf(items)).toEqual([7]);
		session.closeEventStream();
	});

	// ---- the wire is never trusted to be complete ----

	it('a gap in the arrivals sends a live stream back to the disk: what the wire skipped is delivered first', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		// The connection missed 7 and 8 (they are on disk); 9 arrives
		recordMore(client, 7);
		recordMore(client, 8);
		client.push('output', live(9, { output: 'after the gap\n' }));
		// Not delivered across the gap
		expect(seqsOf(items)).toEqual([]);
		await settle();
		expect(seqsOf(items)).toEqual([7, 8, 9]);
		// Caught up: the very next arrival is delivered as it lands
		client.push('output', live(10, { output: 'live again\n' }));
		expect(seqsOf(items)).toEqual([7, 8, 9, 10]);
		session.closeEventStream();
	});

	it('an arrival during that catch-up waits in the bucket and is delivered in order', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		recordMore(client, 7);
		recordMore(client, 8);
		// The catch-up's disk read is slow
		const release = client.stall();
		client.push('output', live(9, { output: 'after the gap\n' }));
		await settle();
		client.push('output', live(10, { output: 'during the catch-up\n' }));
		expect(seqsOf(items)).toEqual([]);
		release();
		await settle();
		expect(seqsOf(items)).toEqual([7, 8, 9, 10]);
		session.closeEventStream();
	});

	it('a gap the disk does not fill either is crossed, once the disk was read after the arrival', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		// What the disk was asked between the arrival and its delivery
		let mark = 0;
		let asked: string[] = [];
		await session.show('live', 0, (item) => {
			if (item.event) asked = client.readLog.slice(mark);
			items.push(item);
		});
		await settle();
		mark = client.readLog.length;
		// Seq 7 was given to an event sent to no one: neither the wire nor the disk has it
		client.push('output', live(8, { output: 'past a seq nobody holds\n' }));
		expect(seqsOf(items)).toEqual([]);
		await settle();
		expect(seqsOf(items)).toEqual([8]);
		// The last segment and the catalog, each read once AFTER the arrival, and only then was the gap crossed
		// (As a set: a catalog that outlived its lifetime meanwhile adds a read of it, not a different kind)
		expect([...new Set(asked)].sort()).toEqual(['chapters', 'segment 0']);
		// Crossed, and live again: the very next arrival is delivered as it lands
		client.push('output', live(9, { output: 'live again\n' }));
		expect(seqsOf(items)).toEqual([8, 9]);
		session.closeEventStream();
	});

	it('a connection that comes back reads the disk without waiting for an arrival to reveal the gap', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		// The run's last events were recorded while the connection was down; nothing more will arrive
		recordMore(client, 7);
		recordMore(client, 8);
		client.reconnect();
		await settle();
		expect(seqsOf(items)).toEqual([7, 8]);
		session.closeEventStream();
	});

	it('a live stream played at a speed above 0 delivers a catch-up at once, however long it sat idle', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 1, (item) => items.push(item));
		await settle();
		// The stream sits at the live edge with nothing arriving
		await settle(600);
		// Then 8 arrives across a gap (7 is on disk)
		recordMore(client, 7);
		client.push('output', live(8, { output: 'after a quiet spell\n' }));
		await settle(150);
		// The playback clock of a live stream is now: the event is not held back by the time the stream sat idle
		expect(seqsOf(items)).toEqual([7, 8]);
		session.closeEventStream();
	});

	it('a catalog stored while the loop walks is walked too: a gap is never crossed on a catalog the walk did not use', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		// The recording rolled: 7, 8 and 9 are recorded in a NEW segment, which
		// the catalog the session holds does not list yet (an event is
		// recorded before it is sent, so 9 is on disk before it arrives)
		client.segments.set(1, [KEYFRAME, ...[7, 8, 9].map((seq) => line('output', seq, seq - 1, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 6, endTime: BASE + 8, chapterStart: false });
		// 9 arrives across a gap, and the catch-up's read of the OLD last segment is slow
		const release = client.stall();
		client.push('output', live(9, { output: 'after the gap\n' }));
		await settle();
		// While the walk waits, another reader of this session (a bucket split
		// does this) stores the catalog that lists the new segment, asked
		// after the arrival
		await (session as unknown as { refreshTimeline(force: boolean): Promise<void> }).refreshTimeline(true);
		release();
		await settle();
		// The walk that was under way never saw the new segment; it is not taken as proof that nothing lies before 9
		expect(seqsOf(items)).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('a reconnect that lands while the loop is walking is not lost: the segment that opened meanwhile is read', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();

		// 8 arrives across a gap (7 and 8 are on disk), and the catch-up's read is slow
		recordMore(client, 7);
		recordMore(client, 8);
		const release = client.stall();
		client.push('output', live(8, { output: 'after the gap\n' }));
		await settle();
		// While the loop waits the connection drops and comes back. Meanwhile
		// the recording rolled, and 9 and 10 were recorded in a new segment
		// and sent to no one
		client.segments.set(1, [KEYFRAME, ...[9, 10].map((seq) => line('output', seq, seq - 1, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		client.timeline.segments.push({ id: 1, seq: 9, startTime: BASE + 8, endTime: BASE + 9, chapterStart: false });
		client.reconnect();
		release();
		await settle();
		// No arrival will ever reveal 9 and 10: the loop under way reads the catalog again before it hands over
		expect(seqsOf(items)).toEqual([7, 8, 9, 10]);
		session.closeEventStream();
	});

	it('a read already in flight is not taken for a read of a segment that was sealed after it was asked', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		const internals = session as unknown as { cache: Map<number, unknown>; extendSegment(seg: unknown): Promise<void> };

		// Another reader of the session asks for the last segment, and the answer is slow
		const release = client.stall();
		const other = internals.extendSegment(internals.cache.get(0));
		// Then 7 is recorded in it, it is sealed, and the next segment opens at 8
		recordMore(client, 7);
		client.segments.set(1, [KEYFRAME, ...[8, 9].map((seq) => line('output', seq, seq - 1, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		client.timeline.segments.push({ id: 1, seq: 8, startTime: BASE + 7, endTime: BASE + 8, chapterStart: false });
		// The connection comes back: the loop reads the new catalog and walks, while that read is still out
		client.reconnect();
		await settle();
		release();
		await other;
		await settle();
		// The slow read was asked before 7 was written: the walk reads the segment itself before it passes it
		expect(seqsOf(items)).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('an empty answer for the last segment has a time too: one asked before the arrival does not prove the gap empty', async () => {
		const client = recordedRun();
		// The recording rolled: a second segment is listed, and nothing is written to it yet
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 6, endTime: BASE + 6, chapterStart: false });
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		session.pause();
		const internals = session as unknown as { ensureSegment(id: number): Promise<unknown>; refreshTimeline(force: boolean): Promise<void> };

		// Another reader asks for that segment while it is still empty, and the answer is slow
		const release = client.stall();
		const other = internals.ensureSegment(1);
		// 7, 8 and 9 are recorded; only 9 reaches this connection
		client.segments.set(1, [KEYFRAME, ...[7, 8, 9].map((seq) => line('output', seq, seq - 1, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		client.push('output', live(9, { output: 'after the gap\n' }));
		// The catalog is read after the arrival, and the stream resumes while the slow answer is still out
		await internals.refreshTimeline(true);
		const resumed: LogShowItem[] = [];
		void session.play(undefined, 0, (item) => resumed.push(item as LogShowItem));
		await settle();
		release();
		await other;
		await settle();
		expect(seqsOf(resumed)).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('a loop closed while it awaited a read asks the server for nothing more', async () => {
		const client = recordedRun();
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		// The connection comes back: the loop reads the catalog again, and the answer is slow
		const release = client.stall();
		client.reconnect();
		await settle();
		session.closeEventStream();
		const asked = client.readLog.length;
		release();
		await settle();
		expect(client.readLog.length).toBe(asked);
	});

	it('a catalog answer that was on its way when the connection came back does not undo the reconnect', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		const internals = session as unknown as { refreshTimeline(force: boolean): Promise<void> };

		// 8 arrives across a gap (7 and 8 are on disk), and the catch-up's read of the segment is slow
		recordMore(client, 7);
		recordMore(client, 8);
		const releaseSegment = client.stall();
		client.push('output', live(8, { output: 'after the gap\n' }));
		await settle();
		// Another reader asks for the catalog, and that answer is slow too: it is the catalog as it is NOW
		const releaseCatalog = client.stall();
		const other = internals.refreshTimeline(true);
		// The connection drops and comes back. Meanwhile the recording rolled:
		// 9 and 10 were recorded in a new segment and sent to no one
		client.segments.set(1, [KEYFRAME, ...[9, 10].map((seq) => line('output', seq, seq - 1, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		client.timeline.segments.push({ id: 1, seq: 9, startTime: BASE + 8, endTime: BASE + 9, chapterStart: false });
		client.reconnect();
		// The old catalog arrives AFTER the reconnect, then the segment
		releaseCatalog();
		await other;
		releaseSegment();
		await settle();
		// It was asked before the reconnect: stored, but not taken for a fresh one
		expect(seqsOf(items)).toEqual([7, 8, 9, 10]);
		session.closeEventStream();
	});

	it('an empty answer for a span that is no longer the last is asked again before the walk passes it', async () => {
		const client = recordedRun();
		// The recording rolled: a second segment is listed, and nothing is written to it yet
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 6, endTime: BASE + 6, chapterStart: false });
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		session.pause();
		const internals = session as unknown as { ensureSegment(id: number): Promise<unknown>; refreshTimeline(force: boolean): Promise<void> };

		// Another reader asks for that segment while it is still empty, and the answer is slow
		const release = client.stall();
		const other = internals.ensureSegment(1);
		// 7 is recorded in it, it is sealed, and a third segment opens with 8 and 9
		client.segments.set(1, [KEYFRAME, line('output', 7, 6, { output: 'in the second segment\n' })].join('\n') + '\n');
		client.segments.set(2, [KEYFRAME, ...[8, 9].map((seq) => line('output', seq, seq - 1, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		client.timeline.segments.push({ id: 2, seq: 8, startTime: BASE + 7, endTime: BASE + 8, chapterStart: false });
		// The session reads the catalog that lists the third segment, and the stream resumes while the slow answer is still out
		await internals.refreshTimeline(true);
		const resumed: LogShowItem[] = [];
		void session.play(undefined, 0, (item) => resumed.push(item as LogShowItem));
		await settle();
		release();
		await other;
		await settle();
		// "Nothing there" was asked before 7 was written: the walk asks again before it goes on to the third segment
		expect(seqsOf(resumed)).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('a position is read from the span that covers it when the read ends: a catalog stored meanwhile sends it round again', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		const internals = session as unknown as { refreshTimeline(force: boolean): Promise<void> };
		// The seek's catalog read, and then its segment read, are both slow
		const releaseCatalog = client.stall();
		const seeking = session.seek(BASE + 50);
		const releaseSegment = client.stall();
		releaseCatalog();
		await settle();
		// The recording rolled meanwhile: 7 was recorded at BASE + 40, BEFORE the position, in a new segment
		client.segments.set(1, [KEYFRAME, line('output', 7, 40, { output: 'before the position\n' })].join('\n') + '\n');
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 40, endTime: BASE + 40, chapterStart: false });
		await internals.refreshTimeline(true);
		releaseSegment();
		await seeking;
		await session.play(undefined, 0, (item) => items.push(item as LogShowItem));
		await settle();
		// 7 is part of the state AT the position, never an event after it
		expect(seqsOf(items)).toEqual([]);
		session.closeEventStream();
	});

	it("a walk closed while it waited for another reader's read starts none of its own", async () => {
		const client = recordedRun();
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		const internals = session as unknown as { cache: Map<number, unknown>; extendSegment(seg: unknown): Promise<void> };
		// Another reader's read of the last segment is slow
		const release = client.stall();
		const other = internals.extendSegment(internals.cache.get(0));
		// The connection comes back: the loop reads the catalog, and waits for that read before making its own
		client.reconnect();
		await settle();
		session.closeEventStream();
		const asked = client.readLog.length;
		release();
		await other;
		await settle();
		expect(client.readLog.length).toBe(asked);
	});

	it('a seek joined to an older "nothing there" for its span asks again: events before the position are never "later"', async () => {
		const client = recordedRun();
		// The recording rolled: a second segment is listed, and nothing is written to it yet
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 50, endTime: BASE + 50, chapterStart: false });
		const { session, items } = open(client);
		const internals = session as unknown as { ensureSegment(id: number): Promise<unknown> };
		// Another reader asks for that segment while it is still empty, and the answer is slow
		const release = client.stall();
		const other = internals.ensureSegment(1);
		// 7 and 8 are recorded in it, both before the position the seek asks for
		client.segments.set(1, [KEYFRAME, ...[7, 8].map((seq) => line('output', seq, 45 + seq, { output: `rolled ${seq}\n` }))].join('\n') + '\n');
		const seeking = session.seek(BASE + 60);
		await settle();
		release();
		await other;
		await seeking;
		await session.play(undefined, 0, (item) => items.push(item as LogShowItem));
		await settle();
		// 7 and 8 are the state AT the position, never events after it
		expect(seqsOf(items)).toEqual([]);
		session.closeEventStream();
	});

	it('an older "nothing there" for the LAST span is asked again before the walk hands over', async () => {
		const client = recordedRun();
		// The recording rolled: a second segment is listed, and nothing is written to it yet
		client.timeline.segments.push({ id: 1, seq: 7, startTime: BASE + 6, endTime: BASE + 6, chapterStart: false });
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		session.pause();
		const internals = session as unknown as { ensureSegment(id: number): Promise<unknown> };
		// Another reader asks for that segment while it is still empty, and the answer is slow
		const release = client.stall();
		const other = internals.ensureSegment(1);
		// 7 is recorded and sent to no one: no arrival will reveal it
		client.segments.set(1, [KEYFRAME, line('output', 7, 6, { output: 'recorded, never sent\n' })].join('\n') + '\n');
		const resumed: LogShowItem[] = [];
		void session.play(undefined, 0, (item) => resumed.push(item as LogShowItem));
		await settle();
		release();
		await other;
		await settle();
		expect(seqsOf(resumed)).toEqual([7]);
		session.closeEventStream();
	});

	it('a segment evicted while its reader waited is not put back by the touch', async () => {
		const client = recordedRun();
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		const internals = session as unknown as { cache: Map<number, unknown>; touch(seg: unknown): void };
		const seg = internals.cache.get(0);
		internals.cache.delete(0);
		internals.touch(seg);
		expect(internals.cache.has(0)).toBe(false);
		session.closeEventStream();
	});

	it("a run's end is followed by one more read of the disk: the run-end marker is recorded after the last event sent", async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		// The task's end is the last event the server sends of a run
		client.segments.set(0, client.segments.get(0)! + line('apaevt_task', 7, 6, { action: 'end' }) + '\n');
		client.push('apaevt_task', live(7, { action: 'end' }));
		expect(seqsOf(items)).toEqual([7]);
		// The run-end marker is recorded after it and never sent: no arrival will ever reveal it
		recordMore(client, 8);
		await settle(1200);
		expect(seqsOf(items)).toEqual([7, 8]);
		session.closeEventStream();
	});

	it.each([
		[{ action: 'restart' }, 1],
		[{ action: 'restart' }, 2],
		[{ action: 'end', reason: 'restart' }, 1],
	])('a run put on another version (%j, %i times) is followed by one more read of the disk for the restart marker', async (told, moves) => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		const seqs = Array.from({ length: moves }, (_, i) => 7 + i);
		for (const seq of seqs) {
			// The marker is recorded first; what the server tells of the move has no place in the sequence
			client.segments.set(0, client.segments.get(0)! + line('apaevt_log_lifecycle', seq, 6, { action: 'restart', toVersion: 2 }) + '\n');
			client.push('apaevt_task', live(0, { ...told, logSeq: undefined }));
		}
		expect(seqsOf(items)).toEqual([]);
		await settle(1200);
		expect(seqsOf(items)).toEqual(seqs);
		session.closeEventStream();
	});

	it.each(['the first read', 'the last read'])('a move told during %s of a stream catching up is not forgotten', async (during) => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show('live', 0, (item) => items.push(item));
		await settle();
		// A gap sends the stream to the disk: it reads the segment, delivers, and reads it once more before it goes live
		recordMore(client, 7);
		client.segments.set(0, client.segments.get(0)! + line('output', 8, 7, { output: 'after a gap\n' }) + '\n');
		let release = client.stall();
		client.push('output', live(8, { output: 'after a gap\n' }));
		await settle();
		if (during === 'the last read') {
			const first = release;
			release = client.stall();
			first();
			await settle();
			expect(seqsOf(items)).toEqual([7, 8]);
		}
		// Recorded after that read was asked, so its answer does not hold the marker
		client.segments.set(0, client.segments.get(0)! + line('apaevt_log_lifecycle', 9, 8, { action: 'restart', toVersion: 2 }) + '\n');
		client.push('apaevt_task', live(0, { action: 'restart', logSeq: undefined }));
		release();
		await settle(1300);
		expect(seqsOf(items)).toEqual([7, 8, 9]);
		session.closeEventStream();
	});

	it('an unstamped event that comes with no marker reads nothing', async () => {
		const client = recordedRun();
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		const reads = client.reads;
		client.push('apaevt_task', live(0, { action: 'begin', logSeq: undefined }));
		client.push('apaevt_status_update', live(0, { completedCount: 3, logSeq: undefined }));
		await settle(1200);
		expect(client.reads).toBe(reads);
		session.closeEventStream();
	});

	it('two reads of one segment at once append what was recorded once', async () => {
		const client = recordedRun();
		const { session } = open(client);
		await session.show('live', 0, () => undefined);
		await settle();
		const internals = session as unknown as { cache: Map<number, { events: { body: { logSeq: number } }[] }>; extendSegment(seg: unknown): Promise<void> };
		const seg = internals.cache.get(0)!;
		recordMore(client, 7);
		// The first read is slow; a second caller asks for the same segment meanwhile
		const release = client.stall();
		const first = internals.extendSegment(seg);
		const second = internals.extendSegment(seg);
		release();
		await Promise.all([first, second]);
		expect(seg.events.map((event) => event.body.logSeq)).toEqual([1, 2, 3, 4, 5, 6, 7]);
		session.closeEventStream();
	});

	// ---- a callback that fails ----

	it('a callback that throws loses nothing and stops nothing: the failure is reported and delivery goes on', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			if (item.snapshot || item.event?.body.logSeq === 3) throw new Error('the consumer failed');
		});
		await settle();
		// Every event reached the callback, the one that threw included
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);
		// And the stream is still alive at the live edge
		client.push('output', live(7, { output: 'still delivering\n' }));
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6, 7]);
		// Reported through the client's debug channel, once per failure
		expect(client.debug.filter((message) => message.includes('the consumer failed'))).toHaveLength(2);
		session.closeEventStream();
	});

	it('a debug callback that throws while the failure is reported stops nothing either', async () => {
		const client = recordedRun();
		client.debugThrows = true;
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			if (item.event?.body.logSeq === 3) throw new Error('the consumer failed');
		});
		await settle();
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);
		session.closeEventStream();
	});

	it('a thrown value that cannot even be put into words stops nothing', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, (item) => {
			items.push(item);
			// No prototype, so no toString: String(value) throws
			if (item.event?.body.logSeq === 3) throw Object.create(null);
		});
		await settle();
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);
		session.closeEventStream();
	});

	it('an async callback that rejects is reported the same way, and delivery goes on', async () => {
		const client = recordedRun();
		const { session, items } = open(client);
		await session.show(BASE - 50, 0, async (item) => {
			items.push(item);
			if (item.event?.body.logSeq === 3) throw new Error('the async consumer failed');
		});
		await settle();
		expect(seqsOf(items)).toEqual([1, 2, 3, 4, 5, 6]);
		expect(client.debug.filter((message) => message.includes('the async consumer failed'))).toHaveLength(1);
		session.closeEventStream();
	});

	// ---- the monitor registration ----

	it("a second closeEventStream() releases nothing more: the monitor's count is another holder's", async () => {
		const client = recordedRun();
		const { session } = open(client);
		await settle();
		expect(client.monitors).toHaveLength(1);
		session.closeEventStream();
		session.closeEventStream();
		await settle();
		expect(client.released).toEqual(client.monitors);
		expect(client.connectListeners.size).toBe(0);
	});

	it('a monitor the server refused is never released: that count would be another holder of the key', async () => {
		const client = recordedRun();
		client.refuseMonitors = true;
		const { session } = open(client);
		await settle();
		session.closeEventStream();
		await settle();
		expect(client.released).toEqual([]);
	});

	it('a monitor the server refused is asked for again by the next positioning, and released once it was taken', async () => {
		const client = recordedRun();
		client.refuseMonitors = true;
		const { session } = open(client);
		await settle();
		expect(client.monitors).toHaveLength(0);
		// The server takes it this time
		client.refuseMonitors = false;
		await session.seek('live');
		expect(client.monitors).toHaveLength(1);
		session.closeEventStream();
		await settle();
		expect(client.released).toEqual(client.monitors);
	});
});
