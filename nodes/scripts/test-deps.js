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
 * The node files come from a scan of the node folders, so a new node is covered
 * without a change here. The nodes in MODEL_NODES stay out, and the step warns
 * when a file it installs brings in a GPU model package. The other files are
 * lists; the step fails when an ai requirement file is in neither a list nor a
 * folder of AI_MODEL_DIRS.
 */
const fs = require('fs');
const path = require('path');
const { parallel, execCommand, reportWarning, PROJECT_ROOT, DIST_ROOT, OVERLAY_ROOT } = require('../../scripts/lib');

// Harness requirements of the suites. They are installed only here, and a
// failure fails the step.
const REQUIRED_FILES = [
	'nodes/test/requirements.txt',
	'packages/ai/tests/requirements.txt',
	'packages/client-python/tests/requirements.txt',
];

// Node folders the scan skips. anonymize (through gliner) and audio_tts (through
// kokoro) pull torch, on Linux with the CUDA nvidia-* wheels (gigabytes);
// anonymize and audio_transcribe pin onnxruntime-gpu (~200 MB). A test that
// loads one of these nodes installs its file itself.
const MODEL_NODES = ['anonymize', 'audio_transcribe', 'audio_tts'];

// Files that are not nodes, relative to PROJECT_ROOT, in install order: these go
// before the node files.
const FILES_BEFORE_NODES = [
	'nodes/src/nodes/requirements.txt',
	'packages/ai/src/ai/common/avi/requirements.txt',
	'packages/ai/src/ai/common/image/requirements.txt',
	'packages/ai/src/ai/common/ssl/requirements.txt',
	// The partial opencv wheels; the full one (requirements_2.txt) installs last.
	'packages/ai/src/ai/common/opencv/requirements_1.txt',
];

// And these go after the node files.
const FILES_AFTER_NODES = [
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

// ai folders whose requirement files pull model packages (torch, transformers,
// OCR and vision models). A test that loads such a model installs its file itself.
const AI_MODEL_DIRS = ['packages/ai/src/ai/common/models', 'packages/ai/src/ai/common/torch'];

/**
 * Tell whether a path is a folder.
 *
 * @param {string} dir - Path to check
 * @returns {boolean} True when the path exists and is a folder
 */
const isDir = (dir) => fs.statSync(dir, { throwIfNoEntry: false })?.isDirectory() ?? false;

/**
 * List the requirements.txt of every node folder, sorted by node name, except
 * MODEL_NODES. The node folders are the project's nodes/src/nodes and, in an
 * overlay build, the overlay's; an overlay node replaces a project node of the
 * same name, as it does in the build.
 *
 * @param {string[]} [candidates] - Folders that hold node folders, a later one winning;
 *   a candidate that does not exist is skipped
 * @returns {string[]} Absolute file paths
 * @throws {Error} When no node file is found or a MODEL_NODES folder is missing
 */
function nodeRequirementFiles(
	candidates = [
		path.join(PROJECT_ROOT, 'nodes', 'src', 'nodes'),
		...(OVERLAY_ROOT ? [path.join(OVERLAY_ROOT, 'nodes', 'src', 'nodes')] : []),
	]
) {
	const roots = candidates.filter(isDir);
	const dirs = new Map(roots.flatMap((root) => fs.readdirSync(root).map((name) => [name, path.join(root, name)])));
	const files = [...dirs.keys()]
		.sort()
		.filter((name) => !MODEL_NODES.includes(name))
		.map((name) => path.join(dirs.get(name), 'requirements.txt'))
		.filter((file) => fs.existsSync(file));
	if (!files.length) {
		throw new Error(
			`test-deps: no node requirement files found in ${roots.join(', ') || 'nodes/src/nodes'}. ` +
				'Update the node scan in nodes/scripts/test-deps.js.'
		);
	}

	const missing = MODEL_NODES.filter((name) => !isDir(dirs.get(name) ?? ''));
	if (missing.length) {
		throw new Error(
			`test-deps: MODEL_NODES folder(s) not found: ${missing.join(', ')}. ` +
				'Update MODEL_NODES in nodes/scripts/test-deps.js.'
		);
	}
	return files;
}

/**
 * Check that every ai requirement file is in FILES_BEFORE_NODES or
 * FILES_AFTER_NODES or under a folder of AI_MODEL_DIRS, and that each of those
 * folders exists.
 *
 * @param {string} [projectRoot] - The checkout the lists are relative to
 * @returns {void}
 * @throws {Error} When an ai requirement file is in neither, or a folder is missing
 */
function checkAiFiles(projectRoot = PROJECT_ROOT) {
	const modelDirs = AI_MODEL_DIRS.map((dir) => path.join(projectRoot, dir));
	const missing = AI_MODEL_DIRS.filter((dir, index) => !isDir(modelDirs[index]));
	if (missing.length) {
		throw new Error(
			`test-deps: AI_MODEL_DIRS folder(s) not found: ${missing.join(', ')}. ` +
				'Update AI_MODEL_DIRS in nodes/scripts/test-deps.js.'
		);
	}

	const listed = new Set([...FILES_BEFORE_NODES, ...FILES_AFTER_NODES].map((file) => path.join(projectRoot, file)));
	/** @type {(dir: string) => string[]} */
	const walk = (dir) =>
		fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
			const file = path.join(dir, entry.name);
			if (entry.isDirectory()) return entry.name === '__pycache__' ? [] : walk(file);
			return /^requirements.*\.txt$/.test(entry.name) ? [file] : [];
		});
	const unlisted = walk(path.join(projectRoot, 'packages', 'ai', 'src', 'ai')).filter(
		(file) => !listed.has(file) && !modelDirs.some((dir) => file.startsWith(dir + path.sep))
	);
	if (unlisted.length) {
		const names = unlisted.map((file) => path.relative(projectRoot, file)).join(', ');
		throw new Error(
			`test-deps: ai requirement file(s) in no list: ${names}. ` +
				'Add each to FILES_BEFORE_NODES or FILES_AFTER_NODES in nodes/scripts/test-deps.js, ' +
				'or, if it pulls model packages, its folder to AI_MODEL_DIRS.'
		);
	}
}

