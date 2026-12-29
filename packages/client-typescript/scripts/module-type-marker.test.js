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

const assert = require('node:assert/strict');
const { mkdtemp, open, readdir, readFile, rm, stat, utimes, writeFile } = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');
const { writeModuleTypeMarker } = require('./module-type-marker');

test('creates a missing module marker and leaves an unchanged marker untouched', async (t) => {
	const directory = await mkdtemp(path.join(os.tmpdir(), 'rr-module-type-'));
	t.after(() => rm(directory, { recursive: true, force: true }));
	const marker = path.join(directory, 'package.json');

	await writeModuleTypeMarker(directory, 'commonjs');
	assert.deepEqual(JSON.parse(await readFile(marker, 'utf8')), { type: 'commonjs' });

	const oldTime = new Date('2000-01-01T00:00:00Z');
	await utimes(marker, oldTime, oldTime);
	await writeModuleTypeMarker(directory, 'commonjs');

	assert.equal((await stat(marker)).mtimeMs, oldTime.getTime());
});

// Windows does not rename over an open file.
const skip = process.platform === 'win32';

test('replaces a stale module marker without changing what an existing reader sees', { skip }, async (t) => {
	const directory = await mkdtemp(path.join(os.tmpdir(), 'rr-module-type-'));
	t.after(() => rm(directory, { recursive: true, force: true }));
	const marker = path.join(directory, 'package.json');
	await writeFile(marker, '{"type":"commonjs"}');

	const reader = await open(marker);
	try {
		await writeModuleTypeMarker(directory, 'module');

		assert.deepEqual(JSON.parse(await reader.readFile('utf8')), { type: 'commonjs' });
		assert.deepEqual(JSON.parse(await readFile(marker, 'utf8')), { type: 'module' });
		assert.deepEqual(await readdir(directory), ['package.json']);
	} finally {
		await reader.close();
	}
});
