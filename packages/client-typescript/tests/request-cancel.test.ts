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
 * Cancelling a call with a `signal`, on the client's side of the wire (no server):
 *
 * - aborted while the one-frame `process` request is out: exactly one cancel frame, naming the
 *   request's `seq`, and the call ends with the request's own answer (`TASK_CANCELLED`);
 * - a cancel that comes too late: its refusal is logged, and the call returns the real result;
 * - a signal aborted before the call: nothing is sent, and the call fails `TASK_CANCELLED`;
 * - the pipe path (a server without one-frame requests): the signal cancels the pipe with its own
 *   `cancel()`, also when it aborts while the open is out;
 * - a call by name, pipeline or app (`rrext_submit`) is cancelled the same way: one cancel frame
 *   naming the submit's `seq`, and the submit's own answer decides;
 * - aborted while `chat()` uploads attachments: no further upload starts and nothing is sent;
 * - the abort listener is removed when the call ends, so a signal reused across calls sends no
 *   cancel for a call that has ended.
 *
 * The Python client's `test_request_cancel.py` holds the same cases (and the retry cases its
 * `_process` alone has).
 */

import { readFileSync } from 'fs';
import { join } from 'path';

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';

import { RocketRideClient, type SubmitOptions } from '../src/client/client';
import { FEATURE_STREAM, STREAM_CHUNK } from '../src/client/constants';
import { PipeException } from '../src/client/exceptions';
import { Question } from '../src/client/schema/Question';
import { TraceType } from '../src/client/types/client';

type Packet = Record<string, unknown>;

/** The control a call is sent to. */
const TOKEN = '=control/1234abcd1234abcd1234abcd1234abcd';

/** What a landed cancel makes the cancelled request answer. */
const CANCELLED: Packet = { success: false, code: 'TASK_CANCELLED', message: 'the request was cancelled' };

/** A promise and the function that settles it. */
interface Deferred<T> {
	promise: Promise<T>;
	resolve: (value: T) => void;
}

/** A promise the test settles. */
function deferred<T>(): Deferred<T> {
	let resolve!: (value: T) => void;
	const promise = new Promise<T>((r) => {
		resolve = r;
	});
	return { promise, resolve };
}

/** Let every queued callback and timer of the moment run. */
function flush(): Promise<void> {
	return new Promise((resolve) => setTimeout(resolve, 0));
}

/**
 * A client whose requests are recorded and answered by `answer`.
 *
 * @param answer - The answer to one request (it may stay pending until the test settles it)
 * @param features - What the server named at login (`process`: one-frame requests)
 * @param onTrace - The client's onTrace callback, if any
 */
function scripted(answer: (request: Packet, timeout?: number) => Promise<Packet>, features: string[] = ['process'], onTrace?: (traceType: TraceType) => void, requestTimeout?: number): { client: RocketRideClient; sent: Packet[] } {
	const sent: Packet[] = [];
	const client = new RocketRideClient({ env: {}, persist: false, onTrace, requestTimeout });
	// The two private seams a fake server replaces: what the server named at login, and the transport's request()
	const seams = client as unknown as { _connectResult: Packet; request: (request: Packet, timeout?: number) => Promise<Packet> };
	seams._connectResult = { serverFeatures: features };
	seams.request = (request: Packet, timeout?: number) => {
		sent.push(request);
		return answer(request, timeout);
	};
	return { client, sent };
}

/** The arguments of a request. */
function args(request: Packet): Packet {
	return (request.arguments ?? {}) as Packet;
}

/** The requests of one subcommand. */
function frames(sent: Packet[], subcommand: string): Packet[] {
	return sent.filter((request) => args(request).subcommand === subcommand);
}

/**
 * A one-frame server: the `process` request stays out until a cancel arrives, which it answers
 * with `cancelAnswer`, and then answers the request with `processAnswer`.
 */
