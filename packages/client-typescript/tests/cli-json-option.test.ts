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
 * The shared `--json` option of the TypeScript CLI.
 *
 * A bare `--json` asks for the result on stdout and never takes the next
 * argument as its file: only `--json=FILE` names a file. The JSON result is
 * never written over a file the command line names as an input. Commands run
 * through commander with a stubbed client; no server.
 */

import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import { packPipe } from '../src/app-pack/pipe-bundle';
import * as common from '../src/cli/common';
import { addConnectionOptions } from '../src/cli/common';
import { registerDeployCommands } from '../src/cli/commands/deploy';
import { registerStoreCommands } from '../src/cli/commands/store';
import { registerValidateCommands } from '../src/cli/commands/validate';
import type { RocketRideClient } from '../src/client/client';

const PIPELINE = { schema: 2, project_id: 'test-project', components: [{ id: 'webhook_1', provider: 'rocketride.webhook', config: {} }], source: 'webhook_1' };

let workDir: string;
let logs: string[];
let errors: string[];
const argv = process.argv;

beforeEach(() => {
	workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-json-option-'));
	logs = [];
	errors = [];
	// step: the forced exit of runCliCommand is a timer; fake it so it never ends the test process
	jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
	jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
		logs.push(args.map(String).join(' '));
	});
	jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
		errors.push(args.map(String).join(' '));
	});
});

afterEach(() => {
	jest.clearAllTimers();
	jest.useRealTimers();
	jest.restoreAllMocks();
	process.exitCode = 0;
	process.argv = argv;
	fs.rmSync(workDir, { recursive: true, force: true });
});

/** Parse `args` on a command carrying the connection options; returns its operands and options. */
async function parseOn(build: (cmd: Command) => Command, args: string[]): Promise<{ operands: string[]; options: Record<string, unknown> }> {
	let seen = { operands: [] as string[], options: {} as Record<string, unknown> };
	const cmd = build(new Command('probe'));
	cmd.action((...actionArgs: unknown[]) => {
		const command = actionArgs[actionArgs.length - 1] as Command;
		seen = { operands: command.args, options: command.opts() };
	});
	addConnectionOptions(cmd);
	await cmd.parseAsync(args, { from: 'user' });
	return seen;
}

/** Write one valid .pipe file per name; returns their paths. */
function pipeFiles(...names: string[]): string[] {
	return names.map((name) => {
		const file = path.join(workDir, name);
		fs.writeFileSync(file, JSON.stringify(PIPELINE));
		return file;
	});
}

/** Run `rocketride validate <args>` as the process's command line, with a stub client that validates clean. */
async function validate(args: string[]) {
	const validated: unknown[] = [];
	const client = {
		validate: jest.fn(async (request: { pipeline: unknown }) => {
			validated.push(request.pipeline);
			return { errors: [], warnings: [] };
		}),
	};
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as RocketRideClient);
	process.argv = [argv[0], 'rocketride', 'validate', ...args];
	const program = new Command();
	registerValidateCommands(program);
	await program.parseAsync(['validate', ...args], { from: 'user' });
	return validated;
}

describe('a bare --json', () => {
	it('takes no file from the next argument', async () => {
		const seen = await parseOn((cmd) => cmd.argument('<files...>'), ['--json', 'a.pipe', 'b.pipe']);

		expect(seen.operands).toEqual(['a.pipe', 'b.pipe']);
		expect([true, '-']).toContain(seen.options.json);
	});

	it('--json=FILE names the file', async () => {
		const seen = await parseOn((cmd) => cmd.argument('<files...>'), ['--json=out.json', 'a.pipe']);

		expect(seen.operands).toEqual(['a.pipe']);
		expect(seen.options.json).toBe('out.json');
	});

	it('followed by a dash is stdout, and the dash is no operand', async () => {
		const seen = await parseOn((cmd) => cmd.argument('<files...>'), ['--json', '-', 'a.pipe']);

		expect(seen.operands).toEqual(['a.pipe']);
		expect(seen.options.json).toBe('-');
	});

	it('with a dash at the end is stdout', async () => {
		const seen = await parseOn((cmd) => cmd.argument('<files...>'), ['a.pipe', '--json', '-']);

		expect(seen.operands).toEqual(['a.pipe']);
		expect(seen.options.json).toBe('-');
	});

	it('leaves the value of an option that takes one alone', async () => {
		const seen = await parseOn((cmd) => cmd.argument('<path>').option('--content <text>'), ['docs/a.txt', '--content', '--json']);

		expect(seen.options.content).toBe('--json');
		expect(seen.options.json).toBeUndefined();
	});

	it('leaves the arguments after -- alone', async () => {
		const seen = await parseOn((cmd) => cmd.argument('<files...>'), ['--', '--json', 'a.pipe']);

		expect(seen.operands).toEqual(['--json', 'a.pipe']);
		expect(seen.options.json).toBeUndefined();
	});

	it('before the files of validate validates every file and overwrites none', async () => {
		const [first, second] = pipeFiles('a.pipe', 'b.pipe');

		const validated = await validate(['--json', first, second]);

		expect(process.exitCode).toBe(0);
		expect(validated).toHaveLength(2);
		expect(JSON.parse(fs.readFileSync(first, 'utf-8'))).toEqual(PIPELINE);
		expect(JSON.parse(logs.join('\n')).summary.total).toBe(2);
	});
});

