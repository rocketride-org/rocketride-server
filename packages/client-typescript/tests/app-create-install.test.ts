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
 * The scaffold's `pnpm install` runs only when the app's platform tarballs
 * are on disk. The scaffolded app depends on `file:../../.rocketride/...`
 * tarballs; with none vendored, pnpm fails with ENOENT on the first one, so
 * the scaffold says what to run instead. The install itself is stubbed.
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { createAppWorkspace } from '../src/app-pack/index';
import * as vendor from '../src/app-pack/vendor';

let ws: string;
let install: jest.SpiedFunction<typeof vendor.runRootInstall>;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-install-'));
	install = jest.spyOn(vendor, 'runRootInstall').mockResolvedValue(undefined);
});

afterEach(() => {
	jest.restoreAllMocks();
	fs.rmSync(ws, { recursive: true, force: true });
});

/** Puts a stand-in vendored tarball at its well-known place under the workspace. */
function writeTarball(...parts: string[]): void {
	const target = path.join(ws, '.rocketride', ...parts);
	fs.mkdirSync(path.dirname(target), { recursive: true });
	fs.writeFileSync(target, 'tgz');
}

describe('createAppWorkspace install', () => {
	it('runs no install while the platform packages are not vendored, and says what to run', async () => {
		const lines: string[] = [];

		const created = await createAppWorkspace(ws, 'clock', { onProgress: (line) => lines.push(line) });

		expect(install).not.toHaveBeenCalled();
		expect(created.installed).toBe(false);
		const told = lines.join('\n');
		expect(told).toContain('.rocketride/client/rocketride.tgz');
		expect(told).toContain('.rocketride/shell/shell.tgz');
		expect(told).toContain('rocketride init');
		expect(told).toContain('pnpm install');
	});

	it('runs no install while only the client package is missing', async () => {
		writeTarball('shell', 'shell.tgz');
		const lines: string[] = [];

		await createAppWorkspace(ws, 'clock', { onProgress: (line) => lines.push(line) });

		expect(install).not.toHaveBeenCalled();
		const told = lines.join('\n');
		expect(told).toContain('.rocketride/client/rocketride.tgz');
		expect(told).not.toContain('.rocketride/shell/shell.tgz');
	});

	it('installs when both tarballs are already on disk', async () => {
		writeTarball('shell', 'shell.tgz');
		writeTarball('client', 'rocketride.tgz');

		const created = await createAppWorkspace(ws, 'clock', {});

		expect(install).toHaveBeenCalledTimes(1);
		expect(created.installed).toBe(true);
	});

	it('installs when the workspace yaml overrides the platform packages', async () => {
		// The platform monorepo's own layout: the overrides link workspace packages, no tarball needed
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "packages:\n  - 'apps/*'\noverrides:\n  shell: 'workspace:*'\n  rocketride: 'workspace:*'\n");

		const created = await createAppWorkspace(ws, 'clock', {});

		expect(install).toHaveBeenCalledTimes(1);
		expect(created.installed).toBe(true);
	});
});
