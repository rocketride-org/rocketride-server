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
 * A refused monitor restore, offline: the client logs in over a fake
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
	 * @param token - The monitor key's token (an address-like name by default; or a control id).
	 * @returns The client, its socket and the debug lines it reported.
	 */
	async function loginWithRefusedRestore(
		config: ConstructorParameters<typeof RocketRideClient>[0] = {},
		fields: Record<string, unknown> = {},
		token = 'refused-monitor',
	): Promise<{ client: RocketRideClient; socket: LifecycleBrowserWebSocket; debug: string[] }> {
		const debug: string[] = [];
		const client = makeClient({ onDebugMessage: (message) => debug.push(message), ...config });
		await client.addMonitor({ token }, ['output']);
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

	/**
	 * Logs in with the given monitors and answers the login replay with success.
	 *
	 * @param monitors - Each monitor's token and types, in the order they are added.
	 * @returns The client, its socket, and the monitor requests sent for one token.
	 */
	async function loginWith(monitors: Array<[string, string[]]>): Promise<{ client: RocketRideClient; socket: LifecycleBrowserWebSocket; forKey: (token: string) => ReturnType<typeof lifecycleRequests> }> {
		const client = makeClient();
		for (const [token, types] of monitors) await client.addMonitor({ token }, types);
		const login = loginOutcome(client.login('monitors'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('monitors'));
		await flushLifecycleMicrotasks(20);
		for (let i = 0; i < lifecycleRequests('rrext_monitor', socket).length; i += 1) {
			socket.respond(lifecycleRequests('rrext_monitor', socket)[i].message, {});
			await flushLifecycleMicrotasks(20);
		}
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		const forKey = (token: string): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === token);
		return { client, socket, forKey };
	}

	/**
	 * Answers with success every request in the list from `from` on, including any the answers send.
	 *
	 * @param socket - The socket.
	 * @param requests - Reads the requests (again after every answer).
	 * @param from - The first index to answer.
	 */
	async function answerFrom(socket: LifecycleBrowserWebSocket, requests: () => ReturnType<typeof lifecycleRequests>, from: number): Promise<void> {
		for (let i = from; i < requests().length; i += 1) {
			socket.respond(requests()[i].message, {});
			await flushLifecycleMicrotasks(20);
		}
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

	it('does not ask again when a control id\'s restore is refused for want of permission, and says so once', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore({}, { code: 'TASK_PERMISSION_DENIED' }, `=control/${'a'.repeat(32)}`);
		expect(debug.filter((line) => line.includes('asking again cannot help (TASK_PERMISSION_DENIED)'))).toHaveLength(1);
		expect(debug.some((line) => line.includes('asking again in'))).toBe(false);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(1);
	});

	it('an address key refused for want of permission is asked for again, then reported as having run out', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore({}, { code: 'TASK_PERMISSION_DENIED' });
		expect(debug.some((line) => line.includes('t:refused-monitor was not restored') && line.includes('asking again in 1 s'))).toBe(true);
		for (const wait of [1_000, 2_000, 4_000, 8_000, 16_000, 30_000]) {
			const retry = await expectRetryAfter(socket, wait);
			socket.respond(retry.message, {}, false, { code: 'TASK_PERMISSION_DENIED' });
			await flushLifecycleMicrotasks(20);
		}
		expect(debug.filter((line) => line.includes('not restored after 6 attempts') && line.includes('giving up until the next login'))).toHaveLength(1);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);
		await advance(600_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(7);
	});

	it('F77: a refused add takes back only its own reference, so a later add of the same type keeps it', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const key = { token: 'other-monitor' };
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'other-monitor');
		const registry = (client as unknown as { _monitorKeys: Map<string, Map<string, number>> })._monitorKeys;

		// add A (unanswered), add A again (lands), then the first is refused: A stays, once
		const first = client.addMonitor(key, ['output']);
		const second = client.addMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[1].message, {});
		await second;
		socket.respond(forKey()[0].message, {}, false);
		await expect(first).rejects.toBeDefined();
		expect(registry.get('t:other-monitor')?.get('output')).toBe(1);
		// The two adds overlapped, so the drain sends the registry's set once
		await flushLifecycleMicrotasks(20);
		expect(forKey()[2].message.arguments?.types).toEqual(['output']);
		socket.respond(forKey()[2].message, {});
		await flushLifecycleMicrotasks(20);

		// add A (unanswered), remove A (lands), add A (lands), then the first is refused: the later add keeps A
		const third = client.addMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		const remove = client.removeMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[4].message, {});
		await remove;
		const fourth = client.addMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[5].message, {});
		await fourth;
		socket.respond(forKey()[3].message, {}, false);
		await expect(third).rejects.toBeDefined();
		expect(Object.fromEntries(registry.get('t:other-monitor') ?? [])).toEqual({ output: 1, flow: 1 });
		// The later add carried the registry's set, and the drain after the overlap sends it once more
		expect(forKey()[5].message.arguments?.types).toEqual(['output', 'flow']);
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, forKey, 6);
		expect(forKey()[forKey().length - 1].message.arguments?.types).toEqual(['output', 'flow']);

		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('N2: a remove gives up a landed reference, so a refused add takes back its own and none is stranded', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const key = { token: 'other-monitor' };
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'other-monitor');
		const registry = (client as unknown as { _monitorKeys: Map<string, Map<string, number>> })._monitorKeys;

		// A's add (unanswered), B's add of the same type (lands), B's remove (lands), then A's add is refused
		const first = client.addMonitor(key, ['output']);
		const second = client.addMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[1].message, {});
		await second;
		const remove = client.removeMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		// The remove went out while A's add was unanswered, so it still carried A's type
		expect(forKey()[2].message.arguments?.types).toEqual(['output']);
		socket.respond(forKey()[2].message, {});
		await remove;
		socket.respond(forKey()[0].message, {}, false);
		await expect(first).rejects.toBeDefined();
		await flushLifecycleMicrotasks(20);

		// No reference is left without a caller, and the key's set goes once more, now empty
		expect(registry.has('t:other-monitor')).toBe(false);
		expect(forKey()[3]?.message.arguments?.types).toEqual([]);
		socket.respond(forKey()[3].message, {});
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('a resync after a refused add that a newer add overtook is followed by the key\'s current set', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const key = { token: 'other-monitor' };
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'other-monitor');
		const registry = (client as unknown as { _monitorKeys: Map<string, Map<string, number>> })._monitorKeys;

		// A's add (unanswered), B's add of the same type (lands), B's remove (lands), then A's add is refused: the resync sends []
		const first = client.addMonitor(key, ['output']);
		const second = client.addMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[1].message, {});
		await second;
		const remove = client.removeMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[2].message, {});
		await remove;
		socket.respond(forKey()[0].message, {}, false);
		await expect(first).rejects.toBeDefined();
		await flushLifecycleMicrotasks(20);
		expect(forKey()[3]?.message.arguments?.types).toEqual([]);

		// C's add of flow goes out and lands while the resync is unanswered; the server then finishes the resync last
		const third = client.addMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		expect(forKey()[4].message.arguments?.types).toEqual(['flow']);
		socket.respond(forKey()[4].message, {});
		await third;
		socket.respond(forKey()[3].message, {});
		await flushLifecycleMicrotasks(20);

		// The server's last word for the key was the resync's []: the key's current set goes once more
		expect(Object.fromEntries(registry.get('t:other-monitor') ?? [])).toEqual({ flow: 1 });
		expect(forKey()).toHaveLength(6);
		expect(forKey()[5].message.arguments?.types).toEqual(['flow']);
		socket.respond(forKey()[5].message, {});
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('a retry that carried a refused add\'s type and is answered after the refusal is followed by the key\'s set without it', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'refused-monitor');
		// The add is unanswered when the retry goes out, so the retry carries its type
		const add = client.addMonitor({ token: 'refused-monitor' }, ['flow']);
		await flushLifecycleMicrotasks(20);
		const retry = await expectRetryAfter(socket, 1_000);
		expect(retry.message.arguments?.types).toEqual(['output', 'flow']);
		socket.respond(forKey()[1].message, {}, false);
		await expect(add).rejects.toBeDefined();
		await flushLifecycleMicrotasks(20);
		// The retry lands after the refusal: the server holds flow, which nobody holds any more
		socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, forKey, 3);
		expect(forKey().length).toBeGreaterThan(3);
		expect(forKey()[forKey().length - 1].message.arguments?.types).toEqual(['output']);
	});

	it('a resync waits until no request for its key is unanswered, so it never carries an add that is then refused', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'refused-monitor');
		const retry = await expectRetryAfter(socket, 1_000);
		const add = client.addMonitor({ token: 'refused-monitor' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		expect(forKey()[2].message.arguments?.types).toEqual(['output', 'flow']);
		// The retry is answered while the add is unanswered: nothing goes out, though the server's set is not the registry's
		socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
		expect(forKey()).toHaveLength(3);
		// The add is refused and the key drains. The retry and the add overlapped, so the registry's set goes once,
		// without the refused type
		socket.respond(forKey()[2].message, {}, false);
		await add;
		await flushLifecycleMicrotasks(20);
		expect(forKey()).toHaveLength(4);
		expect(forKey()[3].message.arguments?.types).toEqual(['output']);
		await answerFrom(socket, forKey, 3);
		await advance(120_000);
		expect(forKey()).toHaveLength(4);
	});

	it('a login restore that carried an add\'s type and was answered before the add\'s refusal is followed by the key\'s set without it', async () => {
		const client = makeClient();
		await client.addMonitor({ token: 'key-a' }, ['a']);
		await client.addMonitor({ token: 'key-b' }, ['b']);
		const login = loginOutcome(client.login('restore-before-refusal'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('restore-before-refusal'));
		await flushLifecycleMicrotasks(20);
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'key-b');
		// The replay is still on the first key when the add for the second goes out
		const add = client.addMonitor({ token: 'key-b' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[0].message, {});
		await flushLifecycleMicrotasks(20);
		// The replay reaches the second key and carries the add's type; it lands, then the add is refused
		expect(forKey()[1].message.arguments?.types).toEqual(['b', 'flow']);
		socket.respond(forKey()[1].message, {});
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		socket.respond(forKey()[0].message, {}, false);
		await add;
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, forKey, 2);
		expect(forKey().length).toBeGreaterThan(2);
		expect(forKey()[forKey().length - 1].message.arguments?.types).toEqual(['b']);
	});

	it('two adds of one type refused in turn, after a retry that carried the first was answered, leave the key\'s set without it', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'refused-monitor');
		const first = client.addMonitor({ token: 'refused-monitor' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		const retry = await expectRetryAfter(socket, 1_000);
		expect(retry.message.arguments?.types).toEqual(['output', 'flow']);
		socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
		const second = client.addMonitor({ token: 'refused-monitor' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		// The first is refused while the second still holds flow, then the second is refused too
		socket.respond(forKey()[1].message, {}, false);
		await first;
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[3].message, {}, false, { code: 'TASK_NOT_REGISTERED' });
		await second;
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, forKey, 4);
		expect(forKey().length).toBeGreaterThan(4);
		expect(forKey()[forKey().length - 1].message.arguments?.types).toEqual(['output']);
	});

	/**
	 * A login restore and an add for one key in flight together, answered in the given order.
	 *
	 * @param restoreFirst - Whether the restore is answered first (the add last) or the add first.
	 * @returns The key's requests.
	 */
	async function restoreAndAddOverlap(restoreFirst: boolean): Promise<ReturnType<typeof lifecycleRequests>> {
		const client = makeClient();
		await client.addMonitor({ token: 'key-o' }, ['a']);
		const login = loginOutcome(client.login('overlap'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('overlap'));
		await flushLifecycleMicrotasks(20);
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'key-o');
		const add = client.addMonitor({ token: 'key-o' }, ['b']);
		await flushLifecycleMicrotasks(20);
		expect(forKey().map((request) => request.message.arguments?.types)).toEqual([['a'], ['a', 'b']]);
		const [restore, sent] = forKey();
		socket.respond((restoreFirst ? restore : sent).message, {});
		await flushLifecycleMicrotasks(20);
		socket.respond((restoreFirst ? sent : restore).message, {});
		await add;
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		await flushLifecycleMicrotasks(20);
		return forKey();
	}

	it('a restore and an add that overlapped are followed by the registry\'s set, even when the last answer matches it', async () => {
		// The server may commit the add, then the restore, yet answer the restore first: it holds [a]
		const requests = await restoreAndAddOverlap(true);
		expect(requests).toHaveLength(3);
		expect(requests[2].message.arguments?.types).toEqual(['a', 'b']);
	});

	it('a restore and an add that overlapped, answered in the order sent, are followed by the registry\'s set', async () => {
		const requests = await restoreAndAddOverlap(false);
		expect(requests).toHaveLength(3);
		expect(requests[2].message.arguments?.types).toEqual(['a', 'b']);
	});

	it('a monitor request is not written when a trace callback ends the session just before the write', async () => {
		let client: RocketRideClient | undefined;
		let loggingOut: Promise<void> | undefined;
		client = makeClient({
			onTrace: (traceType, message) => {
				// The first monitor request's trace logs out, before the request is written
				if (traceType === 0 && message.command === 'rrext_monitor' && !loggingOut) loggingOut = client!.logout().catch(() => undefined);
			},
		});
		const login = loginOutcome(client.login('trace-logout'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('trace-logout'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		const add = client.addMonitor({ token: 'key-t' }, ['a']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		expect(loggingOut).toBeDefined();
		expect(lifecycleRequests('deauth', socket)).toHaveLength(1);
		// Nothing went out for the monitor: the session ended in the trace, before the write
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(0);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await loggingOut;
		await add;
	});

	it('a resync that lands with a set the registry no longer holds leaves the key\'s restore retry pending', async () => {
		const debug: string[] = [];
		const client = makeClient({ onDebugMessage: (line) => debug.push(line) });
		await client.addMonitor({ token: 'key-r' }, ['output', 'flow']);
		const login = loginOutcome(client.login('older-resync'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('older-resync'));
		await flushLifecycleMicrotasks(20);
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'key-r');
		// The restore is refused: a retry is due in 1 s
		socket.respond(forKey()[0].message, {}, false);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(1);
		// An add is refused; the key drains with nothing answered, so [output, flow] goes as a resync
		const add = client.addMonitor({ token: 'key-r' }, ['x']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[1].message, {}, false);
		await add;
		await flushLifecycleMicrotasks(20);
		const resync = forKey()[2];
		expect(resync.message.arguments?.types).toEqual(['output', 'flow']);
		// While it is in flight a remove of flow goes out and is refused: the registry holds [output] now
		const remove = client.removeMonitor({ token: 'key-r' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[3].message, {}, false);
		await remove;
		// The older resync lands: the server holds [output, flow], which is not the registry's set
		socket.respond(resync.message, {});
		await flushLifecycleMicrotasks(20);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(1);
		// The follow-up resync of [output] is refused, so the retry is what asks again
		expect(forKey()[4].message.arguments?.types).toEqual(['output']);
		socket.respond(forKey()[4].message, {}, false);
		await flushLifecycleMicrotasks(20);
		const retry = await expectRetryAfter(socket, 1_000);
		expect(retry.message.arguments?.types).toEqual(['output']);
		socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
		expect(debug.some((line) => line.includes('t:key-r restored on a retry'))).toBe(true);
	});

	it('a resync goes to the key its registry entry names, even when the caller changed its key object since', async () => {
		const client = makeClient();
		const key = { projectId: 'proj-p', source: 'src' };
		await client.addMonitor(key, ['a']);
		const login = loginOutcome(client.login('changed-key'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('changed-key'));
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[0].message, {});
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		// The remove goes out for proj-p; the caller then reuses its key object for another project
		const remove = client.removeMonitor(key, ['a']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		key.projectId = 'proj-q';
		socket.respond(lifecycleRequests('rrext_monitor', socket)[1].message, {}, false);
		await remove;
		await flushLifecycleMicrotasks(20);
		// The remove was refused; the resync that follows it up goes to proj-p, the key the registry entry names
		const requests = lifecycleRequests('rrext_monitor', socket);
		expect(requests).toHaveLength(3);
		expect(requests[2].message.arguments).toMatchObject({ projectId: 'proj-p', types: [] });
		socket.respond(requests[2].message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('a resync that lands ends the key\'s pending restore retry', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'refused-monitor');
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(1);
		// An add is refused before the retry's wait ends; the key drains and the server holds nothing, so the
		// registry's set goes as a resync
		const add = client.addMonitor({ token: 'refused-monitor' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[1].message, {}, false);
		await add;
		await flushLifecycleMicrotasks(20);
		expect(forKey()).toHaveLength(3);
		expect(forKey()[2].message.arguments?.types).toEqual(['output']);
		socket.respond(forKey()[2].message, {});
		await flushLifecycleMicrotasks(20);
		// It landed with the registry's set: the retry is over, and never asks
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);
		await advance(120_000);
		expect(forKey()).toHaveLength(3);
	});

	it('a refused add\'s key is brought to the registry\'s set only after a later add still in flight is answered', async () => {
		const { client, socket, forKey } = await loginWith([['key-s', ['x']]]);
		const requests = (): ReturnType<typeof lifecycleRequests> => forKey('key-s');
		const first = client.addMonitor({ token: 'key-s' }, ['a']).catch((error: unknown) => error);
		const second = client.addMonitor({ token: 'key-s' }, ['b']);
		await flushLifecycleMicrotasks(20);
		expect(requests()[1].message.arguments?.types).toEqual(['x', 'a']);
		expect(requests()[2].message.arguments?.types).toEqual(['x', 'a', 'b']);
		// The first add is refused while the second, which carries its type, is in flight
		socket.respond(requests()[1].message, {}, false);
		await first;
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, requests, 3);
		// The server finishes the second add last: it holds a, which nobody holds; the registry's set must follow it
		const before = requests().length;
		socket.respond(requests()[2].message, {});
		await second;
		await flushLifecycleMicrotasks(20);
		expect(requests().length).toBeGreaterThan(before);
		expect(requests()[requests().length - 1].message.arguments?.types).toEqual(['x', 'b']);
		await answerFrom(socket, requests, before);
	});

	it('a refused remove that empties a key is followed by [] so the server drops it too', async () => {
		const { client, socket, forKey } = await loginWith([['key-s', ['a']]]);
		const requests = (): ReturnType<typeof lifecycleRequests> => forKey('key-s');
		const remove = client.removeMonitor({ token: 'key-s' }, ['a']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		expect(requests()[1].message.arguments?.types).toEqual([]);
		socket.respond(requests()[1].message, {}, false);
		await remove;
		await flushLifecycleMicrotasks(20);
		// The registry dropped the key; the server still holds a
		expect(requests()).toHaveLength(3);
		expect(requests()[2].message.arguments?.types).toEqual([]);
		await answerFrom(socket, requests, 2);
	});

	it('a clear that skipped a key an unanswered add put back sends it [] once the add is refused', async () => {
		const { client, socket, forKey } = await loginWith([
			['key-a', ['a']],
			['key-b', ['b']],
		]);
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		expect(forKey('key-a')[1].message.arguments?.types).toEqual([]);
		// The add puts the second key back while the clear's [] for the first is unanswered
		const add = client.addMonitor({ token: 'key-b' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey('key-a')[1].message, {});
		await clear;
		// The clear skipped the second key; the add is then refused
		expect(forKey('key-b')).toHaveLength(2);
		socket.respond(forKey('key-b')[1].message, {}, false);
		await add;
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, () => forKey('key-b'), 2);
		expect(forKey('key-b').length).toBeGreaterThan(2);
		expect(forKey('key-b')[forKey('key-b').length - 1].message.arguments?.types).toEqual([]);
	});

	it('a clear that skipped a key whose emptying remove was unanswered sends it [] once the remove is refused', async () => {
		const { client, socket, forKey } = await loginWith([
			['key-a', ['a']],
			['key-b', ['b']],
		]);
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		// The second key is added (and lands) and removed again while the clear's [] for the first is unanswered
		const add = client.addMonitor({ token: 'key-b' }, ['flow']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey('key-b')[1].message, {});
		await add;
		const remove = client.removeMonitor({ token: 'key-b' }, ['flow']).catch((error: unknown) => error);
		await flushLifecycleMicrotasks(20);
		expect(forKey('key-b')[2].message.arguments?.types).toEqual([]);
		socket.respond(forKey('key-a')[1].message, {});
		await clear;
		// The clear skipped the second key; the remove is then refused, so the server still holds flow
		expect(forKey('key-b')).toHaveLength(3);
		socket.respond(forKey('key-b')[2].message, {}, false);
		await remove;
		await flushLifecycleMicrotasks(20);
		await answerFrom(socket, () => forKey('key-b'), 3);
		expect(forKey('key-b').length).toBeGreaterThan(3);
		expect(forKey('key-b')[forKey('key-b').length - 1].message.arguments?.types).toEqual([]);
	});

	it('N3: a refused remove that empties a key drops its entry', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const key = { token: 'other-monitor' };
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'other-monitor');
		const internals = client as unknown as { _monitorKeys: Map<string, Map<string, number>>; _monitorAdds: Map<string, unknown> };
		const add = client.addMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[0].message, {});
		await add;
		const remove = client.removeMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[1].message, {}, false);
		await expect(remove).rejects.toBeDefined();
		expect(internals._monitorKeys.has('t:other-monitor')).toBe(false);
		expect(internals._monitorAdds.has('t:other-monitor')).toBe(false);
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('monitor calls after a logout send nothing, and the next login restores what they left', async () => {
		const client = makeClient();
		await client.addMonitor({ token: 'key-a' }, ['output']);
		const first = loginOutcome(client.login('f87-after-logout'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('f87'));
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[0].message, {});
		await expect(first).resolves.toMatchObject({ status: 'resolved' });
		const logout = client.logout();
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logout;

		// Logged out, the transport still attached: the calls record locally and send nothing
		await client.addMonitor({ token: 'key-b' }, ['x']);
		await client.removeMonitor({ token: 'key-a' }, ['output']);
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(1);

		// The next accepted login restores the set they left
		const second = loginOutcome(client.login('f87-after-logout'));
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('auth', socket)[1].message, connectResult('f87-again'));
		await flushLifecycleMicrotasks(20);
		const restored = lifecycleRequests('rrext_monitor', socket).slice(1);
		expect(restored.map((request) => [request.message.arguments?.token, request.message.arguments?.types])).toEqual([['key-b', ['x']]]);
		socket.respond(restored[0].message, {});
		await expect(second).resolves.toMatchObject({ status: 'resolved' });
	});

	it('a monitor call during a login not yet accepted sends nothing, and the replay sends it', async () => {
		const client = makeClient();
		const login = loginOutcome(client.login('f87-during-login'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		expect(lifecycleRequests('auth', socket)).toHaveLength(1);

		// The auth is unanswered: the call records locally and sends nothing
		await client.addMonitor({ token: 'key-a' }, ['x']);
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(0);

		// The login is accepted: its replay sends the key
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('f87-during'));
		await flushLifecycleMicrotasks(20);
		const restored = lifecycleRequests('rrext_monitor', socket);
		expect(restored.map((request) => [request.message.arguments?.token, request.message.arguments?.types])).toEqual([['key-a', ['x']]]);
		socket.respond(restored[0].message, {});
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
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

	it('a retry overtaken in flight by clearAllMonitors is discarded, reported once, and not asked again', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);

		// clearAllMonitors sends its unsubscribe at once, while the retry's request is unanswered
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		const unsubscribe = lifecycleRequests('rrext_monitor', socket)[2];
		expect(unsubscribe.message.arguments?.types).toEqual([]);
		socket.respond(unsubscribe.message, {});
		await clear;
		const linesBefore = debug.length;

		// The overtaken retry's refusal: reported once, never asked again
		socket.respond(inFlight.message, {}, false);
		await flushLifecycleMicrotasks(20);
		expect(debug.slice(linesBefore).filter((line) => line.includes('a newer update for it went out meanwhile'))).toHaveLength(1);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);
		// The retry and the clear overlapped, so the registry's set, [], goes once; the retry is not asked again
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(4);
		expect(lifecycleRequests('rrext_monitor', socket)[3].message.arguments?.types).toEqual([]);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[3].message, {});
		await flushLifecycleMicrotasks(20);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(4);
	});

	it('out-of-order answers: a retry answered after a newer subscribe went out is resynced once with the current types', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);

		// The subscribe goes out at once, beside the unanswered retry
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		const subscribe = lifecycleRequests('rrext_monitor', socket)[2];
		expect(subscribe.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(subscribe.message, {});
		await add;

		// The retry is answered last: the server may have kept its older ['output'], so the current types go once more
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		const reconcile = lifecycleRequests('rrext_monitor', socket)[3];
		expect(reconcile.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(reconcile.message, {});
		await flushLifecycleMicrotasks(20);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(4);
	});

	it('refused after explicit: a restore refused after a subscribe for its key went out is discarded, reported once, never retried (T2/T3)', async () => {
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

		// The subscribe goes out at once, while the restore is unanswered, and lands
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		const subscribe = lifecycleRequests('rrext_monitor', socket)[1];
		expect(subscribe.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(subscribe.message, {});
		await add;

		// Then the restore is refused: the subscribe owns the key
		socket.respond(restore.message, {}, false);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		expect(debug.filter((line) => line.includes('a newer update for it went out meanwhile'))).toHaveLength(1);
		expect((client as unknown as RetryInternals)._monitorRetries.size).toBe(0);
		// The restore and the subscribe overlapped, so the registry's set goes once; the restore is not asked again
		await flushLifecycleMicrotasks(20);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
		expect(lifecycleRequests('rrext_monitor', socket)[2].message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[2].message, {});
		await flushLifecycleMicrotasks(20);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
	});

	it('1/5: an explicit subscribe goes out at once, before a logout, and nothing goes out after the deauth', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);

		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		const subscribe = lifecycleRequests('rrext_monitor', socket)[2];
		expect(subscribe).toBeDefined();
		socket.respond(subscribe.message, {});
		await add;

		const logout = client.logout();
		await flushLifecycleMicrotasks(20);
		const deauth = lifecycleRequests('deauth', socket)[0];
		socket.respond(deauth.message, {});
		await logout;

		// The retry's answer comes after the deauth: nothing more goes out
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		await advance(120_000);
		const sent = LifecycleBrowserWebSocket.requests.filter((entry) => entry.socket === socket);
		const deauthAt = sent.findIndex((entry) => entry.message.command === 'deauth');
		expect(sent.slice(deauthAt + 1).filter((entry) => entry.message.command === 'rrext_monitor')).toHaveLength(0);
		expect(sent.indexOf(subscribe)).toBeLessThan(deauthAt);
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.OPEN);
	});

	it('1b: a later add\'s types stay out of an earlier add\'s request, so the later one\'s refusal fails only the later one', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);

		const summary = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		const ops = client.addMonitor({ token: 'refused-monitor' }, ['OPS']);
		await flushLifecycleMicrotasks(20);
		const [summaryRequest, opsRequest] = lifecycleRequests('rrext_monitor', socket).slice(2, 4);
		expect(summaryRequest.message.arguments?.types).toEqual(['output', 'summary']);
		expect(opsRequest.message.arguments?.types).toEqual(['output', 'summary', 'ops']);

		// The server refuses OPS on this key; the summary add stands
		socket.respond(summaryRequest.message, {});
		socket.respond(opsRequest.message, {}, false);
		await expect(summary).resolves.toBeUndefined();
		await expect(ops).rejects.toBeDefined();

		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		const reconcile = lifecycleRequests('rrext_monitor', socket)[4];
		expect(reconcile.message.arguments?.types).toEqual(['output', 'summary']);
		socket.respond(reconcile.message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('4: an earlier add\'s refusal does not empty a later add\'s request', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const key = { token: 'other-monitor' };

		// add, remove and add again for a second key, all while the first add is unanswered
		const first = client.addMonitor(key, ['output']);
		const remove = client.removeMonitor(key, ['output']);
		const second = client.addMonitor(key, ['output']);
		await flushLifecycleMicrotasks(20);
		const forKey = (): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === 'other-monitor');
		expect(forKey().map((request) => request.message.arguments?.types)).toEqual([['output'], [], ['output']]);

		socket.respond(forKey()[0].message, {}, false);
		await expect(first).rejects.toBeDefined();
		socket.respond(forKey()[1].message, {});
		socket.respond(forKey()[2].message, {});
		await remove;
		await second;

		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
	});

	it('6: a retry that fires while the login replay is still unanswered is sent, not dropped', async () => {
		const debug: string[] = [];
		const client = makeClient({ onDebugMessage: (message) => debug.push(message) });
		await client.addMonitor({ token: 'key-a' }, ['output']);
		await client.addMonitor({ token: 'key-b' }, ['output']);
		const login = loginOutcome(client.login('slow-replay-key'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('slow-replay'));
		await flushLifecycleMicrotasks(20);
		const forKey = (token: string): ReturnType<typeof lifecycleRequests> => lifecycleRequests('rrext_monitor', socket).filter((request) => request.message.arguments?.token === token);

		// Key A's restore is refused; key B's stays unanswered past A's first retry
		socket.respond(forKey('key-a')[0].message, {}, false);
		await flushLifecycleMicrotasks(20);
		expect(forKey('key-b')).toHaveLength(1);
		await advance(1_000);
		expect(forKey('key-a')).toHaveLength(2);
		socket.respond(forKey('key-a')[1].message, {});
		socket.respond(forKey('key-b')[0].message, {});
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		await flushLifecycleMicrotasks(20);
		expect(debug.some((line) => line.includes('t:key-a restored on a retry'))).toBe(true);
	});

	it('(b) clear, then a stale retry answered: [] goes once more, exactly once, and not when the session changed in between', async () => {
		for (const logoutBetween of [false, true]) {
			LifecycleBrowserWebSocket.instances = [];
			LifecycleBrowserWebSocket.requests = [];
			const { client, socket } = await loginWithRefusedRestore();
			const inFlight = await expectRetryAfter(socket, 1_000);
			const clear = client.clearAllMonitors();
			await flushLifecycleMicrotasks(20);
			socket.respond(lifecycleRequests('rrext_monitor', socket)[2].message, {});
			await clear;
			if (logoutBetween) {
				const logout = client.logout();
				await flushLifecycleMicrotasks(20);
				socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
				await logout;
			}

			// The retry's ['output'] is answered after the clear's []: the server may hold ['output'] now
			socket.respond(inFlight.message, {});
			await flushLifecycleMicrotasks(20);
			const empties = lifecycleRequests('rrext_monitor', socket).slice(3);
			if (logoutBetween) {
				expect(empties).toHaveLength(0);
			} else {
				expect(empties.map((request) => request.message.arguments?.types)).toEqual([[]]);
				socket.respond(empties[0].message, {});
				await flushLifecycleMicrotasks(20);
			}
			await advance(120_000);
			expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(logoutBetween ? 3 : 4);
			await client.detach();
		}
	});

	it('the resync ends: one at a time per key, and one more per explicit send that overlapped it (3 sends, 3 resyncs)', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		let answered = inFlight;
		for (const type of ['summary', 'flow', 'trace']) {
			// An explicit subscribe goes out while the retry, or the resync before, is unanswered
			const add = client.addMonitor({ token: 'refused-monitor' }, [type]);
			await flushLifecycleMicrotasks(20);
			const all = lifecycleRequests('rrext_monitor', socket);
			socket.respond(all[all.length - 1].message, {});
			await add;
			// The older request is answered and the key drains: one resync, with every type so far
			socket.respond(answered.message, {});
			await flushLifecycleMicrotasks(20);
			const after = lifecycleRequests('rrext_monitor', socket);
			answered = after[after.length - 1];
			expect(answered.message.arguments?.types).toContain(type);
		}
		// Quiet: the last resync is answered and nothing more goes out
		socket.respond(answered.message, {});
		await flushLifecycleMicrotasks(20);
		await advance(120_000);
		// The restore, the retry, three subscribes and three resyncs
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(8);
		expect((client as unknown as { _monitorInFlight: Map<string, number> })._monitorInFlight.size).toBe(0);
	});

	it('the session guard: a resync in flight at logout sends nothing after the deauth', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[2].message, {});
		await add;
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		const reconcile = lifecycleRequests('rrext_monitor', socket)[3];

		// Logout while the reconcile is unanswered, then its answer
		const logout = client.logout();
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logout;
		socket.respond(reconcile.message, {});
		await flushLifecycleMicrotasks(20);

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(4);
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.OPEN);
	});

	it('a refused resync is reported once and never asked again', async () => {
		const { client, socket, debug } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[2].message, {});
		await add;
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[3].message, {}, false);
		await flushLifecycleMicrotasks(20);
		expect(debug.filter((line) => line.includes('was not reconciled'))).toHaveLength(1);

		await advance(600_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(4);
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

	/**
	 * Answers every unanswered rrext_monitor request with success, oldest first, until none is left.
	 *
	 * @param socket - The socket.
	 * @param answered - The requests already answered, by sequence number; updated.
	 */
	async function answerAll(socket: LifecycleBrowserWebSocket, answered: Set<number>): Promise<void> {
		for (let round = 0; round < 20; round += 1) {
			const open = lifecycleRequests('rrext_monitor', socket).filter((request) => !answered.has(request.message.seq ?? -1));
			if (open.length === 0) return;
			for (const request of open) {
				answered.add(request.message.seq ?? -1);
				socket.respond(request.message, {});
			}
			await flushLifecycleMicrotasks(20);
		}
	}

	/** The types of the last rrext_monitor request sent for each token. */
	function lastSentPerKey(socket: LifecycleBrowserWebSocket): Record<string, unknown> {
		const last: Record<string, unknown> = {};
		for (const request of lifecycleRequests('rrext_monitor', socket)) last[String(request.message.arguments?.token)] = request.message.arguments?.types;
		return last;
	}

	it('round 3, 1: a clear during a restore or a retry leaves the last request for every key as []', async () => {
		// Two keys, the clear while key A's restore is unanswered
		const client = makeClient();
		await client.addMonitor({ token: 'key-a' }, ['output']);
		await client.addMonitor({ token: 'key-b' }, ['output']);
		const login = loginOutcome(client.login('clear-during-restore'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('clear-during-restore'));
		await flushLifecycleMicrotasks(20);
		const answered = new Set<number>();
		const restoreA = lifecycleRequests('rrext_monitor', socket)[0];
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		// The restore's answer lands before the clear's []
		answered.add(restoreA.message.seq ?? -1);
		socket.respond(restoreA.message, {});
		await flushLifecycleMicrotasks(20);
		await answerAll(socket, answered);
		await clear;
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		await answerAll(socket, answered);
		await advance(120_000);
		expect(lastSentPerKey(socket)).toEqual({ 'key-a': [], 'key-b': [] });

		// One key, the clear while its retry is unanswered, the retry answered first
		await client.detach();
		LifecycleBrowserWebSocket.instances = [];
		LifecycleBrowserWebSocket.requests = [];
		const second = await loginWithRefusedRestore();
		const retry = await expectRetryAfter(second.socket, 1_000);
		const done = new Set<number>(lifecycleRequests('rrext_monitor', second.socket).slice(0, 1).map((request) => request.message.seq ?? -1));
		const clearAgain = second.client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		done.add(retry.message.seq ?? -1);
		second.socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
		await answerAll(second.socket, done);
		await clearAgain;
		await advance(120_000);
		expect(lastSentPerKey(second.socket)).toEqual({ 'refused-monitor': [] });
	});

	it('a key re-added while the clear is still sending keeps the add\'s set: the clear does not follow it with []', async () => {
		const client = makeClient();
		await client.addMonitor({ token: 'key-a' }, ['output']);
		await client.addMonitor({ token: 'key-b' }, ['output']);
		const login = loginOutcome(client.login('readd-during-clear'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('readd-during-clear'));
		await flushLifecycleMicrotasks(20);
		const answered = new Set<number>();
		await answerAll(socket, answered);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		// The clear sends key-a's [] and waits; meanwhile the next app adds key-b, and that lands
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		const clearA = lifecycleRequests('rrext_monitor', socket)[2];
		expect(clearA.message.arguments).toMatchObject({ token: 'key-a', types: [] });
		const add = client.addMonitor({ token: 'key-b' }, ['x']);
		await flushLifecycleMicrotasks(20);
		const addB = lifecycleRequests('rrext_monitor', socket)[3];
		answered.add(addB.message.seq ?? -1);
		socket.respond(addB.message, {});
		await add;

		// The clear finishes: key-b keeps the add's set on the server and in the registry
		answered.add(clearA.message.seq ?? -1);
		socket.respond(clearA.message, {});
		await flushLifecycleMicrotasks(20);
		await answerAll(socket, answered);
		await clear;
		await advance(120_000);
		expect(lastSentPerKey(socket)).toEqual({ 'key-a': [], 'key-b': ['x'] });
		const registry = (client as unknown as { _monitorKeys: Map<string, Map<string, number>> })._monitorKeys;
		expect(Array.from(registry.get('t:key-b')?.keys() ?? [])).toEqual(['x']);
	});

	it('a clear stops at a logout: its next key\'s request never goes out after the deauth', async () => {
		const client = makeClient();
		await client.addMonitor({ token: 'key-a' }, ['output']);
		await client.addMonitor({ token: 'key-b' }, ['output']);
		const login = loginOutcome(client.login('clear-then-logout'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('clear-then-logout'));
		await flushLifecycleMicrotasks(20);
		const answered = new Set<number>();
		await answerAll(socket, answered);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		// The clear sends key-a's [] and waits; a logout runs and its deauth is answered
		const clear = client.clearAllMonitors();
		await flushLifecycleMicrotasks(20);
		const clearA = lifecycleRequests('rrext_monitor', socket)[2];
		expect(clearA.message.arguments).toMatchObject({ token: 'key-a', types: [] });
		const logout = client.logout();
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logout;

		// key-a's [] is answered: the clear stops, and nothing goes out after the deauth
		socket.respond(clearA.message, {});
		await clear;
		await flushLifecycleMicrotasks(20);
		await advance(120_000);
		const sent = LifecycleBrowserWebSocket.requests.filter((entry) => entry.socket === socket);
		const deauthAt = sent.findIndex((entry) => entry.message.command === 'deauth');
		expect(sent.slice(deauthAt + 1).filter((entry) => entry.message.command === 'rrext_monitor')).toHaveLength(0);
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.OPEN);
	});

	it('round 3, 2: a restore refused after an explicit add that was refused too is still retried, and the retry lands', async () => {
		const debug: string[] = [];
		const client = makeClient({ onDebugMessage: (message) => debug.push(message) });
		await client.addMonitor({ token: 'refused-monitor' }, ['output']);
		const login = loginOutcome(client.login('both-refused'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('both-refused'));
		await flushLifecycleMicrotasks(20);
		const restore = lifecycleRequests('rrext_monitor', socket)[0];

		// The add goes out while the restore is unanswered, and is refused (it rolls back to ['output'])
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[1].message, {}, false);
		await expect(add).rejects.toBeDefined();
		// Then the restore is refused: no explicit request landed, so the key is still asked for
		socket.respond(restore.message, {}, false);
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		expect(debug.some((line) => line.includes('asking again in 1 s'))).toBe(true);
		const retry = await expectRetryAfter(socket, 1_000);
		expect(retry.message.arguments?.types).toEqual(['output']);
		socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
		expect(debug.some((line) => line.includes('restored on a retry'))).toBe(true);
	});

	it('round 3, 3: a resync left unanswered across a logout and login does not swallow the new session\'s resync', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[2].message, {});
		await add;
		socket.respond(inFlight.message, {});
		await flushLifecycleMicrotasks(20);
		const oldReconcile = lifecycleRequests('rrext_monitor', socket)[3];

		// Logout and login again on the same socket, the old reconcile still unanswered
		const logout = client.logout();
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logout;
		const login = loginOutcome(client.login('refused-restore-key'));
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('auth', socket)[1].message, connectResult('again'));
		await flushLifecycleMicrotasks(20);
		const restore = lifecycleRequests('rrext_monitor', socket)[4];

		// The new session's restore is overtaken by an add, then answered: its reconcile goes out
		const add2 = client.addMonitor({ token: 'refused-monitor' }, ['flow']);
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[5].message, {});
		await add2;
		socket.respond(restore.message, {});
		await flushLifecycleMicrotasks(20);
		const reconcile = lifecycleRequests('rrext_monitor', socket)[6];
		expect(reconcile?.message.arguments?.types).toEqual(['output', 'summary', 'flow']);
		socket.respond(reconcile.message, {});
		socket.respond(oldReconcile.message, {});
		await expect(login).resolves.toMatchObject({ status: 'resolved' });
		await flushLifecycleMicrotasks(20);
	});

	it('round 3, 4: an add sent before a logout and answered after the next login does not cancel the new session\'s retry', async () => {
		const client = makeClient();
		await client.addMonitor({ token: 'refused-monitor' }, ['output']);
		const first = loginOutcome(client.login('stale-add'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, connectResult('stale-add'));
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('rrext_monitor', socket)[0].message, {});
		await expect(first).resolves.toMatchObject({ status: 'resolved' });

		// An add goes out and stays unanswered across a logout and a login
		const add = client.addMonitor({ token: 'refused-monitor' }, ['summary']);
		await flushLifecycleMicrotasks(20);
		const staleAdd = lifecycleRequests('rrext_monitor', socket)[1];
		const logout = client.logout();
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('deauth', socket)[0].message, {});
		await logout;
		const second = loginOutcome(client.login('stale-add'));
		await flushLifecycleMicrotasks(20);
		socket.respond(lifecycleRequests('auth', socket)[1].message, connectResult('stale-add-again'));
		await flushLifecycleMicrotasks(20);
		// The new session's restore is refused: a retry is due in 1 s
		socket.respond(lifecycleRequests('rrext_monitor', socket)[2].message, {}, false);
		await expect(second).resolves.toMatchObject({ status: 'resolved' });

		// The old add is answered now: it belongs to the ended session and ends nothing
		socket.respond(staleAdd.message, {});
		await add;
		const retry = await expectRetryAfter(socket, 1_000);
		socket.respond(retry.message, {});
		await flushLifecycleMicrotasks(20);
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

	it('R14-C11-05-b1: addMonitor, removeMonitor, and setEvents reject string or non-string-array types without mutating registry', async () => {
		const client = makeClient();
		const internals = client as unknown as { _monitorKeys: Map<string, Map<string, number>> };
		await expect(client.addMonitor({ token: 'tk-1' }, 'task' as unknown as string[])).rejects.toThrow(TypeError);
		await expect(client.addMonitor({ token: 'tk-1' }, [123 as unknown as string])).rejects.toThrow(TypeError);
		await expect(client.addMonitor({ token: 'tk-1' }, new Array(1) as unknown as string[])).rejects.toThrow(TypeError);
		expect(internals._monitorKeys.size).toBe(0);

		await client.addMonitor({ token: 'tk-1' }, ['task']);
		await expect(client.removeMonitor({ token: 'tk-1' }, 'task' as unknown as string[])).rejects.toThrow(TypeError);
		expect(Array.from(internals._monitorKeys.get('t:tk-1')?.keys() ?? [])).toEqual(['task']);

		await expect(client.setEvents('tk-1', 'task' as unknown as string[])).rejects.toThrow(TypeError);
		await expect(client.setEvents('tk-1', [123 as unknown as string])).rejects.toThrow(TypeError);
	});
});
