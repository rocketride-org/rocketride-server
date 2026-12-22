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

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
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

	it.each([
		['not json', 'is not valid JSON'],
		[JSON.stringify([{ project_id: 'p1', schema: 2 }]), 'holds no pipeline object'],
		[JSON.stringify({ schema: 2, components: [] }), 'names no "project_id"'],
	])('refuses a .pipe that is no runnable pipe, naming it: %s', (raw, words) => {
		writeApp(GOOD, {
			'pipes/ingest.pipe': JSON.stringify({ project_id: 'p1', schema: 2, components: [] }),
			'pipes/notes.pipe': raw,
		});

		const note = failed(verify()).pipes ?? '';
		expect(note).toContain('apps/clock/pipes/notes.pipe');
		expect(note).toContain(words);
	});

	it('reads schema: true as no marker', () => {
		writeApp(GOOD, { 'a.pipe': JSON.stringify({ project_id: 'p1', schema: true }) });

		expect(Object.keys(failed(verify()))).toContain('pipes');
	});

	// Written as text: JSON.stringify would write a whole real as an integer. The server's json.loads
	// reads 2.0 as a float, which it takes as the marker; JSON.parse reads the number 2
	it.each(['2', '3', '10', '2.0', '2e0', '2.0e0', '2.00', '20e-1', '0.2e1', '3.0'])('reads schema: %s as the marker, as the server does', (marker) => {
		writeApp(GOOD, { 'a.pipe': `{"project_id":"p","schema":${marker},"components":[]}` });

		expect(failed(verify())).toEqual({});
	});

	// NaN and the infinities make JSON.parse throw, while the server lists the file as a pipe and
	// refuses its marker; 1e400 is an infinity to both readers, and so is an integer too large for a double
	it.each(['2.5', '1.9', '1.0', '1', '0', '-2', 'false', 'NaN', 'Infinity', '-Infinity', '1e400', '2' + '0'.repeat(400), '"2"', 'null'])('reads schema: %s as no marker, as the server does', (marker) => {
		writeApp(GOOD, { 'a.pipe': `{"project_id":"p","schema":${marker}}` });

		expect(failed(verify()).pipes ?? '').toContain('apps/clock/a.pipe');
	});

	// A NaN anywhere in the file must not make the pipe unreadable, as the server reads it
	it('refuses an unmarked pipe that holds NaN elsewhere', () => {
		writeApp(GOOD, { 'a.pipe': '{"pipeline":{"project_id":"p","gap":NaN}}' });

		expect(failed(verify()).pipes ?? '').toContain('apps/clock/a.pipe');
	});

	it('passes a marked pipe holding floats elsewhere', () => {
		writeApp(GOOD, {
			'a.pipe': '{"pipeline":{"project_id":"p","schema":2,"rate":0.5,"cap":1e3,"gap":NaN,"top":-Infinity,"note":"NaN 2.0 \\" 2e0"}}',
		});

		expect(failed(verify())).toEqual({});
	});

	// Over a cap the size alone refuses: the scan loads each pipe whole, and one may be the oversized file
	it('refuses a selection over the size cap without reading its pipes', () => {
		const folder = writeApp(GOOD, { 'small.pipe': JSON.stringify({ project_id: 'p1' }) });
		// Only the size is read: truncate sets it without writing the bytes
		const big = path.join(folder, 'big.pipe');
		fs.writeFileSync(big, '');
		fs.truncateSync(big, 100 * 1024 * 1024 + 1);
		// The module object itself: the `fs` namespace imported above is a read-only view of it
		const read = jest.spyOn(jest.requireActual<typeof import('fs')>('fs'), 'readFileSync');

		const report = verify();
		const pipesRead = read.mock.calls.map((call) => String(call[0])).filter((name) => name.endsWith('.pipe'));
		const filesRead = read.mock.calls.length;
		read.mockRestore();

		// The spy sees verify's reads (package.json at least), and none of them is a pipe
		expect(filesRead).toBeGreaterThan(0);
		expect(pipesRead).toEqual([]);
		expect(failed(report).pack ?? '').toContain('100 MB');
		// The pack check says why the app is refused; the pipes were not judged
		expect(Object.keys(failed(report))).not.toContain('pipes');
	});

	it('still refuses an unmarked pipe within the caps, beside the pack check', () => {
		writeApp(GOOD, { 'small.pipe': JSON.stringify({ project_id: 'p1' }) });

		const report = verify();

		expect(report.checks.map((c) => c.id).slice(-2)).toEqual(['pipes', 'pack']);
		expect(Object.keys(failed(report))).toEqual(['pipes']);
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
