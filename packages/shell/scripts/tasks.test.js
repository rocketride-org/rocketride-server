// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The shell package pack-shell writes into static/clients/shell rides the release archive: shell:copy lists it, a
 * build without it stops, and shell:bundle does not skip while it is missing.
 * Run: node --test packages/shell/scripts/tasks.test.js
 */
const { test, after } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');

// The build and dist roots point at a temp tree BEFORE anything reads them: the
// library modules copy the roots when they load
const ROOT = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-shell-copy-'));
after(() => fs.rmSync(ROOT, { recursive: true, force: true }));
require('../../../scripts/lib/paths').setOverlayRoot(ROOT);
const lib = require('../../../scripts/lib');
// A bundle that does not skip starts rsbuild first; seeing it start is enough here
lib.execLocalBin = async () => {
	throw new Error('rsbuild started');
};
const { getState, hasBuildInputChanged, saveSourceHash } = lib;
const [{ actions }] = require('./tasks');

const SERVER_DIR = path.join(ROOT, 'dist', 'server');
const SERVED = path.join('static', 'clients', 'shell', 'shell.tgz');
const BUILD_DIR = path.join(ROOT, 'build', 'shell');
const APP_ROOT = path.join(__dirname, '..');
const SDK_ROOT = path.join(APP_ROOT, '..', 'client-typescript');

/** Run one of the module's actions with no options. */
async function run(name) {
	const task = { output: '' };
	const { action } = actions.find((entry) => entry.name === name);
	await action().run({ options: {} }, task);
	return task.output;
}

/** Write a file under the temp tree, folders included. */
function write(rel, content) {
	fs.mkdirSync(path.dirname(path.join(ROOT, rel)), { recursive: true });
	fs.writeFileSync(path.join(ROOT, rel), content);
}

/** The files under dist/server, relative to it, sorted. */
function stagedFiles() {
	return fs
		.readdirSync(SERVER_DIR, { recursive: true })
		.filter((name) => fs.statSync(path.join(SERVER_DIR, name)).isFile())
		.sort();
}

/** The files server:package would pack, sorted. */
async function listedFiles() {
	return [...new Set(Object.values(await getState('package')).flat())].sort();
}

test('shell:copy lists every file it leaves in dist/server, the shell package pack-shell wrote included', async () => {
	write(path.join('build', 'shell', 'index.html'), '<html></html>');
	// As shell:bundle leaves it: in dist, written by pack-shell, on no list
	write(path.join('dist', 'server', SERVED), 'shell package');
	await run('shell:copy');
	const staged = stagedFiles();
	assert.ok(staged.includes(path.join('static', 'shell', 'index.html')));
	assert.ok(staged.includes(SERVED));
	assert.deepStrictEqual(await listedFiles(), staged);
});

test('shell:copy stops the build when the shell package is not in dist', async () => {
	write(path.join('build', 'shell', 'index.html'), '<html></html>');
	fs.rmSync(path.join(SERVER_DIR, SERVED), { force: true });
	await assert.rejects(run('shell:copy'), (err) =>
		err.message.startsWith(`${path.join(SERVER_DIR, SERVED)} is missing`)
	);
});

test('shell:bundle builds again when nothing changed but dist has lost the shell package', async () => {
	// Everything else the cache skip asks for: same inputs, a bundle, the workspace's real package
	const { hash } = await hasBuildInputChanged(
		'shell.buildHash',
		[
			path.join(APP_ROOT, 'src'),
			path.join(SDK_ROOT, 'src'),
			path.join(APP_ROOT, '..', 'client-common', 'typescript', 'src'),
		],
		[
			path.join(APP_ROOT, 'package.json'),
			path.join(APP_ROOT, 'rsbuild.config.mts'),
			path.join(SDK_ROOT, 'package.json'),
		]
	);
	await saveSourceHash('shell.buildHash', hash);
	write(path.join('build', 'shell', 'index.html'), '<html></html>');
	write(path.join('.rocketride', 'shell', 'shell.tgz'), 'shell package');
	write(path.join('dist', 'server', SERVED), 'shell package');
	assert.strictEqual(await run('shell:bundle'), 'No changes detected');

	fs.rmSync(path.join(SERVER_DIR, SERVED));
	await assert.rejects(run('shell:bundle'), /rsbuild started/);
	assert.ok(!fs.existsSync(BUILD_DIR), 'the old bundle is cleared before the rebuild');
});
