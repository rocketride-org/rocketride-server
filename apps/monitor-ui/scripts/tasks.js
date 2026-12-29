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
 * Monitor UI Build Module
 *
 * Server monitoring dashboard — connections, tasks, activity.
 */
const path = require('path');
const { readdir } = require('node:fs/promises');
const { createAppModule } = require('../../../scripts/lib/appModule');
const { execCommand, NODE_TEST_CONCURRENCY_ARGS } = require('../../../scripts/lib');

const APP_ROOT = path.join(__dirname, '..');
const SRC_DIR = path.join(APP_ROOT, 'src');
// tsx and the stylesheet stub live in apps/shared: the tests run from there
const SHARED_ROOT = path.join(APP_ROOT, '..', 'shared');

const mod = createAppModule({
	name: 'monitor-ui',
	description: 'Server Monitor Application',
	appRoot: APP_ROOT,
});

// monitor-ui:test — node:test (via tsx) over src/**/*.test.ts, the pure
// decisions of the engine map pages (what a filter matches, what a count
// counts, what is kept across an account change). The tested modules import
// the shell barrel, so the stylesheets it pulls are stubbed (stub-css, as
// playground-ui:test does); the shell is the real one, which loads the SDK's
// built entry, so the SDK is compiled first (as shared:test does). Runs
// under test targets, never as a build step.
mod.actions.push({
	name: 'monitor-ui:test-run',
	action: () => ({
		description: 'Test monitor-ui',
		run: async (_ctx, task) => {
			const testFiles = (await readdir(SRC_DIR, { recursive: true }))
				.filter((f) => f.endsWith('.test.ts'))
				.map((f) => path.join(SRC_DIR, f));
			// The suite is tracked source: none found is a broken checkout, never an app without tests
			if (testFiles.length === 0) {
				throw new Error(`No monitor-ui test files found under ${SRC_DIR}: expected at least one *.test.ts`);
			}
			const args = [
				'--require',
				'./scripts/stub-css.cjs',
				'--import',
				'tsx',
				'--test',
				...NODE_TEST_CONCURRENCY_ARGS,
				'--test-reporter=spec',
				...testFiles,
			];
			await execCommand('node', args, { task, cwd: SHARED_ROOT });
		},
	}),
});
mod.actions.push({
	name: 'monitor-ui:test',
	action: () => ({
		description: 'Testing monitor-ui',
		steps: ['client-typescript:build', 'monitor-ui:test-run'],
	}),
});

module.exports = mod;