/**
 * List the files that engine processes install or check while a test runs, in
 * install order. A failure to install one is a warning: a test that needs the
 * file fails on its own.
 *
 * @param {string} [projectRoot] - The checkout the lists are relative to
 * @param {string[]} [nodeFiles] - The node files, by default from the node scan
 * @returns {string[]} Absolute file paths
 * @throws {Error} When the node scan finds nothing or MODEL_NODES is out of date
 */
function optionalFiles(projectRoot = PROJECT_ROOT, nodeFiles = nodeRequirementFiles()) {
	const files = [
		...FILES_BEFORE_NODES.map((file) => path.join(projectRoot, file)),
		...nodeFiles,
		...FILES_AFTER_NODES.map((file) => path.join(projectRoot, file)),
	];
	// A file listed twice (webhook is a node and a startup file) keeps its last place.
	return files.filter((file, index) => files.lastIndexOf(file) === index);
}

// Runs in the engine interpreter. argv: the job file and the pass number. The job
// file holds the snapshot path and the required and optional files, each as its
// list of path spellings. The script prints tab-separated lines on stdout:
// OPTIONAL_FAILED <file> <error> for a failed optional file, HEAVY_INSTALLED
// <file> <package> when a GPU model package (torch, onnxruntime-gpu) first appears
// after that file, and in pass 2 PASS2_INSTALLED <packages> when that pass
// installed anything. Pass 2 then writes the installed package list to the
// snapshot path. Its stdout is UTF-8, so an error text in any language prints.
const INSTALL_SCRIPT = [
	'import json, os, sys',
	"sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')",
	'import depends',
	"with open(sys.argv[1], encoding='utf-8') as f:",
	'    job = json.load(f)',
	"last_pass = sys.argv[2] == '2'",
	"HEAVY = {'torch', 'onnxruntime_gpu'}",
	'def installed():',
	'    site = depends._get_site_packages()',
	'    names = os.listdir(site) if os.path.isdir(site) else []',
	"    return sorted(n for n in names if n.endswith(('.dist-info', '.egg-info')))",
	'def heavy(names):',
	"    return {n.split('-', 1)[0].lower() for n in names if n.endswith('.dist-info')} & HEAVY",
	'start = installed()',
	'seen = heavy(start)',
	'def report_heavy(file):',
	'    for name in sorted(heavy(installed()) - seen):',
	"        print('HEAVY_INSTALLED\\t' + file + '\\t' + name, flush=True)",
	'        seen.add(name)',
	"for spellings in job['required']:",
	'    for file in spellings:',
	'        depends.depends(file)',
	'    report_heavy(spellings[0])',
	"for spellings in job['optional']:",
	'    try:',
	'        for file in spellings:',
	'            depends.depends(file)',
	'    except Exception as e:',
	"        print('OPTIONAL_FAILED\\t' + spellings[0] + '\\t' + ' '.join(str(e).split()), flush=True)",
	'    report_heavy(spellings[0])',
	'if last_pass:',
	'    names = installed()',
	'    added = sorted(set(names) - set(start))',
	'    if added:',
	"        print('PASS2_INSTALLED\\t' + ' '.join(added), flush=True)",
	"    os.makedirs(os.path.dirname(job['snapshot']), exist_ok=True)",
	"    with open(job['snapshot'], 'w', encoding='utf-8') as f:",
	"        json.dump({'sitePackages': depends._get_site_packages(), 'packages': names}, f)",
].join('\n');

