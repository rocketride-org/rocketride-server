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
 * `submit()` by a name that gives a version (`:1`), when the payload streams: the
 * control can move to another version before the pipe's open reaches it, so the
 * open says which version the data is for.
 */

import { RocketRideClient } from '../src/client/client';

type Packet = Record<string, unknown>;

/**
 * Run one submit() that streams, through a client whose requests are answered from here.
 *
 * @param name - The name submitted
 * @returns The arguments of every request the client sent
 */
async function streamed(name: string): Promise<Packet[]> {
	const sent: Packet[] = [];
	const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
	(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
		sent.push(request.arguments as Packet);
		return { success: true, body: { token: '=control/abcd', address: 'acme.docBrain.src', version: 7, pipeId: 3 } };
	};
	// An SSE callback sends the payload through a pipe on a server that names no one-frame requests
	await client.submit({ name, data: 'hello', onSSE: async () => {} });
	return sent;
}

describe("a streamed submit()'s open", () => {
	it.each([
		['acme.docBrain:1', 1],
		['acme.docBrain.chat:12', 12],
		['@me/acme.docBrain:3', 3],
		['=team/t1/acme.docBrain:2', 2],
		['@me/acme.docBrain:3/', 3],
		['acme.docBrain', undefined],
		['@a:1/acme.docBrain', undefined],
	])('of %s gives version %s', async (name, version) => {
		const [submit, opened, ...later] = await streamed(name);

		expect(submit.name).toBe(name);
		expect('version' in submit).toBe(false);
		expect(opened.subcommand).toBe('open');
		expect(opened.version).toBe(version);
		expect('version' in opened).toBe(version !== undefined);
		expect(later.map((frame) => frame.subcommand)).toEqual(['write', 'close']);
		expect(later.some((frame) => 'version' in frame)).toBe(false);
	});
});
