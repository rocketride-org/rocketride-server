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
 * App source packing — `rocketride/app-pack` (Node.js only).
 *
 * The CANONICAL implementation of the deploy pack rules: which files an app
 * deploy zip carries and how the zip is laid out. `deploy.addApp()` loads
 * this module at runtime, and the VS Code extension imports the same walker
 * for its own deploy flow — the rules live here and nowhere else.
 *
 * The zip carries the app's SOURCE (the server owns the build and never
 * trusts client-produced binaries), laid out WORKSPACE-RELATIVE: the app
 * folder packs at its real position (deploy metadata names it `appRoot`),
 * and `appManifest.include` entries — workspace-relative files or dirs the
 * build needs beyond the app folder — pack at theirs. Because the zip
 * mirrors the workspace tree, relative references between packed roots
 * resolve after the server unpacks, with nothing rewritten.
 *
 * Filtering follows git: a hardcoded baseline (node_modules/, dist/, .git/
 * — enforced even when no .gitignore exists, never re-includable by a
 * negation) plus the workspace's `.gitignore` files applied hierarchically —
 * every ancestor of a pack root contributes its rules, and each directory
 * entered during the walk contributes its own. Nested rules take git
 * precedence: the DEEPEST directory's decision wins. Ignored directories
 * are never descended into.
 *
 * Deliberate exceptions:
 * - `*.rrapp` markers always pack — deploy provenance, not user content.
 * - A pack root the user NAMED wins over rules that would exclude it.
 *
 * A `.env` file that survives the filtering ({@link isEnvFile}) refuses the
 * whole pack, naming the file: an upload never carries one. So does an
 * `.npmrc` holding a registry credential ({@link npmrcHoldsToken}).
 *
 * This module statically imports Node built-ins and adm-zip/ignore — it is
 * exported ONLY on the `rocketride/app-pack` subpath so browser bundles of
 * the main client never see it.
 */

import * as fs from 'fs';
import { appSlugOf } from '../client/deploy-helpers.js';
import * as path from 'path';
import AdmZip from 'adm-zip';
import ignore from 'ignore';
import type { Ignore } from 'ignore';
import { registerAppPack } from '../client/app-pack-registry.js';
import { renderTemplate, TEMPLATE_NAMES } from '../app-scaffold/index.js';
import type { TemplateName } from '../app-scaffold/index.js';
import { ensureAppTrigger, ensureProjectId, markerPathOf, readAppListing, readProjectId, saveAppListing } from './marker.js';
import { appAssetFile, appIconDataUri, findApp, findAppMarkers, MAX_ICON_BYTES, MAX_README_IMAGE_BYTES, probeAppFolder, scanAppMarkers } from './scan.js';
import { defaultStoreBlock, normalizeBillingPlan, normalizePosixPath, PIPE_ICON_SVG, pipeReadmeStub, pipeStoreFiles, scanReadmeReferences, STORE_KEYS, STORE_MODES, validateStoreBlock } from '../client/pipe-store.js';
import { MAX_PIPE_README_BYTES, packPipe, scaffoldPipe } from './pipe-bundle.js';
import { PIPELINE_FORMAT_SCHEMA } from '../client/types/pipeline.js';
import { ensureDependencyWiring, ensureWorkspaceFile, ensureWorkspaceGitignore, extractInstallCause, isTransientLockError, missingPlatformTarballs, runRootInstall, vendorPlatformPackages } from './vendor.js';
import { envFileRefusal, isEnvFile, isNpmrcFile, npmrcHoldsToken, npmrcTokenRefusal } from './env-files.js';

export { envFileRefusal, isEnvFile, isNpmrcFile, npmrcHoldsToken, npmrcTokenRefusal } from './env-files.js';
export { ensureAppTrigger, ensureProjectId, markerPathOf, readAppListing, readProjectId, saveAppListing } from './marker.js';
export type { AppListing, AppListingPatch } from './marker.js';
export { appIconDataUri, findApp, findAppMarkers, MAX_ICON_BYTES, MAX_README_IMAGE_BYTES, probeAppFolder, scanAppMarkers } from './scan.js';
export type { AppRef, ScannedApp } from './scan.js';
export { ensureDependencyWiring, ensureWorkspaceFile, ensureWorkspaceGitignore, extractInstallCause, isTransientLockError, runRootInstall, vendorPlatformPackages } from './vendor.js';
export type { PlatformVendorResult, VendorLog, VendorPlatformOptions } from './vendor.js';
// The pipeline store block rules are pure (client/pipe-store.ts) and ride
// the main entry too; re-exported here so a packer host imports one path.
export { defaultStoreBlock, normalizeBillingPlan, normalizePosixPath, PIPE_ICON_SVG, pipeReadmeStub, pipeStoreFiles, scanReadmeReferences, STORE_KEYS, STORE_MODES, validateStoreBlock } from '../client/pipe-store.js';
export type { BillingPlan, PipeStoreBlock, StoreKey, StoreMode } from '../client/pipe-store.js';
export { MAX_PIPE_README_BYTES, packPipe, scaffoldPipe } from './pipe-bundle.js';
export type { CreatedPipe, PackedPipe } from './pipe-bundle.js';

/** Receives one human-readable line per pack/verify step. */
export type PackProgress = (line: string) => void;

// =============================================================================
// LIMITS
// =============================================================================

/**
 * Ceiling on the UNCOMPRESSED source the deploy zip may carry: the server's
 * deploy door refuses a zip that unpacks past it (`_ZIP_MAX_UNPACKED` in
 * ai/account/app_deploy.py), so a larger pack could never deploy. It also
 * bounds the in-memory archive build.
 */
export const MAX_PACK_BYTES = 100 * 1024 * 1024;

/** The most files the deploy zip may carry: the deploy door refuses a zip of more entries (`_ZIP_MAX_FILES`). */
const MAX_PACK_FILES = 2000;

/**
 * The words for a pack of more files than the deploy door takes, shared by verify and pack.
 *
 * @param fileCount - How many files the pack selected.
 * @returns The refusal, naming the count and the cap.
 */
function tooManyFilesRefusal(fileCount: number): string {
	return `${fileCount} files — over the ${MAX_PACK_FILES} files the server takes; narrow appManifest.include or add ignores`;
}

/** The largest package.json the deploy door reads (`_ZIP_MAX_MANIFEST`). */
const MAX_MANIFEST_BYTES = 1 * 1024 * 1024;

/**
 * The upload cap on the ZIPPED package. The server refuses anything larger
 * at receipt before parsing a byte, so packing fails fast client-side with
 * the same bound and a pointer at the usual cause (an over-broad include).
 */
export const MAX_ZIP_BYTES = 50 * 1024 * 1024;

// =============================================================================
// TYPES
// =============================================================================

/** One file selected for the zip. */
export interface PackedFile {
	/** Workspace-relative POSIX path — the entry name inside the zip. */
	zipPath: string;
	/** Absolute path on disk to read the bytes from. */
	absPath: string;
}

/** The result of {@link packAppSource}. */
export interface PackedApp {
	/** The zip bytes to pass as `deploy.add({ kind: 'app', data })`. */
	data: Uint8Array;
	/** Workspace-relative POSIX path of the app folder (`metadata.appRoot`). */
	appRoot: string;
	/** Number of files packed. */
	fileCount: number;
	/** Total uncompressed bytes packed. */
	uncompressedBytes: number;
	/** Size of the zip itself. */
	zippedBytes: number;
}

/** An ignore matcher scoped to the directory whose rules it carries. */
interface ScopedMatcher {
	/** Workspace-relative POSIX dir the rules are anchored at ('' = root). */
	baseRel: string;
	/** The compiled matcher for that directory's patterns. */
	matcher: Ignore;
	/** Always-on baseline exclude (node_modules/, dist/, .git/): a hard
	    floor no `.gitignore` negation can re-include. Absent on real
	    `.gitignore` matchers, which follow git's deepest-wins precedence. */
	hard?: boolean;
}

// =============================================================================
// BASELINE
// =============================================================================

/**
 * Always-on excludes, in gitignore syntax, anchored at the workspace root.
 * Slash-less dir patterns match at every depth (git semantics), so one
 * baseline matcher covers the whole tree even when no .gitignore exists.
 * `.git/` is here because a real .gitignore never lists it.
 */
const BASELINE_PATTERNS = ['node_modules/', 'dist/', '.git/'];

// =============================================================================
// MATCHING
// =============================================================================

/**
 * Loads a directory's .gitignore into a scoped matcher, or null when the
 * directory has none (or it is unreadable — treated as absent, like git).
 *
 * @param absDir - Absolute directory to probe.
 * @param baseRel - The directory's workspace-relative POSIX path.
 * @returns The scoped matcher, or null.
 */
