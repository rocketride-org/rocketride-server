// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Every pytest target honours `--pytest-pattern`: it runs pytest with the
 * pattern as its last `-k`, after the `--pytest` values it was given. The
 * targets' pytest runs are recorded instead of started.
 *
 * Run:
 *     node --test scripts/lib/pytest-targets.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const lib = require('./index');

// Every pytest run a target asks for, recorded instead of started
const runs = [];

// The folder or file each of those runs collects, in the same order
const collected = [];

// Every other command a target runs: its arguments and options, recorded instead of started
const commands = [];

// What the stand-in answers a collection with (the slow tests' listing): what pytest -q --collect-only prints for
// one slow case out of five, unless a case sets another
const ONE_SLOW_CASE = 'tests/ai/x/test_x.py::test_one\n\n1/5 tests collected (4 deselected) in 0.01s\n';
let listingOutput = ONE_SLOW_CASE;

// The targets take runPytest and execCommand from the shared library when they
// load, so the stand-ins replace them before any target is required
lib.runPytest = async ({ testsDir, extraArgs = [] }) => {
	runs.push(extraArgs);
	collected.push(testsDir);
	return { skipped: false };
};
lib.execCommand = async (command, args = [], opts = {}) => {
	commands.push({ args, opts });
	return opts.collect ? listingOutput : { stdout: '', stderr: '', code: 0 };
};

/**
 * Run one target's pytest action with the given builder options.
 *
 * @param {string} tasksFile  The target's tasks file, relative to the repository root.
 * @param {string} name       The pytest action's registered name.
 * @param {object} options    Builder options, as the command line sets them.
 * @param {string} [bracket]  The test-server bracket the action reads, if any.
 * @returns {Promise<string[]>} The extra arguments of the action's first pytest run.
 */
async function firstRunArgs(tasksFile, name, options, bracket) {
	// Only this action's runs are read
	runs.length = 0;
	// The action, found in its module's table as the builder's registry finds it: a tasks file
	// exports one module, or several (the server's exports the engine's beside its own)
	const exported = require(path.join(__dirname, '..', '..', tasksFile));
	const mods = Array.isArray(exported) ? exported : [exported];
	const def = mods.flatMap((mod) => mod.actions).find((action) => action.name === name);
	// Run it beside the server its test bracket would have started
	const ctx = { options, brackets: bracket ? { [bracket]: { serverUri: 'http://localhost:1' } } : {} };
	await def.action(options).run(ctx, { output: '' });
	return runs[0];
}

// Each pytest target: its tasks file, its pytest action, and the bracket that action reads
const TARGETS = [
	['packages/ai/scripts/tasks.js', 'ai:run-pytest'],
	['packages/client-python/scripts/tasks.js', 'client-python:run-pytest', 'py-test-server'],
	['packages/client-mcp/scripts/tasks.js', 'client-mcp:run-pytest', 'mcp-test-server'],
	['packages/server/scripts/tasks.js', 'server:run-rocketlib-test'],
];

for (const [tasksFile, name, bracket] of TARGETS) {
	test(`${name} passes --pytest-pattern as its last -k, after the --pytest values`, async () => {
		// A --pytest value and a pattern with spaces, as the command line gives them
		const options = { pytest: ['-x'], pytestPattern: 'start and not slow' };
		const args = await firstRunArgs(tasksFile, name, options, bracket);
		// The --pytest value is kept, and the pattern follows it as one argument
		assert.ok(args.includes('-x'));
		assert.deepStrictEqual(args.slice(-2), ['-k', 'start and not slow']);
	});

	test(`${name} adds no -k without --pytest-pattern`, async () => {
		const args = await firstRunArgs(tasksFile, name, {}, bracket);
		assert.ok(!args.includes('-k'));
	});
}

/**
 * Run one of the ai package's pytest actions with the given builder options; the main pass's arguments, the
 * folder it collects and every other command it ran.
 *
 * @param {object} options  Builder options, as the command line sets them.
 * @param {string} [name]   The action: ai:run-pytest-full (the long-running tests, the slow ones among them)
 *                          unless another is named.
 * @returns {Promise<{ main: string[], dir: string, commands: Array<{ args: string[], opts: object }> }>}
 */
async function runAiPytest(options, name = 'ai:run-pytest-full') {
	runs.length = 0;
	collected.length = 0;
	commands.length = 0;
	const mod = require(path.join(__dirname, '..', '..', 'packages/ai/scripts/tasks.js'));
	const def = mod.actions.find((action) => action.name === name);
	await def.action(options).run({ options, brackets: {} }, { output: '' });
	return { main: runs[0], dir: collected[0], commands: commands.slice() };
}

// The doors' tests, as the ai package's tasks name the folder
const DOORS_DIR = path.join(__dirname, '..', '..', 'packages', 'ai', 'tests', 'ai', 'egress', 'doors');
const AI_TESTS_DIR = path.join(__dirname, '..', '..', 'packages', 'ai', 'tests');

test('ai:run-pytest runs the quick tests: no slow or full case, no doors folder, no slow phase', async () => {
	const { main, dir, commands: ran } = await runAiPytest({}, 'ai:run-pytest');
	assert.strictEqual(path.resolve(dir), path.resolve(AI_TESTS_DIR));
	assert.ok(indexOfRun(main, ['-m', 'not slow and not full']) >= 0);
	const ignored = main[main.indexOf('--ignore') + 1];
	assert.strictEqual(path.resolve(ignored), path.resolve(DOORS_DIR));
	assert.ok(main.includes('--cov'), 'the quick tests measure coverage');
	assert.ok(!ran.some(({ args }) => args.includes('--collect-only')), 'no slow test is listed');
});

