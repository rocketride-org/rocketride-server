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

// =============================================================================
// Staging against the server's real store path
// =============================================================================

/**
 * The StagingStore, through the REAL TypeScript client's fs calls (their
 * requests, `call()` and its CommandException), against the server's REAL
 * rrext_store handler with a real FileStore over the memory and the
 * filesystem backends. The handler runs in a Python process spoken to over
 * stdin/stdout (packages/ai/tests/ai/modules/task/commands/rrext_store_bridge.py):
 * no port, no engine server. The Python it runs is the built engine
 * interpreter (dist/server/engine.exe on Windows, dist/server/engine
 * elsewhere), or RR_TEST_PYTHON. Only a checkout with no dist/server at all
 * skips them (the skip says so); a built server without its interpreter fails
 * them. The fake-backed tests in stagingVersions.test.ts cover the store's
 * side everywhere.
 */

import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import type { ChildProcessWithoutNullStreams } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { test } from 'node:test';
import { RocketRideClient } from 'rocketride';
import { ConnectionManager } from 'shell';
import type { RocketRideClient as ShellClient } from 'shell';
import { StagingConflictError, StagingStore } from 'shared/modules/vfs/staging';
import type { Layer } from 'shared/modules/vfs/stagedFileSystem';

/** The repository root (this file sits at apps/rocket-ui/src/surfaces/workspace/vfs/). */
const REPO = resolve(__dirname, '../../../../../..');

/** The bridge script that serves the real handler. */
const BRIDGE = join(REPO, 'packages/ai/tests/ai/modules/task/commands/rrext_store_bridge.py');

/** What each of the bridge's protocol lines starts with (rrext_store_bridge.PREFIX): the engine logs to the same stdout. */
const BRIDGE_PREFIX = '@rrext-store-bridge ';

/** The built server's folder, holding the engine interpreter. */
const DIST = join(REPO, 'dist/server');

/** The Python that runs the bridge: RR_TEST_PYTHON, else the built engine interpreter for this platform. */
const PYTHON = process.env.RR_TEST_PYTHON || join(DIST, process.platform === 'win32' ? 'engine.exe' : 'engine');

/**
 * Why the tests cannot run here, or undefined when they can. Only a checkout with no built server at all skips
 * them (nothing to run the handler with, as on a client-only machine). A built server without its engine
 * interpreter is a broken build, and the tests fail on it instead of skipping quietly.
 */
const SKIP = process.env.RR_TEST_PYTHON || existsSync(DIST) ? undefined : `no built server in ${DIST} (and RR_TEST_PYTHON unset): nothing to run the store's handler with`;

/** Fails a test loudly when the built server has no engine interpreter, or the bridge script is gone. */
function requireRunnable(): void {
	assert.ok(existsSync(PYTHON), `the built server has no engine interpreter at ${PYTHON}: these tests need it to run the store's handler`);
	assert.ok(existsSync(BRIDGE), `the store bridge script is missing: ${BRIDGE}`);
}

/** A value as it crosses to the bridge: bytes as `{ $b64 }`. */
function encode(value: unknown): unknown {
	if (value instanceof Uint8Array) return { $b64: Buffer.from(value).toString('base64') };
	if (Array.isArray(value)) return value.map(encode);
	if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, encode(item)]));
	return value;
}

/** A packet as it comes back: `{ $b64 }` as bytes. */
function decode(value: unknown): unknown {
	if (Array.isArray(value)) return value.map(decode);
	if (value && typeof value === 'object') {
		const entries = Object.entries(value);
		if (entries.length === 1 && entries[0]![0] === '$b64') return new Uint8Array(Buffer.from(entries[0]![1] as string, 'base64'));
		return Object.fromEntries(entries.map(([key, item]) => [key, decode(item)]));
	}
	return value;
}

/**
 * The handler's process, and a real client whose requests it answers. `between` lands another writer inside the
 * window: it runs once, when the next manifest write has left the store and before the handler receives it.
 */
