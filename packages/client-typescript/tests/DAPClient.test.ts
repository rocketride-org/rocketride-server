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

import { DAPClient } from '../src/client/core/DAPClient';
import { TransportBase } from '../src/client/core/TransportBase';
import { ConnectionException } from '../src/client/exceptions';
import type { DAPMessage } from '../src/client/types';

class ControlledTransport extends TransportBase {
	readonly sent: DAPMessage[] = [];
	sendGate?: Promise<void>;

	constructor() {
		super();
		this._connected = true;
	}

	async connect(): Promise<void> {
		this._connected = true;
	}

	async disconnect(): Promise<void> {
		this._connected = false;
	}

	async send(message: DAPMessage): Promise<void> {
		this.sent.push(message);
		await this.sendGate;
	}

	async receive(message: DAPMessage): Promise<void> {
		await this._transportReceive(message);
	}

	async connected(info: string): Promise<void> {
		await this._transportConnected(info);
	}

	async disconnected(reason: string, hasError = true): Promise<void> {
		this._connected = false;
		await this._transportDisconnected(reason, hasError);
	}
}

class ObservableDAPClient extends DAPClient {
	readonly events: DAPMessage[] = [];
	readonly connections: string[] = [];
	readonly disconnections: string[] = [];

	constructor(transport: TransportBase, onDebugMessage?: (message: string) => void) {
		super('TEST', transport, { requestTimeout: 1_000, onDebugMessage });
	}

	bindTransport(transport: TransportBase): void {
		this._bindTransport(transport);
	}

	async onEvent(event: DAPMessage): Promise<void> {
		this.events.push(event);
	}

	async onConnected(info?: string): Promise<void> {
		this.connections.push(info ?? '');
		await super.onConnected(info);
	}

	async onDisconnected(reason?: string, hasError = false): Promise<void> {
		this.disconnections.push(`${reason ?? ''}:${hasError}`);
		await super.onDisconnected(reason, hasError);
	}
}

type RequestOutcome =
	| { status: 'resolved'; value: DAPMessage }
	| { status: 'rejected'; error: unknown };

function requestOutcome(promise: Promise<DAPMessage>): Promise<RequestOutcome> {
	return promise.then(
		(value) => ({ status: 'resolved' as const, value }),
		(error) => ({ status: 'rejected' as const, error }),
	);
}

async function settleSoon(promise: Promise<RequestOutcome>): Promise<RequestOutcome | { status: 'pending' }> {
	return Promise.race([
		promise,
		new Promise<{ status: 'pending' }>((resolve) => setTimeout(() => resolve({ status: 'pending' }), 25)),
	]);
}

function responseFor(request: DAPMessage, body: Record<string, unknown>): DAPMessage {
	return {
		type: 'response',
		seq: 1000 + (request.seq ?? 0),
		request_seq: request.seq,
		command: request.command,
		success: true,
		body,
	};
}

