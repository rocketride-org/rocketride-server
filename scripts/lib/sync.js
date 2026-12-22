/**
 * Incremental Directory Sync Utility
 *
 * Provides smart directory synchronization that only copies changed files.
 */
const path = require('path');
const { exists, stat, copyFileEnsure, unlink, filesEqual } = require('./fs');
const { getState, setState } = require('./state');
const { DIST_ROOT } = require('./paths');
const SERVER_DIR = path.join(DIST_ROOT, 'server');

/**
 * Incrementally sync source to destination directory (MIRROR or OVERLAY mode)
 * - Only copies files that are new or modified (based on size + content)
 * - Removes files in dest that don't exist in source in MIRROR mode (default)
 * - Ignores files and directories by specified patterns (default: '\*\*\/\_\_pycache\_\_\/\*\*')
 *
 * Use this when you want dest to be an exact mirror of source.
 *
 * @param {string} src - Source directory path
 * @param {string} dest - Destination directory path
 * @param {Object} options - Options
 * @param {string[]} options.pattern - Glob pattern to match files (default: '**')
 * @param {string[]} options.ignore - Glob patterns to ignore (default: '\*\*\/\_\_pycache\_\_\/\*\*')
 * @param {boolean} options.mirror - Remove files in dest that don't exist in source (default)
 * @param {boolean} options.package - Package the files for the server artifact
 * @param {boolean} options.engine - With `package`: the files are compiled output of the engine, and go into the
 *   engine bundle as well (the C++ build's own cache, see engine:package)
 * @param {boolean} options.dryRun - If true, compute stats only; do not copy, delete, or update package state
 * @param {Object} stats - Shared stats object with number of changed (added, updated, deleted) and unchanged files
 * @returns {Promise<{ added: number, updated: number, deleted: number, changed: number, unchanged: number }>}
 */
async function syncDir(
	src,
	dest,
	options = {},
	stats = { added: 0, updated: 0, deleted: 0, changed: 0, unchanged: 0 }
) {
	const { glob } = require('glob');

	// Check source dir
	if (!(await stat(src)).isDirectory()) {
		throw new Error(`Source path ${src} is not a directory`);
	}

	// Check dest dir
	if ((await exists(dest)) && !(await stat(dest)).isDirectory()) {
		throw new Error(`Destination path ${dest} is not a directory`);
	}

	// Default stats
	stats.added = stats.added || 0;
	stats.updated = stats.updated || 0;
	stats.deleted = stats.deleted || 0;
	stats.changed = stats.changed || 0;
	stats.unchanged = stats.unchanged || 0;

	const pattern = options.pattern || '**';
	const ignore = options.ignore || ['**/__pycache__/**'];
	const dryRun = options.dryRun === true;

	let changed = false;

	// Get source files
	const srcFiles = new Set(await glob(pattern, { cwd: src, nodir: true, ignore: ignore }));

	// Get dest files — skip glob when dest does not exist yet (clean tree / first sync).
	// glob(..., { cwd: dest }) throws or misbehaves if cwd is missing.
	const destFiles = (await exists(dest))
		? new Set(await glob(pattern, { cwd: dest, nodir: true, ignore: ignore }))
		: new Set();

	// Process source files - copy new/modified
	for (const name of srcFiles) {
		const srcPath = path.join(src, name);
		const destPath = path.join(dest, name);

		if (destFiles.has(name)) {
			const srcStat = await stat(srcPath);
			const destStat = await stat(destPath);

			// Skip only when the file is genuinely unchanged. Size is a cheap
			// pre-filter; when sizes match we must compare content, because a
			// same-length edit (e.g. a swapped bundle-hash string in index.html)
			// does not change the size and an mtime-ordering gate misses it — a
			// stale file then keeps referencing a deleted sibling (#1477).
			if (srcStat.size === destStat.size && (await filesEqual(srcPath, destPath))) {
				stats.unchanged++;
			} else {
				if (!dryRun) {
					await copyFileEnsure(srcPath, destPath);
				}
				++stats.updated;
				++stats.changed;
				changed = true;
			}

			destFiles.delete(name);
		} else {
			if (!dryRun) {
				await copyFileEnsure(srcPath, destPath);
			}
			++stats.added;
			++stats.changed;
			changed = true;
		}
	}

	// Remove dest files that don't exist in source
	if (options.mirror === undefined || options.mirror) {
		for (const name of destFiles) {
			const destPath = path.join(dest, name);
			if (!dryRun) {
				await unlink(destPath);
			}
			++stats.deleted;
			++stats.changed;
			changed = true;
		}
	}

	// Update list of dest files from this source for packaging
	if (options.package && !dryRun) {
		const relPaths = Array.from(srcFiles, (name) => {
			const destPath = path.join(dest, name);
			const relPath = path.relative(SERVER_DIR, destPath);
			if (relPath.startsWith('..')) {
				throw new Error(`Destination path ${destPath} is not a subdirectory of ${SERVER_DIR}`);
			}
			return relPath;
		});
		if (changed || !(await isListed(src, options, relPaths))) await listForPackaging(src, options, relPaths);
	}

	return stats;
}

