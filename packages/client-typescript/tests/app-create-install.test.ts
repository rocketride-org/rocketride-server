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

	// Failed first: the overrides block was read up to its first blank line, so `rocketride`
	// below it was not seen, its tarball was reported missing and no install ran
	it('reads an override after a blank line or a comment', async () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "packages:\n  - 'apps/*'\noverrides:\n  shell: 'workspace:*'\n\n# the client\n  # links from the monorepo\n  rocketride: 'workspace:*'\ncatalog:\n  left: 1.0.0\n");

		const created = await createAppWorkspace(ws, 'clock', {});

		expect(install).toHaveBeenCalledTimes(1);
		expect(created.installed).toBe(true);
	});

	it('reads no override from under the next top-level key', () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "overrides:\n  shell: 'workspace:*'\n\ncatalog:\n  rocketride: 1.0.0\n");

		expect(vendor.missingPlatformTarballs(ws)).toEqual(['.rocketride/client/rocketride.tgz']);
	});

	// Failed first: any override exempted its package, so the `file:` override the wiring
	// writes hid the absent shell tarball and the list came back empty
	it('still needs the tarball an override itself names', () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), "overrides:\n  shell: 'file:.rocketride/shell/shell.tgz' # wired\n  rocketride: 'workspace:*'\n");

		expect(vendor.missingPlatformTarballs(ws)).toEqual(['.rocketride/shell/shell.tgz']);

		// Once the tarball is on disk nothing is missing
		writeTarball('shell', 'shell.tgz');
		expect(vendor.missingPlatformTarballs(ws)).toEqual([]);
	});

	it('needs no vendored tarball for an override naming another file', () => {
		fs.writeFileSync(path.join(ws, 'pnpm-workspace.yaml'), 'overrides: { shell: "file:../builds/shell.tgz", rocketride: \'workspace:*\' }\n');

		expect(vendor.missingPlatformTarballs(ws)).toEqual([]);
	});

	// Failed first: the missing-tarball check read the yaml outside every handler, so its error
	// rejected the create after the app's files were written, and a retry found the folder in the way
	it('warns, and still returns the created app, when the workspace yaml cannot be read', async () => {
		// A folder by the yaml's name exists and cannot be read as a file, on every platform
		fs.mkdirSync(path.join(ws, 'pnpm-workspace.yaml'));
		const lines: string[] = [];

		const created = await createAppWorkspace(ws, 'clock', { onProgress: (line) => lines.push(line) });

		expect(created.appId).toBe('clock');
		expect(created.installed).toBe(false);
		expect(install).not.toHaveBeenCalled();
		expect(fs.existsSync(path.join(ws, 'apps', 'clock-ui', 'package.json'))).toBe(true);
		expect(lines.join('\n')).toContain('warning: pnpm install skipped');
	});
});