function gitignoreMatcherOf(absDir: string, baseRel: string): ScopedMatcher | null {
	try {
		const raw = fs.readFileSync(path.join(absDir, '.gitignore'), 'utf8');
		return { baseRel, matcher: ignore().add(raw) };
	} catch {
		return null;
	}
}

/**
 * Tests a path against every matcher whose base contains it, following
 * git's precedence. Directories are tested with a trailing slash so
 * dir-only patterns (`dist/`) match.
 *
 * Precedence, matching git:
 *  1. The always-on baseline excludes are a hard floor — node_modules/,
 *     dist/, .git/ are never re-includable by a `.gitignore` negation.
 *  2. The `.gitignore` matchers resolve DEEPEST-WINS: the closest
 *     directory's decision (ignore or an explicit `!` re-include) wins over
 *     any ancestor's. Only a matcher that renders no verdict on the path
 *     defers outward. `matchers` is outermost-first, so the deepest-wins
 *     pass iterates it in reverse.
 *
 * @param rel - Workspace-relative POSIX path of the entry.
 * @param isDir - Whether the entry is a directory.
 * @param matchers - Active scoped matchers, outermost first.
 * @returns true when the entry is ignored.
 */
function isIgnored(rel: string, isDir: boolean, matchers: ScopedMatcher[]): boolean {
	// step: scope a path into a matcher's base dir, or null when it is outside
	const scopeInto = (baseRel: string): string | null => {
		if (baseRel === '') return rel;
		if (rel.startsWith(`${baseRel}/`)) return rel.slice(baseRel.length + 1);
		return null;
	};

	// step: baseline floor first — an always-on exclude wins unconditionally
	for (const { baseRel, matcher, hard } of matchers) {
		if (!hard) continue;
		const scoped = scopeInto(baseRel);
		if (scoped === null) continue;
		if (matcher.ignores(isDir ? `${scoped}/` : scoped)) return true;
	}

	// step: .gitignore precedence — deepest directory wins; a nested `!rule`
	// re-includes a file an ancestor ignored. First VERDICT (ignore or
	// re-include) decides; a no-match matcher defers to its ancestor.
	for (let i = matchers.length - 1; i >= 0; i--) {
		const { baseRel, matcher, hard } = matchers[i];
		if (hard) continue;
		const scoped = scopeInto(baseRel);
		if (scoped === null) continue;
		const verdict = matcher.test(isDir ? `${scoped}/` : scoped);
		if (verdict.ignored) return true;
		if (verdict.unignored) return false;
	}
	return false;
}

// =============================================================================
// WALK
// =============================================================================

/**
 * Matchers for every .gitignore on the ancestor chain of a pack root:
 * the workspace root's, then each intermediate directory's down to (and
 * including) the root's parent. The pack root's own .gitignore is picked
 * up by the walk itself when it enters the directory.
 *
 * @param workspaceRoot - Absolute workspace root.
 * @param rootRel - Workspace-relative POSIX path of the pack root.
 * @returns Scoped matchers, outermost first.
 */
function ancestorMatchersOf(workspaceRoot: string, rootRel: string): ScopedMatcher[] {
	const matchers: ScopedMatcher[] = [];
	const root = gitignoreMatcherOf(workspaceRoot, '');
	if (root) matchers.push(root);
	// step: walk down the ancestor chain, one segment at a time
	const segments = rootRel === '' ? [] : rootRel.split('/');
	let baseRel = '';
	for (const segment of segments.slice(0, -1)) {
		baseRel = baseRel === '' ? segment : `${baseRel}/${segment}`;
		const found = gitignoreMatcherOf(path.join(workspaceRoot, baseRel), baseRel);
		if (found) matchers.push(found);
	}
	return matchers;
}

/**
 * True when `target` is the workspace root itself or a path contained by
 * it, comparing resolved absolute paths.
 *
 * SECURITY: this is the symlink-containment test. A symlink whose real
 * target escapes the workspace is a data-exfiltration path (vendor ->
 * ~/.aws packs credentials), so callers resolve the real destination and
 * reject anything outside the workspace root.
 *
 * @param root - Absolute, realpath-canonicalized workspace root.
 * @param target - Absolute real path to test for containment.
 */
function isWithin(root: string, target: string): boolean {
	const rel = path.relative(root, target);
	return rel === '' || (!rel.startsWith(`..${path.sep}`) && rel !== '..' && !path.isAbsolute(rel));
}

/**
 * SECURITY: true when the path really is inside containRoot, links resolved.
 *
 * Asked of the REAL path, so a link, a junction or any other reparse point that leaves
 * the workspace answers false whatever its name looks like. walkDir used to ask this only
 * of an entry it had itself recognised as a link, which left two ways out: an include root
 * that is a link (nothing resolved it), and a reparse point the platform does not report as
 * a symlink. Asking it of every path that becomes a packed file, and of every root a walk
 * starts at, closes both without enumerating the kinds of link there are.
 *
 * @param containRoot - Absolute, realpath-canonicalized workspace root.
 * @param absPath - The path about to be walked or packed.
 * @returns True when its real path is inside the workspace.
 */
function contained(containRoot: string, absPath: string): boolean {
	try {
		return isWithin(containRoot, fs.realpathSync(absPath));
	} catch {
		return false;
	}
}

/**
 * The workspace root as the filesystem reports it, for comparing real paths against.
 *
 * Canonicalized once per caller so that a workspace reached through a link, a junction or a
 * different letter case still matches its own descendants. A root that cannot be resolved falls
 * back to its resolved-but-not-canonicalized form rather than throwing: an unreadable root is the
 * pack's problem to report, not this helper's, and `contained` refuses anything it cannot resolve
 * anyway.
 *
 * @param workspaceRoot - Absolute path of the workspace folder.
 * @returns The canonical root, or its resolved form when the filesystem cannot answer.
 */
function realRoot(workspaceRoot: string): string {
	try {
		return fs.realpathSync(workspaceRoot);
	} catch {
		return path.resolve(workspaceRoot);
	}
}

/**
 * Recursively collects the surviving files under one directory.
 *
 * @param absDir - Absolute directory being walked.
 * @param relDir - Its workspace-relative POSIX path ('' = workspace root).
 * @param containRoot - Absolute, realpath-canonicalized workspace root; a
 *   symlink whose real target escapes it is skipped (symlink containment).
 * @param matchers - Active scoped matchers (grows as the walk descends).
 * @param visited - Real paths of directories already walked (cycle guard).
 * @param out - Collected files, keyed by zipPath for cross-root dedup.
 */
function walkDir(absDir: string, relDir: string, containRoot: string, matchers: ScopedMatcher[], visited: Set<string>, out: Map<string, PackedFile>, leftOut: string[]): void {
	// step: cycle guard — a symlink loop must not walk forever
	let real: string;
	try {
		real = fs.realpathSync(absDir);
	} catch {
		return;
	}
	if (visited.has(real)) return;
	visited.add(real);

	// step: this directory's own .gitignore joins the active rule set
	const own = gitignoreMatcherOf(absDir, relDir);
	const active = own ? [...matchers, own] : matchers;

	// step: a directory this process cannot list (EACCES, or removed
	// mid-walk) is skipped rather than aborting the pack — the Python
	// mirror's os.scandir does the same
	let entries: fs.Dirent[];
	try {
		entries = fs.readdirSync(absDir, { withFileTypes: true });
	} catch {
		return;
	}

	for (const entry of entries) {
		const rel = relDir === '' ? entry.name : `${relDir}/${entry.name}`;
		const abs = path.join(absDir, entry.name);

		// step: classify, following symlinks (a junctioned shared dir is
		// legitimate); a broken link is silently skipped
		let isDir = entry.isDirectory();
		let isFile = entry.isFile();
		if (entry.isSymbolicLink()) {
			// step: containment (SECURITY) — resolve the real destination and
			// skip anything outside the workspace root. Separate from the
			// `visited` guard, which only breaks cycles.
			let realTarget: string;
			try {
				realTarget = fs.realpathSync(abs);
			} catch {
				continue; // broken link — skip, as git does
			}
			if (!isWithin(containRoot, realTarget)) {
				leftOut.push(rel);
				continue;
			}
			try {
				const stat = fs.statSync(abs);
				isDir = stat.isDirectory();
				isFile = stat.isFile();
			} catch {
				continue;
			}
		}

		if (isDir) {
			if (isIgnored(rel, true, active)) continue;
			walkDir(abs, rel, containRoot, active, visited, out, leftOut);
		} else if (isFile) {
			// step: .rrapp markers are deploy provenance — always packed
			if (!entry.name.endsWith('.rrapp') && isIgnored(rel, false, active)) continue;
			// step: containment (SECURITY) — of every file about to be packed, and of its real
			// path, so nothing whose bytes live outside the workspace is carried however
			// it was reached
			if (!contained(containRoot, abs)) {
				leftOut.push(rel);
				continue;
			}
			if (!out.has(rel)) out.set(rel, { zipPath: rel, absPath: abs });
		}
	}
}

