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

/**
 * node:test suite for the one comparison of what a connection allows. Its
 * tables state the cases of the server's own suite
 * (`packages/ai/tests/ai/common/test_scopes.py`), so the client and the
 * server answer each the same way. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { allows, isScopePattern, only, patternMatches, scopePatternProblem, textValueOk } from './scopes';

// =============================================================================
// allows: all, a list, a pattern, a range, absent
// =============================================================================

/** `test_allows_reads_all_a_list_a_pattern_a_range_and_absent`. */
const ALLOWS: Array<[string, unknown, unknown, boolean]> = [
	['all', '*', 'claude-haiku-4-5', true],
	['all-a-choice-with-a-slash', '*', 'models/gemini-2.5-pro', true],
	['all-not-empty', '*', '', false],
	['list', ['claude-haiku-4-5', 'claude-sonnet-4-6'], 'claude-sonnet-4-6', true],
	['list-not-listed', ['claude-haiku-4-5'], 'claude-opus-4-6', false],
	['list-a-choice-with-a-slash', ['models/gemini-2.5-pro'], 'models/gemini-2.5-pro', true],
	['pattern', ['logs-*'], 'logs-2026', true],
	['pattern-no-match', ['logs-*'], 'log', false],
	['star-pattern', ['*'], 'any-bucket', true],
	['range-within', { min: 1, max: 8 }, 4, true],
	['range-beyond', { min: 1, max: 8 }, 9, false],
	['range-text', { min: 1, max: 8 }, '4', false],
	['range-boolean', { min: 1, max: 8 }, true, false],
	['absent', undefined, 'docs', false],
	['empty-list', [], 'docs', false],
];

for (const [id, allowed, value, admitted] of ALLOWS) {
	test(`allows: ${id}`, () => {
		assert.equal(allows(allowed, value), admitted);
	});
}

test('allows: a value holding a pattern character is admitted by nothing, the identical entry included', () => {
	for (const value of ['db*prod', 'logs-*', '*', '[ab]']) assert.equal(allows(['logs-*', '*', value], value), false, value);
});

test('allows: a text value that is no plain name is matched by no pattern', () => {
	for (const value of ['a/b', 'a\\b', '..', 'a%62', 'a\nb', '']) assert.equal(allows(['logs-*', '*'], value), false, JSON.stringify(value));
});

test('allows: a star alone (a new connection’s text setting) admits every value its setting can use and no other', () => {
	const values = ['sales', 'My Collection', '$root', 'a.b', 'logs-2026', 'x'.repeat(256), 'meta-llama/llama-3', 'a/b', 'a%62', 'a\\b', '..', '.', 'a\nb', 'db*prod', '[ab]', ''];
	for (const segment of [true, false]) {
		for (const value of values) {
			const usable = textValueOk(value, { segment }) && !isScopePattern(value);
			assert.equal(allows(['*'], value, { segment }), usable, `${JSON.stringify(value)} segment=${segment}`);
		}
		assert.equal(allows(['*'], ['raw', 'clean'], { segment }), true);
		assert.equal(allows(['*'], ['raw', '..'], { segment }), false);
	}
});

test('allows: an entry that is no pattern admits its own text and nothing else', () => {
	assert.equal(allows(['docs'], 'docs'), true);
	assert.equal(allows(['docs'], 'Docs'), false);
	assert.equal(allows(['docs'], 'docsx'), false);
	// A pattern stored broken admits nothing, its own text included
	assert.equal(allows(['[ab'], 'a'), false);
});

test('allows: off a path segment a text value may hold a slash and a star matches across it', () => {
	assert.equal(allows(['meta-llama/*'], 'meta-llama/llama-3-70b', { segment: false }), true);
	assert.equal(allows(['*'], 'meta-llama/llama-3-70b', { segment: false }), true);
	assert.equal(allows(['meta-llama/*'], 'mistral/large', { segment: false }), false);
	for (const value of ['a%62', 'a\\b', 'a\nb', '..', 'a*']) assert.equal(allows(['*'], value, { segment: false }), false, value);
	// On a path segment (the default) a star never crosses a slash
	assert.equal(allows(['meta-llama/*'], 'meta-llama/llama-3-70b'), false);
});

test('allows: an array value is admitted when every member is', () => {
	assert.equal(allows(['a', 'logs-*'], ['a', 'logs-1']), true);
	assert.equal(allows(['a'], ['a', 'b']), false);
	assert.equal(allows(['a'], []), false);
});

