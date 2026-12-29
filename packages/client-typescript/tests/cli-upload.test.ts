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
 * `rocketride upload`, against a stubbed client: no server.
 *
 * An argument that names no file is an error naming it, before anything is
 * sent. A folder argument leaves out hidden files and folders (names starting
 * with '.') and says on stderr how many it left out; a hidden file named on
 * the command line is uploaded. The Python twin is `test_upload_cli.py`.
 */

import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerTaskCommands } from '../src/cli/commands/tasks';
import type { RocketRideClient } from '../src/client/client';

let workDir: string;
let errors: string[];

beforeEach(() => {
	workDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'rr-upload-')));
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

/** Write `content` at `relative` under the work dir, making its folders. */
function write(relative: string, content = relative): string {
	const full = path.join(workDir, relative);
	fs.mkdirSync(path.dirname(full), { recursive: true });
	fs.writeFileSync(full, content);
	return full;
}

/** A client stub whose sendFiles answers every file complete; records the names sent. */
function stubClient() {
	const sent: string[] = [];
	const connect = jest.spyOn(common, 'connectClient').mockImplementation(async () => {
		return {
			sendFiles: jest.fn(async (files: Array<{ objinfo: { filepath: string; size: number } }>) => {
				sent.push(...files.map((file) => path.relative(workDir, file.objinfo.filepath)));
				return files.map((file) => ({ action: 'complete', filepath: file.objinfo.filepath, file_size: file.objinfo.size }));
			}),
			terminate: jest.fn(async () => undefined),
		} as unknown as RocketRideClient;
	});
	return { sent, connect };
}

/** Run `rocketride upload <args> --token t` through commander, as the CLI does. */
async function upload(...args: string[]): Promise<void> {
	const program = new Command();
	registerTaskCommands(program);
	await program.parseAsync(['upload', ...args, '--token', 'task-1'], { from: 'user' });
}

describe('rocketride upload: nothing dropped without a word', () => {
	it('refuses a named file that does not exist, naming it, before anything is sent', async () => {
		const present = write('a.txt');
		const { sent, connect } = stubClient();

		await upload(present, path.join(workDir, 'missing.txt'));

		expect(process.exitCode).not.toBe(0);
		expect(errors.join('\n')).toContain('missing.txt');
		expect(connect).not.toHaveBeenCalled();
		expect(sent).toEqual([]);
	});

	it('refuses a pattern nothing matches, naming it', async () => {
		const present = write('a.txt');
		const { sent } = stubClient();

		await upload(present, path.join(workDir, 'none-*.txt'));

		expect(process.exitCode).not.toBe(0);
		expect(errors.join('\n')).toContain('none-*.txt');
		expect(sent).toEqual([]);
	});

	it('says on stderr how many hidden files and folders a folder walk left out', async () => {
		write('visible.txt');
		write('.hidden');
		write(path.join('.git', 'config'));
		write(path.join('sub', 'x.txt'));
		write(path.join('sub', '.env'));
		const { sent } = stubClient();

		await upload(workDir);

		expect(process.exitCode).toBe(0);
		expect(sent.sort()).toEqual(['sub/x.txt'.split('/').join(path.sep), 'visible.txt']);
		expect(errors.join('\n')).toMatch(/\b3 hidden/);
	});

	it('leaves out and counts a folder it cannot read', async () => {
		write('visible.txt');
		write(path.join('lost+found', 'x.txt'));
		write(path.join('sub', 'y.txt'));
		const locked = path.join(workDir, 'lost+found');
		// The fs module itself: the namespace this file imports is a copy whose properties cannot be spied on
		const nodeFs: typeof fs = require('fs');
		const realReaddir = nodeFs.readdirSync;
		// The permission error a folder owned by another user raises, without depending on real permissions
		jest.spyOn(nodeFs, 'readdirSync').mockImplementation(((dir: fs.PathLike, options?: unknown) => {
			if (String(dir) === locked) {
				throw Object.assign(new Error(`EACCES: permission denied, scandir '${locked}'`), { code: 'EACCES' });
			}
			return realReaddir(dir, options as never);
		}) as typeof fs.readdirSync);
		const { sent } = stubClient();

		await upload(workDir);

		expect(process.exitCode).toBe(0);
		expect(sent.sort()).toEqual(['sub/y.txt'.split('/').join(path.sep), 'visible.txt']);
		expect(errors.join('\n')).toMatch(/\b1 folder\(s\) could not be read/);
	});

	it('uploads a hidden file named on the command line', async () => {
		const hidden = write('.hidden');
		const { sent } = stubClient();

		await upload(hidden);

		expect(process.exitCode).toBe(0);
		expect(sent).toEqual(['.hidden']);
		expect(errors.join('\n')).not.toMatch(/hidden/);
	});
});

