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
 * Build tasks for @rocketride/ai
 *
 * Commands:
 *   build - Sync AI modules to dist
 *   test  - Run AI module tests
 *   clean - Remove build artifacts
 *
 * Note: Model server tests moved to packages/model_server/scripts/tasks.js
 */
const path = require('path');
const {
	execCommand,
	runPytest,
	capXdistArgs,
	pytestPatternArgs,
	withoutXdistArgs,
	syncDir,
	formatSyncStats,
	copyFile,
	DIST_ROOT,
	NODE_SOURCES_DIR,
} = require('../../../scripts/lib');

const PACKAGE_DIR = path.join(__dirname, '..');
const SRC_DIR = path.join(PACKAGE_DIR, 'src', 'ai');
const TESTS_DIR = path.join(PACKAGE_DIR, 'tests');
const SERVER_DIR = path.join(DIST_ROOT, 'server');
const DIST_DIR = path.join(SERVER_DIR, 'ai');

// The MCP function table lives with the client libraries and ships beside the module that reads it
const OPERATIONS_SRC = path.join(PACKAGE_DIR, '..', 'client-common', 'operations.yaml');
const OPERATIONS_DEST = path.join(DIST_DIR, 'modules', 'mcp', 'operations.yaml');

// Engine executable (built by build:server)
const ENGINE = path.join(SERVER_DIR, 'engine');

// The doors' tests. Measured on the hosted Linux runner they were half of this suite's main pass (33 of 66
// minutes) and most of its slow phase, and the doors serve three nodes (rocketride_sql, rocketride_vector,
// rocketride_graph): they run with nodes:test-full, not with ai:test
const DOORS_TESTS_DIR = path.join(TESTS_DIR, 'ai', 'egress', 'doors');

// What each pytest action of this module runs: the folder it collects, the folders it leaves out, the marker
// expression of its main pass, whether that pass measures coverage, and whether the tests marked `slow` follow,
// each in a process of its own
const SUITES = {
	// ai:test: the quick tests
	quick: { dir: TESTS_DIR, ignore: [DOORS_TESTS_DIR], markers: 'not slow and not full', coverage: true, slow: false },
	// ai:test-full's own part: the tests marked `full`, and the ones marked `slow`
	full: { dir: TESTS_DIR, ignore: [DOORS_TESTS_DIR], markers: 'full and not slow', coverage: false, slow: true },
	// nodes:test-full's part: the doors' tests, their slow ones included
	doors: { dir: DOORS_TESTS_DIR, ignore: [], markers: 'not slow', coverage: false, slow: true },
};

// ============================================================================
// Action Factories
// ============================================================================

function makeSyncAiAction() {
	return {
		run: async (ctx, task) => {
			task.output = 'Scanning for changes...';
			const stats = await syncDir(SRC_DIR, DIST_DIR, {
				mirror: false,
				package: true,
				// The mcp-widgets vite workspace lives inside the module
				// (modules/mcp/apps); only its built dist/ belongs in the
				// server dist — never the toolchain, sources, or node_modules.
				// node_modules is excluded everywhere, not just there: dev
				// installs inside src carry pnpm symlinks that copyfile cannot
				// handle (ENOTSUP), and runtime JS deps ship bundled, not raw.
				ignore: [
					'**/__pycache__/**',
					'**/node_modules/**',
					'modules/mcp/apps/src/**',
					'modules/mcp/apps/scripts/**',
					'modules/mcp/apps/package.json',
					'modules/mcp/apps/tsconfig.json',
					'modules/mcp/apps/vite.config.ts',
				],
			});
			await copyFile(OPERATIONS_SRC, OPERATIONS_DEST);
			task.output = formatSyncStats(stats);
		},
	};
}

