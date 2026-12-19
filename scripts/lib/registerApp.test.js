// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * An app's register step writes its apps.json entry with the entry URL of its
 * bundle, and its module bundles, registers and copies. Run: node --test
 * scripts/lib/registerApp.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');

// The build and dist roots point at a temp tree BEFORE anything reads them: the
// library modules copy the roots when they load
const ROOT = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-register-'));
require('./paths').setOverlayRoot(ROOT);
const { registerApp } = require('./registerApp');
const { createAppModule } = require('./appModule');

const BUILD_APPS_JSON = path.join(ROOT, 'build', 'apps.json');
const SEED_DIR = path.join(ROOT, 'dist', 'server', 'seed');
const DIST_APPS_JSON = path.join(SEED_DIR, 'apps.json');

/** A folder holding only a package.json with this appManifest (and an icon file beside it). */
function makeApp(appManifest) {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-'));
	fs.writeFileSync(path.join(dir, 'package.json'), JSON.stringify({ version: '1.0.0', appManifest }));
	fs.writeFileSync(path.join(dir, 'icon.svg'), '<svg/>');
	return dir;
}

/** Run the register step for an app folder; returns the task it reported on. */
async function register(appRoot) {
	const task = { output: '', skipped: null, skip: (why) => (task.skipped = why) };
	await registerApp(appRoot).run({ options: {} }, task);
	return task;
}

/** The entry an apps.json holds for an app id. */
function entryOf(file, id) {
	return JSON.parse(fs.readFileSync(file, 'utf8')).apps.find((app) => app.id === id);
}

test('a bundled app is registered with its entry URL in both apps.json files', async () => {
	await register(makeApp({ id: 'shown', name: 'Shown' }));
	for (const file of [BUILD_APPS_JSON, DIST_APPS_JSON]) {
		const entry = entryOf(file, 'rocketride.shown');
		assert.strictEqual(entry.entry, '/apps/rocketride.shown/remoteEntry.js');
	}
});

test('the module of a bundled app bundles, registers and copies', () => {
	const module = createAppModule({
		name: 'kept-ui',
		description: 'Kept',
		appRoot: makeApp({ id: 'kept', name: 'Kept' }),
	});
	const names = module.actions.map((action) => action.name);
	assert.deepStrictEqual(names, [
		'kept-ui:bundle',
		'kept-ui:register',
		'kept-ui:copy',
		'kept-ui:build',
		'kept-ui:clean',
	]);
});
