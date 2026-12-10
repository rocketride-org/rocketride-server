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
 * Server Build Module
 *
 * Handles downloading pre-built server binaries or compiling from source.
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
	taskDebug,
	STATE_FILE,
	getBuildBaseEnv,
	invokingHome,
} = require('../../../scripts/lib');
const { runCompilerSetup } = require('../../../scripts/compiler');
const cmake = require('../../../scripts/lib/cmake');
const vcpkg = require('../../vcpkg/scripts/tasks');
const { parseNmSymbols, multiarchLibDir, realCompiler } = require('./runtime-libs');

// Paths
const PACKAGES_DIR = path.join(PROJECT_ROOT, 'packages');
const SERVER_DIR = path.join(PACKAGES_DIR, 'server');
const DIST_DIR = path.join(DIST_ROOT, 'server');
const DIST_ARTIFACTS_DIR = path.join(DIST_ROOT, 'artifacts');

// Version files generated at configuration time
const SOURCE_EXCLUDE = ['version.h', 'version.rc'];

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

// One release holding the engines CI compiled, named by the source hash they
// were built from (prerelease.yaml publishes develop's and stage's). The two
// release slots only ever hold the latest build; this holds the recent ones
const ENGINE_CACHE_TAG = 'engine-cache';
const ENGINE_CACHE_PREFIX = `${ENGINE_CACHE_TAG}_rocketride-engine-`;

/**
 * The releases a prebuilt server may come from, in the order they are tried.
 *
 * @param {string} localHash - Content hash of the local server source
 * @param {Object} [options] - Build options (suffix, arch)
 * @returns {Promise<Array<Object>>} Each {tag, label, manifestFilename,
 *   distFilename}, and `cache: true` on the engine-cache one
 */
async function getDownloadSources(localHash, options = {}) {
	const { releaseTag, prereleaseTag, manifestFilename, distFilename } = await getPackageInfo(options);
	const release = (tag) => ({ tag, label: `Release ${tag}`, manifestFilename, distFilename });

	// A named release is the only one tried
	if (options.suffix) return [release(prereleaseTag)];

	// The engine built from exactly this source, when CI has published one,
	// then the stable release, then the prerelease
	const sources = [release(releaseTag), release(prereleaseTag)];
	if (localHash) {
		const { name, ext } = getPlatformInfo(options);
		const baseName = `rocketride-engine-${localHash.slice(0, 16)}-${name}`;
		sources.unshift({
			tag: ENGINE_CACHE_TAG,
			label: `Engine cache ${localHash.slice(0, 16)}`,
			manifestFilename: `${baseName}.manifest.json`,
			distFilename: `${baseName}.${ext}`,
			cache: true,
		});
	}
	return sources;
}

/**
 * The first source whose manifest was built from this source and vcpkg.
 *
 * The cache's names carry only part of the hash, so the whole one is compared
 * here like any release's.
 *
 * @returns {Promise<{available: boolean, match: Object|null}>} available: any
 *   source had a manifest; match: the source that fits, with its manifest
 */
async function findPrebuilt(sources, localHash, localVcpkgVersion, task) {
	let available = false;

	for (const source of sources) {
		task.output = `Checking ${source.label}...`;

		const manifestPath = await downloadGitHubFile(source.tag, source.manifestFilename, task);
		const manifest = manifestPath ? await readJson(manifestPath) : null;
		if (!manifest) {
			task.output = `${source.label} not available`;
			continue;
		}

		task.output = `${source.label} available`;
		available = true;

		if (manifest.server?.buildHash === localHash && manifest.vcpkg?.version === localVcpkgVersion) {
			return { available, match: { ...source, manifest } };
		}
	}

	return { available, match: null };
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
	const stats = await syncDir(sambaSrc, sambaDest, { mirror: false, package: true });
	return { copied: true, stats };
}

