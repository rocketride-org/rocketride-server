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
 * `DataPipe.writeStreamed()`: the buffer as `rrext_write_stream` events with an
 * acknowledged `write` every STREAM_WINDOW events, each frame naming its place
 * (`streamSeq`) and the last one saying the streamed write ends with it
 * (`streamEnd`); a stream that fails cancels the pipe's request.
 */

import { DataPipe, RocketRideClient } from '../src/client/client';
import { FEATURE_STREAM, STREAM_CHUNK, STREAM_EVENT, STREAM_WINDOW } from '../src/client/constants';
import { PipeException } from '../src/client/exceptions';

type Packet = Record<string, unknown>;

/** A client stub that records every frame in the order sent and answers requests from `answer` (at once, or when its promise settles). */
function stubClient(answer: (request: Packet) => Packet | Promise<Packet> = () => ({ success: true, body: {} })): { client: RocketRideClient; sent: Packet[] } {
	const sent: Packet[] = [];
	const client = {
		buildRequest: (command: string, extra: Packet) => ({ type: 'request', command, ...extra }),
		buildEvent: (event: string, extra: Packet) => ({ type: 'event', event, ...extra }),
		request: async (request: Packet) => {
			sent.push(request);
			if ((request.arguments as Packet).subcommand === 'open') {
				return { success: true, body: { pipeId: 7, traceId: '1.2.9' } };
			}
			return answer(request);
		},
		_sendFrame: async (event: Packet) => {
			sent.push(event);
		},
		didFail: (r: Packet) => r.success === false,
	} as unknown as RocketRideClient;
	return { client, sent };
}

/**
 * A client of a server that takes streamed writes and has no one-frame requests. The acknowledged writes of a
 * stream stay out until a cancel lands: the cancel fails them `TASK_CANCELLED` and is then answered, and the close
 * answers as the close of a cancelled pipe does.
 *
 * @returns The client, and every frame in the order sent
 */
function cancelLandsClient(): { client: RocketRideClient; sent: Packet[] } {
	const sent: Packet[] = [];
	const held: Array<(answer: Packet) => void> = [];
	const cancelled: Packet = { success: false, code: 'TASK_CANCELLED', message: 'Pipe 7: the request was cancelled' };
	const client = new RocketRideClient({ env: {}, persist: false });
	// The private seams a fake server replaces: what the server named at login, the request, and the send of an event
	const seams = client as unknown as { _connectResult: Packet; request: (request: Packet) => Promise<Packet>; _sendFrame: (event: Packet) => Promise<void> };
	seams._connectResult = { serverFeatures: [FEATURE_STREAM] };
	seams.request = (request: Packet): Promise<Packet> => {
		sent.push(request);
		const subcommand = (request.arguments as Packet).subcommand;
		if (subcommand === 'open') return Promise.resolve({ success: true, body: { pipeId: 7, traceId: '1.2.9' } });
		if (subcommand === 'write') return new Promise<Packet>((resolve) => held.push(resolve));
		if (subcommand === 'cancel') {
			// Landed: the writes in flight fail, and the cancel is answered
			for (const settle of held.splice(0)) settle(cancelled);
			return Promise.resolve({ success: true, body: {} });
		}
		if (subcommand === 'close') return Promise.resolve(cancelled);
		return Promise.resolve({ success: true, body: {} });
	};
	seams._sendFrame = async (event: Packet) => {
		sent.push(event);
	};
	return { client, sent };
}

/** The fields of a frame, wherever it carries them: a request's arguments, an event's body. */
const fields = (frame: Packet): Packet => (frame.type === 'event' ? frame.body : frame.arguments) as Packet;

