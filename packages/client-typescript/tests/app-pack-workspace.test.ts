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
 * The SDK's app workspace logic — the ONE scaffold, discovery, manifest,
 * and preflight shared by the VS Code extension and the CLI. Everything
 * runs against a temp workspace with no server and no install.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import AdmZip from 'adm-zip';
import * as fs from 'fs';
import ignore from 'ignore';
import * as os from 'os';
import * as path from 'path';
import { ensureGitignore, GITIGNORE_ENTRIES } from '../../client-common/typescript/src/provision';
import { createAppWorkspace, ensureProjectId, ensureWorkspaceFile, ensureWorkspaceGitignore, envFileRefusal, isEnvFile, isNpmrcFile, npmrcHoldsToken, packAppSource, preflightApp, readAppListing, readProjectIdAt, saveAppListing, scanAppMarkers, verifyAppSource } from '../src/app-pack/index';
import { isCredentialsFile } from '../src/app-pack/env-files';
import { RocketRideClient } from '../src/client/client';

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-ws-'));
});

afterEach(() => {
	fs.rmSync(ws, { recursive: true, force: true });
});

/** Reads a workspace-relative file as text. */
const read = (rel: string): string => fs.readFileSync(path.join(ws, rel), 'utf8');

/**
 * Fails when `call(large)` approaches quadratic CPU growth against `call(small)`.
 *
 * `large` is four times the size of `small`: linear code costs about 4x, quadratic
 * code 16x, and the bound is 8x. The process's CPU time (user + system) leaves out the
 * time a busy machine keeps the process waiting. Calls are batched to span several
 * Windows CPU-clock ticks (15.6 ms), with the same count for both sizes; the sizes
 * alternate so a machine that changes speed meets both, and the median of three
 * samples drops one outlier. Jest's test timeout remains the watchdog for code that
 * never returns. Twin of the Python `assert_linear_time`.
 */
function expectLinearTime<T>(call: (arg: T) => unknown, small: T, large: T): void {
	const cpuSeconds = (): number => {
		const { user, system } = process.cpuUsage();
		return (user + system) / 1e6;
	};
	const measure = (arg: T, repetitions: number): number => {
		const started = cpuSeconds();
		for (let i = 0; i < repetitions; i++) call(arg);
		return cpuSeconds() - started;
	};
	const median = (samples: number[]): number => [...samples].sort((a, b) => a - b)[1];

	for (const arg of [small, large]) measure(arg, 1);
	let repetitions = 1;
	while (measure(small, repetitions) < 0.125) repetitions *= 2;
	const smallSamples: number[] = [];
	const largeSamples: number[] = [];
	for (let i = 0; i < 3; i++) {
		smallSamples.push(measure(small, repetitions));
		largeSamples.push(measure(large, repetitions));
	}
	expect(median(largeSamples)).toBeLessThan(8 * median(smallSamples));
}

/** The re-includes of the three secret-free templates every appender writes last. */
const TEMPLATE_REINCLUDES = ['!.env.example', '!.env.sample', '!.env.template'];

/** The env and credentials ignore lines every appender writes, in order (`.npmrc` deliberately absent). */
const ENV_IGNORES = ['.env', '.env.*', '*.env', '.env-*', '.env_*', '.env~*', '.envrc', '.flaskenv', '.dev.vars', '.netrc'];

/** Whether git (by the packer's own `ignore` matcher) ignores a root-level name under the workspace .gitignore. */
const gitIgnores = (name: string): boolean => ignore().add(read('.gitignore')).ignores(name);

/** Writes a minimal app (package.json + optional marker) at a workspace-relative folder. */
function writeApp(rel: string, manifest: Record<string, unknown>, options: { marker?: boolean; extra?: Record<string, unknown> } = {}): string {
	const folder = path.join(ws, rel);
	fs.mkdirSync(folder, { recursive: true });
	fs.writeFileSync(path.join(folder, 'package.json'), `${JSON.stringify({ name: 'x', ...options.extra, appManifest: manifest }, null, '\t')}\n`);
	if (options.marker !== false) {
		fs.writeFileSync(
			path.join(
				folder,
				`${String(manifest.id ?? 'x')
					.split('.')
					.pop()}.rrapp`
			),
			'{}\n'
		);
	}
	return folder;
}

describe('createAppWorkspace', () => {
	it('scaffolds apps/<slug>-ui under the default developer id', async () => {
		const created = await createAppWorkspace(ws, 'clock', { install: false });

		expect(created.appId).toBe('clock');
		expect(created.folder).toBe('apps/clock-ui');
		expect(fs.existsSync(path.join(ws, 'apps', 'clock'))).toBe(false);
		expect(fs.existsSync(path.join(ws, 'apps', 'clock-ui', 'clock.rrapp'))).toBe(true);
		expect(created.installed).toBe(false);
	});

	it('writes the slug alone: no developer namespace, no publisher', async () => {
		const created = await createAppWorkspace(ws, 'clock', { install: false });
		const pkg = JSON.parse(read('apps/clock-ui/package.json'));

		expect(created.appId).toBe('clock');
		expect(pkg.appManifest.id).toBe('clock');
		expect(pkg.appManifest.publisher).toBeUndefined();
		expect(read('apps/clock-ui/src/AppDescriptor.ts')).toContain("id: 'clock'");
		expect(JSON.parse(read('apps/clock-ui/clock.rrapp'))).toEqual({ id: 'clock' });
	});

	it('stamps a working-copy projectId at creation', async () => {
		await createAppWorkspace(ws, 'clock', { install: false });
		const pkg = JSON.parse(read('apps/clock-ui/package.json'));

		expect(pkg.appManifest.projectId).toMatch(/^[0-9a-f-]{36}$/);
	});

	it('bakes a deterministic per-slug dev port into the rsbuild config', async () => {
		await createAppWorkspace(ws, 'clock', { install: false });
		const port = Number(/port:\s*(\d+)/.exec(read('apps/clock-ui/rsbuild.config.mts'))?.[1]);

		let hash = 0;
		for (const ch of 'clock') hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
		expect(port).toBe(3700 + (hash % 300));
	});

	it('writes the workspace file and every ignore entry', async () => {
		await createAppWorkspace(ws, 'clock', { install: false });

		expect(read('pnpm-workspace.yaml')).toMatch(/^\s*- 'apps\/\*'/m);
		const ignore = read('.gitignore').split(/\r?\n/);
		for (const entry of ['.env', '.env.*', '*.env', '.envrc', '.flaskenv', '.rocketride/', '**/node_modules/', '**/dist/', ...TEMPLATE_REINCLUDES]) {
			expect(ignore).toContain(entry);
		}
		// git's last match wins: the templates' re-includes must follow .env.*
		for (const entry of TEMPLATE_REINCLUDES) {
			expect(ignore.indexOf(entry)).toBeGreaterThan(ignore.indexOf('.env.*'));
		}
	});

	it('does not vendor when the host opts out', async () => {
		const lines: string[] = [];
		const created = await createAppWorkspace(ws, 'clock', { install: false, vendor: false, onProgress: (l) => lines.push(l) });

		expect(created.vendored).toEqual({ shell: false, client: false });
		expect(lines.some((l) => /vendor/i.test(l))).toBe(false);
	});

	it('warns instead of failing when the workspace file cannot be amended', async () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "packages: ['libs/*']\n");
		const lines: string[] = [];

		const created = await createAppWorkspace(ws, 'clock', { install: false, onProgress: (l) => lines.push(l) });

		expect(created.appId).toBe('clock');
		expect(lines.some((l) => /warning: pnpm-workspace\.yaml not updated/.test(l))).toBe(true);
	});

	it('refuses an existing folder', async () => {
		fs.mkdirSync(path.join(ws, 'apps', 'clock-ui'), { recursive: true });

		await expect(createAppWorkspace(ws, 'clock', { install: false })).rejects.toThrow(/"apps\/clock-ui" already exists/);
	});
});

