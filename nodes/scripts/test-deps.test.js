// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The helpers of test-deps.js: the node file scan, the ai file check, the install
 * order, the warning parser, the path spellings, and the warning report.
 * Run: node --test nodes/scripts/test-deps.test.js
 */
const { test, after } = require('node:test');
const assert = require('node:assert/strict');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');

const {
	MODEL_NODES,
	AI_MODEL_DIRS,
	nodeRequirementFiles,
	checkAiFiles,
	optionalFiles,
	parseWarnings,
	pathSpellings,
} = require('./test-deps');
const { reportWarning } = require('../../scripts/lib');

const tempDirs = [];

/** Make a temp folder that is removed after the tests. */
function makeTemp() {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-test-deps-'));
	tempDirs.push(dir);
	return dir;
}

/** Write a file, creating its folders. */
function write(file, text = '') {
	fs.mkdirSync(path.dirname(file), { recursive: true });
	fs.writeFileSync(file, text);
}

/** Make a nodes folder with the given node names, each with a requirements.txt, and the MODEL_NODES folders. */
function makeNodesRoot(withFile, { withoutFile = [], models = true } = {}) {
	const root = path.join(makeTemp(), 'nodes');
	for (const name of withFile) write(path.join(root, name, 'requirements.txt'));
	for (const name of withoutFile) fs.mkdirSync(path.join(root, name), { recursive: true });
	if (models) {
		for (const name of MODEL_NODES) fs.mkdirSync(path.join(root, name), { recursive: true });
	}
	return root;
}

after(() => {
	for (const dir of tempDirs) fs.rmSync(dir, { recursive: true, force: true });
});

// nodeRequirementFiles

test('nodeRequirementFiles lists the node files sorted, without folders lacking one and MODEL_NODES', () => {
	const root = makeNodesRoot(['zeta', 'alpha', 'mid']);
	fs.mkdirSync(path.join(root, 'empty'));
	for (const name of MODEL_NODES) write(path.join(root, name, 'requirements.txt'));
	assert.deepEqual(nodeRequirementFiles([root]), [
		path.join(root, 'alpha', 'requirements.txt'),
		path.join(root, 'mid', 'requirements.txt'),
		path.join(root, 'zeta', 'requirements.txt'),
	]);
});

test('nodeRequirementFiles lets a node of a later root replace the same node and adds new ones', () => {
	const first = makeNodesRoot(['a', 'b']);
	const second = makeNodesRoot(['b', 'c']);
	assert.deepEqual(nodeRequirementFiles([first, second]), [
		path.join(first, 'a', 'requirements.txt'),
		path.join(second, 'b', 'requirements.txt'),
		path.join(second, 'c', 'requirements.txt'),
	]);
});

test('nodeRequirementFiles skips a candidate that does not exist', () => {
	const root = makeNodesRoot(['a']);
	const missing = path.join(makeTemp(), 'nope');
	assert.deepEqual(nodeRequirementFiles([missing, root]), [path.join(root, 'a', 'requirements.txt')]);
});

test('nodeRequirementFiles throws when no node file is found', () => {
	const root = makeNodesRoot([], { withoutFile: ['a'] });
	assert.throws(() => nodeRequirementFiles([root]), /no node requirement files found/);
});

test('nodeRequirementFiles throws, naming it, when a MODEL_NODES folder is missing', () => {
	const root = makeNodesRoot(['a'], { models: false });
	for (const name of MODEL_NODES.slice(1)) fs.mkdirSync(path.join(root, name));
	assert.throws(() => nodeRequirementFiles([root]), new RegExp(`not found: ${MODEL_NODES[0]}(?!,)`));
});

// checkAiFiles

/** Make a checkout with the AI_MODEL_DIRS folders. */
function makeCheckout() {
	const root = makeTemp();
	for (const dir of AI_MODEL_DIRS) fs.mkdirSync(path.join(root, dir), { recursive: true });
	return root;
}

test('checkAiFiles passes for listed files and files under a model folder', () => {
	const root = makeCheckout();
	write(path.join(root, 'packages/ai/src/ai/common/avi/requirements.txt'));
	write(path.join(root, 'packages/ai/src/ai/common/models/x/requirements_x.txt'));
	assert.doesNotThrow(() => checkAiFiles(root));
});

test('checkAiFiles ignores __pycache__', () => {
	const root = makeCheckout();
	write(path.join(root, 'packages/ai/src/ai/common/__pycache__/requirements.txt'));
	assert.doesNotThrow(() => checkAiFiles(root));
});

test('checkAiFiles throws, naming the file, for an unlisted requirement file', () => {
	const root = makeCheckout();
	write(path.join(root, 'packages/ai/src/ai/common/zz/requirements.txt'));
	assert.throws(
		() => checkAiFiles(root),
		(error) => {
			assert.match(error.message, /in no list/);
			assert.ok(
				error.message.includes(path.join('packages', 'ai', 'src', 'ai', 'common', 'zz', 'requirements.txt'))
			);
			return true;
		}
	);
});

test('checkAiFiles throws when an AI_MODEL_DIRS folder is missing', () => {
	const root = makeTemp();
	fs.mkdirSync(path.join(root, 'packages/ai/src/ai'), { recursive: true });
	assert.throws(() => checkAiFiles(root), /AI_MODEL_DIRS folder\(s\) not found/);
});

