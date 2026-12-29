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
// SAVED APPROVAL — what an approval let a builder the agent opened run, kept with its document
// =============================================================================

/**
 * A builder the agent opened (a document opened by folder, builderDocKey) runs code from its files only
 * once an approval lets it (devSession.ts). The approval that let a build run is kept with the builder's
 * document: Documents persists a static document's content in the workspace state, which is the signed-in
 * user's own file in their own store, with each team's documents in that team's own slot of it
 * (documentsBinding). So a page reload, a team switch and back, or a new mount of the document finds it
 * again, and closing the document's last tab drops it with the document.
 *
 * What is kept is a fingerprint of exactly the inputs that build read (approvalFingerprint): the modules it
 * links, package.json and the lock file. A session restored with the document runs the files with nothing
 * asked only while their fingerprint is the kept one.
 */

import { appSlugOf } from 'rocketride';
import type { Documents } from 'shell';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { LOCK_FILE } from './deps';

// =============================================================================
// TYPES
// =============================================================================

/**
 * One approval kept with a builder document. This record and its three kinds of approval are new with this
 * version, so no kept approval of an older shape exists and nothing is migrated. A record this version cannot
 * read (another `by`, a missing field) is no approval (savedApprovalOf): the build asks as for unapproved files.
 */
export interface SavedApproval {
	/** The app's folder under apps/ the approval was given in. */
	readonly folder: string;
	/**
	 * Whose approval: `user`, the user's own Approve and run (WebDevSession.approveByUser), which makes the
	 * builder the user's; `chat`, a live turn's boot approval of the folder that the user answered on its card, or
	 * that needed none whatever the settings (their own code, BootApproval `free`); `auto`, one the settings let
	 * through with no card (Auto), which counts only while they still do (savedApprovalCounts). Which it was is what
	 * the approval said of itself (Approvals.confirmBoot), never the settings read afterwards.
	 */
	readonly by: 'user' | 'chat' | 'auto';
	/** approvalFingerprint of the folder's build inputs as that build read them. */
	readonly fingerprint: string;
}

/** Where a session reads and writes the approval kept with its builder document. */
export interface ApprovalSlot {
	/** The kept approval, or null when none is kept. */
	read(): SavedApproval | null;
	/** Keeps `approval` in place of the one kept, or drops it with null. */
	write(approval: SavedApproval | null): void;
}

// =============================================================================
// BUILD INPUTS
// =============================================================================

/** Whether a build links the file as a module (WebDevSession.readSources): TS and TSX sources but declarations, stylesheets and pipelines. */
export function linksAsModule(path: string): boolean {
	return (/\.(ts|tsx)$/.test(path) && !path.endsWith('.d.ts')) || path.endsWith('.css') || path.endsWith('.pipe');
}

/** Whether a build reads the file (its path inside the app folder): a module it links, package.json, or the lock file. */
export function isBuildInput(path: string): boolean {
	return linksAsModule(path) || path === 'package.json' || path === LOCK_FILE;
}

/** Whether the page has said it cannot remember approvals (approvalFingerprint); said once per page. */
let noHashSaid = false;

/**
 * The fingerprint of an app folder's build inputs: a SHA-256 over the folder's name and the text of each
 * build input (isBuildInput), by path. Any other file in `files` is left out; a missing input counts, so
 * a folder with a lock file never matches one without.
 *
 * The browser hashes only in a secure context (https, or http on localhost): a page served over plain http
 * by address has no `crypto.subtle`. There no fingerprint is made, so no approval is kept or matched and a
 * builder the agent opened stays held after a reload until it is approved again. No weaker hash stands in:
 * one that could match changed code would run what nobody approved.
 *
 * @param folder - The app's folder under apps/.
 * @param files - Each file's text, by its path inside the folder.
 * @returns The fingerprint, as lowercase hex; null where the page cannot hash.
 */
export async function approvalFingerprint(folder: string, files: ReadonlyMap<string, string>): Promise<string | null> {
	const subtle = globalThis.crypto?.subtle;
	if (!subtle) {
		if (!noHashSaid) {
			noHashSaid = true;
			console.log('[appdev] approvals of the agent\'s code are not remembered across reloads on this origin: it is not a secure context, so the page cannot fingerprint the files');
		}
		return null;
	}
	const inputs = [...files].filter(([path]) => isBuildInput(path)).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
	const digest = await subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify([folder, inputs])));
	return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

