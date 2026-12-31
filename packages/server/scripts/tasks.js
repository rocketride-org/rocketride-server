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
 * Server and engine build modules
 *
 * `engine:*` is the C++ side alone: the engine, the C++ node libraries and what
 * they need to start (the Python runtime of the vcpkg tree, the JRE, the
 * compiler's runtime libraries). It decides whether that is compiled here or
 * downloaded, by one signature of the sources it is made from.
 *
 * `server:*` builds the distribution around it: rocketlib, pip, the ai modules,
 * the Python nodes, the shell and the clients.
 */

const path = require('path');
const os = require('os');
const { glob } = require('glob');
const {
	getState,
	setState,
	updateState,
	removeDirs,
	removeMatching,
	syncDir,
	syncFile,
	removeFiles,
	formatSyncStats,
	execCommand,
	runPytest,
	capXdistArgs,
	pytestPatternArgs,
	PROJECT_ROOT,
	BUILD_ROOT,
	DIST_ROOT,
	OVERLAY_ROOT,
	isWindows,
	isMac,
	isLinux,
	getExecName,
	getSharedName,
	getSymName,
	getImportName,
	exists,
	readJson,
	writeJson,
	mkdir,
	copyFile,
	removeFile,
	loadPackageJson,
	DOWNLOADS_DIR,
	downloadGitHubFile,
	createArchive,
	extractArchive,
	parallel,
	sequence,
	whenNot,
	fingerprint,
	cachedContentHash,
	contentHash,
	taskDebug,
	STATE_FILE,
	getBuildBaseEnv,
	invokingHome,
	SEED_DIR,
} = require('../../../scripts/lib');
const { runCompilerSetup } = require('../../../scripts/compiler');
const cmake = require('../../../scripts/lib/cmake');
const vcpkg = require('../../vcpkg/scripts/tasks');
const {
	parseNmSymbols,
	definedFunctions,
	multiarchLibDir,
	realCompiler,
	embeddedPythonProblems,
	embeddedPythonBuildProblems,
	takenOverSystemSymbols,
	executableStackProblem,
	distinctElfFiles,
	missingEngineFiles,
} = require('./runtime-libs');

// Paths
const PACKAGES_DIR = path.join(PROJECT_ROOT, 'packages');
const SERVER_DIR = path.join(PACKAGES_DIR, 'server');
const DIST_DIR = path.join(DIST_ROOT, 'server');
const DIST_ARTIFACTS_DIR = path.join(DIST_ROOT, 'artifacts');

// The engine's Python library. Python, so no input of the C++ build: every build
// syncs it from here, and the engine bundle never holds it
const ROCKETLIB_DIR = path.join(PACKAGES_DIR, 'rocketlib');

// The JRE and the jars the engine loads are built from here
const JAVA_DIR = path.join(PACKAGES_DIR, 'java');

// An engine bundle packed here: untested first, moved once every suite of the engine passed on it (ENGINE_SUITES)
const ENGINE_UNTESTED_DIR = path.join(DIST_ARTIFACTS_DIR, 'engine-untested');
const ENGINE_BUNDLE_DIR = path.join(DIST_ARTIFACTS_DIR, 'engine');

// The nodes this build seeds, each in its own folder: a C++ node's library is beside its definition
const SEED_NODES_DIR = path.join(SEED_DIR, 'nodes');

// What the engine is compiled from, under packages/server
const ENGINE_INPUT_DIRS = ['engine', 'engine-core', 'engine-lib', 'engine-mod', 'cmake'];
const ENGINE_INPUT_FILES = ['CMakeLists.txt', 'vcpkg.json'];

// Never an input: the version files a configure generates. The test trees
// (engine-core/test, engine-lib/test, engine-mod/test) ARE inputs, though they
// build no part of the engine: a cached engine is taken as tested, so the
// signature has to change when the tests do, or an edit to a test alone would
// reuse the proof of the tests as they were
const ENGINE_INPUT_EXCLUDE = ['version.h', 'version.rc'];

// Never an input of a C++ node's folder: the target/ an IDE builds its pom into, and its README.md.
// nodes:docs-generate rewrites every node README during a build on main, stage and develop, so a README in the
// signature made every such build change the signature it had downloaded its engine by. No library is compiled
// from a README, and none is in the engine bundle: nodes:sync seeds it from the checkout on every build
const NODE_INPUT_EXCLUDE = ['target', 'README.md'];

// The vcpkg.json a node installs from too, and our ports and triplets
const VCPKG_DIRS = {
	manifest: SERVER_DIR,
	overlayPorts: path.join(SERVER_DIR, 'cmake', 'ports'),
	overlayTriplets: path.join(SERVER_DIR, 'cmake', 'triplets'),
};

// =============================================================================
// Platform Detection
// =============================================================================

function getPlatformInfo(options = {}) {
	const platform = os.platform();
	const arch = options.arch || os.arch();

	if (isWindows()) {
		return { name: 'win64', os: 'windows', ext: 'zip' };
	} else if (isMac()) {
		const darwinArch = arch === 'arm64' ? 'arm64' : 'x64';
		return {
			name: `darwin-${darwinArch}`,
			os: 'darwin',
			arch: darwinArch,
			ext: 'tar.gz',
		};
	} else if (isLinux()) {
		return { name: 'linux-x64', os: 'linux', ext: 'tar.gz' };
	}
	throw new Error(`Unsupported platform: ${platform}-${arch}`);
}

async function getPackageInfo(options = {}) {
	const { version } = await loadPackageJson();
	const platform = getPlatformInfo(options);
	const releaseTag = `server-v${version}`;
	const prereleaseTag = `${releaseTag}-${options.suffix || 'prerelease'}`;
	const baseName = `rocketride-${releaseTag}-${platform.name}`;
	const manifestFilename = `${baseName}.manifest.json`;
	const distFilename = `${baseName}.${platform.ext}`;
	const distFile = path.join(DIST_ARTIFACTS_DIR, distFilename);

	return {
		releaseTag,
		prereleaseTag,
		baseName,
		manifestFilename,
		distFilename,
		distFile,
	};
}

// =============================================================================
// Prebuilt Downloads
// =============================================================================

// One release holding the engine bundles CI built and tested, each named by the
// signature of the sources it was compiled from (ci.yml publishes them)
const ENGINE_CACHE_TAG = 'engine-cache';
const ENGINE_CACHE_PREFIX = `${ENGINE_CACHE_TAG}_rocketride-engine-`;

/**
 * The signature of the C++ build: one hash over everything the engine and the
 * C++ node libraries are compiled from, and nothing else.
 *
 * The engine's sources and CMake files with their test trees (the tests a
 * cached engine is taken to have passed), the vcpkg manifest, ports, triplets
 * and version, the Java sources behind the jars and the Java version the JRE
 * is downloaded by, and the folder of every C++ node (a folder under the
 * node sources with a CMakeLists.txt: found, not listed) but for its README.md
 * (NODE_INPUT_EXCLUDE). Python is no part of it,
 * so a change to rocketlib, ai or a Python node keeps the signature, and the
 * engine built from it.
 *
 * Content, read under paths relative to the repository, so the value is the
 * same on every machine and in a tree that holds this one as a submodule.
 *
 * @param {object} [task] - The calling task, for its output.
 * @returns {Promise<string>} A SHA-256 hex digest.
 */
async function engineSignature(task) {
	const crypto = require('crypto');
	const fs = require('fs');
	const parts = [];

	for (const dir of ENGINE_INPUT_DIRS) {
		const digest = await cachedContentHash(path.join(SERVER_DIR, dir), `engine.inputs.${dir}`, {
			task,
			exclude: ENGINE_INPUT_EXCLUDE,
		});
		parts.push(`server/${dir}=${digest}`);
	}
	for (const file of ENGINE_INPUT_FILES) {
		// CR stripped, as contentHash does: a CRLF checkout signs as the LF one it came from
		const text = fs.readFileSync(path.join(SERVER_DIR, file), 'utf8').replace(/\r/g, '');
		parts.push(`server/${file}=${crypto.createHash('sha256').update(text).digest('hex')}`);
	}
	parts.push(`java=${await cachedContentHash(JAVA_DIR, 'engine.inputs.java', { task, exclude: ['target'] })}`);
	// The JRE in the bundle is the Temurin release the root package.json pins
	// (packages/java reads it there, and refuses a package.json that pins none):
	// another release is another bundle
	const rootPackage = (await readJson(path.join(PROJECT_ROOT, 'package.json'))) ?? {};
	parts.push(`jdk=${rootPackage.java?.jdkVersion ?? ''}`);
	parts.push(`vcpkg=${await vcpkg.getVcpkgVersion()}`);

	// Read when called: the nodes module reads this one's exports as it loads
	const { CPP_NODE_DIRS } = require('../../../nodes/scripts/tasks');
	for (const { name, dir } of CPP_NODE_DIRS) {
		const digest = await cachedContentHash(dir, `engine.inputs.node-${name}`, {
			task,
			exclude: NODE_INPUT_EXCLUDE,
		});
		parts.push(`node/${name}=${digest}`);
	}

	return crypto.createHash('sha256').update(parts.join('\n')).digest('hex');
}

// =============================================================================
// Engine Digest
// =============================================================================

// Where a compile records, file by file, what it was made from. Under dist/server,
// and registered as an engine file of its own, so every platform's bundle carries it
// (the rest of symbols/ is there only off Windows, and only when dump_syms ran)
const ENGINE_DIGEST_NAME = path.join('symbols', 'digest.json');
const ENGINE_DIGEST_DIST = path.join(DIST_DIR, ENGINE_DIGEST_NAME);
// The same record as the compile wrote it, before anything was compiled
const ENGINE_DIGEST_BUILD = path.join(BUILD_ROOT, 'engine-digest.json');

// How many differing files one report names
const DIGEST_REPORT_FILES = 25;

/**
 * Every input of the engine signature, read file by file: the record a compile
 * writes beside its engine (symbols/digest.json).
 *
 * The signature says only that something among the inputs differs; this says
 * which file. Each file goes by the name of its input and its path under it
 * (`server/engine-lib/...`, `java/...`, `node/hash/...`), never by a path of
 * this machine, and each hash is of the file's text with CR removed, as the
 * signature reads it: the record means the same on every platform and in a
 * tree that holds this one as a submodule.
 *
 * Nothing is taken from the fingerprint cache: every file is read. The
 * signature it returns is computed from what was read, in the order
 * engineSignature uses, so the two agree unless a file changed without its
 * size or time changing.
 *
 * @returns {Promise<{signature: string, inputs: Object, files: Object}>}
 */
async function engineDigest() {
	const crypto = require('crypto');
	const fs = require('fs');
	const files = {};
	const dirs = {};
	const parts = [];

	const tree = async (key, dir, exclude) => {
		const perFile = {};
		const digest = await contentHash(dir, { exclude, perFile });
		for (const [rel, hash] of Object.entries(perFile)) files[`${key}/${rel}`] = hash;
		dirs[key] = dir;
		return digest;
	};

	for (const dir of ENGINE_INPUT_DIRS) {
		parts.push(`server/${dir}=${await tree(`server/${dir}`, path.join(SERVER_DIR, dir), ENGINE_INPUT_EXCLUDE)}`);
	}
	for (const file of ENGINE_INPUT_FILES) {
		const text = fs.readFileSync(path.join(SERVER_DIR, file), 'utf8').replace(/\r/g, '');
		const hash = crypto.createHash('sha256').update(text).digest('hex');
		files[`server/${file}`] = hash;
		parts.push(`server/${file}=${hash}`);
	}
	dirs.server = SERVER_DIR;
	parts.push(`java=${await tree('java', JAVA_DIR, ['target'])}`);
	const rootPackage = (await readJson(path.join(PROJECT_ROOT, 'package.json'))) ?? {};
	const inputs = { jdk: String(rootPackage.java?.jdkVersion ?? ''), vcpkg: String(await vcpkg.getVcpkgVersion()) };
	parts.push(`jdk=${inputs.jdk}`);
	parts.push(`vcpkg=${inputs.vcpkg}`);

	const { CPP_NODE_DIRS } = require('../../../nodes/scripts/tasks');
	for (const { name, dir } of CPP_NODE_DIRS) {
		parts.push(`node/${name}=${await tree(`node/${name}`, dir, NODE_INPUT_EXCLUDE)}`);
	}

	// The record is no input of its own: it would change the signature it records
	for (const [key, dir] of Object.entries(dirs)) {
		// `server` is only where the two lone files are: the folder itself is no input
		if (key === 'server') continue;
		for (const record of [ENGINE_DIGEST_DIST, ENGINE_DIGEST_BUILD]) {
			const rel = path.relative(dir, record);
			if (!rel.startsWith('..') && !path.isAbsolute(rel)) {
				throw new Error(`The engine digest ${record} lies inside the signature input ${dir}`);
			}
		}
	}

	return { signature: crypto.createHash('sha256').update(parts.join('\n')).digest('hex'), inputs, files };
}

/**
 * What differs between two engine digests, in words: the signatures, the
 * inputs that are no file, then each file added, removed or changed with both
 * hashes. The hashes are read from disk: git is not asked.
 *
 * @param {Object} recorded - The digest that was written
 * @param {Object} current - The digest of the sources as they are (engineDigest)
 * @returns {string[]} The lines, empty when the two agree
 */
function digestDifferences(recorded, current) {
	const lines = [];
	if (recorded.signature !== current.signature) {
		lines.push(`signature recorded ${recorded.signature}`, `signature now      ${current.signature}`);
	}
	for (const key of new Set([...Object.keys(recorded.inputs ?? {}), ...Object.keys(current.inputs ?? {})])) {
		const was = recorded.inputs?.[key];
		const now = current.inputs?.[key];
		if (was !== now) lines.push(`input ${key}: recorded ${was ?? '(none)'}, now ${now ?? '(none)'}`);
	}

	const changed = [];
	for (const name of new Set([...Object.keys(recorded.files ?? {}), ...Object.keys(current.files ?? {})])) {
		const was = recorded.files?.[name];
		const now = current.files?.[name];
		if (was === now) continue;
		changed.push({
			name,
			line: `${was ? (now ? 'changed' : 'removed') : 'added  '} ${name}  ${was ?? '-'} -> ${now ?? '-'}`,
		});
	}
	changed.sort((a, b) => (a.name < b.name ? -1 : 1));
	if (changed.length) lines.push(`${changed.length} file(s) differ:`);
	for (const { line } of changed.slice(0, DIGEST_REPORT_FILES)) lines.push(`  ${line}`);
	if (changed.length > DIGEST_REPORT_FILES) lines.push(`  ... and ${changed.length - DIGEST_REPORT_FILES} more`);

	return lines;
}

/**
 * Fails unless the engine's sources are, file by file, what a digest recorded.
 *
 * @param {Object} recorded - The digest to hold the sources to
 * @param {string} when - What was just done, for the message ("after the compile")
 * @returns {Promise<Object>} The digest of the sources as they are
 */
async function requireEngineDigest(recorded, when) {
	const current = await engineDigest();
	const lines = digestDifferences(recorded, current);
	if (lines.length) {
		throw new Error(
			`The engine's sources are not what was recorded ${when}. The engine signature covers them, ` +
				'so an engine built or packed now would go by a signature its sources do not have.\n' +
				lines.join('\n')
		);
	}
	return current;
}

/** The digest beside the engine in dist/server, or null when that engine carries none. */
async function readEngineDigest() {
	return (await exists(ENGINE_DIGEST_DIST)) ? await readJson(ENGINE_DIGEST_DIST) : null;
}

/**
 * Says why the engine in dist/server no longer fits these sources, when it does not.
 *
 * Called where the signature just computed is not the one the engine here was
 * built or downloaded under. The digest beside the engine names the files; the
 * signature alone would only lead to a silent compile.
 *
 * A downloaded engine in CI is the case that must not go on: the job fetched an
 * engine for its checkout and set up no compiler, so sources that differ now
 * were changed by the job itself. It fails here, with the files. Anywhere else
 * (a developer who edited a C++ file) the files are printed and the build
 * compiles, as it always did.
 *
 * @param {string} signature - The signature of the sources as they are
 * @param {Object} task - Task to report on
 */
async function explainStaleEngine(signature, task) {
	const held = await getState('server.buildHash');
	if (!held || held === signature) return;
	const downloaded = (await getState('server.downloadHash')) === held;
	const origin = downloaded ? 'downloaded' : 'compiled';
	const what = `The ${origin} engine in dist/server is of signature ${held.slice(0, 16)}`;

	const recorded = await readEngineDigest();
	let lines;
	if (!recorded) {
		lines = [
			`it carries no ${ENGINE_DIGEST_NAME} (made by an older builder), so the files that differ cannot be named`,
		];
	} else if (recorded.signature !== held) {
		lines = [
			`its ${ENGINE_DIGEST_NAME} records another signature, ${recorded.signature.slice(0, 16)}: not compared`,
		];
	} else {
		lines = digestDifferences(recorded, await engineDigest());
		if (!lines.length) lines = ['no file differs from its digest: the signature moved for another reason'];
	}

	const message = `${what}; these sources give ${signature.slice(0, 16)}.\n${lines.join('\n')}`;
	if (downloaded && process.env.CI) {
		throw new Error(
			`${message}\nThis run downloaded its engine and is not set up to compile one. A step of the run ` +
				'changed the sources the engine signature covers; that step has to stop writing there.'
		);
	}
	for (const line of message.split('\n')) task.output = line;
}

/**
 * The names an engine bundle goes by, in the cache and on disk.
 *
 * @param {string} signature - The engine signature the bundle was built from
 * @param {Object} [options] - Build options (arch)
 * @returns {{baseName: string, manifestFilename: string, distFilename: string}}
 */
function engineBundleInfo(signature, options = {}) {
	const { name, ext } = getPlatformInfo(options);
	const baseName = `rocketride-engine-${signature.slice(0, 16)}-${name}`;
	return { baseName, manifestFilename: `${baseName}.manifest.json`, distFilename: `${baseName}.${ext}` };
}

/**
 * The cache's bundle built from this signature, or null when it holds none.
 *
 * The names carry only part of the signature, so the manifest's whole one is
 * compared.
 *
 * @returns {Promise<Object|null>} The bundle's names and its manifest
 */
async function findBundle(signature, options, task) {
	const bundle = engineBundleInfo(signature, options);
	task.output = `Checking the engine cache for ${signature.slice(0, 16)}...`;

	const manifestPath = await downloadGitHubFile(ENGINE_CACHE_TAG, bundle.manifestFilename, task);
	const manifest = manifestPath ? await readJson(manifestPath) : null;
	if (manifest?.server?.buildHash !== signature) return null;

	return { ...bundle, manifest };
}

/**
 * Lists a downloaded bundle's files for packaging, as the compile that made
 * them listed them: server:package of a tree whose engine was downloaded
 * packs the engine too, and engine:package knows what a bundle holds.
 *
 * @param {Object} manifest - The bundle's manifest
 */
async function registerBundle(manifest) {
	await forgetBundle();
	const listed = manifest.enginePackage ?? {};
	for (const [src, files] of Object.entries(listed)) {
		await setState(['package', src], files);
		await setState(['enginePackage', src], files);
	}
	await setState('engine.bundleSources', Object.keys(listed));
}

/** Drops what registerBundle listed: a compile here lists its own files. */
async function forgetBundle() {
	for (const src of (await getState('engine.bundleSources')) ?? []) {
		await setState(['package', src], null);
		await setState(['enginePackage', src], null);
	}
	await setState('engine.bundleSources', null);
}

/**
 * Whether the engine in dist/server needs no test run: it came from the cache,
 * which holds only bundles that passed, or it passed here at this signature.
 */
async function engineProven() {
	const built = await getState('server.buildHash');
	if (!built) return false;
	return (await getState('server.downloadHash')) === built || (await getState('engine.tested')) === built;
}

// =============================================================================
// State Management
// =============================================================================

async function isConfigured(cmakeConfig) {
	const configured = await getState('server.configured');
	if (configured !== true) return false;

	// Check whether CMAKE_BUILD_TYPE has been changed
	if (cmakeConfig && (await getState('server.buildType')) !== cmakeConfig) return false;

	// Check CMakeCache.txt exists
	const cmakeCache = path.join(BUILD_ROOT, 'CMakeCache.txt');
	if (!(await exists(cmakeCache))) return false;

	// Check vcpkg packages are installed (manifest or classic path)
	const vcpkgInstalled = await vcpkg.getVcpkgInstalledDir();
	if (!(await exists(vcpkgInstalled))) return false;

	return true;
}

/**
 * The build type of the engine in dist/server. A downloaded engine is Release,
 * since server:package packs nothing else; a compiled one has the type the
 * tree was configured for, Release when the state predates that field.
 * @returns {Promise<string>} e.g. 'Release' or 'Sanitize'
 */
async function distEngineType() {
	const buildHash = await getState('server.buildHash');
	if (buildHash && (await getState('server.downloadHash')) === buildHash) return 'Release';
	return (await getState('server.buildType')) || 'Release';
}

// Static copy helpers removed - now using existence checks instead of state

async function updateServerState(updates) {
	const stateUpdates = {};
	for (const [key, value] of Object.entries(updates)) {
		stateUpdates[`server.${key}`] = value;
	}
	await updateState(stateUpdates);
}

// =============================================================================
// Helpers
// =============================================================================

async function getPythonLibDest(_options = {}) {
	if (isWindows()) {
		return path.join(DIST_DIR, 'lib');
	} else {
		const pythonVersion = await vcpkg.getPythonVersion();
		return path.join(DIST_DIR, 'lib', `python${pythonVersion}`);
	}
}

// =============================================================================
// Static Copy Helpers
// =============================================================================

async function copySambaLibs(options = {}) {
	if (!isMac()) return { copied: false, reason: 'Not macOS' };

	const vcpkgInstalled = await vcpkg.getVcpkgInstalledDir(options);
	const sambaSrc = path.join(vcpkgInstalled, 'samba');

	if (!(await exists(sambaSrc))) {
		return { copied: false, reason: 'Samba not found in vcpkg' };
	}

	const sambaDest = path.join(DIST_DIR, 'samba');
	await mkdir(sambaDest);
	const stats = await syncDir(sambaSrc, sambaDest, { mirror: false, package: true, engine: true });
	return { copied: true, stats };
}

async function copyJavaJre() {
	const jreSrc = path.join(BUILD_ROOT, 'java', 'jre');
	const jreDest = path.join(DIST_DIR, 'java', 'jre');

	if (!(await exists(jreSrc))) {
		return { copied: false, reason: 'JRE not found (run java setup first)' };
	}

	await mkdir(path.dirname(jreDest));
	const stats = await syncDir(jreSrc, jreDest, { mirror: false, package: true, engine: true });

	return { copied: true, stats };
}

async function copyPythonEnv(options = {}) {
	const vcpkgInstalled = await vcpkg.getVcpkgInstalledDir(options);

	if (!(await exists(vcpkgInstalled))) {
		return { copied: false, reason: 'vcpkg not installed' };
	}

	const pythonLibDest = await getPythonLibDest(options);

	let pythonLibSrc;
	if (isWindows()) {
		pythonLibSrc = path.join(vcpkgInstalled, 'tools', 'python3', 'lib');
	} else {
		const pythonVersion = await vcpkg.getPythonVersion();
		pythonLibSrc = path.join(vcpkgInstalled, 'lib', `python${pythonVersion}`);
	}

	const stats = {};

	await syncDir(pythonLibSrc, pythonLibDest, { mirror: false, package: true, engine: true }, stats);

	const includeDir = path.join(vcpkgInstalled, 'include');
	if (await exists(includeDir)) {
		const pythonIncludeDirs = await glob('python*', { cwd: includeDir, absolute: true });
		for (const pyIncludeDir of pythonIncludeDirs) {
			await syncDir(
				pyIncludeDir,
				path.join(DIST_DIR, 'include', path.basename(pyIncludeDir)),
				{ package: true, engine: true },
				stats
			);
		}
	}

	if (isWindows()) {
		const libDir = path.join(vcpkgInstalled, 'lib');
		const libsDest = path.join(DIST_DIR, 'libs');
		await syncDir(libDir, libsDest, { pattern: 'python*.lib', package: true, engine: true }, stats);

		const binDir = path.join(vcpkgInstalled, 'bin');
		await syncDir(binDir, DIST_DIR, { pattern: 'python*.dll', mirror: false, package: true, engine: true }, stats);

		const dllsDir = path.join(vcpkgInstalled, 'tools', 'python3', 'DLLs');
		await syncDir(dllsDir, path.join(DIST_DIR, 'DLLs'), { package: true, engine: true }, stats);
	}

	return { copied: true, stats };
}

/**
 * Puts rocketlib into dist/server from its source: its lib beside the Python
 * library, its pip script and the Python baseline at the engine root.
 *
 * Every build runs it, whether the engine was compiled or downloaded: an engine
 * bundle holds none of it, so what is in dist is always this checkout's.
 */
async function syncRocketlib(options = {}) {
	const rocketlibLib = path.join(ROCKETLIB_DIR, 'lib');
	const pythonLibDest = await getPythonLibDest(options);

	if (!(await exists(rocketlibLib))) {
		return { synced: false, reason: 'Source not found' };
	}

	await mkdir(pythonLibDest);
	const stats = await syncDir(rocketlibLib, pythonLibDest, { mirror: false, package: true });

	if (isWindows()) {
		const pipBat = path.join(ROCKETLIB_DIR, 'pip', 'pip.bat');
		await syncFile(pipBat, path.join(DIST_DIR, 'pip.bat'), { package: true }, stats);
	} else {
		const pipSh = path.join(ROCKETLIB_DIR, 'pip', 'pip.sh');
		await syncFile(pipSh, path.join(DIST_DIR, 'pip'), { package: true }, stats);
	}

	// The engine's Python baseline, common to every Python module (nodes, ai, ...). At the engine
	// root, where depends() finds it among the engine's own requirement files
	const baseline = path.join(ROCKETLIB_DIR, 'requirements.txt');
	await syncFile(baseline, path.join(DIST_DIR, 'requirements.txt'), { package: true }, stats);

	return { synced: true, stats };
}

// Registered for packaging: a release archive without them gives an engine that
// cannot load (exit 127) wherever the host has no matching libc++.
function stageRuntimeLib(src, dest) {
	return syncFile(src, dest, { package: true, engine: true });
}

// The lib dirs of the clang the build configured (CMAKE_CXX_COMPILER in the
// CMake cache), the per-target dir first: where that compiler's own libc++ is.
// Empty when nothing was configured here (a prebuilt engine).
async function compilerRuntimeDirs() {
	const cache = path.join(BUILD_ROOT, 'CMakeCache.txt');
	if (!(await exists(cache))) return [];
	const fs = require('fs');
	const entries = fs.readFileSync(cache, 'utf8').split(/\r?\n/);
	const valueOf = (key) => {
		const line = entries.find((entry) => entry.startsWith(`${key}:`));
		return line ? line.slice(line.indexOf('=') + 1).trim() : '';
	};
	// The compiler as configured, when its path is absolute; else the archiver
	// CMake found beside it (the cache can hold a bare "clang++", found on the
	// PATH of that configure); else the compiler on today's PATH
	const compiler = valueOf('CMAKE_CXX_COMPILER');
	const candidates = [compiler, valueOf('CMAKE_CXX_COMPILER_AR'), valueOf('CMAKE_CXX_COMPILER_RANLIB')].filter(
		(tool) => tool && path.isAbsolute(tool)
	);
	if (compiler && !path.isAbsolute(compiler)) {
		for (const dir of (process.env.PATH || '').split(path.delimiter)) {
			if (dir) candidates.push(path.join(dir, compiler));
		}
	}
	let tool = '';
	for (const candidate of candidates) {
		// /usr/bin/clang++ or /usr/local/bin/clang++ is a link to the real one, and
		// /usr/lib/ccache/clang++ is ccache's: the real compiler is the next on the PATH
		tool = realCompiler(candidate);
		if (tool) break;
	}
	if (!tool) return [];
	const prefix = path.dirname(path.dirname(tool));
	const triple = `${process.arch === 'arm64' ? 'aarch64' : 'x86_64'}-unknown-linux-gnu`;
	return [path.join(prefix, 'lib', triple), path.join(prefix, 'lib')];
}

async function copyClangRuntimeLibs() {
	if (!isLinux()) return { copied: false, reason: 'Not Linux' };

	const destLib = path.join(DIST_DIR, 'lib');
	await mkdir(destLib);

	// The compiler the build used comes first: its libc++ is the one the engine
	// and the nodes were compiled against. A distro libc++ found first used to
	// win over it: on a host building with the ~/toolchains clang 18 beside a
	// distro libc++ 14 (rr-linux, a saas compile-path image), dist shipped
	// libc++ 14, and the azure and msservices nodes died on their first
	// exception_ptr (a symbol libc++ 18 added). checkRuntimeLibs is the guard
	for (const dir of await compilerRuntimeDirs()) {
		const libcpp = path.join(dir, 'libc++.so.1');
		if (!(await exists(libcpp))) continue;
		await stageRuntimeLib(libcpp, path.join(destLib, 'libc++.so.1'));
		for (const name of ['libc++abi.so.1', 'libunwind.so.1']) {
			const src = path.join(dir, name);
			if (await exists(src)) await stageRuntimeLib(src, path.join(destLib, name));
		}
		if (!(await exists(path.join(destLib, 'libunwind.so.1')))) {
			const multiarch = multiarchLibDir(process.arch);
			const systemUnwinds = multiarch
				? [path.join(multiarch, 'libunwind.so.1'), path.join(multiarch, 'libunwind.so.8')]
				: [];
			for (const unwind of systemUnwinds) {
				if (await exists(unwind)) {
					await stageRuntimeLib(unwind, path.join(destLib, 'libunwind.so.1'));
					break;
				}
			}
		}
		return { copied: true, version: `compiler (${dir})` };
	}

	const clangVersions = ['18', '16', '15', '10'];
	for (const ver of clangVersions) {
		const llvmLib = `/usr/lib/llvm-${ver}/lib`;
		const libcpp = path.join(llvmLib, 'libc++.so.1');

		if (await exists(libcpp)) {
			await stageRuntimeLib(libcpp, path.join(DIST_DIR, 'lib', 'libc++.so.1'));

			const libcppabi = path.join(llvmLib, 'libc++abi.so.1');
			if (await exists(libcppabi)) {
				await stageRuntimeLib(libcppabi, path.join(DIST_DIR, 'lib', 'libc++abi.so.1'));
			}

			const multiarch = multiarchLibDir(process.arch);
			const unwindPaths = [
				path.join(llvmLib, 'libunwind.so.1'),
				...(multiarch ? [path.join(multiarch, 'libunwind.so.1'), path.join(multiarch, 'libunwind.so.8')] : []),
			];

			for (const unwindPath of unwindPaths) {
				if (await exists(unwindPath)) {
					await stageRuntimeLib(unwindPath, path.join(DIST_DIR, 'lib', 'libunwind.so.1'));
					break;
				}
			}

			return { copied: true, version: ver };
		}
	}

	const systemLib = multiarchLibDir(process.arch);
	const systemLibcpp = systemLib ? path.join(systemLib, 'libc++.so.1') : '';

	if (systemLibcpp && (await exists(systemLibcpp))) {
		await stageRuntimeLib(systemLibcpp, path.join(destLib, 'libc++.so.1'));

		const systemLibcppabi = path.join(systemLib, 'libc++abi.so.1');
		if (await exists(systemLibcppabi)) {
			await stageRuntimeLib(systemLibcppabi, path.join(destLib, 'libc++abi.so.1'));
		}

		const systemUnwind = path.join(systemLib, 'libunwind.so.1');
		if (await exists(systemUnwind)) {
			await stageRuntimeLib(systemUnwind, path.join(destLib, 'libunwind.so.1'));
		}

		return { copied: true, version: 'system' };
	}

	// Fedora / RHEL-family: clang's libc++ (package libcxx) and libunwind
	// (llvm-libunwind) land in /usr/lib64, not the Debian multiarch dir.
	const fedoraLib = '/usr/lib64';
	const fedoraLibcpp = path.join(fedoraLib, 'libc++.so.1');

	if (await exists(fedoraLibcpp)) {
		await stageRuntimeLib(fedoraLibcpp, path.join(destLib, 'libc++.so.1'));

		const fedoraLibcppabi = path.join(fedoraLib, 'libc++abi.so.1');
		if (await exists(fedoraLibcppabi)) {
			await stageRuntimeLib(fedoraLibcppabi, path.join(destLib, 'libc++abi.so.1'));
		}

		for (const unwindPath of [path.join(fedoraLib, 'libunwind.so.1'), path.join(fedoraLib, 'libunwind.so.8')]) {
			if (await exists(unwindPath)) {
				await stageRuntimeLib(unwindPath, path.join(destLib, 'libunwind.so.1'));
				break;
			}
		}

		return { copied: true, version: 'fedora' };
	}

	// LLVM tarball (~/toolchains/llvm-18): the RHEL/EL leg builds with this
	// toolchain and has no distro libc++ to stage from the dirs above (EL ships
	// none, and compiler-unix.sh drops the Fedora-only libcxx packages there).
	// Copy the tarball's own libc++/libc++abi/libunwind — they match the ABI the
	// engine was built against. The runtime .so lives either in the per-target
	// dir (lib/<triple>, modern per-target-runtime layout) or flat in lib/, so
	// try both.
	const tarballRoot = path.join(invokingHome(), 'toolchains', 'llvm-18');
	const triple = `${process.arch === 'arm64' ? 'aarch64' : 'x86_64'}-unknown-linux-gnu`;
	const tarballDirs = [path.join(tarballRoot, 'lib', triple), path.join(tarballRoot, 'lib')];
	for (const dir of tarballDirs) {
		const libcpp = path.join(dir, 'libc++.so.1');
		if (!(await exists(libcpp))) continue;

		await stageRuntimeLib(libcpp, path.join(destLib, 'libc++.so.1'));
		for (const name of ['libc++abi.so.1', 'libunwind.so.1']) {
			const src = path.join(dir, name);
			if (await exists(src)) await stageRuntimeLib(src, path.join(destLib, name));
		}
		return { copied: true, version: 'llvm-tarball' };
	}

	return { copied: false, reason: `No clang runtime libs found (checked ${tarballDirs.join(', ')})` };
}

// vcpkg rewrites the rpath of every installed ELF with `patchelf --set-rpath`,
// which always emits a DT_RUNPATH. RUNPATH is not consulted when resolving a
// dependency's OWN dependencies, so crashpad_handler's RUNPATH found the staged
// libc++/libc++abi but not the libunwind.so.1 they in turn need — the loader fell
// back to the system paths for that one. Distros that ship a libunwind (Ubuntu,
// Fedora) hid the bug; EL10 ships none, so the handler died at exec with
// "libunwind.so.1: cannot open shared object file", crashpad captured nothing, and
// the crash never produced a minidump. DT_RPATH *is* inherited by transitive
// lookups (it is what engine/aptest already use), so convert the handler over.
async function forceRpath(elfFile) {
	// Falls back to a system patchelf for a dist tree built elsewhere.
	const patchelf = await vcpkg.getPatchelf();
	const name = path.basename(elfFile);

	try {
		const printed = await execCommand(patchelf, ['--print-rpath', elfFile], { silent: true, collect: true });
		const rpath = printed.trim();
		if (!rpath) return { patched: false, reason: `${name} has no rpath to convert` };

		await execCommand(patchelf, ['--force-rpath', '--set-rpath', rpath, elfFile], { silent: true, collect: true });
		return { patched: true, rpath };
	} catch (err) {
		return { patched: false, reason: `patchelf failed on ${name}: ${err.message}` };
	}
}

// =============================================================================
// Action Factories
// =============================================================================

/**
 * Decides where the engine comes from: already in dist/server, the cache, or a
 * compile (engine:fetch). Sets ctx.serverReady when no compile is needed.
 */
function makeFetchAction(options = {}) {
	return {
		run: async (ctx, task) => {
			// Read from the fingerprint cache unless something moved - reading
			// every tree takes ~10s
			// --suffix named the release a whole server was downloaded from. The engine now
			// comes from one cache, by the signature of its sources, so the option selects
			// nothing: refused, rather than read and ignored
			if (options.suffix) {
				throw new Error(
					`--suffix=${options.suffix} is retired: the engine is taken from the ${ENGINE_CACHE_TAG} ` +
						'release by the signature of its C++ sources, whatever release a build is for. ' +
						'Drop the option; pass --nodownload to compile instead of downloading'
				);
			}
			task.output = 'Computing the engine signature...';
			const signature = await engineSignature(task);
			ctx.engineSignature = signature;
			ctx.serverReady = false;
			ctx.serverDownloaded = false;

			if (options.force) {
				task.output = 'Force rebuild requested';
				await setState('server.buildHash', null);
				await setState('server.downloadHash', null);
				return;
			}

			const cmakeConfig = options.cmakeConfig || 'Release';

			if ((await getState('server.buildHash')) === signature) {
				const builtType = await distEngineType();
				if (builtType !== cmakeConfig) {
					throw new Error(
						`dist/server holds a ${builtType} engine built from these sources: ` +
							`pass --cmake-config=${builtType} to use it, ` +
							`or rerun with --force to rebuild it as ${cmakeConfig}`
					);
				}
				const downloaded = (await getState('server.downloadHash')) === signature;
				task.output = `Engine already ${downloaded ? 'downloaded' : 'built'} (${signature.slice(0, 16)})`;
				ctx.serverReady = true;
				ctx.serverDownloaded = downloaded;
				return;
			}

			// An engine is here, and the sources no longer give its signature: say which
			// files moved before anything is fetched or compiled in its place
			await explainStaleEngine(signature, task);

			// A non-Release request always compiles, so dist/server's engine is
			// unmarked before any later step can fail
			if (cmakeConfig !== 'Release') {
				await updateState({ 'server.buildHash': null, 'server.downloadHash': null });
			}

			if (options.nodownload) {
				task.output = 'Download skipped (--nodownload)';
				await setState('server.downloadHash', null);
				return;
			}

			if (cmakeConfig !== 'Release') {
				task.output = `Cached engines are Release builds; compiling ${cmakeConfig}`;
				return;
			}

			const match = await findBundle(signature, options, task);
			if (!match) {
				task.output = `No engine of signature ${signature.slice(0, 16)} in the cache - will compile`;
				await setState('server.downloadHash', null);
				return;
			}

			const { distFilename } = match;
			task.output = `Downloading ${distFilename} from ${ENGINE_CACHE_TAG}...`;
			const distPath = await downloadGitHubFile(ENGINE_CACHE_TAG, distFilename, task);
			if (!distPath) {
				task.output = `Dist file ${distFilename} not found in ${ENGINE_CACHE_TAG} — will compile`;
				await setState('server.downloadHash', null);
				return;
			}
			task.output = `Downloaded ${distFilename}`;

			task.output = `Extracting ${distFilename}...`;
			// The record of the engine this replaces is not this bundle's: an older bundle carries none
			await removeFile(ENGINE_DIGEST_DIST);
			await extractArchive(distPath, DIST_DIR);
			task.output = `Extracted ${distFilename}`;

			// The bundle says, file by file, what it was compiled from: these sources, or it is refused
			const bundled = await readEngineDigest();
			if (!bundled) {
				task.output =
					`${distFilename} carries no ${ENGINE_DIGEST_NAME} ` + '(an older builder packed it): not checked';
			} else {
				task.output = `Checking these sources against ${ENGINE_DIGEST_NAME}...`;
				await requireEngineDigest(bundled, `in ${distFilename}`);
				task.output = `Sources match ${ENGINE_DIGEST_NAME} (${Object.keys(bundled.files ?? {}).length} files)`;
			}

			// The cache's archives are named by signature, so drop the ones this replaced
			const keep = path.basename(distPath);
			await removeMatching(
				DOWNLOADS_DIR,
				(name) => name.startsWith(ENGINE_CACHE_PREFIX) && !name.endsWith('.manifest.json') && name !== keep,
				{ recursive: false }
			);

			await registerBundle(match.manifest);
			// The Python version the bundle's runtime has, which names its library
			// folder off Windows (lib/python3.x). A tree that never set up vcpkg has
			// no port to read it from, and rocketlib is staged into that folder next
			const pythonVersion = match.manifest.vcpkg?.pythonVersion;
			if (pythonVersion) await setState('vcpkg.pythonVersion', pythonVersion);
			await setState('server.buildHash', signature);
			await setState('server.downloadHash', signature);
			// What the node libraries in the bundle were built from, which only
			// the manifest says: each node's own compile step compares it
			for (const [name, node] of Object.entries(match.manifest.nodes ?? {})) {
				await setState(`nodes.${name}.buildHash`, node.buildHash);
				await setState(`nodes.${name}.buildType`, node.buildType);
				await setState(`nodes.${name}.from`, 'release');
			}
			task.output = `Downloaded the engine from ${ENGINE_CACHE_TAG} (${signature.slice(0, 16)})`;
			ctx.serverReady = true;
			ctx.serverDownloaded = true;
		},
	};
}

function makeSetupToolsAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await runCompilerSetup({
				autoinstall: options.autoinstall,
				systemCompiler: options.systemCompiler,
				verbose: options.verbose,
				onOutput: (line) => {
					task.output = line;
				},
				task,
			});
		},
	};
}

