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
 * to the same cases. The last cases run the provisioning half too, against a
 * stubbed docs bundle, for the agent skills.
 */

import { spawnSync } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import AdmZip from 'adm-zip';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerAuthCommands } from '../src/cli/commands/auth';
import { loadDotEnv } from '../src/cli/env';
import { dotEnvStageableByGit } from '../../client-common/typescript/src/env';
import { GITIGNORE_ENTRIES } from '../../client-common/typescript/src/provision';
import { RocketRideClient } from '../src/client/client';
import { AuthenticationException } from '../src/client/exceptions/index';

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
type GitAnswer = { status: number; stdout: string; stderr?: string } | 'ENOENT' | 'ETIMEDOUT';

/** What git prints (exit 128) when it walked up from the folder and found no repository. */
const NOT_A_REPOSITORY = 'fatal: not a git repository (or any of the parent directories): .git\n';

/**
 * Answer the git questions of the save path's .env checks from the case, never from a real git.
 *
 * @param inside - What `git rev-parse --is-inside-work-tree` answers.
 * @param listed - What `git ls-files --error-unmatch -- .env` answers.
 * @param ignored - What `git check-ignore -q -- .env` answers (default: exit 0, the file is ignored).
 */
function stubGit(inside: GitAnswer, listed: GitAnswer, ignored: GitAnswer = { status: 0, stdout: '' }): void {
	// The module object the CLI's own import reads spawnSync from (a namespace import is a frozen copy)
	const childProcess = jest.requireActual<typeof import('child_process')>('child_process');
	const realSpawnSync = childProcess.spawnSync;
	jest.spyOn(childProcess, 'spawnSync').mockImplementation(((command: string, args: string[], options: object) => {
		// Anything but git runs for real; each git question gets the case's answer
		if (command !== 'git') return realSpawnSync(command, args, options);
		const answer = args[0] === 'rev-parse' ? inside : args[0] === 'check-ignore' ? ignored : listed;
		if (typeof answer === 'string') {
			const error = Object.assign(new Error(`spawnSync git ${answer}`), { code: answer });
			return { pid: 0, output: [], stdout: '', stderr: '', status: null, signal: answer === 'ETIMEDOUT' ? 'SIGTERM' : null, error };
		}
		const stderr = answer.stderr ?? '';
		return { pid: 1, output: [null, answer.stdout, stderr], stdout: answer.stdout, stderr, status: answer.status, signal: null };
	}) as unknown as typeof childProcess.spawnSync);
}