async function copyJavaJre() {
	const jreSrc = path.join(BUILD_ROOT, 'java', 'jre');
	const jreDest = path.join(DIST_DIR, 'java', 'jre');

	if (!(await exists(jreSrc))) {
		return { copied: false, reason: 'JRE not found (run java setup first)' };
	}

	await mkdir(path.dirname(jreDest));
	const stats = await syncDir(jreSrc, jreDest, { mirror: false, package: true });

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

	await syncDir(pythonLibSrc, pythonLibDest, { mirror: false, package: true }, stats);

	const includeDir = path.join(vcpkgInstalled, 'include');
	if (await exists(includeDir)) {
		const pythonIncludeDirs = await glob('python*', { cwd: includeDir, absolute: true });
		for (const pyIncludeDir of pythonIncludeDirs) {
			await syncDir(
				pyIncludeDir,
				path.join(DIST_DIR, 'include', path.basename(pyIncludeDir)),
				{ package: true },
				stats
			);
		}
	}

	const rocketridePython = path.join(SERVER_DIR, 'engine-lib', 'rocketlib-python');
	if (isWindows()) {
		const pipBat = path.join(rocketridePython, 'pip', 'pip.bat');
		await syncFile(pipBat, path.join(DIST_DIR, 'pip.bat'), { package: true }, stats);
	} else {
		const pipSh = path.join(rocketridePython, 'pip', 'pip.sh');
		await syncFile(pipSh, path.join(DIST_DIR, 'pip'), { package: true }, stats);
	}

	if (isWindows()) {
		const libDir = path.join(vcpkgInstalled, 'lib');
		const libsDest = path.join(DIST_DIR, 'libs');
		await syncDir(libDir, libsDest, { pattern: 'python*.lib', package: true }, stats);

		const binDir = path.join(vcpkgInstalled, 'bin');
		await syncDir(binDir, DIST_DIR, { pattern: 'python*.dll', mirror: false, package: true }, stats);

		const dllsDir = path.join(vcpkgInstalled, 'tools', 'python3', 'DLLs');
		await syncDir(dllsDir, path.join(DIST_DIR, 'DLLs'), { package: true }, stats);
	}

	return { copied: true, stats };
}

// The constraints lock every engine installs node, ai and rocketlib requirements against.
// Committed beside depends.py, which reads it there, so it ships with rocketlib's lib.
const CONSTRAINTS_LOCK = path.join(SERVER_DIR, 'engine-lib', 'rocketlib-python', 'lib', 'constraints.lock');

/**
 * The staged engine's Python library folder, where its depends.py and lock live,
 * found in dist/server itself: a downloaded engine has no vcpkg checkout to ask
 * for its Python version (getPythonLibDest would throw "Python port not found").
 *
 * @returns {Promise<string>} The folder holding the staged depends.py.
 */
async function stagedPythonLibDir() {
	if (isWindows()) return path.join(DIST_DIR, 'lib');
	const found = await glob('lib/python3.*/depends.py', { cwd: DIST_DIR, absolute: true, nodir: true });
	if (found.length !== 1) {
		throw new Error(
			`Expected one staged depends.py under ${path.join(DIST_DIR, 'lib', 'python3.*')}, found ${found.length}`
		);
	}
	return path.dirname(found[0]);
}

/**
 * Check, resolving nothing, that the committed constraints lock records every
 * requirement and override line the dist's files ask for (the set depends()
 * reads), and was resolved for the engine's Python. Fails naming each missing
 * line and its file; a requirements change fails here until its change also
 * refreshes the lock.
 *
 * @returns {object} The action, its run step.
 */
function makeCheckLockAction() {
	return {
		description: 'Check the constraints lock covers every requirement',
		run: async (_ctx, task) => {
			const depends = path.join(await stagedPythonLibDir(), 'depends.py');
			await execCommand(path.join(DIST_DIR, 'engine'), [depends, '--check-lock', CONSTRAINTS_LOCK], {
				task,
				cwd: DIST_DIR,
			});
		},
	};
}

/**
 * Resolve the constraints lock from the set depends() reads and write the
 * committed copy: the only step that moves it, run on purpose by a person or
 * in a change to the requirements, never by a build. Needs the package index.
 * The requirement files are read from dist/server, so ai, the nodes and
 * rocketlib's lib are synced from this checkout first: a refresh then sees
 * an edit made since the last build.
 *
 * @returns {object} The action, its steps.
 */