test('ai:run-pytest collects a path the caller names, the doors folder included', async () => {
	const { main } = await runAiPytest({ pytest: ['-x', 'tests/ai/egress/doors/test_values.py'] }, 'ai:run-pytest');
	assert.ok(!main.includes('--ignore'));
});

test('ai:run-pytest-full runs the cases marked full, then lists the slow ones, both without the doors', async () => {
	const { main, dir, commands: ran } = await runAiPytest({});
	assert.strictEqual(path.resolve(dir), path.resolve(AI_TESTS_DIR));
	assert.ok(indexOfRun(main, ['-m', 'full and not slow']) >= 0);
	assert.ok(main.includes('--no-cov') && !main.includes('--cov'), 'the quick run keeps its coverage report');
	const { args } = ran.find(({ args: listed }) => listed.includes('--collect-only'));
	assert.strictEqual(path.resolve(args[args.indexOf('--ignore') + 1]), path.resolve(DOORS_DIR));
});

test('ai:run-pytest-doors runs the doors folder, its slow cases after the others', async () => {
	const { main, dir, commands: ran } = await runAiPytest({}, 'ai:run-pytest-doors');
	assert.strictEqual(path.resolve(dir), path.resolve(DOORS_DIR));
	assert.ok(indexOfRun(main, ['-m', 'not slow']) >= 0);
	assert.ok(!main.includes('--ignore'));
	const { args } = ran.find(({ args: listed }) => listed.includes('--collect-only'));
	assert.ok(args.some((arg) => path.resolve(arg) === path.resolve(DOORS_DIR)), 'the listing is of the doors folder');
	assert.ok(indexOfRun(args, ['-m', 'slow']) >= 0);
});

/** The index in args of the first occurrence of the run of values in seq, or -1. */
function indexOfRun(args, seq) {
	return args.findIndex((_, i) => seq.every((value, j) => args[i + j] === value));
}

// Options a caller gives through --pytest: verbosity, which no slow command takes, and two the slow processes keep
const CALLER = ['-v', '-q', '--sys-modules-guard=report', '-x'];

// The listing: no coverage, no options from addopts or the environment, no caller verbosity, the pattern as its -k
test('ai:run-pytest-full lists the slow tests in one format, with the caller selection', async () => {
	process.env.PYTEST_ADDOPTS = '-v';
	try {
		const { commands: ran } = await runAiPytest({ pytest: CALLER, pytestPattern: 'memory and not text' });
		const listing = ran.find(({ args }) => args.includes('--collect-only'));
		assert.ok(listing, 'the slow tests were listed');
		const { args, opts } = listing;
		assert.ok(indexOfRun(args, ['-m', 'slow']) >= 0);
		assert.ok(args.includes('--no-cov'));
		assert.ok(indexOfRun(args, ['-o', 'addopts=']) >= 0);
		assert.ok(!args.includes('-v'));
		assert.strictEqual(args.filter((arg) => arg === '-q').length, 1, 'its own -q only');
		assert.ok(args.includes('--sys-modules-guard=report') && args.includes('-x'));
		assert.deepStrictEqual(args.slice(-2), ['-k', 'memory and not text']);
		assert.strictEqual(opts.env.PYTEST_ADDOPTS, undefined);
	} finally {
		delete process.env.PYTEST_ADDOPTS;
	}
});

// Each slow process: its file from the package, the caller's options, no -k, coverage or caller verbosity
test('ai:run-pytest-full runs each slow test in a process of its own', async () => {
	const { commands: ran } = await runAiPytest({ pytest: CALLER, pytestPattern: 'memory' });
	const processes = ran.filter(({ args }) => args.some((arg) => arg.endsWith('::test_one')));
	assert.strictEqual(processes.length, 1, 'one process for the one slow case');
	const { args } = processes[0];
	const target = args.find((arg) => arg.endsWith('::test_one'));
	assert.ok(path.isAbsolute(target.split('::')[0]), `an absolute file: ${target}`);
	assert.ok(target.split('::')[0].endsWith(path.join('packages', 'ai', 'tests', 'ai', 'x', 'test_x.py')));
	assert.ok(indexOfRun(args, ['-m', 'slow']) >= 0);
	assert.ok(args.includes('--no-cov'));
	assert.ok(args.includes('--sys-modules-guard=report') && args.includes('-x'));
	assert.ok(!args.includes('-k'));
	assert.ok(!args.includes('-q'));
});

// A listing in another format, or no output at all, must stop the step instead of running no slow test
test('ai:run-pytest-full stops on a slow listing it cannot read', async () => {
	try {
		// What a listing prints when something made it verbose: a tree, not node ids
		listingOutput = '<Module test_x.py>\n  <Function test_one>\n\n1/5 tests collected (4 deselected) in 0.01s\n';
		await assert.rejects(runAiPytest({}), /listing could not be read/);
		listingOutput = undefined;
		await assert.rejects(runAiPytest({}), /listing could not be read/);
	} finally {
		listingOutput = ONE_SLOW_CASE;
	}
});
