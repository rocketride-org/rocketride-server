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
 * `rocketride store type`, against a stubbed client: no server.
 *
 * In human mode (`--json` absent), `store type` must stream chunks through
 * `fsOpen` / `fsRead` / `fsClose` directly to stdout using an incremental
 * UTF-8 decoder rather than calling `fsReadString` (which buffers the entire
 * file in memory and crashes V8 above 0x1fffffe8 bytes).
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerStoreCommands } from '../src/cli/commands/store';
import type { RocketRideClient } from '../src/client/client';

let written: string[];
let logged: string[];
let errors: string[];
let origArgv: string[];

beforeEach(() => {
	written = [];
	logged = [];
	errors = [];
	origArgv = process.argv;
	// step: the forced exit of runCliCommand is a timer; fake it so it never ends the test process
	jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
	jest.spyOn(process.stdout, 'write').mockImplementation(((chunk: string | Uint8Array) => {
		written.push(typeof chunk === 'string' ? chunk : Buffer.from(chunk).toString('utf-8'));
		return true;
	}) as never);
	jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
		logged.push(args.map(String).join(' '));
	});
	jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
		errors.push(args.map(String).join(' '));
	});
});

afterEach(() => {
	process.argv = origArgv;
	jest.clearAllTimers();
	jest.useRealTimers();
	jest.restoreAllMocks();
	process.exitCode = 0;
});

interface StubOptions {
	chunks?: Uint8Array[];
	readError?: Error;
	readErrorAfter?: number;
	closeError?: Error;
}

function stubClient(opts: StubOptions = {}) {
	const chunks = opts.chunks ?? [];
	const calls: Array<[string, ...unknown[]]> = [];
	let readIndex = 0;
	const client = {
		fsOpen: jest.fn(async (p: string, mode: string) => {
			calls.push(['fsOpen', p, mode]);
			return { handle: 'h1' };
		}),
		fsRead: jest.fn(async (handle: string, offset: number) => {
			calls.push(['fsRead', handle, offset]);
			if (opts.readError && readIndex >= (opts.readErrorAfter ?? 0)) {
				throw opts.readError;
			}
			if (readIndex >= chunks.length) return new Uint8Array(0);
			return chunks[readIndex++];
		}),
		fsClose: jest.fn(async (handle: string, mode: string) => {
			calls.push(['fsClose', handle, mode]);
			if (opts.closeError) throw opts.closeError;
		}),
		fsReadString: jest.fn(async (p: string) => {
			calls.push(['fsReadString', p]);
			return Buffer.concat(chunks.map((c) => Buffer.from(c))).toString('utf-8');
		}),
	};
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as RocketRideClient);
	return { calls, client };
}

async function storeType(...args: string[]): Promise<void> {
	process.argv = [origArgv[0], 'rocketride', 'store', 'type', ...args];
	const program = new Command();
	registerStoreCommands(program);
	await program.parseAsync(['store', 'type', ...args], { from: 'user' });
}

describe('rocketride store type', () => {
	it('streams chunks and split multi-byte UTF-8 sequences without calling fsReadString', async () => {
		const raw = Buffer.from('hello café 🚀 world', 'utf-8');
		const split1 = raw.indexOf(0xc3) + 1; // middle of 2-byte 'é'
		const split2 = raw.indexOf(0xf0) + 2; // middle of 4-byte '🚀'
		const chunks = [raw.subarray(0, split1), raw.subarray(split1, split2), raw.subarray(split2)];
		const { calls } = stubClient({ chunks });

		await storeType('docs/big.txt');

		expect(process.exitCode).toBe(0);
		expect(written.join('')).toBe('hello café 🚀 world');
		expect(calls).toEqual([
			['fsOpen', 'docs/big.txt', 'r'],
			['fsRead', 'h1', 0],
			['fsRead', 'h1', chunks[0].length],
			['fsRead', 'h1', chunks[0].length + chunks[1].length],
			['fsRead', 'h1', raw.length],
			['fsClose', 'h1', 'r'],
		]);
	});

	it('streams an empty file and closes the handle', async () => {
		const { calls } = stubClient({ chunks: [] });

		await storeType('docs/empty.txt');

		expect(process.exitCode).toBe(0);
		expect(written).toEqual([]);
		expect(calls).toEqual([
			['fsOpen', 'docs/empty.txt', 'r'],
			['fsRead', 'h1', 0],
			['fsClose', 'h1', 'r'],
		]);
	});

	it('awaits stdout drain on backpressure before reading the next chunk', async () => {
		const events: string[] = [];
		const chunks = [Buffer.from('first-'), Buffer.from('second')];
		const { client } = stubClient({ chunks });
		client.fsRead.mockImplementation(async (_handle: string, offset: number) => {
			events.push(`read:${offset}`);
			if (offset === 0) return chunks[0];
			if (offset === chunks[0].length) return chunks[1];
			return new Uint8Array(0);
		});
		let writeCount = 0;
		jest.spyOn(process.stdout, 'write').mockImplementation(((chunk: string | Uint8Array) => {
			const s = typeof chunk === 'string' ? chunk : Buffer.from(chunk).toString('utf-8');
			events.push(`write:${s}`);
			written.push(s);
			writeCount++;
			if (writeCount === 1) {
				setImmediate(() => {
					events.push('drain');
					process.stdout.emit('drain');
				});
				return false;
			}
			return true;
		}) as never);

		await storeType('docs/slow.txt');

		expect(process.exitCode).toBe(0);
		expect(written.join('')).toBe('first-second');
		expect(events).toEqual(['read:0', 'write:first-', 'drain', 'read:6', 'write:second', 'read:12']);
	});

	it('closes the handle on read failure without masking the original error', async () => {
		const { calls } = stubClient({
			chunks: [Buffer.from('partial')],
			readError: new Error('stream read failed'),
			readErrorAfter: 1,
			closeError: new Error('close after drop'),
		});

		await storeType('docs/broken.txt');

		expect(process.exitCode).not.toBe(0);
		expect(written.join('')).toBe('partial');
		expect(errors.join('\n')).toContain('stream read failed');
		expect(calls).toContainEqual(['fsClose', 'h1', 'r']);
	});

	it('preserves --json output via fsReadString', async () => {
		const { calls } = stubClient({ chunks: [Buffer.from('hello '), Buffer.from('json')] });

		await storeType('docs/small.txt', '--json');

		expect(process.exitCode).toBe(0);
		expect(written).toEqual([]);
		expect(JSON.parse(logged.join('\n'))).toEqual({ path: 'docs/small.txt', content: 'hello json' });
		expect(calls).toEqual([['fsReadString', 'docs/small.txt']]);
	});
});
