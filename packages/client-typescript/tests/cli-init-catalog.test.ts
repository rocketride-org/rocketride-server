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
 * `rocketride init` and the workspace node catalog: the list, then each
 * node's full definition from `getService`, one node per request; an
 * incomplete, refused or locked-out catalog is a degraded step. The client
 * is a stand-in and the downloads after the catalog succeed with
 * placeholder bytes, so only the catalog decides the outcome. The Python
 * twin (`packages/client-python/tests/test_cli_init_catalog.py`) holds the
 * same cases.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import { Command } from 'commander';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { registerAuthCommands } from '../src/cli/commands/auth';
import { connectClient } from '../src/cli/common';
import { fetchArtifact, installDocsBundle } from '../../client-common/typescript/src/provision';

jest.mock('../src/cli/common', () => ({
	...jest.requireActual<object>('../src/cli/common'),
	connectClient: jest.fn(),
}));

jest.mock('../../client-common/typescript/src/provision', () => ({
	...jest.requireActual<object>('../../client-common/typescript/src/provision'),
	fetchArtifact: jest.fn(async () => Buffer.from('placeholder')),
	installDocsBundle: jest.fn(async () => false),
}));

/** Answers the list with digests and each node with its full definition (or an error). */
function fakeClient(failing: string[] = []) {
	const calls = { list: [] as unknown[][], asked: [] as string[] };
	const client = {
		getServices: async (...args: unknown[]) => {
			calls.list.push(args);
			return {
				services: {
					'rocketride.ocr': { title: 'OCR', classType: ['filter'], lanes: {}, sha256: 'h-ocr' },
					'rocketride.chat': { title: 'Chat', classType: ['llm'], lanes: {}, sha256: 'h-chat' },
				},
				icons: {},
				version: 5,
			};
		},
		getService: async (name: string) => {
			calls.asked.push(name);
			if (failing.includes(name)) throw new Error('connection lost');
			return { title: name, properties: [{ name: 'language', path: 'language' }] };
		},
		disconnect: async () => {},
		isConnected: () => false,
	};
	return { client, calls };
}