describe('DataPipe.writeStreamed()', () => {
	it('sends a window of events, then an acknowledged write, and ends on a write', async () => {
		const { client, sent } = stubClient();
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		// One whole window, its write, and two frames more: the last a write
		const frames = STREAM_WINDOW + 3;
		const buffer = new Uint8Array(STREAM_CHUNK * (frames - 1) + 10);
		// Marked sparsely, at a step no frame size divides, so a frame out of place shows
		for (let i = 0; i < buffer.length; i += 4099) buffer[i] = (i % 251) + 1;
		await pipe.writeStreamed(buffer);

		const stream = sent.slice(1);
		expect(stream).toHaveLength(frames);
		// Every frame names its place, in order, and the binding of the open
		expect(stream.map((f) => fields(f).streamSeq)).toEqual([...Array(frames).keys()]);
		for (const frame of stream) {
			expect(fields(frame).pipeId).toBe(7);
			expect(fields(frame).traceId).toBe('1.2.9');
		}
		// Events, except the frame after each full window and the last
		const kinds = stream.map((f) => f.type);
		const expected = [...Array(frames).keys()].map((i) => (i === STREAM_WINDOW || i === frames - 1 ? 'request' : 'event'));
		expect(kinds).toEqual(expected);
		expect(stream[0].event).toBe(STREAM_EVENT);
		expect((stream[0].body as Packet).token).toBe('ctl-1');
		expect(stream[STREAM_WINDOW].token).toBe('ctl-1');
		expect(fields(stream[STREAM_WINDOW]).subcommand).toBe('write');
		// Only the last frame says the streamed write ends with it: a window's write does not
		expect(stream.map((f) => fields(f).streamEnd === true)).toEqual([...Array(frames).keys()].map((i) => i === frames - 1));

		// The frames put together are the buffer, nothing lost or repeated
		const joined = new Uint8Array(buffer.length);
		let at = 0;
		for (const frame of stream) {
			const piece = fields(frame).data as Uint8Array;
			joined.set(piece, at);
			at += piece.length;
		}
		expect(at).toBe(buffer.length);
		expect(Buffer.compare(joined, buffer)).toBe(0);
	});

	it('goes on numbering where the last stream of the pipe ended', async () => {
		const { client, sent } = stubClient();
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		await pipe.writeStreamed(new Uint8Array(STREAM_CHUNK + 1));
		await pipe.writeStreamed(new Uint8Array(5));

		expect(sent.slice(1).map((f) => fields(f).streamSeq)).toEqual([0, 1, 2]);
		// Each call is one streamed write: its own last frame ends it
		expect(sent.slice(1).map((f) => fields(f).streamEnd === true)).toEqual([false, true, true]);
	});

	it('runs overlapping writes of one pipe one at a time', async () => {
		const { client, sent } = stubClient();
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		// Two streamed writes of two frames each and an ordinary one, started together. The frames
		// of a pipe share one numbering, so interleaved frames would put parts of two writes into
		// one value at the first streamEnd
		const a = new Uint8Array(STREAM_CHUNK + 1).fill(1);
		const b = new Uint8Array(STREAM_CHUNK + 1).fill(2);
		await Promise.all([pipe.writeStreamed(a), pipe.writeStreamed(b), pipe.write(new Uint8Array([3]))]);

		const stream = sent.slice(1);
		expect(stream.map((f) => (fields(f).data as Uint8Array)[0])).toEqual([1, 1, 2, 2, 3]);
		expect(stream.map((f) => fields(f).streamSeq)).toEqual([0, 1, 2, 3, undefined]);
		expect(stream.map((f) => fields(f).streamEnd === true)).toEqual([false, true, false, true, false]);
	});

	it('lets the next write of the pipe run after one that failed', async () => {
		const { client, sent } = stubClient((request) => {
			const refused = (request.arguments as Packet).streamSeq === 0;
			return refused ? { success: false, message: 'refused' } : { success: true, body: {} };
		});
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		const results = await Promise.allSettled([pipe.writeStreamed(new Uint8Array(1)), pipe.write(new Uint8Array(1))]);

		expect(results.map((r) => r.status)).toEqual(['rejected', 'fulfilled']);
		const subcommands = sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand);
		expect(subcommands).toEqual(['open', 'write', 'cancel', 'write']);
	});

	it('cancels the request of the pipe when an acknowledged write is refused, and throws the refusal', async () => {
		const { client, sent } = stubClient((request) => {
			const subcommand = (request.arguments as Packet).subcommand;
			return subcommand === 'write' ? { success: false, message: 'frame 3 never arrived' } : { success: true, body: {} };
		});
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		await expect(pipe.writeStreamed(new Uint8Array(STREAM_CHUNK * 2))).rejects.toThrow(PipeException);
		await expect(pipe.writeStreamed(new Uint8Array(1))).rejects.toThrow('frame 3 never arrived');

		const subcommands = sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand);
		// The request of the pipe is cancelled once: the second failed write finds the cancel gone, and sends none
		expect(subcommands).toEqual(['open', 'write', 'cancel', 'write']);
		// The pipe stays open for the close that releases it
		expect(pipe.isOpened).toBe(true);
	});

	it("a streamed write that fails while the pipe's cancel is out waits for that cancel", async () => {
		// The stream's write and the cancel stay out until the test answers them
		const answers: Record<string, (answer: Packet) => void> = {};
		const { client, sent } = stubClient((request) => {
			const subcommand = String((request.arguments as Packet).subcommand);
			return new Promise<Packet>((resolve) => (answers[subcommand] = resolve));
		});
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		let settled = false;
		const writing = pipe.writeStreamed(new Uint8Array(3)).finally(() => (settled = true));
		const failed = expect(writing).rejects.toThrow('frame 3 never arrived');
		await turns();
		const cancelling = pipe.cancel();
		await turns();
		expect(sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand)).toEqual(['open', 'write', 'cancel']);
		// The write is refused while the cancel is still out
		answers.write({ success: false, message: 'frame 3 never arrived' });
		await turns();
		expect(settled).toBe(false);
		answers.cancel({ success: true, body: {} });
		await turns();
		expect(settled).toBe(true);
		await failed;
		await cancelling;
		expect(sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand)).toEqual(['open', 'write', 'cancel']);
	});

	it('a refused streamed write raises once its cancel has answered', async () => {
		// The answer of the cancel is held until the test gives it; the refused write is answered
		let answerCancel: (answer: Packet) => void = () => undefined;
		const { client, sent } = stubClient((request) => {
			const subcommand = (request.arguments as Packet).subcommand;
			if (subcommand !== 'cancel') return { success: false, message: 'frame 3 never arrived' };
			return new Promise<Packet>((resolve) => (answerCancel = resolve));
		});
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		let settled = false;
		const writing = pipe.writeStreamed(new Uint8Array(STREAM_CHUNK * 2)).finally(() => (settled = true));
		const failed = expect(writing).rejects.toThrow('frame 3 never arrived');
		await turns();
		// The write sends one cancel and waits for its answer
		expect(settled).toBe(false);
		answerCancel({ success: true, body: {} });
		await turns();
		expect(settled).toBe(true);
		await failed;
		expect(sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand)).toEqual(['open', 'write', 'cancel']);
	});

	it("a streamed write after the pipe's cancel has gone sends no second cancel", async () => {
		const { client, sent } = cancelLandsClient();
		const controller = new AbortController();

		let settled = false;
		const call = client.submit({ token: 'ctl-1', data: new Uint8Array(STREAM_CHUNK + 1), signal: controller.signal });
		const outcome = call.then(
			() => 'resolved',
			(error: unknown) => error
		);
		void outcome.then(() => (settled = true));
		await turns();
		expect(sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand)).toEqual(['open', 'write']);
		// The signal's cancel lands while the acknowledged write of the stream is out
		controller.abort();
		await turns();

		// The call ends cancelled once the cancel has answered, with one cancel sent
		expect(settled).toBe(true);
		expect(await outcome).toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent.map((f) => f.type)).toEqual(['request', 'event', 'request', 'request', 'request']);
		expect(sent[1].event).toBe(STREAM_EVENT);
		expect(sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand)).toEqual(['open', 'write', 'cancel', 'close']);
	});

	it('throws the error of the stream when the cancel is refused too', async () => {
		const { client } = stubClient(() => ({ success: false, message: 'refused' }));
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		await expect(pipe.writeStreamed(new Uint8Array(10))).rejects.toThrow('refused');
	});

	it('refuses a pipe that is not open and a buffer that is not bytes', async () => {
		const { client } = stubClient();
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');

		await expect(pipe.writeStreamed(new Uint8Array(1))).rejects.toThrow('Pipe not opened');
		await pipe.open();
		await expect(pipe.writeStreamed('text' as unknown as Uint8Array)).rejects.toThrow('Buffer must be Uint8Array');
	});
});