function oneFrameServer(processAnswer: Packet, cancelAnswer: Packet): { client: RocketRideClient; sent: Packet[] } {
	const process = deferred<Packet>();
	return scripted(async (request) => {
		const subcommand = args(request).subcommand;
		if (subcommand === 'process') return process.promise;
		if (subcommand === 'cancel') {
			process.resolve(processAnswer);
			return cancelAnswer;
		}
		return { success: true, body: {} };
	});
}

/** A question with nothing to upload. */
function plainQuestion(): Question {
	const question = new Question();
	question.addQuestion('What is in this picture?');
	return question;
}

/** What the SDK logged during the test. */
let logged: string[] = [];

beforeEach(() => {
	// A refused cancel is logged; kept off the test output and read back here
	logged = [];
	jest.spyOn(console, 'log').mockImplementation((...parts: unknown[]) => {
		logged.push(parts.map(String).join(' '));
	});
});

afterEach(() => {
	jest.restoreAllMocks();
});

describe('a signal cancels the one-frame request in flight', () => {
	it('sends exactly one cancel naming the request seq, and the call ends TASK_CANCELLED', async () => {
		const { client, sent } = oneFrameServer(CANCELLED, { success: true, body: { cancelled: true } });
		const controller = new AbortController();

		const call = client.submit({ token: TOKEN, data: 'hello', signal: controller.signal });
		await flush();
		controller.abort();
		// A second abort is no second cancel
		controller.abort();

		await expect(call).rejects.toBeInstanceOf(PipeException);
		await expect(call).rejects.toMatchObject({ code: 'TASK_CANCELLED' });

		const process = frames(sent, 'process');
		const cancels = frames(sent, 'cancel');
		expect(process).toHaveLength(1);
		expect(cancels).toHaveLength(1);
		expect(cancels[0].command).toBe('rrext_process');
		expect(args(cancels[0])).toEqual({ subcommand: 'cancel', requestSeq: process[0].seq, token: TOKEN });
	});

	it('chat() by token cancels the same way', async () => {
		const { client, sent } = oneFrameServer(CANCELLED, { success: true, body: { cancelled: true } });
		const controller = new AbortController();

		const call = client.chat({ token: TOKEN, question: plainQuestion(), signal: controller.signal });
		await flush();
		expect(frames(sent, 'process')).toHaveLength(1);
		controller.abort();

		await expect(call).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(frames(sent, 'cancel')).toHaveLength(1);
		expect(args(frames(sent, 'cancel')[0]).requestSeq).toBe(frames(sent, 'process')[0].seq);
	});

	it('send() cancels the same way', async () => {
		const { client, sent } = oneFrameServer(CANCELLED, { success: true, body: { cancelled: true } });
		const controller = new AbortController();

		const call = client.send(TOKEN, 'hello', {}, undefined, undefined, undefined, undefined, controller.signal);
		await flush();
		controller.abort();

		await expect(call).rejects.toMatchObject({ code: 'TASK_CANCELLED' });
		expect(frames(sent, 'cancel')).toHaveLength(1);
	});

	it('a cancel too late is refused, logged, and the call returns the real result', async () => {
		const { client, sent } = oneFrameServer({ success: true, body: { answers: ['the real one'] } }, { success: false, message: 'Cancel request is too late: its close has begun, and the request answers with its result' });
		const controller = new AbortController();

		const call = client.submit({ token: TOKEN, data: 'hello', signal: controller.signal });
		await flush();
		controller.abort();

		expect(await call).toEqual({ answers: ['the real one'] });
		expect(frames(sent, 'cancel')).toHaveLength(1);
		await flush();
		expect(logged.some((line) => line.includes('too late'))).toBe(true);
	});

	it('aborted while the request is being sent: the cancel goes after it', async () => {
		const controller = new AbortController();
		const process = deferred<Packet>();
		const { client, sent } = scripted(async (request) => {
			const subcommand = args(request).subcommand;
			if (subcommand === 'process') {
				// Aborted during the send itself, as an onProtocolMessage callback may, before the frame is written
				controller.abort();
				return process.promise;
			}
			if (subcommand === 'cancel') {
				process.resolve(CANCELLED);
				return { success: true, body: { cancelled: true } };
			}
			return { success: true, body: {} };
		});

		const call = client.submit({ token: TOKEN, data: 'hello', signal: controller.signal });
		call.catch(() => undefined);
		await flush();

		// The request went, and its cancel after it, naming it
		expect(sent.map((request) => args(request).subcommand)).toEqual(['process', 'cancel']);
		expect(args(frames(sent, 'cancel')[0]).requestSeq).toBe(frames(sent, 'process')[0].seq);
		await expect(call).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
	});
});

