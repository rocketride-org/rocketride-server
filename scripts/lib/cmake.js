/**
 * Shared CMake Utilities
 *
 * The arguments our configures and builds are made of: the generator, the
 * directories, the build type and the job count.
 */
const os = require('os');
const path = require('path');
const { execCommand } = require('./exec');
const { exists, readFile } = require('./fs');
const { removeDirs, removeFiles } = require('./clean');
const { isWindows } = require('./platform');
const { getWindowsToolchain } = require('./toolchain');

// The largest job count we hand cmake. Far above any real build host, so it
// never gets in a developer's way, and well under the point where cmake
// refuses the value outright - a typo of a few extra digits then falls back to
// one job per CPU and still builds, instead of failing the build
const MAX_PARALLEL_JOBS = 512;

// Stands for a configure that succeeded: configure() below removes it after a failed
// one. CMakeCache.txt does not, a configure that fails leaves it too
const CONFIGURED_FILE = 'cmake_install.cmake';

/**
 * How many jobs a C++ build runs at: CMAKE_BUILD_PARALLEL_LEVEL when it names
 * a usable count, otherwise one per CPU.
 *
 * cmake reads that variable itself, but only when nothing on the command line
 * says otherwise - and getBuildArgs passes `--parallel`, which wins. So a
 * build started through the builder ignored the variable entirely. Reading it
 * here is what makes `CMAKE_BUILD_PARALLEL_LEVEL=4 ./builder server:build`
 * mean what it says, which matters on a shared machine where several builds
 * run at once.
 *
 * The value must be a whole number from 1 to MAX_PARALLEL_JOBS. A fraction, a
 * negative, anything unparseable, or a count past the ceiling is ignored
 * rather than passed on: `--parallel 1.5` and `--parallel -4` are not job
 * counts, and cmake itself rejects a huge one ("The value is too large"), so
 * passing it through would FAIL the build where falling back still builds.
 * Unset leaves today's behaviour exactly as it was.
 */
function getParallelJobs() {
	const requested = Number(process.env.CMAKE_BUILD_PARALLEL_LEVEL);
	if (Number.isInteger(requested) && requested >= 1 && requested <= MAX_PARALLEL_JOBS)
		return requested;

	return os.cpus().length || 4;
}

async function detectGenerator() {
	if (isWindows()) {
		try {
			await getWindowsToolchain();
			return ['-G', 'Ninja'];
		} catch {
			return [];
		}
	}
	const pathEnv = process.env.PATH || '';
	const name = 'ninja';
	for (const dir of pathEnv.split(':')) {
		if (await exists(path.join(dir.trim(), name))) return ['-G', 'Ninja'];
	}
	return ['-G', 'Unix Makefiles'];
}

/**
 * If CMakeCache.txt exists, return generator args that match the existing
 * config (avoids generator mismatch). Never use cache for Ninja.
 */
async function getCachedGeneratorArgs(buildDir) {
	const cachePath = path.join(buildDir, 'CMakeCache.txt');
	if (!(await exists(cachePath))) return null;
	try {
		const content = await readFile(cachePath, 'utf8');
		let generator = null;
		let generatorPlatform = null;
		for (const line of content.split('\n')) {
			const genMatch = /^CMAKE_GENERATOR:INTERNAL=(.+)$/.exec(line.trim());
			if (genMatch) generator = genMatch[1].trim();
			const platformMatch = /^CMAKE_GENERATOR_PLATFORM:INTERNAL=(.+)$/.exec(line.trim());
			if (platformMatch) generatorPlatform = platformMatch[1].trim();
		}
		if (!generator) return null;
		if (/^Ninja$/i.test(generator)) return null;
		if (/^Visual Studio\s+\d+\s+\d{4}$/.test(generator) && (!generatorPlatform || generatorPlatform === '')) {
			return null;
		}
		const args = ['-G', generator];
		if (/^Visual Studio\s+\d+\s+\d{4}$/.test(generator)) {
			args.push('-A', generatorPlatform || 'x64');
		}
		return args;
	} catch {
		return null;
	}
}

/**
 * Clears what an earlier configure left in buildDir, so CMake looks everything up
 * again: a kept cache holds the libraries its Find modules found, those of another
 * triplet included. A tree that keeps its generator (getCachedGeneratorArgs) is
 * left as it is.
 *
 * @returns {Promise<boolean>} true when the next configure starts from an empty cache
 */
async function clearConfigure(buildDir) {
	if (await getCachedGeneratorArgs(buildDir)) return false;
	await removeFiles(buildDir, ['CMakeCache.txt', CONFIGURED_FILE]);
	await removeDirs([path.join(buildDir, 'CMakeFiles')]);
	return true;
}

/**
 * `cmake` arguments that configure buildDir from srcDir. An existing build tree
 * keeps the generator it was made with; a new one gets the one we detect.
 */
async function getConfigureArgs(srcDir, buildDir, cmakeConfig) {
	const generator = (await getCachedGeneratorArgs(buildDir)) ?? (await detectGenerator());

	return ['-B', buildDir, '-S', srcDir, ...generator, `-DCMAKE_BUILD_TYPE=${cmakeConfig}`];
}

/**
 * Runs the configure of buildDir. CMake writes CONFIGURED_FILE also when only its
 * last step fails, the one that writes the build files, so a failed run removes it.
 */
async function configure(buildDir, args, options) {
	try {
		await execCommand('cmake', args, options);
	} catch (error) {
		await removeFiles(buildDir, [CONFIGURED_FILE]);
		throw error;
	}
}

/**
 * `cmake` arguments that build buildDir - everything by default, one target, or
 * several targets in one build (an array), which the build tool then runs side by side.
 * Pass jobs: 0 for a target that is not worth parallelising.
 */
function getBuildArgs(buildDir, cmakeConfig, { target, jobs = getParallelJobs() } = {}) {
	const targets = target ? [].concat(target) : [];
	return [
		'--build',
		buildDir,
		'--config',
		cmakeConfig,
		...(targets.length ? ['--target', ...targets] : []),
		...(jobs ? ['--parallel', String(jobs)] : []),
	];
}

/**
 * `cmake` arguments that remove what a build of buildDir produced. The clean
 * target deletes the outputs, not the configuration - the build tree stays
 * configured, so the next build needs no reconfigure.
 */
function getCleanArgs(buildDir) {
	return ['--build', buildDir, '--target', 'clean'];
}

module.exports = {
	CONFIGURED_FILE,
	getParallelJobs,
	detectGenerator,
	getCachedGeneratorArgs,
	clearConfigure,
	getConfigureArgs,
	configure,
	getBuildArgs,
	getCleanArgs,
};
