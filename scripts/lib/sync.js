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
	if (options.package && !dryRun && (changed || !(await isListed(src, options)))) {
		const relPaths = Array.from(srcFiles, (name) => {
			const destPath = path.join(dest, name);
			const relPath = path.relative(SERVER_DIR, destPath);
			if (relPath.startsWith('..')) {
				throw new Error(`Destination path ${destPath} is not a subdirectory of ${SERVER_DIR}`);
			}
			return relPath;
		});
		await setState(['package', src], relPaths);
		// A compiled output of the engine is listed for its bundle too (engine:package)
		if (options.engine) await setState(['enginePackage', src], relPaths);
	}

	return stats;
}

/**
 * Whether a source is on the packaging lists it belongs to.
 *
 * A sync that copies nothing still has to list its files when they are not
 * listed: the lists can be dropped while the files stay in dist (a compile
 * after a downloaded engine drops the bundle's), and files a sync finds
 * identical would otherwise be left out of the next archive.
 *
 * @param {string} src - Source path the files are listed under
 * @param {Object} options - The sync's options (engine)
 * @returns {Promise<boolean>}
 */
async function isListed(src, options) {
	if ((await getState(['package', src])) === undefined) return false;
	return !options.engine || (await getState(['enginePackage', src])) !== undefined;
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
	if (options.package && !dryRun && (changed || !(await isListed(src, options)))) {
		const relPath = path.relative(SERVER_DIR, dest);
		if (relPath.startsWith('..')) {
			throw new Error(`Destination path ${dest} is not a subdirectory of ${SERVER_DIR}`);
		}
		await setState(['package', src], [relPath]);
		// A compiled output of the engine is listed for its bundle too (engine:package)
		if (options.engine) await setState(['enginePackage', src], [relPath]);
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
	formatSyncStats,
};