describe('rocketride init and the workspace node catalog', () => {
	let tmp: string;
	let ws: string;
	let cwd: string;
	let lines: string[];

	beforeEach(() => {
		// Resolved: where the temporary folder is itself a link (macOS), init names the folder by its real path
		tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'rr-init-catalog-')));
		ws = path.join(tmp, 'ws');
		fs.mkdirSync(ws);
		cwd = process.cwd();
		process.chdir(ws);
		lines = [];
		jest.spyOn(console, 'log').mockImplementation((text: unknown) => {
			lines.push(String(text));
		});
		jest.spyOn(console, 'error').mockImplementation(() => {});
		// runCliCommand arms a forced exit; it must never fire inside the test worker
		jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
		jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	});

	afterEach(() => {
		jest.clearAllTimers();
		jest.useRealTimers();
		jest.restoreAllMocks();
		process.chdir(cwd);
		fs.rmSync(tmp, { recursive: true, force: true });
		process.exitCode = 0;
	});

	/** Run `rocketride init` against the stand-in: its exit code and its JSON result. */
	async function init(client: unknown, uri = 'http://127.0.0.1:9'): Promise<{ code: number; result: Record<string, unknown> }> {
		jest.mocked(connectClient).mockResolvedValue(client as never);
		const program = new Command();
		registerAuthCommands(program);
		const resultPath = path.join(tmp, 'result.json');
		process.exitCode = 0;
		let settled = false;
		const run = program.parseAsync(['node', 'rocketride', 'init', '--uri', uri, '--apikey', 'k', '--no-install', `--json=${resultPath}`]).finally(() => {
			settled = true;
		});
		// The clock is the test's: a sync that waits for another one's lock waits on it
		while (!settled) await jest.advanceTimersByTimeAsync(250);
		await run;
		return { code: Number(process.exitCode ?? 0), result: JSON.parse(fs.readFileSync(resultPath, 'utf-8')) };
	}

	it('writes the full definition of each node from getService and reports the catalog', async () => {
		const { client, calls } = fakeClient();

		const { code, result } = await init(client);

		// The definition comes from getService, settings included
		expect(JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'schema', 'rocketride.ocr.json'), 'utf-8'))).toEqual({ title: 'rocketride.ocr', properties: [{ name: 'language', path: 'language' }] });
		expect([...calls.asked].sort()).toEqual(['rocketride.chat', 'rocketride.ocr']);
		// The list is asked for as is: no form that returns every definition at once
		expect(calls.list).toEqual([[]]);
		const nodes = JSON.parse(fs.readFileSync(path.join(ws, '.rocketride', 'services-sync.json'), 'utf-8')).nodes as Record<string, { sha256: string; version: number }>;
		expect(Object.fromEntries(Object.entries(nodes).map(([name, record]) => [name, [record.sha256, record.version]]))).toEqual({
			'rocketride.chat': ['h-chat', 5],
			'rocketride.ocr': ['h-ocr', 5],
		});
		expect(code).toBe(0);
		expect(result.initialized).toBe(true);
		expect(result.catalog).toEqual({ fetched: 2, kept: 0, removed: 0, failed: [], skipped: [], notRemoved: [] });
	});

	it('a node that cannot be fetched makes init degraded and is named', async () => {
		const { client } = fakeClient(['rocketride.chat']);

		const { code, result } = await init(client);

		expect(code).toBe(1);
		expect(result.initialized).toBe(false);
		expect(result.catalog).toEqual({ fetched: 1, kept: 0, removed: 0, failed: ['rocketride.chat'], skipped: [], notRemoved: [] });
		expect(lines).toContain('warning: the service catalog is incomplete: 1 node(s) could not be fetched (rocketride.chat); run `rocketride init` again to retry them.');
		expect(lines).toContain('Workspace set up against http://127.0.0.1:9, but its service catalog is not complete.');
	});

	it('a linked .rocketride stops init before anything is written', async () => {
		const outside = path.join(tmp, 'outside');
		fs.mkdirSync(outside);
		fs.writeFileSync(path.join(outside, 'sentinel.txt'), 'S');
		const link = path.join(ws, '.rocketride');
		try {
			fs.symlinkSync(outside, link, 'junction');
		} catch {
			// A platform that refuses a junction and a directory symlink has nothing to test here
			return;
		}
		const { client, calls } = fakeClient();

		const { code, result } = await init(client);

		const message = `${link} is a link; the service catalog is not synced through a link.`;
		// Nothing appears in or changes under the folder the link points at: no download, no docs, no catalog
		expect(fs.readdirSync(outside)).toEqual(['sentinel.txt']);
		expect(fs.readFileSync(path.join(outside, 'sentinel.txt'), 'utf-8')).toBe('S');
		// Nor anywhere in the workspace
		expect(fs.readdirSync(ws)).toEqual(['.rocketride']);
		expect(calls.list).toEqual([]);
		expect(calls.asked).toEqual([]);
		expect(code).toBe(1);
		expect(result.initialized).toBe(false);
		expect(result.catalog).toEqual({ refused: message });
		expect(lines).toContain(message);
	});

	it('a .rocketride turned into a link while init runs stops it before any write', async () => {
		const outside = path.join(tmp, 'outside');
		fs.mkdirSync(outside);
		fs.writeFileSync(path.join(outside, 'sentinel.txt'), 'S');
		const link = path.join(ws, '.rocketride');
		const { client, calls } = fakeClient();
		let swapped = false;
		const listServices = client.getServices;
		// While init waits for the list, another local process turns .rocketride into a link to a folder outside
		client.getServices = async (...args: unknown[]) => {
			try {
				fs.symlinkSync(outside, link, 'junction');
				swapped = true;
			} catch {
				// A platform that refuses a junction and a directory symlink has nothing to test here
			}
			return listServices(...args);
		};

		const { code, result } = await init(client);

		if (!swapped) return;
		const message = `${link} is a link; the service catalog is not synced through a link.`;
		// The sync refused the link, and init wrote nothing after it: no download, no docs, no catalog
		expect(fs.readdirSync(outside)).toEqual(['sentinel.txt']);
		expect(fs.readFileSync(path.join(outside, 'sentinel.txt'), 'utf-8')).toBe('S');
		expect(calls.asked).toEqual([]);
		expect(code).toBe(1);
		expect(result.initialized).toBe(false);
		expect(result.catalog).toEqual({ refused: message });
		expect(lines).toContain(message);
	});

	it('an older entry that cannot be removed makes init degraded and is named', async () => {
		fs.mkdirSync(path.join(ws, '.rocketride', 'schema'), { recursive: true });
		fs.writeFileSync(path.join(ws, '.rocketride', 'schema', 'stale.json'), '{}');
		const nodeFs = jest.requireActual<typeof fs>('fs');
		const realUnlink = nodeFs.unlinkSync;
		// The platform will not let go of it (a locked file, a permission)
		jest.spyOn(nodeFs, 'unlinkSync').mockImplementation(((target: fs.PathLike) => {
			if (String(target).endsWith('stale.json')) throw Object.assign(new Error('EPERM: operation not permitted'), { code: 'EPERM' });
			realUnlink(target);
		}) as never);
		const { client } = fakeClient();

		const { code, result } = await init(client);

		expect(code).toBe(1);
		expect(result.initialized).toBe(false);
		expect(result.catalog).toEqual({ fetched: 2, kept: 0, removed: 0, failed: [], skipped: [], notRemoved: ['stale.json'] });
		expect(lines).toContain('warning: the service catalog is incomplete: 1 older entr(ies) could not be removed from .rocketride/schema (stale.json); run `rocketride init` again once nothing holds them.');
	});

	it('the downloads leave out the user and password in the address', async () => {
		jest.mocked(fetchArtifact).mockClear();
		jest.mocked(installDocsBundle).mockClear();

		// fetch refuses a URL with a user:password@, quoting it (percent-encoded) in its error
		await init(fakeClient().client, 'ws://ci:pa=ss@127.0.0.1:9/task/service');

		const bases = [...jest.mocked(fetchArtifact).mock.calls.map((call) => call[0]), ...jest.mocked(installDocsBundle).mock.calls.map((call) => call[1])];
		expect(bases).toEqual(['http://127.0.0.1:9', 'http://127.0.0.1:9', 'http://127.0.0.1:9']);
	});
});
