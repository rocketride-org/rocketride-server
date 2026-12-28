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
 * Media in a question, on the client's side of the wire (no server):
 *
 * - `fsUpload()` writes a file in chunks of at most `STREAM_CHUNK` bytes on one write handle and
 *   commits it; a failed write discards the handle instead of committing it;
 * - `submit()` takes the token of a running pipeline and sends to it as `send()` does;
 * - `chat()` sends exactly the request `submit()` sends for the same question built by hand, by
 *   token and by name, with a per-call model;
 * - every attachment of a question, and of its history, is uploaded to `.tmp/` and sent by path,
 *   with no inline `data` left in what goes out.
 *
 * The Python client's `test_chat_attachments.py` holds the same cases.
 */

import { createReadStream, mkdtempSync, readFileSync, writeFileSync } from 'fs';
import { open, type FileHandle } from 'fs/promises';
import { tmpdir } from 'os';
import { join } from 'path';
import { describe, expect, it } from '@jest/globals';

import { RocketRideClient, type ChatOptions, type SubmitOptions } from '../src/client/client';
import type { PIPELINE_RESULT } from '../src/client/types/data';
import type { SUBMIT_RESULT } from '../src/client/types/pipeline';
import { STREAM_CHUNK } from '../src/client/constants';
import { CommandException } from '../src/client/exceptions';
import { Question } from '../src/client/schema/Question';

type Packet = Record<string, unknown>;

/** The stamps a name call's `rrext_submit` answers with. */
const STAMPS = { token: '=control/1234abcd1234abcd1234abcd1234abcd', address: 'acme.vision.chat_1', resolved: '@me', engineKey: 'k', converged: 'none', ignored: [] };

/**
 * The client's private seams these tests replace: what the server named at login, the transport's
 * `request()`, and the loader of Node's `fs/promises`. Private on the class, so reached here only.
 */
interface ClientSeams {
	_connectResult: Packet;
	request: (request: Packet) => Promise<Packet>;
	_loadNodeFsPromises: () => Promise<{ open: (path: string, flags: string) => Promise<FileHandle> }>;
}

/**
 * The client's private seams (see {@link ClientSeams}).
 *
 * @param client - The client under test
 */
function seams(client: RocketRideClient): ClientSeams {
	return client as unknown as ClientSeams;
}

/**
 * The client as an untyped (JavaScript) caller sees it: no overload stops a call the types forbid,
 * so the client's own refusals are what the test reaches.
 *
 * @param client - The client under test
 */
function untyped(client: RocketRideClient): Record<string, (...args: unknown[]) => Promise<unknown>> {
	return client as unknown as Record<string, (...args: unknown[]) => Promise<unknown>>;
}

/**
 * A client whose requests are recorded and answered here.
 *
 * @param features - What the server named at login (`process`: one-frame requests)
 * @param refuse - A request to refuse, by its store subcommand (`fs_write`, ...)
 */
function scripted(features: string[] = ['process'], refuse?: string): { client: RocketRideClient; sent: Packet[] } {
	const sent: Packet[] = [];
	const client = new RocketRideClient({ env: {}, persist: false });
	seams(client)._connectResult = { serverFeatures: features };
	let handles = 0;
	seams(client).request = async (request: Packet) => {
		sent.push(request);
		const args = (request.arguments ?? {}) as Packet;
		if (request.command === 'rrext_store') {
			if (args.subcommand === refuse) return { success: false, message: `${refuse} refused` };
			if (args.subcommand === 'fs_open') return { success: true, body: { handle: `h${++handles}` } };
			if (args.subcommand === 'fs_write') return { success: true, body: { bytesWritten: (args.data as Uint8Array).length } };
			return { success: true, body: {} };
		}
		if (request.command === 'rrext_submit') return { success: true, body: { ...STAMPS, answers: ['by name'] } };
		return { success: true, body: { pipeId: 7, answers: ['by token'] } };
	};
	return { client, sent };
}

/** The store requests that were sent, as `subcommand` and arguments. */
function storeCalls(sent: Packet[]): Packet[] {
	return sent.filter((request) => request.command === 'rrext_store').map((request) => request.arguments as Packet);
}

/** `count` bytes counting up, so a chunk out of place shows. */
function bytes(count: number) {
	const out = new Uint8Array(count);
	for (let i = 0; i < count; i += 1) out[i] = i % 251;
	return out;
}

