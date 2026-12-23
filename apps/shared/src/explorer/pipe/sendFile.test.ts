// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** A file sent over a pipe that writes down what is asked of it, and several with a limit. */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { ExplorerClient } from '../types';
import { runLimited, sendFile } from './sendFile';

/** A client whose one pipe keeps a log; `on` answers a step of it, or fails it. */
function clientOf(on: Partial<Record<'open' | 'write' | 'cancel' | 'close', () => unknown>> = {}) {
	const log: string[] = [];
	const opened: unknown[][] = [];
	const step = async (name: 'open' | 'write' | 'cancel' | 'close', said: string = name): Promise<unknown> => {
		log.push(said);
		return on[name]?.();
	};
	const pipe = {
		isOpened: false,
		open: async () => { await step('open'); pipe.isOpened = true; },
		write: async (bytes: Uint8Array) => { await step('write', `write ${bytes.length}`); },
		cancel: async () => { await step('cancel'); },
		close: async () => {
			try {
				return await step('close');
			} finally {
				pipe.isOpened = false;
			}
		},
	};
	const client = { pipe: async (...args: unknown[]) => { opened.push(args); return pipe; } } as unknown as Pick<ExplorerClient, 'pipe'>;
	return { client, log, opened, pipe };
}

/** A file of these chunks. */
function fileOf(chunks: number[], type = ''): File {
	const size = chunks.reduce((sum, n) => sum + n, 0);
	const stream = (): ReadableStream<Uint8Array> => new ReadableStream({
		start(controller) {
			for (const n of chunks) controller.enqueue(new Uint8Array(n));
			controller.close();
		},
	});
	return { name: 'a b.pdf', size, type, stream } as unknown as File;
}

test('a file goes out chunk by chunk under its own name, and its close answers', async () => {
	const { client, log, opened } = clientOf({ close: () => ({ objectId: 'o1' }) });
	const progress: number[] = [];
	const result = await sendFile(client, 'acme.kb.drop', fileOf([3, 2], 'application/pdf'), { lang: 'en' }, { onOpened: () => log.push('told'), onProgress: (sent) => progress.push(sent) });

	assert.deepEqual(result, { objectId: 'o1' });
	assert.deepEqual(log, ['open', 'told', 'write 3', 'write 2', 'close']);
	assert.deepEqual(progress, [3, 5]);
	const [address, info, mime, , , team, params] = opened[0]!;
	assert.deepEqual([address, info, mime, team, params], ['acme.kb.drop', { name: 'a b.pdf', size: 5 }, 'application/pdf', undefined, { lang: 'en' }]);
});

test('an empty file of no known type is sent as bytes with a size the server takes', async () => {
	const { client, log, opened } = clientOf();
	assert.deepEqual(await sendFile(client, 'a.b.c', fileOf([]), undefined, {}), {});
	assert.deepEqual(opened[0]!.slice(1, 3), [{ name: 'a b.pdf', size: 1 }, 'application/octet-stream']);
	assert.deepEqual(log, ['open', 'close']);
});

test('a file that does not go through whole is cancelled before its pipe is released, and its own error is thrown', async () => {
	const { client, log } = clientOf({ write: () => { throw new Error('refused'); }, cancel: () => { throw new Error('no'); }, close: () => { throw new Error('cancelled'); } });
	await assert.rejects(sendFile(client, 'a.b.c', fileOf([3, 2]), undefined, {}), /refused/);
	assert.deepEqual(log, ['open', 'write 3', 'cancel', 'close']);
});

test('a pipe that does not open sends nothing', async () => {
	const { client, log } = clientOf({ open: () => { throw new Error('no such source'); } });
	await assert.rejects(sendFile(client, 'a.b.c', fileOf([3]), undefined, {}), /no such source/);
	assert.deepEqual(log, ['open']);
});

test('a stopped file is cancelled where it is, and nothing more of it is sent', async () => {
	const { client, log } = clientOf({ close: () => { throw new Error('the request was cancelled'); } });
	const stop = new AbortController();
	await assert.rejects(sendFile(client, 'a.b.c', fileOf([3, 2]), undefined, { onProgress: () => stop.abort() }, stop.signal));
	assert.deepEqual([log.filter((s) => s.startsWith('write')), log.includes('cancel'), log.at(-1)], [['write 3'], true, 'close']);
});

test('a file that is stopped before it starts opens no pipe', async () => {
	const { client, opened } = clientOf();
	const stop = new AbortController();
	stop.abort();
	await assert.rejects(sendFile(client, 'a.b.c', fileOf([3]), undefined, {}, stop.signal), /Cancelled/);
	assert.equal(opened.length, 0);
});

test('a file is stopped while the server works on it, or its result stands when that is too late', async () => {
	for (const late of [false, true]) {
		const stop = new AbortController();
		const { client, log } = clientOf({
			cancel: () => { if (late) throw new Error('too late'); },
			close: () => {
				stop.abort();
				if (!late) throw new Error('the request was cancelled');
				return { objectId: 'o1' };
			},
		});
		// The pipe is open until the close has answered, as the real one is.
		const sent = sendFile(client, 'a.b.c', fileOf([3]), undefined, {}, stop.signal);
		if (late) assert.deepEqual(await sent, { objectId: 'o1' });
		else await assert.rejects(sent, /cancelled/);
		assert.deepEqual(log, ['open', 'write 3', 'close', 'cancel']);
		// What is stopped once it is over is not cancelled again.
		stop.signal.dispatchEvent(new Event('abort'));
		assert.equal(log.length, 4);
	}
});

test('no more than the limit run at once, in order, and one that fails stops no other', async () => {
	const started: number[] = [];
	let running = 0;
	let most = 0;
	await runLimited([10, 20, 30, 40, 50], 2, async (item, index) => {
		started.push(index);
		most = Math.max(most, ++running);
		await new Promise((resolve) => setImmediate(resolve));
		running--;
		if (item === 20) throw new Error('one');
	});
	assert.deepEqual(started, [0, 1, 2, 3, 4]);
	assert.equal(most, 2);
});