/**
 * Run one suite of the ai package's tests on the engine (`SUITES`): the quick tests with coverage of its
 * sources (ai:test), the long-running ones (ai:test-full), or the doors' (nodes:test-full).
 *
 * @param {object} [options]  Builder options: `pytest` (arguments, one per value)
 *                            and `pytestPattern` (a `-k` expression).
 * @param {string} [suiteName]  The suite: 'quick', 'full' or 'doors'.
 * @returns {object} The action, its run step.
 */
function makeRunPytestAction(options = {}, suiteName = 'quick') {
	const suite = SUITES[suiteName];
	if (!suite) throw new Error(`ai: no test suite named ${suiteName}`);
	return {
		run: async (ctx, task) => {
			const aiTestRequirements = path.join(TESTS_DIR, 'requirements.txt');
			task.output = `Installing AI test requirements (${aiTestRequirements})...`;
			// Install via depends() so the engine's constraints apply; plain pip
			// ignores them and resolves unpinned deps (e.g. pillow) to latest.
			// shared: the packages are for the test run that follows, so they go
			// into the engine's packages or this step fails.
			await execCommand(
				ENGINE,
				[
					'-c',
					'import sys; from depends import depends; depends(sys.argv[1], shared=True)',
					aiTestRequirements,
				],
				{
					task,
					cwd: SERVER_DIR,
				}
			);

			// Coverage points to the absolute SOURCE path (packages/ai/src/ai),
			// NOT the package name "ai". Two copies of the ai package exist on
			// disk — packages/ai/src/ai (source) and dist/server/ai (synced).
			// pytest-cov starts before tests/conftest.py runs, so resolving
			// "ai" by name at startup picks up dist/server/ai (next to cwd),
			// while conftest later redirects imports to packages/ai/src/ai.
			// The two paths don't match, so coverage reports 0%. Pinning
			// --cov to the absolute source directory bypasses the import-time
			// package resolution and tracks the directory we actually run.
			const HTMLCOV_DIR = path.join(SERVER_DIR, 'htmlcov', 'ai');
			const given = options.pytest || [];
			// A marker expression given through --pytest is the caller's own selection: it runs as given, in one pass
			const ownMarkers = given.some((arg) => arg === '-m' || arg.startsWith('-m'));
			// A path given through --pytest is the caller's own selection too: no folder is left out of it
			const ignore = namesPath(given) ? [] : suite.ignore;
			const extraArgs = [
				'-v',
				'--rootdir',
				PACKAGE_DIR,
				// Coverage flags: the quick suite's only, so a long-running run never replaces its report
				...(suite.coverage
					? ['--cov', SRC_DIR, '--cov-report=term-missing', `--cov-report=html:${HTMLCOV_DIR}`]
					: ['--no-cov']),
				...ignore.flatMap((folder) => ['--ignore', folder]),
				// The suite's own tests; the slow ones run after this pass where the suite has them, each in a
				// process of its own
				...(ownMarkers ? [] : ['-m', suite.markers]),
			];
			// --pytest values pass through as given, one argument each
			if (options.pytest) {
				// A worker count given there is held to MAX_TEST_WORKERS (scripts/lib/test-workers.js)
				extraArgs.push(...capXdistArgs(options.pytest));
			}
			// --pytest-pattern goes last, so it wins over a -k given through --pytest
			extraArgs.push(...pytestPatternArgs(options));

			// The suite runs from dist/server, the engine's own environment. What this task
			// builds is there, so a test missing it fails instead of skipping (RR_TEST_STRICT,
			// tests/ai/egress/prerequisite.py; R357). The nodetest is not built here (an
			// engine that was downloaded cannot build it): a test needing it skips when none
			// is staged, and fails only when the one staged predates its case
			const execOpts = { task, cwd: SERVER_DIR, env: { ...process.env, RR_TEST_STRICT: '1' } };
			if (ownMarkers || !suite.slow) {
				await runPytest({ engine: ENGINE, testsDir: suite.dir, extraArgs, execOpts });
				return;
			}
			// Both passes run whatever the other did, so one run shows every red; the step then fails naming each
			let mainFailure = null;
			let mainEmpty = false;
			try {
				await runPytest({ engine: ENGINE, testsDir: suite.dir, extraArgs, execOpts });
			} catch (error) {
				// pytest's exit 5, "no tests collected": every case the selection names may be slow, and runs below
				if (pytestRanNothing(error && error.message)) mainEmpty = true;
				else mainFailure = error;
			}
			let slowFailure = null;
			let slowRan = 0;
			try {
				slowRan = await runSlowTests(options, execOpts, { dir: suite.dir, ignore });
			} catch (error) {
				slowFailure = error;
			}
			// A selection that matches nothing in either phase ran no test: that is a failure, as pytest's own exit 5
			if (mainEmpty && !slowFailure && slowRan === 0) {
				throw new Error('the selection matched no test, in the main pass or among the slow tests');
			}
			if (mainFailure || slowFailure) {
				const parts = [];
				if (mainFailure) parts.push(`the main pass failed: ${firstLine(mainFailure)}`);
				if (slowFailure) parts.push(`the slow phase failed: ${slowFailure.message}`);
				throw new Error(parts.join('\n'));
			}
		},
	};
}

