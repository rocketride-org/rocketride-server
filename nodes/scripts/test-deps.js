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

// Files that engine processes install or check while a test runs. A failure to
// install one is a warning: a test that needs the file fails on its own.
// An explicit list, not a glob: the model folders (torch, transformers, whisper)
// stay out, and which nodes load them depends on the tests selected.
const OPTIONAL_FILES = [
	'nodes/src/nodes/requirements.txt',
	'packages/ai/src/ai/common/avi/requirements.txt',
	'packages/ai/src/ai/common/opencv/requirements_1.txt',
	...[
		'accessibility_describe',
		'discord',
		'llm_mistral',
		'llm_perplexity',
		'llm_xai',
		'media_inspect',
		'memory_persistent',
		'preprocessor_code',
		'store_chroma',
		'store_milvus',
		'store_pinecone',
		'store_qdrant',
		'store_weaviate',
		'tool_apify',
		'tool_daytona',
		'tool_tenki',
	].map((node) => `nodes/src/nodes/${node}/requirements.txt`),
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

// Runs in the engine interpreter. argv: the snapshot path ('-' for none), the
// required files, '--optional', the optional files. A failed optional file is
// reported as a tab-separated OPTIONAL_FAILED line on stdout. The snapshot is
// the installed package list, written after all files are handled.
const INSTALL_SCRIPT = [
	'import json, os, sys',
	'import depends',
	'snapshot, rest = sys.argv[1], sys.argv[2:]',
	"split = rest.index('--optional')",
	'for file in rest[:split]:',
	'    depends.depends(file)',
	'for file in rest[split + 1:]:',
	'    try:',
	'        depends.depends(file)',
	'    except Exception as e:',
	"        print('OPTIONAL_FAILED\\t' + file + '\\t' + ' '.join(str(e).split()), flush=True)",
	"if snapshot != '-':",
	'    site = depends._get_site_packages()',
	"    names = sorted(n for n in os.listdir(site) if n.endswith(('.dist-info', '.egg-info')))",
	'    os.makedirs(os.path.dirname(snapshot), exist_ok=True)',
	"    with open(snapshot, 'w', encoding='utf-8') as f:",
	"        json.dump({'sitePackages': site, 'packages': names}, f)",
].join('\n');

// GitHub workflow command escaping: message, then property values.
const escapeMessage = (s) => String(s).replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A');
const escapeProperty = (s) => escapeMessage(s).replace(/:/g, '%3A').replace(/,/g, '%2C');

function reportOptionalFailure(file, message) {
	const text = `could not install ${file}: ${message}`;
	if (process.env.GITHUB_ACTIONS === 'true') {
		console.log(`::warning title=${escapeProperty('test-deps: optional install failed')}::${escapeMessage(text)}`);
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
 * run time so an overlay build's --overlay-root is already applied.
 *
 * @param {object} task - Builder task, for output
 */
async function installTestDeps(task) {
	const distDir = path.join(DIST_ROOT, 'server');
	const cacheDir = path.join(distDir, 'cache');
	const snapshot = path.join(cacheDir, 'test-deps-snapshot.json');

	const required = REQUIRED_FILES.map((file) => path.join(PROJECT_ROOT, file));
	const optional = [
		...OPTIONAL_FILES.map((file) => path.join(PROJECT_ROOT, file)),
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
			if (!line.startsWith('OPTIONAL_FAILED\t')) continue;
			const [, file, message] = line.split('\t');
			reportOptionalFailure(file, message);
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
