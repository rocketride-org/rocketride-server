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
 * App discovery — resolves `.rrapp` markers to app working copies (Node.js
 * only).
 *
 * Discovery is `.rrapp`-driven: every `<folder>/<name>.rrapp` marker names a
 * candidate folder, and the package.json NEXT TO the marker must verify the
 * folder as one of our apps via its `appManifest` block (binding key:
 * appManifest.id — "bind, don't sync": the file system is the single source
 * of truth; this module only READS). Folders without a marker are never
 * listed, no matter what their package.json declares.
 *
 * FINDING the markers is the host's job (the VS Code extension uses its
 * workspace index, honoring files.exclude); this module owns everything
 * after: probing, ordering, and first-binding-wins dedup.
 */

import * as fs from 'fs';
import * as path from 'path';
import { appSlugOf } from '../client/deploy-helpers.js';

// =============================================================================
// TYPES
// =============================================================================

/** One app project found in the workspace. */
export interface ScannedApp {
	/** The app slug (appManifest.id with any prefix dropped, e.g. 'brandy'). */
	id: string;
	/** Display name (appManifest.name, falling back to the package name). */
	name: string;
	/** MF container name (dots/hyphens → underscores, as registerApp derives). */
	/** Absolute folder path of the app project. */
	folder: string;
	/** package.json version, if present. */
	version?: string;
	/** appManifest.description, if present. */
	description?: string;
	/** Absolute path of the app's icon file (appManifest.icon), when declared and readable. */
	icon?: string;
}

// =============================================================================
// SCAN
// =============================================================================

/**
 * Reads one candidate folder's package.json and returns its ScannedApp when
 * it carries an appManifest block with an id — the check that verifies a
 * marker's folder really is one of our apps.
 *
 * @param folder - Absolute folder path to probe.
 * @returns The scanned app, or null when this folder is not an app project.
 */
export async function probeAppFolder(folder: string): Promise<ScannedApp | null> {
	try {
		// Read + parse the candidate package.json
		const raw = await fs.promises.readFile(path.join(folder, 'package.json'), 'utf8');
		const pkg = JSON.parse(raw) as {
			name?: string;
			version?: string;
			appManifest?: { id?: string; name?: string; description?: string; icon?: string };
		};
		const manifest = pkg.appManifest;
		if (!manifest?.id) return null;

		// Resolve the declared icon against the app folder; drop it when the
		// file does not actually exist so consumers can trust the path.
		let icon: string | undefined;
		if (manifest.icon) {
			// Dropped unless it is a file inside the app folder, so a consumer that reads this
			// path is reading something the pack will carry (appAssetFile).
			icon = appAssetFile(folder, manifest.icon).path;
		}

		// The slug is the app's local identity; a prefix an older manifest
		// still carries is ignored as if it were never written. An id that is
		// nothing but a prefix ("acme.") names no app.
		const id = appSlugOf(manifest.id);
		if (!id) return null;
		return {
			id,
			name: manifest.name || pkg.name || id,
			folder,
			version: pkg.version,
			description: manifest.description,
			icon,
		};
	} catch {
		// Missing/unreadable/invalid package.json — not an app project
		return null;
	}
}

/**
 * Resolves `.rrapp` marker paths to the app working copies they bind.
 *
 * Each marker's folder is a candidate, and its adjacent package.json must
 * verify the folder as one of our apps (an appManifest block with an id).
 * Deduplicated by app id, with the shallowest marker winning (the least
 * nested working copy is the canonical binding). The server catalog is
 * never consulted.
 *
 * @param markerPaths - Absolute paths of every `.rrapp` marker found, in
 *   any order.
 * @returns All bound app projects, shallowest binding per app id.
 */
export async function scanAppMarkers(markerPaths: string[]): Promise<ScannedApp[]> {
	// step: shallowest first — the dedup below keeps the FIRST hit per app id
	const depth = (p: string): number => path.resolve(p).split(/[\\/]/).length;
	const sorted = [...markerPaths].sort((a, b) => depth(a) - depth(b) || a.localeCompare(b));

	// step: one probe per marker folder (a folder holding several markers probes once)
	const folders: string[] = [];
	const seenFolders = new Set<string>();
	for (const marker of sorted) {
		const folder = path.dirname(path.resolve(marker));
		if (!seenFolders.has(folder)) {
			seenFolders.add(folder);
			folders.push(folder);
		}
	}

	// step: probed concurrently; Promise.all preserves candidate order, so
	// first-binding-per-app-id-wins is deterministic
	const probed = await Promise.all(folders.map((folder) => probeAppFolder(folder)));
	const found = new Map<string, ScannedApp>();
	for (const app of probed) {
		if (app && !found.has(app.id)) found.set(app.id, app);
	}
	return [...found.values()];
}

