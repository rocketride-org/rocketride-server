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
 * Build tasks for @rocketride/client-mcp
 *
 * Commands:
 *   build - Build Python wheel and sdist
 *   test  - Run pytest (starts test server automatically)
 *   clean - Remove build artifacts
 */
const path = require('path');
const {
	execCommand,
	runPytest,
	capXdistArgs,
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
	hasSourceChanged,
	saveSourceHash,
	setState,
	startServer,
	stopServer,
	bracket,
	parallel,
	parseServerAddress,
} = require('../../../scripts/lib');

const PACKAGE_DIR = path.join(__dirname, '..');
const SRC_DIR = path.join(PACKAGE_DIR, 'src');
const BUILD_DIR = path.join(BUILD_ROOT, 'clients', 'mcp');
const DIST_DIR = path.join(DIST_ROOT, 'clients', 'mcp');
const SERVER_DIR = path.join(DIST_ROOT, 'server');
const SERVER_STATIC_DIR = path.join(SERVER_DIR, 'static', 'clients', 'mcp');

// Engine (built by server:build; execCommand resolves extension on Windows)
const ENGINE = path.join(SERVER_DIR, 'engine');

// State key for source fingerprint
const SRC_HASH_KEY = 'client-mcp.srcHash';

// Glob patterns to ignore when copying to build
const IGNORE = [
	'**/node_modules/**',
	'**/__pycache__/**',
	'**/.pytest_cache/**',
	'**/tests/**',
	'**/.git/**',
	'**/scripts/**',
];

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

function makeSyncSourceAction() {
	return {
		run: async (ctx, task) => {
			task.output = 'Scanning for changes...';
			const stats = await syncDir(PACKAGE_DIR, BUILD_DIR, { ignore: IGNORE });
			task.output = formatSyncStats(stats);
		},
	};
}

function makeBuildWheelAction() {
	return {
		run: async (ctx, task) => {
			// Check if source changed
			const { changed, hash } = await hasSourceChanged(SRC_DIR, SRC_HASH_KEY);
			const outputExists = await exists(DIST_DIR);

			if (!changed && outputExists) {
				task.output = 'No changes detected';
				return;
			}

			// engine.exe uses an isolated environment - cwd must be dist/server
			await mkdir(DIST_DIR);
			await execCommand(ENGINE, ['-m', 'build', '--no-isolation', BUILD_DIR, '--outdir', DIST_DIR], {
				task,
				cwd: SERVER_DIR,
			});

			// Copy wheel and sdist to server static directory
			const stats = await syncDir(DIST_DIR, SERVER_STATIC_DIR, { pattern: ['*.whl', '*.tar.gz'], package: true });
			task.output = formatSyncStats(stats);

			// Save hash after successful build
			await saveSourceHash(SRC_HASH_KEY, hash);
		},
	};
}

/**
 * Run the MCP client's tests against the server the test bracket started.
 *
 * @param {object} [options]  Builder options: `pytest` (arguments, one per value)
 *                            and `pytestPattern` (a `-k` expression).
 * @returns {object} The action, its run step.
 */
function makeRunPytestAction(options = {}) {
	return {
		run: async (ctx, task) => {
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });

			// The tests talk to the server the bracket started; without one there is nothing to test
			const bracket = ctx.brackets?.['mcp-test-server'];
			if (!bracket?.serverUri) throw new Error('mcp-test-server bracket missing — server did not start');
			const serverUri = bracket.serverUri;

			// MCP and python-dotenv are installed by server:setup-pip

			// Run pytest
			const buildSrcDir = path.join(BUILD_DIR, 'src');
			const testsDir = path.join(PACKAGE_DIR, 'tests');
			const extraArgs = ['-v', '--rootdir', PACKAGE_DIR];
			// --pytest values pass through as given, one argument each
			if (options.pytest) {
				// A worker count given there is held to MAX_TEST_WORKERS (scripts/lib/test-workers.js)
				extraArgs.push(...capXdistArgs(options.pytest));
			}
			// --pytest-pattern goes last, so it wins over a -k given through --pytest
			extraArgs.push(...pytestPatternArgs(options));
			await runPytest({
				engine: ENGINE,
				testsDir,
				extraArgs,
				execOpts: {
					task,
					cwd: SERVER_DIR,
					env: {
						...process.env,
						ROCKETRIDE_URI: serverUri,
						// The server under test OWNS the credential pair: the bracket's
						// key (what the server was started with) outranks the
						// dotenv-loaded workspace .env, exactly like the URI (the
						// client-python rule). CI can provide an empty
						// ROCKETRIDE_APIKEY, which must not win either.
						ROCKETRIDE_APIKEY: bracket.apikey || process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY',
						PYTHONPATH: buildSrcDir,
					},
				},
			});
		},
	};
}

