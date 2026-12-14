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
 * Build tasks for rocketride (Python client)
 *
 * Commands:
 *   setup - Sync source files to server dist (for server's internal use)
 *   build - Build Python wheel and sdist (for distribution)
 *   test  - Run pytest (starts test server automatically), without the tests marked full
 *   test-full - The tests marked full (long-running or real-time-dependent), then test
 *   clean - Remove build artifacts
 */
const path = require('path');
const {
	execCommand,
	runPytest,
	runPartition,
	namesMarkers,
	pytestPatternArgs,
	syncDir,
	formatSyncStats,
	removeDirs,
	removeMatching,
	removeDirAndParents,
	PROJECT_ROOT,
	BUILD_ROOT,
	DIST_ROOT,
	mkdir,
	copyFile,
	exists,
	startServer,
	stopServer,
	bracket,
	parallel,
	hasSourceChanged,
	saveSourceHash,
	setState,
	parseServerAddress,
	capXdistArgs,
} = require('../../../scripts/lib');

const PACKAGE_DIR = path.join(__dirname, '..');
const SRC_DIR = path.join(PACKAGE_DIR, 'src', 'rocketride');
const TESTS_DIR = path.join(PACKAGE_DIR, 'tests');
// Test-only deps of THIS package (the otel-bridge tests' top-level imports,
// plus runtime deps like pathspec that the engine interpreter lacks),
// installed into the engine interpreter by client-python:setup-test-deps.
const TEST_REQUIREMENTS = path.join(TESTS_DIR, 'requirements.txt');
const BUILD_DIR = path.join(BUILD_ROOT, 'clients', 'python');
const DIST_DIR = path.join(DIST_ROOT, 'clients', 'python');
const SERVER_DIR = path.join(DIST_ROOT, 'server');
const SERVER_CLIENTS_DIR = path.join(SERVER_DIR, 'rocketride');
const SERVER_STATIC_DIR = path.join(SERVER_DIR, 'static', 'clients', 'python');

// client-common source library (rocketride_common): compiled/staged in
// wherever the rocketride package goes — the wheel carries it as a second
// top-level package, and the engine-side sync places it beside rocketride.
const COMMON_SRC_DIR = path.join(PROJECT_ROOT, 'packages', 'client-common', 'python', 'src', 'rocketride_common');
const SERVER_COMMON_DIR = path.join(SERVER_DIR, 'rocketride_common');

// Glob patterns to ignore when copying to build
const IGNORE = [
	'**/node_modules/**',
	'**/__pycache__/**',
	'**/.pytest_cache/**',
	'**/tests/**',
	'**/.git/**',
	'**/scripts/**',
];

// Engine (built by server:build; execCommand resolves extension on Windows)
const ENGINE = path.join(SERVER_DIR, 'engine');

// README is the committed docs:export copy at the package root (maintained by
// `./builder docs:export`, drift-checked by docs:check); copy it into the
// build dir for wheel packaging.
const README_SRC = path.join(PACKAGE_DIR, 'README.md');
const README_DEST = path.join(BUILD_DIR, 'README.md');

// ============================================================================
// Action Factories
// ============================================================================

function makeCopyReadmeAction() {
	return {
		run: async (ctx, task) => {
			await copyFile(README_SRC, README_DEST);
			task.output = 'Copied README into build dir';
		},
	};
}

function makeSyncClientPythonAction() {
	return {
		run: async (ctx, task) => {
			task.output = 'Scanning for changes...';
			const stats = await syncDir(SRC_DIR, SERVER_CLIENTS_DIR, { package: true });
			// The shared library rides beside the package so `import
			// rocketride_common` resolves wherever `import rocketride` does
			const commonStats = await syncDir(COMMON_SRC_DIR, SERVER_COMMON_DIR, { package: true });
			task.output = `${formatSyncStats(stats)} (+common ${formatSyncStats(commonStats)})`;
		},
	};
}

function makeWheelSourceAction() {
	return {
		run: async (ctx, task) => {
			task.output = 'Scanning for changes...';
			const stats = await syncDir(PACKAGE_DIR, BUILD_DIR, { ignore: IGNORE });
			// Stage the shared library as a second top-level package under
			// src/ — pyproject's packages.find(where=["src"]) picks it up, so
			// the ONE shipped wheel carries both packages.
			const commonStats = await syncDir(COMMON_SRC_DIR, path.join(BUILD_DIR, 'src', 'rocketride_common'), {
				ignore: IGNORE,
			});
			task.output = `${formatSyncStats(stats)} (+common ${formatSyncStats(commonStats)})`;
		},
	};
}

// State keys for source fingerprints
const SRC_HASH_KEY = 'client-python.srcHash';
const COMMON_HASH_KEY = 'client-python.commonHash';

function makeWheelBuildAction() {
	return {
		run: async (ctx, task) => {
			// Check if the package OR the staged shared library changed
			const { changed, hash } = await hasSourceChanged(SRC_DIR, SRC_HASH_KEY);
			const common = await hasSourceChanged(COMMON_SRC_DIR, COMMON_HASH_KEY);
			const outputExists = await exists(DIST_DIR);

			if (!changed && !common.changed && outputExists) {
				task.output = 'No changes detected';
				return;
			}

			// engine.exe uses an isolated environment - cwd must be dist/server
			await mkdir(DIST_DIR);
			// The PEP 517 builder is a build-time TOOL, not a runtime
			// requirement: a freshly synced engine env (new content hash ->
			// new prebuilt) ships without it. Ensure it per env instead of
			// assuming a previous env's manual install survived the refresh.
			try {
				await execCommand(ENGINE, ['-c', 'import build'], { task, cwd: SERVER_DIR });
			} catch {
				task.output = "Installing the 'build' module into the engine environment";
				await execCommand(ENGINE, ['-m', 'pip', 'install', 'build'], { task, cwd: SERVER_DIR });
			}
			await execCommand(ENGINE, ['-m', 'build', '--no-isolation', BUILD_DIR, '--outdir', DIST_DIR], {
				task,
				cwd: SERVER_DIR,
			});

			// Save hashes after successful build
			await saveSourceHash(SRC_HASH_KEY, hash);
			await saveSourceHash(COMMON_HASH_KEY, common.hash);
		},
	};
}

function makeCopyToServerStaticAction() {
	return {
		run: async (ctx, task) => {
			const stats = await syncDir(DIST_DIR, SERVER_STATIC_DIR, { pattern: ['*.whl', '*.tar.gz'], package: true });
			task.output = formatSyncStats(stats);
		},
	};
}

function makeStartTestServerAction(options = {}) {
	return {
		run: async (ctx, task) => {
			// Check for --taskserver from CLI options or direct options
			const taskserver = options.taskserver || ctx.options?.taskserver;
			if (taskserver) {
				const parsed = parseServerAddress(taskserver);
				ctx.port = parsed.port;
				task.output = `Using existing server at ${parsed.uri}`;
				const envKey = process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY';
				return { port: parsed.port, server: null, serverUri: parsed.uri, apikey: envKey };
			}
			// Use existing server when ROCKETRIDE_URI is set (e.g. for debugging: start server
			// yourself, then run tests)
			const envUri = process.env.ROCKETRIDE_URI;
			if (envUri) {
				try {
					const u = new URL(envUri);
					ctx.port = parseInt(u.port || '5565', 10);
					task.output = `Using existing server at ${envUri}`;
					return { port: ctx.port, server: null, serverUri: envUri };
				} catch (e) {
					// Not a valid URL, fall through and start server
				}
			}
			// The key the SERVER authenticates — threaded through the bracket so
			// the live suites present this exact credential (the URI already is;
			// a workspace .env's key must never outrank it).
			const apikey = process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY';
			task.output = 'Starting server...';
			let taskComplete = false;
			const result = await startServer({
				script: 'ai/eaas.py',
				trace: options.trace,
				logName: 'client-python',
				verbose: ctx.options?.verbose,
				basePort: 20000,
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
			const bracket = ctx.brackets?.['py-test-server'];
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

// The otel-bridge tests import the OpenTelemetry SDK at collection time
// (tests/test_otel_mapper.py, tests/test_otel_client_contract.py) and, in
// test_otel_setup.py, the OTLP/HTTP exporter as well,
// and CI never pip-installs this package — pytest runs on the engine
// interpreter against the source checkout, so the package's own [otel] extra
// never reaches it. Install them here, scoped to this package's test step,
// rather than in packages/server/build-requirements.txt: that file is installed
// on every engine build, and the bridge is not an engine dependency.
//
// Through depends() rather than a plain pip install, so they resolve under the
// same merged constraints as the rest of the harness. Idempotent — depends()
// dry-runs first and skips an already-satisfied install.
function makeSetupTestDepsAction() {
	return {
		description: 'Install client-python test deps via depends',
		run: async (ctx, task) => {
			task.output = `Installing client-python test deps (${TEST_REQUIREMENTS})...`;
			// engine.exe uses an isolated environment - cwd must be dist/server.
			// shared: the packages are for the test run that follows, so they go
			// into the engine's packages or this step fails
			await execCommand(
				ENGINE,
				[
					'-c',
					'import sys; from depends import depends; depends(sys.argv[1], shared=True)',
					TEST_REQUIREMENTS,
				],
				{ task, cwd: SERVER_DIR }
			);
		},
	};
}

/**
 * Run the Python SDK's tests against the server the test bracket started.
 *
 * The tests marked `full` (long-running or real-time-dependent) are left out, or are the only
 * ones run (`full`); a caller who gives `-m` through `--pytest` has made the selection instead.
 *
 * @param {object} [options]  Builder options: `pytest` (arguments, one per value)
 *                            and `pytestPattern` (a `-k` expression).
 * @param {boolean} [full]    Run the tests marked `full` instead of the others.
 * @returns {object} The action, its run step.
 */
function makeRunPytestAction(options = {}, full = false) {
	return {
		run: async (ctx, task) => {
			// Load .env for test configuration
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });

			const bracket = ctx.brackets?.['py-test-server'];
			if (!bracket?.serverUri) throw new Error('py-test-server bracket missing — server did not start');
			// The server the bracket started, or the existing one it was pointed at
			// (--taskserver, or ROCKETRIDE_URI when debugging against your own server)
			const serverUri = bracket.serverUri;

			const testEnv = {
				...process.env,
				ROCKETRIDE_URI: serverUri,
				// The server under test OWNS the credential pair: the bracket's key
				// (what the server was started with) outranks the dotenv-loaded
				// workspace .env, exactly like the URI. CI can provide an empty
				// ROCKETRIDE_APIKEY, which must not win either.
				ROCKETRIDE_APIKEY: bracket.apikey || process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY',
			};

			// Use absolute paths since cwd is dist/server
			const testsDir = TESTS_DIR;
			const extraArgs = ['-v', '--rootdir', PACKAGE_DIR];
			if (!namesMarkers(options.pytest)) extraArgs.push('-m', full ? 'full' : 'not full');
			// --pytest values pass through as given, one argument each
			if (options.pytest) {
				// A worker count given there is held to MAX_TEST_WORKERS (scripts/lib/test-workers.js)
				extraArgs.push(...capXdistArgs(options.pytest));
			}
			// --pytest-pattern goes last, so it wins over a -k given through --pytest
			extraArgs.push(...pytestPatternArgs(options));

			// engine.exe uses an isolated environment - cwd must be dist/server.
			// A selection of the caller's own may name tests of one pass only (the ones marked full, or
			// the rest): the pass that holds none is let through, and the last one, client-python:test's
			// own, fails only when neither ran a test (runPartition)
			const selects = !!(options.pytest?.length || options.pytestPattern);
			await runPartition({
				ctx,
				key: '_clientPythonTestsRan',
				selects,
				last: !full,
				run: () =>
					runPytest({
						engine: ENGINE,
						testsDir,
						extraArgs,
						execOpts: { task, cwd: SERVER_DIR, env: testEnv },
					}),
			});
		},
	};
}

// ============================================================================
// Module Export
// ============================================================================

module.exports = {
	name: 'client-python',
	description: 'Python Client SDK',

	actions: [
		// Internal actions
		{ name: 'client-python:copy-readme', action: makeCopyReadmeAction },
		{ name: 'client-python:sync-source', action: makeSyncClientPythonAction },
		{ name: 'client-python:wheel-source', action: makeWheelSourceAction },
		{ name: 'client-python:wheel-build', action: makeWheelBuildAction },
		{ name: 'client-python:sync', action: makeCopyToServerStaticAction },
		{ name: 'client-python:start-server', action: makeStartTestServerAction },
		{ name: 'client-python:stop-server', action: makeStopTestServerAction },
		{ name: 'client-python:setup-test-deps', action: makeSetupTestDepsAction },
		{ name: 'client-python:run-pytest', action: makeRunPytestAction },
		{ name: 'client-python:run-pytest-full', action: (options) => makeRunPytestAction(options, true) },

		// Public actions (have descriptions)
		{
			name: 'client-python:build',
			action: () => ({
				description: 'Build client-python',
				steps: [
					'server:build',
					'client-docs:agent',
					'client-common:stamp',
					'client-python:sync-source',
					'client-python:wheel-source',
					'client-python:copy-readme',
					'client-python:wheel-build',
					'client-python:sync',
				],
			}),
		},
		{
			name: 'client-python:test',
			action: (options) => ({
				description: 'Testing client-python',
				steps: [
					'server:build',
					parallel(['nodes:build', 'ai:build', 'client-python:build'], 'Build dependencies'),
					// After the builds above, so the node/ai requirement files are in
					// the dist and depends() resolves against the complete constraint
					// set. Before the bracket, so a slow first install does not hold
					// the test server open.
					'client-python:setup-test-deps',
					bracket({
						name: 'py-test-server',
						setup: makeStartTestServerAction(options),
						teardown: makeStopTestServerAction(),
						steps: ['client-python:run-pytest'],
					}),
				],
			}),
		},
		{
			name: 'client-python:test-full',
			action: (options) => ({
				description: 'Testing client-python, the long-running tests first',
				steps: [
					'server:build',
					parallel(['nodes:build', 'ai:build', 'client-python:build'], 'Build dependencies'),
					'client-python:setup-test-deps',
					bracket({
						name: 'py-test-server',
						setup: makeStartTestServerAction(options),
						teardown: makeStopTestServerAction(),
						steps: ['client-python:run-pytest-full'],
					}),
					'client-python:test',
				],
			}),
		},
		{
			name: 'client-python:clean',
			action: () => ({
				description: 'Cleaning client-python',
				run: async (ctx, task) => {
					await removeDirs([path.join(PACKAGE_DIR, 'build'), path.join(PACKAGE_DIR, 'dist')]);
					await removeDirAndParents(PROJECT_ROOT, [
						BUILD_DIR,
						DIST_DIR,
						SERVER_CLIENTS_DIR,
						SERVER_STATIC_DIR,
					]);
					await removeMatching(PACKAGE_DIR, '.egg-info');
					await removeMatching(path.join(PACKAGE_DIR, 'src'), '.egg-info');
					await setState(SRC_HASH_KEY, null);
					task.output = 'Cleaned client-python';
				},
			}),
		},
	],
};
