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

const { randomUUID } = require('node:crypto');
const { readFile, rename, rm, writeFile } = require('node:fs/promises');
const path = require('node:path');
const { retryTransientLock } = require('../../../scripts/lib/fs');

/**
 * Ensure Node can resolve the files in a generated module directory.
 *
 * @param {string} directory - Existing build output directory.
 * @param {'commonjs' | 'module'} type - Module format of the output.
 * @returns {Promise<void>}
 */
async function writeModuleTypeMarker(directory, type) {
	const marker = path.join(directory, 'package.json');
	const content = JSON.stringify({ type }, null, 2);
	try {
		if ((await readFile(marker, 'utf8')) === content) return;
	} catch (error) {
		if (error.code !== 'ENOENT') throw error;
	}

	// Node may resolve modules here while the build runs.
	const temporary = path.join(directory, `.package-${randomUUID()}.tmp`);
	try {
		await writeFile(temporary, content, 'utf8');
		await retryTransientLock(() => rename(temporary, marker));
	} finally {
		await rm(temporary, { force: true });
	}
}

module.exports = { writeModuleTypeMarker };
