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
 * A refused monitor restore (R403), offline: the client logs in over a fake
 * browser WebSocket, the test answers its requests, and fake timers drive the
 * retries. After a login the client replays every monitor; a key whose
 * restore the server refused is reported and asked for again, with a doubling
 * wait, until it lands, the key is dropped, the connection ends, a newer
 * restore replaces it, the refusal says asking again cannot help, or the
 * sixth retry is refused.
 */

import { RocketRideClient } from '../src/client';
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks, lifecycleRequests, loginOutcome } from './lifecycleSocket';

/** The private retry registry a test reads to tell whether a key still has a retry pending. */
type RetryInternals = { _monitorRetries: Map<string, unknown> };

describe('a refused monitor restore (R403)', () => {
	let originalWindow: PropertyDescriptor | undefined;
	let originalWebSocket: PropertyDescriptor | undefined;
	let clients: RocketRideClient[];

	beforeEach(() => {
		originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
		originalWebSocket = Object.getOwnPropertyDescriptor(globalThis, 'WebSocket');
		Object.defineProperty(globalThis, 'window', { configurable: true, value: { WebSocket: LifecycleBrowserWebSocket } });
		Object.defineProperty(globalThis, 'WebSocket', { configurable: true, value: LifecycleBrowserWebSocket });
		LifecycleBrowserWebSocket.instances = [];
		LifecycleBrowserWebSocket.requests = [];
		clients = [];
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
	});

	afterEach(async () => {
		for (const client of clients) await client.detach().catch(() => undefined);
		jest.clearAllTimers();
		jest.useRealTimers();
		for (const socket of LifecycleBrowserWebSocket.instances) {
			socket.onopen = null;
			socket.onmessage = null;
			socket.onclose = null;
			socket.onerror = null;
		}
		if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
		else Reflect.deleteProperty(globalThis, 'window');
		if (originalWebSocket) Object.defineProperty(globalThis, 'WebSocket', originalWebSocket);
		else Reflect.deleteProperty(globalThis, 'WebSocket');
	});

	/**
	 * A client over the fake socket, detached after the test.
	 *
	 * @param config - Extra client config.
	 * @returns The client.
	 */
	function makeClient(config: ConstructorParameters<typeof RocketRideClient>[0] = {}): RocketRideClient {
		const client = new RocketRideClient({ uri: 'https://one.example.test', requestTimeout: 5_000, ...config });
		clients.push(client);
		return client;
	}

	/**
	 * Logs in with one monitor whose restore the server refuses.
	 *
	 * @param config - Extra client config.
	 * @param fields - Extra fields on the refusal (a `code`).
	 * @returns The client, its socket and the debug lines it reported.
	 */
	async function loginWithRefusedRestore(
		config: ConstructorParameters<typeof RocketRideClient>[0] = {},
		fields: Record<string, unknown> = {},
	): Promise<{ client: RocketRideClient; socket: LifecycleBrowserWebSocket; debug: string[] }> {
		const debug: string[] = [];
		const client = makeClient({ onDebugMessage: (message) => debug.push(message), ...config });
		await client.addMonitor({ token: 'refused-monitor' }, ['output']);
		const login = loginOutcome(client.login('refused-restore-key'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('refused-restore'));
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(1);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[0].message, {}, false, fields);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		return { client, socket, debug };
	}

	/** Moves the fake clock on and lets the retry's request go out. */
	async function advance(ms: number): Promise<void> {
		jest.advanceTimersByTime(ms);
		await flushLifecycleMicrotasks(20);
	}

	/**
	 * Waits out one retry's wait exactly: nothing goes out a millisecond early, one request goes out on time.
	 *
	 * @param socket - The socket the retry goes out on.
	 * @param wait - The expected wait, in ms.
	 * @returns The retry's request.
	 */
	async function expectRetryAfter(socket: LifecycleBrowserWebSocket, wait: number): Promise<ReturnType<typeof lifecycleRequests>[number]> {
		const before = lifecycleRequests('rrext_monitor', socket).length;
		await advance(wait - 1);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(before);
		await advance(1);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(before + 1);
		return lifecycleRequests('rrext_monitor', socket)[before];
	}

	it('reports the refusal and asks again with a doubling wait until it lands, then stops', async () => {
		const { socket, debug } = await loginWithRefusedRestore();
		expect(debug.some((line) => line.includes('t:refused-monitor was not restored') && line.includes('asking again in 1 s'))).toBe(true);

		const first = await expectRetryAfter(socket, 1_000);
		expect(first.message.arguments?.types).toEqual(['output']);
		socket.respond(first.message, {}, false);
		await flushLifecycleMicrotasks(20);
		expect(debug.some((line) => line.includes('asking again in 2 s'))).toBe(true);

		const second = await expectRetryAfter(socket, 2_000);
		socket.respond(second.message, {});
		await flushLifecycleMicrotasks(20);
		expect(debug.some((line) => line.includes('t:refused-monitor restored on a retry'))).toBe(true);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
	});

	it('gives up after the sixth retry is refused, at 1, 2, 4, 8, 16 and 30 s, and says so once', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore();
		for (const wait of [1_000, 2_000, 4_000, 8_000, 16_000, 30_000]) {
			const retry = await expectRetryAfter(socket, wait);
			socket.respond(retry.message, {}, false);
			await flushLifecycleMicrotasks(20);
		}
		const givingUp = debug.filter((line) => line.includes('t:refused-monitor was not restored after 6 attempts') && line.includes('giving up until the next login'));
		expect(givingUp).toHaveLength(1);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);

		await advance(600_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(7);
	});

	it('does not ask again when the restore is refused as not registered', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore({}, { code: 'TASK_NOT_REGISTERED' });
		expect(debug.filter((line) => line.includes('asking again cannot help (TASK_NOT_REGISTERED)'))).toHaveLength(1);
		expect(debug.some((line) => line.includes('asking again in'))).toBe(false);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(1);
	});

	it('stops when a retry is refused as not registered', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore();
		const first = await expectRetryAfter(socket, 1_000);
		socket.respond(first.message, {}, false, { code: 'TASK_NOT_REGISTERED' });
		await flushLifecycleMicrotasks(20);
		expect(debug.filter((line) => line.includes('asking again cannot help (TASK_NOT_REGISTERED)'))).toHaveLength(1);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(2);
	});

	it('stops when the key is dropped', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const removal = client.removeMonitor({ token: 'refused-monitor' }, ['output']);
		await flushLifecycleMicrotasks(20);
		const unsubscribe = lifecycleRequests('rrext_monitor', socket)[1];
		expect(unsubscribe.message.arguments?.types).toEqual([]);
		socket.respond(unsubscribe.message, {});
		await removal;

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(2);
	});

	it('ends the pending retry when the connection drops, leaving no timer behind', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const internals = client as unknown as RetryInternals;
		expect(internals._monitorRetries.size).toBe(1);
		socket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks(20);
		// The disconnect itself ends the retry: no entry and no timer wait for the clock
		expect(internals._monitorRetries.size).toBe(0);
		expect(jest.getTimerCount()).toBe(0);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor')).toHaveLength(1);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);
	});

	it('stops when a later subscribe for the key lands, so the key is never asked for twice', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		const subscribe = lifecycleRequests('rrext_monitor', socket)[1];
		expect(subscribe.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(subscribe.message, {});
		await add;

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(2);
	});

	it('discards the answer of a retry cancelled while its request is in flight, and asks no more', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);

		// clearAllMonitors ends every retry at once, while the retry's request is unanswered
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		const linesBefore = debug.length;

		// The cancelled retry's refusal comes back: it is neither reported nor retried
		socket.respond(inFlight.message, {}, false);
		await flushLifecycleMicrotasks(20);
		expect(debug.slice(linesBefore).some((line) => line.includes('refused-monitor'))).toBe(false);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);

		// Then, in the key's turn, the unsubscribe
		const unsubscribe = lifecycleRequests('rrext_monitor', socket)[2];
		expect(unsubscribe.message.arguments?.types).toEqual([]);
		socket.respond(unsubscribe.message, {});
		await clear;

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
	});

	it('sends a key\'s requests one at a time, each with the types the key holds when it goes out (T6)', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);

		// A subscribe for the key while the retry is unanswered waits its turn: the server would
		// otherwise finish the two in any order and keep whichever type set came last
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(2);

		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
		const subscribe = lifecycleRequests('rrext_monitor', socket)[2];
		expect(subscribe.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(subscribe.message, {});
		await add;

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
	});

	it('a subscribe for the key behind its unanswered restore leaves no retry when the restore is refused (T2/T3)', async () => {
		const debug: string[] = [];
		const client = makeClient({ onDebugMessage: (message) => debug.push(message) });
		await client.addMonitor({ token: 'refused-monitor' }, ['output']);
		const login = loginOutcome(client.login('refused-restore-key'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('refused-restore'));
		await flushLifecycleMicrotasks(20);
		const restore = lifecycleRequests('rrext_monitor', socket)[0];

		// The subscribe comes while the restore is unanswered: it waits for the restore's answer
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(1);
		socket.respond(restore.message, {}, false);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		await flushLifecycleMicrotasks(20);

		// Then it goes out with every type and lands, which ends the retry the refusal began
		const subscribe = lifecycleRequests('rrext_monitor', socket)[1];
		expect(subscribe.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(subscribe.message, {});
		await add;
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(2);
	});

	it('a restore superseded by clearAllMonitors subscribes no further key (T1)', async () => {
		const client = makeClient();
		await client.addMonitor({ token: 'key-a' }, ['output']);
		await client.addMonitor({ token: 'key-b' }, ['output']);
		const login = loginOutcome(client.login('superseded-restore-key'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('superseded-restore'));
		await flushLifecycleMicrotasks(20);
		const restoreA = lifecycleRequests('rrext_monitor', socket)[0];
		expect(restoreA.message.arguments?.token).toBe('key-a');

		// clearAllMonitors while key A's restore is unanswered
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		socket.respond(restoreA.message, {});
		await flushLifecycleMicrotasks(20);
		for (let answered = 1; answered < 8; answered += 1) {
			const next = lifecycleRequests('rrext_monitor', socket)[answered];
			if (!next) break;
			socket.respond(next.message, {});
			await flushLifecycleMicrotasks(20);
		}
		await clear;
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		// Key B is never subscribed again after the clear: its one request is the unsubscribe
		const forB = lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'key-b');
		expect(forB.map((request) => request.message.arguments?.types)).toEqual([[]]);
	});

	it('attach() to another endpoint ends the pending retry before the old transport goes (T4)', async () => {
		const { client } = await loginWithRefusedRestore();
		const internals = client as unknown as RetryInternals;
		expect(internals._monitorRetries.size).toBe(1);
		const attach = client.attach('https://two.example.test');
		await flushLifecycleMicrotasks(20);
		expect(internals._monitorRetries.size).toBe(0);
		const second = LifecycleBrowserWebSocket.instances[1];
		second.open();
		await attach;

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', second)).toHaveLength(0);
	});

	it('logout() ends the pending retry, so nothing asks after the deauth (T5)', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const internals = client as unknown as RetryInternals;
		expect(internals._monitorRetries.size).toBe(1);
		const logout = client.logout();
		expect(internals._monitorRetries.size).toBe(0);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logout;

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(1);
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.OPEN);
	});

	it('keeps asking when the caller\'s debug callback throws', async () => {
		const unhandled: unknown[] = [];
		const onUnhandled = (reason: unknown): void => {
			unhandled.push(reason);
		};
		process.on('unhandledRejection', onUnhandled);
		try {
			const { socket } = await loginWithRefusedRestore({
				// Throws on every line about the monitor, the reports R403 adds included
				onDebugMessage: (message) => {
					if (message.includes('refused-monitor')) throw new Error('debug callback failed');
				},
			});
			const first = await expectRetryAfter(socket, 1_000);
			socket.respond(first.message, {}, false);
			await flushLifecycleMicrotasks(20);
			const second = await expectRetryAfter(socket, 2_000);
			socket.respond(second.message, {});
			await flushLifecycleMicrotasks(20);

			await advance(120_000);
			expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
			expect(unhandled).toEqual([]);
		} finally {
			process.off('unhandledRejection', onUnhandled);
		}
	});

	it('a reconnect replaces the old retry with its own restore', async () => {
		const { socket } = await loginWithRefusedRestore({ persist: true });
		socket.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks(20);
		await advance(250);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
		const second = LifecycleBrowserWebSocket.instances[1];
		second.open();
		await flushLifecycleMicrotasks();
		second.respond(lifecycleRequests('auth', second)[0].message, connectResult('refused-restore-again'));
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', second)).toHaveLength(1);
		second.respond(lifecycleRequests('rrext_monitor', second)[0].message, {});
		await flushLifecycleMicrotasks(20);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor')).toHaveLength(2);
	});
});
