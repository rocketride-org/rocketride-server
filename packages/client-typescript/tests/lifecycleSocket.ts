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
 * The browser-WebSocket fake and helpers the client lifecycle tests drive a
 * RocketRideClient with, offline: the test opens the socket, reads what the
 * client sent and answers it. Shared by the live RocketRideClient.test.ts and
 * the offline monitor-restore.test.ts.
 */

import type { DAPMessage } from '../src/client';

export type LifecycleSentRequest = {
	socket: LifecycleBrowserWebSocket;
	message: DAPMessage;
};

export class LifecycleBrowserWebSocket {
	static readonly CONNECTING = 0;
	static readonly OPEN = 1;
	static readonly CLOSING = 2;
	static readonly CLOSED = 3;
	static instances: LifecycleBrowserWebSocket[] = [];
	static requests: LifecycleSentRequest[] = [];

	readonly url: string;
	readyState = LifecycleBrowserWebSocket.CONNECTING;
	binaryType = '';
	onopen: ((event: Event) => unknown) | null = null;
	onmessage: ((event: MessageEvent) => unknown) | null = null;
	onclose: ((event: CloseEvent) => unknown) | null = null;
	onerror: ((event: Event) => unknown) | null = null;

	constructor(url: string) {
		this.url = url;
		LifecycleBrowserWebSocket.instances.push(this);
	}

	open(): void {
		this.readyState = LifecycleBrowserWebSocket.OPEN;
		void this.onopen?.({} as Event);
	}

	error(): void {
		void this.onerror?.({} as Event);
	}

	send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
		if (typeof data !== 'string') throw new Error('Lifecycle tests expect JSON DAP requests');
		LifecycleBrowserWebSocket.requests.push({
			socket: this,
			message: JSON.parse(data) as DAPMessage,
		});
	}

	close(code = 1000, reason = ''): void {
		if (this.readyState === LifecycleBrowserWebSocket.CLOSED) return;
		this.readyState = LifecycleBrowserWebSocket.CLOSING;
		queueMicrotask(() => this.serverClose(code, reason));
	}

	serverClose(code = 1000, reason = ''): void {
		this.readyState = LifecycleBrowserWebSocket.CLOSED;
		void this.onclose?.({ code, reason, wasClean: code === 1000 } as CloseEvent);
	}

	respond(request: DAPMessage, body: Record<string, unknown>, success = true, fields: Record<string, unknown> = {}): void {
		const response: DAPMessage = {
			type: 'response',
			seq: 10_000 + (request.seq ?? 0),
			request_seq: request.seq,
			command: request.command,
			success,
			body,
			message: success ? undefined : 'rejected',
			...fields,
		};
		queueMicrotask(() => {
			void this.onmessage?.({ data: JSON.stringify(response) } as MessageEvent);
		});
	}
}

export type LoginOutcome =
	| { status: 'resolved'; value: Record<string, unknown> }
	| { status: 'rejected'; error: unknown };

export function loginOutcome(promise: Promise<unknown>): Promise<LoginOutcome> {
	return promise.then(
		(value) => ({ status: 'resolved' as const, value: value as Record<string, unknown> }),
		(error) => ({ status: 'rejected' as const, error }),
	);
}

export async function lifecycleSettlesSoon(promise: Promise<LoginOutcome>): Promise<LoginOutcome | { status: 'pending' }> {
	return Promise.race([
		promise,
		new Promise<{ status: 'pending' }>((resolve) => setTimeout(() => resolve({ status: 'pending' }), 25)),
	]);
}

export async function flushLifecycleMicrotasks(turns = 8): Promise<void> {
	for (let turn = 0; turn < turns; turn += 1) await Promise.resolve();
}

export async function waitForLifecycle(
	predicate: () => boolean,
	description: string,
): Promise<void> {
	for (let attempt = 0; attempt < 100; attempt += 1) {
		if (predicate()) return;
		await new Promise<void>((resolve) => setTimeout(resolve, 1));
	}
	throw new Error(`Timed out waiting for ${description}`);
}

export function lifecycleRequests(command: string, socket?: LifecycleBrowserWebSocket): LifecycleSentRequest[] {
	return LifecycleBrowserWebSocket.requests.filter(
		(entry) => entry.message.command === command && (!socket || entry.socket === socket),
	);
}

export function connectResult(key: string): Record<string, unknown> {
	return {
		userToken: `rr_${key}`,
		userId: `user_${key}`,
		displayName: key,
		givenName: key,
		familyName: 'Tester',
		preferredUsername: key,
		email: `${key}@example.test`,
		emailVerified: true,
		organization: { id: `org_${key}`, name: key, permissions: [], teams: [] },
		organizations: [],
	};
}
