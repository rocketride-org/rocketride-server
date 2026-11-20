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
 * Test dependencies module
 *
 * test-deps:install installs, once and before the test suites start in parallel,
 * the requirement files the suites would otherwise install while they run. Each
 * install holds the engine-global install.lock and changes the installed set;
 * depends() keys every "satisfied" verdict on that set, so one install makes the
 * verdicts of all other engine processes stale and each resolves again under the
 * lock. With the files installed up front, the later depends() calls hit the cache.
 *
 * The node files come from a scan of nodes/src/nodes, so a new node is covered
 * without a change here. The nodes in MODEL_NODES stay out, and the step warns
 * when a file it installs brings in a GPU model package.
 */
const fs = require('fs');
const path = require('path');
const { parallel, execCommand, PROJECT_ROOT, DIST_ROOT } = require('../../scripts/lib');

// Harness requirements of the suites. They are installed only here, and a
// failure fails the step.
const REQUIRED_FILES = [
	'nodes/test/requirements.txt',
	'packages/ai/tests/requirements.txt',
	'packages/client-python/tests/requirements.txt',
];

// The node folders, relative to PROJECT_ROOT.
const NODES_DIR = 'nodes/src/nodes';

// Node folders the scan skips. anonymize (through gliner) and audio_tts (through
// kokoro) pull torch, on Linux with the CUDA nvidia-* wheels (gigabytes);
// anonymize and audio_transcribe pin onnxruntime-gpu (~200 MB). A test that
// loads one of these nodes installs its file itself.
const MODEL_NODES = ['anonymize', 'audio_transcribe', 'audio_tts'];

/**
 * List the requirements.txt of every direct subfolder of nodes/src/nodes,
 * sorted by folder name, except the MODEL_NODES folders.
 *
 * @returns {string[]} File paths relative to PROJECT_ROOT
 * @throws {Error} When no node file is found or a MODEL_NODES folder is missing
 */
function nodeRequirementFiles() {
	const nodesDir = path.join(PROJECT_ROOT, NODES_DIR);
	const names = fs.existsSync(nodesDir) ? fs.readdirSync(nodesDir).sort() : [];
	const files = names
		.filter((name) => !MODEL_NODES.includes(name))
		.map((name) => `${NODES_DIR}/${name}/requirements.txt`)
		.filter((file) => fs.existsSync(path.join(PROJECT_ROOT, file)));
	if (!files.length) {
		throw new Error(
			`test-deps: no node requirement files found in ${NODES_DIR} (${nodesDir}). ` +
				'Update the node scan in nodes/scripts/test-deps.js.'
		);
	}

	const isDir = (dir) => fs.statSync(dir, { throwIfNoEntry: false })?.isDirectory();
	const missing = MODEL_NODES.filter((name) => !isDir(path.join(nodesDir, name)));
	if (missing.length) {
		throw new Error(
			`test-deps: MODEL_NODES folder(s) not found in ${NODES_DIR}: ${missing.join(', ')}. ` +
				'Update MODEL_NODES in nodes/scripts/test-deps.js.'
		);
	}
	return files;
}

/**
 * List the files that engine processes install or check while a test runs, in
 * install order. A failure to install one is a warning: a test that needs the
 * file fails on its own.
 *
 * @returns {string[]} File paths relative to PROJECT_ROOT
 * @throws {Error} When the node scan finds nothing or MODEL_NODES is out of date
 */
function optionalFiles() {
	const files = [
		'nodes/src/nodes/requirements.txt',
		'packages/ai/src/ai/common/avi/requirements.txt',
		// The partial opencv wheels; the full one (requirements_2.txt) installs after them.
		'packages/ai/src/ai/common/opencv/requirements_1.txt',
		...nodeRequirementFiles(),
		// Installed at the start of every test server.
		'packages/ai/src/ai/account/store_providers/azure/requirements.txt',
		'packages/ai/src/ai/account/store_providers/s3/requirements.txt',
		// Every engine process takes these at startup. Installing them here records
		// their verdicts against the final installed set.
		'packages/server/engine-lib/rocketlib-python/lib/rocketlib/requirements.txt',
		'packages/ai/src/ai/requirements.txt',
		'packages/ai/src/ai/common/requirements.txt',
		'packages/ai/src/ai/web/requirements.txt',
		'packages/ai/src/ai/account/requirements.txt',
		'packages/ai/src/ai/account/oss/requirements.txt',
		'nodes/src/nodes/webhook/requirements.txt',
		'packages/ai/src/ai/common/opencv/requirements_2.txt',
	];
	// A file listed twice (webhook is a node and a startup file) keeps its last place.
	return files.filter((file, index) => files.lastIndexOf(file) === index);
}

