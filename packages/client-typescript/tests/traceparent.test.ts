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
 * A caller's W3C trace context rides the frame that starts its request: a
 * pipe's open, a one-frame send, a submit (and the open a large submit streams
 * on). It rides no later frame, and a call given none sends none.
 */

import { describe, expect, it } from '@jest/globals';

import { RocketRideClient } from '../src/client/client';

type Packet = Record<string, unknown>;

const TRACEPARENT = '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01';

/** A client whose requests are answered here and recorded; `oneFrame` is what the server named at login. */
function recordingClient(oneFrame: boolean, body: Packet = { pipeId: 3, traceId: '1.1.9' }): { client: RocketRideClient; sent: Packet[] } {
	const sent: Packet[] = [];
	const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
	(client as unknown as { _connectResult: Packet })._connectResult = oneFrame ? { serverFeatures: ['process'] } : {};
	(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
		sent.push(request);
		return { success: true, body };
	};
	return { client, sent };
}

/** The arguments of one recorded frame. */
const argumentsOf = (packet: Packet): Packet => packet.arguments as Packet;

describe('a caller trace context', () => {
	it("rides a pipe's open and no later frame", async () => {
		const { client, sent } = recordingClient(false);

		const pipe = await client.pipe('tok', {}, 'text/plain', undefined, undefined, undefined, undefined, undefined, TRACEPARENT);
		await pipe.open();
		await pipe.write(new TextEncoder().encode('hello'));
		await pipe.close();

		expect(sent.map((packet) => argumentsOf(packet).subcommand)).toEqual(['open', 'write', 'close']);
		expect(argumentsOf(sent[0]).traceparent).toBe(TRACEPARENT);
		expect(sent.slice(1).every((packet) => !('traceparent' in argumentsOf(packet)))).toBe(true);
	});

	it.each([
		[true, 'process'],
		[false, 'open'],
	])('rides a send in its one frame or on its pipe open (one frame: %s)', async (oneFrame, first) => {
		const { client, sent } = recordingClient(oneFrame);

		await client.send('tok', 'hello', {}, undefined, undefined, undefined, undefined, TRACEPARENT);

		expect(argumentsOf(sent[0]).subcommand).toBe(first);
		expect(argumentsOf(sent[0]).traceparent).toBe(TRACEPARENT);
	});

	it('rides a submit, and the open of the pipe it streams on', async () => {
		const inline = recordingClient(true, { token: '=control/abcd', address: 'acme.docBrain.src' });
		await inline.client.submit({ name: 'acme.docBrain', data: 'hi', traceparent: TRACEPARENT });
		expect(inline.sent[0].command).toBe('rrext_submit');
		expect(argumentsOf(inline.sent[0]).traceparent).toBe(TRACEPARENT);

		const streamed = recordingClient(false, { token: '=control/abcd', address: 'acme.docBrain.src', pipeId: 3 });
		await streamed.client.submit({ name: 'acme.docBrain', data: 'hi', traceparent: TRACEPARENT, onSSE: async () => {} });
		expect(streamed.sent.map((packet) => argumentsOf(packet).subcommand ?? packet.command)).toEqual(['rrext_submit', 'open', 'write', 'close']);
		expect(argumentsOf(streamed.sent[0]).traceparent).toBe(TRACEPARENT);
		expect(argumentsOf(streamed.sent[1]).traceparent).toBe(TRACEPARENT);
	});

	it.each([true, false])('is absent from every frame of a call given none (one frame: %s)', async (oneFrame) => {
		const { client, sent } = recordingClient(oneFrame, { token: '=control/abcd', pipeId: 3 });

		await client.send('tok', 'hello');
		await client.submit({ name: 'acme.docBrain', data: 'hi' });

		expect(sent.every((packet) => !('traceparent' in argumentsOf(packet)))).toBe(true);
	});
});