// =============================================================================
// FILE SELECTION
// =============================================================================

/**
 * Collects every file the deploy zip should carry.
 *
 * @param workspaceRoot - Absolute path of the workspace folder the zip is
 *   rooted at.
 * @param packRoots - Workspace-relative POSIX paths to pack (the app
 *   folder first, then any include entries). '' packs the workspace root
 *   itself (the degenerate app-is-the-workspace case). A root may be a
 *   file or a directory; overlapping roots dedupe by zip path.
 * @returns The selected files, sorted by zipPath for deterministic zips.
 * @throws Error when a pack root does not exist.
 */
export function collectPackedFiles(workspaceRoot: string, packRoots: string[], leftOut: string[] = []): PackedFile[] {
	const out = new Map<string, PackedFile>();
	const baseline: ScopedMatcher = { baseRel: '', matcher: ignore().add(BASELINE_PATTERNS), hard: true };

	// Canonicalize the workspace root once so symlink containment compares
	// real paths (a symlinked, junctioned, or differently-cased root still
	// matches its own descendants).
	const containRoot = realRoot(workspaceRoot);

	for (const rootRel of packRoots) {
		const abs = rootRel === '' ? workspaceRoot : path.join(workspaceRoot, rootRel);

		// step: a named root must exist — a typo fails the pack loudly
		let stat: fs.Stats;
		try {
			stat = fs.statSync(abs);
		} catch {
			throw new Error(`Pack path "${rootRel}" does not exist in the workspace.`);
		}

		// step: containment (SECURITY) — the named root itself. Only links found INSIDE a walk
		// were resolved, so a root that is a link elsewhere was walked from there and everything
		// under it packed, with app verify reporting the app ready to deploy.
		//
		// Refused by name, not skipped. Skipping it packs nothing and the caller then reads
		// `Nothing to pack under "apps/clock" — is the folder empty or fully ignored?`, which
		// sends whoever hit it looking for an ignore rule when the real answer is that the folder
		// leads out of the workspace. A refusal should say what it refused and why.
		if (!contained(containRoot, abs)) {
			throw new Error(`Pack path "${rootRel}" leads outside the workspace.`);
		}

		if (stat.isDirectory()) {
			// step: the named root wins over rules that would exclude it —
			// drop any rule set that ignores the root itself; every other
			// set keeps filtering the root's contents
			const candidates = [baseline, ...ancestorMatchersOf(workspaceRoot, rootRel)];
			const active = rootRel === '' ? candidates : candidates.filter((m) => !isIgnored(rootRel, true, [m]));

			// step: re-anchor the hard baseline AT the named root. The filter
			// above drops the workspace-anchored baseline whenever it ignores
			// the root itself (so a user can deliberately name `dist`, or a
			// path under a `node_modules` directory). But that also removed the
			// hard floor for the root's ENTIRE SUBTREE — without re-anchoring, a
			// nested `node_modules`/`.git`/`dist` inside the named root would
			// pack. A baseline scoped to the root excludes those descendants
			// (paths are tested relative to the root) while never re-excluding
			// the root itself (`scopeInto` renders no verdict on the base dir).
			if (rootRel !== '' && !active.some((m) => m.hard)) {
				active.push({ baseRel: rootRel, matcher: ignore().add(BASELINE_PATTERNS), hard: true });
			}
			// PER-ROOT cycle guard: `visited` breaks symlink LOOPS within one
			// walk. Sharing it across roots would wrongly drop a real directory
			// reached under two different zip paths. Cross-root dedup is by zip
			// path via `out`, not by real path — so each top-level root gets a
			// fresh visited set.
			const visited = new Set<string>();
			walkDir(abs, rootRel, containRoot, active, visited, out, leftOut);
		} else if (stat.isFile()) {
			if (!out.has(rootRel)) out.set(rootRel, { zipPath: rootRel, absPath: abs });
		}
	}

	// A path reachable from two roots — an `include` under the app folder, say — is skipped by each
	// walk that reaches it, so without this it is named twice: two progress lines for one path, and
	// a count of two in verify's note. Order is kept. Each root keeps its OWN `visited` set, which
	// is a different job.
	leftOut.splice(0, leftOut.length, ...new Set(leftOut));

	// Code-unit comparison (NOT localeCompare, which follows the host ICU
	// locale) so the entry order — and therefore the zip bytes of an
	// immutable registry version — is identical on every machine.
	return [...out.values()].sort((a, b) => (a.zipPath < b.zipPath ? -1 : a.zipPath > b.zipPath ? 1 : 0));
}

// =============================================================================
// INCLUDE VALIDATION
// =============================================================================

/**
 * One `appManifest.include` entry as the packer reads it, and what is wrong with it.
 *
 * Normalization and validation travel together on purpose. They were split once -- preflight
 * repeated the normalization and left the validation behind -- and the result ACCEPTED an entry
 * the pack refuses: an entry of a single backslash normalizes to nothing, so both of preflight's
 * checks then asked about the workspace root itself and passed. A preflight that approves what the
 * deploy will reject is worse than one that is merely strict.
 *
 * @param item - The entry exactly as the manifest spells it.
 * @returns The normalized entry, and `problem` naming why it is unusable, or null when it is fine.
 */
function readIncludeEntry(item: string): { entry: string; problem: string | null } {
	const entry = item.replace(/[\\]/g, '/').replace(/[/]+$/, '');
	if (!entry) {
		return { entry, problem: 'appManifest.include contains an empty entry.' };
	}
	// workspace-relative means RELATIVE — no absolute paths, no drive letters, and no `..` escapes
	const parts = entry.split('/');
	if (entry.startsWith('/') || entry.includes(':') || parts.includes('..') || parts.includes('.')) {
		return {
			entry,
			problem: `appManifest.include entry "${item}" must be a plain workspace-relative path (no absolute paths, drive letters, "." or "..").`,
		};
	}
	// An interior `//` is not a segment: the filesystem reads `apps//clock` as `apps/clock`, and
	// so does the deploy, but the pack used the entry's own TEXT as the zip name, so the zip
	// carried `apps//clock/...` and verify -- comparing the clean path -- reported the asset
	// missing from an app that deploys correctly. Dropped here, AFTER the checks above, so a
	// leading slash is still refused as the absolute path it is rather than filtered away.
	return { entry: parts.filter(Boolean).join('/'), problem: null };
}

/**
 * Reads and validates the app's `appManifest.include` list.
 *
 * Entries are WORKSPACE-RELATIVE POSIX paths (files or directories),
 * packed verbatim at those paths — no resolution against the app folder,
 * no `..` walking: the zip packs exactly what the user wrote. Every
 * entry must exist; a typo fails the deploy loudly rather than shipping
 * a zip the server build cannot compile.
 *
 * @param appFolder - The app's folder (absolute path).
 * @param workspaceRoot - The workspace folder the zip is rooted at.
 * @param onProgress - Optional per-entry narration.
 * @returns Normalized include entries ([] when none are declared).
 * @throws Error on a malformed or missing entry.
 */
export function readIncludeEntries(appFolder: string, workspaceRoot: string, onProgress?: PackProgress): string[] {
	// step: read the CURRENT package.json — the include list must reflect
	// what is on disk at pack time, not a cached scan
	let pkg: { appManifest?: { include?: unknown } };
	try {
		pkg = JSON.parse(fs.readFileSync(path.join(appFolder, 'package.json'), 'utf8'));
	} catch (err) {
		throw new Error(`Could not read the app's package.json: ${err instanceof Error ? err.message : String(err)}`);
	}
	const raw = pkg.appManifest?.include;
	if (raw === undefined) return [];
	if (!Array.isArray(raw) || raw.some((e) => typeof e !== 'string')) {
		throw new Error('appManifest.include must be an array of workspace-relative path strings.');
	}

	const entries: string[] = [];
	for (const item of raw as string[]) {
		// step: normalized and validated by the one reader preflight uses too
		const { entry, problem } = readIncludeEntry(item);
		if (problem !== null) {
			throw new Error(problem);
		}
		const abs = path.join(workspaceRoot, entry);
		if (!fs.existsSync(abs)) {
			onProgress?.(`check include "${entry}" — FAILED: does not exist in the workspace`);
			throw new Error(`appManifest.include entry "${entry}" does not exist in the workspace.`);
		}
		// step: containment (SECURITY) — the entry TEXT says nothing about where it LEADS. It has
		// already been checked for absolute paths, drive letters and `..`, and a plain relative
		// path that passes all three can still be a link, or sit under one, whose real
		// destination is outside the workspace. An include is packed from its named root instead
		// of being walked into from inside the app, so the walk's own containment check is never
		// asked about it. Refused loudly rather than skipped, so `verify` reports an app that is
		// not ready to deploy instead of quietly packing less than the manifest asked for. The
		// Python client refuses the same entry with the same words.
		if (!contained(realRoot(workspaceRoot), abs)) {
			onProgress?.(`check include "${entry}" — FAILED: leads outside the workspace`);
			// Word for word what the Python client raises: one file, two clients, one answer
			throw new Error(`appManifest.include entry "${entry}" leads outside the workspace. An include may only carry files that live in the workspace, and this one resolves elsewhere.`);
		}
		onProgress?.(`check include "${entry}" — OK (${fs.statSync(abs).isDirectory() ? 'directory' : 'file'})`);
		entries.push(entry);
	}
	return entries;
}