describe('a signal aborted before the call', () => {
	it('sends nothing, and each call fails as a landed cancel does', async () => {
		const { client, sent } = scripted(async () => ({ success: true, body: {} }));
		const controller = new AbortController();
		controller.abort();

		await expect(client.submit({ token: TOKEN, data: 'hello', signal: controller.signal })).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		await expect(client.send(TOKEN, 'hello', {}, undefined, undefined, undefined, undefined, controller.signal)).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		await expect(client.chat({ token: TOKEN, question: plainQuestion(), signal: controller.signal })).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent).toEqual([]);
	});

	it('sends nothing on the pipe path either', async () => {
		const { client, sent } = scripted(async () => ({ success: true, body: {} }), []);
		const controller = new AbortController();
		controller.abort();

		await expect(client.submit({ token: TOKEN, data: 'hello', signal: controller.signal })).rejects.toMatchObject({ code: 'TASK_CANCELLED' });
		expect(sent).toEqual([]);
	});

	it('aborted by the onTrace callback of the request itself: the submit is not sent', async () => {
		const controller = new AbortController();
		// The trace of the submit's own request comes after the call's last check and before the send
		const onTrace = (traceType: TraceType): void => {
			if (traceType === TraceType.Request) controller.abort();
		};
		const { client, sent } = scripted(async () => ({ success: true, body: { answers: ['ok'] } }), ['process'], onTrace);

		await expect(client.submit({ name: 'acme.vision', data: 'hello', signal: controller.signal })).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent).toEqual([]);
	});
});

