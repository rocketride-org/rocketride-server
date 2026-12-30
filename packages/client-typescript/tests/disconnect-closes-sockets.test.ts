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
 * disconnect() leaves no socket open, whatever the last login's outcome.
 *
 * A persistent client whose login the server refused stays attached: it opens
 * a socket again, without a login, so the public calls keep working. That
 * socket is not the refused login's, and disconnect() must close it all the
 * same; after disconnect() the client opens no socket until it is asked to.
 * Mirrors the Python SDK's test_disconnect_closes_sockets.py.
 */

import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { RocketRideClient } from '../src/client';
import { AuthenticationException } from '../src/client/exceptions';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks, lifecycleRequests, loginOutcome } from './lifecycleSocket';

/** Longer than the longest reconnect delay (15 s): every reconnect still scheduled would have run. */
const PAST_EVERY_RECONNECT_MS = 60_000;

describe('disconnect() leaves no socket open', () => {
	let originalWindow: PropertyDescriptor | undefined;
	let originalWebSocket: PropertyDescriptor | undefined;
	let clients: RocketRideClient[];

	beforeEach(() => {
		// The client opens browser sockets: the fake stands in for the browser's WebSocket
		originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
		originalWebSocket = Object.getOwnPropertyDescriptor(globalThis, 'WebSocket');
		Object.defineProperty(globalThis, 'window', { configurable: true, value: { WebSocket: LifecycleBrowserWebSocket } });
		Object.defineProperty(globalThis, 'WebSocket', { configurable: true, value: LifecycleBrowserWebSocket });
		LifecycleBrowserWebSocket.instances = [];
		LifecycleBrowserWebSocket.requests = [];
		clients = [];
		// The reconnect runs on a timer: the cases run it themselves, so none waits on the clock
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
	});

	afterEach(async () => {
		// Every client closes, and no socket handler outlives its case
		for (const client of clients) {
			await client.detach().catch(() => undefined);
		}
		for (const socket of LifecycleBrowserWebSocket.instances) {
			socket.onopen = null;
			socket.onmessage = null;
			socket.onclose = null;
			socket.onerror = null;
		}
		jest.useRealTimers();
		if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
		else Reflect.deleteProperty(globalThis, 'window');
		if (originalWebSocket) Object.defineProperty(globalThis, 'WebSocket', originalWebSocket);
		else Reflect.deleteProperty(globalThis, 'WebSocket');
	});

	/** The sockets the client has not closed. */
	const openSockets = (): LifecycleBrowserWebSocket[] => LifecycleBrowserWebSocket.instances.filter((socket) => socket.readyState !== LifecycleBrowserWebSocket.CLOSED);

	/** A client whose login the server has just refused; the refused socket is closed. */
	async function refusedClient(persist: boolean): Promise<RocketRideClient> {
		const client = new RocketRideClient({ uri: 'https://one.example.test', requestTimeout: 5_000, persist, env: {} });
		clients.push(client);
		const refused = loginOutcome(client.connect('bad-key'));
		await flushLifecycleMicrotasks();
		const socket = LifecycleBrowserWebSocket.instances[0];
		socket.open();
		await flushLifecycleMicrotasks();
		socket.respond(lifecycleRequests('auth', socket)[0].message, {}, false);
		const outcome = await refused;
		expect((outcome as { error: unknown }).error).toBeInstanceOf(AuthenticationException);
		await flushLifecycleMicrotasks(50);
		expect(socket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		return client;
	}

	/** Runs every reconnect still scheduled and says how many sockets it opened. */
	async function socketsOpenedByLaterReconnects(): Promise<number> {
		const before = LifecycleBrowserWebSocket.instances.length;
		jest.advanceTimersByTime(PAST_EVERY_RECONNECT_MS);
		await flushLifecycleMicrotasks(50);
		return LifecycleBrowserWebSocket.instances.length - before;
	}

	it('closes the socket a persistent client reopened after a refused login', async () => {
		const client = await refusedClient(true);

		// The persistent client attaches again, without a login
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(2);
		const reopened = LifecycleBrowserWebSocket.instances[1];
		reopened.open();
		await flushLifecycleMicrotasks();
		expect(lifecycleRequests('auth', reopened)).toHaveLength(0);
		expect(client.isConnected()).toBe(true);

		await client.disconnect();
		await flushLifecycleMicrotasks(50);

		expect(reopened.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(openSockets()).toHaveLength(0);
		expect(client.isConnected()).toBe(false);
		expect(client.isAuthenticated()).toBe(false);
		expect(await socketsOpenedByLaterReconnects()).toBe(0);
	});

	it('closes a reopened socket that has not finished opening, and opens none after it', async () => {
		const client = await refusedClient(true);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		const reopening = LifecycleBrowserWebSocket.instances[1];
		expect(reopening.readyState).toBe(LifecycleBrowserWebSocket.CONNECTING);

		await client.disconnect();
		await flushLifecycleMicrotasks(50);

		expect(openSockets()).toHaveLength(0);
		expect(client.isConnected()).toBe(false);
		expect(await socketsOpenedByLaterReconnects()).toBe(0);
	});

	it('cancels the reopen when disconnect() comes before it', async () => {
		const client = await refusedClient(true);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(1);

		await client.disconnect();

		expect(await socketsOpenedByLaterReconnects()).toBe(0);
		expect(openSockets()).toHaveLength(0);
		expect(client.isConnected()).toBe(false);
	});

	it('closes the socket reopened after a refused background login', async () => {
		const client = new RocketRideClient({ uri: 'https://one.example.test', requestTimeout: 5_000, persist: true, env: {} });
		clients.push(client);
		const login = loginOutcome(client.connect('good-key'));
		await flushLifecycleMicrotasks();
		const first = LifecycleBrowserWebSocket.instances[0];
		first.open();
		await flushLifecycleMicrotasks();
		first.respond(lifecycleRequests('auth', first)[0].message, connectResult('good'));
		await expect(login).resolves.toMatchObject({ status: 'resolved' });

		// The connection drops; the background login that follows is refused, and the client attaches again
		first.serverClose(1006, 'lost');
		await flushLifecycleMicrotasks();
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		const background = LifecycleBrowserWebSocket.instances[1];
		background.open();
		await flushLifecycleMicrotasks();
		background.respond(lifecycleRequests('auth', background)[0].message, {}, false);
		await flushLifecycleMicrotasks(50);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		const reopened = LifecycleBrowserWebSocket.instances[LifecycleBrowserWebSocket.instances.length - 1];
		expect(reopened).not.toBe(background);
		reopened.open();
		await flushLifecycleMicrotasks();
		expect(client.isConnected()).toBe(true);

		await client.disconnect();
		await flushLifecycleMicrotasks(50);

		expect(openSockets()).toHaveLength(0);
		expect(client.isConnected()).toBe(false);
		expect(await socketsOpenedByLaterReconnects()).toBe(0);
	});

	it('leaves nothing open for a client that does not persist', async () => {
		const client = await refusedClient(false);

		await client.disconnect();

		expect(await socketsOpenedByLaterReconnects()).toBe(0);
		expect(openSockets()).toHaveLength(0);
		expect(client.isConnected()).toBe(false);
	});

	it('a connect() made while disconnect() is still closing opens its own socket', async () => {
		const client = await refusedClient(true);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		const reopened = LifecycleBrowserWebSocket.instances[1];
		reopened.open();
		await flushLifecycleMicrotasks();
		expect(client.isConnected()).toBe(true);

		// Not awaited: the connect starts while the disconnect is still closing its sockets
		const disconnecting = client.disconnect();
		const login = loginOutcome(client.connect('good-key'));
		await disconnecting;
		await flushLifecycleMicrotasks(50);

		// The login never went into the socket the disconnect was closing
		expect(lifecycleRequests('auth', reopened)).toHaveLength(0);
		expect(reopened.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(3);
		const fresh = LifecycleBrowserWebSocket.instances[2];
		fresh.open();
		await flushLifecycleMicrotasks();
		const auth = lifecycleRequests('auth', fresh);
		expect(auth.map((entry) => entry.message.arguments?.auth)).toEqual(['good-key']);
		fresh.respond(auth[0].message, connectResult('good'));
		await expect(login).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_good' } });
		expect(openSockets()).toEqual([fresh]);
	});

	it('connects again on a new socket when asked to after disconnect()', async () => {
		const client = await refusedClient(true);
		jest.advanceTimersByTime(250);
		await flushLifecycleMicrotasks();
		LifecycleBrowserWebSocket.instances[1].open();
		await flushLifecycleMicrotasks();
		await client.disconnect();
		await flushLifecycleMicrotasks(50);
		const before = LifecycleBrowserWebSocket.instances.length;

		const login = loginOutcome(client.connect('good-key'));
		await flushLifecycleMicrotasks(50);
		expect(LifecycleBrowserWebSocket.instances).toHaveLength(before + 1);
		const fresh = LifecycleBrowserWebSocket.instances[before];
		fresh.open();
		await flushLifecycleMicrotasks();
		fresh.respond(lifecycleRequests('auth', fresh)[0].message, connectResult('good'));
		await expect(login).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_good' } });
		expect(openSockets()).toEqual([fresh]);
	});
});