// =============================================================================
// FIND (hosts without a workspace index — the CLI)
// =============================================================================

/** Directories a marker walk never descends into. */
const WALK_SKIP = new Set(['node_modules', '.git', 'dist', '.rocketride']);

/**
 * Finds every `.rrapp` marker under a workspace with a plain file-system
 * walk — the CLI's stand-in for an editor's workspace index. Skips
 * dependency trees, build output, VCS data, and vendored platform files.
 *
 * @param workspaceRoot - The folder to search.
 * @param maxDepth - How deep to descend (default 6 — apps live at apps/<name>).
 * @returns Absolute marker paths.
 */
export function findAppMarkers(workspaceRoot: string, maxDepth = 6): string[] {
	const markers: string[] = [];
	const walk = (dir: string, depth: number): void => {
		let entries: fs.Dirent[];
		try {
			entries = fs.readdirSync(dir, { withFileTypes: true });
		} catch {
			return;
		}
		for (const entry of entries) {
			const abs = path.join(dir, entry.name);
			if (entry.isDirectory()) {
				if (depth < maxDepth && !WALK_SKIP.has(entry.name)) walk(abs, depth + 1);
			} else if (entry.isFile() && entry.name.endsWith('.rrapp')) {
				markers.push(abs);
			}
		}
	};
	walk(path.resolve(workspaceRoot), 0);
	return markers;
}

/** What an app argument resolved to. */
export interface AppRef {
	/** The app id: the slug the manifest carries. */
	appId: string;
	/** The local working copy, when there is one (absent for a server-only id). */
	app?: ScannedApp;
}

/** Full app-id grammar — an id that may exist only on the server. */
const APP_SLUG_RE = /^[a-zA-Z][a-zA-Z0-9_-]*$/;

/**
 * Resolves what a person typed to name an app:
 *
 * - nothing: the current directory must be an app folder;
 * - a path to an app folder;
 * - an app id (`personal.clock`), its name part (`clock`), or its folder
 *   name (`clock-ui`), matched against the workspace's working copies;
 * - a full app id with no local working copy — returned without `app`, for
 *   verbs that only talk to the server (versions, publish, where, ...).
 *
 * @param workspaceRoot - The workspace to search for working copies.
 * @param ref - The typed reference (undefined/'' = the current directory).
 * @param cwd - The current directory (default `process.cwd()`).
 * @returns The resolved app id and, when local, its working copy.
 * @throws Error naming the local apps when nothing (or more than one) matches.
 */
export async function findApp(workspaceRoot: string, ref?: string, cwd: string = process.cwd()): Promise<AppRef> {
	// step: a folder (or the current directory) names its app directly
	const asFolder = ref ? path.resolve(workspaceRoot, ref) : cwd;
	if (!ref || (fs.existsSync(asFolder) && fs.statSync(asFolder).isDirectory())) {
		const app = await probeAppFolder(asFolder);
		if (app) return { appId: app.id, app };
		if (ref) throw new Error(`"${ref}" is not an app folder (its package.json has no appManifest.id).`);
	}

	// step: match ids, name parts, and folder names across working copies
	const apps = await scanAppMarkers(findAppMarkers(workspaceRoot));
	if (ref) {
		const exact = apps.find((a) => a.id === ref);
		if (exact) return { appId: exact.id, app: exact };
		const loose = apps.filter((a) => a.id === appSlugOf(ref) || path.basename(a.folder) === ref);
		if (loose.length === 1) return { appId: loose[0].id, app: loose[0] };
		if (loose.length > 1) {
			throw new Error(`"${ref}" matches several apps — use the full id: ${loose.map((a) => a.id).join(', ')}`);
		}
		// A reference with no working copy goes to the server as written: a
		// qualified id keeps its namespace (the door checks it), a bare slug is
		// composed there
		if (APP_SLUG_RE.test(appSlugOf(ref))) return { appId: ref };
	}
	const known = apps.length > 0 ? ` Apps in ${workspaceRoot}: ${apps.map((a) => a.id).join(', ')}.` : '';
	throw new Error(ref ? `No app "${ref}" found.${known}` : `The current directory is not an app folder — pass an app folder or app id.${known}`);
}

