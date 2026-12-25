/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Build tasks for rocketride (TypeScript client)
 *
 * Commands:
 *   build  - Compile TypeScript and create package
 *   clean  - Remove build artifacts
 *   test   - Run tests (all but the *.full.test.* files)
 *   test-full - Run the *.full.test.* files (real time decides them), then test
 *   freeze - Mint/replace the contract floor for the current package version
 *   check  - Verify the contract floors are current & unbroken (no writes)
 *   regen  - Regenerate derived contract artifacts from the immutable floors
 */
const path = require('path');
const { glob } = require('glob');
const {
	execCommand,
	execLocalBin,
	removeDirs,
	removeDirAndParents,
	PROJECT_ROOT,
	BUILD_ROOT,
	DIST_ROOT,
	exists,
	mkdir,
	syncDir,
	formatSyncStats,
	writeFile,
	startServer,
	stopServer,
	bracket,
	parallel,
	hasSourceChanged,
	saveSourceHash,
	setState,
	parseServerAddress,
	runPytest,
	capXdistArgs,
	pytestPatternArgs,
} = require('../../../scripts/lib');
const { stripDtsDir } = require('../../../scripts/lib/stripDts');

const PACKAGE_DIR = path.join(__dirname, '..');
const SRC_DIR = path.join(PACKAGE_DIR, 'src');
const LOCAL_DIST = path.join(PACKAGE_DIR, 'dist');
const PACKAGE_DIST = path.join(DIST_ROOT, 'clients', 'typescript');
const SERVER_STATIC_DIR = path.join(DIST_ROOT, 'server', 'static', 'clients', 'typescript');

// State key for source fingerprint
const SRC_HASH_KEY = 'client-typescript.srcHash';

// Cache fingerprint result for this build session
let cachedFingerprint = null;

/**
 * Check if TypeScript source has changed since last build.
 * Caches result for the session to avoid redundant checks.
 */
async function checkSourceChanged() {
	if (cachedFingerprint === null) {
		cachedFingerprint = await hasSourceChanged(SRC_DIR, SRC_HASH_KEY);
	}
	return cachedFingerprint;
}

/**
 * Save the source hash after successful build.
 */
async function saveCompileHash() {
	if (cachedFingerprint) {
		await saveSourceHash(SRC_HASH_KEY, cachedFingerprint.hash);
	}
}

// ============================================================================
// Action Factories
// ============================================================================

