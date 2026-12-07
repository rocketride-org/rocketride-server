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

		// add A (unanswered), remove A (lands), add A (lands), then the first is refused: the later add keeps A
		const third = client.addMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		const remove = client.removeMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[3].message, {});
		await remove;
		const fourth = client.addMonitor(key, ['flow']);
		await flushLifecycleMicrotasks(20);
		socket.respond(forKey()[4].message, {});
		await fourth;
		socket.respond(forKey()[2].message, {}, false);
		await expect(third).rejects.toBeDefined();
		expect(Object.fromEntries(registry.get('t:other-monitor') ?? [])).toEqual({ output: 1, flow: 1 });
		// The server holds what the last request it processed carried, the later add's
		expect(forKey()[4].message.arguments?.types).toEqual(['output', 'flow']);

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

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(3);
	});

	it('out-of-order answers: a retry answered after a newer subscribe went out is reconciled once with the current types', async () => {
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

		await advance(120_000);
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(2);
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
		expect(opsRequest.message.arguments?.types).toEqual(['output', 'summary', 'OPS']);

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

	it('the reconcile ends: at most one in flight per key, and one more per explicit send that overlapped it (3 sends, 3 reconciles)', async () => {
		const { client, socket } = await loginWithRefusedRestore();
		const inFlight = await expectRetryAfter(socket, 1_000);
		let answered = inFlight;
		for (const type of ['summary', 'flow', 'trace']) {
			// An explicit subscribe goes out while the retry, or the reconcile before, is unanswered
			const add = client.addMonitor({ token: 'refused-monitor' }, [type]);
			await flushLifecycleMicrotasks(20);
			const all = lifecycleRequests('rrext_monitor', socket);
			socket.respond(all[all.length - 1].message, {});
			await add;
			// The older request is answered: one reconcile, with every type so far
			socket.respond(answered.message, {});
			await flushLifecycleMicrotasks(20);
			const after = lifecycleRequests('rrext_monitor', socket);
			answered = after[after.length - 1];
			expect(answered.message.arguments?.types).toContain(type);
		}
		// Quiet: the last reconcile is answered and nothing more goes out
		socket.respond(answered.message, {});
		await flushLifecycleMicrotasks(20);
		await advance(120_000);
		// The restore, the retry, three subscribes and three reconciles
		expect(lifecycleRequests('rrext_monitor', socket)).toHaveLength(8);
		expect((client as unknown as { _monitorReconciles: Map<string, unknown> })._monitorReconciles.size).toBe(0);
	});

	it('the session guard: a reconcile in flight at logout sends nothing after the deauth', async () => {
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

	it('a refused reconcile is reported once and never asked again', async () => {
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

	it('round 3, 3: a reconcile left unanswered across a logout and login does not swallow the new session\'s reconcile', async () => {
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
});
