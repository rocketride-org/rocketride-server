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
 * `rocketride init` writes each node's full definition into the workspace:
 * the list, then one node at a time. The client is a stand-in; the
 * downloads after the catalog fail on purpose (no server). The Python
 * suite pins the same (client-python/tests/test_cli_init_catalog.py).
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import { Command } from 'commander';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { registerAuthCommands } from '../src/cli/commands/auth';
import { connectClient } from '../src/cli/common';

jest.mock('../src/cli/common', () => ({
	...jest.requireActual<object>('../src/cli/common'),
	connectClient: jest.fn(),
}));

jest.mock('../../client-common/typescript/src/provision', () => ({
	...jest.requireActual<object>('../../client-common/typescript/src/provision'),
	fetchArtifact: jest.fn(async () => {
		throw new Error('no server in this test');
	}),
}));

/** Answers the list with digests and each node with its full definition. */
function fakeClient() {
	const calls = { list: [] as unknown[][], asked: [] as string[] };
	const client = {
		getServices: async (...args: unknown[]) => {
			calls.list.push(args);
			return { services: { ocr: { title: 'OCR', classType: ['filter'], lanes: {}, sha256: 'h-ocr' } }, icons: {}, version: 5 };
		},
		getService: async (name: string) => {
			calls.asked.push(name);
			return { title: 'OCR', properties: [{ name: 'language', path: 'language' }] };
		},
		disconnect: async () => {},
		isConnected: () => false,
	};
	return { client, calls };
}

describe('rocketride init and the workspace node catalog', () => {
	let ws: string;
	let cwd: string;

	beforeEach(() => {
		ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-init-catalog-'));
		cwd = process.cwd();
		process.chdir(ws);
		jest.spyOn(console, 'log').mockImplementation(() => {});
		jest.spyOn(console, 'error').mockImplementation(() => {});
		// runCliCommand arms a forced exit; it must never fire inside the test worker
		jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	});

	afterEach(() => {
		jest.clearAllTimers();
		jest.useRealTimers();
		jest.restoreAllMocks();
		process.chdir(cwd);
		fs.rmSync(ws, { recursive: true, force: true });
		process.exitCode = 0;
	});

	it('writes the full definition of each node from getService', async () => {
		const { client, calls } = fakeClient();
		jest.mocked(connectClient).mockResolvedValue(client as never);
		const program = new Command();
		registerAuthCommands(program);

		await program.parseAsync(['node', 'rocketride', 'init', '--uri', 'http://127.0.0.1:9', '--apikey', 'k', '--no-install']);

		const schema = JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'schema', 'ocr.json'), 'utf-8'));
		// The definition comes from getService, settings included; the list call takes no options
		expect(schema).toEqual({ title: 'OCR', properties: [{ name: 'language', path: 'language' }] });
		expect(calls.asked).toEqual(['ocr']);
		expect(calls.list).toEqual([[]]);
		const recordPath = path.join(ws, '.rocketride', 'services-sync.json');
		expect(fs.existsSync(recordPath)).toBe(true);
		expect(JSON.parse(fs.readFileSync(recordPath, 'utf-8'))).toEqual({ version: 5, nodes: { ocr: { sha256: 'h-ocr' } } });
	});
});
