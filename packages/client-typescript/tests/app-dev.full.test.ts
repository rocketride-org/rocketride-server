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
 * The app dev loop (`rocketride/app-dev`) and `rocketride app dev`.
 *
 * The session tests run the REAL loop — embedded guard, guarded spawn,
 * output classification, the proxy wrapper, tree stop — against
 * a stand-in `node_modules/@rsbuild/core/bin/rsbuild.js` that prints
 * rsbuild's banner and a build line, then idles.
 *
 * These DevSession cases wait on real child processes behind waitFor's ~5 s guard (a restart, a
 * debounced file event, a respawn), which a slow machine can outrun; they run under
 * client-typescript:test-full. The other app dev cases are in app-dev.test.ts.
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { spawnSync } from 'child_process';
import { DevSession } from '../src/app-dev/index';
import * as vendor from '../src/app-pack/vendor';
import * as common from '../src/cli/common';
import { executeAppDev } from '../src/cli/commands/app';
import { Output } from '../src/cli/output';

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-dev-'));
});

/**
 * Removes the workspace, retrying while the OS reports it in use.
 *
 * Windows refuses to remove a folder a just-stopped dev server still holds until that
 * process tree is fully gone, which takes longer on a busy machine than a fixed retry
 * count of `rmSync` covers. Any other error is thrown at once.
 *
 * @param folder - The folder to remove.
 * @param deadlineMs - How long to keep retrying a busy folder.
 */
async function removeWorkspace(folder: string, deadlineMs = 30000): Promise<void> {
	const busy = new Set(['EBUSY', 'EPERM', 'ENOTEMPTY']);
	const deadline = Date.now() + deadlineMs;
	for (;;) {
		try {
			fs.rmSync(folder, { recursive: true, force: true });
			return;
		} catch (error) {
			if (!busy.has((error as NodeJS.ErrnoException).code ?? '') || Date.now() >= deadline) throw error;
			await new Promise((resolve) => setTimeout(resolve, 200));
		}
	}
}

afterEach(async () => {
	jest.restoreAllMocks();
	await removeWorkspace(ws);
}, 60000);

/** A connectClient stand-in for executeAppDev (validated once, then dropped). */
function fakeClient() {
	const calls: Array<Record<string, unknown>> = [];
	return { calls, call: async (_command: string, args: Record<string, unknown>) => { calls.push(args); return {}; }, disconnect: async () => undefined };
}

/** Writes an app at apps/clock-ui whose "rsbuild" prints a dev banner and a build. */
function writeServedApp(port = 3999): { folder: string; app: { id: string; name: string; folder: string } } {
	const folder = path.join(ws, 'apps', 'clock-ui');
	const bin = path.join(folder, 'node_modules', '@rsbuild', 'core', 'bin');
	fs.mkdirSync(bin, { recursive: true });
	fs.writeFileSync(path.join(folder, 'package.json'), JSON.stringify({ name: 'clock-ui', version: '0.1.0', appManifest: { id: 'clock', name: 'Clock' } }));
	fs.writeFileSync(path.join(folder, 'clock.rrapp'), '{}');
	fs.writeFileSync(path.join(bin, 'rsbuild.js'), `console.log('  \\u279c Local:    http://localhost:${port}/');\nconsole.log('ready   built in 0.10 s');\nsetInterval(() => {}, 1000);\n`);
	return { folder, app: { id: 'clock', name: 'Clock', folder } };
}

/** The folder's 8.3 short path on Windows; undefined elsewhere or when it cannot be read. */
function shortPath(folder: string): string | undefined {
	if (process.platform !== 'win32') return undefined;
	const result = spawnSync('cmd.exe', ['/d', '/s', '/c', `"for %I in ("${folder}") do @echo %~sI"`], { encoding: 'utf8', windowsVerbatimArguments: true });
	return result.status === 0 ? result.stdout.trim() : undefined;
}

/** Polls until the condition holds (fails the test after ~5 s). */
async function waitFor(condition: () => boolean): Promise<void> {
	for (let i = 0; i < 100 && !condition(); i++) await new Promise((resolve) => setTimeout(resolve, 50));
	expect(condition()).toBe(true);
}