function makeConfigureServerAction(options = {}) {
	return {
		locks: ['cmake'],
		run: async (ctx, task) => {
			const cmakeConfig = options.cmakeConfig || 'Release';
			if (!options.force && (await isConfigured(cmakeConfig))) {
				task.output = 'Already configured';
				return;
			}

			// distEngineType() reads a compiled engine's type from buildType, so a
			// type change unmarks dist/server's engine even when no compile follows
			if (((await getState('server.buildType')) || 'Release') !== cmakeConfig) {
				await updateState({ 'server.buildHash': null, 'server.downloadHash': null });
			}

			await mkdir(BUILD_ROOT);

			const cached = await cmake.getCachedGeneratorArgs(BUILD_ROOT);
			taskDebug('configure generator source:', cached ? 'cached (CMakeCache.txt)' : 'state (compiler-windows)');
			if (!cached) {
				await removeFiles(BUILD_ROOT, ['CMakeCache.txt', 'cmake_install.cmake']);
				await removeDirs([path.join(BUILD_ROOT, 'CMakeFiles')]);
				taskDebug('cleared CMake state for fresh configure');
			}

			const cmakeArgs = [
				'cmake',
				...(await cmake.getConfigureArgs(SERVER_DIR, BUILD_ROOT, cmakeConfig)),
				...vcpkg.getVcpkgCmakeArgs({ ...options, ...VCPKG_DIRS }),
			];
			taskDebug('configure args:', cmakeArgs);

			if (OVERLAY_ROOT) {
				cmakeArgs.push(`-DROCKETRIDE_OVERLAY_ROOT=${OVERLAY_ROOT}`);
			}

			if (options.batchSize) {
				cmakeArgs.push(`-DROCKETRIDE_UNITY_BATCH_SIZE:STRING=${options.batchSize}`);
			}

			if (options.buildVersion) {
				cmakeArgs.push(`-DCMAKE_PROJECT_VERSION:STRING=${options.buildVersion}`);
			}

			if (options.buildHash) {
				cmakeArgs.push(`-DROCKETRIDE_BUILD_HASH_SHORT:STRING=${options.buildHash}`);
			}

			if (options.buildStamp) {
				cmakeArgs.push(`-DROCKETRIDE_BUILD_STAMP:STRING=${options.buildStamp}`);
			}

			const env = vcpkg.getVcpkgEnv(await getBuildBaseEnv(task));
			await execCommand(cmakeArgs[0], cmakeArgs.slice(1), { task, env, verbose: options.verbose });

			await updateServerState({
				configured: true,
				configuredAt: new Date().toISOString(),
				buildType: cmakeConfig,
			});
		},
	};
}