describe('a signal cancels a call by name (rrext_submit) the same way', () => {
	/** The requests of one command. */
	function commands(sent: Packet[], command: string): Packet[] {
		return sent.filter((request) => request.command === command);
	}

	/**
	 * A server whose `rrext_submit` stays out until a cancel arrives, which it answers with
	 * `cancelAnswer`, and then answers the submit with `submitAnswer`.
	 */
	function submitServer(submitAnswer: Packet, cancelAnswer: Packet): { client: RocketRideClient; sent: Packet[] } {
		const submit = deferred<Packet>();
		return scripted(async (request) => {
			if (request.command === 'rrext_submit') return submit.promise;
			if (args(request).subcommand === 'cancel') {
				submit.resolve(submitAnswer);
				return cancelAnswer;
			}
			return { success: true, body: {} };
		});
	}

	const targets: Array<[string, Pick<SubmitOptions, 'name' | 'pipeline' | 'app'>]> = [
		['name', { name: 'acme.vision' }],
		['pipeline', { pipeline: { project_id: 'p-1', source: 'chat_1', components: [] } }],
		['app', { app: { appId: 'acme.app', pipe: 'pipelines/main.pipe', version: 1 } }],
	];
	it.each(targets)('submit() by %s: one cancel naming the submit seq, no token, and the call ends TASK_CANCELLED', async (_form, target) => {
		const { client, sent } = submitServer(CANCELLED, { success: true, body: { cancelled: true } });
		const controller = new AbortController();

		const call = client.submit({ ...target, data: 'hello', signal: controller.signal });
		await flush();
		controller.abort();
		controller.abort();

		await expect(call).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		const submits = commands(sent, 'rrext_submit');
		const cancels = frames(sent, 'cancel');
		expect(submits).toHaveLength(1);
		expect(cancels).toHaveLength(1);
		expect(cancels[0].command).toBe('rrext_process');
		expect(args(cancels[0])).toEqual({ subcommand: 'cancel', requestSeq: submits[0].seq });
	});

	it('chat() by name cancels the same way', async () => {
		const { client, sent } = submitServer(CANCELLED, { success: true, body: { cancelled: true } });
		const controller = new AbortController();

		const call = client.chat({ name: 'acme.vision', question: plainQuestion(), signal: controller.signal });
		await flush();
		expect(commands(sent, 'rrext_submit')).toHaveLength(1);
		controller.abort();

		await expect(call).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(frames(sent, 'cancel')).toHaveLength(1);
		expect(args(frames(sent, 'cancel')[0]).requestSeq).toBe(commands(sent, 'rrext_submit')[0].seq);
	});

	it('a cancel too late is refused, logged, and the call returns the submit result', async () => {
		const result = { answers: ['the real one'], token: TOKEN, address: 'acme.vision' };
		const { client, sent } = submitServer({ success: true, body: result }, { success: false, message: 'Request 3 is not running on your control' });
		const controller = new AbortController();

		const call = client.submit({ name: 'acme.vision', data: 'hello', signal: controller.signal });
		await flush();
		controller.abort();

		expect(await call).toEqual(result);
		expect(frames(sent, 'cancel')).toHaveLength(1);
		await flush();
		expect(logged.some((line) => line.includes('not running on your control'))).toBe(true);
	});

	it('aborted before the call: nothing is sent, by name or by chat()', async () => {
		const { client, sent } = scripted(async () => ({ success: true, body: {} }));
		const controller = new AbortController();
		controller.abort();

		await expect(client.submit({ name: 'acme.vision', data: 'hello', signal: controller.signal })).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		await expect(client.chat({ name: 'acme.vision', question: plainQuestion(), signal: controller.signal })).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent).toEqual([]);
	});

	it('the listener is removed when a call by name ends, so a reused signal cancels nothing', async () => {
		const { client, sent } = scripted(async (request) => (request.command === 'rrext_submit' ? { success: true, body: { answers: ['ok'], token: TOKEN } } : { success: true, body: {} }));
		const controller = new AbortController();
		const added = jest.spyOn(controller.signal, 'addEventListener');
		const removed = jest.spyOn(controller.signal, 'removeEventListener');

		await client.submit({ name: 'acme.vision', data: 'one', signal: controller.signal });
		expect(added).toHaveBeenCalledTimes(1);
		expect(removed.mock.calls.map((call) => call[1])).toEqual(added.mock.calls.map((call) => call[1]));

		controller.abort();
		await flush();
		expect(frames(sent, 'cancel')).toEqual([]);
	});
});

describe('a signal stops chat() while it uploads attachments', () => {
	it('aborted during an upload: that upload finishes, the next never starts, and nothing is sent', async () => {
		const { client, sent } = scripted(async () => ({ success: true, body: {} }));
		const uploads: string[] = [];
		const firstUpload = deferred<void>();
		// Each upload is recorded, and the first is held until the test lets it finish
		client.fsUpload = async (path: string) => {
			uploads.push(path);
			if (uploads.length === 1) await firstUpload.promise;
			return { path, size: 3 };
		};
		const question = plainQuestion();
		question.addItem({ type: 'image', value: { mimeType: 'image/png', data: 'AAEC' } });
		question.addItem({ type: 'image', value: { mimeType: 'image/png', data: 'AwQF' } });
		const controller = new AbortController();

		const call = client.chat({ name: 'acme.vision', question, signal: controller.signal });
		await flush();
		expect(uploads).toHaveLength(1);
		controller.abort();
		firstUpload.resolve();

		await expect(call).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(uploads).toHaveLength(1);
		expect(sent).toEqual([]);
	});
});