describe('client.deploy.createApp', () => {
	it('accepts the SDK 1.x developerId option and ignores it', async () => {
		const client = new RocketRideClient({ env: {} });
		// No server in this test: there is nothing to vendor from
		(client as unknown as Record<string, unknown>).getConnectionInfo = () => ({ uri: '' });

		const created = await client.deploy.createApp('clock', { workspaceRoot: ws, developerId: 'acme', install: false });

		expect(created.appId).toBe('clock');
		expect(JSON.parse(read('apps/clock-ui/package.json')).appManifest.id).toBe('clock');
		for (const file of ['apps/clock-ui/package.json', 'apps/clock-ui/src/AppDescriptor.ts', 'apps/clock-ui/clock.rrapp']) {
			expect(read(file)).not.toContain('acme');
		}
	});
});

describe('ensureWorkspaceFile', () => {
	it('amends an existing block list that lacks the apps/* claim', () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "packages:\n    - 'libs/*'\n");

		ensureWorkspaceFile(ws);

		expect(read('pnpm-workspace.yaml')).toBe("packages:\n    - 'apps/*'\n    - 'libs/*'\n");
	});

	it('refuses an inline packages value', () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "packages: ['libs/*']\n");

		expect(() => ensureWorkspaceFile(ws)).toThrow(/inline value/);
	});

	it('retires island-era per-app workspace files', () => {
		fs.mkdirSync(path.join(ws, 'apps', 'old'), { recursive: true });
		fs.writeFileSync(path.join(ws, 'apps', 'old', 'pnpm-workspace.yaml'), 'packages: []\n');

		ensureWorkspaceFile(ws);

		expect(fs.existsSync(path.join(ws, 'apps', 'old', 'pnpm-workspace.yaml'))).toBe(false);
	});
});

describe('ensureWorkspaceGitignore', () => {
	it('treats any common every-depth spelling as covered', () => {
		fs.writeFileSync(path.join(ws, '.gitignore'), 'node_modules\ndist/\n**/.env\n.env.*\n*.env\n.env-*\n.env_*\n.env~*\n.envrc\n**/.flaskenv\n.dev.vars\n.netrc\n/.rocketride\n!.env.example\n!**/.env.sample\n!.env.template\n');

		expect(ensureWorkspaceGitignore(ws)).toEqual([]);
	});

	it('appends only the missing entries, the re-includes last', () => {
		fs.writeFileSync(path.join(ws, '.gitignore'), 'node_modules/');

		expect(ensureWorkspaceGitignore(ws)).toEqual([...ENV_IGNORES, '.rocketride/', '**/dist/', ...TEMPLATE_REINCLUDES]);
		expect(read('.gitignore').startsWith('node_modules/\n')).toBe(true);
	});

	it('adds the rest of the .env family to a file that ignores only .env', () => {
		fs.writeFileSync(path.join(ws, '.gitignore'), '.env\n.rocketride/\n**/node_modules/\n**/dist/\n');

		expect(ensureWorkspaceGitignore(ws)).toEqual([...ENV_IGNORES.slice(1), ...TEMPLATE_REINCLUDES]);
	});

	it('ignores every refused env and credentials name, nested too, but not .npmrc', () => {
		ensureWorkspaceGitignore(ws);

		for (const name of ['.env-production', '.env_local', '.env~', '.dev.vars', '.netrc', 'apps/x/.netrc', 'apps/x/.env-production']) expect(gitIgnores(name)).toBe(true);
		expect(gitIgnores('.npmrc')).toBe(false);
	});

	it('appends the recursive .env.* to a file whose rule is root-only', () => {
		// /.env.* ignores the root's .env.local alone; apps/x/.env.local would reach the deploy refusal
		fs.writeFileSync(path.join(ws, '.gitignore'), `/.env.*\n${ENV_IGNORES.filter((l) => l !== '.env.*').join('\n')}\n.rocketride/\n**/node_modules/\n**/dist/\n${TEMPLATE_REINCLUDES.join('\n')}\n`);

		expect(ensureWorkspaceGitignore(ws)).toEqual(['.env.*', ...TEMPLATE_REINCLUDES]);
		expect(read('.gitignore').startsWith('/.env.*\n')).toBe(true);
		expect(gitIgnores('apps/x/.env.local')).toBe(true);
		expect(gitIgnores('apps/x/.env.example')).toBe(false);
	});

	it('appends the unanchored re-include when only a root-only one exists', () => {
		// !/.env.sample re-includes the root's template alone; .env.* would still ignore apps/x/.env.sample
		fs.writeFileSync(path.join(ws, '.gitignore'), `${ENV_IGNORES.join('\n')}\n.rocketride/\n**/node_modules/\n**/dist/\n!.env.example\n!/.env.sample\n!.env.template\n`);

		expect(ensureWorkspaceGitignore(ws)).toEqual(['!.env.sample']);
		expect(gitIgnores('apps/x/.env.sample')).toBe(false);
		expect(gitIgnores('apps/x/.env.local')).toBe(true);
	});

	it('keeps .env.example un-ignored in a .env* file that already re-includes it', () => {
		// git's last match wins: the appended .env.* would re-ignore the
		// template if its re-include stayed above it, so the re-includes follow
		fs.writeFileSync(path.join(ws, '.gitignore'), '.env*\n!.env.example\n');

		ensureWorkspaceGitignore(ws);

		expect(read('.gitignore').startsWith('.env*\n!.env.example\n')).toBe(true);
		for (const name of ['.env.example', '.env.sample', '.env.template']) expect(gitIgnores(name)).toBe(false);
		for (const name of ['.env', '.env.local', 'prod.env', '.envrc', '.flaskenv']) expect(gitIgnores(name)).toBe(true);
	});

	it('appends a missing re-include alone without repeating the others', () => {
		fs.writeFileSync(path.join(ws, '.gitignore'), `${ENV_IGNORES.join('\n')}\n.rocketride/\n**/node_modules/\n**/dist/\n!.env.example\n!.env.template\n`);

		expect(ensureWorkspaceGitignore(ws)).toEqual(['!.env.sample']);
	});
});

