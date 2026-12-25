// MIT License -- see LICENSE in the repository root.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { withMavenRetry } = require('./maven-retry');

test('repository failure retries with -U and preserves the result', async () => {
	const calls = [];
	const waits = [];
	const result = await withMavenRetry(async (args, output) => {
		calls.push(args);
		if (calls.length === 1) {
			output('Could not trans');
			output('fer artifact org.example:plugin:jar:1.0');
			throw new Error('Maven failed');
		}
		return 'built';
	}, { sleep: async (ms) => waits.push(ms) });
	assert.equal(result, 'built');
	assert.deepEqual(calls, [[], ['-U']]);
	assert.deepEqual(waits, [1000]);
});

test('the reported dependency prefix failure stops after three attempts', async () => {
	let calls = 0;
	const failure = new Error("No plugin found for prefix 'dependency' in the current project");
	await assert.rejects(withMavenRetry(async () => {
		calls++;
		throw failure;
	}, { sleep: async () => {} }), (error) => error === failure);
	assert.equal(calls, 3);
});

test('compilation, test and unknown-plugin failures are not retried', async () => {
	for (const message of ['COMPILATION ERROR', 'There are test failures', "No plugin found for prefix 'typo'"]) {
		let calls = 0;
		await assert.rejects(withMavenRetry(async () => {
			calls++;
			throw new Error(message);
		}));
		assert.equal(calls, 1);
	}
});

test('resolution state resets after each attempt', async () => {
	let calls = 0;
	await assert.rejects(withMavenRetry(async (_, output) => {
		calls++;
		if (calls === 1) output('Could not transfer metadata example');
		throw new Error(calls === 1 ? 'resolution failed' : 'COMPILATION ERROR');
	}, { sleep: async () => {} }), /COMPILATION ERROR/);
	assert.equal(calls, 2);
});

test('cached repository failures and large chunks trigger a retry', async () => {
	for (const message of [
		'was cached in the local repository, resolution will not be reattempted until updates are forced',
		'Could not transfer artifact example' + ' '.repeat(20000),
	]) {
		const calls = [];
		await withMavenRetry(async (args, output) => {
			calls.push(args);
			if (calls.length === 1) {
				output(message);
				throw new Error('Maven failed');
			}
		}, { sleep: async () => {} });
		assert.deepEqual(calls, [[], ['-U']]);
	}
});

test('compilation and test failures take precedence over earlier transfer failures', async () => {
	for (const message of ['COMPILATION ERROR', 'There are test failures']) {
		let calls = 0;
		const failure = new Error(message);
		await assert.rejects(withMavenRetry(async (_, output) => {
			calls++;
			output('Could not transfer metadata example');
			throw failure;
		}, { sleep: async () => {} }), (error) => error === failure);
		assert.equal(calls, 1);
	}
});

test('informational output does not suppress a later repository retry', async () => {
	let calls = 0;
	await withMavenRetry(async (_, output) => {
		if (++calls === 1) {
			output('[INFO] COMPILATION ERROR example\n');
			throw new Error('Could not transfer artifact example');
		}
	}, { sleep: async () => {} });
	assert.equal(calls, 2);
});

test('Maven error lines suppress retries even across output chunks', async () => {
	let calls = 0;
	await assert.rejects(withMavenRetry(async (_, output) => {
		calls++;
		output('Could not transfer metadata example\n[ERR');
		output('OR] COMPILATION ERROR :');
		throw new Error('Maven failed');
	}, { sleep: async () => {} }), /Maven failed/);
	assert.equal(calls, 1);
});