// optionalFiles

test('optionalFiles keeps the webhook file once, in its later place, with the node files between the lists', () => {
	const root = path.join(os.tmpdir(), 'rr-fake-root');
	const webhook = path.join(root, 'nodes/src/nodes/webhook/requirements.txt');
	const other = path.join(root, 'nodes/src/nodes/other/requirements.txt');
	const files = optionalFiles(root, [other, webhook]);
	assert.equal(files.filter((file) => file === webhook).length, 1);
	assert.equal(files.indexOf(webhook), files.length - 2);
	assert.equal(files.at(-1), path.join(root, 'packages/ai/src/ai/common/opencv/requirements_2.txt'));
	// The node files that are not repeated stay in their given place, after the first list.
	const otherIndex = files.indexOf(other);
	assert.ok(otherIndex > 0);
	assert.equal(files[otherIndex - 1], path.join(root, 'packages/ai/src/ai/common/opencv/requirements_1.txt'));
	assert.equal(
		files[otherIndex + 1],
		path.join(root, 'packages/ai/src/ai/account/store_providers/azure/requirements.txt')
	);
});

// parseWarnings

test('parseWarnings turns the three kinds of line into warnings', () => {
	const output = [
		'OPTIONAL_FAILED\ta.txt\tboom',
		'HEAVY_INSTALLED\tb.txt\ttorch',
		'PASS2_INSTALLED\tx-1.dist-info y-2.dist-info',
	].join('\n');
	const warnings = parseWarnings(output, new Set());
	assert.deepEqual(
		warnings.map((warning) => warning.title),
		[
			'test-deps: optional install failed',
			'test-deps: GPU model package installed',
			'test-deps: pass 2 installed packages',
		]
	);
	assert.equal(warnings[0].text, 'could not install a.txt: boom');
	assert.match(warnings[1].text, /^b\.txt installed torch\. .*MODEL_NODES/);
	assert.match(warnings[2].text, /^pass 2 installed x-1\.dist-info y-2\.dist-info\./);
});

test('parseWarnings ignores an unknown kind, a wrong field count and blank lines', () => {
	const output = [
		'',
		'UNKNOWN\ta\tb',
		'OPTIONAL_FAILED\tonly-one-field',
		'HEAVY_INSTALLED\ta\tb\tc',
		'PASS2_INSTALLED',
		'plain text',
		'',
	].join('\n');
	assert.deepEqual(parseWarnings(output, new Set()), []);
});

test('parseWarnings accepts CRLF line ends', () => {
	const warnings = parseWarnings('OPTIONAL_FAILED\ta.txt\tboom\r\nPASS2_INSTALLED\tp\r\n', new Set());
	assert.equal(warnings.length, 2);
	assert.equal(warnings[0].text, 'could not install a.txt: boom');
	assert.ok(warnings[1].text.startsWith('pass 2 installed p.'));
});

test('parseWarnings does not report a line again for the same reported set', () => {
	const reported = new Set();
	const output = 'OPTIONAL_FAILED\ta.txt\tboom\n';
	assert.equal(parseWarnings(output, reported).length, 1);
	assert.equal(parseWarnings(output, reported).length, 0);
	assert.equal(parseWarnings(output, new Set()).length, 1);
});

// pathSpellings

test('pathSpellings gives one entry when the path is already the realpath', () => {
	const file = path.join(fs.realpathSync.native(makeTemp()), 'f.txt');
	write(file);
	assert.deepEqual(pathSpellings(file), [file]);
});

test(
	'pathSpellings adds the realpath when the drive letter case differs',
	{ skip: process.platform !== 'win32' },
	() => {
		const real = path.join(fs.realpathSync.native(makeTemp()), 'f.txt');
		write(real);
		const lower = real[0].toLowerCase() + real.slice(1);
		assert.deepEqual(pathSpellings(lower), [lower, real]);
	}
);

// reportWarning

/** Run fn with console.log and console.warn stubbed and GITHUB_ACTIONS set to `actions`; return the captured calls. */
function captureWarning(actions, fn) {
	const saved = { log: console.log, warn: console.warn, env: process.env.GITHUB_ACTIONS };
	const calls = { log: [], warn: [] };
	console.log = (...args) => calls.log.push(args.join(' '));
	console.warn = (...args) => calls.warn.push(args.join(' '));
	if (actions === undefined) delete process.env.GITHUB_ACTIONS;
	else process.env.GITHUB_ACTIONS = actions;
	try {
		fn();
	} finally {
		console.log = saved.log;
		console.warn = saved.warn;
		if (saved.env === undefined) delete process.env.GITHUB_ACTIONS;
		else process.env.GITHUB_ACTIONS = saved.env;
	}
	return calls;
}

test('reportWarning prints one escaped annotation line on GitHub Actions', () => {
	const calls = captureWarning('true', () => reportWarning('a:b,c', '100%\r\nnext'));
	assert.deepEqual(calls.log, ['::warning title=a%3Ab%2Cc::100%25%0D%0Anext']);
	assert.deepEqual(calls.warn, []);
});

test('reportWarning calls console.warn outside GitHub Actions', () => {
	const calls = captureWarning(undefined, () => reportWarning('Title', 'Message'));
	assert.deepEqual(calls.log, []);
	assert.deepEqual(calls.warn, ['warning: Title. Message']);
});