function makeSetupPythonAction(options = {}) {
	return {
		run: async (ctx, task) => {
			task.output = 'Copying Python environment from vcpkg...';
			const copyResult = await copyPythonEnv(options);

			if (!copyResult.copied) {
				throw new Error(`Failed to copy Python environment: ${copyResult.reason}`);
			}

			task.output = formatSyncStats(copyResult.stats || {});
		},
	};
}

function makeSetupRocketlibAction(options = {}) {
	return {
		run: async (ctx, task) => {
			task.output = 'Syncing rocketlib...';
			const result = await syncRocketlib(options);
			if (!result.synced) {
				throw new Error(`Failed to sync rocketlib: ${result.reason}`);
			}
			task.output = formatSyncStats(result.stats || {});
		},
	};
}

function makeSetupJreAction() {
	return {
		run: async (ctx, task) => {
			const result = await copyJavaJre();
			if (!result.copied) {
				task.output = result.reason;
				// A silent no-op here means the engine starts without jvm.dll
				// and every pipeline task fails; warn loudly so the missing
				// JRE is diagnosable from the build log.
				console.warn(`WARNING: JRE not staged into dist — ${result.reason}`);
			} else {
				task.output = result.stats ? formatSyncStats(result.stats) : 'Synced JRE';
			}
		},
	};
}