function makeStartTestServerAction(options = {}) {
	return {
		run: async (ctx, task) => {
			const taskserver = options.taskserver || ctx.options?.taskserver;
			if (taskserver) {
				const parsed = parseServerAddress(taskserver);
				ctx.port = parsed.port;
				task.output = `Using existing server at ${parsed.uri}`;
				const envKey = process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY';
				return { port: parsed.port, server: null, serverUri: parsed.uri, apikey: envKey };
			}
			const envUri = process.env.ROCKETRIDE_URI;
			if (envUri) {
				try {
					const u = new URL(envUri);
					ctx.port = parseInt(u.port || '5565', 10);
					task.output = `Using existing server at ${envUri}`;
					return { port: ctx.port, server: null, serverUri: envUri };
				} catch (e) {
					// fall through and start server
				}
			}
			// The key the SERVER authenticates — threaded through the bracket so
			// the suite presents this exact credential (the URI already is; a
			// workspace .env's key must never outrank it). Same rule as the
			// client-python and client-typescript brackets.
			const apikey = process.env.ROCKETRIDE_APIKEY || 'MYAPIKEY';
			task.output = 'Starting server...';
			let taskComplete = false;
			const result = await startServer({
				script: 'ai/eaas.py',
				trace: options.trace,
				logName: 'client-mcp',
				verbose: ctx.options?.verbose,
				basePort: 20000,
				env: {
					// The server's own key (RR_APIKEY); the tests send it as ROCKETRIDE_APIKEY
					RR_APIKEY: apikey,
				},
				onOutput: (text) => {
					if (taskComplete) return;
					const lines = text.trim().split('\n');
					if (lines.length > 0) task.output = lines[lines.length - 1];
				},
			});
			ctx.port = result.port;
			task.output = `Server ready on port ${result.port}`;
			taskComplete = true;
			return { port: result.port, server: result.server, serverUri: result.uri, apikey };
		},
	};
}

function makeStopTestServerAction() {
	return {
		run: async (ctx, task) => {
			const bracket = ctx.brackets?.['mcp-test-server'];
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

// ============================================================================
// Module Export
// ============================================================================

module.exports = {
	name: 'client-mcp',
	description: 'MCP Client (Model Context Protocol)',

	actions: [
		// Internal actions
		{ name: 'client-mcp:copy-readme', action: makeCopyReadmeAction },
		{ name: 'client-mcp:sync-source', action: makeSyncSourceAction },
		{ name: 'client-mcp:run-pytest', action: makeRunPytestAction },

		// Public actions (have descriptions)
		{
			name: 'client-mcp:build',
			action: () => ({
				description: 'Build client-mcp',
				steps: [
					'server:build',
					'client-docs:agent',
					'client-mcp:sync-source',
					'client-mcp:copy-readme',
					'client-mcp:build-wheel',
				],
			}),
		},
		{ name: 'client-mcp:build-wheel', action: makeBuildWheelAction },
		{
			name: 'client-mcp:test',
			action: (options) => ({
				description: 'Testing client-mcp',
				steps: [
					'server:build',
					parallel(
						['ai:build', 'nodes:build', 'client-mcp:build', 'client-python:build'],
						'Build dependencies'
					),
					bracket({
						name: 'mcp-test-server',
						setup: makeStartTestServerAction(options),
						teardown: makeStopTestServerAction(),
						steps: ['client-mcp:run-pytest'],
					}),
				],
			}),
		},
		{
			name: 'client-mcp:clean',
			action: () => ({
				description: 'Cleaning client-mcp',
				run: async (ctx, task) => {
					await removeDirs([path.join(PACKAGE_DIR, 'build'), path.join(PACKAGE_DIR, 'dist')]);
					await removeDirAndParents(PROJECT_ROOT, [BUILD_DIR, DIST_DIR, SERVER_STATIC_DIR]);
					await removeMatching(PACKAGE_DIR, '.egg-info');
					await removeMatching(path.join(PACKAGE_DIR, 'src'), '.egg-info');
					await setState(SRC_HASH_KEY, null);
					task.output = 'Cleaned client-mcp';
				},
			}),
		},
	],
};