// =============================================================================
// ICON
// =============================================================================

/**
 * The file a manifest asset names, or the reason it names no file.
 *
 * Existence was the whole test, and three things pass existence that the pack cannot carry.
 * `../icon.png` names a real file OUTSIDE the app folder, which is not packed, so the app would
 * be published without the icon its manifest promises. An absolute path is worse than wrong:
 * `path.join` discards the folder when the second part is absolute (Python's `os.path.join` does
 * the same), so the check asked about a file on the developer's machine that has nothing to do
 * with this app, and passed wherever that file happened to exist. A folder exists too, and is
 * not an asset.
 *
 * Resolved lexically, so the answer is the path the pack will use and the two SDKs agree
 * character for character; the file test itself follows a link, as reading the asset does.
 *
 * @param appFolder - Absolute path of the app folder.
 * @param declared - The path as the manifest wrote it, with or without a leading `./`.
 * @returns The absolute path, or the reason as a fragment that follows the asset name.
 */
/**
 * The characters the SERVER allows in a manifest asset path, mirrored from `_safe_asset_rel`
 * (ai/account/app_build.py). A path using anything else is refused there and the asset is
 * skipped, so it is refused here instead, where the developer can still fix it.
 */
const SERVER_ASSET_CHARS = /^[A-Za-z0-9_\-./ ]+$/;

/**
 * The characters python's `str.strip()` removes, which is the SERVER's own normalization: it strips
 * the declaration before it validates or looks anything up (`_safe_asset_rel`). Written out,
 * because JavaScript's `trim()` is NOT that set and differs in BOTH directions:
 *
 *   U+FEFF          is JS whitespace and is NOT python whitespace
 *   U+001C-U+001F   are python whitespace and are NOT JS whitespace
 *   U+0085          is python whitespace and is NOT JS whitespace
 *
 * So `trim()` removed a byte-order mark the server keeps: verify looked up a name the server never
 * reads, found the file and passed an asset that is skipped at publish. And it left a U+001C the
 * server strips, so the character rule below refused a declaration the server carries without
 * complaint. A regex over `\s` is no fix -- `\s` carries U+FEFF too -- so the set is spelled out,
 * as code points, and read by `serverStrip` below rather than by a pattern.
 */
const SERVER_STRIP_SET = new Set<number>([
	0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003,
	0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
]);

/**
 * That set removed from BOTH ENDS, each end read ONCE -- `str.strip()`'s own job.
 *
 * It was a regex, `/^[set]+|[set]+$/g`, and the trailing alternative is quadratic: with no anchor
 * at the start, the engine tries it at every position, and each interior whitespace character is
 * the start of another run that is scanned to the end before it fails. Measured by the review at
 * 2 s for 32,768 interior spaces, against 0.14 ms for a trailing-only run -- and this is called on
 * every manifest string a workspace scan reads, not only on a verify. The set is unchanged, so
 * U+FEFF is still KEPT (python does not strip it) and U+001C-U+001F are still stripped.
 *
 * Every member is a single UTF-16 code unit in the BMP and none is a surrogate, so reading code
 * units rather than code points cannot split a character of the set or match half of another.
 *
 * @param text - The declaration as the manifest spells it.
 * @returns It without the leading and trailing run of that set.
 */
function serverStrip(text: string): string {
	let start = 0;
	let end = text.length;
	while (start < end && SERVER_STRIP_SET.has(text.charCodeAt(start))) start += 1;
	while (end > start && SERVER_STRIP_SET.has(text.charCodeAt(end - 1))) end -= 1;
	return text.slice(start, end);
}