// =============================================================================
// THE DOCUMENT'S SLOT
// =============================================================================

/**
 * The approval a builder document's content holds (`{ approval }`, documentApprovalSlot), or null for any
 * other content. The content comes back from the persisted workspace state, so every field is checked.
 */
export function savedApprovalOf(content: unknown): SavedApproval | null {
	if (typeof content !== 'object' || content === null || !('approval' in content)) return null;
	const approval = content.approval;
	if (typeof approval !== 'object' || approval === null || !('folder' in approval) || !('by' in approval) || !('fingerprint' in approval)) return null;
	const { folder, by, fingerprint } = approval;
	if (typeof folder !== 'string' || (by !== 'user' && by !== 'chat' && by !== 'auto') || typeof fingerprint !== 'string') return null;
	return { folder, by, fingerprint };
}

/**
 * Whether an approval still lets what it covers run with nothing asked: the files a kept approval covers after a
 * reload (WebDevSession.restoreSaved), or the build it let run, linked again by a split, a re-scan or a preview
 * reload. One the user gave (Approve and run, or a card answered) always does. One Auto let through with no card
 * does only while the settings still let the boot of the agent's code through with no card (agentBootLetThrough):
 * after a switch to Ask it is ignored, not dropped, so the build asks as for unapproved files, and a switch back to
 * Auto finds it again.
 *
 * @param by - Whose approval it was (SavedApproval.by).
 * @param autoNow - Whether the settings let the boot of the agent's code through with no card now.
 */
export function savedApprovalCounts(by: SavedApproval['by'], autoNow: boolean): boolean {
	return by !== 'auto' || autoNow;
}

/**
 * Whether the working copy a builder document names is confirmed gone: its folder has no package.json, or the
 * package.json reads and its manifest id is no longer the app's (renamed, removed or invalid). A scan leaves out a
 * folder it could not read too (scanApps), so a folder whose package.json is there but cannot be read now, or a
 * store that cannot be asked, is NOT gone: the approval kept with the document stays until removal is confirmed.
 *
 * @param appId - The app's slug the document was opened for.
 * @param folder - The app's folder under apps/ the document names.
 * @param view - The workspace view to ask (the provider passes the current one).
 * @returns True only when the copy is confirmed gone.
 */
export async function workingCopyGone(appId: string, folder: string, view: Pick<IWorkspaceFileSystem, 'stat' | 'read'>): Promise<boolean> {
	const manifest = `apps/${folder}/package.json`;
	try {
		if ((await view.stat(manifest)) === null) return true;
		// step: the manifest as readAppPackage parses it, through the narrow view this check is given
		const pkg: unknown = JSON.parse(String(await view.read(manifest)));
		const app = typeof pkg === 'object' && pkg !== null && 'appManifest' in pkg ? pkg.appManifest : undefined;
		const id = typeof app === 'object' && app !== null && 'id' in app ? app.id : undefined;
		return typeof id !== 'string' || appSlugOf(id) !== appId;
	} catch (err) {
		// Not confirmed: a store that cannot be asked, or a package.json that cannot be read or parsed now, keeps the approval
		console.log(`[appdev] kept the approval of apps/${folder}: its working copy could not be checked:`, err);
		return false;
	}
}

/**
 * The approval slot of one builder document: its content in Documents, which the workspace persists with the
 * document and drops when its last tab closes. A Documents instance that has gone (a team switch tore the
 * editor area down) reads nothing and keeps nothing, so a session still closing never writes into another
 * team's documents.
 *
 * @param docs - The editor area's Documents.
 * @param uri - The builder document's uri (builderUri, by folder).
 */
export function documentApprovalSlot(docs: Pick<Documents, 'getState' | 'updateContent' | 'destroyed'>, uri: string): ApprovalSlot {
	return {
		read: () => (docs.destroyed ? null : savedApprovalOf(docs.getState().documents[uri]?.content)),
		write: (approval) => {
			if (docs.destroyed || docs.getState().documents[uri] === undefined) return;
			docs.updateContent(uri, approval === null ? null : { approval });
		},
	};
}