describe('ensureGitignore (client-common provisioning)', () => {
	it('re-includes all three templates after the .env family', () => {
		ensureGitignore(ws);

		expect(read('.gitignore').split(/\r?\n/).filter(Boolean)).toEqual([...GITIGNORE_ENTRIES]);
		expect(GITIGNORE_ENTRIES.slice(-3)).toEqual(TEMPLATE_REINCLUDES);
		for (const name of ['.env.example', '.env.sample', '.env.template']) expect(gitIgnores(name)).toBe(false);
	});

	it('keeps .env.example un-ignored in a .env* file that already re-includes it', () => {
		fs.writeFileSync(path.join(ws, '.gitignore'), '.env*\n!.env.example\n');

		expect(ensureGitignore(ws)).toBe(true);

		expect(read('.gitignore').startsWith('.env*\n!.env.example\n')).toBe(true);
		for (const name of ['.env.example', '.env.sample', '.env.template']) expect(gitIgnores(name)).toBe(false);
		for (const name of ['.env', '.env.local', 'prod.env', '.envrc', '.flaskenv']) expect(gitIgnores(name)).toBe(true);
		expect(ensureGitignore(ws)).toBe(false);
	});

	it('ignores every refused env and credentials name, nested too, but not .npmrc', () => {
		ensureGitignore(ws);

		for (const name of ['.env-production', '.env_local', '.env~', '.dev.vars', '.netrc', 'apps/x/.dev.vars']) expect(gitIgnores(name)).toBe(true);
		expect(gitIgnores('.npmrc')).toBe(false);
	});

	it('a root-only rule or re-include never stands in for the unanchored one', () => {
		fs.writeFileSync(path.join(ws, '.gitignore'), '/.env.*\n!/.env.sample\n');

		expect(ensureGitignore(ws)).toBe(true);

		expect(read('.gitignore').split(/\r?\n/)).toEqual(expect.arrayContaining(['.env.*', '!.env.sample']));
		expect(gitIgnores('apps/x/.env.local')).toBe(true);
		expect(gitIgnores('apps/x/.env.sample')).toBe(false);
	});
});

describe('isEnvFile', () => {
	it.each(['.env', '.env.local', '.env.production', '.ENV', '.env ', '.env.', 'prod.env', '.flaskenv', '.envrc', '.env-production', '.env_local', '.env~', 'apps/clock/.env.local', 'apps\\clock\\.env', 'cfg/.env/x', 'cfg/.env/.env.example', 'apps/clock/.Dev.Vars ', '.netrc.'])('refuses %j', (name) => {
		expect(isEnvFile(name)).toBe(true);
	});

	// A token-free .npmrc is legitimate registry config, not refused by name (R469).
	it.each(['.npmrc', '.env.example', '.env.sample', '.ENV.TEMPLATE', 'apps/clock/.env.example', '.environment', '.envoy.yaml', 'environment.ts', 'src/env.ts', ''])('allows %j', (name) => {
		expect(isEnvFile(name)).toBe(false);
	});

	// The one table the agent's predicate, the Python SDK and the server are tested against too, so the copies
	// cannot drift: NTFS stream suffixes and 8.3 short names included (R464).
	const table = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../../testdata/contracts/env_file_cases.json'), 'utf8')) as { cases: Array<{ path: string; refused: boolean; credentials: boolean }> };

	it('reads the shared table', () => {
		expect(table.cases.length).toBeGreaterThan(50);
	});

	it.each(table.cases)('answers the shared table for $path', ({ path: name, refused, credentials }) => {
		expect(isEnvFile(name)).toBe(refused);
		expect(isCredentialsFile(name)).toBe(credentials);
	});
});

describe('envFileRefusal', () => {
	it.each(['apps/clock/.Dev.Vars ', '.netrc.', '.netrc'])('names %j a credentials file, never a .env file (R469)', (name) => {
		expect(envFileRefusal(name)).toBe(`${name} is a credentials file: uploads never include it. Remove it or add it to .gitignore. Credentials live in Agent Connections.`);
	});

	it('keeps the .env wording for the .env family', () => {
		expect(envFileRefusal('.env.local')).toMatch(/^\.env\.local is a \.env file: uploads never include \.env files\./);
	});
});

describe('packAppSource .env refusal', () => {
	const refusal = (name: string): string => `${name} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. Credentials live in Agent Connections; public build-time settings do not come from .env files; put them in the app's own source (a config module).`;

	it.each(['.env', '.env.local', '.env.production', 'prod.env', '.flaskenv', 'cfg/.env/x'])('refuses an app carrying %s, naming it', (name) => {
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		fs.mkdirSync(path.dirname(path.join(ws, 'apps', 'clock', name)), { recursive: true });
		fs.writeFileSync(path.join(ws, 'apps', 'clock', name), 'OPENAI_API_KEY=sk-secret');

		expect(() => packAppSource(ws, 'apps/clock')).toThrow(refusal(`apps/clock/${name}`));
		const verify = verifyAppSource(ws, 'apps/clock');
		expect(verify.ok).toBe(false);
		expect(verify.checks).toContainEqual({ id: 'env-files', ok: false, note: refusal(`apps/clock/${name}`) });
	});

	it('refuses a .env file an include entry carries', () => {
		writeApp('apps/clock', { id: 'clock', name: 'Clock', include: ['shared'] });
		fs.mkdirSync(path.join(ws, 'shared'));
		fs.writeFileSync(path.join(ws, 'shared', '.ENV'), 'SECRET=1');

		expect(() => packAppSource(ws, 'apps/clock')).toThrow(refusal('shared/.ENV'));
	});

	it('packs the secret-free template and a gitignored .env stays out without a refusal', () => {
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		fs.writeFileSync(path.join(ws, '.gitignore'), '.env\n.env.*\n!.env.example\n');
		fs.writeFileSync(path.join(ws, 'apps', 'clock', '.env.local'), 'OPENAI_API_KEY=sk-secret');
		fs.writeFileSync(path.join(ws, 'apps', 'clock', '.env.example'), 'OPENAI_API_KEY=');
		fs.writeFileSync(path.join(ws, 'apps', 'clock', 'environment.ts'), 'export {};');

		const packed = packAppSource(ws, 'apps/clock');

		// package.json, clock.rrapp, .env.example, environment.ts: never .env.local
		expect(packed.fileCount).toBe(4);
		expect(verifyAppSource(ws, 'apps/clock').checks.some((c) => c.id === 'env-files')).toBe(false);
	});
});

