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
 * A login right after a refused one opens a new connection.
 *
 * The task server ends a connection once it has refused its login, and discards
 * whatever arrives on it meanwhile, so a credential sent into that socket is never
 * answered. The client closes the refused socket itself; the next login opens
 * another. Mirrors the Python SDK's test_login_protocol.py.
 */

import { describe, it, expect, beforeEach, afterEach } from '@jest/globals';
import { RocketRideClient } from '../src/client';
import { AuthenticationException } from '../src/client/exceptions';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks, lifecycleRequests, loginOutcome } from './lifecycleSocket';

describe('a login after a refused login', () => {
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
		if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
		else Reflect.deleteProperty(globalThis, 'window');
		if (originalWebSocket) Object.defineProperty(globalThis, 'WebSocket', originalWebSocket);
		else Reflect.deleteProperty(globalThis, 'WebSocket');
	});

	it.each([false, true])('sends its credential on a new socket, never the refused one (persist %s)', async (persist) => {
		const client = new RocketRideClient({ uri: 'https://one.example.test', requestTimeout: 5_000, persist, env: {} });
		clients.push(client);

		// The first login is refused; the server has not closed the socket yet
		const refused = loginOutcome(client.login('bad-key'));
		await flushLifecycleMicrotasks();
		const refusedSocket = LifecycleBrowserWebSocket.instances[0];
		refusedSocket.open();
		await flushLifecycleMicrotasks();
		refusedSocket.respond(lifecycleRequests('auth', refusedSocket)[0].message, {}, false);
		const outcome = await refused;
		expect(outcome.status).toBe('rejected');
		expect((outcome as { error: unknown }).error).toBeInstanceOf(AuthenticationException);

		// At once, as a caller retrying with the right key does
		const retried = loginOutcome(client.login('good-key'));
		await flushLifecycleMicrotasks(50);

		// Nothing more went into the socket the server is closing
		expect(lifecycleRequests('auth', refusedSocket)).toHaveLength(1);
		expect(refusedSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);

		// The login goes out on a socket of its own, and the server accepts it there
		const freshSocket = LifecycleBrowserWebSocket.instances[LifecycleBrowserWebSocket.instances.length - 1];
		expect(freshSocket).not.toBe(refusedSocket);
		freshSocket.open();
		await flushLifecycleMicrotasks();
		const auth = lifecycleRequests('auth', freshSocket);
		expect(auth.map((entry) => entry.message.arguments?.auth)).toEqual(['good-key']);
		freshSocket.respond(auth[0].message, connectResult('good'));
		await expect(retried).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_good' } });
		expect(client.isAuthenticated()).toBe(true);
	});

	it('opens a fresh socket for recovery connect() after an unauthenticated call is rejected (R15-C05-01-b1)', async () => {
		const client = new RocketRideClient({ uri: 'https://one.example.test', auth: 'good-key', requestTimeout: 5_000, persist: true, env: {} });
		clients.push(client);

		// Simulate an anonymously attached socket (as after a refused background reconnect)
		const attached = client.attach();
		await flushLifecycleMicrotasks();
		const anonSocket = LifecycleBrowserWebSocket.instances[0];
		anonSocket.open();
		await attached;

		// An authenticated command on the anonymous socket gets 'Not authenticated';
		// the server is closing this socket, though its close frame has not arrived yet.
		const pingOutcome = loginOutcome(client.ping());
		await flushLifecycleMicrotasks();
		const pingReq = lifecycleRequests('rrext_ping', anonSocket)[0];
		anonSocket.respond(pingReq.message, {}, false, { message: 'Not authenticated' });
		const pingRes = await pingOutcome;
		expect(pingRes.status).toBe('rejected');
		expect(anonSocket.readyState).toBe(LifecycleBrowserWebSocket.CLOSED);

		// Immediate recovery connect() must open a new socket instead of writing into anonSocket
		const recovered = loginOutcome(client.connect());
		await flushLifecycleMicrotasks(50);
		expect(lifecycleRequests('auth', anonSocket)).toHaveLength(0);
		const freshSocket = LifecycleBrowserWebSocket.instances[LifecycleBrowserWebSocket.instances.length - 1];
		expect(freshSocket).not.toBe(anonSocket);
		freshSocket.open();
		await flushLifecycleMicrotasks();
		const auth = lifecycleRequests('auth', freshSocket);
		expect(auth.map((entry) => entry.message.arguments?.auth)).toEqual(['good-key']);
		freshSocket.respond(auth[0].message, connectResult('recovered'));
		await expect(recovered).resolves.toMatchObject({ status: 'resolved', value: { userToken: 'rr_recovered' } });
		expect(client.isAuthenticated()).toBe(true);
	});
});