function makeSetupRuntimeLibsAction(options = {}) {
	return {
		run: async (ctx, task) => {
			if (!isLinux()) {
				task.output = 'Not Linux';
				return;
			}
			const result = await copyClangRuntimeLibs(options);
			task.output = result.copied ? `Synced clang-${result.version} runtime libs` : result.reason;
			// A silent no-op here breaks the tests later (engine can't load libc++);
			// warn loudly with the reason so the failure is diagnosable from the log.
			if (!result.copied) console.warn(`WARNING: no clang runtime libs staged — ${result.reason}`);

			// crashpad_handler is a vcpkg tool copied next to the engine. Unlike the
			// engine/aptest (rpath $ORIGIN/lib), vcpkg gives it rpath $ORIGIN, so it
			// looks for libc++ in dist/server itself, not dist/server/lib. Mirror the
			// staged libs beside it so it starts on distros without a system libc++
			// (RHEL/EL). Same files the engine already loads from ./lib — a small dup,
			// not a second toolchain.
			if (result.copied) {
				for (const name of ['libc++.so.1', 'libc++abi.so.1', 'libunwind.so.1']) {
					const src = path.join(DIST_DIR, 'lib', name);
					if (await exists(src)) await stageRuntimeLib(src, path.join(DIST_DIR, name));
				}
			}

			// vcpkg leaves the handler with a DT_RUNPATH, which the loader does not
			// apply to libc++abi's own libunwind.so.1 — fatal on distros without a
			// system libunwind (RHEL/EL). Convert it to a DT_RPATH, which is.
			const handler = path.join(DIST_DIR, 'crashpad_handler');
			if (await exists(handler)) {
				const rpath = await forceRpath(handler);
				if (!rpath.patched) console.warn(`WARNING: crashpad_handler rpath not converted — ${rpath.reason}`);
			}
		},
	};
}

// The symbols a C++ runtime library provides, by name: libc++'s std::
// (inline namespace and the ABI-stable ones, such as exception_ptr),
// operator new and delete, libc++abi's __cxa_* and the unwinder's _Unwind_*
const RUNTIME_SYMBOL = /^(_ZNSt|_ZNKSt|_ZSt|_ZTISt|_ZTVSt|_ZTSSt|_Znw|_Zna|_Zdl|_Zda|__cxa_|_Unwind_)/;

// The nm -D output of an ELF file: its imports or its definitions
async function nmDynamic(nm, file, undefinedOnly) {
	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const args = ['-D', undefinedOnly ? '--undefined-only' : '--defined-only', file];
	const { stdout } = await promisify(execFile)(nm, args, { maxBuffer: 256 * 1024 * 1024 });
	return stdout;
}

// The dynamic symbols of an ELF file, defined or undefined, from nm -D
async function dynamicSymbols(nm, file, undefinedOnly) {
	// A weak import (w, v) is one the loader leaves unresolved without failing: never required
	return parseNmSymbols(await nmDynamic(nm, file, undefinedOnly), undefinedOnly);
}

// A binutils tool that runs here: binutils' own (gcc is a build dependency on
// every Linux leg), else the configured compiler's llvm- one; whichever actually
// runs (an LLVM release tarball's tools can need a libtinfo the host lacks)
async function findBinutil(name) {
	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const tried = [name];
	for (const dir of await compilerRuntimeDirs()) {
		const prefix = path.dirname(dir.endsWith('-gnu') ? path.dirname(dir) : dir);
		const candidate = path.join(prefix, 'bin', `llvm-${name}`);
		if (!tried.includes(candidate)) tried.push(candidate);
	}
	for (const candidate of tried) {
		try {
			await promisify(execFile)(candidate, ['--version']);
			return { tool: candidate, tried };
		} catch {
			// Not here, or does not run: the next one
		}
	}
	return { tool: '', tried };
}

// A post-stage check, the real guard against a mismatched C++ runtime (version
// numbers lie): every C++ runtime symbol the engine and the node libraries in
// dist import must be defined by the staged libc++, libc++abi or libunwind, or
// by one of those files themselves. The loader resolves them lazily, so a
// missing one passes every load and kills the process the first time a node
// reaches it (the azure and msservices nodes' exception_ptr). Also: neither the
// engine nor a library it loads at start takes over a function of libc.so.6
// or a symbol the runtime imports from the system (see takenOverSystemSymbols)
async function checkRuntimeLibs() {
	if (!isLinux()) return { checked: false, reason: 'Not Linux' };

	// The runtime the loader takes: the engine's RUNPATH is $ORIGIN:$ORIGIN/lib,
	// so a copy beside the engine wins over the one in lib/. Checked before
	// anything else: an engine with no libc++ staged cannot load, downloaded or
	// not, and that needs no nm to tell
	const fs = require('fs');
	const libDir = path.join(DIST_DIR, 'lib');
	const runtimeNames = ['libc++.so.1', 'libc++abi.so.1', 'libunwind.so.1'];
	const runtime = runtimeNames
		.map((name) => [path.join(DIST_DIR, name), path.join(libDir, name)].find((file) => fs.existsSync(file)))
		.filter(Boolean);
	if (!runtime.some((file) => file.endsWith('libc++.so.1')))
		throw new Error(`No libc++.so.1 staged in ${libDir}: the engine cannot load. Run engine:setup-runtime-libs`);

	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const { tool: nm, tried: nmCandidates } = await findBinutil('nm');
	// A downloaded engine is the release's, checked where it was built; its host need not have
	// binutils, so a missing nm or ldd skips the check there with a note, never fails the build
	const downloaded = !!(await getState('server.downloadHash'));
	if (!nm) {
		const reason = `No nm runs here (tried ${nmCandidates.join(', ')}): the C++ runtime cannot be checked`;
		if (downloaded) {
			const note = `Skipped on a downloaded engine: ${reason} (install binutils to check it)`;
			return { checked: false, reason: note };
		}
		throw new Error(reason);
	}

	// The importers: the engine and its libraries, and every node library;
	// never a copy of the runtime itself
	const importers = [];
	for (const pattern of ['engine', 'lib*.so', 'lib*.so.*', 'nodes/*/*.so']) {
		for (const file of await glob(pattern, { cwd: DIST_DIR, absolute: true, nodir: true })) {
			if (!runtimeNames.includes(path.basename(file))) importers.push(file);
		}
	}

	// What resolves: the runtime trio's definitions, what the importers define
	// themselves (a node may take a template instance from libengine), and the
	// system libraries the engine links: glibc defines __cxa_atexit and
	// __cxa_finalize, which match the runtime pattern but are libc's.
	// ldd also lists the libraries in dist the engine loads at start
	const engine = path.join(DIST_DIR, getExecName('engine'));
	const systemLibs = [];
	const startLibs = [];
	try {
		const { stdout } = await promisify(execFile)('ldd', [engine]);
		for (const line of stdout.split('\n')) {
			const match = line.match(/=>\s+(\/\S+)/);
			if (!match) continue;
			const lib = match[1];
			if (runtimeNames.includes(path.basename(lib))) continue;
			(lib.startsWith(DIST_DIR) ? startLibs : systemLibs).push(lib);
		}
	} catch (error) {
		const reason = `Cannot list the engine's system libraries with ldd: ${error.message}`;
		if (downloaded) return { checked: false, reason: `Skipped on a downloaded engine: ${reason}` };
		throw new Error(reason);
	}
	const defined = new Set();
	const runtimeDefined = new Set();
	const definitionsOf = new Map();
	for (const file of [...runtime, ...importers, ...systemLibs]) {
		const names = await dynamicSymbols(nm, file, false);
		definitionsOf.set(file, names);
		for (const name of names) defined.add(name);
		if (runtime.includes(file)) for (const name of names) runtimeDefined.add(name);
	}

	// Only what the loader maps at start can take over a function of libc.so.6
	// or the runtime's imports: a node library is opened later with
	// dlopen(RTLD_LAZY), in its own scope. The runtime trio is read for the
	// functions of libc.so.6 only: it defines what it imports from itself
	const startDefinitions = new Map();
	for (const file of [engine, ...runtime, ...startLibs]) {
		const names = definitionsOf.get(file) || (await dynamicSymbols(nm, file, false));
		startDefinitions.set(path.relative(DIST_DIR, file), names);
	}
	const runtimeImports = [];
	for (const file of runtime) runtimeImports.push(await nmDynamic(nm, file, true));
	const libc = systemLibs.find((lib) => path.basename(lib) === 'libc.so.6');
	if (!libc) throw new Error(`ldd lists no libc.so.6 for ${engine}: its functions cannot be read`);
	const libcFunctions = definedFunctions(await nmDynamic(nm, libc, false));
	const takenOver = takenOverSystemSymbols(
		runtimeImports.join('\n'),
		runtimeDefined,
		startDefinitions,
		libcFunctions
	);
	if (takenOver.length) {
		throw new Error(
			`The engine or a library it loads at start defines ${takenOver.length} symbol(s) that libc.so.6 ` +
				'defines as functions or the staged C++ runtime takes from the system. Such a definition can come ' +
				"before libc.so.6, as libengine.so's do, and then replaces glibc's in the whole process (a " +
				'do-nothing __cxa_thread_atexit_impl left every thread_local destructor unrun): remove it from ' +
				`the file.\n  ${takenOver.join('\n  ')}`
		);
	}

	const missing = [];
	for (const file of importers) {
		for (const name of await dynamicSymbols(nm, file, true)) {
			if (RUNTIME_SYMBOL.test(name) && !defined.has(name))
				missing.push(`${path.relative(DIST_DIR, file)}: ${name}`);
		}
	}
	if (missing.length) {
		throw new Error(
			`The staged C++ runtime (${libDir}) lacks ${missing.length} symbol(s) the built libraries import, ` +
				'so they die at their first use. It is older than the compiler the build used: stage libc++, ' +
				`libc++abi and libunwind from that compiler's own lib dir.\n  ${missing.slice(0, 20).join('\n  ')}` +
				(missing.length > 20 ? `\n  ... and ${missing.length - 20} more` : '')
		);
	}
	return { checked: true, importers: importers.length };
}