describe('packAppSource .npmrc content check', () => {
	// The one table of .npmrc contents the Python SDK's packer and the server's deploy door are tested against too,
	// so the copies cannot drift: quoted keys, Unicode whitespace, array keys, comments, environment references.
	const npmrcTable = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../../testdata/contracts/npmrc_content_cases.json'), 'utf8')) as { cases: Array<{ content: string; refused: boolean }> };
	const withToken = npmrcTable.cases.filter((c) => c.refused).map((c) => c.content);
	const withoutToken = npmrcTable.cases.filter((c) => !c.refused).map((c) => c.content);
	const refusal = (name: string): string => `${name} holds a registry credential (_authToken, _auth or _password): uploads never include one. Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.`;

	it('reads the shared .npmrc table', () => {
		expect(npmrcTable.cases.length).toBeGreaterThan(40);
		expect(withToken.length).toBeGreaterThan(0);
		expect(withoutToken.length).toBeGreaterThan(0);
	});

	it.each(npmrcTable.cases)('npmrcHoldsToken answers the shared table for $content', ({ content, refused }) => {
		expect(npmrcHoldsToken(new TextEncoder().encode(content))).toBe(refused);
	});

	it('npmrcHoldsToken reads a 4 MB line of comment markers in linear time', () => {
		const encode = (text: string): Uint8Array => new TextEncoder().encode(text);
		// The Python twins' two shapes and sizes, in bytes: markers only, and a credential behind them
		const shapes: Array<[(size: number) => Uint8Array, boolean]> = [
			[(size) => encode(';'.repeat(size)), false],
			[(size) => encode('x;'.repeat(size / 2) + '_authToken=npm_old'), true],
		];
		for (const [make, holds] of shapes) {
			expectLinearTime(npmrcHoldsToken, make(25_000), make(100_000));
			expect(npmrcHoldsToken(make(4_000_000))).toBe(holds);
		}
	});

	it.each<[string, boolean]>([
		['.npmrc', true],
		['apps/clock/.NPMRC. ', true],
		['NPMRC~1', true],
		['npmrc', false],
		['.npmrc.bak', false],
		['NPMRC~1.TXT', false],
	])('isNpmrcFile(%j) is %s', (name, expected) => {
		expect(isNpmrcFile(name)).toBe(expected);
	});

	it.each(withToken)('refuses an app whose .npmrc holds %j, naming it', (content) => {
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		fs.writeFileSync(path.join(ws, 'apps', 'clock', '.npmrc'), content);

		expect(() => packAppSource(ws, 'apps/clock')).toThrow(refusal('apps/clock/.npmrc'));
		const verify = verifyAppSource(ws, 'apps/clock');
		expect(verify.ok).toBe(false);
		expect(verify.checks).toContainEqual({ id: 'env-files', ok: false, note: refusal('apps/clock/.npmrc') });
	});

	it.each(withoutToken)('packs an .npmrc holding %j', (content) => {
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		fs.writeFileSync(path.join(ws, 'apps', 'clock', '.npmrc'), content);

		// package.json, clock.rrapp, .npmrc
		expect(packAppSource(ws, 'apps/clock').fileCount).toBe(3);
		expect(verifyAppSource(ws, 'apps/clock').checks.some((c) => c.id === 'env-files')).toBe(false);
	});
});

/**
 * Whether this process can create a FILE symlink, settled once, here, at collection time.
 *
 * On Windows a file or directory SYMLINK needs SeCreateSymbolicLinkPrivilege, which a test process
 * usually does not hold; a JUNCTION needs no privilege, but a junction is a directory and cannot
 * stand in for a linked file. So the file-link case is genuinely unrunnable on an ordinary Windows
 * checkout -- and the honest way to say that is a SKIP carrying its reason, which appears in the
 * summary, rather than a case that returns early and is counted among the passes.
 *
 * Deciding it here rather than inside the case is what makes the skip visible: jest can skip a
 * case it has not started, but a case already running can only pass or fail.
 */
const FILE_SYMLINK_AVAILABLE = ((): boolean => {
	const probe = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-symlink-probe-'));
	try {
		const target = path.join(probe, 'target');
		fs.writeFileSync(target, 'probe');
		fs.symlinkSync(target, path.join(probe, 'link'), 'file');
		return true;
	} catch {
		return false;
	} finally {
		fs.rmSync(probe, { recursive: true, force: true });
	}
})();

/** `it`, or `it.skip` with the reason in the title so the summary says why it did not run. */
const fileLinkCase = FILE_SYMLINK_AVAILABLE
	? { run: it, why: '' }
	: {
			run: it.skip,
			why: ' [SKIPPED: creating a file symlink needs SeCreateSymbolicLinkPrivilege, which this process does not hold]',
		};

/**
 * Points `where` at `target`, or FAILS the case.
 *
 * Never a silent `return false`: the first version of these cases did `if (!link(...)) return;`,
 * so a case that could not create its link finished immediately and was counted as **passed**
 * -- worse than a skip, which at least appears in the summary. A case that cannot set up its
 * own subject must say so.
 *
 * A directory is linked with a JUNCTION, which needs no privilege; a file symlink does, and
 * whether this process holds it is settled once, at collection time, by FILE_SYMLINK_AVAILABLE
 * below -- so the only way to reach this throw is a link that was expected to work.
 */
const link = (target: string, where: string): void => {
	const kind = fs.statSync(target).isDirectory() ? 'junction' : 'file';
	try {
		fs.symlinkSync(target, where, kind);
	} catch (err) {
		throw new Error(`the case could not create its ${kind} at ${where}: ${err instanceof Error ? err.message : String(err)}`);
	}
};