/**
 * Whether pytest's output says it ran no test (its exit 5; the engine exits 1 for any Python error, so the code
 * itself is not the witness): decided by its own final summary line alone (the last
 * "[=== ]... in N.NNs[ (...)][ ===]" line), never by text a test may print. It ran nothing when that line is
 * "no tests ran", "no tests collected ...", or only counts of deselected cases and warnings. Any count of passed,
 * failed, errors, skipped, xfailed or xpassed, or no summary line at all (a crash before it), is a run.
 *
 * @param {string} output  The command's output, as its failure carries it.
 * @returns {boolean}
 */
function pytestRanNothing(output) {
	// eslint-disable-next-line no-control-regex -- colour codes, as a terminal run prints them
	const lines = String(output || '').replace(/\u001b\[[0-9;]*m/g, '').split(/\r?\n/);
	const summary = /^(?:[>›]\s*)?=*\s*(.+?) in \d+(?:\.\d+)?s(?: \([^)]*\))?\s*=*$/;
	let body = null;
	for (const line of lines) {
		const match = summary.exec(line.trim());
		if (match) body = match[1].trim();
	}
	if (body === null) return false;
	if (/\b\d+ (passed|failed|errors?|skipped|xfailed|xpassed)\b/.test(body)) return false;
	if (/^no tests (ran|collected)\b/.test(body)) return true;
	return body.split(/,\s*/).every((part) => /^\d+ (deselected|warnings?)$/.test(part));
}

/** The first line of an error's message. */
function firstLine(error) {
	return String((error && error.message) || error).split('\n')[0];
}

/** Pytest options that take their value as the next argument (the rest are flags, or carry `=value`). */
const VALUE_OPTIONS = new Set([
	'-k',
	'-m',
	'-p',
	'-o',
	'-W',
	'-c',
	'--rootdir',
	'--timeout',
	'--maxfail',
	'--tb',
	'--basetemp',
	'--deselect',
	'--ignore',
	'--ignore-glob',
	'--confcutdir',
]);

/**
 * Whether the caller's --pytest arguments name a file or folder to collect: an argument that is no option and
 * no option's value.
 *
 * @param {string[]} given  The caller's --pytest arguments.
 * @returns {boolean}
 */
function namesPath(given) {
	for (let i = 0; i < given.length; i++) {
		const token = given[i];
		if (VALUE_OPTIONS.has(token) || token === '-n' || token === '--dist' || token === '--cov') {
			i++;
			continue;
		}
		if (!token.startsWith('-')) return true;
	}
	return false;
}

/** A verbosity option: it changes what pytest prints, so the listing never takes one. */
function isVerbosity(token) {
	return /^-(v+|q+)$/.test(token) || token === '--verbose' || token === '--quiet';
}