/** The shared fixture's string-file cases (`answer_items.json`, `stringFile`), as the Python suite reads them. */
const STRING_FILE: { rule: string; cases: Array<{ name: string; item: { type: string; value: Record<string, unknown> } }> } = JSON.parse(readFileSync(join(__dirname, '../../client-python/tests/fixtures/answer_items.json'), 'utf8')).stringFile;

/** A folder of this run's own, for the local files the cases read or must not read. */
const LOCAL_DIR = mkdtempSync(join(tmpdir(), 'rr-attach-'));

/** A local file a stream case reads. */
const LOCAL_PHOTO = join(LOCAL_DIR, 'photo.png');

/** A real local file no upload may read, by its path. */
function secretFile(): string {
	const path = join(LOCAL_DIR, 'secret.txt');
	writeFileSync(path, 'not for upload');
	return path;
}

/**
 * Record every local path the upload's reader opens; the open itself is Node's own (`fs/promises`,
 * which the client's run-time loader cannot load under jest).
 *
 * @param client - The client under test
 * @returns The paths opened, in order
 */
function recordOpens(client: RocketRideClient): string[] {
	const opened: string[] = [];
	seams(client)._loadNodeFsPromises = async () => ({
		open: (path: string, flags: string) => {
			opened.push(path);
			return open(path, flags);
		},
	});
	return opened;
}

/** The question JSON a request carried. */
function sentQuestion(request: Packet): Packet {
	const data = (request.arguments as Packet).data as Uint8Array;
	return JSON.parse(new TextDecoder().decode(data)) as Packet;
}

describe('fsUpload() writes in chunks on one handle', () => {
	it('splits bytes into writes of at most STREAM_CHUNK and commits once', async () => {
		const { client, sent } = scripted();
		const payload = bytes(STREAM_CHUNK * 2 + 17);

		const stored = await client.fsUpload('.tmp/a.bin', payload);

		const calls = storeCalls(sent);
		expect(calls.map((call) => call.subcommand)).toEqual(['fs_open', 'fs_write', 'fs_write', 'fs_write', 'fs_close']);
		expect(calls[0]).toMatchObject({ path: '.tmp/a.bin', mode: 'w' });
		const writes = calls.filter((call) => call.subcommand === 'fs_write').map((call) => call.data as Uint8Array);
		expect(writes.map((w) => w.length)).toEqual([STREAM_CHUNK, STREAM_CHUNK, 17]);
		// The chunks, put back together, are the payload in order
		expect(Buffer.concat(writes.map((w) => Buffer.from(w))).equals(Buffer.from(payload))).toBe(true);
		expect(calls[4]).toEqual({ subcommand: 'fs_close', handle: 'h1', mode: 'w' });
		expect(stored).toEqual({ path: '.tmp/a.bin', size: payload.length });
	});

	it('reads a Blob slice by slice', async () => {
		const { client, sent } = scripted();
		const payload = bytes(STREAM_CHUNK + 5);

		const stored = await client.fsUpload('.tmp/b.png', new Blob([payload], { type: 'image/png' }));

		const writes = storeCalls(sent).filter((call) => call.subcommand === 'fs_write').map((call) => (call.data as Uint8Array).length);
		expect(writes).toEqual([STREAM_CHUNK, 5]);
		expect(stored.size).toBe(payload.length);
	});

	it('regroups a stream of small pieces into full chunks', async () => {
		const { client, sent } = scripted();
		async function* pieces(): AsyncGenerator<Uint8Array> {
			// 64 KiB reads, as a Node file stream gives them
			for (let i = 0; i < 5; i += 1) yield bytes(64 * 1024);
		}

		await client.fsUpload('.tmp/c.mp4', pieces());

		const writes = storeCalls(sent).filter((call) => call.subcommand === 'fs_write').map((call) => (call.data as Uint8Array).length);
		expect(writes).toEqual([STREAM_CHUNK, 5 * 64 * 1024 - STREAM_CHUNK]);
	});

	it('discards the handle when a write fails, and never commits it', async () => {
		const { client, sent } = scripted(['process'], 'fs_write');

		await expect(client.fsUpload('.tmp/d.bin', bytes(10))).rejects.toBeInstanceOf(CommandException);

		const calls = storeCalls(sent);
		expect(calls.map((call) => call.subcommand)).toEqual(['fs_open', 'fs_write', 'fs_close']);
		expect(calls[2]).toEqual({ subcommand: 'fs_close', handle: 'h1', mode: 'w', discard: true });
	});

	it('opens no handle for a local path that cannot be read', async () => {
		const { client, sent } = scripted();
		seams(client)._loadNodeFsPromises = async () => ({
			open: async () => Promise.reject(Object.assign(new Error('ENOENT: no such file'), { code: 'ENOENT' })),
		});

		await expect(client.fsUpload('.tmp/e.png', 'missing.png')).rejects.toThrow('ENOENT');
		expect(storeCalls(sent)).toEqual([]);
	});
});

