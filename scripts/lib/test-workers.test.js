/**
 * Tests for test-workers.js: every worker count a test run asks for is held to MAX_TEST_WORKERS.
 * Run: node --test scripts/lib/test-workers.test.js
 */

const os = require('node:os');
const { test } = require('node:test');
const assert = require('node:assert');

const { MAX_TEST_WORKERS, cappedWorkers, capXdistArgs } = require('./test-workers');

test('the cap is 8', () => {
	assert.strictEqual(MAX_TEST_WORKERS, 8);
});

test('a count at or below the cap stays, a larger one becomes the cap', () => {
	assert.strictEqual(cappedWorkers('2'), '2');
	assert.strictEqual(cappedWorkers(8), '8');
	assert.strictEqual(cappedWorkers('32'), '8');
});

test('auto and logical become the core count held to the cap', () => {
	const expected = String(Math.min(os.cpus().length || 1, 8));
	assert.strictEqual(cappedWorkers('auto'), expected);
	assert.strictEqual(cappedWorkers(' Logical '), expected);
});

test('off, 0 and anything else are returned as given', () => {
	assert.strictEqual(cappedWorkers('off'), 'off');
	assert.strictEqual(cappedWorkers('0'), '0');
	assert.strictEqual(cappedWorkers('many'), 'many');
});

test('every xdist form of a worker count is capped, every other argument kept', () => {
	assert.deepStrictEqual(capXdistArgs(['-n', '16', '-q']), ['-n', '8', '-q']);
	assert.deepStrictEqual(capXdistArgs(['-n12', '--numprocesses', '4']), ['-n8', '--numprocesses', '4']);
	assert.deepStrictEqual(capXdistArgs(['--numprocesses=64', '-k', 'x']), ['--numprocesses=8', '-k', 'x']);
	assert.deepStrictEqual(capXdistArgs(['-m', 'not slow', '-x']), ['-m', 'not slow', '-x']);
});