describe('the pipe path is cancelled through the pipe', () => {
	/**
	 * A server without one-frame requests: the write stays out until the pipe's cancel arrives,
	 * and then fails `TASK_CANCELLED`; the close answers as a cancelled pipe's does.
	 *
	 * @param openGate - When given, the open stays out until it settles
	 * @param cancelGate - When given, the cancel's answer stays out until it settles (the cancel lands at once)
	 */
	function pipeServer(openGate?: Promise<void>, cancelGate?: Promise<void>): { client: RocketRideClient; sent: Packet[] } {
		const write = deferred<Packet>();
		let cancelled = false;
		return scripted(async (request) => {
			const subcommand = args(request).subcommand;
			if (subcommand === 'open') {
				if (openGate) await openGate;
				return { success: true, body: { pipeId: 7, traceId: '1.2.9' } };
			}
			if (subcommand === 'write') {
				// A pipe already cancelled fails its next write at once
				if (cancelled) return CANCELLED;
				return write.promise;
			}
			if (subcommand === 'cancel') {
				cancelled = true;
				write.resolve(CANCELLED);
				if (cancelGate) await cancelGate;
				return { success: true, body: { pipeId: 7, cancelled: true } };
			}
			if (subcommand === 'close') return cancelled ? CANCELLED : { success: true, body: { answers: ['done'] } };
			return { success: true, body: {} };
		}, []);
	}

	it('aborted during the write: one pipe cancel, and the call ends TASK_CANCELLED', async () => {
		const { client, sent } = pipeServer();
		const controller = new AbortController();

		const call = client.submit({ token: TOKEN, data: 'hello', signal: controller.signal });
		await flush();
		expect(frames(sent, 'write')).toHaveLength(1);
		controller.abort();

		await expect(call).rejects.toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent.map((request) => args(request).subcommand)).toEqual(['open', 'write', 'cancel', 'close']);
		const cancel = args(frames(sent, 'cancel')[0]);
		expect(cancel).toMatchObject({ subcommand: 'cancel', pipeId: 7, traceId: '1.2.9' });
		expect(cancel.requestSeq).toBeUndefined();
	});

	it('aborted while the open is out: nothing is written, and the call ends once the cancel has answered', async () => {
		const gate = deferred<void>();
		const cancelGate = deferred<void>();
		const { client, sent } = pipeServer(gate.promise, cancelGate.promise);
		const controller = new AbortController();

		const call = client.submit({ token: TOKEN, data: 'hello', signal: controller.signal });
		let settled = false;
		const outcome = call.then(
			() => 'resolved',
			(error: unknown) => error
		);
		void outcome.then(() => {
			settled = true;
		});
		await flush();
		controller.abort();
		// No pipe to name yet: nothing but the open has gone
		expect(sent.map((request) => args(request).subcommand)).toEqual(['open']);
		gate.resolve();
		await flush();

		// The cancel has gone and its answer is held: the call waits for it, and no data went
		expect(settled).toBe(false);
		expect(sent.map((request) => args(request).subcommand)).toEqual(['open', 'cancel']);

		// The cancel answers: the call ends, and the close that releases the pipe goes
		cancelGate.resolve();
		await flush();
		expect(settled).toBe(true);
		expect(await outcome).toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent.map((request) => args(request).subcommand)).toEqual(['open', 'cancel', 'close']);
	});
});

describe('the abort listener ends with the call', () => {
	it('is removed on success and on failure, so a reused signal cancels nothing that has ended', async () => {
		let fail = false;
		const { client, sent } = scripted(async (request) => {
			if (args(request).subcommand !== 'process') return { success: true, body: {} };
			return fail ? { success: false, message: 'pipeline failed' } : { success: true, body: { answers: ['ok'] } };
		});
		const controller = new AbortController();
		const added = jest.spyOn(controller.signal, 'addEventListener');
		const removed = jest.spyOn(controller.signal, 'removeEventListener');

		await client.submit({ token: TOKEN, data: 'one', signal: controller.signal });
		fail = true;
		await expect(client.submit({ token: TOKEN, data: 'two', signal: controller.signal })).rejects.toBeInstanceOf(PipeException);

		// Every listener added was removed, the same function each time
		expect(added).toHaveBeenCalledTimes(2);
		expect(removed).toHaveBeenCalledTimes(2);
		expect(removed.mock.calls.map((call) => call[1])).toEqual(added.mock.calls.map((call) => call[1]));

		// Aborted after both calls ended: no cancel goes out
		controller.abort();
		await flush();
		expect(frames(sent, 'cancel')).toEqual([]);
	});

	it('is removed on the pipe path too', async () => {
		const { client, sent } = scripted(async (request) => {
			const subcommand = args(request).subcommand;
			if (subcommand === 'open') return { success: true, body: { pipeId: 7 } };
			if (subcommand === 'close') return { success: true, body: { answers: ['ok'] } };
			return { success: true, body: {} };
		}, []);
		const controller = new AbortController();
		const added = jest.spyOn(controller.signal, 'addEventListener');
		const removed = jest.spyOn(controller.signal, 'removeEventListener');

		expect(await client.submit({ token: TOKEN, data: 'one', signal: controller.signal })).toEqual({ answers: ['ok'] });
		expect(removed.mock.calls.map((call) => call[1])).toEqual(added.mock.calls.map((call) => call[1]));

		controller.abort();
		await flush();
		expect(frames(sent, 'cancel')).toEqual([]);
	});
});

