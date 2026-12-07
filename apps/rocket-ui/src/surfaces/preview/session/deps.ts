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

// =============================================================================
// DEPS — third-party dependencies in the design loop (fetch + rewrite, no CDN
// imports at runtime)
// =============================================================================

/**
 * Resolution-ladder step 2: a dependency declared in package.json resolves
 * to a LOCKED module-source version whose files are FETCHED (CORS), their
 * internal specifiers and externalized react/react-dom imports REWRITTEN to
 * blob/shim URLs, and the whole subgraph blob-linked exactly like user
 * modules — nothing is ever imported directly from a CDN URL at runtime,
 * and module bytes cache in IndexedDB per URL. Swapping the enterprise npm
 * passthrough in is a pure base-URL change.
 *
 * Versions settle ONCE into the app's lock map (`rr-lock.json` in the VFS
 * — user truth, packed with the source), so the dev preview stays pinned
 * until the user changes them.
 *
 * Editor types are NOT this module's job: automatic type acquisition
 * (ata.ts) downloads .d.ts graphs straight from the source text's imports,
 * declared or not.
 */

import { init as initLexer, parse as parseModule } from 'es-module-lexer';
import type { PackageJsonLike } from 'shared/tools/appdev';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { getWorkspaceVfs } from '../../workspace/vfs/workspace';
import { cacheGet, cachePut } from './idbCache';
import { mintBlob, mintShareShim } from './linker';

// =============================================================================
// TYPES
// =============================================================================

/** The dependency resolver handed to the linker. */
export interface DependencySet {
	/** Resolves a bare specifier to its linked blob URL (null = undeclared). */
	resolve: (specifier: string) => string | null;
	/** Problems collected while preparing (missing deps, fetch failures). */
	problems: string[];
	/**
	 * The module-source entry URL each dependency was linked from, by package name: what a build linked
	 * against, which relinkDependencies links again with nothing read from the lock map.
	 */
	entries: ReadonlyMap<string, string>;
}

/** The base module-source URL (the enterprise passthrough swaps in here). */
const BASE_URL = 'https://esm.sh';

/** Bare names the dep graph resolves from the share scope, not the source. */
const EXTERNAL_SHARES = ['react', 'react-dom', 'react/jsx-runtime', 'react/jsx-dev-runtime'];

/**
 * The longest declared version range resolved, in characters. A range goes into a registry URL, maybe
 * before the app's code is approved; real ranges (`^1.2.3 || ^2.0.0-beta.1`) are far shorter.
 */
const MAX_RANGE_CHARS = 256;

/** Graph ceiling — defense, not policy. */
const MAX_MODULES_PER_DEP = 200;

/**
 * An exact semver version (major.minor.patch, an optional pre-release and build): the only lock-map
 * value that goes into a URL. The lock file is a workspace file anyone (the agent included) can write.
 */
const SEMVER_RE = /^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$/;

/** npm's package name rules: lower case, URL-safe, an optional `@scope/`, at most 214 characters. */
const NPM_NAME_RE = /^(?:@[a-z0-9-*~][a-z0-9-*._~]*\/)?[a-z0-9-~][a-z0-9-._~]*$/;

/** Whether a declared dependency name is a valid npm package name, so it can go into a module-source URL. */
export function isValidPackageName(name: string): boolean {
	return name.length <= 214 && NPM_NAME_RE.test(name);
}

/** Whether a version is an exact semver version, so it can go into a module-source URL. */
export function isExactVersion(version: unknown): version is string {
	return typeof version === 'string' && SEMVER_RE.test(version);
}

// =============================================================================
// LOCK MAP
// =============================================================================

/** The lock file's VFS path (inside the app folder — user truth). */
const LOCK_FILE = 'rr-lock.json';

/**
 * Reads the app's lock map ({} when absent) — through the workspace view,
 * so a staged (uncommitted) lock file resolves exactly like a saved one.
 *
 * @param folder - The app's .appdev folder name.
 * @param view - The workspace view the app lives in.
 */
async function readLockMap(folder: string, view: IWorkspaceFileSystem): Promise<Record<string, string>> {
	try {
		return JSON.parse(String(await view.read(`apps/${folder}/${LOCK_FILE}`))) as Record<string, string>;
	} catch {
		return {};
	}
}

/**
 * The workspace path of an app's lock file.
 *
 * @param folder - The app's .appdev folder name.
 */
export function lockFilePath(folder: string): string {
	return `apps/${folder}/${LOCK_FILE}`;
}

/**
 * Settles one dependency's exact version into the lock map: the module
 * source resolves the range once. The DECLARED range is stored next to the
 * version (under `<name>#range`) — editing package.json from "^4" to "^5"
 * must re-settle, not keep serving the old lock silently. Nothing is
 * written: the caller persists the map (resolveDependencies' lockText).
 *
 * @param name - Package name.
 * @param range - The declared range.
 * @param lock - The current lock map (mutated when a version is settled).
 * @returns The exact version, and whether the map changed.
 */
