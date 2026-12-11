/**
 * Tests for except.js: --except takes named tasks out of a global command's expansion, and never silently.
 * Run: node --test scripts/lib/except.test.js
 */

const { test } = require('node:test');
const assert = require('node:assert');

const { applyExcept } = require('./except');

/** What `test` expands to on a tree with these modules. */
const expanded = ['shell', 'nodes', 'ai', 'server'].map((module) => ({ module, command: `${module}:test` }));

test('without --except the expansion is unchanged', () => {
	assert.deepStrictEqual(applyExcept(expanded, [], ['test']), expanded);
});

test('test --except=ai:test is test without that one task, in the same order', () => {
	assert.deepStrictEqual(
		applyExcept(expanded, ['ai:test'], ['test']).map((r) => r.command),
		['shell:test', 'nodes:test', 'server:test']
	);
});

test('--except repeats', () => {
	assert.deepStrictEqual(
		applyExcept(expanded, ['ai:test', 'nodes:test'], ['test']).map((r) => r.command),
		['shell:test', 'server:test']
	);
});

test('a name not among the expanded tasks is an error naming it', () => {
	assert.throws(() => applyExcept(expanded, ['ai:tset'], ['test']), /--except names ai:tset, which is not among/);
	assert.throws(() => applyExcept(expanded, ['ai:test', 'x:test', 'y:test'], ['test']), /x:test, y:test, which are/);
});

test('excepting every task is an error, never an empty run', () => {
	assert.throws(
		() => applyExcept(expanded, expanded.map((r) => r.command), ['test']),
		/--except leaves nothing of test to run/
	);
});

test('--except without a global command is an error', () => {
	assert.throws(() => applyExcept([], ['ai:test'], []), /--except needs a global command/);
});