describe('the call waits for the answer of the cancel, not of the request', () => {
	it('the call waits for the cancel answer and not for the request', async () => {
		const cancelAnswer = deferred<Packet>();
		const { client, sent } = scripted(async (request) => {
			const subcommand = args(request).subcommand;
			// Never answered: the call must not wait for it
			if (subcommand === 'process') return new Promise<Packet>(() => undefined);
			if (subcommand === 'cancel') return cancelAnswer.promise;
			return { success: true, body: {} };
		});
		const controller = new AbortController();

		let settled = false;
		const outcome = client.submit({ token: TOKEN, data: 'hello', signal: controller.signal }).then(
			() => 'resolved',
			(error: unknown) => error
		);
		void outcome.then(() => (settled = true));
		await flush();
		controller.abort();
		await flush();
		// The answer of the cancel is out: the call waits for it
		expect(settled).toBe(false);
		cancelAnswer.resolve({ success: true, body: { cancelled: true } });
		await flush();
		expect(settled).toBe(true);
		expect(await outcome).toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(sent.map((request) => args(request).subcommand)).toEqual(['process', 'cancel']);
	});
});

/** One case of the fixture both SDKs run (`fixtures/request_cancel.json`, see its `about`). */
interface SharedCase {
	name: string;
	path: 'one-frame' | 'pipe' | 'stream';
	signalWhile: 'process' | 'open' | 'write' | 'close' | null;
	cancelAnswer: 'accepted' | 'refused' | 'timeout' | 'never';
	requestAnswer: 'held' | 'result' | 'refused';
	closeAnswer?: 'held';
	requestTimeout?: number | null;
	cancelTimeout?: number;
	frames: string[];
	returns: { code?: string; result?: boolean; message?: string };
}

/** The fixture both SDKs run, as `request_cancel.json` holds it. */
interface SharedFixture {
	result: Packet;
	cancelAnswerMs: number;
	cases: SharedCase[];
}

/** The cases both SDKs run: `test_request_cancel.py` reads the same file. */
const SHARED: SharedFixture = JSON.parse(readFileSync(join(__dirname, '../../client-python/tests/fixtures/request_cancel.json'), 'utf8'));

/**
 * The server a shared case describes, on a client whose requests and stream events are recorded.
 *
 * @param shared - The case
 * @returns The client, every frame in the order sent, the open's gate, the requests the server holds, and the timeouts the cancels went with
 */