describe('DevSession', () => {
	it('serves through the generated proxy wrapper and stops clean (nothing to unregister)', async () => {
		const { app } = writeServedApp(3999);
		const states: string[] = [];
		const session = new DevSession({ app, workspaceRoot: ws, engineOrigin: 'http://localhost:5565', install: false, watchPackageJson: false, onState: (s) => states.push(s) });

		const origin = await session.start();
		const rocketrideDir = path.join(app.folder, '.rocketride');
		let wrapperName = '';
		let wrapper = '';
		try {
			await waitFor(() => states.includes('ok'));

			// the per-session wrapper is the preview's front door
			const wrapperNames = fs.readdirSync(rocketrideDir).filter((name) => name.startsWith('dev-proxy.'));
			expect(wrapperNames).toHaveLength(1);
			wrapperName = wrapperNames[0];
			wrapper = fs.readFileSync(path.join(rocketrideDir, wrapperName), 'utf8');
		} finally {
			await session.stop();
		}

		expect(origin).toBe('http://localhost:3999');
		expect(wrapper).toContain('"http://localhost:5565"');
		expect(wrapper).toContain('"/apps/clock/dev"');
		// stop() removes the session's own wrapper
		expect(fs.existsSync(path.join(rocketrideDir, wrapperName))).toBe(false);
		expect(states).toContain('ok');
		expect(states[states.length - 1]).toBe('stopped');
	});

	it('serializes package.json restarts so an overlapping one never spawns a second server', async () => {
		const { app } = writeServedApp(3997);
		const installs: Array<() => void> = [];
		jest.spyOn(vendor, 'runRootInstall').mockImplementation(() => new Promise<void>((resolve) => installs.push(resolve)));
		const states: string[] = [];
		const session = new DevSession({ app, workspaceRoot: ws, engineOrigin: 'http://localhost:5565', watchPackageJson: false, onState: (s) => states.push(s) });
		const restart = () => (session as unknown as { requestRestart(): void }).requestRestart();

		const started = session.start();
		await waitFor(() => installs.length === 1);
		installs[0]();
		await started;

		// step: a second change lands while the first restart is installing
		restart();
		await waitFor(() => installs.length === 2);
		restart();
		await new Promise((resolve) => setTimeout(resolve, 300));
		expect(installs.length).toBe(2);

		// step: the queued restart runs only after the first one spawned
		installs[1]();
		await waitFor(() => installs.length === 3);
		expect(states.filter((s) => s === 'starting').length).toBe(2);
		installs[2]();
		await waitFor(() => states.filter((s) => s === 'starting').length === 3);

		// the last spawned server is the one stop() must end; a signal-killed
		// process (Linux/macOS tree kill) has exitCode null and signalCode set
		const proc = (session as unknown as { proc: { exitCode: number | null; signalCode: string | null } }).proc;
		await session.stop();
		await waitFor(() => proc.exitCode !== null || proc.signalCode !== null);
	});

	it('keeps restarting after successive atomic saves of package.json', async () => {
		const { folder, app } = writeServedApp(3996);
		const lines: string[] = [];
		const session = new DevSession({ app, workspaceRoot: ws, engineOrigin: 'http://localhost:5565', install: false, onLine: (line) => lines.push(line) });
		const restarts = () => lines.filter((l) => l.startsWith('package.json changed')).length;
		const atomicSave = (version: string) => {
			const pkg = path.join(folder, 'package.json');
			fs.writeFileSync(`${pkg}.new`, JSON.stringify({ name: 'clock-ui', version, appManifest: { id: 'clock', name: 'Clock' } }));
			fs.renameSync(`${pkg}.new`, pkg);
		};

		await session.start();
		// Stopped whatever the waits do: a wait that gives up would otherwise leave the child and the
		// watcher running after the workspace is removed
		try {
			atomicSave('0.1.1');
			await waitFor(() => restarts() === 1);
			atomicSave('0.1.2');
			await waitFor(() => restarts() === 2);
		} finally {
			await session.stop();
		}
		// two restarts, each a stop, a debounced file event and a respawn: real work a loaded runner stretches
	}, 60000);

	it('restarts on a package.json change when the app folder is named through its 8.3 short path', async () => {
		const { folder, app } = writeServedApp(3995);
		const short = shortPath(folder);
		// Other platforms, and Windows volumes without 8.3 names, have no short path to watch through.
		if (!short || short.toLowerCase() === folder.toLowerCase()) return;
		const lines: string[] = [];
		const session = new DevSession({ app: { ...app, folder: short }, workspaceRoot: ws, engineOrigin: 'http://localhost:5565', install: false, onLine: (line) => lines.push(line) });

		await session.start();
		try {
			fs.writeFileSync(path.join(folder, 'package.json'), JSON.stringify({ name: 'clock-ui', version: '0.1.1', appManifest: { id: 'clock', name: 'Clock' } }));
			// the replacement server prints a second banner
			await waitFor(() => lines.filter((l) => l.includes('http://localhost:3995')).length >= 2);
		} finally {
			await session.stop();
		}
	}, 60000);
});

// A real child process, and a fixed wait for its banner: on a busy host the banner comes later than
// the wait, the interrupt handler is not registered yet, and the case fails with the CLI working
describe('executeAppDev', () => {
	it('prints the dev-origin preview URL, runs until interrupted, then stops', async () => {
		writeServedApp(3998);
		const client = fakeClient();
		jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as Awaited<ReturnType<typeof common.connectClient>>);
		const logs: string[] = [];
		jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
			logs.push(args.map(String).join(' '));
		});
		jest.spyOn(console, 'error').mockImplementation(() => undefined);

		const running = executeAppDev('clock', { uri: 'https://api.rocketride.ai', apikey: 'k', workspace: ws, install: false }, new Output(undefined));
		for (let i = 0; i < 100 && !logs.some((l) => l.startsWith('Preview:')); i++) {
			await new Promise((resolve) => setTimeout(resolve, 100));
		}
		expect(common.takeInterrupt()).toBe(true);

		expect(await running).toBe(0);
		expect(logs.join('\n')).toContain('Dev server: http://localhost:3998');
		// local-first: the preview rides the DEV SERVER's origin, not the engine's
		expect(logs.join('\n')).toContain('Preview:    http://localhost:3998/?appid=clock&rrdev=1');
		expect(client.calls.length).toBe(0);
	});
});