describe('submit() by token', () => {
	it('sends in one process frame on the token, as send() does', async () => {
		const { client, sent } = scripted();

		const result = await client.submit({ token: STAMPS.token, data: 'hello', params: { model: 'gpt-5' }, pipelineTraceLevel: 'full' });

		expect(sent).toHaveLength(1);
		expect(sent[0].command).toBe('rrext_process');
		const args = sent[0].arguments as Packet;
		// The token rides in the request's arguments, where buildRequest() puts it for send()
		expect(args).toMatchObject({ token: STAMPS.token, subcommand: 'process', mimeType: 'text/plain', params: { model: 'gpt-5' }, pipelineTraceLevel: 'full', object: { size: 5 } });
		// The close body alone: nothing was resolved, so there are no stamps
		expect(result).toEqual({ pipeId: 7, answers: ['by token'] });
	});

	it('streams through a pipe on the token to a server without one-frame requests', async () => {
		const { client, sent } = scripted([]);

		await client.submit({ token: STAMPS.token, data: 'hello' });

		expect(sent.map((request) => (request.arguments as Packet).subcommand)).toEqual(['open', 'write', 'close']);
		expect(sent.every((request) => (request.arguments as Packet).token === STAMPS.token)).toBe(true);
	});

	it('refuses what does not apply to a running pipeline, and a call with no data', async () => {
		const { client, sent } = scripted();

		await expect(client.submit({ token: STAMPS.token, data: 'x', source: 'chat_2' })).rejects.toThrow('takes no source');
		await expect(client.submit({ token: STAMPS.token })).rejects.toThrow('needs data');
		await expect(untyped(client).submit.call(client, { token: STAMPS.token, name: 'acme.vision', data: 'x' })).rejects.toThrow('exactly one of name, pipeline, filepath or app');
		expect(sent).toEqual([]);
	});
});

describe('chat() sends what submit() sends', () => {
	/** A question built by hand, with nothing to upload. */
	function plainQuestion(): Question {
		const question = new Question();
		question.addQuestion('What is in this picture?');
		return question;
	}

	it('by token: the same request as submit() with the question by hand, and the same result', async () => {
		const viaChat = scripted();
		const chatResult = await viaChat.client.chat({ token: STAMPS.token, question: plainQuestion() });

		const viaSubmit = scripted();
		const submitResult = await viaSubmit.client.submit({ token: STAMPS.token, data: JSON.stringify(plainQuestion().toDict()), objinfo: { name: 'Question 1' }, mimetype: 'application/rocketride-question' });

		expect(viaChat.sent).toEqual(viaSubmit.sent);
		expect((viaChat.sent[0].arguments as Packet).mimeType).toBe('application/rocketride-question');
		expect(chatResult).toEqual(submitResult);
	});

	it('by name, with a per-call model: the same rrext_submit, and the stamps beside the answers', async () => {
		const viaChat = scripted();
		const chatResult = await viaChat.client.chat({ name: 'acme.vision', question: plainQuestion(), params: { model: 'gpt-5' } });

		const viaSubmit = scripted();
		await viaSubmit.client.submit({ name: 'acme.vision', params: { model: 'gpt-5' }, data: JSON.stringify(plainQuestion().toDict()), objinfo: { name: 'Question 1' }, mimetype: 'application/rocketride-question' });

		expect(viaChat.sent).toEqual(viaSubmit.sent);
		expect(viaChat.sent[0].command).toBe('rrext_submit');
		expect(viaChat.sent[0].arguments).toMatchObject({ name: 'acme.vision', params: { model: 'gpt-5' }, mimetype: 'application/rocketride-question' });
		expect(chatResult.token).toBe(STAMPS.token);
		expect(chatResult.answers).toEqual(['by name']);
	});

	it('by token, through a pipe to a server without one-frame requests, as before', async () => {
		const { client, sent } = scripted([]);

		const result = await client.chat({ token: STAMPS.token, question: plainQuestion() });

		expect(sent.map((request) => (request.arguments as Packet).subcommand)).toEqual(['open', 'write', 'close']);
		expect((sent[0].arguments as Packet).mimeType).toBe('application/rocketride-question');
		expect(result).toEqual({ pipeId: 7, answers: ['by token'] });
	});

	it('refuses both a token and a name, and neither', async () => {
		const { client, sent } = scripted();

		await expect(untyped(client).chat.call(client, { token: STAMPS.token, name: 'acme.vision', question: plainQuestion() })).rejects.toThrow('exactly one of token or name');
		await expect(untyped(client).chat.call(client, { question: plainQuestion() })).rejects.toThrow('exactly one of token or name');
		expect(sent).toEqual([]);
	});
});