describe('the --json file', () => {
	it('is never one of the command inputs', async () => {
		const [first] = pipeFiles('a.pipe');

		const validated = await validate([`--json=${first}`, first]);

		expect(process.exitCode).not.toBe(0);
		expect(JSON.parse(fs.readFileSync(first, 'utf-8'))).toEqual(PIPELINE);
		expect(validated).toEqual([]);
		expect(errors.join('\n')).toContain('a.pipe');
	});

	it('takes the result when it is not an input', async () => {
		const [first] = pipeFiles('a.pipe');
		const report = path.join(workDir, 'report.json');
		fs.writeFileSync(report, 'old report');

		await validate([`--json=${report}`, first]);

		expect(process.exitCode).toBe(0);
		expect(JSON.parse(fs.readFileSync(report, 'utf-8')).summary.total).toBe(1);
	});
});

/** Run `rocketride store <args>` as the process's command line, with a stub client holding `files` by path. */
async function store(args: string[], files: Record<string, string>) {
	const opened: string[] = [];
	const client = {
		fsReadString: jest.fn(async (p: string) => files[p]),
		fsOpen: jest.fn(async (p: string) => {
			opened.push(p);
			return { handle: 'h1' };
		}),
		fsWrite: jest.fn(async (_handle: string, data: Uint8Array) => data.length),
		fsClose: jest.fn(async () => {}),
	};
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as RocketRideClient);
	process.argv = [argv[0], 'rocketride', 'store', ...args];
	const program = new Command();
	registerStoreCommands(program);
	await program.parseAsync(['store', ...args], { from: 'user' });
	return opened;
}

describe('only the local files a command reads are its inputs', () => {
	it('a store path named like the --json file is no input', async () => {
		// The local file already holds an earlier run's result; the store path of the same name is remote
		const local = path.join(workDir, 'data.json');
		fs.writeFileSync(local, '{"earlier": true}');

		await store(['type', local, `--json=${local}`], { [local]: 'remote text' });

		expect(process.exitCode).toBe(0);
		expect(JSON.parse(fs.readFileSync(local, 'utf-8')).content).toBe('remote text');
	});

	it('the local file a store write uploads is an input', async () => {
		const local = path.join(workDir, 'local.json');
		fs.writeFileSync(local, '{"keep": true}');

		const opened = await store(['write', 'docs/x.json', '--file', local, `--json=${local}`], {});

		expect(process.exitCode).not.toBe(0);
		expect(opened).toEqual([]);
		expect(JSON.parse(fs.readFileSync(local, 'utf-8'))).toEqual({ keep: true });
	});
});

/** Write p.pipe with a readme, an icon and one file the README references; returns the pipe path. */
function pipeBundle(store?: Record<string, unknown>): string {
	const pipe = path.join(workDir, 'p.pipe');
	fs.writeFileSync(pipe, JSON.stringify(store ? { ...PIPELINE, store } : PIPELINE));
	fs.writeFileSync(path.join(workDir, 'README.md'), '# P\n\n![shot](assets/shot.png)\n');
	fs.writeFileSync(path.join(workDir, 'icon.svg'), '<svg xmlns="http://www.w3.org/2000/svg"/>');
	fs.mkdirSync(path.join(workDir, 'assets'));
	fs.writeFileSync(path.join(workDir, 'assets', 'shot.png'), 'png bytes');
	return pipe;
}

