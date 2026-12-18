/**
 * Data Toolchain UI Build Module
 *
 * React-based data toolchain interface application.
 */
const path = require('path');
const { readdir } = require('node:fs/promises');
const { execCommand } = require('../../../scripts/lib');
const { createAppModule } = require('../../../scripts/lib/appModule');

const APP_ROOT = path.join(__dirname, '..');

const appModule = createAppModule({
	name: 'rocket-ui',
	description: 'Data Toolchain Interface Application',
	appRoot: APP_ROOT,
	dev: true,
});

/**
 * Runs node:test over rocket-ui's test files: the long-running ones (`*.full.test.*`, whose cases real
 * elapsed time decides) or every other one.
 *
 * @param {object} task - The builder task, for output.
 * @param {boolean} full - True: only the `*.full.test.*` files; false: every other test file.
 * @returns {Promise<void>} Resolves when every file passed.
 */
async function runTests(task, full) {
	const testFiles = (await readdir(path.join(APP_ROOT, 'src'), { recursive: true }))
		// Both extensions: pure-logic suites are .test.ts, component suites .test.tsx (as shared:test)
		.filter((f) => f.endsWith('.test.ts') || f.endsWith('.test.tsx'))
		.filter((f) => /\.full\.test\./.test(path.basename(f)) === full)
		.map((f) => path.join('src', f));
	if (testFiles.length === 0) {
		task.output = full ? 'No long-running rocket-ui test files' : 'No rocket-ui test files';
		return;
	}
	// stub-css: the shell barrel imports stylesheets, which node cannot load
	const preload = ['--require', '../shared/scripts/stub-css.cjs'];
	await execCommand('node', [...preload, '--import', 'tsx', '--test', '--test-reporter=spec', ...testFiles], {
		task,
		cwd: APP_ROOT,
	});
}

appModule.actions.push({
	name: 'rocket-ui:test',
	action: () => ({
		description: 'Testing rocket-ui',
		run: async (ctx, task) => runTests(task, false),
	}),
});

// rocket-ui:test-full: the long-running tests first (the *.full.test.* files), then everything rocket-ui:test runs
appModule.actions.push({
	name: 'rocket-ui:test-full:long',
	action: () => ({ run: async (ctx, task) => runTests(task, true) }),
});
appModule.actions.push({
	name: 'rocket-ui:test-full',
	action: () => ({
		description: 'Testing rocket-ui, the long-running tests first',
		steps: ['rocket-ui:test-full:long', 'rocket-ui:test'],
	}),
});

module.exports = appModule;