describe('DAPClient transport epochs', () => {
	test('a late old disconnect cannot reject a new request or publish disconnection', async () => {
		const oldTransport = new ControlledTransport();
		const newTransport = new ControlledTransport();
		const client = new ObservableDAPClient(oldTransport);
		client.bindTransport(newTransport);

		const request = requestOutcome(client.request({ type: 'request', seq: 0, command: 'new' }));
		await oldTransport.disconnected('old transport lost');

		expect(client.disconnections).toEqual([]);
		await expect(settleSoon(request)).resolves.toEqual({ status: 'pending' });

		await newTransport.receive(responseFor(newTransport.sent[0], { ok: true }));
		await expect(request).resolves.toMatchObject({ status: 'resolved' });
	});

	test('late connected callbacks from a replaced transport are ignored', async () => {
		const oldTransport = new ControlledTransport();
		const newTransport = new ControlledTransport();
		const client = new ObservableDAPClient(oldTransport);
		client.bindTransport(newTransport);

		await oldTransport.connected('old');
		await newTransport.connected('new');

		expect(client.connections).toEqual(['new']);
	});

	test('an unknown response cannot write credential-bearing bodies to debug logs', async () => {
		const transport = new ControlledTransport();
		const messages: string[] = [];
		new ObservableDAPClient(transport, (message) => messages.push(message));

		await transport.receive({
			type: 'response',
			seq: 99,
			request_seq: 12345,
			command: 'auth',
			success: true,
			body: { userToken: 'rr_do-not-log' },
		});

		expect(messages.join('\n')).not.toContain('rr_do-not-log');
		expect(messages.join('\n')).toContain('12345');
	});

	test('received protocol traces are lazy, redact circular credentials, and preserve binary payload delivery', async () => {
		const noTraceTransport = new ControlledTransport();
		const circular = {} as Record<string, unknown>;
		circular.self = circular;
		let deliveredWithoutTrace: DAPMessage | undefined;
		noTraceTransport.bind({
			onReceive: async (message) => { deliveredWithoutTrace = message; },
		});
		const noTraceMessage: DAPMessage = {
			type: 'event',
			seq: 1,
			event: 'circular',
			arguments: circular,
		};
		await noTraceTransport.receive(noTraceMessage);
		expect(deliveredWithoutTrace).toBe(noTraceMessage);

		const traceTransport = new ControlledTransport();
		const traces: string[] = [];
		let deliveredWithTrace: DAPMessage | undefined;
		traceTransport.bind({
			onDebugProtocol: (message) => traces.push(message),
			onReceive: async (message) => { deliveredWithTrace = message; },
		});
		const binary = new Uint8Array([1, 2, 3]);
		const tracedCircular = {} as Record<string, unknown>;
		tracedCircular.self = tracedCircular;
		const traceMessage: DAPMessage = {
			type: 'event',
			seq: 2,
			event: 'binary',
			arguments: { data: binary, userToken: 'rr_do-not-log', tracedCircular },
		};
		await traceTransport.receive(traceMessage);

		expect(traces).toEqual(['RECV: {"type":"event","seq":2,"event":"binary","arguments":{"data":"<3 bytes>","userToken":"<redacted>","tracedCircular":{"self":"<circular>"}}}']);
		expect(deliveredWithTrace).toBe(traceMessage);
		expect(deliveredWithTrace?.arguments?.data).toBe(binary);
	});
});

describe('DAPClient request timeout', () => {
	/** The client's private pending-request table, read for assertions only. */
	const pendingOf = (client: DAPClient): Map<number, unknown> => (client as unknown as { _pendingRequests: Map<number, unknown> })._pendingRequests;

	test('a request past its timeout is rejected and removed from pending', async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);

		// A per-call timeout shorter than the client's 1 s default; the transport never answers.
		const request = requestOutcome(client.request({ type: 'request', seq: 0, command: 'rrext_deploy_app', arguments: { subcommand: 'developer_status' } }, 20));
		expect(pendingOf(client).size).toBe(1);

		const outcome = await request;
		expect(outcome.status).toBe('rejected');
		expect(String((outcome as { error: unknown }).error)).toMatch(/timed out after 20ms/);
		expect(pendingOf(client).size).toBe(0);

		// A reply that arrives after the timeout is ignored, not delivered or re-registered.
		await transport.receive(responseFor(transport.sent[0], { developerId: 'acme' }));
		expect(pendingOf(client).size).toBe(0);
	});
});

describe('DAPClient send refusals', () => {
	test("a message the transport refuses for its size fails its request with the transport's reason", async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);
		const refusal = new RangeError('The message is 300 bytes; the server takes at most 200 bytes in one WebSocket message');
		transport.send = async () => {
			throw refusal;
		};

		const outcome = await requestOutcome(client.request({ type: 'request', seq: 0, command: 'rrext_store', arguments: { subcommand: 'fs_write' } }));

		// The caller reads the limit, not a bare "could not send", and the request is not left pending.
		// The very error the transport threw: toEqual compares two errors by message alone, so it would
		// take a plain Error with the same words, which has lost the RangeError class callers test for
		expect(outcome.status).toBe('rejected');
		expect((outcome as { error: unknown }).error).toBe(refusal);
		expect((client as unknown as { _pendingRequests: Map<number, unknown> })._pendingRequests.size).toBe(0);
	});

	test('any other send failure rejects with ConnectionException', async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);
		transport.send = async () => {
			throw new Error('socket gone');
		};

		const outcome = await requestOutcome(client.request({ type: 'request', seq: 0, command: 'ping' }));

		expect(outcome.status).toBe('rejected');
		expect((outcome as { error: unknown }).error).toBeInstanceOf(ConnectionException);
		expect(String((outcome as { error: unknown }).error)).toMatch(/Could not send request/);
	});

	test('a ConnectionException thrown by transport.send() is preserved verbatim', async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);
		const sendErr = new ConnectionException({ message: 'Connection lost during send: broken pipe' });
		transport.send = async () => {
			throw sendErr;
		};

		const outcome = await requestOutcome(client.request({ type: 'request', seq: 0, command: 'ping' }));

		expect(outcome.status).toBe('rejected');
		expect((outcome as { error: unknown }).error).toBe(sendErr);
	});

	test('transport loss rejects in-flight and subsequent requests with ConnectionException', async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);

		const inFlight = requestOutcome(client.request({ type: 'request', seq: 0, command: 'rrext_get_tasks' }));
		await transport.disconnected('Connection closed unexpectedly', true);

		const first = await inFlight;
		expect(first.status).toBe('rejected');
		expect((first as { error: unknown }).error).toBeInstanceOf(ConnectionException);
		expect((first as { error: Error }).error.message).toBe('Connection closed unexpectedly');

		const next = await requestOutcome(client.request({ type: 'request', seq: 0, command: 'rrext_get_tasks' }));
		expect(next.status).toBe('rejected');
		expect((next as { error: unknown }).error).toBeInstanceOf(ConnectionException);
		expect((next as { error: Error }).error.message).toBe('Server is not connected');
	});
});