describe('rocketride upload: --json=FILE never names a file the upload reads', () => {
	// Failed first: only the folder or the pattern was compared with the JSON file, so the upload
	// ran (`sent` held both files) and the result replaced data/a.txt.
	it.each([
		['a folder', 'data'],
		['a pattern', path.join('data', '*.txt')],
	])('refuses a JSON file that %s comes to, before anything is sent', async (_label, argument) => {
		const target = write(path.join('data', 'a.txt'), 'keep me');
		write(path.join('data', 'b.txt'));
		const { sent, connect } = stubClient();

		await upload(path.join(workDir, argument), `--json=${target}`);

		expect(process.exitCode).not.toBe(0);
		expect(connect).not.toHaveBeenCalled();
		expect(sent).toEqual([]);
		expect(fs.readFileSync(target, 'utf-8')).toBe('keep me');
		expect(errors.join('\n')).toContain('names a file this command reads');
	});

	it('takes the result in a file beside the folder, and sends the files found', async () => {
		write(path.join('data', 'a.txt'));
		write(path.join('data', 'b.txt'));
		const report = write('report.json', 'old report');
		const { sent } = stubClient();

		await upload(path.join(workDir, 'data'), `--json=${report}`);

		expect(process.exitCode).toBe(0);
		expect(sent.sort()).toEqual([path.join('data', 'a.txt'), path.join('data', 'b.txt')]);
		expect(JSON.parse(fs.readFileSync(report, 'utf-8')).uploaded).toBe(2);
	});
});

/** Whether this system lets the test make a symbolic link (Windows refuses without the privilege). */
const canLink = ((): boolean => {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-upload-link-'));
	try {
		fs.symlinkSync('loop', path.join(dir, 'loop'));
		return true;
	} catch {
		return false;
	} finally {
		fs.rmSync(dir, { recursive: true, force: true });
	}
})();

/** Make every stat of `target` fail as a link that leads back to itself does (ELOOP). */
function failStatOf(target: string): void {
	// The fs module itself: the namespace this file imports is a copy whose properties cannot be spied on
	const nodeFs: typeof fs = require('fs');
	const realStat = nodeFs.statSync;
	jest.spyOn(nodeFs, 'statSync').mockImplementation(((file: fs.PathLike, options?: unknown) => {
		if (String(file) === target) {
			throw Object.assign(new Error(`ELOOP: too many symbolic links encountered, stat '${target}'`), { code: 'ELOOP' });
		}
		return realStat(file, options as never);
	}) as typeof fs.statSync);
}

