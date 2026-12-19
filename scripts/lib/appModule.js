// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * App Module Factory — generates a standard builder module for MF remote apps.
 *
 * Every remote app (models-ui, brandy-ui, hello-ui, etc.) follows the same
 * build pattern: bundle via rsbuild, register in apps.json, copy to dist.
 * This factory eliminates the boilerplate by generating the full module
 * definition from a minimal config.
 *
 * Build caching: each app's bundle action fingerprints its own src/,
 * shell/src, shared/src, and package.json.  If nothing changed and
 * build output exists, the bundle step is skipped.  --force bypasses the
 * cache.  When a rebuild IS needed, the build output directory is cleaned
 * first to prevent stale chunks.
 *
 * Usage:
 *   const { createAppModule } = require('../../../scripts/lib/appModule');
 *
 *   module.exports = createAppModule({
 *       name: 'models-ui',
 *       description: 'Model Server Monitor',
 *       appRoot: path.join(__dirname, '..'),
 *   });
 */

'use strict';

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const {
	execLocalBin,
	syncDir,
	formatSyncStats,
	removeDir,
	hasBuildInputChanged,
	saveSourceHash,
	setState,
	exists,
} = require('./index');
const { BUILD_ROOT, SEED_DIR, PROJECT_ROOT } = require('./paths');
const { registerApp, assertSafeAppId, servedAppIdOf, PLATFORM_DEVELOPER_ID } = require('./registerApp');

// The rsbuild config names the registry name from RR_DEVELOPER_ID (the
// manifest carries only the slug); for the apps this repo serves itself the
// namespace is the platform's, the same one registerApp.js writes to apps.json.
const BUILD_ENV = { ...process.env, RR_DEVELOPER_ID: PLATFORM_DEVELOPER_ID };
const registry = require('./registry');

// Shared dependency sources — same for every remote app. Dual-layout:
// the platform repo carries the shell SOURCE under packages/ and the
// shared library at apps/shared; standalone app repos carry the shared
// library at shared/ and the shell prebuilt in .rocketride/shell
// (vendored via client:update). Missing dirs hash as 'missing', so
// preferring the platform layout is safe.
const SHELL_UI_SRC = fs.existsSync(path.join(PROJECT_ROOT, 'packages', 'shell', 'src'))
	? path.join(PROJECT_ROOT, 'packages', 'shell', 'src')
	: path.join(PROJECT_ROOT, '.rocketride', 'shell');
const SHARED_UI_SRC = fs.existsSync(path.join(PROJECT_ROOT, 'apps', 'shared', 'src'))
	? path.join(PROJECT_ROOT, 'apps', 'shared', 'src')
	: path.join(PROJECT_ROOT, 'shared', 'src');

/**
 * Read an app's id from its package.json (appManifest.id), falling back to the
 * source folder name when absent/unreadable. The SERVED directory keys on this
 * so bundles live at dist/server/seed/apps/<appId>/, where the seed reads them,
 * and the server can authorize each fetch by app id.
 *
 * Emits a build WARNING whenever the fallback is used: the served directory then
 * carries the folder name instead of an app id, so apps_static answers every
 * fetch with a runtime 403 (no catalog entry matches) with no other build-time
 * signal. The fallback behaviour is kept — just made loud.
 *
 * @param {string} appRoot  - The app's root directory.
 * @param {string} fallback - Value to use when the id can't be read.
 * @returns {string} The app id (served directory name).
 */
function readAppId(appRoot, fallback) {
	try {
		const pkg = JSON.parse(fs.readFileSync(path.join(appRoot, 'package.json'), 'utf8'));
		const id = pkg.appManifest && pkg.appManifest.id;
		if (id) return servedAppIdOf(id);
		// No appManifest.id — serve under the folder name and warn loudly.
		console.warn(
			`  Warning: ${appRoot} has no appManifest.id — serving under "${fallback}"; ` +
				'apps_static will 403 at runtime (no matching catalog entry)'
		);
		return fallback;
	} catch {
		// package.json missing / unreadable / invalid JSON — same runtime-403 hazard.
		console.warn(
			`  Warning: could not read appManifest.id from ${appRoot} package.json — serving under "${fallback}"; ` +
				'apps_static will 403 at runtime (no matching catalog entry)'
		);
		return fallback;
	}
}

