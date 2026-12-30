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
// APP STORE — the .appdev VFS: the web App Builder's working copies
// =============================================================================

/**
 * Store-VFS helpers for the web App Builder. Each app is a folder under
 * `.appdev/<name>-ui/` in the user's server-side file store (beside the
 * `.projects`-prefixed pipeline files) holding the app's SOURCE truth:
 * package.json (with the appManifest binding block), tsconfig.json, src/**.
 *
 * This is the web twin of the workspace scan (shared tools/appdev): the
 * sidebar lists what you can open and edit here — server registry state
 * deliberately not merged in.
 */

import { PROJECT_DIR } from 'rocketride';
import { appSlugOf } from 'rocketride';
import { imageDataUri, isImageName } from 'shared/components/assets/assetsModel';
import { ensureWorkspaceParents, getWorkspace, getWorkspaceVfs, readWorkspaceBytes, toScopedStorePath, writeWorkspaceBytes } from '../../workspace/vfs/workspace';
import type { Workspace, WorkspaceScope } from '../../workspace/vfs/workspace';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { forgetPicture } from '../appPicture';
import { MAX_README_IMAGE_BYTES, renderTemplate } from 'shared/tools/appdev';
import type { FrameOptions, PackageJsonLike, TemplateName } from 'shared/tools/appdev';

// =============================================================================
// PATHS
// =============================================================================

/** The App Builder's working-copy directory inside the project store. */
export const APPDEV_DIR = '.appdev';

/** Preview-size cap for app text/image reads (matches the VSCode host). */
const MAX_PREVIEW_BYTES = 512 * 1024;

/**
 * The store path of a file inside an app folder.
 *
 * ESCAPE-HATCH ONLY: consumers speak VIRTUAL paths ('apps/<folder>/...')
 * through the workspace view; this physical mapping exists solely for the
 * raw binary reads the text-only view contract cannot serve yet
 * (the pack's fsReadMany batch).
 *
 * @param folder - The app's folder name under .appdev (e.g. 'brandy-ui').
 * @param rel - App-folder-relative POSIX path ('' = the folder itself).
 * @param scope - The workspace scope the app lives in (default: the active one).
 * @returns The full store path.
 */
export function appPath(folder: string, rel = '', scope?: WorkspaceScope): string {
	// step: through the workspace scope — the raw reads must hit the SAME
	// tree (user or team) the view translates into.
	return toScopedStorePath(rel ? `${PROJECT_DIR}/${APPDEV_DIR}/${folder}/${rel}` : `${PROJECT_DIR}/${APPDEV_DIR}/${folder}`, scope);
}

/**
 * Guards an app-folder-relative path against traversal — the store client
 * validates path shapes too, but the manifest can name anything and the
 * refusal should be local and explicit.
 *
 * @param rel - The './'-prefixed or bare relative path from the manifest.
 * @returns The normalized relative path.
 */