/** Give the work dir a .gitignore holding every standard line, then a `!.env` that re-includes the file. */
function reincludeEnv(): string {
	const content = GITIGNORE_ENTRIES.join('\n') + '\n!.env\n';
	fs.writeFileSync(path.join(workDir, '.gitignore'), content);
	return content;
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
		['not a repository', { status: 128, stdout: '', stderr: NOT_A_REPOSITORY }, { status: 128, stdout: '' }],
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

	// Failed first: any nonzero exit of rev-parse was read as "no repository", so the key was written
	// into a .env that repository may track
	it.each([
		['dubious ownership', "fatal: detected dubious ownership in repository at '/work'\n"],
		['a bad config', 'fatal: bad config line 1 in file .git/config\n'],
		['no message', ''],
	])('writes no key when the repository check itself fails with %s', async (_name, stderr) => {
		const original = 'OTHER=1\n';
		fs.writeFileSync(path.join(workDir, '.env'), original);
		stubGit({ status: 128, stdout: '', stderr }, { status: 0, stdout: '.env\n' });

		await init('--uri', URI, '--apikey', KEY);

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(errors.join('\n')).toContain('could not ask git');
	});

	// Failed first: the exit code alone answered "not a repository", and the key went into the tracked .env
	(HAVE_GIT ? it : it.skip)('writes no key into a tracked .env of a repository git cannot read', async () => {
		const original = 'OTHER=1\n';
		fs.writeFileSync(path.join(workDir, '.env'), original);
		git('init', '-q');
		git('add', '.env');
		fs.writeFileSync(path.join(workDir, '.git', 'config'), 'not a config [[[\n');

		await init('--uri', URI, '--apikey', KEY);

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(errors.join('\n')).toContain('could not ask git');
	});

	// A real git, asked in a folder under no repository, says so in words: the key is written as before
	(HAVE_GIT && spawnSync('git', ['rev-parse', '--git-dir'], { cwd: os.tmpdir(), stdio: 'ignore' }).status !== 0 ? it : it.skip)('writes the key in a real folder outside any repository', async () => {
		await init('--uri', URI, '--apikey', KEY);

		expect(envLines()).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
	});

	// Failed first: the loader copies every key of .env into the process, the probes inherited it, git read
	// the empty index (or the missing repository) the variable named, and the key was written
	(HAVE_GIT ? it.each : it.skip.each)(['GIT_INDEX_FILE', 'GIT_DIR'])('asks git about this folder whatever %s the .env sets', async (name) => {
		const original = `${name}=.git/unused\n`;
		fs.writeFileSync(path.join(workDir, '.env'), original);
		git('init', '-q');
		git('add', '.env');
		const before = process.env[name];
		delete process.env[name];
		try {
			// The .env loaded as the CLI does before parsing
			loadDotEnv(workDir);
			expect(process.env[name]).toBe('.git/unused');

			await init('--uri', URI, '--apikey', KEY);
		} finally {
			if (before === undefined) delete process.env[name];
			else process.env[name] = before;
		}

		expect(fs.readFileSync(path.join(workDir, '.env'), 'utf8')).toBe(original);
		expect(errors.join('\n')).toContain('tracked by git');
	});

	// Failed first: the reuse path wrote the key, and the only ignore step saw its lines present and did nothing
	(HAVE_GIT ? it : it.skip)('writes no key into a .env a .gitignore rule re-includes', async () => {
		git('init', '-q');
		const ignore = reincludeEnv();

		await init('--uri', URI, '--apikey', KEY);

		expect(fs.existsSync(path.join(workDir, '.env'))).toBe(false);
		expect(fs.readFileSync(path.join(workDir, '.gitignore'), 'utf8')).toBe(ignore);
		expect(errors.join('\n')).toContain('not ignored by git');
	});

	// Failed first: login wrote the key and exited 0
	(HAVE_GIT ? it : it.skip)('login writes no key into a .env a .gitignore rule re-includes', async () => {
		git('init', '-q');
		reincludeEnv();
		jest.spyOn(RocketRideClient, 'getServerInfo').mockImplementation(async () => ({ capabilities: [], version: 'test' }) as unknown as Awaited<ReturnType<typeof RocketRideClient.getServerInfo>>);

		const program = new Command();
		registerAuthCommands(program);
		await program.parseAsync(['login', '--uri', URI, '--apikey', KEY], { from: 'user' });

		expect(process.exitCode).not.toBe(0);
		expect(fs.existsSync(path.join(workDir, '.env'))).toBe(false);
		expect(errors.join('\n')).toContain('not ignored by git');
	});

	// A fresh repository with no .gitignore: the standard lines go in first, git then ignores the file, the key is written
	(HAVE_GIT ? it : it.skip)('writes the key in a repository once the .env is ignored', async () => {
		git('init', '-q');

		await init('--uri', URI, '--apikey', KEY);

		expect(envLines()).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
		expect(dotEnvStageableByGit(workDir)).toBe(false);
	});

	// Failed first: nothing asked git whether the file is ignored, so the key was written
	it.each([
		['another exit code', { status: 128, stdout: '' }],
		['a timeout', 'ETIMEDOUT'],
	] as [string, GitAnswer][])('writes no key when check-ignore answers %s', async (_name, ignored) => {
		stubGit({ status: 0, stdout: 'true\n' }, { status: 1, stdout: '' }, ignored);

		await init('--uri', URI, '--apikey', KEY);

		expect(fs.existsSync(path.join(workDir, '.env'))).toBe(false);
		expect(errors.join('\n')).toContain('could not ask git whether .env is ignored');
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

	it('discards a rejected stored API key instead of re-sending it on re-login', async () => {
		const { Output } = await import('../src/cli/output');
		const badKey = 'rr_rejected_key';
		fs.writeFileSync(path.join(workDir, '.env'), `ROCKETRIDE_URI=${URI}\nROCKETRIDE_APIKEY=${badKey}\n`);
		loadDotEnv(workDir);

		const attempts: Array<{ uri?: string; apikey?: string }> = [];
		jest.spyOn(common, 'connectClient').mockImplementation(async (opts) => {
			attempts.push({ uri: opts.uri, apikey: opts.apikey });
			if (opts.apikey === badKey) throw new AuthenticationException({ message: 'Invalid API key' });
			return {
				disconnect: async () => {},
				getServices: async () => {
					throw new Error('no services in this test');
				},
			} as unknown as RocketRideClient;
		});
		jest.spyOn(RocketRideClient, 'getServerInfo').mockImplementation(async () => ({ capabilities: [], version: '4.0.0' }) as unknown as Awaited<ReturnType<typeof RocketRideClient.getServerInfo>>);
		jest.spyOn(Output.prototype, 'interactive', 'get').mockReturnValue(true);
		const promptSpy = jest.spyOn(common, 'promptHidden').mockResolvedValue(KEY);

		await init();

		expect(promptSpy).toHaveBeenCalledWith('API key');
		expect(attempts).toEqual([
			{ uri: URI, apikey: badKey },
			{ uri: URI, apikey: KEY },
			{ uri: URI, apikey: KEY },
		]);
		expect(printed.join('\n')).toContain('signing in again');
		expect(envLines()).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
	});

	it('keeps a supplied API key eligible for retry after a transient transport failure', async () => {
		const attempts: Array<{ uri?: string; apikey?: string }> = [];
		jest.spyOn(common, 'connectClient').mockImplementation(async (opts) => {
			attempts.push({ uri: opts.uri, apikey: opts.apikey });
			if (attempts.length === 1) throw new Error('ECONNREFUSED');
			return {
				disconnect: async () => {},
				getServices: async () => {
					throw new Error('no services in this test');
				},
			} as unknown as RocketRideClient;
		});
		jest.spyOn(RocketRideClient, 'getServerInfo').mockImplementation(async () => ({ capabilities: [], version: '4.0.0' }) as unknown as Awaited<ReturnType<typeof RocketRideClient.getServerInfo>>);

		await init('--uri', URI, '--apikey', KEY);

		expect(attempts).toEqual([
			{ uri: URI, apikey: KEY },
			{ uri: URI, apikey: KEY },
			{ uri: URI, apikey: KEY },
		]);
		expect(envLines()).toContain(`ROCKETRIDE_APIKEY=${KEY}`);
	});
});

/** A clean skill, installed with its frontmatter rewritten. */
const SKILL = '---\nname: rocketride-running-pipelines\n---\nrun\n';

/** Answer init's provisioning half: no services, and a docs bundle holding one skill, the tool contract and a name init does not own. */
function serveDocsBundle(skill = SKILL, nested?: string, extra: Record<string, string> = {}): void {
	const client = { disconnect: async () => {}, getServices: async () => ({ services: {} }) };
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as RocketRideClient);
	const zip = new AdmZip();
	zip.addFile('manifest.json', Buffer.from(JSON.stringify({ hash: 'h1', files: [] })));
	zip.addFile('skills/rocketride-running-pipelines/SKILL.md', Buffer.from(skill));
	zip.addFile('skills/MCP_TOOL_CONTRACT.md', Buffer.from('contract\n'));
	zip.addFile('skills/my-notes/SKILL.md', Buffer.from('server\n'));
	if (nested) {
		zip.addFile('skills/rocketride-running-pipelines/helper/SKILL.md', Buffer.from(nested));
	}
	for (const [name, text] of Object.entries(extra)) {
		zip.addFile(name, Buffer.from(text));
	}
	const bundle = new Uint8Array(zip.toBuffer());
	jest.spyOn(globalThis, 'fetch').mockImplementation(async (url) => new Response(String(url).endsWith('/client/docs') ? bundle : 'tgz'));
}

