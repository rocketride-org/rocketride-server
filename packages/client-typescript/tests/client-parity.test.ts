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
 * The TypeScript client behaves as the Python client and the server do, on the wire (no server):
 *
 * - a refused `terminate` or `getTaskStatus` throws the CommandException Python raises, `code` kept;
 * - a store path with a leading slash is sent wherever Python and the server take one, and still
 *   refused by the verbs Python refuses it for;
 * - `fsWriteString` sends a long text in writes of at most `STREAM_CHUNK` bytes, as Python's
 *   `fs_write_string` does, so no write is one the transport refuses for its size;
 * - a pipeline holding NaN or Infinity is refused before anything is sent, naming where the number
 *   is, instead of reaching the server as `null`;
 * - a caller's async callback (an analytics sink, `onTrace`, the debug hooks, `onStatus`) that
 *   rejects never becomes an unhandled rejection.
 */

import { RocketRideClient } from '../src/client/client';
import { CommandException } from '../src/client/exceptions';
import { createReporter } from '../src/client/analytics';
import { STREAM_CHUNK } from '../src/client/constants';

/** A client whose requests are recorded and answered in turn, with no transport. */
function client(answers: Record<string, unknown>[], config: Record<string, unknown> = {}): { client: RocketRideClient; sent: Record<string, unknown>[] } {
	const c = new RocketRideClient({ env: {}, persist: false, ...config });
	const sent: Record<string, unknown>[] = [];
	(c as unknown as Record<string, unknown>).request = async (message: Record<string, unknown>) => {
		sent.push(message);
		return answers.shift() ?? { success: true, body: {} };
	};
	return { client: c, sent };
}

/** The server's refusal of a task verb, with the code the caller classifies on. */
const refused = { success: false, message: 'Your pipeline is not running', code: 'TASK_NOT_REGISTERED' };

/**
 * Run some work and collect every rejection nobody handled while it ran.
 *
 * @param work - The work; what it starts may settle after it returns.
 * @returns The reasons of the rejections that went unhandled.
 */
async function unhandledDuring(work: () => unknown): Promise<unknown[]> {
	const seen: unknown[] = [];
	const listener = (reason: unknown): void => {
		seen.push(reason);
	};
	process.on('unhandledRejection', listener);
	try {
		await work();
		// Long enough for a rejected promise nobody observes to be reported
		await new Promise((resolve) => setTimeout(resolve, 50));
	} finally {
		process.off('unhandledRejection', listener);
	}
	return seen;
}

describe('a refused task verb throws the exception Python raises', () => {
	it('terminate throws CommandException with the server code', async () => {
		const { client: c } = client([refused]);

		const error = await c.terminate('ctl_1').then(
			() => undefined,
			(e: unknown) => e
		);

		expect(error).toBeInstanceOf(CommandException);
		expect(error).toBeInstanceOf(Error);
		expect((error as CommandException).code).toBe('TASK_NOT_REGISTERED');
		expect((error as Error).message).toBe('Your pipeline is not running');
	});

	it('getTaskStatus throws CommandException with the server code', async () => {
		const { client: c } = client([refused]);

		const error = await c.getTaskStatus('ctl_1').then(
			() => undefined,
			(e: unknown) => e
		);

		expect(error).toBeInstanceOf(CommandException);
		expect((error as CommandException).code).toBe('TASK_NOT_REGISTERED');
		expect((error as Error).message).toBe('Your pipeline is not running');
	});
});

describe('store paths follow the server rule', () => {
	it.each([
		['fsOpen', (c: RocketRideClient) => c.fsOpen('/docs/a.txt', 'r')],
		['fsStat', (c: RocketRideClient) => c.fsStat('/docs/a.txt')],
		['fsDelete', (c: RocketRideClient) => c.fsDelete('\\docs\\a.txt')],
		['fsListDir', (c: RocketRideClient) => c.fsListDir('/docs')],
		['fsMkdir', (c: RocketRideClient) => c.fsMkdir('/docs')],
	])('%s sends a path with a leading slash, which the server reads from the store root', async (_name, run) => {
		const { client: c, sent } = client([{ success: true, body: { handle: 'h', exists: false, entries: [], count: 0 } }]);

		await run(c);

		expect(sent).toHaveLength(1);
	});

	it.each([
		['fsRmdir', (c: RocketRideClient) => c.fsRmdir('/docs')],
		['fsRename', (c: RocketRideClient) => c.fsRename('/a.txt', 'b.txt')],
		['fsGetUrl', (c: RocketRideClient) => c.fsGetUrl('/a.txt')],
		['fsReadMany', (c: RocketRideClient) => c.fsReadMany(['/a.txt'])],
	])('%s still refuses a leading slash, as the Python client does, before anything is sent', async (_name, run) => {
		const { client: c, sent } = client([]);

		await expect(run(c)).rejects.toThrow(/relative/);
		expect(sent).toHaveLength(0);
	});

	it('still refuses traversal wherever a leading slash is taken', async () => {
		const { client: c, sent } = client([]);

		await expect(c.fsOpen('/docs/../../x', 'r')).rejects.toThrow('Path traversal not allowed');
		expect(sent).toHaveLength(0);
	});
});