describe('DAPClient abandoned pipe open cleanup', () => {
	test('late open grant after timeout sends cancel then close to release the pipe slot', async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);

		const openReq = client.buildRequest('rrext_process', {
			arguments: { subcommand: 'open', mimeType: 'text/plain' },
			token: 'addr-token',
		});
		const openOutcome = await requestOutcome(client.request(openReq, 20));
		expect(openOutcome.status).toBe('rejected');
		expect(String((openOutcome as { error: unknown }).error)).toMatch(/timed out after 20ms/);

		// Auto-reply to follow-up cancel/close frames so the cleanup sequence runs to completion.
		const origSend = transport.send.bind(transport);
		transport.send = async (msg: DAPMessage) => {
			await origSend(msg);
			if (msg.command === 'rrext_process' && (msg.arguments?.subcommand === 'cancel' || msg.arguments?.subcommand === 'close')) {
				setImmediate(() => {
					void transport.receive(responseFor(msg, {}));
				});
			}
		};

		// Deliver the late open grant; controlId overrides the fallback token.
		await transport.receive(responseFor(transport.sent[0], { pipeId: 7, traceId: 'tr-1', controlId: 'ctrl-42' }));
		await new Promise((resolve) => setTimeout(resolve, 25));

		const followUps = transport.sent.slice(1);
		expect(followUps.map((m) => m.arguments)).toEqual([
			{ subcommand: 'cancel', pipeId: 7, traceId: 'tr-1', token: 'ctrl-42' },
			{ subcommand: 'close', pipeId: 7, traceId: 'tr-1', token: 'ctrl-42' },
		]);
	});

	test('late failed open reply or reply on a replaced transport sends no cleanup', async () => {
		const transport = new ControlledTransport();
		const client = new ObservableDAPClient(transport);

		const failedOpenReq = client.buildRequest('rrext_process', {
			arguments: { subcommand: 'open' },
			token: 'tok-1',
		});
		const firstOutcome = await requestOutcome(client.request(failedOpenReq, 20));
		expect(firstOutcome.status).toBe('rejected');

		await transport.receive({
			type: 'response',
			seq: 2001,
			request_seq: transport.sent[0].seq,
			command: 'rrext_process',
			success: false,
			message: 'busy',
		});
		await new Promise((resolve) => setTimeout(resolve, 20));
		expect(transport.sent).toHaveLength(1);

		// Second timed-out open followed by transport replacement: old reply must not touch new transport.
		const replacedOpenReq = client.buildRequest('rrext_process', {
			arguments: { subcommand: 'open' },
			token: 'tok-2',
		});
		const secondOutcome = await requestOutcome(client.request(replacedOpenReq, 20));
		expect(secondOutcome.status).toBe('rejected');

		const replacement = new ControlledTransport();
		client.bindTransport(replacement);
		await transport.receive(responseFor(transport.sent[1], { pipeId: 9, controlId: 'ctrl-9' }));
		await new Promise((resolve) => setTimeout(resolve, 20));
		expect(replacement.sent).toHaveLength(0);
	});
});