function sharedServer(shared: SharedCase): { client: RocketRideClient; sent: Packet[]; open: Deferred<void>; held: Array<(answer: Packet) => void>; cancelTimeouts: Array<number | undefined> } {
	const open = deferred<void>();
	const held: Array<(answer: Packet) => void> = [];
	const cancelTimeouts: Array<number | undefined> = [];
	const pipe = shared.path !== 'one-frame';
	const features = { 'one-frame': ['process'], pipe: [], stream: [FEATURE_STREAM] }[shared.path];
	const { client, sent } = scripted(
		async (request, timeout) => {
			const subcommand = args(request).subcommand;
			if (subcommand === 'open') {
				if (shared.signalWhile === 'open') await open.promise;
				return { success: true, body: { pipeId: 7, traceId: '1.2.9' } };
			}
			if (subcommand === 'process' || subcommand === 'write') {
				if (shared.requestAnswer === 'refused') return { success: false, message: 'frame 3 never arrived' };
				return new Promise<Packet>((resolve) => held.push(resolve));
			}
			if (subcommand === 'cancel') {
				cancelTimeouts.push(timeout);
				// Too late to stop: the request answers with its result as the cancel is refused
				if (shared.requestAnswer === 'result') for (const settle of held.splice(0)) settle({ success: true, body: pipe ? {} : SHARED.result });
				if (shared.cancelAnswer === 'refused') {
					// A held close is in its close pass: it answers as the cancel is refused
					if (shared.closeAnswer === 'held') for (const settle of held.splice(0)) settle({ success: true, body: SHARED.result });
					return { success: false, message: 'Cancel request is too late: its close has begun' };
				}
				if (shared.cancelAnswer === 'timeout') throw new Error('Request timed out after 50ms');
				if (shared.cancelAnswer === 'never') {
					// As the client's request does: with no timeout it waits for good, with one it runs out
					if (timeout === undefined) return new Promise<Packet>(() => undefined);
					throw new Error(`Request timed out after ${timeout}ms`);
				}
				return { success: true, body: { cancelled: true } };
			}
			if (subcommand === 'close') {
				if (shared.closeAnswer === 'held') return new Promise<Packet>((resolve) => held.push(resolve));
				return shared.cancelAnswer === 'refused' ? { success: true, body: SHARED.result } : CANCELLED;
			}
			return { success: true, body: {} };
		},
		features,
		undefined,
		shared.requestTimeout ?? undefined
	);
	// The bound on the answer of a cancel without a request timeout (CANCEL_ANSWER_MS), set to the fixture's
	(client as unknown as { _cancelAnswerMs: number })._cancelAnswerMs = SHARED.cancelAnswerMs;
	// A stream's events have no answer: recorded where the requests are
	(client as unknown as { _sendFrame: (event: Packet) => Promise<void> })._sendFrame = async (event: Packet) => {
		sent.push(event);
	};
	return { client, sent, open, held, cancelTimeouts };
}

/** Every frame sent, in order: a request by its subcommand, a stream event by its event name. */
function names(sent: Packet[]): unknown[] {
	return sent.map((frame) => (frame.type === 'event' ? frame.event : args(frame).subcommand));
}

describe('a cancelled call ends as the shared case says', () => {
	it.each(SHARED.cases.map((shared) => [shared.name, shared] as const))('%s', async (_name, shared) => {
		const { client, sent, open, held, cancelTimeouts } = sharedServer(shared);
		const controller = new AbortController();
		const data = shared.path === 'stream' ? new Uint8Array(STREAM_CHUNK + 1) : 'hello';

		let settled = false;
		const outcome = client.submit({ token: TOKEN, data, signal: controller.signal }).then(
			(result: unknown) => ({ result }),
			(error: unknown) => ({ error })
		);
		void outcome.then(() => (settled = true));
		await flush();
		if (shared.signalWhile !== null) {
			expect(names(sent)[names(sent).length - 1]).toBe(shared.signalWhile);
			controller.abort();
			if (shared.signalWhile === 'open') open.resolve();
		}
		await flush();
		// Ended, though the requests the server holds have not answered
		expect(settled).toBe(true);
		// They answer now, as a landed cancel makes them: the call has nothing left to take from them
		for (const settle of held.splice(0)) settle(CANCELLED);
		await flush();

		expect(names(sent)).toEqual(shared.frames);
		if (shared.cancelTimeout !== undefined) {
			// The cancel went with the client's request timeout, or CANCEL_ANSWER_MS without one
			expect(cancelTimeouts).toEqual([shared.cancelTimeout]);
		}
		const ended = await outcome;
		if (shared.returns.result) {
			expect(ended).toEqual({ result: SHARED.result });
			return;
		}
		if (shared.returns.code !== undefined) {
			expect(ended).toMatchObject({ error: { name: 'PipeException', code: shared.returns.code } });
		}
		if (shared.returns.message !== undefined) {
			expect('error' in ended ? String(ended.error) : 'resolved').toContain(shared.returns.message);
		}
	});
});