describe('packAppSource containment', () => {
	const SECRET = 'ssh-rsa AAAA-not-yours';

	/**
	 * A folder of this case's own, outside the workspace, holding a stand-in secret.
	 *
	 * Its own folder, created fresh and removed afterwards. The first version wrote the secret
	 * into `<tmpdir>/outside`, one path shared by every jest worker, every other checkout on the
	 * machine and every run -- so parallel cases fought over it and a private key look-alike was
	 * left lying in the system temp directory when they were done.
	 */
	const outsideDirs: string[] = [];
	const secretOutside = (): string => {
		const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-outside-'));
		outsideDirs.push(outside);
		fs.writeFileSync(path.join(outside, 'id_rsa'), SECRET);
		return outside;
	};

	afterEach(() => {
		// Removed whatever the case did, so a failure cannot leave the stand-in secret behind
		for (const dir of outsideDirs.splice(0)) {
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});

	/**
	 * Every entry's DECOMPRESSED content, joined.
	 *
	 * The archive is deflated, so the plaintext of a packed file is not in `packed.data` at all:
	 * searching those bytes answered "secret not found" for an archive that carried the secret,
	 * and the control assertion is what caught it. Reading the entries back with the same library
	 * that wrote them asks the only question worth asking -- what a recipient of this zip can
	 * actually read out of it.
	 */
	const packedText = (packed: { data: Uint8Array }): string =>
		new AdmZip(Buffer.from(packed.data))
			.getEntries()
			.filter((entry) => !entry.isDirectory)
			.map((entry) => entry.getData().toString('utf8'))
			.join('\n');

	it('refuses an include entry that leads outside the workspace', () => {
		const outside = secretOutside();
		writeApp('apps/clock', { id: 'clock', name: 'Clock', include: ['data'] });
		link(outside, path.join(ws, 'data'));

		// The entry text is a plain relative path, which says nothing about where it leads
		expect(() => packAppSource(ws, 'apps/clock')).toThrow(/leads outside the workspace/);
		expect(verifyAppSource(ws, 'apps/clock').ok).toBe(false);
	});

	fileLinkCase.run(`packs no byte of a file inside the app that links outside${fileLinkCase.why}`, () => {
		const outside = secretOutside();
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		link(path.join(outside, 'id_rsa'), path.join(ws, 'apps', 'clock', 'key.txt'));

		const packed = packAppSource(ws, 'apps/clock');

		// Asserted on what the archive CARRIES, not on a file list
		expect(packedText(packed)).not.toContain(SECRET);

		// The control: the same search on an archive that really does carry those bytes. Without
		// it this test would pass for any reason at all, a search that cannot search included --
		// and that is exactly what happened when the search read the compressed bytes.
		fs.writeFileSync(path.join(ws, 'apps', 'clock', 'carried.txt'), SECRET);
		expect(packedText(packAppSource(ws, 'apps/clock'))).toContain(SECRET);
	});

	it('names a path left out once, even when two pack roots reach it', () => {
		// An `include` under the app folder makes two roots whose walks both meet the same link.
		// Each walk skips it, so without deduplication the one path is announced twice and
		// verify counts two -- a report that invents a second problem is as misleading as one
		// that hides the first.
		const outside = secretOutside();
		writeApp('apps/clock', { id: 'clock', name: 'Clock', include: ['apps/clock/src'] });
		fs.mkdirSync(path.join(ws, 'apps', 'clock', 'src'), { recursive: true });
		fs.writeFileSync(path.join(ws, 'apps', 'clock', 'src', 'a.txt'), 'a');
		link(outside, path.join(ws, 'apps', 'clock', 'src', 'shared'));

		const progress: string[] = [];
		packAppSource(ws, 'apps/clock', (line) => progress.push(line));

		expect(progress.filter((line) => line.startsWith('left out'))).toEqual(['left out "apps/clock/src/shared" - it resolves outside the workspace']);
		const note = verifyAppSource(ws, 'apps/clock').checks.find((check) => check.id === 'left-out');
		expect(note?.note).toContain('1 path(s) left out');
	});

	it('packs no byte of an app folder that is itself a link out of the workspace', () => {
		// The one case the walk's own link handling cannot reach. That handling resolves links it
		// meets WHILE walking; this link IS the root the walk starts at, so it is never an entry
		// anyone looks at, and every byte under it was packed with verify calling the app ready
		// to deploy. It is also why the containment check is asked of each root and not only of
		// what a walk runs into.
		const outside = secretOutside();
		const realApp = path.join(outside, 'clock');
		fs.mkdirSync(realApp, { recursive: true });
		fs.writeFileSync(path.join(realApp, 'package.json'), `${JSON.stringify({ name: 'x', appManifest: { id: 'clock', name: 'Clock' } }, null, '\t')}\n`);
		fs.writeFileSync(path.join(realApp, 'clock.rrapp'), '{}\n');
		fs.writeFileSync(path.join(realApp, 'id_rsa'), SECRET);

		fs.mkdirSync(path.join(ws, 'apps'), { recursive: true });
		link(realApp, path.join(ws, 'apps', 'clock'));

		// Refused by name: a root that leads outside is an error, not an empty folder
		expect(() => packAppSource(ws, 'apps/clock')).toThrow(/leads outside the workspace/);

		// And verify must not call it ready to deploy -- "verify said ready" was the defect
		expect(verifyAppSource(ws, 'apps/clock').ok).toBe(false);

		// The control. A refusal packs nothing, and so does a pack that has stopped working:
		// without this, the case would pass if packAppSource threw for any reason at all.
		writeApp('apps/real', { id: 'real', name: 'Real' });
		fs.writeFileSync(path.join(ws, 'apps', 'real', 'id_rsa'), SECRET);
		expect(packedText(packAppSource(ws, 'apps/real'))).toContain(SECRET);
	});

	it('packs no byte of a directory inside the app that links outside', () => {
		const outside = secretOutside();
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		link(outside, path.join(ws, 'apps', 'clock', 'shared'));

		const packed = packAppSource(ws, 'apps/clock');

		expect(packedText(packed)).not.toContain(SECRET);

		// The control, as above
		fs.writeFileSync(path.join(ws, 'apps', 'clock', 'carried.txt'), SECRET);
		expect(packedText(packAppSource(ws, 'apps/clock'))).toContain(SECRET);
	});

	it('says which paths it left out, and still packs', () => {
		// Leaving them out silently is the part that bites: on Windows an app with a junction to a
		// shared folder used to pack it and now ships without it, with verify still saying ready,
		// so the first sign is a server build failing on files nobody mentioned.
		const outside = secretOutside();
		writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		link(outside, path.join(ws, 'apps', 'clock', 'shared'));

		const progress: string[] = [];
		const packed = packAppSource(ws, 'apps/clock', (line) => progress.push(line));

		// The pack SUCCEEDS -- this is a report, not a refusal
		expect(packed.fileCount).toBeGreaterThan(0);
		expect(progress).toContain('left out "apps/clock/shared" - it resolves outside the workspace');

		// ...and verify says so too, without failing the app
		const report = verifyAppSource(ws, 'apps/clock');
		const note = report.checks.find((check) => check.id === 'left-out');
		expect(note).toBeDefined();
		expect(note?.ok).toBe(true);
		expect(note?.note).toContain('apps/clock/shared');
		expect(report.ok).toBe(true);

		// The control: an app with nothing left out gets no such line and no such check
		writeApp('apps/plain', { id: 'plain', name: 'Plain' });
		const quiet: string[] = [];
		packAppSource(ws, 'apps/plain', (line) => quiet.push(line));
		expect(quiet.filter((line) => line.startsWith('left out'))).toEqual([]);
		expect(verifyAppSource(ws, 'apps/plain').checks.find((check) => check.id === 'left-out')).toBeUndefined();
	});
});
describe('scanAppMarkers', () => {
	it('keeps the shallowest binding per app id and skips non-apps', async () => {
		const shallow = writeApp('apps/clock', { id: 'acme.clock', name: 'Clock' });
		writeApp('vendor/copy/apps/clock', { id: 'acme.clock', name: 'Copy' });
		const notApp = path.join(ws, 'misc');
		fs.mkdirSync(notApp);
		fs.writeFileSync(path.join(notApp, 'stray.rrapp'), '{}');
		fs.writeFileSync(path.join(notApp, 'package.json'), '{"name":"plain"}');

		const markers = [path.join(ws, 'vendor/copy/apps/clock/clock.rrapp'), path.join(notApp, 'stray.rrapp'), path.join(shallow, 'clock.rrapp')];
		const apps = await scanAppMarkers(markers);

		expect(apps).toHaveLength(1);
		// The manifest's prefix is ignored: the scanner reads the slug
		expect(apps[0]).toMatchObject({ id: 'clock', name: 'Clock', folder: shallow });
		expect(apps[0]).not.toHaveProperty('moduleId');
	});
});

describe('manifest', () => {
	it('ensureProjectId adopts a legacy marker guid, then keeps it', () => {
		const folder = writeApp('apps/clock', { id: 'acme.clock' }, { marker: false });
		fs.writeFileSync(path.join(folder, 'clock.rrapp'), JSON.stringify({ id: 'acme.clock', projectId: 'legacy-guid' }));

		expect(ensureProjectId(folder)).toBe('legacy-guid');
		expect(ensureProjectId(folder)).toBe('legacy-guid');
		expect(read('apps/clock/package.json')).toContain('\t"appManifest"');
	});

	it('readProjectIdAt forwards the manifest id, else a legacy marker guid, and never writes', () => {
		writeApp('apps/clock', { id: 'acme.clock', projectId: 'manifest-guid' });
		expect(readProjectIdAt(ws, 'apps/clock')).toBe('manifest-guid');

		const legacy = writeApp('apps/timer', { id: 'acme.timer' }, { marker: false });
		fs.writeFileSync(path.join(legacy, 'timer.rrapp'), JSON.stringify({ id: 'acme.timer', projectId: 'legacy-guid' }));
		const before = read('apps/timer/package.json');
		expect(readProjectIdAt(ws, legacy)).toBe('legacy-guid');
		expect(read('apps/timer/package.json')).toBe(before);

		writeApp('apps/bare', { id: 'acme.bare' });
		const bare = read('apps/bare/package.json');
		expect(readProjectIdAt(ws, 'apps/bare')).toBeNull();
		expect(read('apps/bare/package.json')).toBe(bare);
	});

	it('ensureProjectId refuses a folder that is not an app', () => {
		const folder = path.join(ws, 'plain');
		fs.mkdirSync(folder);
		fs.writeFileSync(path.join(folder, 'package.json'), '{}');

		expect(() => ensureProjectId(folder)).toThrow(/Not an app project/);
	});

	it('saveAppListing drops emptied keys and round-trips through readAppListing', () => {
		const folder = writeApp('apps/clock', { id: 'acme.clock', icon: 'icon.svg', billing: { plans: [{ id: 'p' }] } });

		saveAppListing(folder, { mode: 'free', name: 'Clock', description: 'Tells time', plans: [], icon: '', typecheck: false });

		const pkg = JSON.parse(read('apps/clock/package.json'));
		expect(pkg.appManifest.icon).toBeUndefined();
		expect(pkg.appManifest.billing).toBeUndefined();
		expect(pkg.appManifest.typecheck).toBe(false);
		expect(readAppListing(folder)).toMatchObject({ name: 'Clock', description: 'Tells time', typecheck: false });
	});
});

describe('preflightApp', () => {
	it('fails a declared-but-missing icon and passes a resolving include', async () => {
		fs.mkdirSync(path.join(ws, 'shared'));
		const folder = writeApp('apps/clock', { id: 'acme.clock', name: 'Clock', icon: 'missing.svg', include: ['shared'], description: 'Tells time' });

		const checks = await preflightApp(folder, ws);
		const byId = Object.fromEntries(checks.map((c) => [c.id, c]));

		expect(byId.icon.state).toBe('fail');
		expect(byId.include.state).toBe('pass');
		expect(byId.readme.state).toBe('warn');
		expect(byId.desc).toMatchObject({ state: 'pass', tier: 'store' });
	});

	it('reports a missing include when no workspace is known', async () => {
		const folder = writeApp('apps/clock', { id: 'acme.clock', include: ['shared'] });

		const include = (await preflightApp(folder)).find((c) => c.id === 'include');

		expect(include?.state).toBe('fail');
	});

	it('fails an include that exists but leads outside the workspace', async () => {
		// Checking only existence had this say "1 path resolves" for an entry that verify and pack
		// both refuse, so the App Builder gave a go-ahead for a deploy that could not succeed.
		// Confident and wrong in the direction of go-ahead is the worst shape a preflight can take.
		const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-preflight-outside-'));
		try {
			fs.writeFileSync(path.join(outside, 'id_rsa'), 'ssh-rsa AAAA-not-yours');
			const folder = writeApp('apps/clock', { id: 'acme.clock', include: ['shared'] });
			link(outside, path.join(ws, 'shared'));

			const include = (await preflightApp(folder, ws)).find((c) => c.id === 'include');

			expect(include?.state).toBe('fail');
			expect(include?.note).toContain('Leads outside the workspace');

			// The control: an include that really is inside still passes, or "fail" would mean nothing
			fs.mkdirSync(path.join(ws, 'inside'), { recursive: true });
			fs.writeFileSync(path.join(ws, 'inside', 'a.txt'), 'a');
			const ok = writeApp('apps/other', { id: 'acme.other', include: ['inside'] });
			expect((await preflightApp(ok, ws)).find((c) => c.id === 'include')?.state).toBe('pass');
		} finally {
			fs.rmSync(outside, { recursive: true, force: true });
		}
	});

	it('fails an include the pack would call unusable, rather than passing it', async () => {
		// The regression this is here to stop: normalizing separators WITHOUT the validation that
		// travels with them. An entry of a single separator normalizes to nothing, and both of the
		// checks below then asked about the workspace root -- which exists and is contained -- so
		// preflight said "1 path resolves" for an entry the pack refuses as empty. Preflight now
		// reads the entry with the same function the pack reads it with.
		const folder = writeApp('apps/clock', { id: 'acme.clock', include: ['/'] });

		const include = (await preflightApp(folder, ws)).find((c) => c.id === 'include');

		expect(include?.state).toBe('fail');
		expect(include?.note).toContain('empty entry');

		// The same for the other shapes the pack rejects outright
		const dotted = writeApp('apps/other', { id: 'acme.other', include: ['../outside'] });
		const note = (await preflightApp(dotted, ws)).find((c) => c.id === 'include');
		expect(note?.state).toBe('fail');
		expect(note?.note).toContain('plain workspace-relative path');
	});

	it('requires plans for a paid listing at the store tier', async () => {
		const folder = writeApp('apps/clock', { id: 'acme.clock', mode: 'subscription' });

		const pricing = (await preflightApp(folder, ws)).find((c) => c.id === 'pricing');

		expect(pricing).toMatchObject({ state: 'fail', tier: 'store' });
	});

	it('returns one manifest failure for a non-app folder', async () => {
		const folder = path.join(ws, 'plain');
		fs.mkdirSync(folder);

		expect(await preflightApp(folder, ws)).toEqual([expect.objectContaining({ id: 'manifest', state: 'fail' })]);
	});
});

describe('a declared icon or readme is a file inside the app folder', () => {
	/** Verify an app whose manifest declares that path, and return the icon or readme check. */
	const assetCheck = (key: 'icon' | 'readme', declared: string) => {
		writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: declared });
		return verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;
	};

	it.each(['icon', 'readme'] as const)('refuses a %s one step outside the app folder', (key) => {
		// It exists, and the pack leaves it behind: the app would be published without the asset
		// its manifest promises, which is the one failure a verify is there to prevent.
		fs.mkdirSync(path.join(ws, 'apps'), { recursive: true });
		fs.writeFileSync(path.join(ws, 'apps', 'outside.png'), 'x');

		const check = assetCheck(key, '../outside.png');

		expect(check.ok).toBe(false);
		// Refused one step earlier than it used to be, and so with a sharper reason: the `..` is
		// refused as the SERVER refuses it, before the path is resolved, rather than by the
		// containment check afterwards. The refusal itself is what this case is for, and is unchanged
		expect(check.note).toBe(
			`${key} "../outside.png" has a ".." segment, which the server refuses, so the asset would be dropped`
		);
	});

	it.each(['icon', 'readme'] as const)('refuses an absolute %s path', (key) => {
		// path.join discards the folder when the second part is absolute, so the check asked about
		// a file on the developer's machine and passed wherever that file happened to exist.
		const elsewhere = path.join(ws, 'elsewhere.png');
		fs.writeFileSync(elsewhere, 'x');

		const check = assetCheck(key, elsewhere);

		expect(check.ok).toBe(false);
		// Also refused before resolution now: the server refuses an absolute declaration wherever
		// it points, so pointing outside the folder is no longer the part that matters
		expect(check.note).toContain('is an absolute path');
	});

	it.each(['icon', 'readme'] as const)('refuses a folder as the %s', (key) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'src' });
		fs.mkdirSync(path.join(folder, 'src'), { recursive: true });

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toBe(`${key} "src" is a folder, not a file`);
	});

	it.each(['icon.png', './icon.png', 'assets/icon.png'])('takes %s, a file inside the folder', (declared) => {
		// The control: the three refusals above must not have narrowed what an asset may be.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', icon: declared });
		const target = path.join(folder, ...declared.replace(/^\.\//, '').split('/'));
		fs.mkdirSync(path.dirname(target), { recursive: true });
		fs.writeFileSync(target, 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'icon')!;

		expect(check.ok).toBe(true);
		expect(check.note).toBe(`icon "${declared}" exists`);
	});

	it('still says a missing asset is missing', () => {
		const check = assetCheck('icon', 'icon.png');

		expect(check.ok).toBe(false);
		expect(check.note).toBe('icon "icon.png" does not exist in the app folder');
	});
});


