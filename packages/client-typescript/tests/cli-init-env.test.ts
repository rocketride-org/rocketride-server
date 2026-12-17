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
 * `rocketride init` leaves the workspace `.env` holding the development pair
 * it validated. The server is stubbed: the connection the credential step
 * opens succeeds, and the services request that follows fails, so each case
 * stops right after the credential step. `init` saves a validated pair only
 * into a `.env` with no development pair at all; a `.env` holding another
 * pair, or one tracked by git, is left byte for byte. The Python CLI is held
 * to the same cases.
 */

import { spawnSync } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerAuthCommands } from '../src/cli/commands/auth';
import { loadDotEnv } from '../src/cli/env';
import { RocketRideClient } from '../src/client/client';

/** Whether git is on PATH: the tracked-.env cases need it. */
const HAVE_GIT = spawnSync('git', ['--version'], { stdio: 'ignore' }).status === 0;

/** Lines printed on stdout and stderr by the current case. */
let printed: string[];
let errors: string[];

/** The four connection variables init reads and writes. */
const PAIR_KEYS = ['ROCKETRIDE_URI', 'ROCKETRIDE_APIKEY', 'ROCKETRIDE_DEPLOY_URI', 'ROCKETRIDE_DEPLOY_APIKEY'];

const URI = 'http://rr.example:5565';
const KEY = 'rr_test_key';

let workDir: string;
let startDir: string;
let savedEnv: Record<string, string | undefined>;

beforeEach(() => {
	workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-init-env-'));
	startDir = process.cwd();
	process.chdir(workDir);
	// step: no connection variable in the environment; restored after each case
	savedEnv = Object.fromEntries(PAIR_KEYS.map((key) => [key, process.env[key]]));
	for (const key of PAIR_KEYS) delete process.env[key];
	// step: the forced exit of runCliCommand is a timer; fake it so it never ends the test process
	jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
	printed = [];
	errors = [];
	jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
		printed.push(args.map(String).join(' '));
	});
	jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
		errors.push(args.map(String).join(' '));
	});
	// step: a connection that succeeds, then a services request that fails
	const client = {
		disconnect: async () => {},
		getServices: async () => {
			throw new Error('no services in this test');
		},
	};
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as RocketRideClient);
});

afterEach(() => {
	jest.clearAllTimers();
	jest.useRealTimers();
	jest.restoreAllMocks();
	process.exitCode = 0;
	for (const key of PAIR_KEYS) {
		if (savedEnv[key] === undefined) delete process.env[key];
		else process.env[key] = savedEnv[key];
	}
	process.chdir(startDir);
	fs.rmSync(workDir, { recursive: true, force: true });
});

/** Run `rocketride init <args>` through commander, as the CLI does. */
async function init(...args: string[]): Promise<void> {
	const program = new Command();
	registerAuthCommands(program);
	await program.parseAsync(['init', '--no-install', ...args], { from: 'user' });
}

/** The workspace .env as lines, or [] when init wrote none. */
function envLines(): string[] {
	const file = path.join(workDir, '.env');
	return fs.existsSync(file) ? fs.readFileSync(file, 'utf8').split(/\r?\n/) : [];
}

/** Run git in the work dir. */
function git(...args: string[]): void {
	const result = spawnSync('git', args, { cwd: workDir, stdio: 'ignore' });
	if (result.status !== 0) throw new Error(`git ${args.join(' ')} failed`);
}

/** One stubbed git answer: an exit code with its output, or the spawn error code git fails with. */
type GitAnswer = { status: number; stdout: string } | 'ENOENT' | 'ETIMEDOUT';

/**
 * Answer the two git questions of the tracked-.env check from the case, never from a real git.
 *
 * @param inside - What `git rev-parse --is-inside-work-tree` answers.
 * @param listed - What `git ls-files --error-unmatch -- .env` answers.
 */
function stubGit(inside: GitAnswer, listed: GitAnswer): void {
	// The module object the CLI's own import reads spawnSync from (a namespace import is a frozen copy)
	const childProcess = jest.requireActual<typeof import('child_process')>('child_process');
	const realSpawnSync = childProcess.spawnSync;
	jest.spyOn(childProcess, 'spawnSync').mockImplementation(((command: string, args: string[], options: object) => {
		// Anything but git runs for real; each git question gets the case's answer
		if (command !== 'git') return realSpawnSync(command, args, options);
		const answer = args[0] === 'rev-parse' ? inside : listed;
		if (typeof answer === 'string') {
			const error = Object.assign(new Error(`spawnSync git ${answer}`), { code: answer });
			return { pid: 0, output: [], stdout: '', stderr: '', status: null, signal: answer === 'ETIMEDOUT' ? 'SIGTERM' : null, error };
		}
		return { pid: 1, output: [null, answer.stdout, ''], stdout: answer.stdout, stderr: '', status: answer.status, signal: null };
	}) as unknown as typeof childProcess.spawnSync);
}

