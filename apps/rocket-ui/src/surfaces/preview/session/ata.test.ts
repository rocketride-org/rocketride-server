// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';
import type { RocketRideClient } from 'shell';
import type { TypescriptSetupHandle } from 'shared/components/monaco';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import type { Workspace } from '../../workspace/vfs/workspace';
import { createAtaEngine } from './ata';
import { isExactVersion, isValidPackageName, linkResolvedDependencies, relinkDependencies, resolveDependencies } from './deps';
import { projectListing, runListingPreflight } from 'shared/tools/appdev';
import { appPackIO, packAppSource } from './pack';

/** Type files in the fake `heavy` package, more than one session may fetch. */
const HEAVY_FILES = 3000;

/** The npm package a jsDelivr URL names. */
function packageOf(url: string): string {
	return /\/npm\/((?:@[^/@]+\/)?[^/@]+)/.exec(url)?.[1] ?? url;
}

/**
 * Stands in for jsDelivr: every package resolves to 1.0.0 and ships one
 * index.d.ts, except `heavy`, which ships HEAVY_FILES of them.
 */
function fakeJsdelivr(t: TestContext): string[] {
	const requests: string[] = [];
	t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
		const url = String(input);
		requests.push(url);
		const name = packageOf(url);
		if (url.includes('/resolve/npm/')) return Response.json({ version: '1.0.0' });
		if (url.endsWith('/flat')) {
			const count = name === 'heavy' ? HEAVY_FILES : 1;
			return Response.json({ default: '/index.js', files: Array.from({ length: count }, (_, i) => ({ name: i === 0 ? '/index.d.ts' : `/f${i}.d.ts` })) });
		}
		return new Response(url.endsWith('/package.json') ? '{}' : 'export declare const value: number;\n');
	});
	return requests;
}

/** Opens an engine on one source file and resolves once its requests stop. */
async function acquire(source: string, requests: readonly string[]): Promise<{ libs: string[]; problems: string[] }> {
	const libs: string[] = [];
	const problems: string[] = [];
	const handle: TypescriptSetupHandle = {
		addExtraLib: (_content, path) => {
			libs.push(path);
			return { dispose: () => {} };
		},
		dispose: () => {},
	};
	const engine = createAtaEngine(handle, (message) => problems.push(message));
	engine.enqueue('app.tsx', () => source);
	for (let seen = 0; requests.length === 0 || requests.length !== seen; ) {
		seen = requests.length;
		await delay(200);
	}
	engine.dispose();
	return { libs, problems };
}

test('downloads types only for packages the platform does not provide', { timeout: 20_000 }, async (t) => {
	const requests = fakeJsdelivr(t);
	const source = ["import { PipeException } from 'rocketride';", "import { useApp } from 'shell';", "import React from 'react';", "import { createRoot } from 'react-dom/client';", "import leftPad from 'left-pad';"].join('\n');

	const { libs } = await acquire(source, requests);

	assert.deepEqual([...new Set(requests.map(packageOf))], ['left-pad']);
	assert.ok(libs.includes('file:///node_modules/left-pad/index.d.ts'), 'a third-party import still gets its types');
});

