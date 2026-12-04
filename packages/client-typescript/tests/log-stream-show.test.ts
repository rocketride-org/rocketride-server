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
 */

import { describe, it, expect } from '@jest/globals';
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
	/** What the NEXT log read waits for (see {@link stall}). */
	private held: Promise<void> | null = null;

	log = {
		chapters: async (): Promise<LogChaptersResult> => {
			// The answer is what the server held when it was ASKED: a stalled
			// read that answers late still carries the older catalog
			const reply = JSON.parse(JSON.stringify(this.timeline)) as LogChaptersResult;
			const held = this.hold();
			if (held) await held;
			if (this.unreachable) throw new Error('Not connected to server');
			return reply;
		},
		segment: async (_stream: LogStreamRef, id: number, params?: { offset?: number }) => {
			const text = this.segments.get(id) ?? '';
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

	addMonitor = async (key: unknown): Promise<void> => {
		this.monitors.push(key);
	};

	removeMonitor = async (): Promise<void> => undefined;

	subscribeEvents(listener: Listener): () => void {
		this.listeners.add(listener);
		return () => {
			this.listeners.delete(listener);
		};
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
});