/**
 * A client stub whose acknowledged writes stay unanswered until the test settles them.
 *
 * @param closeAnswer - What the stub answers a close with, given the frames sent so far
 * @returns The client, the frames in the order sent, and the unanswered writes (each settled by calling it)
 */
function heldClient(closeAnswer: (sent: Packet[]) => Packet): { client: RocketRideClient; sent: Packet[]; held: Array<(answer: Packet) => void> } {
	const sent: Packet[] = [];
	const held: Array<(answer: Packet) => void> = [];
	const client = {
		buildRequest: (command: string, extra: Packet) => ({ type: 'request', command, ...extra }),
		buildEvent: (event: string, extra: Packet) => ({ type: 'event', event, ...extra }),
		request: (request: Packet): Promise<Packet> => {
			const subcommand = (request.arguments as Packet).subcommand;
			if (subcommand === 'close') {
				// Answered from what was on the wire before it, as the server would
				const answer = closeAnswer([...sent]);
				sent.push(request);
				return Promise.resolve(answer);
			}
			sent.push(request);
			if (subcommand === 'open') {
				return Promise.resolve({ success: true, body: { pipeId: 7, traceId: '1.2.9' } });
			}
			if (subcommand === 'write') {
				// Stays in flight: the test decides when, and how, it is answered
				return new Promise<Packet>((resolve) => held.push(resolve));
			}
			return Promise.resolve({ success: true, body: {} });
		},
		_sendFrame: async (event: Packet) => {
			sent.push(event);
		},
		didFail: (r: Packet) => r.success === false,
	} as unknown as RocketRideClient;
	return { client, sent, held };
}