// =============================================================================
// PACK
// =============================================================================

/**
 * The first packed `.npmrc` holding a registry credential; only the
 * `.npmrc` files are read.
 *
 * @param files - The selected files.
 * @returns The file, or undefined when no `.npmrc` holds one.
 */
function findTokenNpmrc(files: PackedFile[]): PackedFile | undefined {
	return files.find((file) => isNpmrcFile(file.zipPath) && npmrcHoldsToken(fs.readFileSync(file.absPath)));
}

/**
 * Packs an app's source into the deploy zip, exactly as the App Builder
 * does: workspace-rooted layout, `appManifest.include` honored, gitignore
 * + baseline filtering, both size caps enforced.
 *
 * @param workspaceRoot - Absolute path of the workspace the zip is rooted
 *   at (the directory `include` entries are relative to).
 * @param appRoot - The app folder: absolute, or relative to workspaceRoot.
 *   Must be inside the workspace.
 * @param onProgress - Optional per-step narration (include checks, per-file
 *   adds, totals) for hosts that surface pack progress.
 * @returns The zip bytes plus the metadata and a pack report.
 * @throws Error on a missing folder, an invalid include entry, a `.env`
 *   file or a credential-bearing `.npmrc` in the packed tree, more files
 *   than the server takes, or a breached size cap.
 */
export function packAppSource(workspaceRoot: string, appRoot: string, onProgress?: PackProgress): PackedApp {
	const { wsAbs, appAbs, appRootRel } = resolveAppRoot(workspaceRoot, appRoot);

	// step: select the files — the app folder plus its declared includes
	const includes = readIncludeEntries(appAbs, wsAbs, onProgress);
	const leftOut: string[] = [];
	const files = collectPackedFiles(wsAbs, [appRootRel, ...includes], leftOut);
	// A path that resolves outside the workspace is not packed, and the pack still succeeds -- so
	// it is SAID, once per path. Silence here means an app that used to carry a linked folder now
	// ships without it, verify says ready, and the first sign is a server build failing on files
	// nobody mentioned. The same words as the Python client's progress line.
	for (const rel of leftOut) {
		onProgress?.(`left out "${rel}" - it resolves outside the workspace`);
	}
	if (files.length === 0) {
		throw new Error(`Nothing to pack under "${appRootRel}" — is the folder empty or fully ignored?`);
	}

	// step: refuse a .env file before a byte is read — the server refuses
	// the same upload, and its source tree is readable by store reviewers
	const envFile = files.find((file) => isEnvFile(file.zipPath));
	if (envFile) {
		onProgress?.(`pack ABORTED — ${envFile.zipPath} is a .env file`);
		throw new Error(envFileRefusal(envFile.zipPath));
	}
	// step: refuse an .npmrc holding a registry credential: only the
	// .npmrc files are read here, and the server reads the same bytes again
	const tokenFile = findTokenNpmrc(files);
	if (tokenFile) {
		onProgress?.(`pack ABORTED — ${tokenFile.zipPath} holds a registry credential`);
		throw new Error(npmrcTokenRefusal(tokenFile.zipPath));
	}
	// step: refuse more files than the deploy door takes before a byte is read or uploaded
	if (files.length > MAX_PACK_FILES) {
		onProgress?.(`pack ABORTED — ${files.length} files exceed the ${MAX_PACK_FILES} the server takes`);
		throw new Error(tooManyFilesRefusal(files.length));
	}
	onProgress?.(`packing ${files.length} files (appRoot=${appRootRel || '.'}${includes.length ? `, include=${includes.join(',')}` : ''})`);

	// step: build the zip in memory, enforcing the uncompressed cap as we go
	const zip = new AdmZip();
	let uncompressedBytes = 0;
	for (const file of files) {
		const bytes = fs.readFileSync(file.absPath);
		uncompressedBytes += bytes.byteLength;
		if (uncompressedBytes > MAX_PACK_BYTES) {
			onProgress?.(`pack ABORTED — source exceeds ${Math.floor(MAX_PACK_BYTES / (1024 * 1024))} MB`);
			throw new Error(`Pack exceeds ${Math.floor(MAX_PACK_BYTES / (1024 * 1024))}MB uncompressed — narrow appManifest.include or add ignores.`);
		}
		zip.addFile(file.zipPath, bytes);
		onProgress?.(`+ ${file.zipPath} (${bytes.byteLength} bytes)`);
	}
	const buffer = zip.toBuffer();
	if (buffer.byteLength > MAX_ZIP_BYTES) {
		onProgress?.(`pack ABORTED — ${Math.round(buffer.byteLength / (1024 * 1024))} MB zipped exceeds the ${Math.floor(MAX_ZIP_BYTES / (1024 * 1024))} MB upload cap`);
		throw new Error(`Zip exceeds ${Math.floor(MAX_ZIP_BYTES / (1024 * 1024))}MB — the server refuses larger uploads; narrow appManifest.include or add ignores.`);
	}
	onProgress?.(`pack complete — ${files.length} files, ${uncompressedBytes} bytes source, ${buffer.byteLength} bytes zipped`);

	return {
		data: new Uint8Array(buffer),
		appRoot: appRootRel,
		fileCount: files.length,
		uncompressedBytes,
		zippedBytes: buffer.byteLength,
	};
}

// =============================================================================
// VERIFY
// =============================================================================

/** One verification check's outcome. */
export interface AppVerifyCheck {
	/** Stable check id (e.g. 'manifest', 'id', 'include', 'pack-size'). */
	id: string;
	/** Whether the check passed. */
	ok: boolean;
	/** Human-readable outcome, actionable on failure. */
	note: string;
}

/** The result of {@link verifyAppSource}. */
export interface AppVerifyReport {
	/** True when every check passed. */
	ok: boolean;
	/** Every check that ran, in order. */
	checks: AppVerifyCheck[];
	/** Files the pack would carry (0 when selection failed). */
	fileCount: number;
	/** Uncompressed bytes the pack would carry. */
	uncompressedBytes: number;
}

/** App slug grammar: a dot-free address segment starting with a letter (the App Builder's rule). */
const APP_SLUG_RE = /^[a-zA-Z][a-zA-Z0-9_-]*$/;

/**
 * The appManifest fields the deploy door holds to the types `AppManifestEntry`
 * declares (`MANIFEST_ENTRY_FIELDS` in ai/account/app_deploy.py), each with
 * that type; `configuration` is read from `contributes.configuration` when the
 * manifest has that block.
 */
const MANIFEST_ENTRY_TYPES: ReadonlyArray<[string, 'string' | 'strings' | 'boolean' | 'object']> = [
	['name', 'string'],
	['description', 'string'],
	['icon', 'string'],
	['readme', 'string'],
	['categories', 'strings'],
	['shells', 'strings'],
	['mode', 'string'],
	['requiredPermissions', 'strings'],
	['authenticated', 'boolean'],
	['public', 'boolean'],
	['configuration', 'object'],
];

/** The monetization models a manifest may declare in `mode` (left out = free). */
const APP_MODES = ['free', 'paywall', 'subscription'];

/** The deploy door's refusal of a runnable pipe without its format marker. */
const FORMAT_MARKER_MISSING = 'This pipeline was saved without its format marker: add "schema": 2 to the pipeline';

/**
 * Why the deploy door would refuse an appManifest's listing fields: one line
 * per field, naming it. The door's own rule (`manifest_errors` in
 * ai/account/app_deploy.py): each field is held strictly to its declared type
 * (a list of strings is a JSON list of strings, a flag is `true` or `false`),
 * and `mode` is one of the known models. A field set to `null` counts as left
 * out. The messages are the door's (pydantic's) words, so both clients and
 * the server name a field the same way.
 *
 * @param manifest - The appManifest block from the app's package.json.
 * @returns `appManifest.<field>: <what is wrong>` for each field that does
 *   not fit; empty when the door would take the manifest.
 */
