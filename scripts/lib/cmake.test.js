/**
 * Tests for the CMake argument helpers (cmake.js).
 *
 * Run:
 *     node --test scripts/lib/cmake.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');

const { getParallelJobs, getBuildArgs } = require('./cmake');

/** Run fn with CMAKE_BUILD_PARALLEL_LEVEL set to value (undefined = unset). */
function withLevel(value, fn) {
	const had = Object.prototype.hasOwnProperty.call(process.env, 'CMAKE_BUILD_PARALLEL_LEVEL');
	const before = process.env.CMAKE_BUILD_PARALLEL_LEVEL;
	if (value === undefined) delete process.env.CMAKE_BUILD_PARALLEL_LEVEL;
	else process.env.CMAKE_BUILD_PARALLEL_LEVEL = value;
	try {
		return fn();
	} finally {
		if (had) process.env.CMAKE_BUILD_PARALLEL_LEVEL = before;
		else delete process.env.CMAKE_BUILD_PARALLEL_LEVEL;
	}
}

test('getParallelJobs takes CMAKE_BUILD_PARALLEL_LEVEL when it names a count', () => {
	assert.strictEqual(
		withLevel('4', getParallelJobs),
		4,
		'the variable cmake itself documents is what a build should run at'
	);
	assert.strictEqual(withLevel('1', getParallelJobs), 1);
});

test('getParallelJobs ignores a value that is not a job count', () => {
	const cpus = os.cpus().length || 4;
	for (const value of ['0', '-4', '1.5', 'four', '', ' ']) {
		assert.strictEqual(
			withLevel(value, getParallelJobs),
			cpus,
			`${JSON.stringify(value)} is not a job count, so it falls back to the CPU count`
		);
	}
});

test('getParallelJobs ignores a count past the ceiling rather than failing the build', () => {
	const cpus = os.cpus().length || 4;

	// cmake refuses a huge --parallel outright ("The value is too large"), so
	// passing one through would fail the build; the ceiling turns a typo of a
	// few extra digits into an ordinary build
	assert.strictEqual(withLevel('513', getParallelJobs), cpus);
	assert.strictEqual(withLevel('100000', getParallelJobs), cpus);
	assert.strictEqual(withLevel(String(2 ** 31), getParallelJobs), cpus);

	// The ceiling itself is still a count
	assert.strictEqual(withLevel('512', getParallelJobs), 512);
});

test('getParallelJobs is unchanged when the variable is unset', () => {
	assert.strictEqual(withLevel(undefined, getParallelJobs), os.cpus().length || 4);
});

test('getBuildArgs passes the capped count to cmake', () => {
	const args = withLevel('4', () => getBuildArgs('/b', 'Release'));
	assert.deepStrictEqual(args, ['--build', '/b', '--config', 'Release', '--parallel', '4']);
});

test('getBuildArgs still passes the CPU count with the variable unset', () => {
	const args = withLevel(undefined, () => getBuildArgs('/b', 'Release'));
	assert.deepStrictEqual(args, ['--build', '/b', '--config', 'Release', '--parallel', String(os.cpus().length || 4)]);
});

test('getBuildArgs leaves --parallel out for a target that asked for no jobs', () => {
	const args = withLevel('4', () => getBuildArgs('/b', 'Release', { target: 'engine', jobs: 0 }));
	assert.deepStrictEqual(args, ['--build', '/b', '--config', 'Release', '--target', 'engine']);
});

test('getBuildArgs names several targets after one --target', () => {
	const args = withLevel('4', () =>
		getBuildArgs('/b', 'Release', { target: ['core_tests', 'infra_tests'], jobs: 0 })
	);
	assert.deepStrictEqual(args, ['--build', '/b', '--config', 'Release', '--target', 'core_tests', 'infra_tests']);
});