describe('a declaration the server will not carry', () => {
	// The pack carries the declaration as the manifest wrote it, and the server validates it again
	// (`_safe_asset_rel`), skipping an asset it refuses without a word. Resolving before asking hid
	// two shapes: a traversal that collapses onto a real file, and an absolute path pointing inside
	// the app folder, which resolves to itself.

	it.each(['icon', 'readme'] as const)('refuses a %s whose traversal collapses onto a real file', (key) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'missing/../icon.png' });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toBe(
			`${key} "missing/../icon.png" has a ".." segment, which the server refuses, so the asset would be dropped`
		);
	});

	it.each(['icon', 'readme'] as const)('refuses an absolute %s path pointing inside the app folder', (key) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock' });
		const asset = path.join(folder, 'icon.png');
		fs.writeFileSync(asset, 'x');
		// Written after the folder exists, so the declaration is the app's own real file
		writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: asset });

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toContain('is an absolute path');
	});

	it.each(['icon', 'readme'] as const)('refuses a %s whose name the server cannot spell', (key) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'icon#1.png' });
		fs.writeFileSync(path.join(folder, 'icon#1.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toContain('uses a character the server refuses');
	});

	it.each(['icon.png', './icon.png', 'assets/icon.png'])('still passes the ordinary path %s', (declared) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', icon: declared });
		const target = path.join(folder, ...declared.replace(/^\.\//, '').split('/'));
		fs.mkdirSync(path.dirname(target), { recursive: true });
		fs.writeFileSync(target, 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'icon')!;

		expect(check.ok).toBe(true);
	});
});


