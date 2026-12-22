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
// WORKSPACE FILE OPENING — the ONE route table from a path to an editor
// =============================================================================
//
// Every surface that opens a workspace file by path (the workspace Explorer,
// the SCM changes list) routes through here, so "what opens what" is decided
// exactly once:
//
//   **.pipe             → the pipeline canvas (Documents adapter — editable,
//                         saves through the view) for a pipe anywhere under
//                         apps/, nodes/ or pipelines/, by the one document
//                         URI pipelineDocUri gives it; `.pipe` is the one
//                         pipeline spelling (plan §9). A pipe in the
//                         read-only .rocketride/ reference opens as text.
//   apps/<folder>/*.rrapp → the App Builder panel for that app (the .rrapp
//                         is a contentless trigger marker, same as VS Code)
//   **.rrnode           → the Node Designer — SEAM ONLY today: the designer
//                         does not exist yet; when it lands, its static-doc
//                         uri (`node:<id>`) is wired HERE and nowhere else
//   text-shaped files   → the read-only file viewer tab (`file:<path>`)
//   binary/media        → not openable in this surface (explorer-ui is the
//                         store browser with real viewers)
// =============================================================================

import { appSlugOf } from 'rocketride';
import type { Documents } from 'shell';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { getDocs } from '../../../docs';
import { isPipelineFile } from '../projectStore';
import { pipelineDocUri, pipelineViewPath } from '../projectVfs';
import { builderDocKey, readAppPackage } from '../../preview/session/appStore';
import { getMediaInfo } from 'shared/utils/mediaTypes';
import { isWritable } from './workspace';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Media categories the read-only `file:` viewer can present as text. */
const TEXT_CATEGORIES = new Set(['text', 'code', 'json', 'markdown']);

// =============================================================================
// OPEN ROUTING
// =============================================================================

/**
 * Opens a workspace path in its editor. See the file header for the table.
 *
 * @param path - View-relative path (e.g. 'pipelines/a.pipe', 'apps/x/y.ts').
 * @param opts.appByFolder - An .rrapp opens the builder of exactly its folder (builderDocKey), not the first
 *   folder with its manifest id: a link on an agent turn's card, whose folder the agent may have given
 *   another app's id. The Explorer and the Apps list keep the open by id.
 * @returns True when a tab was opened; false when the type has no editor.
 */
export async function openWorkspaceFile(path: string, opts: { appByFolder?: boolean } = {}): Promise<boolean> {
	const docs = getDocs();
	if (!docs) return false;
	const leaf = path.split('/').pop() ?? path;

	// ── Pipeline canvas ──────────────────────────────────────────────────
	// The Documents adapter speaks pipelines-mount-relative URIs; a pipe
	// outside the mount (an app's own) has one too, so every surface that
	// opens it lands on the same tab. Only a pipe the workspace can save
	// opens here: the read-only reference falls through to the text viewer.
	if (isPipelineFile(leaf) && isWritable(path)) {
		await docs.openDocument(pipelineDocUri(path));
		return true;
	}

	// ── App Builder (the .rrapp trigger marker) ──────────────────────────
	// Resolved from the folder's OWN package.json through the view — one
	// read, no dependence on a full store scan succeeding.
	if (leaf.endsWith('.rrapp')) {
		const folder = path.startsWith('apps/') ? path.split('/')[1] : null;
		if (!folder) {
			console.log('[openWorkspaceFile] .rrapp outside apps/<folder>/ — nothing to open:', path);
			return false;
		}
		try {
			const pkg = await readAppPackage(folder);
			const m = (pkg.appManifest ?? {}) as Record<string, unknown>;
			if (typeof m.id !== 'string' || !m.id) {
				console.log('[openWorkspaceFile] package.json has no appManifest.id:', `apps/${folder}/package.json`);
				return false;
			}
			// step: a '/' in the key's id part would read as another folder in the document key (parseBuilderDocKey).
			// An open by folder keys on the id's slug (builderDocKey), as scanApps lists the app, so the slug decides
			// there; an open by id keys on the id as written
			const keyId = opts.appByFolder ? appSlugOf(m.id) : m.id;
			if (!keyId || keyId.includes('/')) {
				console.log('[openWorkspaceFile] appManifest.id has no slug or holds a "/" where the builder key reads it, so the builder is not opened:', `apps/${folder}/package.json`, m.id);
				return false;
			}
			const name = typeof m.name === 'string' && m.name ? m.name : (pkg.name ?? m.id);
			docs.openStaticDocument(`tool:apps/${opts.appByFolder ? builderDocKey(m.id, folder) : m.id}`, name);
			return true;
		} catch (err) {
			console.log('[openWorkspaceFile] could not read the app package for', path, err);
			return false;
		}
	}

	// ── Node Designer seam (.rrnode) ─────────────────────────────────────
	// The designer does not exist yet. When it lands, open its static doc
	// here (`node:<id>`), exactly like the .rrapp branch above.
	if (leaf.endsWith('.rrnode')) {
		console.log('[openWorkspaceFile] node designer not built yet — .rrnode routing is reserved:', path);
		return false;
	}

	// ── Read-only text viewer ────────────────────────────────────────────
	// .svg classifies as 'image' (explorer-ui renders it as one), but it IS
	// XML text — in a dev workspace the source view is the useful one.
	if (TEXT_CATEGORIES.has(getMediaInfo(path).category) || leaf.toLowerCase().endsWith('.svg')) {
		docs.openStaticDocument(`file:${path}`, leaf);
		return true;
	}

	// Binary/media: no in-workspace editor; explorer-ui owns rich viewers.
	return false;
}