function makeSyncVersionAction() {
	return {
		run: async (ctx, task) => {
			const fs = require('fs');
			const pkgJson = JSON.parse(fs.readFileSync(path.join(PACKAGE_DIR, 'package.json'), 'utf8'));
			const version = pkgJson.version;

			const constantsPath = path.join(SRC_DIR, 'client', 'constants.ts');
			const content = fs.readFileSync(constantsPath, 'utf8');
			const pattern = /export const SDK_VERSION\s*(?::\s*string\s*)?=\s*['"`][^'"`]*['"`]/;
			if (!pattern.test(content)) {
				throw new Error(`SDK_VERSION declaration not found in ${constantsPath}`);
			}
			const updated = content.replace(pattern, `export const SDK_VERSION = '${version}'`);

			if (content !== updated) {
				fs.writeFileSync(constantsPath, updated, 'utf8');
				task.output = `Synced SDK_VERSION to ${version}`;
			} else {
				task.output = `SDK_VERSION already ${version}`;
			}
		},
	};
}

function makeCompileCjsAction() {
	return {
		run: async (ctx, task) => {
			const { changed } = await checkSourceChanged();
			const outputExists = await exists(path.join(LOCAL_DIST, 'cjs'));
			if (!changed && outputExists) {
				task.output = 'No changes detected';
				return;
			}
			await execLocalBin('tsc', ['-p', 'tsconfig.cjs.json'], { task, cwd: PACKAGE_DIR });
		},
	};
}

function makeCompileEsmAction() {
	return {
		run: async (ctx, task) => {
			const { changed } = await checkSourceChanged();
			const outputExists = await exists(path.join(LOCAL_DIST, 'esm'));
			if (!changed && outputExists) {
				task.output = 'No changes detected';
				return;
			}
			await execLocalBin('tsc', ['-p', 'tsconfig.esm.json'], { task, cwd: PACKAGE_DIR });
		},
	};
}

function makeGenerateTypesAction() {
	return {
		run: async (ctx, task) => {
			const { changed } = await checkSourceChanged();
			const outputExists = await exists(path.join(LOCAL_DIST, 'types'));
			if (!changed && outputExists) {
				task.output = 'No changes detected';
				return;
			}
			await execLocalBin('tsc', ['-p', 'tsconfig.types.json'], { task, cwd: PACKAGE_DIR });
			// Strip private/protected members from the emitted declarations so the
			// public .d.ts surface is structural (no nominal implementation brands
			// leaking to consumers or into the frozen shell-api contract).
			const ts = require(require.resolve('typescript', { paths: [PACKAGE_DIR] }));
			const stripped = stripDtsDir(path.join(LOCAL_DIST, 'types'), ts);
			task.output = `Compiled declarations; stripped non-public members from ${stripped} file(s)`;
		},
	};
}

function makeCompileCliAction() {
	return {
		run: async (ctx, task) => {
			const { changed } = await checkSourceChanged();
			const outputExists = await exists(path.join(LOCAL_DIST, 'cli'));
			if (!changed && outputExists) {
				task.output = 'No changes detected';
				return;
			}
			await execLocalBin('tsc', ['-p', 'tsconfig.cli.json'], { task, cwd: PACKAGE_DIR });
		},
	};
}

function makePostBuildAction() {
	return {
		run: async (ctx, task) => {
			// Create package.json for CJS subdirectory
			const cjsDir = path.join(LOCAL_DIST, 'cjs');
			if (await exists(cjsDir)) {
				await writeFile(path.join(cjsDir, 'package.json'), JSON.stringify({ type: 'commonjs' }, null, 2));
			}

			// Create package.json for ESM subdirectory
			const esmDir = path.join(LOCAL_DIST, 'esm');
			if (await exists(esmDir)) {
				await writeFile(path.join(esmDir, 'package.json'), JSON.stringify({ type: 'module' }, null, 2));
			}

			// Save source hash for future builds
			await saveCompileHash();

			task.output = 'Created module type markers';
		},
	};
}

function makeCreateNpmPackageAction() {
	return {
		run: async (ctx, task) => {
			// Check if source changed (reuse same hash as compile)
			const { changed } = await checkSourceChanged();

			// Check if package already exists
			const files = await glob('*.tgz', { cwd: PACKAGE_DIST, nodir: true });

			if (!changed && files.length > 0) {
				task.output = 'No changes detected';
				return;
			}

			// Contract gate: a surface that breaks any frozen floor must never be
			// packaged. --floors compiles the conformance file only, so additive
			// work-in-progress still packs; only removals/narrowings fail here.
			task.output = 'Checking contract floors...';
			await execCommand('node', [path.join(__dirname, 'freeze-client-api.js'), '--floors'], {
				task,
				cwd: PACKAGE_DIR,
			});

			await mkdir(PACKAGE_DIST);
			await execCommand('npm', ['pack', '--pack-destination', PACKAGE_DIST], { task, cwd: PACKAGE_DIR });
		},
	};
}

function makeCopyToServerStaticAction() {
	return {
		run: async (ctx, task) => {
			const stats = await syncDir(PACKAGE_DIST, SERVER_STATIC_DIR, { pattern: '*.tgz', package: true });
			task.output = formatSyncStats(stats);
		},
	};
}

function makeGenPipelineRefAction() {
	return {
		run: async (ctx, task) => {
			await execCommand('node', [path.join(__dirname, 'gen-pipeline-ref.mjs')], { task, cwd: PACKAGE_DIR });
		},
	};
}

function makeStartTestServerAction(options = {}) {
	return {
		run: async (ctx, task) => {
			// Check for --taskserver from CLI options or direct options
			const taskserver = options.taskserver || ctx.options?.taskserver;
			// The key the SERVER authenticates — the live suites must present
			// this exact credential, so it rides the bracket to run-jest (the
			// URI already does; a workspace .env's key must never outrank it).
			const apikey = process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY';
			if (taskserver) {
				const parsed = parseServerAddress(taskserver);
				ctx.port = parsed.port;
				task.output = `Using existing server at ${parsed.uri}`;
				return { port: parsed.port, server: null, serverUri: parsed.uri, apikey };
			}

			task.output = 'Starting server...';
			let taskComplete = false;
			const result = await startServer({
				script: 'ai/eaas.py',
				trace: options.trace,
				logName: 'client-typescript',
				verbose: ctx.options?.verbose,
				basePort: 30000,
				// CI for fork PRs doesn't have repo secrets; the integration tests
				// expect a shared API key between server and client. Default to the
				// same local-dev key used by tests when ROCKETRIDE_APIKEY is unset.
				env: {
					// The server's own key (RR_APIKEY); the tests send it as ROCKETRIDE_APIKEY
					RR_APIKEY: apikey,
				},
				onOutput: (text) => {
					if (taskComplete) return;
					const lines = text.trim().split('\n');
					if (lines.length > 0) {
						task.output = lines[lines.length - 1];
					}
				},
			});

			ctx.port = result.port;
			task.output = `Server ready on port ${ctx.port}`;
			taskComplete = true;
			return { port: result.port, server: result.server, serverUri: result.uri, apikey };
		},
	};
}

function makeStopTestServerAction() {
	return {
		run: async (ctx, task) => {
			const bracket = ctx.brackets?.['ts-test-server'];
			if (bracket?.server) {
				task.output = 'Stopping server...';
				await stopServer({ server: bracket.server });
				task.output = 'Server stopped';
			} else {
				task.output = 'No server to stop';
			}
		},
	};
}

/**
 * The test files whose cases real elapsed time decides (a measured duration, a fixed wait
 * expected to have run out, a limit on a live server): `*.full.test.*`. client-typescript:test
 * leaves them out; client-typescript:test-full runs them, then client-typescript:test.
 */
const FULL_TEST_PATTERN = '\\.full\\.test\\.';

/**
 * The jest arguments that pick a run's test files.
 *
 * @param {'quick'|'full'} selection - 'full': only the `*.full.test.*` files; 'quick': every other one.
 * @returns {string[]} The arguments.
 */
function jestSelectionArgs(selection) {
	if (selection === 'full') return [`--testPathPattern=${FULL_TEST_PATTERN}`];
	// Given on the command line, the ignore list replaces jest's default, so node_modules is named again
	return ['--testPathIgnorePatterns=/node_modules/', `--testPathIgnorePatterns=${FULL_TEST_PATTERN}`];
}

/**
 * Action factory for one jest run inside the ts-test-server bracket.
 *
 * @param {Object} [options] - Builder options; `options.jest` adds jest arguments.
 * @param {'quick'|'full'} [selection] - Which test files the run takes (jestSelectionArgs).
 * @returns {Object} Action with run method.
 */
function makeRunJestAction(options = {}, selection = 'quick') {
	return {
		run: async (ctx, task) => {
			// Load .env for test configuration
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });

			const bracket = ctx.brackets?.['ts-test-server'];
			if (!bracket?.serverUri) throw new Error('ts-test-server bracket missing — server did not start');
			const serverUri = bracket.serverUri;

			const testEnv = {
				...process.env,
				ROCKETRIDE_URI: serverUri,
				// The server under test OWNS the credential pair. The dotenv
				// load above may have filled ROCKETRIDE_APIKEY from the
				// workspace .env (a developer's real connection) — the live
				// suites must use the key the bracket's server was started
				// with, exactly like the URI.
				ROCKETRIDE_APIKEY: bracket.apikey || process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY',
			};

			const jestArgs = ['--verbose', '--colors', ...jestSelectionArgs(selection)];
			if (options.jest) {
				jestArgs.push(...options.jest);
			}

			await execLocalBin('jest', jestArgs, {
				task,
				cwd: PACKAGE_DIR,
				env: testEnv,
			});
		},
	};
}

/**
 * Action factory for the contract freeze script (scripts/freeze-client-api.js).
 * One factory covers all modes — the flag selects freeze / --check / --regen.
 *
 * @param {string} [flag] - Optional script mode flag.
 * @returns {Function} Action factory for the registry.
 */
function makeContractScriptAction(flag) {
	return () => ({
		run: async (ctx, task) => {
			const script = path.join(__dirname, 'freeze-client-api.js');
			const args = [script];
			if (flag) args.push(flag);
			await execCommand('node', args, { task, cwd: PACKAGE_DIR });
		},
	});
}

/**
 * Action factory for the floor-scoping tests (scripts/contract-floors.test.js):
 * per-major floor selection and CRLF-proof floor reads. Built-in runner only,
 * no toolchain, so it runs ahead of the regen it guards.
 *
 * @returns {Object} Action with run method.
 */
function makeFloorsTestAction() {
	return {
		run: async (ctx, task) => {
			await execCommand('node', ['--test', path.join(__dirname, 'contract-floors.test.js')], {
				task,
				cwd: PACKAGE_DIR,
			});
		},
	};
}

/**
 * Action factory for the CLI parity suite: the Python CLI and this package's CLI
 * run the same cases against a fake server the suite starts itself. pytest runs
 * on the engine interpreter, as client-python:test does.
 *
 * @param {Object} [options]  Builder options (--pytest, --pytest-pattern).
 * @returns {Object} Action with run method.
 */
function makeCliParityAction(options = {}) {
	return {
		run: async (ctx, task) => {
			const serverDir = path.join(DIST_ROOT, 'server');
			const testsDir = path.join(PROJECT_ROOT, 'packages', 'client-common', 'tests', 'parity', 'cli');
			const extraArgs = ['-v', '--rootdir', testsDir];
			// --pytest values pass through as given; a worker count is capped as elsewhere
			if (options.pytest) extraArgs.push(...capXdistArgs(options.pytest));
			// --pytest-pattern goes last, so it wins over a -k given through --pytest
			extraArgs.push(...pytestPatternArgs(options));
			await runPytest({
				engine: path.join(serverDir, 'engine'),
				testsDir,
				extraArgs,
				execOpts: { task, cwd: serverDir },
			});
		},
	};
}

// ============================================================================
// Module Export
// ============================================================================

module.exports = {
	name: 'client-typescript',
	description: 'TypeScript Client SDK',

	// Co-located docs mounts gathered by docs:gather.
	docs: [{ source: 'docs/reference/pipeline', mount: 'reference/pipeline-reference' }],

	actions: [
		// Internal actions
		{ name: 'client-typescript:sync-version', action: makeSyncVersionAction },
		{ name: 'client-typescript:compile-cjs', action: makeCompileCjsAction },
		{ name: 'client-typescript:compile-esm', action: makeCompileEsmAction },
		{ name: 'client-typescript:generate-types', action: makeGenerateTypesAction },
		{ name: 'client-typescript:compile-cli', action: makeCompileCliAction },
		{ name: 'client-typescript:post-build', action: makePostBuildAction },
		{ name: 'client-typescript:create-package', action: makeCreateNpmPackageAction },
		{ name: 'client-typescript:sync', action: makeCopyToServerStaticAction },
		{ name: 'client-typescript:run-jest', action: (options) => makeRunJestAction(options, 'quick') },
		{ name: 'client-typescript:run-jest-full', action: (options) => makeRunJestAction(options, 'full') },
		{ name: 'client-typescript:cli-parity', action: makeCliParityAction },
		{ name: 'client-typescript:gen-pipeline-ref', action: makeGenPipelineRefAction },
		{ name: 'client-typescript:docs-generate', action: () => ({ steps: ['client-typescript:gen-pipeline-ref'] }) },
		{ name: 'client-typescript:freeze-run', action: makeContractScriptAction() },
		{ name: 'client-typescript:check-run', action: makeContractScriptAction('--check') },
		{ name: 'client-typescript:regen-run', action: makeContractScriptAction('--regen') },
		{ name: 'client-typescript:floors-test', action: makeFloorsTestAction },

		// Public actions (have descriptions)
		{
			name: 'client-typescript:build',
			action: () => ({
				description: 'Build client-typescript',
				steps: [
					'client-docs:agent',
					'client-common:stamp',
					'client-typescript:sync-version',
					parallel(
						[
							'client-typescript:compile-cjs',
							'client-typescript:compile-esm',
							'client-typescript:generate-types',
						],
						'Compile sources'
					),
					'client-typescript:compile-cli',
					'client-typescript:post-build',
					'client-typescript:create-package',
					'client-typescript:sync',
					'client-typescript:docs-generate',
				],
			}),
		},
		{
			name: 'client-typescript:test',
			action: (options) => ({
				description: 'Testing client-typescript',
				steps: [
					'server:build',
					parallel(
						['ai:build', 'nodes:build', 'client-python:build', 'client-typescript:build'],
						'Build dependencies'
					),
					bracket({
						name: 'ts-test-server',
						setup: makeStartTestServerAction(options),
						teardown: makeStopTestServerAction(),
						steps: ['client-typescript:run-jest'],
					}),
					'client-typescript:cli-parity',
				],
			}),
		},
		{
			// The long-running tests first (the *.full.test.* files, against a test server of their
			// own), then everything client-typescript:test runs.
			name: 'client-typescript:test-full',
			action: (options) => ({
				description: 'Testing client-typescript, the long-running tests first',
				steps: [
					'server:build',
					parallel(
						['ai:build', 'nodes:build', 'client-python:build', 'client-typescript:build'],
						'Build dependencies'
					),
					bracket({
						name: 'ts-test-server',
						setup: makeStartTestServerAction(options),
						teardown: makeStopTestServerAction(),
						steps: ['client-typescript:run-jest-full'],
					}),
					'client-typescript:test',
				],
			}),
		},
		{
			// Mint (or re-mint) the contract floor for the CURRENT package
			// version: bundles src/client/index.ts into contract/versions/
			// v<MAJOR.MINOR>.d.ts and regenerates the derived artifacts. Older
			// floors are immutable; only the in-progress minor is replaceable.
			name: 'client-typescript:freeze',
			action: () => ({
				description: 'Freeze the client SDK contract floor for the current package version',
				steps: ['client-typescript:freeze-run'],
			}),
		},
		{
			// CI/publish mode: verify the floors hold, that a floor exists for
			// the current package version, and that the live surface has not
			// drifted from it — without writing anything. Nonzero exit on drift.
			name: 'client-typescript:check',
			action: () => ({
				description: 'Check the client SDK contract floors are current (no write)',
				steps: ['client-typescript:check-run'],
			}),
		},
		{
			// Regenerate the DERIVED contract artifacts (barrels + conformance
			// file) from the immutable frozen floors of the package major, then
			// verify the floors hold. Must be a no-op on a clean tree — CI
			// pairs this with `git diff --exit-code` so a hand-edited check or
			// barrel line cannot launder a breaking change past the tsc floors
			// (an edit to a floor itself is `freeze-client-api.js --released`). The
			// floor-scoping tests run first.
			name: 'client-typescript:regen',
			action: () => ({
				description: 'Regenerate derived client SDK contract artifacts from the immutable floors',
				steps: ['client-typescript:floors-test', 'client-typescript:regen-run'],
			}),
		},
		{
			name: 'client-typescript:clean',
			action: () => ({
				description: 'Cleaning client-typescript',
				run: async (ctx, task) => {
					await removeDirs([LOCAL_DIST]);
					await removeDirAndParents(PROJECT_ROOT, [
						PACKAGE_DIST,
						SERVER_STATIC_DIR,
						path.join(BUILD_ROOT, 'clients', 'typescript'),
					]);
					await setState(SRC_HASH_KEY, null);
					task.output = 'Cleaned client-typescript';
				},
			}),
		},
	],
};