function makeCheckRuntimeLibsAction() {
	return {
		run: async (ctx, task) => {
			const result = await checkRuntimeLibs();
			task.output = result.checked
				? `Every C++ runtime symbol of ${result.importers} libraries resolves against the staged runtime, ` +
					'and neither the engine nor a library it loads at start takes over a function of libc.so.6 ' +
					'or what the runtime imports from the system'
				: result.reason;
		},
	};
}

// The embedded Python's direct binding and its ThinLTO build, checked in the
// staged engine (see embeddedPythonProblems and embeddedPythonBuildProblems)
async function checkEmbeddedPython() {
	if (!isLinux()) return { checked: false, reason: 'Not Linux' };
	const engineLib = path.join(DIST_DIR, 'libengine.so');
	if (!(await exists(engineLib))) throw new Error(`No ${engineLib}: the engine is not staged`);

	const { tool: readelf, tried } = await findBinutil('readelf');
	if (!readelf) {
		const reason = `No readelf runs here (tried ${tried.join(', ')}): the embedded Python cannot be checked`;
		// As for the C++ runtime: a downloaded engine was checked where it was built
		if (await getState('server.downloadHash')) {
			const note = `Skipped on a downloaded engine: ${reason} (install binutils to check it)`;
			return { checked: false, reason: note };
		}
		throw new Error(reason);
	}

	const fs = require('fs');
	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const read = async (flag) => {
		const options = { maxBuffer: 256 * 1024 * 1024 };
		const { stdout } = await promisify(execFile)(readelf, [flag, '-W', engineLib], options);
		return stdout;
	};
	const problems = embeddedPythonProblems(await read('-d'), await read('-r'));
	// The current version's dir: staging keeps an old version's dir after a Python bump
	const pythonLib = await getPythonLibDest();
	const sysconfig = await glob('_sysconfigdata_*.py', { cwd: pythonLib, absolute: true, nodir: true });
	const staged =
		sysconfig.length === 1
			? embeddedPythonBuildProblems(fs.readFileSync(sysconfig[0], 'utf8'))
			: [`Expected one staged _sysconfigdata in ${pythonLib}, found ${sysconfig.length}`];
	problems.push(...staged);
	if (!problems.length) return { checked: true };

	let next = '';
	// A compiled engine is marked built only after its Python is staged (engine:mark-built).
	// One whose staged Python fails here was marked by a build from before that step, or the
	// Python was changed by hand: unmark it, so the next build stages again instead of
	// skipping to this check
	if (staged.length && !(await getState('server.downloadHash'))) {
		await setState('server.buildHash', null);
		next = `\n  The engine in ${DIST_DIR} is now marked as not built: the next build stages its Python again`;
	}
	throw new Error(`The embedded Python staged in ${DIST_DIR} fails the check:\n  ${problems.join('\n  ')}${next}`);
}

function makeCheckEmbeddedPythonAction() {
	return {
		run: async (ctx, task) => {
			const result = await checkEmbeddedPython();
			task.output = result.checked
				? 'libengine.so binds its embedded Python directly; the Python is built with ThinLTO'
				: result.reason;
		},
	};
}

// What the stack check reads: the engine, crashpad's handler, the engine's
// libraries and the staged C++ runtime, each C++ node's library, in its seed
// and where a run puts it beside the engine, the JRE's libraries (libjvm.so
// loads with libengine.so) and the embedded Python's extension modules
const EXEC_STACK_FILES = [
	'engine',
	'crashpad_handler',
	'lib*.so',
	'lib*.so.*',
	'lib/lib*.so*',
	'seed/nodes/*/*.so',
	'nodes/*/*.so',
	'java/jre/lib/*.so',
	'java/jre/lib/server/*.so',
	'lib/python3.*/lib-dynload/*.so',
];

// No staged engine, C++ library, JRE library or Python extension module asks
// for an executable stack (see executableStackProblem): the Linux links pass
// -z noexecstack
async function checkExecutableStack() {
	if (!isLinux()) return { checked: false, reason: 'Not Linux' };

	// Found before readelf: a check that read no engine checked nothing, so it
	// fails, downloaded or not, as the embedded Python check does
	const found = [];
	for (const pattern of EXEC_STACK_FILES) {
		found.push(...(await glob(pattern, { cwd: DIST_DIR, absolute: true, nodir: true })));
	}
	const files = distinctElfFiles(found);
	const missing = missingEngineFiles(files, DIST_DIR);
	if (missing.length) {
		throw new Error(
			`No ${missing.join(' and no ')} among the ${files.length} ELF file(s) the stack check found in ` +
				`${DIST_DIR} (${EXEC_STACK_FILES.join(', ')}): the engine is not staged there`
		);
	}

	const { tool: readelf, tried } = await findBinutil('readelf');
	if (!readelf) {
		const reason = `No readelf runs here (tried ${tried.join(', ')}): the stack flags cannot be checked`;
		// As for the C++ runtime: a downloaded engine was checked where it was built
		if (await getState('server.downloadHash')) {
			const note = `Skipped on a downloaded engine: ${reason} (install binutils to check it)`;
			return { checked: false, reason: note };
		}
		throw new Error(reason);
	}

	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const problems = [];
	for (const file of files) {
		const { stdout } = await promisify(execFile)(readelf, ['-l', '-W', file], { maxBuffer: 16 * 1024 * 1024 });
		const problem = executableStackProblem(stdout);
		if (problem) problems.push(`${path.relative(DIST_DIR, file)}: ${problem}`);
	}
	if (problems.length) {
		throw new Error(
			`${problems.length} staged file(s) ask for an executable stack:\n  ${problems.join('\n  ')}\n` +
				'Every thread stack of a process that loads one is then executable, so code that a stack overflow ' +
				'writes there can run. Fix the link of what built the file, with -Wl,-z,noexecstack: for the ' +
				'engine and the C++ nodes, packages/server/cmake/flags/x64-linux-clang-rocketride.cmake; for a ' +
				'vcpkg port (crashpad_handler, lib-dynload), VCPKG_LINKER_FLAGS in ' +
				'packages/server/cmake/triplets/x64-linux-clang-rocketride.cmake; the JRE and the libc++ copied ' +
				"from the compiler's lib dir come prebuilt: take a fixed build from their supplier"
		);
	}
	return { checked: true, files: files.length };
}

function makeCheckExecutableStackAction() {
	return {
		run: async (ctx, task) => {
			const result = await checkExecutableStack();
			task.output = result.checked
				? `None of ${result.files} ELF files asks for an executable stack`
				: result.reason;
		},
	};
}

function makeSetupSambaAction(options = {}) {
	return {
		run: async (ctx, task) => {
			if (!isMac()) {
				task.output = 'Not macOS';
				return;
			}
			const result = await copySambaLibs(options);
			if (!result.copied) {
				task.output = result.reason;
			} else {
				task.output = result.stats ? formatSyncStats(result.stats) : 'Synced Samba libs';
			}
		},
	};
}

function makeCompileEngineAction(options = {}) {
	return {
		locks: ['cmake'],
		run: async (ctx, task) => {
			const { version } = await loadPackageJson();

			task.output = `Compiling v${version}...`;

			if (!ctx.engineSignature) ctx.engineSignature = await engineSignature(task);

			// What this compile is made from, file by file, before anything is compiled. The
			// signature it will be recorded and cached under has to be the one these files give
			task.output = 'Recording the engine digest...';
			const digest = await engineDigest();
			if (digest.signature !== ctx.engineSignature) {
				throw new Error(
					'The engine sources changed after their signature was computed: ' +
						`signature ${ctx.engineSignature}, sources now ${digest.signature}. ` +
						'Nothing was compiled. Run the build again; if it repeats, a step before the compile writes ' +
						'into the engine or C++ node sources'
				);
			}
			await mkdir(BUILD_ROOT);
			await writeJson(ENGINE_DIGEST_BUILD, {
				signature: digest.signature,
				inputs: digest.inputs,
				files: digest.files,
			});
			task.output = `Engine digest recorded (${Object.keys(digest.files).length} files)`;

			const env = vcpkg.getVcpkgEnv(await getBuildBaseEnv(task));

			if (options.force) {
				task.output = 'Cleaning build directory...';
				await execCommand('cmake', cmake.getCleanArgs(BUILD_ROOT), {
					task,
					env,
					verbose: options.verbose,
				});
			}

			const cmakeConfig = options.cmakeConfig || 'Release';
			// A compile that fails or is stopped leaves no engine marked as built,
			// and none marked as tested; the files of a bundle downloaded earlier
			// are no longer the ones to pack
			await updateState({ 'server.buildHash': null, 'server.downloadHash': null, 'engine.tested': null });
			await forgetBundle();
			await execCommand('cmake', cmake.getBuildArgs(BUILD_ROOT, cmakeConfig, { target: 'engine' }), {
				task,
				env,
				verbose: options.verbose,
			});

			// Copy engine to dist
			await mkdir(DIST_DIR);
			const engineDir = path.join(BUILD_ROOT, 'engine');
			const engineName = getExecName('engine');
			const packed = { package: true, engine: true };
			await syncFile(path.join(engineDir, engineName), path.join(DIST_DIR, engineName), packed);

			// Copy the shared engine module the executable loads
			const engineModName = getSharedName('engine');
			const engineModSrc = path.join(BUILD_ROOT, 'engine-mod', engineModName);
			if (await exists(engineModSrc)) {
				await syncFile(engineModSrc, path.join(DIST_DIR, engineModName), packed);
			} else {
				throw new Error(`Engine shared module not found: ${engineModSrc}`);
			}

			// The import library (Windows only)
			const engineModImport = getImportName('engine');
			if (engineModImport) {
				const importSrc = path.join(BUILD_ROOT, 'engine-mod', engineModImport);
				if (!(await exists(importSrc))) {
					throw new Error(`Engine import library not found: ${importSrc}`);
				}
				await syncFile(importSrc, path.join(DIST_DIR, engineModImport), packed);
			}

			if (isWindows()) {
				const engineSym = getSymName(engineName);
				const engineModSym = getSymName(engineModName);
				await syncFile(path.join(engineDir, engineSym), path.join(DIST_DIR, engineSym), packed);
				await syncFile(
					path.join(BUILD_ROOT, 'engine-mod', engineModSym),
					path.join(DIST_DIR, engineModSym),
					packed
				);
			} else {
				// crashpad_handler must ship next to the engine (runtime finds it via
				// execDir()). Windows keeps its native MiniDumpWriteDump path.
				const vcpkgInstalled = await vcpkg.getVcpkgInstalledDir(options);
				const handlerSrc = path.join(vcpkgInstalled, 'tools', 'crashpad_handler');
				if (await exists(handlerSrc)) {
					await syncFile(handlerSrc, path.join(DIST_DIR, 'crashpad_handler'), packed);
				} else {
					task.output =
						'Warning: crashpad_handler not found in vcpkg tools; ' +
						'crash handling will be disabled at runtime';
				}

				// Retain generated symbols (if dump_syms ran) for later symbolication.
				// engineMod carries the engine's code, the launcher is a stub
				for (const symbolsSrc of [
					path.join(engineDir, 'symbols'),
					path.join(BUILD_ROOT, 'engine-mod', 'symbols'),
				]) {
					if (await exists(symbolsSrc)) {
						await syncDir(symbolsSrc, path.join(DIST_DIR, 'symbols'), { mirror: false, ...packed });
					}
				}
			}

			// The compile must not have written into what it was made from: the same
			// files, read again. Only then does the record go beside the engine
			task.output = 'Checking the engine digest after the compile...';
			await requireEngineDigest(digest, 'before the compile');
			await syncFile(ENGINE_DIGEST_BUILD, ENGINE_DIGEST_DIST, packed);

			// Marked as built by engine:mark-built, once what the engine needs is staged
			ctx.engineCompiled = ctx.engineSignature;
			// A local compile supersedes any prior downloaded-engine marker;
			// clear it so `server:test` doesn't read a stale `downloadHash` and
			// wrongly skip the test block for a freshly-compiled engine.
			await setState('server.downloadHash', null);

			task.output = `Compiled v${version}`;
		},
	};
}

/**
 * Marks dist/server's engine as built from the signature engine:compile compiled
 * (engine:mark-built). engine:fetch takes an engine marked so as ready and skips
 * every step that stages what it needs, so this runs after them.
 */
function makeMarkBuiltAction() {
	return {
		run: async (ctx, task) => {
			if (!ctx.engineCompiled) throw new Error('No engine was compiled in this run: nothing to mark as built');
			await setState('server.buildHash', ctx.engineCompiled);
			task.output = `Engine marked as built (${ctx.engineCompiled.slice(0, 16)})`;
		},
	};
}

