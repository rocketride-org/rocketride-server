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
 * What type `send()` opens the pipe as, which the documentation has always promised it detects.
 *
 * A string with no `mimetype` opened the pipe as `application/octet-stream` — the pipe's own
 * default, for data nothing has looked at — so a node that branches on text took the branch for
 * bytes, on the one call shape where the type is not a guess: a string IS text, and `send()` has
 * just encoded it as UTF-8. These cases read the type off the frame that takes the pipe, which is
 * what the server sees, rather than off the DataPipe's field. The Python client changes with this one.
 */

import { describe, expect, it } from '@jest/globals';

import { RocketRideClient } from '../src/client/client';

type Packet = Record<string, unknown>;

/**
 * Send one payload through a client whose requests are answered from here, and read the type off
 * the frame that takes the pipe: the one `process` frame a small payload goes in, or (`streamed`)
 * the open frame of the pipe a client streams through to a server that does not name that request.
 */
async function openFrameType(data: string | Uint8Array, mimetype?: string, streamed = false): Promise<unknown> {
	const sent: Packet[] = [];
	const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
	// What the server named at login: one-frame requests, or nothing
	(client as unknown as { _connectResult: Packet })._connectResult = streamed ? {} : { serverFeatures: ['process'] };
	(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
		sent.push(request);
		return { success: true, body: { pipeId: 7 } };
	};

	await client.send('acme.docBrain', data, {}, mimetype);

	expect((sent[0].arguments as Packet).subcommand).toBe(streamed ? 'open' : 'process');
	return (sent[0].arguments as Packet).mimeType;
}

describe.each([false, true])('the type send() opens a pipe as (streamed: %s)', (streamed) => {
	it('sends a string as text', async () => {
		expect(await openFrameType('Analyse this text for sentiment', undefined, streamed)).toBe('text/plain');
	});

	it('still obeys an explicit type', async () => {
		// Detection is a default, not an override
		expect(await openFrameType('{"name":"John"}', 'application/json', streamed)).toBe('application/json');
	});

	it('still sends binary as octet-stream', async () => {
		// The control: nothing can be detected from bytes without reading them, so the old default
		// stands, and the detection must not widen into "everything is text"
		expect(await openFrameType(new Uint8Array([0, 1, 2]), undefined, streamed)).toBe('application/octet-stream');
	});
});

describe('the type a pipe opens as', () => {
	it('still opens a pipe given no type as octet-stream', async () => {
		// The second control: `pipe()` is opened before anything is written, so it has nothing to
		// detect from, and this change is about the one entry point that holds the payload already
		const sent: Packet[] = [];
		const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
		(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
			sent.push(request);
			return { success: true, body: { pipeId: 7 } };
		};

		const pipe = await client.pipe('acme.docBrain');
		await pipe.open();

		expect((sent[0].arguments as Packet).mimeType).toBe('application/octet-stream');
	});
});


describe("submit()'s inline request carries the same rule", () => {
	// submit() streams only when the payload is large or the caller wants SSE; otherwise the data
	// travels inline in the one request, where an absent `mimetype` was left out and the server
	// filled `application/octet-stream`. So the same call meant text or binary depending on the
	// payload's size, and the documented default was true of one path only.

	async function submitArguments(data: string | Uint8Array, mimetype?: string): Promise<Packet> {
		const sent: Packet[] = [];
		const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
		(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
			sent.push(request);
			return { success: true, body: { token: '=control/abcd', address: 'acme.docBrain.src' } };
		};

		await client.submit({ name: 'acme.docBrain', data, mimetype });

		expect(sent[0].command).toBe('rrext_submit');
		return sent[0].arguments as Packet;
	}

	it('sends an inline string as text', async () => {
		expect((await submitArguments('Analyse this text for sentiment')).mimetype).toBe('text/plain');
	});

	it('obeys an explicit type', async () => {
		expect((await submitArguments('{"name": "John"}', 'application/json')).mimetype).toBe('application/json');
	});

	it('names no type for inline bytes, leaving the server its own default', async () => {
		// The control: nothing can be detected from bytes without reading them, so the detection
		// must not widen into "everything is text".
		expect((await submitArguments(new Uint8Array([0, 1, 2]))).mimetype).toBeUndefined();
	});
});


describe("submit() classifies the payload it captured, not a later one", () => {
	// `submit()` captures the payload on one line and, given a `filepath`, awaits the pipeline file
	// before the request is built. A caller that reuses its options object can replace
	// `options.data` while that read is in flight; reading it again afterwards would send the
	// captured payload labelled from the replacement.
	//
	// The file loader is stubbed rather than given a real path: the real one reaches `fs/promises`
	// through a dynamic `import()`, which jest refuses without --experimental-vm-modules. The stub's
	// `readFile` yields, which is what makes the window the case needs.

	type Loaded = { readFile: (file: string) => Promise<Uint8Array> };

	function clientWithStubbedFileLoad(sent: Packet[], onRead?: () => void): RocketRideClient {
		const client = new RocketRideClient({ uri: 'ws://127.0.0.1:9', auth: 'test' });
		(client as unknown as { request: (request: Packet) => Promise<Packet> }).request = async (request: Packet) => {
			sent.push(request);
			return { success: true, body: { token: '=control/abcd', address: 'acme.docBrain.src' } };
		};
		(client as unknown as { _loadNodeFsPromises: () => Promise<Loaded> })._loadNodeFsPromises = async () => ({
			readFile: async () => {
				// The window: the caller's swap happens while this is pending
				await new Promise((resolve) => setTimeout(resolve, 0));
				if (onRead) onRead();
				return Buffer.from(JSON.stringify({ pipeline: { schema: 2, project_id: 'p-1', components: [] } }), 'utf-8');
			},
		});
		return client;
	}

	it('sends captured bytes with no type even when a string replaces them during the file load', async () => {
		const sent: Packet[] = [];
		const options: { filepath: string; data: string | Uint8Array } = { filepath: 'echo.pipe', data: new Uint8Array([65]) };
		const client = clientWithStubbedFileLoad(sent, () => {
			// Swapped in while the pipeline file is being read
			options.data = 'now a string';
		});

		await client.submit(options);

		const sentArguments = sent[0].arguments as Packet;
		// The payload sent is the one captured at the call: bytes, so no type is named and the
		// server applies `application/octet-stream`. Labelling those bytes `text/plain` is the defect.
		expect(sentArguments.mimetype).toBeUndefined();
	});

	it('still sends a captured string as text when nothing replaces it', async () => {
		// The control: an ordinary file-based call is unchanged by the capture, and it passes on the
		// code before the change too.
		const sent: Packet[] = [];
		const client = clientWithStubbedFileLoad(sent);

		await client.submit({ filepath: 'echo.pipe', data: 'Analyse this text for sentiment' });

		expect((sent[0].arguments as Packet).mimetype).toBe('text/plain');
	});
});