test('cancel drops a queued file before its pass runs, and stops a pass already fetching: nothing more is requested or registered for it, and the same file enqueued after is acquired in full', { timeout: 20_000 }, async (t) => {
	// step: jsDelivr stands in, and the file tree of `slow` is held back until the test lets it go
	const requests: string[] = [];
	let letGo: () => void = () => undefined;
	const held = new Promise<void>((resolve) => {
		letGo = resolve;
	});
	t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
		const url = String(input);
		requests.push(url);
		if (url.includes('/resolve/npm/')) return Response.json({ version: '1.0.0' });
		if (url.endsWith('/flat')) {
			if (packageOf(url) === 'slow') await held;
			return Response.json({ default: '/index.js', files: [{ name: '/index.d.ts' }] });
		}
		return new Response(url.endsWith('/package.json') ? '{}' : 'export declare const value: number;\n');
	});
	const libs: string[] = [];
	const handle: TypescriptSetupHandle = {
		addExtraLib: (_content, path) => {
			libs.push(path);
			return { dispose: () => {} };
		},
		dispose: () => {},
	};
	const engine = createAtaEngine(handle, () => undefined);
	const settle = async (): Promise<void> => {
		for (let seen = -1; requests.length !== seen; ) {
			seen = requests.length;
			await delay(300);
		}
	};

	// step: queued and cancelled before the debounced pass: it never runs
	engine.enqueue('queued.tsx', () => "import a from 'left-pad';");
	engine.cancel();
	await delay(1_500);
	assert.equal(requests.length, 0, 'nothing was requested');

	// step: a pass that is fetching when cancel comes requests nothing after it and registers nothing it receives
	engine.enqueue('app.tsx', () => "import s from 'slow';");
	while (!requests.some((url) => url.endsWith('/flat'))) await delay(50);
	engine.cancel();
	const atCancel = requests.length;
	letGo();
	await settle();
	assert.equal(requests.length, atCancel, 'nothing was requested after the cancel');
	assert.equal(libs.length, 0, 'nothing was registered');

	// step: enqueued after the cancel, the same file is acquired in full, the package the cancelled pass started included
	engine.enqueue('app.tsx', () => "import s from 'slow';");
	await delay(1_200);
	await settle();
	assert.ok(requests.length > atCancel, 'the new pass requested');
	assert.ok(libs.includes('file:///node_modules/slow/index.d.ts'), "the package's types were fetched and registered");
	engine.dispose();
});

test('stops a heavy package at 1,000 requests and reports it once', { timeout: 20_000 }, async (t) => {
	const requests = fakeJsdelivr(t);

	const { problems } = await acquire("import { thing } from 'heavy';", requests);

	assert.equal(requests.length, 1000);
	assert.equal(problems.length, 1);
	assert.match(problems[0], /^\[types\] /);
});

// =============================================================================
// THE DEPLOY PACK (pack.ts) — one test file per folder, so its cases live here
// =============================================================================

/**
 * A workspace whose view lists `entries` by folder and has nothing staged, and a client that serves every file it is
 * asked for. A file reads as its text in `texts`, else as `{}`; the view reads one of `unsaved` as an editor's unsaved text.
 */
