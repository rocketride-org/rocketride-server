/**
 * Tests for test-workers.js: every worker count a test run asks for is held to MAX_TEST_WORKERS.
 * Run: node --test scripts/lib/test-workers.test.js
 */

const { test } = require('node:test');
const assert = require('node:assert');

const { MAX_TEST_WORKERS, NODE_TEST_CONCURRENCY_ARGS, cappedWorkers, capXdistArgs } = require('./test-workers');

test('the cap is 8', () => {
	assert.strictEqual(MAX_TEST_WORKERS, 8);
});

test("Node's test runner gets --test-concurrency only where it takes the flag (20.10 on)", () => {
	const [major, minor] = process.versions.node.split('.').map(Number);
	const takes = major > 20 || (major === 20 && minor >= 10);
	assert.deepStrictEqual(NODE_TEST_CONCURRENCY_ARGS, takes ? ['--test-concurrency=8'] : []);
});

test('a count at or below the cap stays, a larger one becomes the cap, in every form Python reads', () => {
	assert.strictEqual(cappedWorkers('2'), '2');
	assert.strictEqual(cappedWorkers(8), '8');
	assert.strictEqual(cappedWorkers('32'), '8');
	assert.strictEqual(cappedWorkers('+16'), '8');
	assert.strictEqual(cappedWorkers('1_6'), '8');
	assert.strictEqual(cappedWorkers('+4'), '4');
});

test('auto and logical are kept (xdist turns them off under --pdb); off, 0 and the rest as given', () => {
	assert.strictEqual(cappedWorkers(' Auto '), 'auto');
	assert.strictEqual(cappedWorkers('logical'), 'logical');
	assert.strictEqual(cappedWorkers('off'), 'off');
	assert.strictEqual(cappedWorkers('0'), '0');
	assert.strictEqual(cappedWorkers('1__6'), '1__6');
});

test('every xdist form of a worker count is capped, every other argument kept', () => {
	assert.deepStrictEqual(capXdistArgs(['-n', '16', '-q']), ['-n', '8', '-q']);
	assert.deepStrictEqual(capXdistArgs(['-n12', '--numprocesses', '4']), ['-n8', '--numprocesses', '4']);
	assert.deepStrictEqual(capXdistArgs(['--numprocesses=64', '-k', 'x']), ['--numprocesses=8', '-k', 'x']);
	assert.deepStrictEqual(capXdistArgs(['-n=32']), ['-n=8']);
	assert.deepStrictEqual(capXdistArgs(['-n', '+16']), ['-n', '8']);
	assert.deepStrictEqual(capXdistArgs(['-m', 'not slow', '-x']), ['-m', 'not slow', '-x']);
});

test('an automatic count is kept and held by --maxprocesses, a smaller one given staying', () => {
	assert.deepStrictEqual(capXdistArgs(['-n', 'auto', '--pdb']), ['-n', 'auto', '--pdb', '--maxprocesses=8']);
	assert.deepStrictEqual(capXdistArgs(['-n=auto']), ['-n=auto', '--maxprocesses=8']);
	assert.deepStrictEqual(capXdistArgs(['-nlogical', '--maxprocesses', '4']), ['-nlogical', '--maxprocesses', '4']);
	assert.deepStrictEqual(capXdistArgs(['-n', 'auto', '--maxprocesses=32']), ['-n', 'auto', '--maxprocesses=8']);
	// One already given to the same run is not overridden
	assert.deepStrictEqual(capXdistArgs(['-n', 'auto'], ['--maxprocesses=2']), ['-n', 'auto']);
});