/**
 * SHA-256 of a file, or '' when it is not there.
 *
 * @param {string} file - Absolute path.
 * @returns {string} Hex digest, or '' when absent.
 */
function sha256(file) {
	try {
		return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
	} catch {
		return '';
	}
}

/**
 * The newest published snapshot of one app in the local file store.
 *
 * Versions live at `<store>/orgs/<org>/files/.deployments/<appId>/v0000NN-<sha>/dist/`,
 * which is exactly the tree the versioned serving route streams. Every org is
 * searched because the developer namespace that owns an app is not knowable
 * from here — a laptop has one, and taking the highest version across them is
 * the same answer the seed's own "latest" is.
 *
 * @param {string} appId - The app id.
 * @returns {{version: number, dir: string}|null} The newest snapshot, or null.
 */
function latestSnapshot(appId) {
	const store = process.env.ROCKETLIB_STORE || path.join(os.homedir(), '.rocketlib', 'store');
	const orgs = path.join(store, 'orgs');
	let best = null;
	let orgDirs = [];
	try {
		orgDirs = fs.readdirSync(orgs);
	} catch {
		return null;
	}
	for (const org of orgDirs) {
		const appDir = path.join(orgs, org, 'files', '.deployments', appId);
		let entries = [];
		try {
			entries = fs.readdirSync(appDir, { withFileTypes: true });
		} catch {
			continue;
		}
		for (const entry of entries) {
			// Each snapshot directory has a `v<N>-<sha>.json` record beside it.
			// Picking the record hashes `<record>.json/dist/remoteEntry.js`, which
			// is absent — an empty digest, and a false "not published".
			if (!entry.isDirectory()) continue;
			const match = /^v(\d+)-/.exec(entry.name);
			if (!match) continue;
			const version = Number.parseInt(match[1], 10);
			if (!best || version > best.version) best = { version, dir: path.join(appDir, entry.name) };
		}
	}
	return best;
}

/**
 * Whether the newest published version already carries what is built.
 *
 * The question `<app>:verify` asks, minus the throwing — a caller deciding
 * WHETHER to seed wants a boolean, not an exception.
 *
 * Compares the file the seeder would actually copy, out of
 * `dist/server/static/apps/<id>/`, rather than `build/apps/<id>/`. The two are
 * the same after a `:copy` step, but dist is what gets published, so dist is
 * the honest answer to "would seeding change anything".
 *
 * @param {string} appId - The app id, as the store names its deployment dir.
 * @param {string} distAppsDir - The served `apps` directory under dist.
 * @returns {boolean} True when a seed would publish nothing new. False when
 *   nothing is built under this id: absent an artifact there is nothing a skip
 *   could be justified by.
 */
function publishedCarriesBuild(appId, distAppsDir) {
	const built = path.join(distAppsDir, appId, 'remoteEntry.js');
	// Nothing built under this id: a seed cannot be SKIPPED on the strength of an
	// artifact that is not there. A wrong `distAppsDir`, or a `:copy` that never
	// ran, would otherwise read as "already published" and skip the deploy — the
	// silent no-op deploy this helper and `:verify` exist to catch.
	// `makeVerifyAction` throws on the same condition; a boolean caller gets the
	// same answer as "not published".
	if (!fs.existsSync(built)) return false;
	const snap = latestSnapshot(appId);
	// Never published at all: it has to be seeded.
	if (!snap) return false;
	return sha256(built) === sha256(path.join(snap.dir, 'dist', 'remoteEntry.js'));
}