function makeRefreshLockAction() {
	return {
		description: 'Resolve the constraints lock (needs the package index)',
		steps: ['ai:sync', 'nodes:sync', 'server:resolve-lock'],
	};
}

/**
 * The refresh itself, after the syncs: rocketlib's lib from this checkout
 * into the staged engine, the resolve, then the new lock beside the staged
 * depends.py, which reads it there.
 *
 * @returns {object} The action, its run step.
 */
function makeResolveLockAction() {
	return {
		run: async (_ctx, task) => {
			const libDir = await stagedPythonLibDir();
			const rocketlibLib = path.join(SERVER_DIR, 'engine-lib', 'rocketlib-python', 'lib');
			await syncDir(rocketlibLib, libDir, { mirror: false, package: true });
			await execCommand(
				path.join(DIST_DIR, 'engine'),
				[path.join(libDir, 'depends.py'), '--refresh-lock', CONSTRAINTS_LOCK],
				{ task, cwd: DIST_DIR }
			);
			await syncFile(CONSTRAINTS_LOCK, path.join(libDir, 'constraints.lock'), { package: true });
		},
	};
}

async function syncRocketlibPythonLib(options = {}) {
	const rocketrideLib = path.join(SERVER_DIR, 'engine-lib', 'rocketlib-python', 'lib');
	const pythonLibDest = await getPythonLibDest(options);

	if (!(await exists(rocketrideLib))) {
		return { synced: false, reason: 'Source not found' };
	}

	await mkdir(pythonLibDest);
	const stats = await syncDir(rocketrideLib, pythonLibDest, { mirror: false, package: true });
	return { synced: true, stats };
}

