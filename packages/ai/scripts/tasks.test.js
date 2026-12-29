// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Every file ai:sync stages is on the packaging list, so server:package packs it.
 * Run: node --test packages/ai/scripts/tasks.test.js
 */
const { test, after } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');

// The build and dist roots point at a temp tree BEFORE anything reads them: the
// library modules copy the roots when they load
const ROOT = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-ai-sync-'));
after(() => fs.rmSync(ROOT, { recursive: true, force: true }));
require('../../../scripts/lib/paths').setOverlayRoot(ROOT);
const { getState } = require('../../../scripts/lib');
const { actions } = require('./tasks');

const SERVER_DIR = path.join(ROOT, 'dist', 'server');

// The engine reads the function table at start; it comes from outside the ai sources
const TABLE = path.join('ai', 'common', 'operations.yaml');
const TABLE_SRC = path.join(__dirname, '..', '..', 'client-common', 'operations.yaml');

/** Run the real ai:sync into the temp tree. */
async function sync() {
	const { action } = actions.find(({ name }) => name === 'ai:sync');
	await action().run({}, { output: '' });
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

test('ai:sync lists every file it stages for packaging, the function table included', async () => {
	// As an earlier build left it: in dist already, on no list, so the sync has nothing to copy
	fs.cpSync(TABLE_SRC, path.join(SERVER_DIR, TABLE));
	await sync();
	const staged = stagedFiles();
	assert.ok(staged.includes(path.join('ai', 'eaas.py')));
	assert.ok(staged.includes(TABLE));
	assert.deepStrictEqual(await listedFiles(), staged);
});