describe('rocketride init .env', () => {
	it('saves the pair it was given on the command line', async () => {
		await init('--uri', URI, '--apikey', KEY);

		const lines = envLines();
		expect(lines).toContain(`ROCKETRIDE_URI=${URI}`);
		expect(lines).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
		// Only the development pair: init never writes the deployment pair for a pair it reuses
		expect(lines.filter((line) => line.startsWith('ROCKETRIDE_DEPLOY_'))).toEqual([]);
	});

	it('leaves a different pair in the .env as it is', async () => {
		const original = `ROCKETRIDE_URI=${URI}\nROCKETRIDE_APIKEY=rr_file_key\nROCKETRIDE_DEPLOY_URI=${URI}\nROCKETRIDE_DEPLOY_APIKEY=rr_deploy_key\n`;
		fs.writeFileSync(path.join(workDir, '.env'), original);
		// The shell's key, then the .env loaded under it, as the CLI does before parsing
		process.env.ROCKETRIDE_APIKEY = KEY;
		loadDotEnv(workDir);

		await init();

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(printed.join('\n')).toContain('rocketride login');
		expect(printed.join('\n')).not.toContain('Saved');
	});

	it('reads a repeated key as the loader does', async () => {
		const original = `ROCKETRIDE_URI=${URI}\nROCKETRIDE_APIKEY=${KEY}\nROCKETRIDE_APIKEY=rr_later_key\n`;
		fs.writeFileSync(path.join(workDir, '.env'), original);
		loadDotEnv(workDir);

		await init();

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(printed.join('\n')).not.toContain('Saved');
	});

	it('fills a pair left blank in the .env', async () => {
		fs.writeFileSync(path.join(workDir, '.env'), 'ROCKETRIDE_URI=\nROCKETRIDE_APIKEY=\n');

		await init('--uri', URI, '--apikey', KEY);

		expect(envLines()).toEqual([`ROCKETRIDE_URI=${URI}`, `ROCKETRIDE_APIKEY=${KEY}`, '']);
	});

	(HAVE_GIT ? it : it.skip)('writes no key into a .env tracked by git', async () => {
		const original = 'OTHER=1\n';
		fs.writeFileSync(path.join(workDir, '.env'), original);
		git('init', '-q');
		git('add', '.env');

		await init('--uri', URI, '--apikey', KEY);

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(errors.join('\n')).toContain('tracked by git');
	});

	(HAVE_GIT ? it : it.skip)('login writes no key into a .env tracked by git', async () => {
		const original = 'OTHER=1\n';
		fs.writeFileSync(path.join(workDir, '.env'), original);
		git('init', '-q');
		git('add', '.env');
		jest.spyOn(RocketRideClient, 'getServerInfo').mockImplementation(async () => ({ capabilities: [], version: 'test' }) as unknown as Awaited<ReturnType<typeof RocketRideClient.getServerInfo>>);

		const program = new Command();
		registerAuthCommands(program);
		await program.parseAsync(['login', '--uri', URI, '--apikey', KEY], { from: 'user' });

		expect(process.exitCode).not.toBe(0);
		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(errors.join('\n')).toContain('tracked by git');
	});

	it.each([
		['not tracked', { status: 0, stdout: 'true\n' }, { status: 1, stdout: '' }],
		['git missing', 'ENOENT', 'ENOENT'],
		['not a repository', { status: 128, stdout: '' }, { status: 128, stdout: '' }],
		['inside the git folder', { status: 0, stdout: 'false\n' }, { status: 128, stdout: '' }],
	] as [string, GitAnswer, GitAnswer][])('writes the key when git says %s', async (_name, inside, listed) => {
		stubGit(inside, listed);

		await init('--uri', URI, '--apikey', KEY);

		expect(envLines()).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
	});

	it.each([
		['tracked', { status: 0, stdout: '.env\n' }, 'tracked by git'],
		['another exit code', { status: 128, stdout: '' }, 'could not ask git'],
		['a timeout', 'ETIMEDOUT', 'could not ask git'],
	] as [string, GitAnswer, string][])('writes no key when ls-files answers %s', async (_name, listed, said) => {
		const original = 'OTHER=1\n';
		fs.writeFileSync(path.join(workDir, '.env'), original);
		stubGit({ status: 0, stdout: 'true\n' }, listed);

		await init('--uri', URI, '--apikey', KEY);

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(errors.join('\n')).toContain(said);
	});

	(process.platform === 'win32' ? it.skip : it)('creates a new .env readable by its owner only', async () => {
		await init('--uri', URI, '--apikey', KEY);

		expect(fs.statSync(path.join(workDir, '.env')).mode & 0o777).toBe(0o600);
	});

	it('saves a pair from the shell into a workspace without one', async () => {
		process.env.ROCKETRIDE_URI = URI;
		process.env.ROCKETRIDE_APIKEY = KEY;

		await init('--no-deploy');

		const lines = envLines();
		expect(lines).toContain(`ROCKETRIDE_URI=${URI}`);
		expect(lines).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
		// --no-deploy keeps the deployment pair unwritten
		expect(lines.filter((line) => line.startsWith('ROCKETRIDE_DEPLOY_'))).toEqual([]);
	});

	it('writes nothing when the .env already holds the pair', async () => {
		const original = `# mine\nROCKETRIDE_URI=${URI}\nROCKETRIDE_APIKEY=${KEY}\nOTHER=1\n`;
		fs.writeFileSync(path.join(workDir, '.env'), original);
		process.env.ROCKETRIDE_URI = URI;
		process.env.ROCKETRIDE_APIKEY = KEY;

		await init();

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
	});

	it('keeps every other line of an existing .env', async () => {
		fs.writeFileSync(path.join(workDir, '.env'), '# mine\nOTHER=1\n');

		await init('--uri', URI, '--apikey', KEY, '--no-deploy');

		const lines = envLines();
		expect(lines.slice(0, 2)).toEqual(['# mine', 'OTHER=1']);
		expect(lines).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
	});
});