// Runs in the engine interpreter. argv: the snapshot path ('-' for none), the
// required files, '--optional', the optional files. It prints tab-separated lines
// on stdout: OPTIONAL_FAILED <file> <error> for a failed optional file, and
// HEAVY_INSTALLED <file> <package> when a GPU model package (torch,
// onnxruntime-gpu) first appears after that file. The snapshot is the installed
// package list, written after all files are handled.
const INSTALL_SCRIPT = [
	'import json, os, sys',
	'import depends',
	'snapshot, rest = sys.argv[1], sys.argv[2:]',
	"split = rest.index('--optional')",
	"HEAVY = {'torch', 'onnxruntime_gpu'}",
	'def heavy_installed():',
	'    site = depends._get_site_packages()',
	'    names = os.listdir(site) if os.path.isdir(site) else []',
	"    return {n.split('-', 1)[0].lower() for n in names if n.endswith('.dist-info')} & HEAVY",
	'seen = heavy_installed()',
	'def report_heavy(file):',
	'    for name in sorted(heavy_installed() - seen):',
	"        print('HEAVY_INSTALLED\\t' + file + '\\t' + name, flush=True)",
	'        seen.add(name)',
	'for file in rest[:split]:',
	'    depends.depends(file)',
	'    report_heavy(file)',
	'for file in rest[split + 1:]:',
	'    try:',
	'        depends.depends(file)',
	'    except Exception as e:',
	"        print('OPTIONAL_FAILED\\t' + file + '\\t' + ' '.join(str(e).split()), flush=True)",
	'    report_heavy(file)',
	"if snapshot != '-':",
	'    site = depends._get_site_packages()',
	"    names = sorted(n for n in os.listdir(site) if n.endswith(('.dist-info', '.egg-info')))",
	'    os.makedirs(os.path.dirname(snapshot), exist_ok=True)',
	"    with open(snapshot, 'w', encoding='utf-8') as f:",
	"        json.dump({'sitePackages': site, 'packages': names}, f)",
].join('\n');

// The warning for each kind of tab-separated line the install script prints.
const WARNINGS = new Map([
	[
		'OPTIONAL_FAILED',
		{
			title: 'test-deps: optional install failed',
			text: (file, error) => `could not install ${file}: ${error}`,
		},
	],
	[
		'HEAVY_INSTALLED',
		{
			title: 'test-deps: GPU model package installed',
			text: (file, name) =>
				`${file} installed ${name}. ` +
				'If it is a node file, add the node to MODEL_NODES in nodes/scripts/test-deps.js.',
		},
	],
]);

// GitHub workflow command escaping: message, then property values.
const escapeMessage = (s) => String(s).replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A');
const escapeProperty = (s) => escapeMessage(s).replace(/:/g, '%3A').replace(/,/g, '%2C');

/**
 * Report a warning: a warning annotation on GitHub Actions, else a console warning.
 *
 * @param {string} title - Annotation title, used on GitHub Actions only
 * @param {string} text - The warning in plain words
 * @returns {void}
 */
function reportWarning(title, text) {
	if (process.env.GITHUB_ACTIONS === 'true') {
		console.log(`::warning title=${escapeProperty(title)}::${escapeMessage(text)}`);
	} else {
		console.warn(`warning: ${text}`);
	}
}

/**
 * Install the requirement files through depends(), in two engine processes.
 *
 * Pass 1 installs. Every install leaves the verdicts recorded before it stale, so
 * pass 2 resolves the files again, records them against the final installed set
 * and writes the installed package list. It is a new process because depends()
 * skips a file it already handled. The engine is the one in DIST_ROOT, read at
 * run time so an overlay build's --overlay-root is already applied. A warning
 * both passes print is reported once.
 *
 * @param {object} task - Builder task, for output
 */
async function installTestDeps(task) {
	const distDir = path.join(DIST_ROOT, 'server');
	const cacheDir = path.join(distDir, 'cache');
	const snapshot = path.join(cacheDir, 'test-deps-snapshot.json');

	const required = REQUIRED_FILES.map((file) => path.join(PROJECT_ROOT, file));
	const optional = [
		...optionalFiles().map((file) => path.join(PROJECT_ROOT, file)),
		path.join(distDir, 'nodes', 'requirements.txt'),
	];

	const missing = [...required, ...optional].filter((file) => !fs.existsSync(file));
	if (missing.length) {
		throw new Error(
			`test-deps: requirement file(s) not found: ${missing.join(', ')}. ` +
				'Update the file list in nodes/scripts/test-deps.js.'
		);
	}

	// depends() keys a verdict on the path string. Node code reaches its file through realpath,
	// which on Windows can differ from the builder's path in the drive letter's case (e: after
	// `cd /e/...` in Git Bash, E: from realpath). Each file goes in under both spellings, so a
	// caller that uses either one finds its verdict.
	const spellings = (file) => [...new Set([file, fs.realpathSync.native(file)])];

	const engine = path.join(distDir, process.platform === 'win32' ? 'engine.exe' : 'engine');
	const reported = new Set();
	for (const pass of [1, 2]) {
		task.output = `Installing ${required.length + optional.length} requirement files, pass ${pass} of 2...`;
		const output = await execCommand(
			engine,
			[
				'-c',
				INSTALL_SCRIPT,
				pass === 2 ? snapshot : '-',
				...required.flatMap(spellings),
				'--optional',
				...optional.flatMap(spellings),
			],
			{ task, cwd: distDir, collect: true }
		);
		for (const line of String(output).split(/\r?\n/)) {
			const [kind, file, detail] = line.split('\t');
			const warning = WARNINGS.get(kind);
			if (!warning || detail === undefined || reported.has(line)) continue;
			reported.add(line);
			reportWarning(warning.title, warning.text(file, detail));
		}
	}

	// The reported-files record belongs to the previous installed set.
	fs.rmSync(path.join(cacheDir, 'test-deps-reported.json'), { force: true });
}

// The step every suite that starts an engine lists before its tests. The runner
// runs a named step once and the other suites wait for it. nodes:build and
// ai:build come first: depends() compiles its constraints from the requirement
// files synced into dist, and the install must apply the complete set.
function makeInstallAction() {
	return {
		description: 'Install the requirement files the test suites load, before they start',
		steps: [
			parallel(['nodes:build', 'ai:build'], 'Build dependencies'),
			{ name: 'test-deps:install-files', action: { run: async (ctx, task) => installTestDeps(task) } },
		],
	};
}

module.exports = {
	name: 'test-deps',
	description: 'Test suite dependencies',

	actions: [{ name: 'test-deps:install', action: makeInstallAction }],
};