/** Whether two lists of paths hold the same paths, in any order. */
function samePaths(recorded, current) {
	if (!Array.isArray(recorded) || recorded.length !== current.length) return false;
	const held = new Set(recorded);
	return current.every((entry) => held.has(entry));
}

/**
 * Whether a source is on the packaging lists it belongs to, with the files it has now.
 *
 * A sync that copies nothing still has to list its files when the lists do not
 * say what is in dist: the lists can be dropped while the files stay (a compile
 * after a downloaded engine drops the bundle's), and a run that stopped between
 * the two lists leaves one of them without a file the other names. Either way
 * the next archive would leave files out, so the lists are compared with the
 * files, not only looked for.
 *
 * @param {string} src - Source path the files are listed under
 * @param {Object} [options] - The sync's options (engine)
 * @param {string[]} [relPaths] - The files this source has in dist now; without
 *        them only the lists' presence is checked (a caller that syncs nothing)
 * @returns {Promise<boolean>}
 */
async function isListed(src, options = {}, relPaths) {
	const packaged = await getState(['package', src]);
	if (packaged === undefined || packaged === null) return false;
	if (relPaths && !samePaths(packaged, relPaths)) return false;
	if (!options.engine) return true;
	const bundled = await getState(['enginePackage', src]);
	if (bundled === undefined || bundled === null) return false;
	return !relPaths || samePaths(bundled, relPaths);
}

/**
 * Lists a source's files for packaging: on the engine bundle's list first where
 * they belong to it, then on the server archive's. A run that stops between the
 * two leaves the pair unequal to the files, which the next sync sees (isListed)
 * and writes again.
 *
 * @param {string} src - Source path the files are listed under
 * @param {Object} options - The sync's options (engine)
 * @param {string[]} relPaths - The files, relative to dist/server
 */
async function listForPackaging(src, options, relPaths) {
	// A compiled output of the engine is listed for its bundle too (engine:package)
	if (options.engine) await setState(['enginePackage', src], relPaths);
	await setState(['package', src], relPaths);
}

/**
 * Incrementally sync a single file (same size + content-compare rule as syncDir).
 *
 * @param {string} src - Source file path
 * @param {string} dest - Destination file path
 * @param {Object} options - Options (package, dryRun — same semantics as syncDir)
 * @param {Object} stats - Shared stats object
 */
async function syncFile(
	src,
	dest,
	options = {},
	stats = { added: 0, updated: 0, deleted: 0, changed: 0, unchanged: 0 }
) {
	const dryRun = options.dryRun === true;

	// Check source file
	const srcStat = await stat(src);
	if (!srcStat.isFile()) {
		throw new Error(`Source path ${src} is not a file`);
	}

	// Check destination file
	const destStat = (await exists(dest)) ? await stat(dest) : null;
	if (destStat && !destStat.isFile()) {
		throw new Error(`Destination path ${dest} is not a file`);
	}

	// Default stats
	stats.added = stats.added || 0;
	stats.updated = stats.updated || 0;
	stats.deleted = stats.deleted || 0;
	stats.changed = stats.changed || 0;
	stats.unchanged = stats.unchanged || 0;

	let changed = false;

	// Process source file - copy new/modified
	if (destStat) {
		// Same content-comparison rule as syncDir: size pre-filter, then a
		// byte compare on same-size files so same-length edits are not
		// skipped by an mtime-ordering heuristic (#1477).
		if (srcStat.size === destStat.size && (await filesEqual(src, dest))) {
			stats.unchanged++;
		} else {
			if (!dryRun) {
				await copyFileEnsure(src, dest);
			}
			++stats.updated;
			++stats.changed;
			changed = true;
		}
	} else {
		if (!dryRun) {
			await copyFileEnsure(src, dest);
		}
		++stats.added;
		++stats.changed;
		changed = true;
	}

	// Update list of dest files from this source for packaging
	if (options.package && !dryRun) {
		const relPath = path.relative(SERVER_DIR, dest);
		if (relPath.startsWith('..')) {
			throw new Error(`Destination path ${dest} is not a subdirectory of ${SERVER_DIR}`);
		}
		if (changed || !(await isListed(src, options, [relPath]))) await listForPackaging(src, options, [relPath]);
	}

	return stats;
}

/**
 * Format sync/copy stats for display
 * @param {{ added: number, updated: number, deleted: number, changed: number, unchanged: number }} stats
 * @param {{ dryRun?: boolean }} [options] - If dryRun is true, prefix the message for preview-style output
 * @returns {string}
 */
function formatSyncStats(stats, options = {}) {
	const prefix = options.dryRun ? '(dry run) ' : '';
	if (stats.changed === 0) {
		return `${prefix}No changes (${stats.unchanged || 0} files up to date)`;
	}

	const parts = [];
	if (stats.added > 0) parts.push(`+${stats.added} added`);
	if (stats.updated > 0) parts.push(`~${stats.updated} updated`);
	if (stats.deleted > 0) parts.push(`-${stats.deleted} deleted`);
	if (stats.unchanged > 0) parts.push(`${stats.unchanged} unchanged`);
	return prefix + parts.join(', ');
}

module.exports = {
	syncDir,
	syncFile,
	isListed,
	formatSyncStats,
};