/** Run `rocketride deploy add <args>` as the process's command line, with a stub client; returns the pipes it deployed. */
async function deployAdd(args: string[]): Promise<string[]> {
	const added: string[] = [];
	const client = {
		deploy: {
			addPipe: jest.fn(async (file: string) => {
				// Packed as the real call does, so a pipe that cannot be packed throws
				packPipe(file);
				added.push(file);
				return { artifact: { projectId: 'acme.p', version: 1, name: 'p' } };
			}),
		},
	};
	jest.spyOn(common, 'connectDeploy').mockImplementation(async () => client as unknown as NonNullable<Awaited<ReturnType<typeof common.connectDeploy>>>);
	process.argv = [argv[0], 'rocketride', 'deploy', 'add', ...args];
	const program = new Command();
	registerDeployCommands(program);
	await program.parseAsync(['deploy', 'add', ...args], { from: 'user' });
	return added;
}

describe('the files packed beside a pipe are inputs of deploy add', () => {
	// Failed first: only p.pipe was an input, so the deploy ran (`added` held the pipe) and the
	// JSON result replaced the packed file.
	it.each(['README.md', 'icon.svg', 'assets/shot.png'])('refuses --json=%s, a file the bundle reads', async (relative) => {
		const pipe = pipeBundle({ readme: './README.md', icon: './icon.svg' });
		const target = path.join(workDir, ...relative.split('/'));
		const before = fs.readFileSync(target, 'utf-8');

		const added = await deployAdd([pipe, `--json=${target}`]);

		expect(process.exitCode).not.toBe(0);
		expect(added).toEqual([]);
		expect(fs.readFileSync(target, 'utf-8')).toBe(before);
		expect(errors.join('\n')).toContain('names a file this command reads');
	});

	// Failed first: the deploy ran and the JSON result replaced README.md.
	it('refuses the README.md the packer adds to a pipe with no store block', async () => {
		const pipe = pipeBundle();
		const readme = path.join(workDir, 'README.md');
		const before = fs.readFileSync(readme, 'utf-8');

		const added = await deployAdd([pipe, `--json=${readme}`]);

		expect(process.exitCode).not.toBe(0);
		expect(added).toEqual([]);
		expect(fs.readFileSync(readme, 'utf-8')).toBe(before);
	});

	it('takes the result in a file beside the pipe that is not packed', async () => {
		const pipe = pipeBundle({ readme: './README.md', icon: './icon.svg' });
		const report = path.join(workDir, 'report.json');
		fs.writeFileSync(report, 'old report');

		const added = await deployAdd([pipe, `--json=${report}`]);

		expect(process.exitCode).toBe(0);
		expect(added).toEqual([pipe]);
		expect(JSON.parse(fs.readFileSync(report, 'utf-8')).projectId).toBe('acme.p');
	});
});

describe('a pipe that cannot be packed', () => {
	/** Write pipe/p.pipe whose README references a file that is not there; returns the pipe path. */
	function brokenBundle(): string {
		const folder = path.join(workDir, 'pipe');
		fs.mkdirSync(folder);
		const pipe = path.join(folder, 'p.pipe');
		fs.writeFileSync(pipe, JSON.stringify({ ...PIPELINE, store: { readme: './README.md' } }));
		fs.writeFileSync(path.join(folder, 'README.md'), '# P\n\n![gone](assets/missing.png)\n');
		return pipe;
	}

	// Failed first: a pipe that could not be packed named only itself as an input, so the command
	// ran, the packer refused the missing file, and the error envelope replaced README.md.
	it('refuses --json=README.md, so the error result is not written over it', async () => {
		const pipe = brokenBundle();
		const readme = path.join(path.dirname(pipe), 'README.md');
		const before = fs.readFileSync(readme);

		const added = await deployAdd([pipe, `--json=${readme}`]);

		expect(process.exitCode).not.toBe(0);
		expect(common.connectDeploy).not.toHaveBeenCalled();
		expect(added).toEqual([]);
		expect(fs.readFileSync(readme).equals(before)).toBe(true);
		expect(errors.join('\n')).toContain('names a file this command reads');
	});

	// Nothing failed first: this holds the behaviour the refusal above must not widen (it fails if
	// files outside the pipe's folder become inputs of a pipe that cannot be packed).
	it('with --json=../out.json runs, fails with the packer message, and the file holds the error envelope', async () => {
		const pipe = brokenBundle();
		const report = path.join(workDir, 'out.json');
		fs.writeFileSync(report, 'old report');

		const added = await deployAdd([pipe, `--json=${path.join(path.dirname(pipe), '..', 'out.json')}`]);

		expect(process.exitCode).not.toBe(0);
		expect(added).toEqual([]);
		expect(errors.join('\n')).toContain('assets/missing.png does not exist beside the pipe');
		expect(JSON.parse(fs.readFileSync(report, 'utf-8')).error.message).toContain('assets/missing.png does not exist beside the pipe');
	});
});