describe('what a cancelled call leaves behind', () => {
	it.each([['one-frame'], ['pipe']] as const)('a cancelled call releases its SSE callback at once (%s)', async (path) => {
		// Held: neither the request nor the close that releases the pipe answers while the test looks
		const { client } = scripted(
			async (request) => {
				const subcommand = args(request).subcommand;
				if (subcommand === 'open') return { success: true, body: { pipeId: 7, traceId: '1.2.9' } };
				if (subcommand === 'process' || subcommand === 'write' || subcommand === 'close') return new Promise<Packet>(() => undefined);
				return { success: true, body: { cancelled: true } };
			},
			path === 'one-frame' ? ['process'] : []
		);
		// The client's private registry of a one-frame request's callback (the pipe's two maps are its public ones)
		const listening = client as unknown as { _sseRequestCallbacks: Map<number, unknown> };
		const registered = (): number[] => [listening._sseRequestCallbacks.size, client._ssePipeCallbacks.size, client._sseTraceCallbacks.size];
		const controller = new AbortController();
		const onSSE = async (): Promise<void> => undefined;

		const call = client.submit({ token: TOKEN, data: 'hello', onSSE, signal: controller.signal });
		await flush();
		expect(registered().some((size) => size > 0)).toBe(true);
		controller.abort();
		await expect(call).rejects.toMatchObject({ code: 'TASK_CANCELLED' });
		// Ended cancelled, its request and its close still out: nothing of the call is listening
		expect(registered()).toEqual([0, 0, 0]);
	});

	it.each([
		['one request', ['process']],
		['pipe', []],
	] as const)('a cancelled call leaves nothing pending once the cancel bound runs out (%s)', async (_name, features) => {
		const sent: Packet[] = [];
		const client = new RocketRideClient({ env: {}, persist: false });
		// The private seams: what the server named at login, the bound, the transport, and the pending requests
		const seams = client as unknown as {
			_connectResult: Packet;
			_cancelAnswerMs: number;
			_transport: { isConnected: () => boolean; send: (message: Packet) => Promise<void> };
			_pendingRequests: Map<number, unknown>;
		};
		seams._connectResult = { serverFeatures: [...features] };
		seams._cancelAnswerMs = 20;
		seams._transport = {
			isConnected: () => true,
			send: async (message: Packet) => {
				sent.push(message);
				// Only the open and the close that releases the pipe are answered; the request and the cancel never are
				const subcommand = args(message).subcommand;
				const answer = subcommand === 'open' ? { success: true, body: { pipeId: 7, traceId: '1.2.9' } } : subcommand === 'close' ? { success: false, message: 'Pipe 7: the request was cancelled' } : undefined;
				const seq = message.seq;
				if (answer !== undefined && typeof seq === 'number') queueMicrotask(() => void client.onReceive({ type: 'response', seq: 0, request_seq: seq, ...answer }));
			},
		};
		const controller = new AbortController();

		const outcome = client.submit({ token: TOKEN, data: 'hi', signal: controller.signal }).then(
			() => 'resolved',
			(error: unknown) => error
		);
		await flush();
		controller.abort();
		// The bound runs out (20 ms), and the close the call leaves behind goes
		await new Promise((resolve) => setTimeout(resolve, 80));
		await flush();

		expect(await outcome).toMatchObject({ name: 'PipeException', code: 'TASK_CANCELLED' });
		expect(String(await outcome)).toContain('did not confirm the cancel');
		expect(seams._pendingRequests.size).toBe(0);
		expect(sent.map((message) => args(message).subcommand)).toEqual(features.length > 0 ? ['process', 'cancel'] : ['open', 'write', 'cancel', 'close']);
	});
});