function makeCompileTestsAction(options = {}) {
	return {
		locks: ['cmake'],
		run: async (ctx, task) => {
			const cmakeConfig = options.cmakeConfig || 'Release';

			// Check source hash to skip if nothing changed since last test build
			if (options.force) {
				task.output = 'Checking for source changes...';
				const [coreHash, libHash, modHash, cmakeHash] = await Promise.all([
					fingerprint(path.join(SERVER_DIR, 'engine-core')),
					fingerprint(path.join(SERVER_DIR, 'engine-lib')),
					fingerprint(path.join(SERVER_DIR, 'engine-mod')),
					fingerprint(path.join(SERVER_DIR, 'cmake')),
				]);
				const combinedHash = require('crypto')
					.createHash('md5')
					.update(`${coreHash}:${libHash}:${modHash}:${cmakeHash}:${cmakeConfig}`)
					.digest('hex');

				const savedHash = await getState('server.testSrcHash');
				if (combinedHash === savedHash) {
					task.output = 'No source changes detected';
					return;
				}

				ctx._testSrcHash = combinedHash;
			}

			const env = vcpkg.getVcpkgEnv(await getBuildBaseEnv(task));

			for (const target of ['aptest', 'engtest', 'nodetest']) {
				task.output = `Building ${target}...`;
				await execCommand('cmake', cmake.getBuildArgs(BUILD_ROOT, cmakeConfig, { target }), {
					task,
					env,
					verbose: options.verbose,
				});
			}

			// Save test source hash after successful build
			if (ctx._testSrcHash) {
				await setState('server.testSrcHash', ctx._testSrcHash);
			}

			task.output = 'Test executables compiled';
		},
	};
}

/**
 * Builds aptest, engtest and nodetest, the binaries an engine bundle is tested with (engine:compile-tests).
 *
 * One build of the three: each is a precompiled header and one unity source, so a build of one target has a
 * single compile running at a time, and three builds in a row leave the other cores idle.
 */
function makeCompileEngineTestsAction(options = {}) {
	return {
		locks: ['cmake'],
		run: async (ctx, task) => {
			const cmakeConfig = options.cmakeConfig || 'Release';
			const env = vcpkg.getVcpkgEnv(await getBuildBaseEnv(task));

			task.output = `Building ${ENGINE_TEST_BINARIES.join(', ')}...`;
			await execCommand('cmake', cmake.getBuildArgs(BUILD_ROOT, cmakeConfig, { target: ENGINE_TEST_BINARIES }), {
				task,
				env,
				verbose: options.verbose,
			});

			task.output = 'Engine test executables compiled';
		},
	};
}

function makeInstallPipAction() {
	return {
		run: async (ctx, task) => {
			const enginePath = path.join(DIST_DIR, 'engine');

			// Bootstrap the Python toolchain only (pip + wheel/setuptools/uv). Test and runtime
			// deps install later via server:setup-test-deps — through depends() so they respect
			// the merged constraints; that step runs after nodes:sync/ai:sync.
			const pipInstalled = await getState('server.pipInstalledV11');
			if (!pipInstalled) {
				// Add the engine's Scripts/bin dir to PATH so pip doesn't warn about it
				const scriptsDir = path.join(DIST_DIR, process.platform === 'win32' ? 'Scripts' : 'bin');
				const pipEnv = {
					...process.env,
					PATH: [scriptsDir, process.env.PATH].filter(Boolean).join(path.delimiter),
				};

				task.output = 'Bootstrapping pip...';
				await execCommand(enginePath, ['-m', 'ensurepip', '--default-pip'], {
					task,
					cwd: DIST_DIR,
					env: pipEnv,
				});

				task.output = 'Installing build tools...';
				// wheel/setuptools/uv through depends.bootstrap() so their versions come from one
				// place (depends.py _BOOTSTRAP_TOOL_VERSIONS), not hardcoded here.
				await execCommand(enginePath, ['-c', 'import depends; depends.bootstrap()'], {
					task,
					cwd: DIST_DIR,
					env: pipEnv,
				});
				// `build` (PEP 517 frontend) is build-only; bootstrap doesn't install it.
				await execCommand(
					enginePath,
					['-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', 'build'],
					{ task, cwd: DIST_DIR, env: pipEnv }
				);

				await setState('server.pipInstalledV11', true);
			} else {
				task.output = 'Build tools already installed (skipped)';
			}

			const preinstall = ctx.options && ctx.options.pytestPreinstall;
			if (preinstall) {
				const deps = preinstall
					.split(',')
					.map((d) => d.trim())
					.filter(Boolean);
				task.output = `Pre-installing: ${deps.join(', ')}...`;
				await execCommand(enginePath, ['-m', 'pip', 'install', ...deps], { task, cwd: DIST_DIR });
			}
		},
	};
}

// Install the build/test harness deps (pytest, huggingface_hub, ...) through depends()
// rather than a direct pip install, so they resolve under the same merged constraints
// as everything else — the pydantic/cryptography pins in the engine's baseline and ai's
// requirements apply here too, so nothing floats to 'latest' that a later install would
// downgrade. Runs after ai:sync and after the baseline is staged at the engine root, so
// those requirement files are in the dist for the constraint compile; depends() is
// idempotent (dry-run skips already-satisfied installs).
function makeSetupTestDepsAction() {
	return {
		description: 'Install build/test deps via depends',
		run: async (ctx, task) => {
			const enginePath = path.join(DIST_DIR, 'engine');
			const buildReq = path.join(SERVER_DIR, 'build-requirements.txt');
			// The engine's Python baseline too (staged as requirements.txt at the engine
			// root): a validator import resolves no pip, and the test harness imports
			// nodes without a run
			const baselineReq = path.join(ROCKETLIB_DIR, 'requirements.txt');
			// The SERVER's own runtime requirements as well. These install when a server
			// first starts, through the same depends() the engine runs on its own path -- so a
			// dist where a server has started once passes, and a FRESH dist fails six tests with
			// ModuleNotFoundError on things the server itself declares: psutil from ai, google-re2
			// from ai/web (a connection's scope patterns are matched with RE2, not Python's re).
			// A test harness that imports `ai` is not a server start, so nothing else installs
			// them. Test-only packages are not added here: they belong to the test requirements
			// of the suite that needs them, and this step is part of a build.
			const aiReq = path.join(PACKAGES_DIR, 'ai', 'src', 'ai', 'requirements.txt');
			const aiWebReq = path.join(PACKAGES_DIR, 'ai', 'src', 'ai', 'web', 'requirements.txt');
			task.output = 'Installing test/runtime deps via depends...';
			// One depends() per file, in one process: they compile into a single constraint set,
			// so a pin in any of them applies to all four and a divergent pin fails the compile
			// rather than letting a later install downgrade an earlier one.
			const installAll =
				'from depends import depends; ' +
				[buildReq, baselineReq, aiReq, aiWebReq].map((req) => `depends(${JSON.stringify(req)})`).join('; ');
			await execCommand(enginePath, ['-c', installAll], {
				task,
				cwd: DIST_DIR,
			});
		},
	};
}

function makeCopyTestDataAction() {
	return {
		// One copy per builder invocation. Its promise is published before
		// the copy's first await, so a run action, or this action asked for again,
		// starting while the copy is in flight joins it: no copy ever starts while
		// another is rewriting the binaries a run is about to execute
		run: (ctx, task) => {
			if (!ctx._testDataStaged) ctx._testDataStaged = copyTestData(task);
			return ctx._testDataStaged;
		},
	};
}

/**
 * Copy the test data and the test binaries into dist (server:copy-test-data).
 *
 * Called once per invocation, through makeCopyTestDataAction.
 *
 * @param {object} task - The calling task, for its output.
 */
async function copyTestData(task) {
	await mkdir(DIST_DIR);

	// Test data is now in PROJECT_ROOT/testdata, organized by type
	const testdataDir = path.join(PROJECT_ROOT, 'testdata');
	const destDatasets = path.join(DIST_DIR, 'datasets');
	await mkdir(destDatasets);

	// Sync from each subdirectory (images, documents, audio, video, text, misc, ...)
	// to flatten into a single datasets folder for C++ tests
	const stats = {};
	const subdirs = ['images', 'documents', 'audio', 'video', 'text', 'misc', 'contracts'];
	for (const subdir of subdirs) {
		const src = path.join(testdataDir, subdir);
		if (await exists(src)) {
			await syncDir(src, destDatasets, { mirror: false }, stats);
		}
	}
	task.output = formatSyncStats(stats);

	// Copy cacert.pem on Linux
	if (isLinux()) {
		const cacert = path.join(SERVER_DIR, 'engine-core', '3rdparty', 'cacert.pem');
		if (await exists(cacert)) {
			await copyFile(cacert, path.join(DIST_DIR, 'cacert.pem'));
		}
	}

	// A multi-config generator writes into a per-configuration
	// subdirectory, so each binary is looked for both ways
	const testExes = [
		{
			name: getExecName('aptest'),
			dir: path.join(BUILD_ROOT, 'engine-core', 'test'),
		},
		{
			name: getExecName('engtest'),
			dir: path.join(BUILD_ROOT, 'engine-lib', 'test'),
		},
		{
			name: getExecName('nodetest'),
			dir: path.join(BUILD_ROOT, 'engine-mod', 'test'),
		},
	];

	for (const test of testExes) await stageTestBinary(test);
}

/**
 * Copies one test binary from the build tree into dist, when the build tree has it.
 *
 * @param {{name: string, dir: string}} test - The binary's file name and its build folder.
 */
async function stageTestBinary(test) {
	for (const src of [path.join(test.dir, 'Release', test.name), path.join(test.dir, test.name)]) {
		if (await exists(src)) {
			await copyFile(src, path.join(DIST_DIR, test.name));
			return;
		}
	}
}

/**
 * Stage the test binaries and data into dist before a test binary runs.
 *
 * The binaries run from dist, so a run action invoked on its own (without
 * server:copy-test-data before it) ran whatever binary an earlier copy left
 * there. Staged once per builder invocation: actions running in parallel share
 * the one copy, and none copies while another's binary runs.
 *
 * @param {object} ctx - The invocation's shared context.
 * @param {object} task - The calling task, for its output.
 */
async function stageTestData(ctx, task) {
	// The action publishes the one copy's promise itself: in flight or done, this joins it
	await makeCopyTestDataAction().run(ctx, task);
}

function makeRunAptestAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await stageTestData(ctx, task);
			const exe = path.join(DIST_DIR, getExecName('aptest'));
			const args = [...(options.catch || [])];
			if (options.trace?.length) {
				args.push(`--trace=${options.trace.join(',')}`);
			}
			// The tests build pipelines over the nodes of this build: its seeds, each C++ node with its library
			args.push(`--nodes=${SEED_NODES_DIR}`);
			await execCommand(exe, args, { task, cwd: DIST_DIR });
			await recordSuitePassed(ctx, 'aptest', options);
		},
	};
}

/**
 * The C++ test programs of the engine: each is a CMake target, a binary of that name, and a suite an engine has
 * to pass. nodetest is one of them because what it tests ships in the bundle (engine-mod and the C++ nodes).
 */
const ENGINE_TEST_BINARIES = ['aptest', 'engtest', 'nodetest'];

/**
 * The Java suites of the engine, by the action that builds and runs each: the engine's own jars (packages/java)
 * and the parse node's jar. Both are in the engine's signature and ship in its bundle.
 */
const ENGINE_JAR_SUITES = { javatest: 'java:submodule-test', parsetest: 'parse:submodule-test' };

/**
 * The suites an engine has to pass, whole, before its bundle is released (engine:mark-tested). An engine taken
 * from the cache runs none of them again, so every test of what the bundle holds is one of them.
 */
const ENGINE_SUITES = [...ENGINE_TEST_BINARIES, ...Object.keys(ENGINE_JAR_SUITES)];

/**
 * Notes that one of the engine's suites passed in this invocation, on the engine
 * that is in dist/server now.
 *
 * Only a whole run counts: with --catch the suite ran the tests the filter
 * names, and a pass of those says nothing about the rest. The note lives in the
 * invocation's context and nowhere else, so engine:mark-tested can tell a pass
 * it has just seen from one it is only told about.
 *
 * @param {object} ctx - The invocation's shared context.
 * @param {string} suite - One of ENGINE_SUITES.
 * @param {object} options - Builder options (catch).
 */
async function recordSuitePassed(ctx, suite, options = {}) {
	if (options.catch?.length) return;
	ctx._engineSuitesPassed = ctx._engineSuitesPassed ?? {};
	ctx._engineSuitesPassed[suite] = await getState('server.buildHash');
}

function makeRunEngtestAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await stageTestData(ctx, task);
			const exe = path.join(DIST_DIR, getExecName('engtest'));
			// engtest reads its Catch arguments from --testArgs only (engine-lib
			// test/main.cpp, split on whitespace) and passes nothing else to
			// Catch, so a bare --catch value was dropped and the whole suite ran.
			// aptest and nodetest pass their argv to Catch as given
			const args = options.catch?.length ? [`--testArgs=${options.catch.join(' ')}`] : [];
			if (options.trace?.length) {
				args.push(`--trace=${options.trace.join(',')}`);
			}
			// The tests build pipelines over the nodes of this build: its seeds, each C++ node with its library
			args.push(`--nodes=${SEED_NODES_DIR}`);
			await execCommand(exe, args, { task, cwd: DIST_DIR });
			await recordSuitePassed(ctx, 'engtest', options);
		},
	};
}

function makeRunNodetestAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await stageTestData(ctx, task);
			// The one copy of this invocation may have run before nodetest was
			// compiled (server:copy-test-data, then server:compile-tests, in one
			// invocation). Its own binary only, which nothing else runs
			await stageTestBinary({
				name: getExecName('nodetest'),
				dir: path.join(BUILD_ROOT, 'engine-mod', 'test'),
			});
			const exe = path.join(DIST_DIR, getExecName('nodetest'));
			const args = [...(options.catch || [])];
			if (options.trace?.length) {
				args.push(`--trace=${options.trace.join(',')}`);
			}
			// The tests build pipelines over the nodes of this build: its seeds, each C++ node with its library
			args.push(`--nodes=${SEED_NODES_DIR}`);
			await execCommand(exe, args, { task, cwd: DIST_DIR });
			await recordSuitePassed(ctx, 'nodetest', options);
		},
	};
}

