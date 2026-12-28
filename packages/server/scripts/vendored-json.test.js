// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * Holds the engine's copy of JsonCpp to the checksums in the README beside it: a
 * change to the copy fails here until the README has the new checksum, which the
 * message gives. The rules are in packages/server/engine-core/apLib/json/README.md.
 * Run with: node --test packages/server/scripts/vendored-json.test.js
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');

const JSON_DIR = path.join(__dirname, '..', 'engine-core', 'apLib', 'json');
const FILES = ['jsonCpp.h', 'jsonCpp.cpp'];

/**
 * SHA-256 of a source file, the same for a CRLF and an LF checkout.
 *
 * @param {string} text - The file's text.
 * @returns {string} The checksum in hex.
 */
function checksum(text) {
	return createHash('sha256').update(text.replace(/\r\n/g, '\n')).digest('hex');
}

/**
 * Compare the vendored files with the checksums the README records.
 *
 * @param {string} readme - The README's text.
 * @param {Record<string, string>} sources - Each vendored file's text, by name.
 * @returns {string[]} One message per file that does not match; empty when all do.
 */
function unrecordedChanges(readme, sources) {
	const recorded = readme.replace(/\r\n/g, '\n');
	return Object.entries(sources).flatMap(([name, text]) => {
		const actual = checksum(text);
		if (recorded.includes(`${actual}  ${name}\n`)) return [];
		return [
			`${name} is a copy of JsonCpp and differs from the checksum in its README. ` +
				'Read "Before you change these two files" in packages/server/engine-core/apLib/json/README.md, ' +
				`add a row for the change and set the checksum to ${actual}`,
		];
	});
}

const readText = (name) => fs.readFileSync(path.join(JSON_DIR, name), 'utf8');

test('the JsonCpp copy matches the checksums in its README', () => {
	const sources = Object.fromEntries(FILES.map((name) => [name, readText(name)]));
	assert.deepStrictEqual(unrecordedChanges(readText('README.md'), sources), []);
});

test('an unrecorded change is reported for its own file, with the new checksum', () => {
	const readme = `${checksum('int a;\n')}  a.h\n${checksum('int b;\n')}  b.cpp\n`;

	assert.deepStrictEqual(unrecordedChanges(readme, { 'a.h': 'int a;\n', 'b.cpp': 'int b;\n' }), []);
	const [problem, ...others] = unrecordedChanges(readme, { 'a.h': 'int a;\n', 'b.cpp': 'int c;\n' });
	assert.deepStrictEqual(others, []);
	assert.match(problem, /^b\.cpp /);
	assert.ok(problem.includes(checksum('int c;\n')));
});

test('CRLF line endings, in the file or in the README, are no change', () => {
	const readme = `${checksum('int a;\nint b;\n')}  a.h\r\n`;
	assert.deepStrictEqual(unrecordedChanges(readme, { 'a.h': 'int a;\r\nint b;\r\n' }), []);
});