describe('a variable typed as the exported options type is taken', () => {
	it('submit(SubmitOptions) and chat(ChatOptions) compile and send as their narrowed forms do', async () => {
		const { client, sent } = scripted();
		const question = new Question();
		question.addQuestion('What is in this picture?');
		// Typed as declared, so neither the token nor the name is narrowed for the overloads
		const submitOptions: SubmitOptions = { name: 'acme.vision', data: 'hello' };
		const chatOptions: ChatOptions = { token: STAMPS.token, question };

		const submitted: SUBMIT_RESULT | PIPELINE_RESULT | undefined = await client.submit(submitOptions);
		const chatted: PIPELINE_RESULT = await client.chat(chatOptions);

		expect(sent.map((request) => request.command)).toEqual(['rrext_submit', 'rrext_process']);
		expect(submitted).toEqual({ ...STAMPS, answers: ['by name'] });
		expect(chatted).toEqual({ pipeId: 7, answers: ['by token'] });
	});
});

describe('attachments are uploaded and sent by path', () => {
	/** A question with an image from bytes, a video from a Blob, and a history entry holding inline audio. */
	function questionWithMedia(): Question {
		const question = new Question();
		question.addQuestion('Describe these');
		question.addItem({ type: 'text', value: 'Describe these' });
		question.addItem({ type: 'image', value: { mimeType: 'image/png', file: bytes(10) } });
		question.addItem({ type: 'video', value: { mimeType: 'video/mp4', file: new Blob([bytes(20)]) } });
		question.addItem({ type: 'image', value: { mimeType: 'image/jpeg', path: '.tmp/already.jpg' } });
		question.addHistory({ role: 'user', content: 'plain text history stays as it is' });
		question.addHistory({ role: 'user', content: [{ type: 'audio', value: { mimeType: 'audio/mpeg', data: Buffer.from(bytes(30)).toString('base64') } }] });
		return question;
	}

	it('uploads each to .tmp/ with its extension and replaces its value with { mimeType, path }', async () => {
		const { client, sent } = scripted();
		const question = questionWithMedia();

		await client.chat({ token: STAMPS.token, question });

		// Three uploads, in the order the question holds them, each committed
		const opens = storeCalls(sent).filter((call) => call.subcommand === 'fs_open').map((call) => call.path as string);
		expect(opens).toHaveLength(3);
		// .tmp's one layout: a random id with the type's extension, directly in the folder
		expect(opens[0]).toMatch(/^\.tmp\/[0-9a-f]{32}\.png$/);
		expect(opens[1]).toMatch(/^\.tmp\/[0-9a-f]{32}\.mp4$/);
		expect(opens[2]).toMatch(/^\.tmp\/[0-9a-f]{32}\.mp3$/);
		expect(new Set(opens).size).toBe(3);

		// The question itself now holds the paths, so a second send uploads nothing again
		expect(question.items.map((item) => item.value)).toEqual([
			'Describe these',
			{ mimeType: 'image/png', path: opens[0] },
			{ mimeType: 'video/mp4', path: opens[1] },
			{ mimeType: 'image/jpeg', path: '.tmp/already.jpg' },
		]);
		expect(question.history).toEqual([
			{ role: 'user', content: 'plain text history stays as it is' },
			{ role: 'user', content: [{ type: 'audio', value: { mimeType: 'audio/mpeg', path: opens[2] } }] },
		]);
	});

	it('sends no inline media: no data and no file anywhere in the question that goes out', async () => {
		const { client, sent } = scripted();

		await client.chat({ token: STAMPS.token, question: questionWithMedia() });

		const request = sent.find((r) => r.command === 'rrext_process')!;
		const text = new TextDecoder().decode((request.arguments as Packet).data as Uint8Array);
		expect(text).not.toContain('"data"');
		expect(text).not.toContain('"file"');
		// Every media value is exactly { mimeType, path }: toEqual fails on any other key
		const uploaded = expect.stringMatching(/^\.tmp\/[0-9a-f]{32}\.\w+$/);
		const wire = sentQuestion(request);
		expect(wire.items).toEqual([
			{ type: 'text', value: 'Describe these' },
			{ type: 'image', value: { mimeType: 'image/png', path: uploaded } },
			{ type: 'video', value: { mimeType: 'video/mp4', path: uploaded } },
			{ type: 'image', value: { mimeType: 'image/jpeg', path: '.tmp/already.jpg' } },
		]);
		expect(wire.history).toEqual([
			{ role: 'user', content: 'plain text history stays as it is' },
			{ role: 'user', content: [{ type: 'audio', value: { mimeType: 'audio/mpeg', path: uploaded } }] },
		]);
	});

	it('runs on the wire form a caller builds by hand', async () => {
		const { client, sent } = scripted();
		const wire = { items: [{ type: 'image', value: { mimeType: 'image/webp', data: 'data:image/webp;base64,' + Buffer.from(bytes(4)).toString('base64') } }], history: [] };

		await client.resolveAttachments(wire);

		const open = storeCalls(sent).find((call) => call.subcommand === 'fs_open')!;
		expect(open.path).toMatch(/\.webp$/);
		expect(wire.items[0].value).toEqual({ mimeType: 'image/webp', path: open.path });
		const written = storeCalls(sent).find((call) => call.subcommand === 'fs_write')!;
		expect(Array.from(written.data as Uint8Array)).toEqual(Array.from(bytes(4)));
	});

	describe.each(['items', 'history'])('a string file in a wire object (%s)', (where) => {
		it.each(STRING_FILE.cases)('is refused and nothing is read: $name', async ({ item }) => {
			// Failing first: the object's string file was opened with fs/promises and its bytes uploaded to .tmp
			const { client, sent } = scripted();
			const opened = recordOpens(client);
			const path = secretFile();
			const media = { ...item, value: { ...item.value, file: path } };
			const wire = where === 'items' ? { items: [media], history: [] } : { history: [{ role: 'user', content: [media] }] };

			await expect(client.resolveAttachments(wire)).rejects.toThrow(new RegExp(STRING_FILE.rule));

			expect(opened).toEqual([]);
			expect(storeCalls(sent)).toEqual([]);
			expect(media.value.file).toBe(path);
		});
	});

	it('refuses a string file put in a history entry, and sends nothing', async () => {
		// Failing first: addHistory keeps an entry as given, so its item's path reached the upload
		const { client, sent } = scripted();
		const opened = recordOpens(client);
		const question = new Question();
		question.addQuestion('Describe it');
		question.addHistory(JSON.parse(JSON.stringify({ role: 'user', content: [{ type: 'image', value: { mimeType: 'image/png', file: secretFile() } }] })));

		await expect(client.chat({ token: STAMPS.token, question })).rejects.toThrow(new RegExp(STRING_FILE.rule));

		expect(opened).toEqual([]);
		expect(sent).toEqual([]);
	});

	it.each([
		['a Blob', (payload: Uint8Array<ArrayBuffer>) => new Blob([payload])],
		['a ReadableStream', (payload: Uint8Array<ArrayBuffer>) => new Blob([payload]).stream()],
		['a Node file stream', (_payload: Uint8Array<ArrayBuffer>) => createReadStream(LOCAL_PHOTO)],
	])('still attaches the bytes of %s', async (_kind, source) => {
		const { client, sent } = scripted();
		const payload = bytes(STREAM_CHUNK + 3);
		writeFileSync(LOCAL_PHOTO, payload);
		const question = new Question();
		question.addQuestion('Describe it');
		question.addItem({ type: 'image', value: { mimeType: 'image/png', file: source(payload) } });

		await client.chat({ token: STAMPS.token, question });

		const writes = storeCalls(sent)
			.filter((call) => call.subcommand === 'fs_write')
			.map((call) => Buffer.from(call.data as Uint8Array));
		expect(Buffer.concat(writes).equals(Buffer.from(payload))).toBe(true);
		expect(question.items[0].value).toEqual({ mimeType: 'image/png', path: expect.stringMatching(/^\.tmp\/[0-9a-f]{32}\.png$/) });
	});

	it('sends nothing when an upload fails', async () => {
		const { client, sent } = scripted(['process'], 'fs_write');

		await expect(client.chat({ token: STAMPS.token, question: questionWithMedia() })).rejects.toBeInstanceOf(CommandException);
		expect(sent.some((request) => request.command === 'rrext_process' || request.command === 'rrext_submit')).toBe(false);
	});
});
