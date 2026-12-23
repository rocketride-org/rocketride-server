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
 * Vector UI Build Module
 *
 * Vector Explorer — saved connections to the vector stores in your pipelines.
 */
const path = require('path');
const { existsSync } = require('node:fs');
const { readdir } = require('node:fs/promises');
const { createAppModule } = require('../../../scripts/lib/appModule');
const { execCommand, execLocalBin } = require('../../../scripts/lib');

const APP_ROOT = path.join(__dirname, '..');
const TESTS_DIR = path.join(APP_ROOT, 'tests');

const mod = createAppModule({
	name: 'vector-ui',
	description: 'Vector Explorer Application',
	appRoot: APP_ROOT,
	dev: true,
});

// vector-ui:test — typechecks tests/ with src/ (tsconfig.test.json), then runs
// node:test through tsx over tests/*.test.ts(x), with stub-shell.cjs standing
// in for the platform modules. A missing or empty tests/ fails: in CI a clean
// return would report the suite green while nothing ran.
mod.actions.push({
	name: 'vector-ui:test',
	action: () => ({
		description: 'Test vector-ui',
		run: async (_ctx, task) => {
			if (!existsSync(TESTS_DIR)) {
				throw new Error(
					`No tests/ directory at ${TESTS_DIR}: vector-ui's suite is tracked source and must be present`
				);
			}
			const testFiles = (await readdir(TESTS_DIR, { recursive: true }))
				.filter((f) => f.endsWith('.test.ts') || f.endsWith('.test.tsx'))
				.map((f) => path.join('tests', f));
			if (testFiles.length === 0) {
				throw new Error('No vector-ui test files found under tests/: expected at least one *.test.ts(x)');
			}
			await execLocalBin('tsc', ['-p', 'tsconfig.test.json', '--noEmit'], { task, cwd: APP_ROOT });
			// './' prefix required: a bare relative path in --require resolves as a package name.
			await execCommand(
				'node',
				['--require', './scripts/stub-shell.cjs', '--import', 'tsx', '--test', '--test-reporter=spec']
					.concat(testFiles),
				{ task, cwd: APP_ROOT }
			);
		},
	}),
});

module.exports = mod;
