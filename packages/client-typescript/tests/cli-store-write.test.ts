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
 * `rocketride store write --file`, against a stubbed client: no server.
 *
 * A store write handle is committed by `fsClose(handle, 'w')`, and a commit
 * replaces the store file with whatever the handle received. A local file
 * that cannot be read must fail before any handle exists, and the CLI sends
 * no commit of its own for a write that fails partway: a write that is not
 * closed is not saved, because the server discards a write handle still open
 * when the connection ends, so the store file keeps its previous content.
 */

import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerStoreCommands } from '../src/cli/commands/store';
import type { RocketRideClient } from '../src/client/client';

let workDir: string;
let errors: string[];

beforeEach(() => {
	workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-store-write-'));
	errors = [];
	// step: the forced exit of runCliCommand is a timer; fake it so it never ends the test process
	jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
	jest.spyOn(console, 'log').mockImplementation(() => {});
	jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
		errors.push(args.map(String).join(' '));
	});
});

afterEach(() => {
	jest.clearAllTimers();
	jest.useRealTimers();
	jest.restoreAllMocks();
	process.exitCode = 0;
	fs.rmSync(workDir, { recursive: true, force: true });
});

/** A client stub recording every handle call; `writeError` fails every fsWrite. */
function stubClient(writeError?: Error) {
	const calls: Array<[string, ...unknown[]]> = [];
	let written = Buffer.alloc(0);
	const client = {
		fsOpen: jest.fn(async (p: string, mode: string) => {
			calls.push(['fsOpen', p, mode]);
			return { handle: 'h1' };
		}),
		fsWrite: jest.fn(async (handle: string, data: Uint8Array) => {
			calls.push(['fsWrite', handle, data.length]);
			if (writeError) throw writeError;
			written = Buffer.concat([written, Buffer.from(data)]);
			return data.length;
		}),
		fsClose: jest.fn(async (handle: string, mode: string) => {
			calls.push(['fsClose', handle, mode]);
		}),
	};
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as RocketRideClient);
	return { calls, written: () => written };
}

/** The write-mode closes: each one commits the handle. */
const commits = (calls: Array<[string, ...unknown[]]>) => calls.filter((call) => call[0] === 'fsClose' && call[2] === 'w');

/** Run `rocketride store write <args>` through commander, as the CLI does. */
async function storeWrite(...args: string[]): Promise<void> {
	const program = new Command();
	registerStoreCommands(program);
	await program.parseAsync(['store', 'write', ...args], { from: 'user' });
}

describe('rocketride store write --file', () => {
	it('opens no store handle when the local file is missing', async () => {
		const { calls } = stubClient();

		await storeWrite('docs/keep.txt', '--file', path.join(workDir, 'missing.bin'));

		expect(process.exitCode).not.toBe(0);
		expect(calls.filter((call) => call[0] === 'fsOpen')).toEqual([]);
		expect(commits(calls)).toEqual([]);
		expect(errors.join('\n')).toContain('missing.bin');
	});

	it('opens no store handle when the local file is a folder', async () => {
		const { calls } = stubClient();

		await storeWrite('docs/keep.txt', '--file', workDir);

		expect(process.exitCode).not.toBe(0);
		expect(calls.filter((call) => call[0] === 'fsOpen')).toEqual([]);
		expect(commits(calls)).toEqual([]);
	});

	it('sends no commit of its own for a write that fails partway', async () => {
		// No fsClose(handle, 'w') is sent, so nothing is saved: the server discards the open handle when the connection ends
		const local = path.join(workDir, 'local.bin');
		fs.writeFileSync(local, 'new content');
		const { calls } = stubClient(new Error('connection closed'));

		await storeWrite('docs/keep.txt', '--file', local);

		expect(process.exitCode).not.toBe(0);
		expect(calls[0]).toEqual(['fsOpen', 'docs/keep.txt', 'w']);
		expect(commits(calls)).toEqual([]);
	});

	it('uploads a readable file whole and commits it once', async () => {
		const local = path.join(workDir, 'local.bin');
		const content = Buffer.alloc(200_000, 7);
		fs.writeFileSync(local, content);
		const { calls, written } = stubClient();

		await storeWrite('docs/keep.txt', '--file', local);

		expect(process.exitCode).toBe(0);
		expect(written().equals(content)).toBe(true);
		expect(commits(calls)).toEqual([['fsClose', 'h1', 'w']]);
	});

	it('writes an empty store file from an empty local file', async () => {
		const local = path.join(workDir, 'empty.bin');
		fs.writeFileSync(local, '');
		const { calls, written } = stubClient();

		await storeWrite('docs/keep.txt', '--file', local);

		expect(process.exitCode).toBe(0);
		expect(written().length).toBe(0);
		expect(commits(calls)).toEqual([['fsClose', 'h1', 'w']]);
	});
});