describe('rocketride upload: an entry the system cannot stat costs nothing else', () => {
	// Failed first: statSync threw ELOOP out of the folder walk (throwIfNoEntry covers only a
	// missing path), the command failed, and `sent` stayed empty.
	it('leaves out a link in a folder that cannot be followed and uploads the rest', async () => {
		write('good.txt');
		const loop = path.join(workDir, 'loop');
		const nodeFs: typeof fs = require('fs');
		const realReaddir = nodeFs.readdirSync;
		// The folder's listing plus a link entry, so no link privilege is needed
		jest.spyOn(nodeFs, 'readdirSync').mockImplementation(((dir: fs.PathLike, options?: unknown) => {
			const entries = realReaddir(dir, options as never) as unknown as fs.Dirent[];
			if (String(dir) !== workDir) return entries;
			const link = { name: 'loop', isDirectory: () => false, isFile: () => false, isSymbolicLink: () => true };
			return [link as unknown as fs.Dirent, ...entries];
		}) as unknown as typeof fs.readdirSync);
		failStatOf(loop);
		const { sent } = stubClient();

		await upload(workDir);

		expect(process.exitCode).toBe(0);
		expect(sent).toEqual(['good.txt']);
	});

	// Failed first: statSync threw out of findFiles, so the refusal was the raw ELOOP text and not
	// the "No files found matching" line of an argument that names no file.
	it('reports a named argument that cannot be followed as naming no file, before anything is sent', async () => {
		const good = write('good.txt');
		const loop = path.join(workDir, 'loop');
		failStatOf(loop);
		const { sent, connect } = stubClient();

		await upload(good, loop);

		expect(process.exitCode).not.toBe(0);
		expect(errors.join('\n')).toContain('No files found matching');
		expect(errors.join('\n')).toContain('loop');
		expect(connect).not.toHaveBeenCalled();
		expect(sent).toEqual([]);
	});

	// Skipped where the system refuses to make a symbolic link
	(canLink ? it : it.skip)('with real links: leaves out a link to itself and uploads a link to a file', async () => {
		const good = write('good.txt');
		fs.symlinkSync('loop', path.join(workDir, 'loop'));
		fs.symlinkSync(good, path.join(workDir, 'linked.txt'), 'file');
		const { sent } = stubClient();

		await upload(workDir);

		expect(process.exitCode).toBe(0);
		expect(sent.sort()).toEqual(['good.txt', 'linked.txt']);
	});
});

describe('rocketride upload: streams files lazily from disk (R15-C07-03-b1)', () => {
	it('does not call fs.readFileSync when fs.openAsBlob is available', async () => {
		const sample = write('sample.bin', 'hello streamed upload');
		const nodeFs: typeof fs = require('fs');
		const readFileSyncSpy = jest.spyOn(nodeFs, 'readFileSync');
		let receivedContent = '';
		jest.spyOn(common, 'connectClient').mockImplementation(async () => {
			return {
				sendFiles: jest.fn(async (files: Array<{ file: File; objinfo: { filepath: string; size: number } }>) => {
					receivedContent = await files[0].file.text();
					return files.map((file) => ({ action: 'complete', filepath: file.objinfo.filepath, file_size: file.objinfo.size }));
				}),
				terminate: jest.fn(async () => undefined),
			} as unknown as RocketRideClient;
		});

		await upload(sample);

		expect(process.exitCode).toBe(0);
		expect(receivedContent).toBe('hello streamed upload');
		expect(readFileSyncSpy).not.toHaveBeenCalledWith(sample);
	});
});

describe('rocketride upload: --pipeline cleanup on file preparation failure', () => {
	it('terminates a started pipeline when preparing upload files throws', async () => {
		const prevToken = process.env.ROCKETRIDE_TOKEN;
		delete process.env.ROCKETRIDE_TOKEN;
		try {
			const sample = write('sample.txt', 'hello');
			const pipe = write(
				'p.pipe',
				JSON.stringify({ components: [{ id: 'in', provider: 'webhook', config: {} }], source: 'in', schema: 2, project_id: 'p1' })
			);
			const terminate = jest.fn(async (_token: string) => undefined);
			const sendFiles = jest.fn();
			const use = jest.fn(async () => {
				fs.unlinkSync(sample);
				return { token: 'started-tok-123' };
			});
			jest.spyOn(common, 'connectClient').mockResolvedValue({
				use,
				sendFiles,
				terminate,
			} as unknown as RocketRideClient);

			const program = new Command();
			registerTaskCommands(program);
			await program.parseAsync(['upload', sample, '--pipeline', pipe], { from: 'user' });

			expect(process.exitCode).not.toBe(0);
			expect(use).toHaveBeenCalledTimes(1);
			expect(sendFiles).not.toHaveBeenCalled();
			expect(terminate).toHaveBeenCalledWith('started-tok-123');
		} finally {
			if (prevToken === undefined) delete process.env.ROCKETRIDE_TOKEN;
			else process.env.ROCKETRIDE_TOKEN = prevToken;
		}
	});
});