function safeRel(rel: string): string {
	const normalized = rel.replace(/\\/g, '/').replace(/^\.\//, '');
	if (normalized.startsWith('/') || normalized.split('/').some((seg) => seg === '..' || seg === '')) {
		throw new Error('Path escapes the app folder.');
	}
	return normalized;
}

// =============================================================================
// SCAN
// =============================================================================

/** One scanned working copy under .appdev. */
export interface StoredApp {
	/** App id (appManifest.id). */
	id: string;
	/** Display name (appManifest.name, falling back to the pkg name). */
	name: string;
	/** The folder name under .appdev. */
	folder: string;
	/** Top-level package.json semver. */
	version: string;
	/** Listing description (appManifest.description). */
	description: string;
	/** The cover its card shows, as recorded (appManifest.cover); read it through readCover, which checks it. */
	cover?: string;
}

/**
 * Lists the folder names under .appdev ([] when the directory does not
 * exist yet — nothing has been scaffolded).
 *
 * @param view - The workspace view to list (default: the current one).
 * @returns Folder names, unsorted.
 */
export async function listAppFolders(view: IWorkspaceFileSystem = getWorkspaceVfs()): Promise<string[]> {
	try {
		// step: through the workspace VIEW so staged (uncommitted) apps list too
		const entries = await view.list('apps');
		return entries.filter((e) => e.type === 'dir').map((e) => e.name);
	} catch (err) {
		// Named, not swallowed: an empty MY APPS with a healthy workspace is
		// this failing — the console must say why.
		console.log('[appStore] listing apps/ failed:', err);
		return [];
	}
}

/**
 * Scans every .appdev working copy: one row per folder whose package.json
 * carries an appManifest with an id. Unreadable folders are skipped, not
 * fatal — a half-written scaffold must not hide the rest of the list.
 *
 * @param options.readAhead - Read every package.json at once first, into the view's cache, so the scan below
 *   waits for the slowest one and not for each in turn (Builder's stage). The result is the same.
 * @returns The scanned apps, sorted by display name.
 */
export async function scanApps(options?: { readAhead?: boolean }): Promise<StoredApp[]> {
	const folders = await listAppFolders();
	// step: one that cannot be read is told by the scan, which reads it again
	if (options?.readAhead) await Promise.all(folders.map((folder) => readAppPackage(folder).catch(() => undefined)));
	const apps: StoredApp[] = [];
	for (const folder of folders) {
		try {
			const pkg = await readAppPackage(folder);
			const m = (pkg.appManifest ?? {}) as Record<string, unknown>;
			if (typeof m.id !== 'string' || !m.id) {
				console.log('[appStore] skipping apps/' + folder + ' — package.json has no appManifest.id');
				continue;
			}
			// The slug is the app's identity; a prefix an older manifest still
			// carries is ignored as if it had never been written. An id that is
			// nothing but a prefix ("acme.") names no app.
			const id = appSlugOf(m.id);
			if (!id) {
				console.log('[appStore] skipping apps/' + folder + ' — appManifest.id "' + m.id + '" has no slug after its last dot');
				continue;
			}
			// step: a builder document key with a '/' names a folder (builderDocKey), so an id holding one could open another folder's builder
			if (id.includes('/')) {
				console.log('[appStore] skipping apps/' + folder + ' — appManifest.id "' + m.id + '" contains a "/"');
				continue;
			}
			apps.push({
				id,
				name: typeof m.name === 'string' && m.name ? m.name : (pkg.name ?? id),
				folder,
				version: typeof pkg.version === 'string' ? pkg.version : '',
				description: typeof m.description === 'string' ? m.description : '',
				...(typeof m.cover === 'string' ? { cover: m.cover } : {}),
			});
		} catch (err) {
			// A half-written scaffold must not hide the rest of the list —
			// but the skip has to be VISIBLE, or "no apps" is undebuggable.
			console.log('[appStore] skipping apps/' + folder + ' — package.json unreadable:', err);
			continue;
		}
	}
	return apps.sort((a, b) => a.name.localeCompare(b.name));
}

// =============================================================================
// BUILDER DOCUMENT KEYS — `tool:apps/<docKey>`
// =============================================================================

/**
 * An App Builder document's key under the apps tool (`tool:apps/<key>`): the app's slug, which the user's
 * own opens use (the Apps list, the Explorer's .rrapp) and which shows the first folder scanApps finds with
 * it; or the slug and the FOLDER, `<slug>/<folder>`, which shows exactly that folder. Two folders may share
 * a manifest id, so every open the agent causes names the folder.
 *
 * A manifest id holding a '/' would read as a slug and a folder, so it is never opened by id: scanApps
 * skips it and openWorkspaceFile refuses it.
 *
 * @param appId - The manifest id; the key holds its slug, as scanApps does.
 * @param folder - The app's folder under apps/, for an open by folder.
 */
export function builderDocKey(appId: string, folder?: string): string {
	return folder === undefined ? appId : `${appSlugOf(appId)}/${folder}`;
}

/**
 * The app id and, for an open by folder, the folder an App Builder document key names (builderDocKey).
 * Only the exact shape builderDocKey writes, `<slug>/<folder>` with one '/' and both parts non-empty, is an
 * open by folder; any other key is an id as it stands (which no scanned app has, so nothing opens).
 */
export function parseBuilderDocKey(key: string): { appId: string; folder?: string } {
	const match = /^([^/]+)\/([^/]+)$/.exec(key);
	return match ? { appId: match[1]!, folder: match[2]! } : { appId: key };
}

/**
 * The working copy an App Builder document shows (AppBuilderProvider): with `folder` (an open by folder),
 * exactly that folder and only while its manifest still has the id, never another folder that shares the
 * id; without it, the first scanned folder with the id, as the Apps list opens it.
 *
 * @param apps - The scanned apps (scanApps).
 * @param appId - The id the document names.
 * @param folder - The folder the document names, for an open by folder.
 */
export function pickStoredApp(apps: readonly StoredApp[], appId: string, folder?: string): StoredApp | null {
	return apps.find((a) => a.id === appId && (folder === undefined || a.folder === folder)) ?? null;
}

// =============================================================================
// PACKAGE.JSON ROUND-TRIP
// =============================================================================

/**
 * Reads and parses an app folder's package.json.
 *
 * @param folder - The app's folder name under .appdev.
 * @param view - The workspace view to read (default: the current one; a dev session passes its own).
 * @returns The parsed package.json object.
 */
export async function readAppPackage(folder: string, view: IWorkspaceFileSystem = getWorkspaceVfs()): Promise<PackageJsonLike> {
	// step: through the workspace VIEW — staged manifest edits are visible
	return JSON.parse(String(await view.read(`apps/${folder}/package.json`))) as PackageJsonLike;
}

/**
 * Serializes and writes an app folder's package.json (tab-indented, like
 * the scaffold emits it) through the workspace view — the write stages or
 * passes through per the commit mode, and the view's backend announces it.
 *
 * @param folder - The app's folder name under .appdev.
 * @param pkg - The parsed package.json object to persist.
 * @param origin - The writer's identity for the onFsChange notification
 *                 (a dev-session id; omitted = the backend default).
 * @param view - The workspace view to write (default: the current one; a caller that read the package first passes the view it read from).
 */
export async function writeAppPackage(folder: string, pkg: PackageJsonLike, origin?: string, view: IWorkspaceFileSystem = getWorkspaceVfs()): Promise<void> {
	await view.write(`apps/${folder}/package.json`, `${JSON.stringify(pkg, null, '\t')}\n`, origin);
}

// =============================================================================
// FILE READS (preview surfaces)
// =============================================================================

/**
 * Reads one app-folder-relative TEXT file for preview (icon SVG, README
 * markdown) through the workspace view, so staged edits preview live.
 * Traversal-guarded; size-capped after the read (the store has no cheap
 * stat, and preview files are small by convention).
 *
 * Null ONLY when the file does not exist (the view's stat); anything else —
 * the size refusal, a failed read — rejects.
 *
 * @param folder - The app's folder name under .appdev.
 * @param relPath - App-folder-relative path from the manifest.
 * @param view - The workspace view to read (default: the current one; a dev session passes its own).
 * @returns The file text, or null when the file is absent.
 */
export async function readAppText(folder: string, relPath: string, view: IWorkspaceFileSystem = getWorkspaceVfs()): Promise<string | null> {
	const virtual = `apps/${folder}/${safeRel(relPath)}`;
	// step: absent is an answer, not a failure
	if ((await view.stat(virtual)) === null) return null;
	const text = String(await view.read(virtual));
	if (text.length > MAX_PREVIEW_BYTES) throw new Error('File is over the 512KB preview limit.');
	return text;
}

/**
 * Reads one app-folder-relative IMAGE as a data: URI (README images are
 * binary — a text read would corrupt them) through the workspace's byte
 * escape hatch (the view contract is text-only, see vfsTypes).
 *
 * @param folder - The app's folder name under .appdev.
 * @param relPath - App-folder-relative path from the manifest.
 * @param scope - The workspace scope the app lives in (default: the active one; a dev session passes its own).
 * @returns The data: URI, or null for unreadable/unsupported/oversized files.
 */
export async function readAppImageDataUri(folder: string, relPath: string, scope?: WorkspaceScope): Promise<string | null> {
	const rel = safeRel(relPath);
	if (!isImageName(rel)) return null;
	const bytes = await readWorkspaceBytes(`apps/${folder}/${rel}`, MAX_README_IMAGE_BYTES, scope);
	return bytes ? imageDataUri(rel, bytes) : null;
}

/**
 * Writes one app-folder-relative file (PACKAGE › Assets: the icon, the
 * README, a dropped image), creating the folder chain as needed: text
 * through the workspace view, bytes through its byte escape hatch.
 *
 * @param folder - The app's folder name under .appdev.
 * @param relPath - App-folder-relative path.
 * @param data - The content.
 */
export async function writeAppFile(folder: string, relPath: string, data: Uint8Array | string): Promise<void> {
	const virtual = `apps/${folder}/${safeRel(relPath)}`;
	await ensureWorkspaceParents(virtual);
	if (typeof data === 'string') await getWorkspaceVfs().write(virtual, data);
	else await writeWorkspaceBytes(virtual, data);
}

// =============================================================================
// SCAFFOLD
// =============================================================================

/** Inputs for a new-app scaffold into the store VFS. */
export interface ScaffoldRequest {
	/** The app slug: the whole appManifest.id (the files carry no namespace). */
	appName: string;
	/** Human-readable display name. */
	displayName: string;
	/** Frame options composing the generated App.tsx. */
	frame: FrameOptions;
	/** Template to render (defaults to 'Blank'). */
	template?: TemplateName;
}

/**
 * Scaffolds a new app into `.appdev/<appName>-ui/`: renders the shared
 * template set and writes every file through the workspace view — in
 * manual mode the whole scaffold stages (and rolls back) as one
 * checkpoint. Nothing else — no install, no tgz vendoring (the design
 * loop compiles in the browser and the server build materializes its own
 * toolchain).
 *
 * @param req - The scaffold inputs.
 * @param ws - The workspace to scaffold into (default: the current one; the agent passes its own, so a team switch mid-run cannot move the scaffold).
 * @returns The created app's id and folder name.
 */
export async function scaffoldApp(req: ScaffoldRequest, ws: Workspace = getWorkspace()): Promise<{ appId: string; folder: string }> {
	const appId = req.appName;
	const folder = `${req.appName}-ui`;

	// step: refuse a live collision (the form checks too, but the scan can
	// be stale by the time Create lands)
	// a store may compare names without case, so a folder differing only in case is the same folder there
	const existing = await listAppFolders(ws.view);
	const taken = existing.find((name) => name.toLowerCase() === folder.toLowerCase());
	if (taken !== undefined) throw new Error(`Folder "${APPDEV_DIR}/${taken}" already exists.`);

	// step: a deleted app of this folder may have left its picture
	void forgetPicture(folder, ws.scope);

	// step: render the shared template set — identical files to the VSCode
	// scaffold, so the packed source is host-independent
	const files = renderTemplate(req.template ?? 'Blank', {
		appId,
		appName: req.displayName,
		moduleId: appId.replace(/[^a-zA-Z0-9_$]/g, '_'),
		port: 3011,
		previewUrl: `${window.location.origin}/?appid=${encodeURIComponent(appId)}&rrdev=1`,
	}, req.frame);

	// step: write every file through the view (nested store paths create
	// parents implicitly; the backend announces each write)
	for (const file of files) {
		await ws.view.write(`apps/${folder}/${file.path}`, file.content, 'scaffold');
	}
	// step: one checkpoint per scaffold — in manual mode the whole scaffold
	// becomes a single reviewable/rollbackable unit (no-op in auto mode)
	await ws.view.checkpoint(`Scaffold ${appId}`);

	return { appId, folder };
}