function packWorkspace(entries: Record<string, Array<{ name: string; type: 'file' | 'dir' }>>, texts: Record<string, string> = {}, unsaved: Record<string, string> = {}): { ws: Workspace; client: RocketRideClient; listed: string[]; read: string[] } {
	const listed: string[] = [];
	const read: string[] = [];
	const view = {
		list: async (dir: string) => {
			listed.push(dir);
			return entries[dir] ?? [];
		},
		read: async (path: string) => unsaved[path] ?? texts[path] ?? '{}',
		stat: async (path: string) => {
			if (entries[path]) return 'dir';
			const cut = path.lastIndexOf('/');
			return entries[path.slice(0, cut)]?.find((entry) => entry.name === path.slice(cut + 1))?.type ?? null;
		},
		changedPaths: () => new Map(),
	};
	const client = {
		fsReadMany: async (paths: string[]) => {
			read.push(...paths);
			return paths.map((path) => ({ ok: true, data: new TextEncoder().encode(texts[path.replace(/^.*\.appdev\//, 'apps/')] ?? '{}') }));
		},
	};
	return { ws: { view, scope: { kind: 'user' }, scopeKey: '' } as unknown as Workspace, client: client as unknown as RocketRideClient, listed, read };
}

test('the deploy pack stops at a .env file in the app folder, naming it, before it reads anything; it packs a .env.example, and never walks the build trees', async () => {
	const app = (config: string[]) => ({
		'apps/x-ui': [
			{ name: 'package.json', type: 'file' as const },
			{ name: 'config', type: 'dir' as const },
			{ name: 'node_modules', type: 'dir' as const },
		],
		'apps/x-ui/config': config.map((name) => ({ name, type: 'file' as const })),
		'apps/x-ui/node_modules': [{ name: '.env', type: 'file' as const }],
	});

	const refused = packWorkspace(app(['.env.example', '.env.production']));
	await assert.rejects(packAppSource(refused.client, 'x-ui', refused.ws), {
		message: 'apps/x-ui/config/.env.production is a .env file: deploys never include .env files. Credentials live in Agent Connections; remove the file from the app folder.',
	});
	assert.deepEqual(refused.read, [], 'nothing was read');

	// step: a credentials file is named as one
	const netrc = packWorkspace(app(['.netrc']));
	await assert.rejects(packAppSource(netrc.client, 'x-ui', netrc.ws), {
		message: 'apps/x-ui/config/.netrc is a credentials file: uploads never include it. Credentials live in Agent Connections; remove the file from the app folder.',
	});
	assert.deepEqual(netrc.read, [], 'nothing was read');

	const packed = packWorkspace(app(['.env.example']), { 'apps/x-ui/package.json': JSON.stringify({ appManifest: { id: 'x', name: 'X' } }) });
	assert.ok((await packAppSource(packed.client, 'x-ui', packed.ws)).byteLength > 0, 'a template with no secrets packs');
	assert.equal(packed.read.length, 2, 'package.json and config/.env.example');
	assert.ok(!packed.listed.includes('apps/x-ui/node_modules'), 'the build trees are never walked');
});

test("Deploy checks the committed files it packs, not an editor's unsaved text", async () => {
	const entries = { 'apps/x-ui': [{ name: 'package.json', type: 'file' as const }, { name: '.npmrc', type: 'file' as const }] };
	const sound = JSON.stringify({ appManifest: { id: 'x', name: 'X' } });
	const token = '//registry.npmjs.org/:_authToken=abc';

	// step: the token was deleted in the editor and not saved, so the committed file still holds it
	const held = packWorkspace(entries, { 'apps/x-ui/package.json': sound, 'apps/x-ui/.npmrc': token }, { 'apps/x-ui/.npmrc': '' });
	await assert.rejects(packAppSource(held.client, 'x-ui', held.ws), /apps\/x-ui\/\.npmrc holds a registry credential/);

	// step: sound committed files deploy, whatever the editor holds
	const typing = packWorkspace(entries, { 'apps/x-ui/package.json': sound, 'apps/x-ui/.npmrc': '' }, { 'apps/x-ui/package.json': '{', 'apps/x-ui/.npmrc': token });
	assert.ok((await packAppSource(typing.client, 'x-ui', typing.ws)).byteLength > 0);
});

test('Deploy checks the icon in the files it packs, whatever the app folder holds by then', async () => {
	const file = (name: string) => ({ name, type: 'file' as const });
	const manifest = { 'apps/x-ui/package.json': JSON.stringify({ appManifest: { id: 'x', name: 'X', icon: './icon.svg' } }) };
	/** Packs an app whose folder changes once its files are being read. */
	const packWhile = (before: string[], after: string[]) => {
		const entries = { 'apps/x-ui': before.map(file) };
		const app = packWorkspace(entries, manifest);
		const read = app.client.fsReadMany.bind(app.client);
		app.client.fsReadMany = (paths) => {
			entries['apps/x-ui'] = after.map(file);
			return read(paths);
		};
		return packAppSource(app.client, 'x-ui', app.ws);
	};
	await assert.rejects(packWhile(['package.json'], ['package.json', 'icon.svg']), /icon\.svg exists but the deploy leaves it out/);
	assert.ok((await packWhile(['package.json', 'icon.svg'], ['package.json'])).byteLength > 0);
});

test('Requirements and Deploy agree: each fault is one failed row, and the same words refuse the deploy', async () => {
	const file = (name: string) => ({ name, type: 'file' as const });
	const dir = (name: string) => ({ name, type: 'dir' as const });
	/** Runs both over one app: a sound one, but for the manifest fields and the extra file given. */
	const both = async (fields: Record<string, unknown>, extra?: [name: string, text: string]) => {
		const manifest = { id: 'x', name: 'X', icon: './icon.svg', readme: './README.md', ...fields };
		const app = packWorkspace(
			{
				apps: [dir('x-ui'), file('icon.png')],
				'apps/x-ui': [file('package.json'), file('icon.svg'), file('README.md'), dir('src'), dir('node_modules'), ...(extra ? [file(extra[0])] : [])],
				'apps/x-ui/src': [file('App.tsx')],
				'apps/x-ui/node_modules': [file('README.md')],
				pipelines: [file('a.pipe')],
			},
			{ 'apps/x-ui/package.json': JSON.stringify({ appManifest: manifest }), ...(extra && { [`apps/x-ui/${extra[0]}`]: extra[1] }) }
		);
		const rows = await runListingPreflight(projectListing({ appManifest: manifest }), appPackIO(app.ws.view, 'x-ui'));
		const refused = await packAppSource(app.client, 'x-ui', app.ws).then(
			() => null,
			(err: Error) => err.message
		);
		return { failed: rows.filter((row) => row.state === 'fail' && row.tier === 'package'), rows, refused };
	};

	const faults: Array<[Record<string, unknown>, [string, string] | undefined, RegExp]> = [
		[{}, ['.env', 'SECRET=x'], /apps\/x-ui\/\.env is a \.env file/],
		[{}, ['.npmrc', '//registry.npmjs.org/:_authToken=abc'], /apps\/x-ui\/\.npmrc holds a registry credential/],
		[{ include: ['no-such-folder'] }, undefined, /Missing in the workspace: no-such-folder/],
		[{ include: ['../up'] }, undefined, /must be a plain workspace-relative path/],
		[{ icon: 'src' }, undefined, /src is a folder, not a file/],
		[{ icon: '../icon.png' }, undefined, /\.\.\/icon\.png has a "\.\." segment/],
		[{ icon: '/etc/hosts' }, undefined, /\/etc\/hosts is an absolute path/],
		[{ icon: 'gone.png' }, undefined, /gone\.png does not exist in the app folder/],
		[{ readme: 'node_modules/README.md' }, undefined, /node_modules\/README\.md exists but the deploy leaves it out/],
		[{ id: 'my app' }, undefined, /is not an app slug/],
	];
	for (const [fields, extra, reason] of faults) {
		const { failed, refused } = await both(fields, extra);
		assert.equal(failed.length, 1, String(reason));
		assert.match(failed[0]!.note!, reason);
		assert.ok(refused?.includes(failed[0]!.note!), `Deploy says it too: ${refused}`);
	}

	// step: sound apps pass both; an include entry that exists is said to be left out, as the pack leaves it out
	for (const [fields, extra] of [[{}, undefined], [{ icon: '', readme: '' }, undefined], [{}, ['.npmrc', 'registry=https://registry.npmjs.org/']]] as Array<[Record<string, unknown>, [string, string] | undefined]>) {
		const { failed, refused } = await both(fields, extra);
		assert.deepEqual([failed, refused], [[], null]);
	}
	const included = await both({ include: ['pipelines'] });
	assert.equal(included.refused, null);
	const row = included.rows.find((r) => r.id === 'include');
	assert.equal(row?.state, 'warn');
	assert.match(row!.note!, /packs only the app folder and leaves out pipelines/);
});

// =============================================================================
// DEPENDENCIES (deps.ts) — one test file per folder, so its cases live here
// =============================================================================

/** The esm.sh entry URL of left-pad at a version, as deps.ts forms it. */
const leftPadAt = (version: string): string => `https://esm.sh/left-pad@${version}?external=react,react-dom`;

/** Stands in for esm.sh: every range resolves to `version`, and every module is one line with no imports. */
function fakeEsm(t: TestContext, version = '1.3.0'): string[] {
	const requests: string[] = [];
	t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
		const url = String(input);
		requests.push(url);
		return url.endsWith('/package.json') ? Response.json({ version }) : new Response('export default 1;\n');
	});
	return requests;
}

/** A view holding one app's lock map; resolving reads it and writes nothing, so a write fails the test. */
function lockView(lock: Record<string, string>): { view: IWorkspaceFileSystem } {
	const view = {
		read: async () => JSON.stringify(lock),
		write: async () => assert.fail('resolving the dependencies writes nothing'),
	};
	return { view: view as unknown as IWorkspaceFileSystem };
}

test('a lock-map version that is not an exact semver version never reaches a URL: it is ignored with a log, the range resolves again, and the build records the entry URL it linked', async (t) => {
	const requests = fakeEsm(t);
	const logs = t.mock.method(console, 'log', () => undefined);
	const { view } = lockView({ 'left-pad': '1.0.0/../../evil.js?x=', 'left-pad#range': '^1' });

	const resolution = await resolveDependencies('x-ui', { dependencies: { 'left-pad': '^1' } }, view);
	const deps = await linkResolvedDependencies(resolution, 'x#1', {});
	assert.deepEqual(deps.problems, []);
	assert.deepEqual(requests, ['https://esm.sh/left-pad@%5E1/package.json', leftPadAt('1.3.0')], 'resolved again; the bad version was never fetched');
	assert.deepEqual([...deps.entries], [['left-pad', leftPadAt('1.3.0')]]);
	assert.ok(deps.resolve('left-pad')?.startsWith('blob:'), 'linked');
	assert.ok(
		logs.mock.calls.some((call) => String(call.arguments[0]).includes('not an exact version')),
		'the ignored value is logged'
	);
	assert.equal((JSON.parse(resolution.lockText ?? '{}') as Record<string, string>)['left-pad'], '1.3.0', 'the new lock map holds the resolved version again');

	// step: exact and inexact versions, valid and invalid package names
	assert.deepEqual(['1.2.3', '1.2.3-beta.1+build.5', '0.0.0-x'].map(isExactVersion), [true, true, true]);
	assert.deepEqual(['1.2', '^1.2.3', 'latest', '1.2.3/../x', '1.2.3?x', ' 1.2.3', 7].map(isExactVersion), [false, false, false, false, false, false, false]);
	assert.deepEqual(['left-pad', '@scope/pkg', 'a.b_c~d'].map(isValidPackageName), [true, true, true]);
	assert.deepEqual(['../evil', 'Left-Pad', '@scope/../x', 'a b', 'x?y', 'x'.repeat(215), ''].map(isValidPackageName), [false, false, false, false, false, false, false]);
});

test('a dependency whose name breaks npm naming rules is not resolved: a problem, and no request', async (t) => {
	const requests = fakeEsm(t);
	const deps = await resolveDependencies('x-ui', { dependencies: { '../evil': '1.0.0', 'Left-Pad': '1' } }, lockView({}).view);
	assert.deepEqual(deps.problems, ['../evil: not a valid npm package name, so it is not resolved.', 'Left-Pad: not a valid npm package name, so it is not resolved.']);
	assert.deepEqual(requests, []);
	assert.equal(deps.entries.size, 0);
});

test('a dependency whose declared range is longer than 256 characters is not resolved: a problem that says so, and no request; one of 256 resolves', async (t) => {
	const requests = fakeEsm(t);
	const long = `^1.0.0 ${'|| ^1.0.0 '.repeat(30)}`.slice(0, 257);
	const resolution = await resolveDependencies('x-ui', { dependencies: { 'left-pad': long } }, lockView({}).view);
	assert.deepEqual(resolution.problems, ['left-pad: its version range is longer than 256 characters, so it is not resolved. Declare a shorter range in package.json.']);
	assert.deepEqual(requests, [], 'nothing reached the registry');
	assert.equal(resolution.entries.size, 0);
	const fits = await resolveDependencies('x-ui', { dependencies: { 'left-pad': long.slice(0, 256) } }, lockView({}).view);
	assert.deepEqual([fits.problems, [...fits.entries.keys()], requests.length], [[], ['left-pad'], 1]);
});

test('a relinked approved build uses exactly the entry URLs it recorded, never the live lock map: a lock changed since changes nothing it fetches', async (t) => {
	const requests = fakeEsm(t, '2.0.0');
	// step: the approved build linked left-pad 1.3.0; the lock file has moved on to 2.0.0 since
	const recorded = new Map([['left-pad', leftPadAt('1.3.0')]]);
	const relinked = await relinkDependencies(recorded, 'x#2', {});
	assert.deepEqual(requests, [leftPadAt('1.3.0')], 'only the recorded URL was fetched; no range was resolved');
	assert.deepEqual([...relinked.entries], [...recorded]);
	assert.ok(relinked.resolve('left-pad')?.startsWith('blob:'));
	assert.deepEqual(relinked.problems, []);
});