/**
 * Runs one of the engine's Java suites and notes its pass (engine:run-javatest, engine:run-parsetest).
 *
 * The suite's own module builds and runs it (ENGINE_JAR_SUITES); this is the engine's name for it, and where the
 * pass is noted for engine:mark-tested. A step that fails ends the action before the note.
 *
 * @param {string} suite - A key of ENGINE_JAR_SUITES.
 * @returns {function(object): object} The action factory.
 */
function makeRunJarSuiteAction(suite) {
	return (options = {}) => ({
		steps: [
			ENGINE_JAR_SUITES[suite],
			{
				name: `engine:note-${suite}`,
				action: () => ({ run: async (ctx) => recordSuitePassed(ctx, suite, options) }),
			},
		],
	});
}

/** The engine itself, downloaded or compiled, with what it needs to start (engine:build-core). */
function makeEngineBuildCoreAction() {
	return {
		steps: [
			'engine:fetch',
			whenNot({
				name: 'ready',
				condition: (ctx) => ctx.serverReady,
				then: [
					parallel(
						['engine:setup-tools', 'vcpkg:submodule-build', 'java:setup-jdk', 'java:setup-jre'],
						'Setup build tools'
					),
					'engine:configure',
					'engine:compile',
					parallel(['engine:setup-python', 'engine:setup-jre'], 'Setup dependencies'),
					parallel(['engine:setup-runtime-libs', 'engine:setup-samba'], 'Setup runtime'),
					'java:submodule-build',
					// Last: a ready engine skips every step above, so a build stopped
					// before here leaves the engine to be staged again
					'engine:mark-built',
				],
			}),
		],
	};
}

/** The engine and the C++ node libraries, downloaded or compiled (engine:build). */
function makeEngineBuildAction() {
	return {
		description: 'Build engine (C++ engine and C++ nodes)',
		steps: ['engine:build-core', 'nodes:compile-cpp'],
	};
}

/** The engine, and rocketlib from this checkout beside it (server:build-core). */
function makeBuildCoreAction() {
	return {
		steps: ['engine:build-core', 'server:setup-rocketlib'],
	};
}

function makeBuildAction() {
	return {
		description: 'Build server (core)',
		steps: [
			'server:build-core',
			'server:setup-pip',
			// Sync nodes, ai, and clients into dist/server regardless of whether
			// the engine was downloaded or compiled — the prebuilt binary doesn't
			// include these modules, and they must match the current repo checkout.
			// The nodes build their c++ libraries first: a node staged without
			// the library its services.json names is one the engine cannot load.
			// The platform's own pipelines go into the seed root beside the nodes.
			parallel(
				['nodes:submodule-build', 'pipelines:sync', 'ai:sync', 'client-python:sync-source'],
				'Sync modules'
			),
			// The engine and its libraries are in dist now, compiled or
			// downloaded: each C++ runtime symbol they import must resolve against
			// the staged libc++, or the build fails here rather than the process
			// dying at its first use in a run; and neither the engine nor a
			// library it loads at start may define a function of libc.so.6 or
			// what that runtime takes from the system, which would replace
			// glibc's in the whole process
			'server:check-runtime-libs',
			// Linux: the engine's Python calls its own functions and reads its
			// thread state directly, and is built with ThinLTO. A lost setting
			// only makes it slower, so nothing else would fail
			'server:check-embedded-python',
			// Linux: no staged engine, C++ library, JRE library or Python extension
			// module asks for an executable stack, which GNU ld gives without a
			// word when an input lacks .note.GNU-stack
			'server:check-exec-stack',
			// After sync, the engine's own requirement files are in the dist, so depends()
			// has the engine's constraint set — install the test/runtime deps through it.
			'server:setup-test-deps',
			// The shell platform ships WITH the server (static/shell bundle,
			// /client/shell tgz, the materialized .rocketride/shell package),
			// so the server build carries it. The TS SDK builds first —
			// pack-shell vendors its dist inside the shell package (and its
			// build chains client-docs:agent, which stages the /client/docs bundle).
			'client-typescript:build',
			'shell:build',
			// The workspace bootstrap shim also ships with the server
			// (/client/typescript-init).
			'client-init:build',
			// The Python wheel ships with the server too — /client/python is
			// an OSS route, so a server build that stages the TS package but
			// not the wheel leaves that route serving nothing.
			//
			// Its own client-python:build is NOT usable here: that action
			// starts with server:build (the wheel is built with the engine's
			// pip), so calling it would close a cycle. The staging steps run
			// directly instead — by this point server:setup-pip has run, so
			// the interpreter the wheel build needs already exists.
			// sync-source ran above, in the parallel Sync modules group.
			'client-python:wheel-source',
			'client-python:copy-readme',
			'client-python:wheel-build',
			'client-python:sync',
		],
	};
}

function makeCleanServerAction() {
	return {
		run: async (ctx, task) => {
			await setState('server', {});
			await setState('engine', null);
			await setState('package', null);
			await setState('enginePackage', null);

			await removeFiles(BUILD_ROOT, [
				'CMakeCache.txt',
				'cmake_install.cmake',
				'build.ninja',
				'.ninja_deps',
				'.ninja_log',
				'compile_commands.json',
				'CPackConfig.cmake',
				'CPackSourceConfig.cmake',
				'CTestTestfile.cmake',
				'Makefile',
				'CMakePresets.json',
				'vc140.pdb',
			]);

			// An interrupted configure leaves CMakeCache.txt.tmp<random> behind
			await removeMatching(BUILD_ROOT, /^CMakeCache\.txt\.tmp/, { recursive: false });

			// Clean only the server build artifacts; vcpkg state is managed by vcpkg:clean
			await removeDirs([
				path.join(BUILD_ROOT, 'CMakeFiles'),
				path.join(BUILD_ROOT, 'Testing'),
				path.join(BUILD_ROOT, 'apps'),
				path.join(BUILD_ROOT, 'engine-core'),
				path.join(BUILD_ROOT, 'engine-lib'),
				path.join(BUILD_ROOT, 'engine-mod'),
				path.join(BUILD_ROOT, 'nodes'),
				path.join(BUILD_ROOT, 'packages'),
				path.join(BUILD_ROOT, '_download_temp'),
				DIST_ARTIFACTS_DIR,
				DIST_DIR,
			]);

			task.output = 'Cleaned server build';
		},
	};
}

// =============================================================================
// Public Actions (have descriptions, shown in `builder --help`)
// =============================================================================

function makeBuildAllAction() {
	return {
		description: 'Build server (all modules)',
		steps: [
			'server:build',
			// Build external modules. mcp-widgets:build must complete before ai:build —
			// it writes the widget bundle into packages/ai/src/ai/modules/mcp/apps/dist,
			// and ai:build's sync step is what carries it into dist/server.
			parallel(
				[
					'nodes:build',
					sequence(['mcp-widgets:build', 'ai:build'], 'ai (with widgets)'),
					'client-python:build',
				],
				'Build modules'
			),
		],
	};
}

function makeCompileAction() {
	return {
		description: 'Compiling server',
		// The Python is staged after the compile, whose CMake run can reinstall it
		steps: ['engine:configure', 'engine:compile', 'engine:setup-python', 'engine:mark-built'],
	};
}

function makeConfigureAction() {
	return {
		description: 'Configuring server',
		steps: ['engine:setup-tools', 'engine:configure'],
	};
}

function makeTestAction() {
	return {
		description: 'Testing server',
		steps: [
			'server:build',
			// Every suite of the engine (the C++ ones, its jars' and the parse
			// node's), unless this engine already passed them (a downloaded one
			// did, before it was published)
			'engine:test',
			// rocketlib is no input of the engine's signature, so a downloaded
			// engine says nothing about it: its tests run on every tree
			'server:run-rocketlib-test',
		],
	};
}

/**
 * Pytest runner for the rocketlib Python package
 * (packages/rocketlib). Lives in the ``server``
 * namespace because ``server:setup-rocketlib`` is what makes ``rocketlib``
 * importable in dist — the test step is just the natural follow-up.
 *
 * ``packages/rocketlib/lib`` has already been synced into ``dist/server`` by
 * the time we run, so ``from rocketlib import ...`` resolves at runtime —
 * the only thing pytest still needs from the source tree is the ``tests/``
 * directory itself (not copied to dist).
 *
 * @param {object} [options]  Builder options: `pytest` (arguments, split on spaces)
 *                            and `pytestPattern` (a `-k` expression).
 * @returns {object} The action, its run step.
 */
function makeRocketlibPythonTestAction(options = {}) {
	return {
		run: async (_ctx, task) => {
			const rocketrideTests = path.join(ROCKETLIB_DIR, 'tests');
			const engine = path.join(DIST_DIR, getExecName('engine'));

			// --pytest values are split into arguments on spaces
			const extraArgs = ['-v'];
			if (options.pytest) {
				const tokens =
					typeof options.pytest === 'string'
						? options.pytest.split(/\s+/).filter(Boolean)
						: options.pytest.flatMap((o) => String(o).split(/\s+/).filter(Boolean));
				// A worker count given there is held to MAX_TEST_WORKERS (scripts/lib/test-workers.js)
				extraArgs.push(...capXdistArgs(tokens));
			}
			// --pytest-pattern goes last, so it wins over a -k given through --pytest
			extraArgs.push(...pytestPatternArgs(options));

			await runPytest({
				engine,
				testsDir: rocketrideTests,
				extraArgs,
				execOpts: { task, cwd: DIST_DIR },
			});
		},
	};
}

function makePackageAction(options = {}) {
	return {
		description: 'Packaging server',
		run: async (_ctx, _task) => {
			const { manifestFilename, distFilename, distFile } = await getPackageInfo(options);

			const sourceHash = await getState('server.buildHash');
			if (!sourceHash) {
				throw new Error('Content hash not found — build server first');
			}
			// A download takes every published engine to be Release
			const engineType = await distEngineType();
			if (engineType !== 'Release') {
				throw new Error(
					`server:package packs only Release engines; dist/server holds a ${engineType} engine ` +
						'(build with --cmake-config=Release, add --force if needed)'
				);
			}
			// Packed anew each time. The engine signature is all that is recorded of
			// a build, and it says nothing of rocketlib, the ai modules or the nodes:
			// an archive kept because the signature stood still would hold their old files
			try {
				_task.output = `Packaging ${distFilename}...`;
				await mkdir(DIST_ARTIFACTS_DIR);
				await removeFile(distFile);
				const packageEntries = [];
				const packageState = await getState('package');
				if (!packageState) {
					throw new Error('Package state not found — build server first');
				}
				for (const [_, values] of Object.entries(packageState)) {
					packageEntries.push(...values);
				}
				// Once each: a file of a downloaded engine bundle is listed under the bundle, and
				// again under its source when a step here (the parse node's jars) stages it anew
				await createArchive(distFile, DIST_DIR, [...new Set(packageEntries)]);
				_task.output = `Packaged ${distFilename}`;

				// Copy state.json without releases as build manifest for download validation
				const state = await readJson(STATE_FILE);
				delete state.server.releases;
				await writeJson(path.join(DIST_ARTIFACTS_DIR, manifestFilename), state);
			} catch (err) {
				await removeFile(distFile);
				throw err;
			}
		},
	};
}

/**
 * Packs the engine bundle (engine:package): the compiled engine, the C++ node
 * libraries and the runtime the engine starts with, and nothing a build adds
 * around them. The list is the one each compile step registered (the `engine`
 * option of syncDir and syncFile), so what else is in dist/server by now is
 * never packed.
 *
 * Written to dist/artifacts/engine-untested; engine:mark-tested moves it.
 */
function makeEnginePackageAction(options = {}) {
	return {
		run: async (ctx, task) => {
			const signature = await getState('server.buildHash');
			if (!signature) {
				throw new Error('No engine built here — run engine:build first');
			}
			// Whatever an earlier run packed and did not release is gone before anything
			// else is decided: a bundle left by a run that failed must never be the one a
			// later run releases. The bundle that passed before stays where it is until
			// another passes (engine:mark-tested replaces it): removing it here would leave
			// an engine recorded as tested with nothing to publish
			await removeDirs([ENGINE_UNTESTED_DIR]);
			ctx._enginePacked = null;
			if ((await getState('server.downloadHash')) === signature) {
				task.output = 'The engine came from the cache: nothing to pack';
				return;
			}
			// A download takes every cached engine to be Release
			const engineType = await distEngineType();
			if (engineType !== 'Release') {
				task.output = `Only Release engines are cached; dist/server holds a ${engineType} engine`;
				return;
			}

			const listed = (await getState('enginePackage')) ?? {};
			const entries = [...new Set(Object.values(listed).flat())];
			if (!entries.length) {
				throw new Error('The engine bundle has no files listed — rebuild with engine:build --force');
			}

			// Held once more to the record the compile wrote, right before it is packed: the
			// tests ran in between, and the bundle is cached under this record's signature
			const recorded = await readEngineDigest();
			if (!recorded) {
				throw new Error(
					`The engine in dist/server has no ${ENGINE_DIGEST_NAME}: it was compiled by a builder that ` +
						'wrote none. Rebuild with engine:build --force'
				);
			}
			if (recorded.signature !== signature) {
				throw new Error(
					`${ENGINE_DIGEST_NAME} records signature ${recorded.signature}, the engine is recorded as ` +
						`${signature}. Rebuild with engine:build --force`
				);
			}
			task.output = 'Checking the engine digest before packing...';
			await requireEngineDigest(recorded, 'by the compile');

			const { manifestFilename, distFilename } = engineBundleInfo(signature, options);
			await mkdir(ENGINE_UNTESTED_DIR);

			task.output = `Packaging ${distFilename} (${entries.length} files)...`;
			await createArchive(path.join(ENGINE_UNTESTED_DIR, distFilename), DIST_DIR, entries);

			// The build's state as the manifest: the signature, each node library's
			// own hash and the file list a download registers
			const state = await readJson(STATE_FILE);
			delete state.server.releases;
			await writeJson(path.join(ENGINE_UNTESTED_DIR, manifestFilename), state);
			// The bundle this invocation packed: the only one its own test run may release
			ctx._enginePacked = signature;
			task.output = `Packaged ${distFilename} (${entries.length} files)`;
		},
	};
}