describe('verify tests the name the server will look for', () => {
	// The server strips the declaration before it looks anything up (`_safe_asset_rel`), so a name
	// with surrounding spaces is read without them. Resolving the manifest's own text answered about
	// a file the server never reads.

	it.each(['icon', 'readme'] as const)('refuses a %s whose spaces make the server read another name', (key) => {
		// A LEADING space, to say the same thing on both runtimes: Windows drops a TRAILING space when
		// CPython creates the file (Node keeps it), so a trailing-space case cannot be built in the
		// Python twin and would fail there for the filesystem rather than for the behaviour.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: ' icon.png' });
		// The file the manifest literally names, and NOT the one the server will read
		fs.writeFileSync(path.join(folder, ' icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toContain('the server reads the path as "icon.png"');
	});

	it.each(['icon', 'readme'] as const)('accepts a %s whose stripped name is the real file', (key) => {
		// The spaces are the typo and the file is the real one: the server finds it, so verify must
		// agree rather than refuse on the manifest's whitespace.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: ' icon.png ' });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(true);
	});

	it.each(['./icon.png', 'assets/./icon.png'])('drops the segments the server drops, for %s', (declared) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', icon: declared });
		const target = path.join(folder, ...declared.split('/').filter((p) => p !== '' && p !== '.'));
		fs.mkdirSync(path.dirname(target), { recursive: true });
		fs.writeFileSync(target, 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'icon')!;

		expect(check.ok).toBe(true);
	});
});


describe('a declared asset is one of the files the pack will carry', () => {
	// Existence inside the app folder is not the same question as "the pack selects it". The pack
	// applies the baseline excludes and the workspace's .gitignore files, so a declared icon can
	// exist, be inside the folder, be spelled exactly as the server reads it -- and still never
	// reach the zip. Verify passed every one of those and the asset was dropped at publish without
	// a word, which is the failure the asset checks exist to prevent.

	it.each(['icon', 'readme'] as const)('refuses a %s an ignore rule excludes from the pack', (key) => {
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'icon.png' });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');
		fs.writeFileSync(path.join(folder, '.gitignore'), 'icon.png\n');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toContain('exists but the pack leaves it out');
		expect(check.note).toContain('apps/clock/icon.png');
	});

	it.each(['icon', 'readme'] as const)('refuses a %s under a baseline exclude no negation can re-include', (key) => {
		// `dist/` is a hard floor in the packer, so this one cannot be rescued by a `!` line: the
		// asset is unpackable by the pack's own rules rather than by a rule the developer wrote.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'dist/icon.png' });
		fs.mkdirSync(path.join(folder, 'dist'), { recursive: true });
		fs.writeFileSync(path.join(folder, 'dist', 'icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toContain('exists but the pack leaves it out');
	});

	it.each(['icon', 'readme'] as const)('reads an include entry with a doubled slash as the clean path, for a %s', (key) => {
		// The validator accepted `apps//clock/...` and the explicit-file branch used the entry's own
		// TEXT as the zip name, so the zip carried the doubled slash while the asset check compared
		// the clean path: an asset reported missing from an app that deploys correctly.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'dist/icon.png', include: ['apps//clock/dist/icon.png'] });
		fs.mkdirSync(path.join(folder, 'dist'), { recursive: true });
		fs.writeFileSync(path.join(folder, 'dist', 'icon.png'), 'x');

		const names = new AdmZip(Buffer.from(packAppSource(ws, 'apps/clock').data)).getEntries().map((entry) => entry.entryName);
		expect(names).toContain('apps/clock/dist/icon.png');
		expect(names.filter((name) => name.includes('//'))).toEqual([]);

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;
		expect(check.ok).toBe(true);
	});

	it('still refuses an include entry that is only slashes, or absolute', () => {
		// Dropping the empty segments must not turn an unusable entry into a usable one: `//` holds
		// no segment and `/apps/clock` is absolute, which is why they are dropped AFTER those checks.
		writeApp('apps/clock', { id: 'clock', name: 'Clock', include: ['//'] });
		expect(verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'include')!.note).toContain('empty entry');
		writeApp('apps/clock', { id: 'clock', name: 'Clock', include: ['/apps/clock'] });
		expect(verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'include')!.note).toContain('plain workspace-relative path');
	});

	it.each([32768, 200000])('verifies a declaration with %i interior spaces without rescanning it', (run) => {
		// The strip set used to be a regex whose trailing alternative had no start anchor, so it was
		// retried from every interior space: the review measured 2 s at 32,768. The endpoint scan
		// reads each end once. The bound is 1 s, which the scan beats by orders of magnitude and the
		// regex missed at the smaller size alone.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', icon: `  a${' '.repeat(run)}b  ` });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const began = Date.now();
		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'icon')!;
		const took = Date.now() - began;

		// The declared name is not a file, which is not what this case is about: the time is
		expect(check.ok).toBe(false);
		expect(check.note).toContain('does not exist in the app folder');
		expect(took).toBeLessThan(1000);
	});

	it.each(['icon', 'readme'] as const)('still passes a %s an include entry brings into the pack', (key) => {
		// A named pack root wins over a rule that would exclude it, so the pack carries
		// apps/clock/assets/icon.png even though the app folder's own walk drops it. Asking the app
		// root alone called such an asset omitted and failed a verify that should pass.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'assets/icon.png', include: ['apps/clock/assets'] });
		fs.mkdirSync(path.join(folder, 'assets'), { recursive: true });
		fs.writeFileSync(path.join(folder, 'assets', 'icon.png'), 'x');
		fs.writeFileSync(path.join(folder, '.gitignore'), 'assets/\n');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(true);
		expect(check.note).toBe(`${key} "assets/icon.png" exists`);
	});

	it.each(['icon', 'readme'] as const)('says nothing about selection for a %s when the include entries cannot be read', (key) => {
		// The guard on the line above: reading the include entries can throw (a typo, an entry
		// outside the workspace), and the asset check must not turn that into "the pack leaves your
		// icon out", which names the wrong file and the wrong problem. The include check carries it.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'icon.png', include: ['apps/clock/nope'] });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const report = verifyAppSource(ws, 'apps/clock');
		const asset = report.checks.find((c) => c.id === key)!;
		const include = report.checks.find((c) => c.id === 'include')!;

		expect(asset.ok).toBe(true);
		expect(asset.note).not.toContain('leaves it out');
		expect(include.ok).toBe(false);
		expect(include.note).toContain('does not exist in the workspace');
	});

	it.each(['icon', 'readme'] as const)('still passes a %s the pack does carry', (key) => {
		// The control for the two above: the same app, the same declaration, no ignore rule. The
		// note is the unchanged one, so the selection test cannot pass by refusing everything.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: 'icon.png' });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(true);
		expect(check.note).toBe(`${key} "icon.png" exists`);
	});
});


