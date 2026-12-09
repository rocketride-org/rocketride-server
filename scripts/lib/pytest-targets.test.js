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

// The targets take runPytest and execCommand from the shared library when they
// load, so the stand-ins replace them before any target is required
lib.runPytest = async ({ extraArgs = [] }) => {
	runs.push(extraArgs);
	return { skipped: false };
};
lib.execCommand = async () => {};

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
	// The action, found in its module's table as the builder's registry finds it
	const mod = require(path.join(__dirname, '..', '..', tasksFile));
	const def = mod.actions.find((action) => action.name === name);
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
	['packages/client-typescript/scripts/tasks.js', 'client-typescript:cli-parity'],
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
