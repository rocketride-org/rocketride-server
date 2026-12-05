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
import type { Workspace } from '../../workspace/vfs/workspace';
import { createAtaEngine } from './ata';
import { packAppSource } from './pack';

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

/** A workspace whose view lists `entries` by folder and has nothing staged, and a client that serves every file it is asked for. */
function packWorkspace(entries: Record<string, Array<{ name: string; type: 'file' | 'dir' }>>): { ws: Workspace; client: RocketRideClient; listed: string[]; read: string[] } {
	const listed: string[] = [];
	const read: string[] = [];
	const view = {
		list: async (dir: string) => {
			listed.push(dir);
			return entries[dir] ?? [];
		},
		changedPaths: () => new Map(),
	};
	const client = {
		fsReadMany: async (paths: string[]) => {
			read.push(...paths);
			return paths.map(() => ({ ok: true, data: new TextEncoder().encode('{}') }));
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

	const packed = packWorkspace(app(['.env.example']));
	assert.ok((await packAppSource(packed.client, 'x-ui', packed.ws)).byteLength > 0, 'a template with no secrets packs');
	assert.equal(packed.read.length, 2, 'package.json and config/.env.example');
	assert.ok(!packed.listed.includes('apps/x-ui/node_modules'), 'the build trees are never walked');
});