/**
 * The caller's --pytest arguments as the slow tests' listing takes them: the same selection (paths, -k), without
 * workers or verbosity.
 *
 * @param {string[]} given  The caller's --pytest arguments.
 * @returns {string[]}
 */
function slowListingSelection(given) {
	return withoutXdistArgs(given).filter((token) => !isVerbosity(token));
}

/**
 * The caller's --pytest options that apply to a slow test's own process: its options and their values, without
 * paths or -k (each process runs one id the listing chose), workers, coverage or verbosity, and without a -m (a
 * caller who gives one has no slow phase).
 *
 * @param {string[]} given  The caller's --pytest arguments.
 * @returns {string[]}
 */
function slowProcessOptions(given) {
	const out = [];
	const tokens = withoutXdistArgs(given);
	for (let i = 0; i < tokens.length; i++) {
		const token = tokens[i];
		if (!token.startsWith('-')) continue;
		if (isVerbosity(token)) continue;
		if (token === '-k') {
			i++;
			continue;
		}
		if (token.startsWith('-k')) continue;
		if (/^--(no-)?cov(\b|-|=|$)/.test(token)) {
			// --cov takes an optional source: drop it too when one follows
			if (token === '--cov' && i + 1 < tokens.length && !tokens[i + 1].startsWith('-')) i++;
			continue;
		}
		if (VALUE_OPTIONS.has(token)) {
			if (i + 1 < tokens.length) out.push(token, tokens[++i]);
			continue;
		}
		out.push(token);
	}
	return out;
}

/**
 * Run the tests marked ``slow``, the same selection as the main pass, each in a process of its own.
 *
 * A slow test reads the whole process's memory or time (the doors' memory audits), so another test's
 * memory in the same process would move what it measures: their files say each runs alone. The main
 * pass leaves them out by the marker; this runs every one of them, without coverage or workers.
 *
 * @param {object} options   Builder options, as the main pass took them.
 * @param {object} execOpts  The main pass's execCommand options.
 * @param {object} scope     What the main pass collected: `dir`, the folder, and `ignore`, the folders left out.
 * @returns {Promise<number>} How many slow tests ran (0 when the selection names none).
 */