/** Let the promise chains that are ready run. */
const turns = async (): Promise<void> => {
	for (let i = 0; i < 20; i++) await Promise.resolve();
};

/** How many passes release() makes before it gives up: far more than any case here holds writes. */
const RELEASE_PASSES = 1000;

/**
 * Answer the held writes, and the ones sent meanwhile, until the write has settled.
 *
 * @param held - The unanswered writes of the stub
 * @param settled - Says whether the write under test has settled
 * @param answer - What every held write is answered with
 * @throws Error when the write has not settled after RELEASE_PASSES passes
 */
async function release(held: Array<(answer: Packet) => void>, settled: () => boolean, answer: Packet): Promise<void> {
	// Bounded: the passes wait on microtasks alone, so a write left pending with nothing held would
	// keep this loop running without ever letting a timer fire, Jest's own timeout among them
	for (let pass = 0; pass < RELEASE_PASSES; pass++) {
		if (settled()) return;
		const next = held.shift();
		if (next) next(answer);
		await turns();
	}
	if (!settled()) throw new Error(`the write had not settled after ${RELEASE_PASSES} release passes, with ${held.length} write(s) still held`);
}

describe('DataPipe.close() while a write of the pipe is out', () => {
	// Two whole windows, their writes, and a last frame: a write that spans several acknowledged windows
	const severalWindows = new Uint8Array(STREAM_CHUNK * 2 * (STREAM_WINDOW + 1) + 1);
	const subcommands = (sent: Packet[]): unknown[] => sent.filter((f) => f.type === 'request').map((f) => fields(f).subcommand);

	it('sends the close after the last frame of a streamed write that was not awaited', async () => {
		// The server as it answers a close: the result of the object once its last frame is in, nothing before
		const { client, sent, held } = heldClient((before) => ({
			success: true,
			body: before.some((f) => fields(f).streamEnd === true) ? { objectId: 'obj-1' } : {},
		}));
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		// The write is started and not awaited; the close is called while its first windows are out
		let done = false;
		const writing = pipe.writeStreamed(severalWindows).finally(() => (done = true));
		await turns();
		expect(done).toBe(false);
		const closing = pipe.close();
		await turns();
		expect(subcommands(sent)).not.toContain('close');

		await release(held, () => done, { success: true, body: {} });
		await writing;
		expect(await closing).toEqual({ objectId: 'obj-1' });
		// Every frame of the write is on the wire before the close
		expect(fields(sent[sent.length - 1]).subcommand).toBe('close');
		expect(fields(sent[sent.length - 2]).streamEnd).toBe(true);
	});

	it('rejects the close when the streamed write it waited for failed', async () => {
		// The server as it answers after an accepted cancel: the close carries the code of the request
		const { client, sent, held } = heldClient(() => ({ success: false, message: 'Pipe 7: the request was cancelled' }));
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		let done = false;
		const writing = pipe.writeStreamed(severalWindows).finally(() => (done = true));
		const failed = expect(writing).rejects.toThrow('frame 3 never arrived');
		await turns();
		const closing = pipe.close();
		const refused = expect(closing).rejects.toThrow('the request was cancelled');
		await turns();

		await release(held, () => done, { success: false, message: 'frame 3 never arrived' });
		await failed;
		await refused;
		// The cancel of the write reaches the server before the close does
		expect(subcommands(sent).slice(-2)).toEqual(['cancel', 'close']);
	});

	it('sends the close after the answer of an ordinary write that was not awaited', async () => {
		const { client, sent, held } = heldClient(() => ({ success: true, body: { objectId: 'obj-1' } }));
		const pipe = new DataPipe(client, 'ctl-1', {}, 'application/octet-stream');
		await pipe.open();

		const writing = pipe.write(new Uint8Array([1, 2]));
		await turns();
		const closing = pipe.close();
		await turns();
		expect(subcommands(sent)).toEqual(['open', 'write']);

		held[0]({ success: true, body: {} });
		await writing;
		expect(await closing).toEqual({ objectId: 'obj-1' });
		expect(subcommands(sent)).toEqual(['open', 'write', 'close']);
	});

	it('does not restore cleared SSE callbacks when logout completes during DataPipe.open()', async () => {
		const client = new RocketRideClient({ auth: 'k', uri: 'ws://localhost:5565' });
		let resolveSetEvents!: () => void;
		const setEventsPending = new Promise<void>((resolve) => {
			resolveSetEvents = resolve;
		});

		jest.spyOn(client, 'request').mockImplementation(async (req) => {
			const args = req.arguments as Packet | undefined;
			if (req.command === 'rrext_process' && args?.subcommand === 'open') {
				const isFirst = args.provider === 'first';
				return {
					type: 'response',
					success: true,
					body: { pipeId: isFirst ? 1 : 2, traceId: isFirst ? 'n.e.1' : 'n.e.2' },
				} as unknown as Awaited<ReturnType<RocketRideClient['request']>>;
			}
			return { type: 'response', success: true, body: {} } as unknown as Awaited<ReturnType<RocketRideClient['request']>>;
		});

		let setEventsCalls = 0;
		jest.spyOn(client, 'setEvents').mockImplementation(async () => {
			setEventsCalls += 1;
			if (setEventsCalls === 1) {
				await setEventsPending;
			}
		});

		const staleCb = jest.fn(async () => {});
		const freshCb = jest.fn(async () => {});
		const stalePipe = new DataPipe(client, 'ctl-1', {}, 'text/plain', 'first', staleCb);
		const opening = stalePipe.open();
		await turns();

		// Logout clears callbacks and bumps the session generation while stalePipe awaits setEvents()
		await client.logout();
		resolveSetEvents();
		await opening;

		expect(client._ssePipeCallbacks.size).toBe(0);
		expect(client._sseTraceCallbacks.size).toBe(0);

		// A new-session open captures the new generation and registers normally
		const freshPipe = new DataPipe(client, 'ctl-2', {}, 'text/plain', 'second', freshCb);
		await freshPipe.open();
		expect(client._ssePipeCallbacks.get(2)).toBe(freshCb);
		expect(client._sseTraceCallbacks.get('n.e.2')).toBe(freshCb);
	});
});