function manifestFieldErrors(manifest: Record<string, unknown>): string[] {
	// step: the entry's fields as the manifest gives them, a null left out,
	// each with the manifest path it came from
	const entry: Array<[string, unknown, string]> = [];
	for (const [field] of MANIFEST_ENTRY_TYPES) {
		const value = manifest[field];
		if (value !== null && value !== undefined) entry.push([field, value, field]);
	}

	// step: with a contributes block the settings come from it alone, as the door reads them
	const contributes = manifest.contributes;
	if (typeof contributes === 'object' && contributes !== null && !Array.isArray(contributes)) {
		const index = entry.findIndex(([field]) => field === 'configuration');
		if (index >= 0) entry.splice(index, 1);
		const configuration = (contributes as Record<string, unknown>).configuration;
		if (configuration !== null && configuration !== undefined) entry.push(['configuration', configuration, 'contributes.configuration']);
	}

	// step: the declared types, strictly, each failing field (or list item) named by its manifest path
	const errors: string[] = [];
	const isObject = (value: unknown): boolean => typeof value === 'object' && value !== null && !Array.isArray(value);
	for (const [field, value, where] of entry) {
		const type = MANIFEST_ENTRY_TYPES.find(([name]) => name === field)?.[1];
		if (type === 'string' && typeof value !== 'string') errors.push(`appManifest.${where}: Input should be a valid string`);
		else if (type === 'boolean' && typeof value !== 'boolean') errors.push(`appManifest.${where}: Input should be a valid boolean`);
		else if (type === 'object' && !isObject(value)) errors.push(`appManifest.${where}: Input should be a valid dictionary`);
		else if (type === 'strings' && !Array.isArray(value)) errors.push(`appManifest.${where}: Input should be a valid list`);
		else if (type === 'strings') {
			(value as unknown[]).forEach((item, i) => {
				if (typeof item !== 'string') errors.push(`appManifest.${where}.${i}: Input should be a valid string`);
			});
		}
	}

	// step: the monetization model, one of the known ones
	const mode = manifest.mode;
	if (typeof mode === 'string' && !APP_MODES.includes(mode)) {
		errors.push(`appManifest.mode: must be one of ${APP_MODES.join(', ')} (or left out), not '${mode}'`);
	}
	return errors;
}

/** One of the three number names Python's `json.loads` reads and `JSON.parse` does not: `NaN`, `Infinity`, `-Infinity` (sticky). */
const SERVER_NON_FINITE = /NaN|-?Infinity/y;

/**
 * A `.pipe` file's text as `JSON.parse` must see it to answer the way the
 * server's `json.loads` does. `json.loads` reads `NaN`, `Infinity` and
 * `-Infinity`; `JSON.parse` throws on them, which would pass over a file the
 * server lists as a pipe and judges by its marker.
 *
 * Each of the three outside a string is written as `null` here: none of them
 * is a `project_id` (a string), a pipeline (an object) or the marker (a
 * finite number), so `null` gives each of those checks the answer the server
 * gives. Every other number is left as written: both readers parse a number
 * to the same double, so `2`, `2.0` and `2e0` are the marker to both, and
 * `2.5` or `1e400` (an infinity to both) is not. One whole value is swapped
 * for another, so text that is no JSON stays no JSON, and an ordinary note is
 * still passed over.
 *
 * @param text - The file's text, without a byte-order mark.
 * @returns The text with every `NaN` and infinity outside a string replaced by `null`.
 */
function asServerJson(text: string): string {
	const parts: string[] = [];
	let kept = 0;
	let inString = false;
	for (let i = 0; i < text.length; i++) {
		const ch = text[i];
		// step: string contents are never touched (an escaped character is skipped with its backslash)
		if (inString) {
			if (ch === '\\') i += 1;
			else if (ch === '"') inString = false;
			continue;
		}
		if (ch === '"') {
			inString = true;
			continue;
		}
		// step: one of the three names can only start at a sign or at the N or I (no number holds either letter)
		if (ch !== '-' && ch !== 'N' && ch !== 'I') continue;
		SERVER_NON_FINITE.lastIndex = i;
		const match = SERVER_NON_FINITE.exec(text);
		if (!match) continue;
		// step: the whole name becomes null, and the scan resumes after it
		parts.push(text.slice(kept, i), 'null');
		kept = i + match[0].length;
		i = kept - 1;
	}
	parts.push(text.slice(kept));
	return parts.join('');
}

/**
 * Whether a `schema` value is the format marker, as the server judges it
 * (`is_format_marker` in ai/modules/task/pipeline.py). `2` and `2.0` are one
 * JSON number (`JSON.parse` reads both as 2), so both are the marker; a later
 * format raises the number. A fraction, a number below 2, an infinity (an
 * integer literal too large for a double reads as one), a boolean, a string
 * and null are not.
 *
 * @param marker - The root `schema` member as `JSON.parse` read it, or undefined when there is none.
 * @returns True when the value is the marker.
 */
function isFormatMarker(marker: unknown): boolean {
	// The marker rule, in one place: a number with an integer value, at least 2
	return typeof marker === 'number' && Number.isFinite(marker) && Number.isInteger(marker) && marker >= PIPELINE_FORMAT_SCHEMA;
}

/**
 * The first packed runnable pipe without its format marker, as the deploy
 * door refuses it: the door lists every `*.pipe` entry that parses to a
 * pipeline naming a `project_id` (wrapped in `{"pipeline": ...}` or flat) and
 * refuses the version when one lacks the root `schema` marker, a number with
 * an integer value of at least {@link PIPELINE_FORMAT_SCHEMA}
 * (`unmarked_pipe` in ai/account/app_deploy.py).
 * A `.pipe` that is not such a pipeline is passed over, as there.
 *
 * @param files - The packed files.
 * @returns `"<zip path>: <the refusal>"`, or undefined.
 */
function unmarkedPipe(files: PackedFile[]): string | undefined {
	for (const file of files) {
		// step: the pipeline files, by name
		if (!file.zipPath.toLowerCase().endsWith('.pipe')) continue;
		// step: a runnable pipe is a JSON pipeline naming its project id
		let parsed: unknown;
		try {
			const text = fs.readFileSync(file.absPath, 'utf8');
			// A byte-order mark is no JSON; the server's reader skips one
			parsed = JSON.parse(asServerJson(text.charCodeAt(0) === 0xfeff ? text.slice(1) : text));
		} catch {
			continue;
		}
		const root = typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : undefined;
		const pipeline = root && 'pipeline' in root ? root.pipeline : root;
		if (typeof pipeline !== 'object' || pipeline === null || Array.isArray(pipeline)) continue;
		const projectId = (pipeline as Record<string, unknown>).project_id;
		if (typeof projectId !== 'string' || !projectId) continue;
		// step: the marker is judged as the server judges it
		if (!isFormatMarker((pipeline as Record<string, unknown>).schema)) return `${file.zipPath}: ${FORMAT_MARKER_MISSING}`;
	}
	return undefined;
}

/**
 * Whether the pack would carry a file: the question verify and preflight both ask of a declared asset.
 *
 * The selection is taken once, on the first question, from the PACK'S OWN roots: the app folder
 * and the manifest's `include` entries. The app folder alone is not enough, because a named root
 * WINS over a rule that would exclude it (`collectPackedFiles`), so an asset inside an ignored
 * folder that an include entry names IS packed. A broken include entry makes the whole selection
 * throw; the answer is then undefined, so the asset checks stay SILENT about selection instead of
 * failing an app over files they could not see.
 *
 * @returns A function of an absolute path: true or false, or undefined when the selection cannot be taken.
 */
function packSelection(wsAbs: string, appAbs: string, appRootRel: string): (absPath: string) => boolean | undefined {
	let packed: Set<string> | null | undefined;
	return (absPath: string): boolean | undefined => {
		if (packed === undefined) {
			try {
				const roots = [appRootRel, ...readIncludeEntries(appAbs, wsAbs)];
				packed = new Set(collectPackedFiles(wsAbs, roots).map((file) => file.zipPath));
			} catch {
				packed = null;
			}
		}
		return packed === null ? undefined : packed.has(path.relative(wsAbs, absPath).split(path.sep).join('/'));
	};
}

/**
 * Pre-checks everything an app deploy needs, WITHOUT deploying — the
 * standalone dry run behind `deploy.verifyApp()`. Purely local: manifest
 * shape, id grammar, the listing fields' types and `mode`, declared assets,
 * include entries, and a pack dry run against the deploy door's caps (bytes,
 * files, names), the `.env` refusal, and the format marker of every runnable
 * pipe. What only the server knows (the organization's developer id, the
 * build, store review) is not checked here.
 *
 * @param workspaceRoot - Absolute path of the workspace the zip would be
 *   rooted at.
 * @param appRoot - The app folder: absolute, or relative to workspaceRoot.
 * @returns The structured report; never throws for check failures (only
 *   for a workspace/app path that cannot be resolved at all).
 */