/**
 * Records that the engine's suites (ENGINE_SUITES) passed on this engine, and releases its bundle
 * (engine:mark-tested).
 *
 * It records what this invocation saw, never what it is told: every suite has to
 * have run whole and passed here, on the engine that is in dist/server now
 * (recordSuitePassed). Asked for by itself it is refused. After a filtered run
 * (--catch) it records nothing and releases nothing, and says so: such a run is
 * for debugging, and the next engine:test runs the suites whole.
 */
function makeEngineMarkTestedAction(options = {}) {
	return {
		run: async (ctx, task) => {
			const signature = await getState('server.buildHash');
			if (!signature) throw new Error('No engine built here — run engine:build first');

			if (options.catch?.length) {
				task.output =
					'A filtered run (--catch) proves nothing of the whole suites: no pass recorded, no bundle released';
				return;
			}
			const passed = ctx._engineSuitesPassed ?? {};
			const missing = ENGINE_SUITES.filter((suite) => passed[suite] !== signature);
			if (missing.length) {
				throw new Error(
					`engine:mark-tested records a pass this invocation saw, and ${missing.join(' and ')} did not ` +
						'run whole and pass here on this engine: run engine:test'
				);
			}

			// Only the bundle of the engine that was tested: a Release engine of this
			// signature, packed by engine:package in this invocation. A Sanitize engine
			// has the same signature and no bundle, and a bundle another run left is
			// not this run's to release
			const { manifestFilename } = engineBundleInfo(signature, options);
			const packed =
				ctx._enginePacked === signature &&
				(await distEngineType()) === 'Release' &&
				(await exists(path.join(ENGINE_UNTESTED_DIR, manifestFilename)));
			if (packed) {
				await removeDirs([ENGINE_BUNDLE_DIR]);
				await require('fs').promises.rename(ENGINE_UNTESTED_DIR, ENGINE_BUNDLE_DIR);
				task.output = `Engine ${signature.slice(0, 16)} passed; its bundle is in ${ENGINE_BUNDLE_DIR}`;
			} else {
				task.output = `Engine ${signature.slice(0, 16)} passed`;
			}
			await setState('engine.tested', signature);
		},
	};
}

/**
 * Builds the engine, packs it, then tests it (engine:test).
 *
 * The bundle is packed first, from the compile's own file list. What the test
 * binaries (aptest, engtest, nodetest) need around the engine comes next:
 * engtest and nodetest build pipelines, and a pipeline imports rocketlib, the
 * ai modules and the nodes, so the rest of the server build is staged as
 * server:build stages it. The Java suites follow, of the engine's jars and of
 * the parse node's jar. A bundle that passes all five is released for
 * publishing.
 *
 * An engine that came from the cache passed before it was published, and one
 * that passed here at this signature has nothing new to show: neither runs
 * again.
 */
function makeEngineTestAction() {
	return {
		description: 'Testing engine',
		steps: [
			'engine:build',
			whenNot({
				name: 'proven',
				condition: () => engineProven(),
				then: [
					'engine:package',
					'server:build',
					// What nodetest and the Java suites ran after when server:test ran
					// them. mcp-widgets:build must complete before ai:build — see
					// makeBuildAllAction for the full rationale.
					parallel(
						[
							'nodes:build',
							sequence(['mcp-widgets:build', 'ai:build'], 'ai (with widgets)'),
							'client-python:build',
						],
						'Build modules'
					),
					'engine:compile-tests',
					'server:copy-test-data',
					parallel(['engine:run-aptest', 'engine:run-engtest'], 'Run engine tests'),
					// After the two, and beside the Java suites, as the three ran before
					// they were the engine's suites: nothing has shown nodetest runs
					// safely beside engtest
					parallel(
						['engine:run-javatest', 'engine:run-parsetest', 'engine:run-nodetest'],
						'Run node and Java tests'
					),
					'engine:mark-tested',
				],
			}),
		],
	};
}

/**
 * Publishes the tested bundle to the engine cache (engine:publish). CI does
 * this in a job of its own; here it is for someone with write access to the
 * releases, and `gh` signed in.
 */
function makeEnginePublishAction(options = {}) {
	return {
		description: 'Publishing engine bundle',
		run: async (_ctx, task) => {
			// The bundle of the engine in dist/server, and only once that engine passed:
			// the folder can still hold the bundle of an engine that passed before
			const signature = await getState('server.buildHash');
			const tested = signature && (await getState('engine.tested')) === signature;
			const manifest =
				signature && path.join(ENGINE_BUNDLE_DIR, engineBundleInfo(signature, options).manifestFilename);
			if (!tested || !(await exists(manifest))) {
				throw new Error(
					'No tested bundle of the engine in dist/server here — ' +
						'run engine:test on an engine compiled as Release first'
				);
			}
			const publisher = path.join(PROJECT_ROOT, 'scripts', 'release', 'engine-cache-publish.mjs');
			const { repo } = await loadPackageJson();
			const args = [publisher, ENGINE_BUNDLE_DIR];
			if (options.dryRun) args.push('--dry-run');
			await execCommand('node', args, { task, env: { GH_REPO: repo, ...process.env } });
		},
	};
}

/** Prints the engine signature of this checkout (engine:signature). */
function makeEngineSignatureAction() {
	return {
		description: 'Engine signature',
		run: async (ctx, task) => {
			const signature = await engineSignature(task);
			ctx.engineSignature = signature;
			task.output = signature;
			console.log(signature);
		},
	};
}

function makeCleanAction() {
	return {
		description: 'Cleaning server (all)',
		steps: ['server:clean', 'vcpkg:submodule-clean', 'java:submodule-clean', 'parse:submodule-clean'],
	};
}

// =============================================================================
// Module Definition (Unified Action Model)
// =============================================================================

const engineModule = {
	name: 'engine',
	description: 'C++ engine and C++ nodes: compiled, or downloaded when this source was built before',

	actions: [
		// Internal actions (no description in help)
		{ name: 'engine:fetch', action: makeFetchAction },
		{ name: 'engine:build-core', action: makeEngineBuildCoreAction },
		{ name: 'engine:setup-tools', action: makeSetupToolsAction },
		{ name: 'engine:configure', action: makeConfigureServerAction },
		{ name: 'engine:setup-python', action: makeSetupPythonAction },
		{ name: 'engine:setup-jre', action: makeSetupJreAction },
		{ name: 'engine:setup-runtime-libs', action: makeSetupRuntimeLibsAction },
		{ name: 'engine:setup-samba', action: makeSetupSambaAction },
		{ name: 'engine:compile', action: makeCompileEngineAction },
		{ name: 'engine:mark-built', action: makeMarkBuiltAction },
		{ name: 'engine:compile-tests', action: makeCompileEngineTestsAction },
		{ name: 'engine:run-aptest', action: makeRunAptestAction },
		{ name: 'engine:run-engtest', action: makeRunEngtestAction },
		{ name: 'engine:run-nodetest', action: makeRunNodetestAction },
		{ name: 'engine:run-javatest', action: makeRunJarSuiteAction('javatest') },
		{ name: 'engine:run-parsetest', action: makeRunJarSuiteAction('parsetest') },
		{ name: 'engine:package', action: makeEnginePackageAction },
		{ name: 'engine:mark-tested', action: makeEngineMarkTestedAction },

		// Public actions (have descriptions, shown in help). Not part of the
		// global `build` and `test`: server:build and server:test run them
		{ name: 'engine:build', global: false, action: makeEngineBuildAction },
		{ name: 'engine:test', global: false, action: makeEngineTestAction },
		{ name: 'engine:publish', action: makeEnginePublishAction },
		{ name: 'engine:signature', action: makeEngineSignatureAction },
	],
};

const serverModule = {
	name: 'server',
	description: 'Server distribution, built around the engine',

	actions: [
		// Internal actions (no description in help)
		{ name: 'server:build-core', action: makeBuildCoreAction },
		{ name: 'server:setup-rocketlib', action: makeSetupRocketlibAction },
		{ name: 'server:check-runtime-libs', action: makeCheckRuntimeLibsAction },
		{ name: 'server:check-embedded-python', action: makeCheckEmbeddedPythonAction },
		{ name: 'server:check-exec-stack', action: makeCheckExecutableStackAction },
		{ name: 'server:compile-tests', action: makeCompileTestsAction },
		{ name: 'server:setup-pip', action: makeInstallPipAction },
		{ name: 'server:setup-test-deps', action: makeSetupTestDepsAction },
		{ name: 'server:copy-test-data', action: makeCopyTestDataAction },
		{ name: 'server:run-rocketlib-test', action: makeRocketlibPythonTestAction },
		{ name: 'server:clean-run', action: makeCleanServerAction },
		{
			// The shell rides the server build (see server:build), so its
			// artifacts go with the server clean. steps SHADOW run in the
			// runner, hence the internal clean-run + compound split.
			name: 'server:clean',
			action: () => ({
				description: 'Cleaning server',
				steps: ['server:clean-run', 'shell:clean'],
			}),
		},

		// Public actions (have descriptions, shown in help)
		{
			name: 'server:dev',
			action: () => ({
				description: 'Starting server (dev)',
				steps: ['server:build', parallel(['server:run-eaas', 'shell:dev'], 'Start dev servers')],
			}),
		},
		{
			name: 'server:run',
			action: (options = {}) => {
				// --modelserver (bare/true) → start local model server alongside task server
				// --modelserver=addr → use existing remote model server
				const startLocalModelServer = options.modelserver === true;
				const servers = ['server:run-eaas'];
				if (startLocalModelServer) {
					servers.push('model_server:run-process');
				}
				return {
					description: 'Running server',
					steps: ['server:build', parallel(servers, 'Start servers')],
				};
			},
		},
		{
			// Internal action — starts the EaaS Python server process.
			// Separated so it can be run in parallel with shell:dev or model_server.
			name: 'server:run-eaas',
			action: (options = {}) => ({
				run: async (_ctx, task) => {
					// Use the pre-built engine binary from the assembled dist directory.
					const engine = path.join(DIST_DIR, getExecName('engine'));

					// Forward --trace=..., --saas and --runtime=... from the CLI to the eaas.py process.
					const args = ['ai/eaas.py'];
					if (options.trace?.length) {
						args.push(`--trace=${options.trace.join(',')}`);
					}
					if (options.saas) {
						args.push('--saas');
					}
					if (options.runtime) {
						args.push(`--runtime=${options.runtime}`);
					}

					// --logfile[=PATH] → write the engine's log to a file.
					//
					// OPT-IN, because the engine's own wording is "log to file INSTEAD
					// of stdout": turning it on by default would empty the dev console,
					// which is where everyone actually reads this.
					//
					// Worth having at all because without it a node failure exists only
					// in whichever terminal happened to be open. Two failures in this
					// tree — a settings outage and a model credential — had to be
					// reconstructed by reproducing them against the database, because
					// the exception that said so had already scrolled away.
					//
					// The timestamp rides along: a log whose lines cannot be placed in
					// time does not settle "is this error still happening", which is
					// the first question asked of one.
					//
					// An explicit PATH is resolved here, against the caller's directory:
					// the engine runs with cwd set to dist/server, so a relative path
					// passed through as-is would land there instead.
					if (options.logfile) {
						const logPath =
							options.logfile === true ? path.join(DIST_DIR, 'engine.log') : path.resolve(options.logfile);
						args.push(`--log.file=${logPath}`);
						args.push('--log.includeDateTime');
					}

					// An overlay repository can carry workspace-local nodes in a
					// `local_nodes` folder at its root, and the engine scans that folder
					// only when --node_path names its parent. The flag has to be on argv:
					// the option is read with application::Opt, which never looks at the
					// environment, so there is no env or config equivalent. Task
					// subprocesses inherit it from here (task_engine.py, "Inherit parent
					// engine's --node_path"), so the parent process is the only place it
					// needs setting.
					//
					// Without it the nodes load silently as nothing: the engine logs "No
					// local_nodes directory under --node_path", and the first pipeline
					// naming one of those providers fails validation with "references a
					// provider with no registered service definition".
					if (options.overlayRoot && (await exists(path.join(options.overlayRoot, 'local_nodes')))) {
						args.push(`--node_path=${path.resolve(options.overlayRoot)}`);
					}

					// --modelserver: true means local (default address), string means use given address
					if (options.modelserver === true) {
						args.push('--modelserver=localhost:5590');
					} else if (options.modelserver) {
						args.push(`--modelserver=${options.modelserver}`);
					}

					task.output = `Starting EaaS server: ${engine} ${args.join(' ')}`;

					// Run with cwd=DIST_DIR so relative module paths in eaas.py resolve correctly.
					await execCommand(engine, args, { task, cwd: DIST_DIR });
				},
			}),
		},
		{ name: 'server:build', action: makeBuildAction },
		{ name: 'server:build-all', action: makeBuildAllAction },
		{ name: 'server:compile', action: makeCompileAction },
		{ name: 'server:configure-cmake', action: makeConfigureAction },
		{ name: 'server:test', action: makeTestAction },
		{ name: 'server:package', action: makePackageAction },
		{ name: 'server:clean-all', action: makeCleanAction },
	],
};

module.exports = [serverModule, engineModule];

module.exports.VCPKG_DIRS = VCPKG_DIRS;
module.exports.engineSignature = engineSignature;
// The file-by-file record behind the signature, and the report of two that differ
module.exports.engineDigest = engineDigest;
module.exports.digestDifferences = digestDifferences;