// Registered for packaging: a release archive without them gives an engine that
// cannot load (exit 127) wherever the host has no matching libc++.
function stageRuntimeLib(src, dest) {
	return syncFile(src, dest, { package: true });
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

function makeDownloadAction(options = {}) {
	return {
		run: async (ctx, task) => {
			// The hash of the local source, read from the fingerprint cache
			// unless something moved - reading the whole tree takes ~10s
			task.output = 'Computing server source hash...';
			const localHash = await cachedContentHash(SERVER_DIR, 'server.sourceHash', {
				task,
				exclude: SOURCE_EXCLUDE,
			});
			ctx.serverSourceHash = localHash;
			ctx.serverReady = false;
			ctx.serverDownloaded = false;

			if (options.force) {
				task.output = 'Force rebuild requested';
				await setState('server.buildHash', null);
				await setState('server.downloadHash', null);
				return;
			}

			// Get local vcpkg version
			const localVcpkgVersion = await vcpkg.getVcpkgVersion();
			const cmakeConfig = options.cmakeConfig || 'Release';

			if (
				(await getState('server.buildHash')) === localHash &&
				(await getState('vcpkg.version')) === localVcpkgVersion
			) {
				const builtType = await distEngineType();
				if (builtType !== cmakeConfig) {
					throw new Error(
						`dist/server holds a ${builtType} engine built from these sources: ` +
							`pass --cmake-config=${builtType} to use it, ` +
							`or rerun with --force to rebuild it as ${cmakeConfig}`
					);
				}
				task.output = 'Server already built';
				ctx.serverReady = true;
				return;
			}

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

			const sources = await getDownloadSources(localHash, options);
			const { available, match } = await findPrebuilt(sources, localHash, localVcpkgVersion, task);

			if (!available) {
				task.output = 'No releases available - will compile';
				await setState('server.downloadHash', null);
				return;
			}

			if (!match) {
				task.output = 'Source differs from all releases — will compile';
				await setState('server.downloadHash', null);
				return;
			}

			const releaseHash = match.manifest.server.buildHash;
			const { tag: matchedTag, distFilename } = match;

			if ((await getState('server.downloadHash')) === releaseHash) {
				task.output = 'Server already downloaded';
				ctx.serverReady = true;
				ctx.serverDownloaded = true;
				return;
			}

			task.output = `Downloading ${distFilename} from ${matchedTag}...`;
			const distPath = await downloadGitHubFile(matchedTag, distFilename, task);
			if (!distPath) {
				task.output = `Dist file ${distFilename} not found in ${matchedTag} — will compile`;
				await setState('server.downloadHash', null);
				return;
			}
			task.output = `Downloaded ${distFilename}`;

			task.output = `Extracting ${distFilename}...`;
			await extractArchive(distPath, DIST_DIR);
			task.output = `Extracted ${distFilename}`;

			// A release's archive replaces the last one under the same name;
			// the cache's are named by hash, so drop the ones this replaced
			if (match.cache) {
				const keep = path.basename(distPath);
				await removeMatching(
					DOWNLOADS_DIR,
					(name) => name.startsWith(ENGINE_CACHE_PREFIX) && !name.endsWith('.manifest.json') && name !== keep,
					{ recursive: false }
				);
			}

			task.output = `Downloaded server from ${matchedTag}`;
			await setState('server.buildHash', releaseHash);
			await setState('server.downloadHash', releaseHash);
			// TEMPORARY: what the nodes shipped here were built from, which
			// only the manifest says. Goes when the nodes get a distribution
			// of their own and carry it themselves
			for (const [name, node] of Object.entries(match.manifest.nodes ?? {})) {
				await setState(`nodes.${name}.buildHash`, node.buildHash);
				await setState(`nodes.${name}.buildType`, node.buildType);
				await setState(`nodes.${name}.from`, 'release');
			}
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

			task.output = 'Syncing rocketlib-python lib...';
			const syncResult = await syncRocketlibPythonLib();

			// Combine stats from both operations
			const stats = {
				added: (copyResult.stats?.added || 0) + (syncResult.stats?.added || 0),
				updated: (copyResult.stats?.updated || 0) + (syncResult.stats?.updated || 0),
				unchanged: (copyResult.stats?.unchanged || 0) + (syncResult.stats?.unchanged || 0),
			};

			task.output = formatSyncStats(stats);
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

// The dynamic symbols of an ELF file, defined or undefined, from nm -D
async function dynamicSymbols(nm, file, undefinedOnly) {
	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const args = ['-D', undefinedOnly ? '--undefined-only' : '--defined-only', file];
	const { stdout } = await promisify(execFile)(nm, args, { maxBuffer: 256 * 1024 * 1024 });
	// A weak import (w, v) is one the loader leaves unresolved without failing: never required
	return parseNmSymbols(stdout, undefinedOnly);
}

// A post-stage check, the real guard against a mismatched C++ runtime (version
// numbers lie): every C++ runtime symbol the engine and the node libraries in
// dist import must be defined by the staged libc++, libc++abi or libunwind, or
// by one of those files themselves. The loader resolves them lazily, so a
// missing one passes every load and kills the process the first time a node
// reaches it (the azure and msservices nodes' exception_ptr, R361)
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
		throw new Error(`No libc++.so.1 staged in ${libDir}: the engine cannot load. Run server:setup-runtime-libs`);

	// nm: binutils' (gcc is a build dependency on every Linux leg), else the
	// configured compiler's llvm-nm; whichever actually runs (an LLVM release
	// tarball's llvm-nm can need a libtinfo the host lacks)
	const { execFile } = require('child_process');
	const { promisify } = require('util');
	const runs = async (tool) => {
		try {
			await promisify(execFile)(tool, ['--version']);
			return true;
		} catch {
			return false;
		}
	};
	const nmCandidates = ['nm'];
	for (const dir of await compilerRuntimeDirs()) {
		nmCandidates.push(path.join(path.dirname(dir.endsWith('-gnu') ? path.dirname(dir) : dir), 'bin', 'llvm-nm'));
	}
	let nm = '';
	for (const candidate of nmCandidates) {
		if (await runs(candidate)) {
			nm = candidate;
			break;
		}
	}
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
	// __cxa_finalize, which match the runtime pattern but are libc's
	const systemLibs = [];
	try {
		const { stdout } = await promisify(execFile)('ldd', [path.join(DIST_DIR, getExecName('engine'))]);
		for (const line of stdout.split('\n')) {
			const match = line.match(/=>\s+(\/\S+)/);
			if (!match) continue;
			const lib = match[1];
			if (!runtimeNames.includes(path.basename(lib)) && !lib.startsWith(DIST_DIR)) systemLibs.push(lib);
		}
	} catch (error) {
		const reason = `Cannot list the engine's system libraries with ldd: ${error.message}`;
		if (downloaded) return { checked: false, reason: `Skipped on a downloaded engine: ${reason}` };
		throw new Error(reason);
	}
	const defined = new Set();
	for (const file of [...runtime, ...importers, ...systemLibs]) {
		for (const name of await dynamicSymbols(nm, file, false)) defined.add(name);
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
				? `Every C++ runtime symbol of ${result.importers} libraries resolves against the staged runtime`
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

			if (!ctx.serverSourceHash) {
				ctx.serverSourceHash = await cachedContentHash(SERVER_DIR, 'server.sourceHash', {
					exclude: SOURCE_EXCLUDE,
				});
			}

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
			// A compile that fails or is stopped leaves no engine marked as built
			await updateState({ 'server.buildHash': null, 'server.downloadHash': null });
			await execCommand('cmake', cmake.getBuildArgs(BUILD_ROOT, cmakeConfig, { target: 'engine' }), {
				task,
				env,
				verbose: options.verbose,
			});

			// Copy engine to dist
			await mkdir(DIST_DIR);
			const engineDir = path.join(BUILD_ROOT, 'engine');
			const engineName = getExecName('engine');
			await syncFile(path.join(engineDir, engineName), path.join(DIST_DIR, engineName), { package: true });

			// Copy the shared engine module the executable loads
			const engineModName = getSharedName('engine');
			const engineModSrc = path.join(BUILD_ROOT, 'engine-mod', engineModName);
			if (await exists(engineModSrc)) {
				await syncFile(engineModSrc, path.join(DIST_DIR, engineModName), { package: true });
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
				await syncFile(importSrc, path.join(DIST_DIR, engineModImport), { package: true });
			}

			if (isWindows()) {
				const engineSym = getSymName(engineName);
				const engineModSym = getSymName(engineModName);
				await syncFile(path.join(engineDir, engineSym), path.join(DIST_DIR, engineSym), { package: true });
				await syncFile(path.join(BUILD_ROOT, 'engine-mod', engineModSym), path.join(DIST_DIR, engineModSym), {
					package: true,
				});
			} else {
				// crashpad_handler must ship next to the engine (runtime finds it via
				// execDir()). Windows keeps its native MiniDumpWriteDump path.
				const vcpkgInstalled = await vcpkg.getVcpkgInstalledDir(options);
				const handlerSrc = path.join(vcpkgInstalled, 'tools', 'crashpad_handler');
				if (await exists(handlerSrc)) {
					await syncFile(handlerSrc, path.join(DIST_DIR, 'crashpad_handler'), { package: true });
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
						await syncDir(symbolsSrc, path.join(DIST_DIR, 'symbols'), { mirror: false, package: true });
					}
				}
			}

			// Save content hash after successful compilation
			await setState('server.buildHash', ctx.serverSourceHash);
			// A local compile supersedes any prior downloaded-engine marker;
			// clear it so `server:test` doesn't read a stale `downloadHash` and
			// wrongly skip the test block for a freshly-compiled engine.
			await setState('server.downloadHash', null);

			task.output = `Compiled v${version}`;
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
// as everything else — the pydantic/cryptography pins in the node/ai requirements apply
// here too, so nothing floats to 'latest' that a later install would downgrade. Runs
// after nodes:sync/ai:sync so those requirement files are in the dist for the constraint
// compile; depends() is idempotent (dry-run skips already-satisfied installs).
function makeSetupTestDepsAction() {
	return {
		description: 'Install build/test deps via depends',
		run: async (ctx, task) => {
			const enginePath = path.join(DIST_DIR, 'engine');
			const buildReq = path.join(SERVER_DIR, 'build-requirements.txt');
			// The node packages' shared baseline too: the root `nodes` package no
			// longer installs it at import (a validator import resolves no pip), the
			// engine installs it on its run path, and the test harness imports nodes
			// without that path
			const nodesReq = path.join(PACKAGES_DIR, '..', 'nodes', 'src', 'nodes', 'requirements.txt');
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
				[buildReq, nodesReq, aiReq, aiWebReq].map((req) => `depends(${JSON.stringify(req)})`).join('; ');
			await execCommand(enginePath, ['-c', installAll], {
				task,
				cwd: DIST_DIR,
			});
		},
	};
}

function makeCopyTestDataAction() {
	return {
		// One copy per builder invocation (R317). Its promise is published before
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

	for (const test of testExes) {
		for (const src of [path.join(test.dir, 'Release', test.name), path.join(test.dir, test.name)]) {
			if (await exists(src)) {
				await copyFile(src, path.join(DIST_DIR, test.name));
				break;
			}
		}
	}
}

/**
 * Stage the test binaries and data into dist before a test binary runs (R317).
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
			await execCommand(exe, args, { task, cwd: DIST_DIR });
		},
	};
}

function makeRunEngtestAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await stageTestData(ctx, task);
			const exe = path.join(DIST_DIR, getExecName('engtest'));
			// engtest reads its Catch arguments from --testArgs only (engine-lib
			// test/main.cpp, split on whitespace) and passes nothing else to
			// Catch, so a bare --catch value was dropped and the whole suite ran
			// (R317). aptest and nodetest pass their argv to Catch as given
			const args = options.catch?.length ? [`--testArgs=${options.catch.join(' ')}`] : [];
			if (options.trace?.length) {
				args.push(`--trace=${options.trace.join(',')}`);
			}
			await execCommand(exe, args, { task, cwd: DIST_DIR });
		},
	};
}

function makeRunNodetestAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await stageTestData(ctx, task);
			const exe = path.join(DIST_DIR, getExecName('nodetest'));
			const args = [...(options.catch || [])];
			if (options.trace?.length) {
				args.push(`--trace=${options.trace.join(',')}`);
			}
			await execCommand(exe, args, { task, cwd: DIST_DIR });
		},
	};
}

function makeBuildCoreAction() {
	return {
		steps: [
			'server:download',
			whenNot({
				name: 'ready',
				condition: (ctx) => ctx.serverReady,
				then: [
					parallel(
						['server:setup-tools', 'vcpkg:submodule-build', 'java:setup-jdk', 'java:setup-jre'],
						'Setup build tools'
					),
					'server:configure',
					'server:compile-engine',
					parallel(['server:setup-python', 'server:setup-jre'], 'Setup dependencies'),
					parallel(['server:setup-runtime-libs', 'server:setup-samba'], 'Setup runtime'),
					'java:submodule-build',
				],
			}),
		],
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
			parallel(['nodes:submodule-build', 'ai:sync', 'client-python:sync-source'], 'Sync modules'),
			// The engine and every node library are in dist now, compiled or
			// downloaded: each C++ runtime symbol they import must resolve against
			// the staged libc++, or the build fails here rather than a node dying
			// at its first use in a run (R361)
			'server:check-runtime-libs',
			// The committed constraints lock must record every line those files ask for:
			// checked, never resolved, so a build does not depend on the day's package index
			'server:check-lock',
			// After sync, the node/ai requirement files are in the dist, so depends()
			// has the full constraint set — install the test/runtime deps through it.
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
			await setState('package', null);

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
		steps: ['server:configure', 'server:setup-python', 'server:compile-engine'],
	};
}

function makeConfigureAction() {
	return {
		description: 'Configuring server',
		steps: ['server:setup-tools', 'server:configure'],
	};
}

function makeTestAction() {
	return {
		description: 'Testing server',
		steps: [
			'server:build',
			whenNot({
				name: 'downloaded',
				// `ctx.serverDownloaded` only reflects a download that happened in THIS
				// process. In CI the engine is downloaded during the `build` step and
				// the `test` step is a separate invocation where `server:build` is
				// skipped, so the flag is lost and we'd fall through to compiling tests
				// against a downloaded engine that has no configured CMake build dir
				// (server:compile-tests -> "not a CMake build directory"). Fall back to
				// the persisted download marker so a downloaded (non-compiled) engine
				// still skips the test-compile block across step boundaries.
				condition: async (ctx) => ctx.serverDownloaded || Boolean(await getState('server.downloadHash')),
				then: [
					// Build modules needed for tests. mcp-widgets:build must complete before
					// ai:build — see makeBuildAllAction for the full rationale.
					parallel(
						[
							'nodes:build',
							sequence(['mcp-widgets:build', 'ai:build'], 'ai (with widgets)'),
							'client-python:build',
						],
						'Build modules'
					),
					'server:compile-tests',
					'server:copy-test-data',
					// The engine's own tests build pipelines over Python nodes (parse to
					// response): unpacked from the node archive, as EaaS does for a run
					'nodes:place',
					parallel(
						[
							'java:submodule-test',
							'parse:submodule-test',
							'server:run-aptest',
							'server:run-engtest',
							'server:run-nodetest',
							'server:run-rocketlib-test',
						],
						'Run tests'
					),
				],
			}),
		],
	};
}

/**
 * Pytest runner for the rocketlib Python package
 * (packages/server/engine-lib/rocketlib-python). Lives in the ``server``
 * namespace because ``server:setup-python`` is what makes ``rocketlib``
 * importable in dist — the test step is just the natural follow-up.
 *
 * Mirrors the structure of ``syncRocketlibPythonLib`` above: a single
 * top-level function, source path inlined, early-return on missing source.
 * ``rocketlib-python/lib`` has already been synced into ``dist/server`` by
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
			const rocketrideTests = path.join(SERVER_DIR, 'engine-lib', 'rocketlib-python', 'tests');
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
			const packageHash = await getState('server.packageHash');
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
			if (!options.force && sourceHash === packageHash && (await exists(distFile))) {
				_task.output = `Server package ${distFilename} is up to date`;
				return;
			}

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
				await createArchive(distFile, DIST_DIR, packageEntries);
				_task.output = `Packaged ${distFilename}`;

				await setState('server.packageHash', sourceHash);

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

function makeCleanAction() {
	return {
		description: 'Cleaning server (all)',
		steps: ['server:clean', 'vcpkg:submodule-clean', 'java:submodule-clean', 'parse:submodule-clean'],
	};
}

// =============================================================================
// Module Definition (Unified Action Model)
// =============================================================================

module.exports = {
	name: 'server',
	description: 'C++ Engine Server',

	actions: [
		// Internal actions (no description in help)
		{ name: 'server:download', action: makeDownloadAction },
		{ name: 'server:build-core', action: makeBuildCoreAction },
		{ name: 'server:setup-tools', action: makeSetupToolsAction },
		{ name: 'server:configure', action: makeConfigureServerAction },
		{ name: 'server:setup-python', action: makeSetupPythonAction },
		{ name: 'server:setup-jre', action: makeSetupJreAction },
		{ name: 'server:setup-runtime-libs', action: makeSetupRuntimeLibsAction },
		{ name: 'server:check-runtime-libs', action: makeCheckRuntimeLibsAction },
		{ name: 'server:setup-samba', action: makeSetupSambaAction },
		{ name: 'server:compile-engine', action: makeCompileEngineAction },
		{ name: 'server:compile-tests', action: makeCompileTestsAction },
		{ name: 'server:setup-pip', action: makeInstallPipAction },
		{ name: 'server:setup-test-deps', action: makeSetupTestDepsAction },
		{ name: 'server:check-lock', action: makeCheckLockAction },
		{ name: 'server:refresh-lock', action: makeRefreshLockAction },
		{ name: 'server:resolve-lock', action: makeResolveLockAction },
		{ name: 'server:copy-test-data', action: makeCopyTestDataAction },
		{ name: 'server:run-aptest', action: makeRunAptestAction },
		{ name: 'server:run-engtest', action: makeRunEngtestAction },
		{ name: 'server:run-nodetest', action: makeRunNodetestAction },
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

module.exports.VCPKG_DIRS = VCPKG_DIRS;