test('allows: a boolean or a number is compared by the text a list holds it by', () => {
	assert.equal(allows(['true'], true), true);
	assert.equal(allows(['4'], 4), true);
	assert.equal(allows('*', 0), true);
	assert.equal(allows('*', null), false);
});

// =============================================================================
// textValueOk: the rule a text value keeps
// =============================================================================

test('textValueOk: a text value is held to the rule of its setting', () => {
	const cases: Array<[string, boolean, boolean]> = [
		['meta-llama/llama-3', false, true],
		['meta-llama/llama-3', true, false],
		['..', false, false],
		['a%2F', false, false],
		['secret#-prod', true, false],
		['a;b', true, false],
		['[ab]?', true, true],
		['C# notes', false, true],
	];
	for (const [value, segment, kept] of cases) assert.equal(textValueOk(value, { segment }), kept, `${value} ${segment}`);
	for (const name of ['docs', 'My Collection', 'gmail.send', 'a.b', '...', 'Ünïcode']) assert.equal(textValueOk(name), true, name);
});

// =============================================================================
// only: the one exact value
// =============================================================================

test('only: the one exact value an entry allows', () => {
	const cases: Array<[string, unknown, unknown]> = [
		['one-value', ['sales'], 'sales'],
		['two-values', ['sales', 'hr'], null],
		['a-pattern', ['logs-*'], null],
		['all', '*', null],
		['a-range-of-one', { min: 3, max: 3 }, 3],
		['absent', undefined, null],
	];
	for (const [id, allowed, one] of cases) assert.equal(only(allowed), one, id);
});

// =============================================================================
// Patterns
// =============================================================================

/** Patterns, the names each names and those it does not (`SCOPE_PATTERNS`). */
const SCOPE_PATTERNS: Array<[string, string[], string[]]> = [
	['logs-*', ['logs-a', 'logs-', 'logs-2026.01'], ['log', 'xlogs-a', 'logsa']],
	['*', ['a', '$web', 'my-bucket'], []],
	['[ab]*', ['a', 'bx'], ['c', 'xa']],
	['[!x]?', ['ab', '$w'], ['xb', 'a', 'abc']],
	['a[0-9]b', ['a5b'], ['aab', 'a55b']],
	['[a-c-]x', ['bx', '-x'], ['dx']],
	['$web', ['$web'], ['web', 'xweb']],
	['logs-??', ['logs-ab'], ['logs-a', 'logs-abc']],
];

for (const [pattern, names, others] of SCOPE_PATTERNS) {
	test(`patternMatches: ${pattern} names what it matches and no other`, () => {
		assert.equal(scopePatternProblem(pattern), null);
		for (const name of names) assert.equal(patternMatches(pattern, name), true, name);
		for (const name of others) assert.equal(patternMatches(pattern, name), false, name);
	});
}

/** Patterns that are not, and why (`BROKEN_PATTERNS`). */
const BROKEN_PATTERNS: Array<[string, string]> = [
	['[ab', 'a "[" opens a class it never closes'],
	['a]', 'a "]" closes no class'],
	['[]', 'a class lists nothing'],
	['[!]', 'a class lists nothing'],
	['[z-a]', 'a range runs backwards'],
	['[a-9]', 'a range runs between two letters of one case or two digits only'],
	['[a b]', 'a class lists a character no name holds (letters, digits, "-", ".", "_" or "$")'],
	['a[[b]', 'a class holds a "["'],
];

for (const [pattern, reason] of BROKEN_PATTERNS) {
	test(`scopePatternProblem: ${pattern} is named and matches nothing`, () => {
		assert.equal(scopePatternProblem(pattern), reason);
		assert.equal(patternMatches(pattern, 'a'), false);
	});
}

test('patternMatches: a pattern of many stars names nothing it does not spell, at once', () => {
	const pattern = '*a*a*a*a*a*a*a*a*a*a*b';
	assert.equal(scopePatternProblem(pattern), null);
	assert.equal(patternMatches(pattern, 'a'.repeat(40)), false);
	assert.equal(patternMatches(pattern, `${'a'.repeat(40)}b`), true);
});

test('patternMatches: a pattern matches whole names', () => {
	const cases: Array<[string, string, boolean]> = [
		['logs-?', 'logs-a', true],
		['logs-?', 'logs-ab', false],
		['[ab]-x', 'b-x', true],
		['[ab]-x', 'c-x', false],
		['*', 'anything', true],
	];
	for (const [pattern, name, matches] of cases) {
		assert.equal(isScopePattern(pattern), true);
		assert.equal(patternMatches(pattern, name), matches, `${pattern} ${name}`);
	}
	assert.equal(isScopePattern('docs'), false);
});