async function serverClient(backend: 'memory' | 'filesystem'): Promise<{ client: ShellClient; between: (write: () => Promise<void>) => void; stop: () => Promise<void> }> {
	// step: the real handler over a real backend, in its own process
	const root = backend === 'filesystem' ? mkdtempSync(join(tmpdir(), 'staging-server-')) : undefined;
	const child: ChildProcessWithoutNullStreams = spawn(PYTHON, root ? [BRIDGE, backend, root] : [BRIDGE, backend], {
		env: { ...process.env, ROCKETRIDE_URI: 'http://127.0.0.1:9', ROCKETRIDE_APIKEY: '' },
	});
	let stderr = '';
	child.stderr.on('data', (chunk) => void (stderr += String(chunk)));
	const exited = new Promise<void>((resolveExit) => child.once('exit', () => resolveExit()));
	const waiting = new Map<number, (packet: Record<string, unknown>) => void>();
	let ready: () => void = () => undefined;
	const started = new Promise<void>((resolveReady, reject) => {
		ready = resolveReady;
		child.once('exit', (code) => reject(new Error(`the store bridge exited (${code}): ${stderr}`)));
	});
	// step: only the bridge's own lines are the protocol; the engine logs to the same stdout
	const lines = createInterface({ input: child.stdout });
	lines.on('line', (line) => {
		if (!line.startsWith(BRIDGE_PREFIX)) return;
		const message = JSON.parse(line.slice(BRIDGE_PREFIX.length)) as { ready?: boolean; id?: number; packet?: Record<string, unknown> };
		if (message.ready) return ready();
		waiting.get(message.id!)?.(decode(message.packet) as Record<string, unknown>);
		waiting.delete(message.id!);
	});
	await started;

	// step: the real client; only its transport is the bridge
	const client = new RocketRideClient({ env: {}, persist: false });
	let next = 0;
	let pending: (() => Promise<void>) | undefined;
	(client as unknown as Record<string, unknown>).request = async (message: { arguments: Record<string, unknown> }) => {
		// step: the other writer, landing after this write left the store and before the handler has it
		const { subcommand, path } = message.arguments;
		if (pending && subcommand === 'fs_put_json' && String(path).endsWith('manifest.json')) {
			const land = pending;
			pending = undefined;
			await land();
		}
		return new Promise((answer) => {
			const id = ++next;
			waiting.set(id, answer);
			child.stdin.write(`${JSON.stringify({ id, arguments: encode(message.arguments) })}\n`);
		});
	};
	return {
		client: client as unknown as ShellClient,
		between: (write) => void (pending = write),
		stop: async () => {
			// step: the process goes, and with it every handle it held, before its folder is removed
			lines.close();
			child.stdin.end();
			child.kill();
			await exited;
			child.stdout.destroy();
			child.stderr.destroy();
			if (root) rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
		},
	};
}

/** One staged layer writing `content` to `path`. */
function layer(id: string, path: string, content: string): Layer {
	return { id, label: id, entries: new Map([[path, { kind: 'write', content, before: null, baseHash: null, stamp: 1 }]]) };
}

/** Whether an error is the staging refusal with the sentences a person reads. */
const refusedWithReload = (err: unknown): boolean => err instanceof StagingConflictError && /Reload to take those changes/.test(err.message);

for (const backend of ['memory', 'filesystem'] as const) {
	test(`${backend}: a writer that lands inside a store's write (after it left the store, before the server has it) is refused by the server's store, through the real client and handler`, { skip: SKIP }, async (t) => {
		requireRunnable();
		const { client, between, stop } = await serverClient(backend);
		t.after(stop);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
		const scope = `window-${backend}`;

		// step: this tab loads and writes; it is verified, so nothing makes it re-read before its next write
		const mine = new StagingStore('test.app', scope);
		assert.equal(await mine.load(), null);
		await mine.persist([layer('mine', 'a.ts', 'one')]);
		const other = new StagingStore('test.app', scope);
		assert.deepEqual((await other.load())?.map((l) => l.id), ['mine']);

		// step: the other tab's write lands inside this tab's next write; the version this tab sends no longer holds
		between(() => other.persist([layer('other', 'b.ts', 'theirs')]));
		await assert.rejects(mine.persist([layer('mine', 'a.ts', 'two')]), refusedWithReload);
		// and its sweep deletes nothing
		await assert.rejects(mine.sweep(), refusedWithReload);
		assert.deepEqual((await new StagingStore('test.app', scope).load())?.map((l) => l.id), ['other'], "the other tab's changes stand, blobs included");

		// step: the other tab keeps writing at the version it holds, then sweeps
		await other.persist([layer('other', 'b.ts', 'more')]);
		await other.sweep();
		assert.equal(await new StagingStore('test.app', scope).load(), null);
	});

	test(`${backend}: a store that saw no manifest is refused when another tab creates one before its first write, through the real client and handler`, { skip: SKIP }, async (t) => {
		requireRunnable();
		const { client, stop } = await serverClient(backend);
		t.after(stop);
		t.mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
		const scope = `create-${backend}`;
		const mine = new StagingStore('test.app', scope);
		const other = new StagingStore('test.app', scope);
		assert.equal(await mine.load(), null);
		assert.equal(await other.load(), null);

		await other.persist([layer('other', 'b.ts', 'theirs')]);
		await assert.rejects(mine.persist([layer('mine', 'a.ts', 'mine')]), refusedWithReload);
		assert.deepEqual((await new StagingStore('test.app', scope).load())?.map((l) => l.id), ['other']);
	});
}