// =============================================================================
// RENAME
// =============================================================================

/** The workspace path a tab shows: a text tab's file, or a canvas's pipeline. Null for any other tab, since a page's key can read like a pipeline folder. */
function tabPath(uri: string, isStatic: boolean | undefined): string | null {
	if (uri.startsWith('file:')) return uri.slice('file:'.length);
	return isStatic ? null : pipelineViewPath(uri);
}

/**
 * Discards every pipeline canvas document at or under a workspace path, whatever
 * its dirty state, after the file or folder was deleted: content that lingers
 * would come back if a new file took the same name.
 *
 * @param docs - The app's Documents, or null before it exists.
 * @param path - The deleted workspace path.
 */
export function discardPipelineDocuments(docs: Documents | null, path: string): void {
	if (!docs) return;
	const { documents } = docs.getState();
	for (const [uri, doc] of Object.entries(documents)) {
		if (doc?.static || uri.startsWith('file:')) continue;
		const at = pipelineViewPath(uri);
		if (at === path || at.startsWith(`${path}/`)) docs.discardDocument(uri);
	}
}

/**
 * Renames a workspace file or folder and moves the open tabs at or under it. Unless the view refuses
 * (unsaved changes), the tabs close before the rename awaits anything, so no typing lands on an old
 * path, and reopen afterward on the new paths, or the old ones if the rename failed.
 */
export async function renameWithTabs(view: IWorkspaceFileSystem, docs: Documents | null, from: string, to: string): Promise<void> {
	const under = (path: string) => path === from || path.startsWith(`${from}/`);
	if (!docs || [...view.dirtyPaths()].some(under)) return view.rename(from, to);
	const { editors, documents } = docs.getState();
	const open = new Map<string, string>();
	for (const { documentUri: uri } of Object.values(editors)) {
		const path = tabPath(uri, documents[uri]?.static);
		if (path !== null && under(path)) open.set(uri, path);
	}
	for (const [id, ed] of Object.entries(editors)) if (open.has(ed.documentUri)) docs.closeEditor(id);
	let moved = false;
	try {
		await view.rename(from, to);
		moved = true;
	} finally {
		for (const [uri, path] of open) {
			const at = moved ? to + path.slice(from.length) : path;
			if (uri.startsWith('file:')) docs.openStaticDocument(`file:${at}`, at.split('/').pop() ?? at);
			else await docs.openDocument(pipelineDocUri(at));
		}
	}
}