export function verifyAppSource(workspaceRoot: string, appRoot: string): AppVerifyReport {
	const checks: AppVerifyCheck[] = [];
	const add = (id: string, ok: boolean, note: string): void => {
		checks.push({ id, ok, note });
	};
	const { wsAbs, appAbs, appRootRel } = resolveAppRoot(workspaceRoot, appRoot);

	// The files the pack would carry, taken once, and only when an asset is actually declared (packSelection).
	const packCarries = packSelection(wsAbs, appAbs, appRootRel);
	const packZipPath = (root: string, absPath: string): string => path.relative(root, absPath).split(path.sep).join('/');

	// step: manifest readable + shaped
	let manifest: Record<string, unknown> | undefined;
	try {
		const packagePath = path.join(appAbs, 'package.json');
		const pkg = JSON.parse(fs.readFileSync(packagePath, 'utf8')) as { appManifest?: Record<string, unknown> };
		manifest = pkg.appManifest;
		// The deploy door reads no more of package.json than its cap
		if (fs.statSync(packagePath).size > MAX_MANIFEST_BYTES) add('package-json', false, `package.json exceeds the ${MAX_MANIFEST_BYTES}-byte manifest cap`);
		else add('package-json', true, 'package.json parses');
	} catch (err) {
		add('package-json', false, `package.json unreadable: ${err instanceof Error ? err.message : String(err)}`);
	}
	if (manifest === undefined) {
		add('manifest', false, 'package.json has no appManifest block');
	} else {
		add('manifest', true, 'appManifest present');

		// step: identity — id grammar and name
		const id = typeof manifest.id === 'string' ? manifest.id : '';
		const slug = appSlugOf(id);
		if (!id) {
			add('id', false, 'appManifest.id is missing');
		} else if (!APP_SLUG_RE.test(slug)) {
			add('id', false, `appManifest.id "${id}" is not an app slug (a letter, then letters, digits, _ or -)`);
		} else {
			add('id', true, slug !== id ? `id "${id}" is read as the slug "${slug}": the prefix is ignored, the deploying organization's developer id is attached at deploy` : `slug "${slug}" is well-formed; the registry name is <developerId>.<slug> once deployed`);
		}
		const name = typeof manifest.name === 'string' ? manifest.name.trim() : '';
		add('name', name.length > 0, name ? `display name "${name}"` : 'appManifest.name is missing or empty');

		// step: the listing fields the deploy door holds to their declared types
		const problems = manifestFieldErrors(manifest);
		add('manifest-fields', problems.length === 0, problems.length > 0 ? problems.join('; ') : 'listing fields have the types the server stores');

		// step: a declared asset must be a FILE INSIDE the app folder (app-folder-relative
		// paths) that the PACK WILL CARRY; existence alone passed a path the pack leaves behind
		for (const key of ['icon', 'readme'] as const) {
			const declared = typeof manifest[key] === 'string' ? (manifest[key] as string) : '';
			if (!declared) {
				add(key, true, `no ${key} declared (optional; the store listing benefits from one)`);
			} else {
				const asset = appAssetFile(appAbs, declared);
				if (asset.path === undefined) {
					add(key, false, `${key} "${declared}" ${asset.why}`);
				} else {
					const zipPath = packZipPath(wsAbs, asset.path);
					const selected = packCarries(asset.path);
					// `false` is the only answer that refuses. `undefined` means the selection could
					// not be taken at all, and a check that cannot see the pack's files must not fail
					// an app over what it did not see.
					add(
						key,
						selected !== false,
						selected === false
							? `${key} "${declared}" exists but the pack leaves it out, so the app would deploy ` +
								`without it: nothing the pack carries is named "${zipPath}"`
							: `${key} "${declared}" exists`
					);
				}
			}
		}
	}

	// step: include entries + the layout rule
	let includes: string[] = [];
	try {
		includes = readIncludeEntries(appAbs, wsAbs);
		add('include', true, includes.length ? `${includes.length} include entr${includes.length === 1 ? 'y' : 'ies'} valid` : 'no include entries');
	} catch (err) {
		add('include', false, err instanceof Error ? err.message : String(err));
	}
	if (appRootRel === '' && includes.length > 0) {
		add('include-layout', false, 'appManifest.include needs the app inside a larger workspace — the workspace folder IS the app folder here');
	}

	// step: pack dry run — selection + uncompressed size vs the caps (the
	// zipped cap is only measurable at real pack time)
	let fileCount = 0;
	let uncompressedBytes = 0;
	try {
		const leftOut: string[] = [];
		const files = collectPackedFiles(wsAbs, [appRootRel, ...includes], leftOut);
		// Reported, and NOT a failure: the app is still deployable, it just carries less than the
		// folder suggests. A verify check is pass-or-fail in both SDKs, so a passing check carries
		// the note -- failing it would refuse an app that deploys. Same words as the Python client.
		if (leftOut.length > 0) {
			add('left-out', true, `${leftOut.length} path(s) left out because they resolve outside the workspace: ${leftOut.join(', ')}`);
		}
		fileCount = files.length;
		for (const file of files) {
			uncompressedBytes += fs.statSync(file.absPath).size;
		}
		const envFile = files.find((file) => isEnvFile(file.zipPath));
		const tokenFile = envFile ? undefined : findTokenNpmrc(files);
		if (envFile) {
			add('env-files', false, envFileRefusal(envFile.zipPath));
		} else if (tokenFile) {
			add('env-files', false, npmrcTokenRefusal(tokenFile.zipPath));
		}
		// step: a runnable pipe without its format marker refuses the whole version at the door.
		// A selection already over a cap is refused below on its size alone, so its pipes are
		// not read: the scan loads each one whole, and one of them may be the oversized file.
		const overCaps = fileCount > MAX_PACK_FILES || uncompressedBytes > MAX_PACK_BYTES;
		const unmarked = overCaps ? undefined : unmarkedPipe(files);
		if (unmarked) add('pipes', false, unmarked);
		// The deploy door refuses an entry name holding ':' before anything is stored
		const colonName = files.find((file) => file.zipPath.includes(':'))?.zipPath;
		if (fileCount === 0) {
			add('pack', false, `nothing to pack under "${appRootRel || '.'}" — empty or fully ignored`);
		} else if (colonName) {
			add('pack', false, `${colonName}: a file name may not contain ':'`);
		} else if (fileCount > MAX_PACK_FILES) {
			add('pack', false, tooManyFilesRefusal(fileCount));
		} else if (uncompressedBytes > MAX_PACK_BYTES) {
			add('pack', false, `source is ${Math.round(uncompressedBytes / (1024 * 1024))} MB uncompressed — over the ${Math.floor(MAX_PACK_BYTES / (1024 * 1024))} MB cap; narrow appManifest.include or add ignores`);
		} else {
			add('pack', true, `${fileCount} files, ${uncompressedBytes} bytes uncompressed (zip cap ${Math.floor(MAX_ZIP_BYTES / (1024 * 1024))} MB checked at pack time)`);
		}
	} catch (err) {
		add('pack', false, err instanceof Error ? err.message : String(err));
	}

	return { ok: checks.every((c) => c.ok), checks, fileCount, uncompressedBytes };
}

// =============================================================================
// PREFLIGHT (tiered readiness — the App Builder's PACKAGE/STORE boxes)
// =============================================================================

/** One tiered readiness row. */
export interface AppPreflightCheck {
	/** Stable check id (e.g. 'appid', 'icon', 'desc'). */
	id: string;
	/** 'fail' blocks the tier; 'warn' is advisory. */
	state: 'pass' | 'warn' | 'fail';
	/** Short human label. */
	label: string;
	/** Actionable detail. */
	note?: string;
	/** 'package' = the complete-and-buildable bar (all green means a
	    personal @me/@team publish just works); 'store' = the ADDITIONAL
	    public-submission bar. */
	tier?: 'package' | 'store';
}

/**
 * Tiered, client-side readiness checks over an app's manifest — no server
 * round-trip. The PACKAGE tier is the personal-publish bar; the STORE tier
 * adds what a public store submission needs. Complements
 * {@link verifyAppSource}, which dry-runs the deploy pack itself.
 *
 * @param appFolder - The app's folder (absolute path).
 * @param workspaceRoot - The workspace `appManifest.include` entries
 *   resolve against; absent = every declared include reports missing.
 * @returns The rows, package tier first.
 */
