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

import test from 'node:test';
import assert from 'node:assert/strict';
import { appendGitignoreEntries, missingGitignoreEntries } from './gitignoreEntries';
// The list the VS Code extension appends (agent-manager.ts imports the same
// constant), so these tests exercise the real entries, not a stand-in
import { GITIGNORE_ENTRIES } from '../../../../packages/client-common/typescript/src/provision';

const ENTRIES = GITIGNORE_ENTRIES;

/** Every entry, one per line: what an empty file gains. */
const ALL = `${ENTRIES.join('\n')}\n`;

/** The three secret-free templates the list re-includes. */
const TEMPLATES = ['.env.example', '.env.sample', '.env.template'];

test('the real list ignores the whole .env family and re-includes the three templates last', () => {
	for (const entry of ['.rocketride/', '.env', '.env.*', '*.env', '.env-*', '.env_*', '.env~*', '.envrc', '.flaskenv', '.dev.vars', '.netrc']) {
		assert.ok(ENTRIES.includes(entry as (typeof ENTRIES)[number]), entry);
	}
	// A token-free .npmrc is registry config: the upload allows it, so no default ignores it
	assert.ok(!ENTRIES.includes('.npmrc' as (typeof ENTRIES)[number]));
	const negations = ENTRIES.filter((entry) => entry.startsWith('!'));
	assert.deepEqual(negations, TEMPLATES.map((name) => `!${name}`));
	assert.deepEqual(ENTRIES.slice(-negations.length), negations);
});

test('creates every entry in an empty .gitignore', () => {
	assert.equal(appendGitignoreEntries('', ENTRIES), ALL);
});

test('appends only the missing ignore entries, then the re-includes', () => {
	const rest = ENTRIES.filter((entry) => entry !== '.rocketride/');
	assert.equal(appendGitignoreEntries('.rocketride/\n', ENTRIES), `.rocketride/\n${rest.join('\n')}\n`);
});

test('returns null when nothing is missing, so the caller can skip the write', () => {
	assert.equal(appendGitignoreEntries(ALL, ENTRIES), null);
});

test('a missing re-include alone is appended without repeating the others', () => {
	const existing = `${ENTRIES.filter((entry) => entry !== '!.env.sample').join('\n')}\n`;
	assert.equal(appendGitignoreEntries(existing, ENTRIES), `${existing}!.env.sample\n`);
});

test('a root-only rule does not stand in for the unanchored one', () => {
	// /.env.* reaches the root alone; .env.* is appended for apps/<app>/.env.local
	const existing = `/.env.*\n${ENTRIES.filter((entry) => entry !== '.env.*').join('\n')}\n`;
	const out = (appendGitignoreEntries(existing, ENTRIES) ?? '').split('\n');
	assert.ok(out.includes('.env.*'));
	assert.ok(out.lastIndexOf('!.env.sample') > out.lastIndexOf('.env.*'));
});

test('a root-only re-include does not stand in for the unanchored one', () => {
	// !/.env.sample re-includes the root template alone; .env.* still ignores apps/<app>/.env.sample
	const existing = `${ENTRIES.filter((entry) => entry !== '!.env.sample').join('\n')}\n!/.env.sample\n`;
	assert.equal(appendGitignoreEntries(existing, ENTRIES), `${existing}!.env.sample\n`);
});

test('a .env* file that re-includes .env.example keeps it un-ignored after appending', () => {
	// git's last match wins: the appended .env.* would re-ignore the template
	// if its re-include stayed above it, so every re-include follows again
	const existing = '.env*\n!.env.example\n';
	const lines = (appendGitignoreEntries(existing, ENTRIES) ?? '').split('\n');
	const lastIgnore = Math.max(lines.lastIndexOf('.env*'), lines.lastIndexOf('.env.*'));
	for (const name of TEMPLATES) {
		assert.ok(lines.lastIndexOf(`!${name}`) > lastIgnore, `!${name} follows every ignore line`);
	}
	assert.ok(lines.join('\n').startsWith(existing), "the user's text is kept verbatim");
});

test('preserves existing user content and trailing-newline shape', () => {
	const existing = '# my project\nnode_modules/\ndist/\n';
	assert.equal(appendGitignoreEntries(existing, ENTRIES), `${existing}${ALL}`);
});

test('tolerates a missing trailing newline', () => {
	assert.equal(appendGitignoreEntries('node_modules/', ENTRIES), `node_modules/\n${ALL}`);
});

test('whitespace-only content does not gain a leading blank line', () => {
	// Regression: trimming the content but testing the UNtrimmed string for the
	// separator emitted a leading newline here.
	assert.equal(appendGitignoreEntries('   ', ENTRIES), `   \n${ALL}`);
});

test("preserves the user's trailing blank lines verbatim", () => {
	// A hand-edited .gitignore is the user's file. Adding one entry must not
	// silently reformat the rest of it.
	const existing = 'node_modules/\n\n\n';
	assert.equal(appendGitignoreEntries(existing, ENTRIES), `${existing}${ALL}`);
});

test('ignores trailing whitespace but treats leading spaces as part of the pattern', () => {
	// Git strips only unescaped TRAILING spaces from a pattern; an indented
	// `  .env` is a different pattern and must not suppress the real rule.
	const pair = ['.rocketride/', '.env'];
	assert.deepEqual(missingGitignoreEntries('.env  \n', pair), ['.rocketride/']);
	assert.deepEqual(missingGitignoreEntries('  .env\n', pair), ['.rocketride/', '.env']);
});

test('does not treat .env.example as covering .env', () => {
	// .env.example is meant to be COMMITTED, so it must never be mistaken for
	// the ignore rule that protects the real key.
	assert.deepEqual(missingGitignoreEntries('.env.example\n', ['.env']), ['.env']);
});

test('a broader user pattern is not rewritten, only supplemented', () => {
	// Strict line matching means `*.env` does not suppress our `.env` entry.
	// The redundant line is harmless; silently trusting a pattern we did not
	// write would be worse.
	assert.deepEqual(missingGitignoreEntries('*.env\n', ['.env']), ['.env']);
});