export function appAssetFile(appFolder: string, declared: string): { path?: string; why?: string } {
	// What the SERVER will carry, asked BEFORE anything is resolved. The pack carries the
	// declaration as the manifest wrote it, and the server validates it again on the other side
	// (`_safe_asset_rel`); an asset it refuses is SKIPPED there without a word, so the app
	// publishes without the icon its manifest promises -- the one failure a verify is for.
	// Resolving first hid two of these: `path.resolve` collapses `missing/../icon.png` into a file
	// that does exist, and an absolute path pointing INSIDE the folder resolves to itself.
	const spelled = serverStrip(declared.replace(/\\/g, '/'));
	const segments = spelled.split('/').filter((part) => part !== '' && part !== '.');
	if (spelled.startsWith('/') || spelled.includes(':')) {
		return { why: 'is an absolute path, and the server carries only a path inside the app folder' };
	}
	if (segments.includes('..')) {
		return { why: 'has a ".." segment, which the server refuses, so the asset would be dropped' };
	}
	if (spelled !== '' && !SERVER_ASSET_CHARS.test(spelled)) {
		return {
			why:
				'uses a character the server refuses in an asset path, which carries letters, digits, ' +
				'"_", "-", ".", "/" and spaces',
		};
	}

	// The name the SERVER will look for, rebuilt its way: it strips the declaration and joins the
	// segments that carry something (`_safe_asset_rel`). Everything below is asked of THAT name,
	// because a lookup of the manifest's own text answers about a file the server will not read:
	// `icon.png ` with a file of that exact name used to pass here and be skipped there.
	const carried = segments.join('/');
	const root = path.resolve(appFolder);
	const resolved = segments.length > 0 ? path.resolve(root, ...segments) : root;
	const rel = path.relative(root, resolved);
	if (rel === '') return { why: 'is the app folder itself, not a file' };
	// `..foo` is a name, not a step up: only `..` and `..<sep>` leave the folder
	// Unreachable while the rules above hold: a declaration with no `..` segment and no absolute
	// root cannot resolve outside the folder, and the resolve is lexical. Kept as the one check
	// that does not depend on those rules being right.
	if (rel === '..' || rel.startsWith(`..${path.sep}`) || path.isAbsolute(rel)) {
		return { why: 'is not inside the app folder, so the pack would not carry it' };
	}
	let stat: fs.Stats | undefined;
	try {
		stat = fs.statSync(resolved);
	} catch {
		stat = undefined;
	}
	if (!stat) {
		// Say which name was looked for, or a developer whose file is plainly there is left to guess
		return carried !== declared.replace(/^\.\//, '')
			? { why: `does not exist in the app folder (the server reads the path as "${carried}")` }
			: { why: 'does not exist in the app folder' };
	}
	if (stat.isDirectory()) return { why: 'is a folder, not a file' };
	if (!stat.isFile()) return { why: 'is not a regular file' };
	return { path: resolved };
}

/**
 * Icon size ceiling for the data: URI conversion. The manifest can point at
 * an arbitrarily large file; base64-inlining it would balloon every message
 * that carries it, so anything above this falls back to the generic glyph.
 */
export const MAX_ICON_BYTES = 256 * 1024;

/**
 * Size ceiling for README-inlined images. Screenshots and GIFs are
 * legitimately far larger than icons, so the README preview gets its own
 * budget; anything above it keeps its original (broken) reference.
 */
export const MAX_README_IMAGE_BYTES = 10 * 1024 * 1024;

/** Media type per icon file extension the app store accepts. */
const ICON_MEDIA_TYPES: Record<string, string> = {
	'.svg': 'image/svg+xml',
	'.png': 'image/png',
	'.jpg': 'image/jpeg',
	'.jpeg': 'image/jpeg',
	'.gif': 'image/gif',
	'.webp': 'image/webp',
};

/**
 * Converts an icon file to a data: URI — what app tiles and webviews render
 * without widening their resource roots or adding a serving path.
 *
 * @param iconPath - Absolute icon file path (e.g. {@link ScannedApp.icon}).
 * @param maxBytes - Size ceiling for the conversion; larger files return
 *                   undefined. Defaults to the icon budget.
 * @returns The data: URI, or undefined when absent/unreadable/unknown type.
 */
export async function appIconDataUri(iconPath: string | undefined, maxBytes: number = MAX_ICON_BYTES): Promise<string | undefined> {
	if (!iconPath) return undefined;
	try {
		// Media type from the extension; unknown types get the generic glyph.
		const mediaType = ICON_MEDIA_TYPES[path.extname(iconPath).toLowerCase()];
		if (!mediaType) return undefined;

		// Stat before reading: the manifest can point at an arbitrarily large
		// file, and only this size gate keeps the data: URI bounded.
		const stat = await fs.promises.stat(iconPath);
		if (stat.size > maxBytes) return undefined;

		const bytes = await fs.promises.readFile(iconPath);
		return `data:${mediaType};base64,${bytes.toString('base64')}`;
	} catch {
		// Unreadable icon — the row falls back to the generic glyph
		return undefined;
	}
}