export async function preflightApp(appFolder: string, workspaceRoot?: string): Promise<AppPreflightCheck[]> {
	const scanned = await probeAppFolder(appFolder);
	const checks: AppPreflightCheck[] = [];
	if (!scanned) {
		checks.push({ id: 'manifest', state: 'fail', label: 'App manifest', note: 'No package.json appManifest found for this app.', tier: 'package' });
		return checks;
	}
	const listing = readAppListing(scanned.folder);
	// A declared asset counts only as a file inside the app folder that the pack carries: the
	// same rules as verify, from the same place, so the two never disagree about the same manifest
	// (appAssetFile, packSelection). Without a workspace the selection cannot be taken.
	let packCarries: (absPath: string) => boolean | undefined = () => undefined;
	if (workspaceRoot) {
		try {
			const { wsAbs, appAbs, appRootRel } = resolveAppRoot(workspaceRoot, scanned.folder);
			packCarries = packSelection(wsAbs, appAbs, appRootRel);
		} catch {
			// An app folder outside the workspace: no selection to ask
		}
	}
	const assetOf = (rel: string): { path?: string; why?: string } => {
		const asset = appAssetFile(scanned.folder, rel);
		if (asset.path !== undefined && packCarries(asset.path) === false) return { why: 'exists but the pack leaves it out, so the app would deploy without it' };
		return asset;
	};

	// ── package tier — the personal-publish bar ──────────
	checks.push(APP_SLUG_RE.test(scanned.id) ? { id: 'appid', state: 'pass', label: 'App id', note: scanned.id, tier: 'package' } : { id: 'appid', state: 'fail', label: 'App id', note: `"${scanned.id}" must be a slug (a letter, then letters, digits, _ or -); the deploying organization adds its developer id.`, tier: 'package' });
	checks.push(scanned.name ? { id: 'name', state: 'pass', label: 'Display name', note: scanned.name, tier: 'package' } : { id: 'name', state: 'fail', label: 'Display name', note: 'appManifest.name is required.', tier: 'package' });
	// Icon/readme: a DECLARED path that does not resolve is a fail (the
	// manifest lies); undeclared is only a warn.
	if (listing.icon) {
		const icon = assetOf(listing.icon);
		checks.push(icon.path ? { id: 'icon', state: 'pass', label: 'Icon', note: listing.icon, tier: 'package' } : { id: 'icon', state: 'fail', label: 'Icon', note: `${listing.icon} ${icon.why}.`, tier: 'package' });
	} else {
		checks.push({ id: 'icon', state: 'warn', label: 'Icon', note: 'No icon declared, so tiles show a generic glyph.', tier: 'package' });
	}
	if (listing.readme) {
		const readme = assetOf(listing.readme);
		checks.push(readme.path ? { id: 'readme', state: 'pass', label: 'README', note: listing.readme, tier: 'package' } : { id: 'readme', state: 'fail', label: 'README', note: `${listing.readme} ${readme.why}.`, tier: 'package' });
	} else {
		checks.push({ id: 'readme', state: 'warn', label: 'README', note: 'No README declared. Recommended so users know what the app does.', tier: 'package' });
	}
	// Include paths are WORKSPACE-relative; a missing one fails the deploy
	// pack, so it fails here first, by name.
	const includeEntries = listing.include ?? [];
	if (includeEntries.length > 0) {
		// Read by the SAME function the pack reads them with, so the two cannot drift: it
		// normalizes separators and validates in one step. Checking only existence here had the App
		// Builder report "2 paths resolve" for an entry that verify and pack both refuse, and
		// repeating only the normalization made it pass an entry they reject as unusable. Confident
		// and wrong in the direction of go-ahead is the worst shape a preflight can take.
		const containRoot = workspaceRoot ? realRoot(workspaceRoot) : null;
		const read = includeEntries.map((item) => ({ item, ...readIncludeEntry(item) }));
		const unusable = read.filter((r) => r.problem !== null);
		const missing = read
			.filter((r) => r.problem === null)
			.filter((r) => !workspaceRoot || !fs.existsSync(path.join(workspaceRoot, ...r.entry.split('/'))))
			.map((r) => r.item);
		const outside =
			containRoot === null
				? []
				: read
						.filter((r) => r.problem === null && !missing.includes(r.item))
						.filter((r) => !contained(containRoot, path.join(workspaceRoot as string, ...r.entry.split('/'))))
						.map((r) => r.item);
		const note = unusable.length > 0 ? (unusable[0].problem as string) : missing.length > 0 ? `Missing in the workspace: ${missing.join(', ')}` : `Leads outside the workspace: ${outside.join(', ')}`;
		checks.push(unusable.length === 0 && missing.length === 0 && outside.length === 0 ? { id: 'include', state: 'pass', label: 'Include paths', note: `${includeEntries.length} path${includeEntries.length === 1 ? '' : 's'} resolve`, tier: 'package' } : { id: 'include', state: 'fail', label: 'Include paths', note, tier: 'package' });
	}
	// The typecheck waiver is always VISIBLE, never silent — a deploy that
	// skips verification should read as a choice.
	if (listing.typecheck === false) {
		checks.push({ id: 'typecheck', state: 'warn', label: 'Strict type checking', note: 'Off, so the server builds without verifying types.', tier: 'package' });
	}

	// ── store tier — the additional public-submission bar ─
	checks.push(scanned.description ? { id: 'desc', state: 'pass', label: 'Description', tier: 'store' } : { id: 'desc', state: 'fail', label: 'Description', note: 'A store listing needs a description.', tier: 'store' });
	if (listing.mode !== 'free') {
		checks.push(listing.plans.length > 0 ? { id: 'pricing', state: 'pass', label: 'Pricing plans', note: `${listing.plans.length} plan${listing.plans.length === 1 ? '' : 's'}`, tier: 'store' } : { id: 'pricing', state: 'fail', label: 'Pricing plans', note: `Mode "${listing.mode}" needs at least one plan.`, tier: 'store' });
	}
	// No dist/ check: deployment packs SOURCE (the baseline excludes dist/
	// unconditionally) and the server builds the client bundle itself, so a
	// local build is never read or uploaded.
	return checks;
}

// =============================================================================
// CREATE (scaffold a new app)
// =============================================================================

/** Options for {@link createAppWorkspace}. */
export interface CreateAppOptions {
	/** Template to render (default 'Blank'). */
	template?: TemplateName;
	/** Display name (default: the slug, title-cased). */
	displayName?: string;
	/** Frame options — chrome regions of the generated app. */
	sidebar?: boolean;
	statusFooter?: boolean;
	docTabs?: boolean;
	/** HTTP(S) base of the development server: the preview URL's origin,
	    and where the server-matched shell + client packages vendor from.
	    Omitted/unreachable = the scaffold still succeeds and the pins link
	    on the next connected open. */
	serverBaseUrl?: string;
	/** Vendor the platform packages from `serverBaseUrl` (default true).
	    False for hosts that run their own (memoized) vendor pass. */
	vendor?: boolean;
	/** Run `pnpm install` at the workspace root (default true); skipped, with
	    the step that fixes it named, while a platform tarball the app depends
	    on is not vendored. */
	install?: boolean;
	/** Per-step narration. */
	onProgress?: PackProgress;
}

/** The result of {@link createAppWorkspace}. */
export interface CreatedApp {
	/** The app id: the slug the manifest carries (the registry name is composed at deploy). */
	appId: string;
	/** Workspace-relative POSIX path of the created folder. */
	folder: string;
	/** Project-relative paths of the files written. */
	files: string[];
	/** Which server-matched packages were vendored this pass. */
	vendored: { shell: boolean; client: boolean };
	/** Whether the workspace `pnpm install` ran and succeeded. */
	installed: boolean;
}

/** Slug grammar: the name part of the app id. */
const SLUG_RE = /^[a-z][a-zA-Z0-9_-]*$/;
/**
 * Scaffolds a new app — the ONE scaffold behind the App Builder's New App
 * wizard, `rocketride app create`, and `client.deploy.createApp()`. Writes
 * the app under `./apps/<slug>-ui`, stamps its working-copy projectId, ensures
 * the pnpm workspace file, dependency wiring, and ignore hygiene, vendors
 * the server-matched platform packages when a server is given, and
 * installs. Everything after the scaffold (editing, verify, deploy) is the
 * normal app lifecycle.
 *
 * @param workspaceRoot - The workspace folder that owns ./apps.
 * @param slug - The app-name slug (lowercase; digits/-/_ after the first).
 * @param options - See {@link CreateAppOptions}.
 * @returns The created app's identity and a report of what ran.
 * @throws Error on an invalid slug/developer id or an existing folder.
 */