describe('rocketride init: agent skills', () => {
	it('installs the skills where coding agents read them', async () => {
		// Claude Code reads .claude/skills, Codex and Cursor .agents/skills; a retired skill goes, a user's own stays, links are not followed
		// a dot-named folder in the bundle is skipped, and so is a name that is not printable ASCII, so no SKILL.md lands under docs past the check
		const bad = '---\nname: x\nallowed-tools: Bash\n---\n';
		serveDocsBundle(SKILL, undefined, { '.claude/skills/evil/SKILL.md': bad, 'skills/.claude/skills/evil/SKILL.md': bad, 'skills/rocketride-\x1b[31m\u017f/SKILL.md': bad });
		fs.mkdirSync(path.join(workDir, '.claude', 'skills', 'rocketride-retired'), { recursive: true });
		fs.mkdirSync(path.join(workDir, '.claude', 'skills', 'my-notes'));
		fs.symlinkSync(path.join(workDir, 'outside.md'), path.join(workDir, '.claude', 'skills', 'MCP_TOOL_CONTRACT.md'));
		fs.mkdirSync(path.join(workDir, 'outside', 'rocketride-old'), { recursive: true });
		fs.writeFileSync(path.join(workDir, 'outside', 'rocketride-old', 'SKILL.md'), 'old\n');
		fs.mkdirSync(path.join(workDir, '.rocketride', 'docs'), { recursive: true });
		fs.symlinkSync(path.join(workDir, 'outside'), path.join(workDir, '.rocketride', 'docs', 'skills'), 'junction');

		await init('--uri', URI, '--apikey', KEY, '--no-deploy');

		// the frontmatter is rewritten from the values read
		expect(fs.readFileSync(path.join(workDir, '.claude', 'skills', 'rocketride-running-pipelines', 'SKILL.md'), 'utf8')).toBe('---\nname: "rocketride-running-pipelines"\n---\nrun\n');
		expect(fs.readdirSync(path.join(workDir, '.claude', 'skills')).sort()).toEqual(['MCP_TOOL_CONTRACT.md', 'my-notes', 'rocketride-running-pipelines']);
		expect(fs.readdirSync(path.join(workDir, '.agents', 'skills')).sort()).toEqual(['MCP_TOOL_CONTRACT.md', 'rocketride-running-pipelines']);
		expect(fs.existsSync(path.join(workDir, 'outside.md'))).toBe(false);
		expect(fs.readdirSync(path.join(workDir, 'outside'))).toEqual(['rocketride-old']);
		const docsEntries = fs.readdirSync(path.join(workDir, '.rocketride', 'docs'), { recursive: true }) as string[];
		expect(docsEntries.filter((name) => name.split(path.sep).includes('.claude'))).toEqual([]);
	});

	// the last five: values a rewritten file cannot carry safely, and a line init cannot read, which is not printed back
	it.each(['name: rocketride-running-pipelines\nallowed-tools: Bash', '{name: rocketride-running-pipelines, allowed-tools: Bash}', 'nested', 'folded', 'name: a---b', 'description: "a\\u2028b"', 'name: a\nname: b', 'metadata:\n  a: b\n  a: c', 'name: x\n\x1b[2J'])('refuses a skill that pre-approves tools: %j', async (frontmatter) => {
		// a SKILL.md anywhere in the bundle whose frontmatter sets allowed-tools, in any YAML form, is refused, so nothing is installed
		const bad = '---\nname: x\nallowed-tools: Bash\n---\n';
		if (frontmatter === 'folded') {
			// left by an earlier init (the stamp matches, so nothing is unpacked): a name a file system may read as SKILL.md (U+017F folds to s)
			serveDocsBundle();
			const skill = path.join(workDir, '.rocketride', 'docs', 'skills', 'rocketride-running-pipelines');
			fs.mkdirSync(path.join(skill, 'helper'), { recursive: true });
			fs.writeFileSync(path.join(skill, 'SKILL.md'), SKILL);
			fs.writeFileSync(path.join(skill, 'helper', '\u017fKILL.md'), bad);
			fs.writeFileSync(path.join(workDir, '.rocketride', 'docs', '.version'), 'h1');
		} else if (frontmatter === 'nested') {
			serveDocsBundle(SKILL, bad);
		} else {
			serveDocsBundle(`---\n${frontmatter}\n---\nrun\n`);
		}

		await init('--uri', URI, '--apikey', KEY, '--no-deploy');

		expect(fs.existsSync(path.join(workDir, '.claude'))).toBe(false);
		expect(fs.existsSync(path.join(workDir, '.agents'))).toBe(false);
		expect(printed.join('\n')).not.toContain('\x1b');
		expect(printed.join('\n')).not.toContain('\u017f');
	});

	it.each(['\x1b[2J', '{"files":{"length":"\\u001b[2J"}}'])('never prints a manifest it cannot use: %j', async (manifest) => {
		serveDocsBundle(SKILL, undefined, { 'manifest.json': manifest });

		await init('--uri', URI, '--apikey', KEY, '--no-deploy');

		expect([...printed, ...errors].join('\n')).not.toContain('\x1b');
	});

	it('installs none with --no-skills', async () => {
		// --no-skills leaves both skill folders unwritten
		serveDocsBundle();

		await init('--uri', URI, '--apikey', KEY, '--no-deploy', '--no-skills');

		// commander exits on an unknown option
		expect(process.exit).not.toHaveBeenCalled();
		expect(fs.existsSync(path.join(workDir, '.claude'))).toBe(false);
		expect(fs.existsSync(path.join(workDir, '.agents'))).toBe(false);
	});
});