/**
 * Create a standard builder module for an MF remote app.
 *
 * Generates actions: bundle, register, copy, build, clean, and optionally dev.
 *
 * @param {object} config
 * @param {string} config.name        - Module name (e.g. 'models-ui').
 * @param {string} config.description - Human-readable description.
 * @param {string} config.appRoot     - Absolute path to the app's root directory.
 * @param {boolean} [config.dev=false] - Include a :dev action for rsbuild dev server.
 * @returns {object} Builder module definition with name, description, and actions.
 */
function createAppModule({ name, description, appRoot, dev = false }) {
	// Derived paths — EVERYTHING keys on the app id (rsbuild's distPath, the
	// seed dir, apps.json URLs): build/apps/<appId> -> copied to
	// dist/server/seed/apps/<appId>/, which the seed copies into the store, so
	// the server serves + authorizes bundles by id, matching the apps.json
	// entry that registerApp writes.
	const appId = readAppId(appRoot, name);
	// appId is joined into the build/dist paths and public URLs below, so it
	// MUST be a filesystem-safe slug — the same guard registerApp enforces, so
	// a manifest id with a path separator or ".." can't escape build/apps/.
	assertSafeAppId(appId);
	const buildDir = path.join(BUILD_ROOT, 'apps', appId);
	const serverStaticDir = path.join(SEED_DIR, 'apps', appId);

	// Build input tracking
	const srcDir = path.join(appRoot, 'src');
	const pkgJson = path.join(appRoot, 'package.json');
	const buildHashKey = `${name}.buildHash`;

	// Source directories that affect this app's build output
	const inputDirs = [srcDir, SHELL_UI_SRC, SHARED_UI_SRC];
	const inputFiles = [pkgJson];

	// =========================================================================
	// ACTION FACTORIES
	// =========================================================================

	/**
	 * Bundle the app via rsbuild with build-input caching.
	 * Cleans the output directory before rebuilding to prevent stale chunks.
	 */
	function makeBundleAction() {
		return {
			run: async (ctx, task) => {
				// Fingerprint inputs before building so concurrent edits are detected on the next run.
				const { changed, hash } = await hasBuildInputChanged(buildHashKey, inputDirs, inputFiles);
				if (!ctx.options.force && !changed && (await exists(buildDir))) {
					task.output = 'No changes detected';
					return;
				}

				// Clean build output before rebuilding to prevent stale chunks
				await removeDir(buildDir);
				await execLocalBin('rsbuild', ['build'], { task, cwd: appRoot, env: BUILD_ENV });

				// Persist the pre-build hash so any concurrent edits force a rebuild next time
				await saveSourceHash(buildHashKey, hash);
			},
		};
	}

	/**
	 * Copy the built output to the server's seed directory.
	 */
	function makeCopyAction() {
		return {
			run: async (ctx, task) => {
				const stats = await syncDir(buildDir, serverStaticDir, { package: true });
				task.output = formatSyncStats(stats);
			},
		};
	}

	/**
	 * Compare what the browser would be served against what was just built.
	 *
	 * The shell loads every remote from `/apps/<appId>/v<N>/remoteEntry.js`, and
	 * a version is an IMMUTABLE SNAPSHOT taken by the seed — not a view of
	 * build/. So a build that lands without a seed is invisible: the toolchain
	 * reports success at every step and the page keeps running the last
	 * snapshot, which is indistinguishable from a change that "did not work".
	 * Whole evenings have gone into that gap.
	 *
	 * Local files only, deliberately: the check must work with the server down,
	 * and the snapshot on disk IS what the versioned route streams.
	 */
	function makeVerifyAction() {
		return {
			run: async (ctx, task) => {
				const built = path.join(buildDir, 'remoteEntry.js');
				if (!fs.existsSync(built)) {
					throw new Error(`${name}: nothing built yet — run ${name}:build first`);
				}

				// The seeder publishes the STAGED copy under dist/, not build/, and
				// publishedCarriesBuild() judges by it. A stage behind the build
				// means a "carries this build" here and a re-seed of the old bytes
				// there — so the stage has to match before the snapshot is asked.
				const staged = path.join(serverStaticDir, 'remoteEntry.js');
				if (!fs.existsSync(staged)) {
					throw new Error(`${name}: nothing staged yet — run ${name}:copy first`);
				}
				if (sha256(staged) !== sha256(built)) {
					throw new Error(`${name}: the staged bundle in dist/ is not this build — run ${name}:copy before seeding`);
				}

				const snapshot = latestSnapshot(appId);
				if (!snapshot) {
					throw new Error(
						`${name}: no published version found in the store for "${appId}" — ` +
						'seed one with `engine extension/saas/tools/appseed.py --force`',
					);
				}

				const a = sha256(built);
				const b = sha256(path.join(snapshot.dir, 'dist', 'remoteEntry.js'));
				if (a !== b) {
					throw new Error(
						`${name}: v${snapshot.version} does NOT carry this build ` +
						`(built ${a.slice(0, 10)}, published ${b.slice(0, 10)}). ` +
						'Re-seed: `engine extension/saas/tools/appseed.py --force`',
					);
				}
				// The version number is the point of the success line: it is what
				// the browser's network tab shows, so a tab loading any other
				// version is loading a bundle nobody here built.
				task.output = `v${snapshot.version} carries this build (${a.slice(0, 10)})`;
			},
		};
	}

	// =========================================================================
	// MODULE DEFINITION
	// =========================================================================

	const actions = [
		// Internal actions (no description — not shown in builder --help)
		{ name: `${name}:bundle`, action: makeBundleAction },
		{ name: `${name}:register`, action: () => registerApp(appRoot) },
		{ name: `${name}:copy`, action: makeCopyAction },

		// "Is what the browser gets what I just built?" — the one question the
		// rest of this pipeline cannot answer. Its own action rather than a
		// step of :build, because the answer only becomes true after the SEED,
		// which is a separate command run against a running database.
		{
			name: `${name}:verify`,
			action: makeVerifyAction,
			description: `Check the published version of ${name} carries this build`,
		},

		// Full build: bundle → register → copy. Every app depends on the
		// shell, so in repos that CARRY the shell module its build runs
		// first: apps install .rocketride/shell/shell.tgz, and on a fresh
		// clone that file is the bootstrap STUB until shell:build replaces
		// it (the chained install relinks every member) — typechecking
		// against the stub is what "has no exported member 'X'" storms are.
		// shell:build's own steps already compile the TS client SDK; the
		// bare SDK step only applies where no shell module exists.
		// Standalone app repos have neither — the SDK arrives prebuilt
		// inside the vendored shell package. Checked at action-build time
		// (after discovery), so one canonical step list serves every repo.
		{
			name: `${name}:build`,
			action: () => {
				const steps = [];
				if (registry.getAction('shell:build')) {
					steps.push('shell:build');
				} else if (registry.getAction('client-typescript:build')) {
					steps.push('client-typescript:build');
				}
				steps.push(`${name}:bundle`, `${name}:register`, `${name}:copy`);
				return { description: `Build ${name}`, steps };
			},
		},

		// Clean build artifacts and cached hash
		{
			name: `${name}:clean`,
			action: () => ({
				description: `Clean ${name}`,
				run: async (ctx, task) => {
					await removeDir(buildDir);
					await removeDir(serverStaticDir);
					// The pipes registerApp copies beside the bundle (R303)
					await removeDir(`${serverStaticDir}.source`);
					await removeDir(path.join(appRoot, 'dist'));
					await setState(buildHashKey, null);
					task.output = `Cleaned ${name}`;
				},
			}),
		},
	];

	// Optional dev server action
	if (dev) {
		actions.push({
			name: `${name}:dev`,
			action: () => ({
				description: `Start ${name} (dev)`,
				run: async (ctx, task) => {
					task.output = 'Starting development server...';
					await execLocalBin('rsbuild', ['dev'], { task, cwd: appRoot, env: BUILD_ENV });
				},
			}),
		});
	}

	return { name, description, actions };
}

module.exports = { createAppModule, publishedCarriesBuild };