describe('a declared asset is stripped the way the server strips it', () => {
	// The server normalizes with python's `str.strip()` (`_safe_asset_rel`), and JavaScript's
	// `trim()` is not the same set of characters. Two code points decide it, and they disagree in
	// opposite directions, so one test each way is the only honest pinning:
	//   U+FEFF  is JS whitespace and is NOT python whitespace
	//   U+001C  is python whitespace and is NOT JS whitespace
	// `\s` in a regex is no fix: it carries U+FEFF too. The Python client already matches the
	// server, so both cases are green there before and after -- the divergence is this SDK's.

	it.each(['icon', 'readme'] as const)('refuses a %s carrying a byte-order mark, as the server does', (key) => {
		// trim() removed the BOM, so verify looked up `icon.png`, found it and passed. The server
		// keeps the BOM, fails its own character rule and skips the asset: the app publishes
		// without the icon its manifest promises, which is the failure the character check is for.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: '\uFEFFicon.png' });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(false);
		expect(check.note).toContain('uses a character the server refuses');
	});

	it.each(['icon', 'readme'] as const)('accepts a %s carrying a file separator, as the server does', (key) => {
		// The other direction: U+001C is whitespace to python, so the server strips it and reads
		// `icon.png`. trim() leaves it in place, the character rule then refuses it, and verify
		// refused an asset the server carries without complaint.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', [key]: '\u001Cicon.png' });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === key)!;

		expect(check.ok).toBe(true);
		expect(check.note).toBe(`${key} "\u001Cicon.png" exists`);
	});
});
