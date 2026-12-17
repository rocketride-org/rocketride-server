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
 * A pipe's trace level is part of its transaction: given when the DataPipe is
 * created, sent on the open frame and on no later frame.
 */

import { DataPipe, RocketRideClient } from '../src/client/client';
import { Question } from '../src/client/schema/Question';

type Packet = Record<string, unknown>;

/** A client stub that answers each request from a script and records what was sent. */
function stubClient(script: Packet[]): { client: RocketRideClient; sent: Packet[] } {
	const sent: Packet[] = [];
	const client = {
		buildRequest: (command: string, extra: Packet) => ({ command, ...extra }),
		request: async (request: Packet) => {
			sent.push(request);
			return script.shift() ?? { success: false, message: 'script exhausted' };
		},
		didFail: (r: Packet) => r.success === false,
	} as unknown as RocketRideClient;
	return { client, sent };
}

/** The arguments of one recorded frame. */
const argumentsOf = (packet: Packet): Packet => packet.arguments as Packet;

describe('DataPipe trace level', () => {
	it('rides the open frame and no later frame', async () => {
		const { client, sent } = stubClient([
			{ success: true, body: { pipeId: 7 } },
			{ success: true, body: {} },
			{ success: true, body: {} },
		]);
		const pipe = new DataPipe(client, 'acme.docBrain', {}, 'text/plain', undefined, undefined, undefined, undefined, 'full');

		await pipe.open();
		await pipe.write(new TextEncoder().encode('hello'));
		await pipe.close();

		expect(sent.map((packet) => argumentsOf(packet).subcommand)).toEqual(['open', 'write', 'close']);
		expect(argumentsOf(sent[0]).pipelineTraceLevel).toBe('full');
		expect(sent.slice(1).every((packet) => !('pipelineTraceLevel' in argumentsOf(packet)))).toBe(true);
	});

	it('is absent from the open of a pipe given none', async () => {
		const { client, sent } = stubClient([{ success: true, body: { pipeId: 7 } }]);
		const pipe = new DataPipe(client, 'acme.docBrain', {}, 'text/plain');

		await pipe.open();

		expect('pipelineTraceLevel' in argumentsOf(sent[0])).toBe(false);
	});
});

describe("submit()'s trace level", () => {
	/**
	 * Run one submit() through a client whose requests are answered from here and recorded.
	 *
	 * @param serverFeatures - What the server named at login
	 * @param onSSE - An SSE callback, or none
	 * @returns Every request the client sent
	 */
	async function submitted(serverFeatures: string[], onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>): Promise<Packet[]> {
		const sent: Packet[] = [];
		const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
		(client as unknown as { _connectResult: Packet })._connectResult = { serverFeatures };
		(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
			sent.push(request);
			return { success: true, body: { token: '=control/abcd', address: 'acme.docBrain.src', pipeId: 7 } };
		};

		await client.submit({ name: 'acme.docBrain', data: 'hello', pipelineTraceLevel: 'full', onSSE });
		return sent;
	}

	it('rides the inline request', async () => {
		const sent = await submitted(['process']);

		expect(sent.map((packet) => packet.command)).toEqual(['rrext_submit']);
		expect(argumentsOf(sent[0]).pipelineTraceLevel).toBe('full');
	});

	it('rides the open of the pipe the payload streams through, as a pipe given it sends it', async () => {
		// A server that does not stamp a one-frame request's events gets an SSE caller's payload through a pipe
		const sent = await submitted([], async () => {});

		const opens = sent.filter((packet) => argumentsOf(packet)?.subcommand === 'open');
		expect(opens).toHaveLength(1);
		expect(argumentsOf(opens[0]).pipelineTraceLevel).toBe('full');
		expect(sent.filter((packet) => argumentsOf(packet)?.subcommand === 'write').every((packet) => !('pipelineTraceLevel' in argumentsOf(packet)))).toBe(true);
	});
});

describe("chat()'s trace level", () => {
	it.each([
		[['process'], 'process'],
		[[], 'open'],
	])('rides the frame that takes the pipe (server features %j: %s)', async (serverFeatures, first) => {
		const sent: Packet[] = [];
		const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
		(client as unknown as { _connectResult: Packet })._connectResult = { serverFeatures };
		(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
			sent.push(request);
			return { success: true, body: { pipeId: 7 } };
		};
		const question = new Question();
		question.addQuestion('hi');

		await client.chat({ token: 'tok', question, pipelineTraceLevel: 'full' });

		expect(argumentsOf(sent[0]).subcommand).toBe(first);
		expect(argumentsOf(sent[0]).pipelineTraceLevel).toBe('full');
	});
});
