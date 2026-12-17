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
 * `verifyAppSource` refuses every app the server's deploy door refuses: a
 * listing field of the wrong type, an unknown `mode`, a pipe without its
 * format marker, more files or more bytes than the door takes, or a file
 * name holding `:`. The Python client's verify is held to the same cases.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { packAppSource, verifyAppSource } from '../src/app-pack/index';
import type { AppVerifyReport } from '../src/app-pack/index';

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-verify-'));
});

afterEach(() => {
	fs.rmSync(ws, { recursive: true, force: true });
});

/** A manifest the server accepts, as the scaffold writes it. */
const GOOD = { id: 'clock', name: 'Clock', description: 'Clock - a RocketRide app', categories: ['custom'], mode: 'free', authenticated: true };

/** Writes ws/apps/clock with the given appManifest and extra files (app-relative path -> text). */
function writeApp(manifest: Record<string, unknown>, files: Record<string, string> = {}): string {
	const folder = path.join(ws, 'apps', 'clock');
	fs.mkdirSync(path.join(folder, 'src'), { recursive: true });
	fs.writeFileSync(path.join(folder, 'package.json'), JSON.stringify({ name: 'clock', version: '0.1.0', appManifest: manifest }));
	fs.writeFileSync(path.join(folder, 'src', 'App.tsx'), 'export default () => null;\n');
	for (const [rel, text] of Object.entries(files)) {
		const file = path.join(folder, ...rel.split('/'));
		fs.mkdirSync(path.dirname(file), { recursive: true });
		fs.writeFileSync(file, text);
	}
	return folder;
}

/** The failing checks, id -> note. */
const failed = (report: AppVerifyReport): Record<string, string> => Object.fromEntries(report.checks.filter((c) => !c.ok).map((c) => [c.id, c.note]));

/** Verifies ws/apps/clock. */
const verify = (): AppVerifyReport => verifyAppSource(ws, 'apps/clock');

describe('verifyAppSource holds an app to the deploy door', () => {
	it('passes the manifest shape the scaffold writes', () => {
		writeApp(GOOD);

		const report = verify();

		expect(failed(report)).toEqual({});
		expect(report.ok).toBe(true);
	});

	it.each([
		['categories', 'custom', 'appManifest.categories'],
		['authenticated', 'true', 'appManifest.authenticated'],
		['public', 1, 'appManifest.public'],
		['description', 42, 'appManifest.description'],
		['icon', 5, 'appManifest.icon'],
		['shells', ['saas', 3], 'appManifest.shells.1'],
		['requiredPermissions', 'task.read', 'appManifest.requiredPermissions'],
		['configuration', [], 'appManifest.configuration'],
		['mode', 'paid', 'appManifest.mode'],
	])('refuses appManifest.%s of the wrong type or value', (field, value, named) => {
		writeApp({ ...GOOD, [field]: value });

		const report = verify();

		expect(report.ok).toBe(false);
		expect(failed(report)['manifest-fields'] ?? '').toContain(named);
	});

	it('holds settings in a contributes block to the same type', () => {
		writeApp({ ...GOOD, contributes: { configuration: 'x' } });

		expect(failed(verify())['manifest-fields'] ?? '').toContain('appManifest.contributes.configuration');
	});

	it('reads a field set to null as left out', () => {
		writeApp({ ...GOOD, description: null, categories: null });

		expect(failed(verify())).toEqual({});
	});

	it('refuses a runnable pipe without its format marker, naming the file', () => {
		writeApp(GOOD, { 'pipes/ingest.pipe': JSON.stringify({ pipeline: { project_id: 'p1', components: [] } }) });

		const report = verify();

		expect(report.ok).toBe(false);
		expect(failed(report).pipes ?? '').toContain('apps/clock/pipes/ingest.pipe');
		expect(failed(report).pipes ?? '').toContain('"schema": 2');
	});

	it('passes a marked pipe and a .pipe that is no runnable pipe', () => {
		writeApp(GOOD, {
			'pipes/ingest.pipe': JSON.stringify({ project_id: 'p1', schema: 2, components: [] }),
			'pipes/notes.pipe': 'not json',
			'pipes/draft.pipe': JSON.stringify({ components: [] }),
		});

		expect(failed(verify())).toEqual({});
	});

	it('reads schema: true as no marker', () => {
		writeApp(GOOD, { 'a.pipe': JSON.stringify({ project_id: 'p1', schema: true }) });

		expect(Object.keys(failed(verify()))).toContain('pipes');
	});

	it('reads schema: 2.0 as the marker, as the server does', () => {
		// Written as text: JSON.stringify would write 2
		writeApp(GOOD, { 'a.pipe': '{"project_id": "p1", "schema": 2.0, "components": []}' });

		expect(failed(verify())).toEqual({});
	});

	it('reads schema: 2.5 as no marker', () => {
		writeApp(GOOD, { 'a.pipe': '{"project_id": "p1", "schema": 2.5, "components": []}' });

		expect(Object.keys(failed(verify()))).toContain('pipes');
	});

	it('refuses more files than the door takes', () => {
		const files: Record<string, string> = {};
		for (let i = 0; i < 2000; i++) files[`assets/f${i}.txt`] = 'x';
		writeApp(GOOD, files);

		const report = verify();

		expect(report.ok).toBe(false);
		expect(failed(report).pack ?? '').toContain('2000');
	});

	it('refuses a pack of more files than the door takes before it is uploaded, in the words verify uses', () => {
		const files: Record<string, string> = {};
		for (let i = 0; i < 2000; i++) files[`assets/f${i}.txt`] = 'x';
		writeApp(GOOD, files);
		const verifyNote = failed(verify()).pack ?? '';

		expect(verifyNote).toContain('2000');
		expect(() => packAppSource(ws, 'apps/clock')).toThrow(new Error(verifyNote));
	});

	it('measures the source against the size the door unpacks', () => {
		const folder = writeApp(GOOD);
		// Only the size is read: truncate sets it without writing the bytes
		const big = path.join(folder, 'big.bin');
		fs.writeFileSync(big, '');
		fs.truncateSync(big, 100 * 1024 * 1024 + 1);

		const report = verify();

		expect(report.ok).toBe(false);
		expect(failed(report).pack ?? '').toContain('100 MB');
	});

	(process.platform === 'win32' ? it.skip : it)('refuses a file name holding a colon', () => {
		writeApp(GOOD, { 'assets/a:b.txt': 'x' });

		expect(failed(verify()).pack ?? '').toContain('apps/clock/assets/a:b.txt');
	});
});