async function runSlowTests(options, execOpts, scope) {
	const given = options.pytest || [];
	const own = slowProcessOptions(given);
	// No coverage in this phase: it must not replace the main pass's coverage data or report with its own
	const base = ['-m', 'pytest', '--rootdir', PACKAGE_DIR, '-p', 'no:cacheprovider', '--no-cov', '-m', 'slow'];
	// Options from the environment (PYTEST_ADDOPTS) would change the listing's format or turn coverage back on, so
	// this phase runs without them; the main pass keeps them
	// The node sources, as the main pass names them to the engine (runPytest): a test file that imports a node
	// is collected here too, and the engine holds no node but the shared core
	const env = { RR_NODES: NODE_SOURCES_DIR, ...execOpts.env };
	delete env.PYTEST_ADDOPTS;
	const slowOpts = { ...execOpts, env };
	// The listing must print one node id a line: the repository's addopts carry -v and a caller's -v or -q would
	// change the format, so the listing clears addopts and takes no verbosity of anyone's but its own -q
	const listing = [
		...base,
		'-o',
		'addopts=',
		scope.dir,
		...scope.ignore.flatMap((folder) => ['--ignore', folder]),
		'--collect-only',
		'-q',
		...slowListingSelection(given),
		...pytestPatternArgs(options),
	];
	let listed = '';
	try {
		listed = await execCommand(ENGINE, listing, { ...slowOpts, collect: true });
	} catch (error) {
		// pytest's exit 5 is "no tests collected": nothing slow in this selection
		if (pytestRanNothing(error && error.message)) return 0;
		throw error;
	}
	// One node id a line, relative to the rootdir (packages/ai); a warnings summary may name one again, so each is
	// taken once
	// No output at all is a listing that cannot be read: the count check below stops the step on it
	const lines = String(listed || '').split(/\r?\n/).map((line) => line.trim());
	const ids = new Set(lines.filter((line) => /^\S+\.py::\S/.test(line)));
	// pytest's own count ("N tests collected" or "N/M tests collected (K deselected)"): the ids must be all of them,
	// so a listing in another format fails here instead of running nothing
	const counted = lines.map((line) => /^(\d+)(?:\/\d+)? tests? collected/.exec(line)).find(Boolean);
	if (!counted || Number(counted[1]) !== ids.size) {
		const said = counted ? `${counted[1]} collected` : 'no count';
		throw new Error(`the slow tests' listing could not be read: ${ids.size} ids parsed, pytest said ${said}`);
	}
	// Each one runs whatever the others did, so one run names every slow test that fails. A process that exits
	// non-zero is a failure, an id that is no longer collected (pytest's exit 5) included
	const failed = [];
	for (const id of ids) {
		execOpts.task.output = `slow test, in a process of its own: ${id}`;
		// The process runs in dist/server, as the main pass does, so the id's file is given from the package
		const split = id.indexOf('::');
		const target = path.join(PACKAGE_DIR, id.slice(0, split)) + id.slice(split);
		try {
			await execCommand(ENGINE, [...base, '-v', ...own, target], slowOpts);
		} catch (error) {
			// pytest's 4 (no such file) and 5 (nothing collected) mean the id was not found, not that it failed
			const missing = pytestRanNothing(error && error.message);
			const how = missing ? ' (not collected)' : '';
			failed.push(`${id}${how}`);
		}
	}
	if (failed.length) throw new Error(`${failed.length} of ${ids.size} slow tests failed:\n${failed.join('\n')}`);
	return ids.size;
}

// ============================================================================
// Module Export
// ============================================================================

module.exports = {
	name: 'ai',
	description: 'AI/ML Modules',

	actions: [
		// Internal actions
		{ name: 'ai:sync', action: makeSyncAiAction },
		{ name: 'ai:run-pytest', action: (options) => makeRunPytestAction(options, 'quick') },
		{ name: 'ai:run-pytest-full', action: (options) => makeRunPytestAction(options, 'full') },
		// The doors' tests, run by nodes:test-full: the ai package holds them, the three door nodes use the doors
		{ name: 'ai:run-pytest-doors', action: (options) => makeRunPytestAction(options, 'doors') },

		// Public actions (have descriptions)
		{
			name: 'ai:build',
			action: () => ({
				description: 'Build ai',
				steps: ['server:build', 'ai:sync'],
			}),
		},
		{
			// Some tests load real nodes in the engine they run in (a store driver's
			// configuration, the binding seam's prompt-to-response pipeline): from
			// the source tree, which runPytest names to the engine (RR_NODES).
			name: 'ai:test',
			action: () => ({
				description: 'Testing ai',
				steps: ['ai:build', 'nodes:build', 'ai:run-pytest'],
			}),
		},
		{
			// The long-running tests first (the ones marked `full`, then the ones marked `slow`, each in a
			// process of its own), then everything ai:test runs. The doors' tests are nodes:test-full's.
			name: 'ai:test-full',
			action: () => ({
				description: 'Testing ai, the long-running tests first',
				steps: ['ai:build', 'nodes:build', 'ai:run-pytest-full', 'ai:test'],
			}),
		},
		{
			name: 'ai:clean',
			action: () => ({
				description: 'Cleaning ai',
				run: async (ctx, task) => {
					const { removeDir } = require('../../../scripts/lib');
					await removeDir(DIST_DIR);
					task.output = 'Cleaned AI modules';
				},
			}),
		},
	],
};

// Export paths for external use
module.exports.SRC_DIR = SRC_DIR;
module.exports.DIST_DIR = DIST_DIR;