async function settleVersion(name: string, range: string, lock: Record<string, string>): Promise<{ version: string; changed: boolean }> {
	const existing = lock[name];
	const rangeKey = `${name}#range`;
	if (existing && lock[rangeKey] === (range || 'latest')) {
		// step: only an exact version goes into a URL; anything else is ignored and the range resolves again
		if (isExactVersion(existing)) return { version: existing, changed: false };
		console.log(`[deps] ${LOCK_FILE} holds ${JSON.stringify(existing)} for ${name}, which is not an exact version; resolving ${range || 'latest'} again`);
	}
	const response = await fetch(`${BASE_URL}/${name}@${encodeURIComponent(range || 'latest')}/package.json`);
	if (!response.ok) throw new Error(`Cannot resolve ${name}@${range || 'latest'}: registry answered ${response.status}.`);
	const pkg = (await response.json()) as { version?: unknown };
	if (!pkg.version) throw new Error(`Cannot resolve ${name}@${range || 'latest'}: no version in its package.json.`);
	if (!isExactVersion(pkg.version)) throw new Error(`Cannot resolve ${name}@${range || 'latest'}: the registry answered ${JSON.stringify(pkg.version)}, which is not an exact version.`);
	lock[name] = pkg.version;
	lock[rangeKey] = range || 'latest';
	return { version: pkg.version, changed: true };
}

// =============================================================================
// MODULE GRAPH (fetch + rewrite + blob)
// =============================================================================

/** Fetches one module source, IndexedDB-cached per URL. */
async function fetchModule(url: string): Promise<string> {
	const cached = await cacheGet<string>('deps', url);
	if (cached !== undefined) return cached;
	const response = await fetch(url);
	if (!response.ok) throw new Error(`${url} answered ${response.status}.`);
	const text = await response.text();
	void cachePut('deps', url, text);
	return text;
}

/**
 * Links one dependency's whole module graph to blob URLs (post-order DFS,
 * fetch-and-rewrite). Cycles are refused — a diagnostic beats a deadlock.
 *
 * @param entryUrl - The dependency's entry module URL.
 * @param shims - Reserved-share shim URLs (react/react-dom/...).
 * @returns The entry blob URL.
 */
async function linkDependencyGraph(entryUrl: string, shims: Map<string, string>): Promise<string> {
	await initLexer;
	/** url -> blob url. */
	const linked = new Map<string, string>();
	const visiting = new Set<string>();
	let count = 0;

	const linkOne = async (url: string): Promise<string> => {
		const done = linked.get(url);
		if (done) return done;
		if (visiting.has(url)) throw new Error(`Circular module graph at ${url}.`);
		if (++count > MAX_MODULES_PER_DEP) throw new Error(`Dependency graph exceeds ${MAX_MODULES_PER_DEP} modules.`);
		visiting.add(url);
		let code = await fetchModule(url);
		const [imports] = parseModule(code, url);
		for (let i = imports.length - 1; i >= 0; i -= 1) {
			const imp = imports[i];
			if (imp.d > -1 && imp.n === undefined) continue;
			const specifier = imp.n ?? code.slice(imp.s, imp.e);
			let replacement: string;
			if (EXTERNAL_SHARES.includes(specifier)) {
				const shim = shims.get(specifier);
				if (!shim) throw new Error(`Externalized "${specifier}" has no share shim.`);
				replacement = shim;
			} else if (specifier.startsWith('/')) {
				replacement = await linkOne(`${BASE_URL}${specifier}`);
			} else if (specifier.startsWith('http')) {
				replacement = await linkOne(specifier);
			} else if (specifier.startsWith('.')) {
				replacement = await linkOne(new URL(specifier, url).toString());
			} else {
				throw new Error(`Unexpected bare import "${specifier}" in ${url}.`);
			}
			// step: a dynamic import's s..e spans the QUOTED literal — splice
			// a quoted URL back or `import(blob:…)` is a syntax error
			const text = imp.d > -1 ? JSON.stringify(replacement) : replacement;
			code = `${code.slice(0, imp.s)}${text}${code.slice(imp.e)}`;
		}
		visiting.delete(url);
		const blob = mintBlob(code);
		linked.set(url, blob);
		return blob;
	};

	return linkOne(entryUrl);
}

// =============================================================================
// PREPARE
// =============================================================================

/** What resolving an app's declared dependencies found: nothing written, nothing linked. */
export interface DependencyResolution {
	/** The module-source entry URL of each dependency that resolved, by package name. */
	readonly entries: ReadonlyMap<string, string>;
	/** Problems collected while resolving (invalid names, registry failures). */
	readonly problems: readonly string[];
	/** The lock file's new text when a version was settled; null when the lock map already held every version. */
	readonly lockText: string | null;
}

/**
 * Resolves the app's declared dependencies to exact versions: reads the lock map and asks the module
 * source's registry for any range it does not hold. It reads registry metadata only, writes nothing and
 * runs no code, so it may run before the app's code is approved; the caller writes lockText. Failures
 * per dependency degrade to problems.
 *
 * @param folder - The app's .appdev folder name.
 * @param pkg - The parsed package.json.
 * @param view - The workspace view the lock map is read from.
 * @returns What was resolved, and the lock file's new text.
 */