describe('fsWriteString sends its text in bounded writes', () => {
	/**
	 * The store requests one `fsWriteString` call sent.
	 *
	 * @param text - The text to write.
	 * @returns Each request's arguments, in the order sent.
	 */
	async function written(text: string): Promise<Record<string, unknown>[]> {
		const { client: c, sent } = client([{ success: true, body: { handle: 'h1' } }]);
		await c.fsWriteString('docs/keep.txt', text);
		return sent.map((message) => message.arguments as Record<string, unknown>);
	}

	// Failed first: the whole text went out as one write. One over the transport's message limit is
	// refused before it is sent, and the close that followed committed an empty file over the existing one
	it('a text over one chunk goes out in several writes on the one handle, then one close', async () => {
		// Two whole chunks and a part, with a two-byte character across the first boundary
		const text = 'a'.repeat(STREAM_CHUNK - 1) + 'é' + 'b'.repeat(STREAM_CHUNK + 5);

		const sent = await written(text);

		expect(sent.map((args) => args.subcommand)).toEqual(['fs_open', 'fs_write', 'fs_write', 'fs_write', 'fs_close']);
		const writes = sent.filter((args) => args.subcommand === 'fs_write');
		expect(writes.map((args) => args.handle)).toEqual(['h1', 'h1', 'h1']);
		expect(writes.map((args) => (args.data as Uint8Array).length)).toEqual([STREAM_CHUNK, STREAM_CHUNK, 6]);
		const whole = Buffer.concat(writes.map((args) => args.data as Uint8Array));
		expect(whole.toString('utf8') === text).toBe(true);
	});

	it('an empty text is still one empty write', async () => {
		const sent = await written('');

		expect(sent.map((args) => args.subcommand)).toEqual(['fs_open', 'fs_write', 'fs_close']);
		expect((sent[1].data as Uint8Array).length).toBe(0);
	});
});

describe('a pipeline holding a non-finite number is refused before it is sent', () => {
	/** A pipeline whose one node setting is `value`. */
	const pipeline = (value: number) => ({
		project_id: 'p1',
		source: 'webhook_1',
		components: [{ id: 'webhook_1', provider: 'rocketride.webhook', config: { threshold: value } }],
	});

	it.each([
		['use', (c: RocketRideClient, value: number) => c.use({ pipeline: pipeline(value) as never })],
		['validate', (c: RocketRideClient, value: number) => c.validate({ pipeline: pipeline(value) })],
		['submit', (c: RocketRideClient, value: number) => c.submit({ pipeline: pipeline(value) as never })],
		['restart', (c: RocketRideClient, value: number) => c.restart({ token: 'ctl_1', projectId: 'p1', source: 'webhook_1', pipeline: pipeline(value) })],
		['deploy.add', (c: RocketRideClient, value: number) => c.deploy.add({ pipeline: { ...pipeline(value), name: 'p' } as never })],
	])('%s refuses NaN and Infinity, naming the path', async (_name, run) => {
		for (const value of [NaN, Infinity, -Infinity]) {
			const { client: c, sent } = client([{ success: true, body: { token: 'ctl_1', errors: [], warnings: [] } }]);

			await expect(run(c, value)).rejects.toThrow('components[0].config.threshold');
			expect(sent).toHaveLength(0);
		}
	});

	it('sends a finite pipeline unchanged', async () => {
		const { client: c, sent } = client([{ success: true, body: { token: 'ctl_1' } }]);

		await c.use({ pipeline: pipeline(0.5) as never });

		expect(((sent[0].arguments as Record<string, unknown>).pipeline as ReturnType<typeof pipeline>).components[0].config.threshold).toBe(0.5);
	});
});

describe('a caller callback that rejects never becomes an unhandled rejection', () => {
	it('an async analytics sink', async () => {
		const sink = async (): Promise<void> => {
			throw new Error('sink exploded');
		};
		const report = createReporter('home-ui', sink);

		expect(await unhandledDuring(() => report('page_view'))).toEqual([]);
	});

	it('an async onTrace, which the debug channel reports', async () => {
		const debug: string[] = [];
		const onTrace = async (): Promise<void> => {
			throw new Error('trace exploded');
		};
		const { client: c } = client([], { onTrace, onDebugMessage: (m: string) => debug.push(m) });

		expect(await unhandledDuring(() => c.call('rrext_ping'))).toEqual([]);
		expect(debug.some((m) => m.includes('trace exploded'))).toBe(true);
	});

	it('an async onDebugMessage', async () => {
		const onDebugMessage = async (): Promise<void> => {
			throw new Error('debug exploded');
		};
		const { client: c } = client([], { onDebugMessage });

		expect(await unhandledDuring(() => c.debugMessage('hello'))).toEqual([]);
	});

	it('an async onProtocolMessage', async () => {
		const onProtocolMessage = async (): Promise<void> => {
			throw new Error('protocol exploded');
		};
		const { client: c } = client([], { onProtocolMessage });

		expect(await unhandledDuring(() => c.debugProtocol('hello'))).toEqual([]);
	});

	it('an async waitForAppBuild onStatus, which the debug channel reports', async () => {
		const debug: string[] = [];
		const { client: c } = client([], { onDebugMessage: (m: string) => debug.push(m) });
		(c as unknown as Record<string, unknown>).listDeployments = async () => [{ registryVersion: 1, buildStatus: 'ok', state: 'private' }];
		const onStatus = async (): Promise<void> => {
			throw new Error('status exploded');
		};

		expect(await unhandledDuring(() => c.waitForAppBuild('dev.app', 1, { onStatus }))).toEqual([]);
		expect(debug.some((m) => m.includes('status exploded'))).toBe(true);
	});
});
