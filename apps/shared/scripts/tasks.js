// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * shared package tasks.
 *
 * Exposes:
 *   shared:test — builds the TS client SDK (client-typescript:build), then
 *                    typechecks the explorer library's suites
 *                    (tsconfig.test.json) and runs node:test against script
 *                    helpers and TSX component smoke tests (shared:test-run).
 *                    Test files are co-located with their subject and
 *                    discovered recursively.
 *
 * Builds run shared:check-gallery-tokens and shared:check-agent-files, which are
 * SELF-HEALING locally: a stale file is regenerated in place and the build continues — a
 * developer's build must never fail over a file a script can write. Under
 * CI (process.env.CI) the same tasks run the strict --check instead, so
 * committed drift still fails the pipeline and names the remedy.
 * shared:test runs under test targets, never as a build step: a normal
 * build must not stream unit-test output.
 */
const path = require('path');
const { readdir } = require('node:fs/promises');
const { execCommand, execLocalBin, NODE_TEST_CONCURRENCY_ARGS } = require('../../../scripts/lib');

// apps/shared (one level up from this file)
const APP_ROOT = path.join(__dirname, '..');
const SCRIPTS_DIR = path.join(APP_ROOT, 'scripts');
const SRC_DIR = path.join(APP_ROOT, 'src');

function makeTestAction() {
	return {
		description: 'Testing shared',
		run: async (ctx, task) => {
			// Pass explicit paths: `scripts` arg breaks on Node 26, `*.test.mjs` glob breaks on Node 20.
			const scriptTests = (await readdir(SCRIPTS_DIR))
				.filter((f) => f.endsWith('.test.mjs'))
				.map((f) => path.join('scripts', f));
			// Both extensions: pure-logic suites are .test.ts, component suites .test.tsx.
			const componentTests = (await readdir(SRC_DIR, { recursive: true }))
				.filter((f) => f.endsWith('.test.tsx') || f.endsWith('.test.ts'))
				.map((f) => path.join('src', f));
			const testFiles = [...scriptTests, ...componentTests];

			if (testFiles.length === 0) {
				task.output = 'No shared test files found';
				return;
			}

			// tsx erases types rather than checking them, and the package
			// program (tsconfig.json) excludes every *.test.ts(x), so the
			// explorer suites would run under no typechecker at all.
			// tsconfig.test.json is the second program that covers them, as
			// apps/sql-ui/tsconfig.test.json does for sql-ui:test.
			await execLocalBin('tsc', ['-p', 'tsconfig.test.json', '--noEmit'], { task, cwd: APP_ROOT });

			// stub-css: no-op loader for stylesheet imports the shell barrel
			// side-effect-pulls (Tabulator CSS) — node cannot execute CSS.
			// stub-shell: runtime stand-in for the 'shell'/'rocketride'
			// platform modules, which only exist inside a running shell.
			// './' prefix required: a bare relative path in --require is
			// resolved as a package name, not a file.
			await execCommand(
				'node',
				[
					'--require',
					'./scripts/stub-css.cjs',
					'--require',
					'./scripts/stub-shell.cjs',
					'--import',
					'tsx',
					'--test',
					...NODE_TEST_CONCURRENCY_ARGS,
					'--test-reporter=spec',
					...testFiles,
				],
				{ task, cwd: APP_ROOT }
			);
		},
	};
}

/**
 * Regenerates a generated source file (write mode), or verifies the
 * committed file matches a fresh generation.
 *
 * SELF-HEALING outside CI: check mode regenerates in place instead of
 * failing — a local build must never die over a generated file a script
 * can write (it broke two builds in one day before this). CI keeps the
 * strict --check so committed drift still fails the pipeline.
 *
 * @param {string} script - The generator, under scripts/.
 * @param {string} what - What it generates, for the task's description.
 * @param {boolean} check - true = gate (strict in CI, self-heal locally),
 *                          false = always write the file.
 */
function makeGenerateAction(script, what, check) {
	const strict = check && !!process.env.CI;
	return {
		description: strict
			? `Verifying ${what}`
			: check ? `Refreshing ${what} (self-healing)` : `Generating ${what}`,
		run: async (ctx, task) => {
			const args = [`scripts/${script}`];
			if (strict) args.push('--check');
			await execCommand('node', args, { task, cwd: APP_ROOT });
		},
	};
}

const makeGalleryTokensAction = (check) =>
	makeGenerateAction('generate-gallery-tokens.mjs', 'gallery token map', check);
const makeAgentFilesAction = (check) =>
	makeGenerateAction('generate-agent-files.mjs', 'agent starter nodes and guides', check);

module.exports = {
	name: 'shared',
	description: 'RocketRide shared source library',
	actions: [
		// Internal action (no description — not shown in builder --help)
		{ name: 'shared:test-run', action: makeTestAction },
		{
			// Standalone test entry: compile the TS client SDK first, as
			// shell:test does. 'rocketride' is not stubbed (stub-shell.cjs):
			// the Desktop suites (DesktopAppCard) and the Assets model load its
			// runtime entry, which is the SDK's built dist, absent on a fresh clone.
			name: 'shared:test',
			action: () => ({
				description: 'Testing shared',
				steps: ['client-typescript:build', 'shared:test-run'],
			}),
		},
		{ name: 'shared:gen-gallery-tokens', action: () => makeGalleryTokensAction(false) },
		{ name: 'shared:check-gallery-tokens', action: () => makeGalleryTokensAction(true) },
		{ name: 'shared:gen-agent-files', action: () => makeAgentFilesAction(false) },
		{ name: 'shared:check-agent-files', action: () => makeAgentFilesAction(true) },
	],
};
