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
 * `chat()` carries per-call parameter values, as `send()` and `pipe()` do.
 *
 * A question names, for example, the conversation a memory node continues through a per-call
 * parameter. The cases read the values off the frame that takes the pipe, which is what the server
 * sees: the one `process` frame, or the open of a pipe a client streams through. The Python client
 * changes with this one.
 */

import { describe, expect, it } from '@jest/globals';

import { RocketRideClient } from '../src/client/client';
import { Question } from '../src/client/schema/Question';

type Packet = Record<string, unknown>;

describe.each([false, true])('the params chat() sends (streamed: %s)', (streamed) => {
	it('sends them on the frame that takes the pipe', async () => {
		const sent: Packet[] = [];
		const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
		(client as unknown as { _connectResult: Packet })._connectResult = streamed ? {} : { serverFeatures: ['process'] };
		(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
			sent.push(request);
			return { success: true, body: { pipeId: 7 } };
		};
		const question = new Question();
		question.addQuestion('Which language do I prefer?');

		await client.chat({ token: 'acme.docBrain', question, params: { session: 's1' } });

		const args = sent[0].arguments as Packet;
		expect(args.subcommand).toBe(streamed ? 'open' : 'process');
		expect(args.params).toEqual({ session: 's1' });
	});
});