// The warning for each kind of tab-separated line the install script prints, with
// the number of fields after the kind.
const WARNINGS = new Map([
	[
		'OPTIONAL_FAILED',
		{
			title: 'test-deps: optional install failed',
			fields: 2,
			text: ([file, error]) => `could not install ${file}: ${error}`,
		},
	],
	[
		'HEAVY_INSTALLED',
		{
			title: 'test-deps: GPU model package installed',
			fields: 2,
			text: ([file, name]) =>
				`${file} installed ${name}. ` +
				'If it is a node file, add the node to MODEL_NODES in nodes/scripts/test-deps.js.',
		},
	],
	[
		'PASS2_INSTALLED',
		{
			title: 'test-deps: pass 2 installed packages',
			fields: 1,
			text: ([names]) =>
				`pass 2 installed ${names}. The verdicts it recorded before that are stale, ` +
				'so test processes may wait for install.lock again. Find the requirements file ' +
				'that pulls them and why pass 1 did not install them.',
		},
	],
]);

/**
 * Turn the install script's output into warnings. A line of an unknown kind or
 * with the wrong number of fields is not a warning, and a line already in
 * `reported` is skipped; each new line is added to it.
 *
 * @param {string} output - The install script's stdout
 * @param {Set<string>} reported - Lines already reported, shared by both passes
 * @returns {{ title: string, text: string }[]} The warnings, in output order
 */
function parseWarnings(output, reported) {
	const warnings = [];
	for (const line of String(output).split(/\r?\n/)) {
		const [kind, ...fields] = line.split('\t');
		const warning = WARNINGS.get(kind);
		if (!warning || fields.length !== warning.fields || reported.has(line)) continue;
		reported.add(line);
		warnings.push({ title: warning.title, text: warning.text(fields) });
	}
	return warnings;
}

/**
 * List the spellings of a file's path that depends() callers may use.
 *
 * depends() keys a verdict on the path string. Node code reaches its file through
 * realpath, which on Windows can differ from the builder's path in the drive
 * letter's case (e: after `cd /e/...` in Git Bash, E: from realpath). Each file
 * goes in under both spellings, so a caller that uses either one finds its verdict.
 *
 * @param {string} file - An existing file, as the builder spells it
 * @returns {string[]} The path as given, then its realpath when that differs
 */
function pathSpellings(file) {
	return [...new Set([file, fs.realpathSync.native(file)])];
}

/**
 * Install the requirement files through depends(), in two engine processes.
 *
 * Pass 1 installs. Every install leaves the verdicts recorded before it stale, so
 * pass 2 resolves the files again, records them against the final installed set
 * and writes the installed package list. It is a new process because depends()
 * skips a file it already handled. The file list reaches the engine in a job file:
 * a command line on Windows holds at most 32,767 characters. The engine is the one
 * in DIST_ROOT; the builder applies --overlay-root before it loads this module. A
 * warning both passes print is reported once.
 *
 * @param {object} task - Builder task, for output
 * @returns {Promise<void>}
 */
async function installTestDeps(task) {
	const distDir = path.join(DIST_ROOT, 'server');
	const cacheDir = path.join(distDir, 'cache');
	const snapshot = path.join(cacheDir, 'test-deps-snapshot.json');
	const jobFile = path.join(cacheDir, 'test-deps-job.json');

	checkAiFiles();
	const required = REQUIRED_FILES.map((file) => path.join(PROJECT_ROOT, file));
	const optional = [...optionalFiles(), path.join(distDir, 'nodes', 'requirements.txt')];

	const missing = [...required, ...optional].filter((file) => !fs.existsSync(file));
	if (missing.length) {
		throw new Error(
			`test-deps: requirement file(s) not found: ${missing.join(', ')}. ` +
				'Update the file list in nodes/scripts/test-deps.js.'
		);
	}

	// The run-time detector compares against the snapshot pass 2 writes. The files of an
	// earlier run go first, so a failed step leaves none behind.
	fs.rmSync(snapshot, { force: true });
	fs.rmSync(path.join(cacheDir, 'test-deps-reported.json'), { force: true });
	fs.mkdirSync(cacheDir, { recursive: true });
	fs.writeFileSync(
		jobFile,
		JSON.stringify({ snapshot, required: required.map(pathSpellings), optional: optional.map(pathSpellings) })
	);

	const engine = path.join(distDir, process.platform === 'win32' ? 'engine.exe' : 'engine');
	const reported = new Set();
	for (const pass of [1, 2]) {
		task.output = `Installing ${required.length + optional.length} requirement files, pass ${pass} of 2...`;
		const output = await execCommand(engine, ['-c', INSTALL_SCRIPT, jobFile, String(pass)], {
			task,
			cwd: distDir,
			collect: true,
		});
		for (const { title, text } of parseWarnings(String(output), reported)) reportWarning(title, text);
	}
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

// For nodes/scripts/test-deps.test.js
module.exports.MODEL_NODES = MODEL_NODES;
module.exports.AI_MODEL_DIRS = AI_MODEL_DIRS;
module.exports.nodeRequirementFiles = nodeRequirementFiles;
module.exports.checkAiFiles = checkAiFiles;
module.exports.optionalFiles = optionalFiles;
module.exports.parseWarnings = parseWarnings;
module.exports.pathSpellings = pathSpellings;