export async function resolveDependencies(folder: string, pkg: PackageJsonLike, view: IWorkspaceFileSystem): Promise<DependencyResolution> {
	const problems: string[] = [];
	const entries = new Map<string, string>();

	// step: platform packages never resolve from the registry
	const declared = Object.entries((pkg.dependencies as Record<string, string> | undefined) ?? {}).filter(([name]) => !['react', 'react-dom', 'shell', 'rocketride'].includes(name));
	if (declared.length === 0) return { entries, problems, lockText: null };

	const lock = await readLockMap(folder, view);
	let changed = false;
	for (const [name, range] of declared) {
		// step: the name goes into a URL, so only a valid npm package name is resolved
		if (!isValidPackageName(name)) {
			problems.push(`${name}: not a valid npm package name, so it is not resolved.`);
			continue;
		}
		// step: so does the range, which may reach the registry before the app's code is approved: a bounded one only
		const declaredRange = typeof range === 'string' ? range : '';
		if (declaredRange.length > MAX_RANGE_CHARS) {
			problems.push(`${name}: its version range is longer than ${MAX_RANGE_CHARS} characters, so it is not resolved. Declare a shorter range in package.json.`);
			continue;
		}
		try {
			const settled = await settleVersion(name, declaredRange, lock);
			changed ||= settled.changed;
			entries.set(name, `${BASE_URL}/${name}@${settled.version}?external=react,react-dom`);
		} catch (err) {
			problems.push(`${name}: ${err instanceof Error ? err.message : String(err)}`);
		}
	}
	return { entries, problems, lockText: changed ? `${JSON.stringify(lock, null, '\t')}\n` : null };
}

/**
 * Links what resolveDependencies resolved: every dependency's module graph, fetched and rewritten.
 *
 * @param resolution - What was resolved.
 * @param appId - The app id (shim registry key).
 * @param scope - The preview realm's share scope (for the external shims).
 * @returns The dependency set for the linker.
 */
export async function linkResolvedDependencies(resolution: DependencyResolution, appId: string, scope: Record<string, unknown>): Promise<DependencySet> {
	return linkEntries(new Map(resolution.entries), appId, scope, [...resolution.problems]);
}

/**
 * Prepares the app's declared dependencies for a link pass in one go, where no approval stands between
 * resolving and writing: resolves them (resolveDependencies), writes the lock map when a version was
 * settled, and links every dependency's module graph. Failures per dependency degrade to problems — the
 * rest of the loop keeps working.
 *
 * @param folder - The app's .appdev folder name.
 * @param appId - The app id (shim registry key).
 * @param pkg - The parsed package.json.
 * @param scope - The preview realm's share scope (for the external shims).
 * @param view - The workspace view the lock map is read from and settled into (default: the current one).
 * @returns The dependency set for the linker.
 */
export async function prepareDependencies(folder: string, appId: string, pkg: PackageJsonLike, scope: Record<string, unknown>, view: IWorkspaceFileSystem = getWorkspaceVfs()): Promise<DependencySet> {
	const resolution = await resolveDependencies(folder, pkg, view);
	if (resolution.lockText !== null) await view.write(lockFilePath(folder), resolution.lockText);
	return linkResolvedDependencies(resolution, appId, scope);
}

/**
 * Links again exactly the dependencies a build was linked against (DependencySet.entries), for another
 * preview realm's share scope: the same module-source URLs, with nothing read from or settled into the
 * lock map, so a lock file changed since cannot change what an approved build runs.
 *
 * @param entries - The entry URLs by package name, as the build's DependencySet recorded them.
 * @param appId - The shim registry key (the session's scope key).
 * @param scope - The preview realm's share scope (for the external shims).
 * @returns The dependency set for the linker, with the same entries.
 */
export async function relinkDependencies(entries: ReadonlyMap<string, string>, appId: string, scope: Record<string, unknown>): Promise<DependencySet> {
	return linkEntries(new Map(entries), appId, scope, []);
}

/** Links each entry URL's module graph against fresh share shims; a dependency that fails is a problem, and the rest still link. */
async function linkEntries(entries: Map<string, string>, appId: string, scope: Record<string, unknown>, problems: string[]): Promise<DependencySet> {
	const resolved = new Map<string, string>();
	if (entries.size > 0) {
		// step: mint the external share shims the dep graphs rewrite onto
		const shims = new Map<string, string>();
		for (const name of EXTERNAL_SHARES) {
			const moduleObject = scope[name] as Record<string, unknown> | undefined;
			if (moduleObject) shims.set(name, mintShareShim(appId, name, moduleObject));
		}
		for (const [name, entryUrl] of entries) {
			try {
				resolved.set(name, await linkDependencyGraph(entryUrl, shims));
			} catch (err) {
				problems.push(`${name}: ${err instanceof Error ? err.message : String(err)}`);
			}
		}
	}

	return {
		resolve: (specifier: string) => {
			// subpath imports resolve through the root package for now
			const root = specifier.split('/')[0].startsWith('@') ? specifier.split('/').slice(0, 2).join('/') : specifier.split('/')[0];
			return resolved.get(specifier) ?? resolved.get(root) ?? null;
		},
		problems,
		entries,
	};
}