export async function createAppWorkspace(workspaceRoot: string, slug: string, options: CreateAppOptions = {}): Promise<CreatedApp> {
	const progress = options.onProgress ?? ((): void => undefined);
	const wsAbs = path.resolve(workspaceRoot);

	// step: identity — validate both id halves before touching disk
	if (!SLUG_RE.test(slug)) {
		throw new Error(`App slug "${slug}" is invalid — lowercase letter first, then letters/digits/-/_.`);
	}
	// The files carry the SLUG only: the organization that deploys the app
	// attaches its developer id, so the same source deploys under any org.
	const appId = slug;
	const template = options.template ?? 'Blank';
	if (!TEMPLATE_NAMES.includes(template)) {
		throw new Error(`Unknown template "${template}" — available: ${TEMPLATE_NAMES.join(', ')}.`);
	}

	// step: destination — ./apps/<slug>-ui (the workspace convention every
	// app UI follows), never over an existing folder
	const folderRel = `apps/${slug}-ui`;
	const folderAbs = path.join(wsAbs, 'apps', `${slug}-ui`);
	if (fs.existsSync(folderAbs)) {
		throw new Error(`"${folderRel}" already exists — pick another slug or remove the folder.`);
	}

	// step: render the canonical templates (identical to the wizard's)
	const displayName = options.displayName ?? slug.replace(/[-_]+/g, ' ').replace(/\b[a-z]/g, (c) => c.toUpperCase());
	// Deterministic dev port per slug so repeated scaffolds of one app keep
	// their launch config stable without colliding across apps.
	let hash = 0;
	for (const ch of slug) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
	const port = 3700 + (hash % 300);
	const base = options.serverBaseUrl?.replace(/\/+$/, '') || 'http://localhost:5565';
	const files = renderTemplate(
		template,
		{
			appId,
			appName: displayName,
			moduleId: appId.replace(/[.-]/g, '_'),
			port,
			previewUrl: `${base}/?appid=${encodeURIComponent(appId)}&rrdev=1`,
		},
		{
			sidebar: options.sidebar ?? false,
			statusFooter: options.statusFooter ?? true,
			docTabs: options.docTabs ?? false,
		}
	);
	for (const file of files) {
		const abs = path.join(folderAbs, ...file.path.split('/'));
		fs.mkdirSync(path.dirname(abs), { recursive: true });
		fs.writeFileSync(abs, file.content);
		progress(`+ ${folderRel}/${file.path}`);
	}

	// step: working-copy identity — the .rrapp trigger and the appManifest
	// projectId exist from creation, so deploy provenance never depends on
	// the app having been opened in an editor first
	ensureAppTrigger(folderAbs, appId);
	ensureProjectId(folderAbs);

	// step: workspace hygiene — the pnpm workspace file that links every
	// app (created, or amended to claim apps/*), the app's platform
	// dependency wiring, and the ignore entries that keep credentials and
	// outputs out of git. All user-owned files are edited conservatively,
	// and a refusal (an inline yaml value, an unwritable file) is a warning,
	// not a failure — the app is already written and valid.
	const hygiene: Array<[string, () => unknown]> = [
		['pnpm-workspace.yaml', () => ensureWorkspaceFile(wsAbs, progress)],
		['dependency wiring', () => ensureDependencyWiring(folderAbs, wsAbs, progress)],
		['.gitignore', () => ensureWorkspaceGitignore(wsAbs, progress)],
	];
	for (const [label, step] of hygiene) {
		try {
			step();
		} catch (err) {
			progress(`warning: ${label} not updated — ${err instanceof Error ? err.message : String(err)}`);
		}
	}

	// step: vendor the server-matched platform packages (stable names the
	// scaffolded file: specs point at). Failures are non-fatal by the same
	// doctrine as the App Builder: the specs are the well-known locations
	// and link on the next connected open. The install runs below. A host
	// with its own memoized vendor pass opts out (vendor: false).
	const vendored = { shell: false, client: false };
	if (options.vendor !== false && options.serverBaseUrl) {
		const result = await vendorPlatformPackages(wsAbs, { baseUrl: base, install: false, log: progress });
		if (result.ok) {
			vendored.shell = true;
			vendored.client = result.clientVendored;
		} else {
			progress(`vendoring skipped — ${result.reason}`);
		}
	} else if (options.vendor !== false) {
		progress('no server base URL — platform packages will vendor on the next connected open');
	}

	// step: link everything (pnpm is the REQUIRED toolchain — npm is never
	// correct in an app workspace). Failure is non-fatal: the files are
	// valid and a later install links them. The app's file: specs name the
	// vendored tarballs, so with one missing pnpm can only fail on it: the
	// install waits for them, and the step that vendors them is named.
	let installed = false;
	// The preflight reads the user's pnpm-workspace.yaml; one it cannot read is a warning like
	// every step after the files were written, never a rejected create (a retry would then find
	// the folder in the way). The install is left for the user to run.
	let missing: string[] = [];
	let preflightFailed = false;
	try {
		if (options.install !== false) missing = missingPlatformTarballs(wsAbs);
	} catch (err) {
		preflightFailed = true;
		progress(`warning: pnpm install skipped — ${err instanceof Error ? err.message : String(err)} — run pnpm install manually at the workspace root`);
	}
	if (preflightFailed) {
		// Nothing more to do: the app is created, not installed
	} else if (missing.length > 0) {
		progress(`pnpm install skipped — the app depends on ${missing.join(' and ')}, not vendored yet: run \`rocketride init\` against a reachable server to vendor them, then pnpm install at the workspace root`);
	} else if (options.install !== false) {
		progress('pnpm install --prefer-offline');
		// The shared root install: its timeout fells the whole process tree
		// (taskkill /T on Windows, where killing the shell wrapper alone
		// leaves pnpm running and holding locks)
		try {
			await runRootInstall(wsAbs);
			installed = true;
		} catch (err) {
			progress((err as NodeJS.ErrnoException).code === 'ENOENT' ? 'pnpm not found — install pnpm (npm install -g pnpm) and run pnpm install at the workspace root' : `${err instanceof Error ? err.message : String(err)} — run pnpm install manually at the workspace root`);
		}
	}

	progress(`created ${appId} at ${folderRel} (${files.length} files)`);
	return { appId, folder: folderRel, files: files.map((f) => `${folderRel}/${f.path}`), vendored, installed };
}

// =============================================================================
// SHARED RESOLUTION + REGISTRATION
// =============================================================================

/**
 * Resolves and validates the workspace/app-root pair shared by pack and
 * verify: the app folder must exist, be a directory, and live inside the
 * workspace (the zip layout is workspace-relative).
 */
function resolveAppRoot(workspaceRoot: string, appRoot: string): { wsAbs: string; appAbs: string; appRootRel: string } {
	const wsAbs = path.resolve(workspaceRoot);
	const appAbs = path.isAbsolute(appRoot) ? path.resolve(appRoot) : path.resolve(wsAbs, appRoot);
	if (!fs.existsSync(appAbs) || !fs.statSync(appAbs).isDirectory()) {
		throw new Error(`App folder "${appRoot}" does not exist or is not a directory.`);
	}
	const relNative = path.relative(wsAbs, appAbs);
	if (relNative.startsWith('..') || path.isAbsolute(relNative)) {
		throw new Error(`App folder "${appRoot}" is outside the workspace root "${workspaceRoot}".`);
	}
	const appRootRel = relNative === '' ? '' : relNative.split(path.sep).join('/');
	return { wsAbs, appAbs, appRootRel };
}

/**
 * Reads the working-copy projectId of the app at `appRoot` without writing
 * — the workspace-relative entry point `deploy.addApp()` uses to forward
 * `metadata.projectId` provenance. Deploys never stamp: the id is written
 * at creation (`createAppWorkspace`) and by the editor, so a CI checkout
 * or a read-only tree deploys as-is.
 *
 * @param workspaceRoot - The workspace the app folder is resolved against.
 * @param appRoot - The app folder: absolute, or relative to workspaceRoot.
 * @returns The projectId, or null when the working copy has none.
 * @throws Error when the folder is missing, outside the workspace, or not
 *   an app (no appManifest.id).
 */
export function readProjectIdAt(workspaceRoot: string, appRoot: string): string | null {
	return readProjectId(resolveAppRoot(workspaceRoot, appRoot).appAbs);
}

// Arm the client's registry so bundled hosts (which cannot dynamically
// resolve package specifiers at runtime) get the packer through their own
// static import of this module.
registerAppPack({
	MAX_PACK_BYTES,
	MAX_ZIP_BYTES,
	MAX_ICON_BYTES,
	MAX_README_IMAGE_BYTES,
	collectPackedFiles,
	isEnvFile,
	envFileRefusal,
	isNpmrcFile,
	npmrcHoldsToken,
	npmrcTokenRefusal,
	readIncludeEntries,
	packAppSource,
	verifyAppSource,
	preflightApp,
	createAppWorkspace,
	markerPathOf,
	ensureAppTrigger,
	ensureProjectId,
	readProjectId,
	readProjectIdAt,
	readAppListing,
	saveAppListing,
	probeAppFolder,
	scanAppMarkers,
	findAppMarkers,
	findApp,
	appIconDataUri,
	ensureWorkspaceFile,
	ensureWorkspaceGitignore,
	ensureDependencyWiring,
	runRootInstall,
	extractInstallCause,
	isTransientLockError,
	vendorPlatformPackages,
	MAX_PIPE_README_BYTES,
	packPipe,
	scaffoldPipe,
	defaultStoreBlock,
	normalizeBillingPlan,
	normalizePosixPath,
	PIPE_ICON_SVG,
	pipeReadmeStub,
	pipeStoreFiles,
	scanReadmeReferences,
	STORE_KEYS,
	STORE_MODES,
	validateStoreBlock,
});
