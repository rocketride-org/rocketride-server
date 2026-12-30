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
// WEB HOST — the DIRECT-MOUNT IAppBuilderHost over the live client
// =============================================================================

/**
 * The web App Builder host adapter: every accessor/action is a direct SDK
 * call on the shell's live client — no bridge, no RPC lane. This is
 * integration mode #1 from the appdev module's contract ("rocket-ui renders
 * <AppBuilderScreen host={adapter}> where the adapter wraps the live
 * client").
 *
 * Capability shape: no native files, no Code pane — the workspace
 * Explorer + file-editor tabs are the web host's code surface (the dev
 * session still runs headless underneath: its rebuild loop adopts those
 * tabs' saves off the notification bus and re-renders the preview). Debug
 * opens the preview in a NEW browser tab (same-origin — DevTools against
 * the real page), review ladder mirrors the server flavor.
 */

import { ConnectionManager } from 'shell';
import type { RocketRideClient, PrefsStore } from 'shell';
import { createBusAppBuilderHost, projectListing, applyListing, probePackage, runListingPreflight } from 'shared/tools/appdev';
import type { IAppBuilderHost } from 'shared/tools/appdev';
import { watchPlace } from '../../../agent/watch';
import { isStageOn } from '../../mode/stagePlace';
import { getWorkspace } from '../../workspace/vfs/workspace';
import { readAppImageDataUri, readAppPackage, readAppText, writeAppFile, writeAppPackage } from './appStore';
import { openWorkspaceFile } from '../../workspace/vfs/openWorkspaceFile';
import { pickLocalFile } from '../../../utils/pickLocalFile';
import { appPackIO, packAppSource } from './pack';
import type { WebDevSession } from './devSession';

// =============================================================================
// TYPES
// =============================================================================

/** Inputs for {@link createWebAppBuilderHost}. */
export interface WebHostOptions {
	/** The shell's live client. */
	client: RocketRideClient;
	/** The App Builder's UI prefs — the app's partition, `appdev`-scoped. */
	prefs: PrefsStore;
	/** The app id the screen shows. */
	appId: string;
	/** The app's folder name under .appdev. */
	folder: string;
	/** Whether the server runs the review ladder (SaaS). */
	hasReviewLadder: boolean;
	/** The preview URL (informational + the debug tab target). */
	previewUrl: string;
	/** The app's live dev session (null while it boots) — feeds + Code pane. */
	session: WebDevSession | null;
	/** Remount the preview iframe. */
	onReloadPreview: () => void;
	/** Open the linked preview in a new browser tab (the debug verb). */
	onOpenDebugTab: () => void;
	/** Toggle session inheritance for the preview (the Inherit Auth
	 *  checkbox) — the provider owns the session answer. */
	onSetInheritAuth: (inherit: boolean) => void;
}

// =============================================================================
// LISTING WRITE QUEUE
// =============================================================================

/**
 * The pending listing write per app folder. Each read-patch-write of
 * package.json starts after the previous one for the same folder settles, so
 * an Identity save and an Assets save that overlap never read the same
 * manifest and drop each other's patch. The tail lives at module level, not
 * on the host: the provider rebuilds the host whenever the preview URL or the
 * dev session changes, and a save on the new host must still wait for the
 * old host's in-flight write. Folders queue independently of each other.
 */
const listingWrites = new Map<string, Promise<void>>();

/**
 * Runs one listing write after the folder's pending one.
 *
 * @param folder - The app's folder under .appdev.
 * @param work - The read-patch-write.
 * @returns The write's own settlement; a failure is the caller's to report, the queue goes on.
 */
function enqueueListingWrite(folder: string, work: () => Promise<void>): Promise<void> {
	const write = (listingWrites.get(folder) ?? Promise.resolve()).then(work);
	const tail = write.catch(() => undefined);
	listingWrites.set(folder, tail);
	// Step: the entry goes once it is the settled tail, so the map only ever holds in-flight folders
	void tail.then(() => {
		if (listingWrites.get(folder) === tail) listingWrites.delete(folder);
	});
	return write;
}

// =============================================================================
// UPLOAD
// =============================================================================

/**
 * Packs the app's files and uploads them as its next version, whose server build starts by itself. It
 * publishes nothing. In Builder it refuses files the person has not seen running.
 *
 * @param o - The client, the app's folder, and its dev session (null while it boots).
 * @param message - The version's comment, possibly ''.
 * @returns The new version, from the server's reply: a teammate may upload at the same time, so the version
 *   list cannot tell. Undefined when the reply names none.
 * @throws When the app cannot be packed, may not be uploaded yet, or the server refuses it.
 */
export async function uploadAppVersion({ client, folder, session }: Pick<WebHostOptions, 'client' | 'folder' | 'session'>, message: string): Promise<number | undefined> {
	// asked now, so a switch of mode while the files are packed changes nothing
	const fromBuilder = isStageOn();
	session?.pushConsole('log', '[deploy] packing source...');
	const data = await packAppSource(client, folder);
	// Builder's Publish sends what the person saw running; an edit can still land, or a build start or fail, with its screen open or while the files are packed
	const state = fromBuilder ? session?.watch.state : undefined;
	if (fromBuilder && session?.hasUnbuiltChanges) throw new Error('The app changed since you last ran it. Go back to the app, press Run changes, then publish.');
	if (state === 'error') throw new Error('The app did not build, so it was not published. Go back to the app to see why, fix it, then publish.');
	if (state === 'building' || state === 'installing') throw new Error('The app is still building. Publish once it is up.');
	session?.pushConsole('log', `[deploy] uploading ${(data.byteLength / 1024).toFixed(0)} KB...`);
	const reply = await client.deploy.add({ kind: 'app', data, comment: message });
	session?.pushConsole('log', '[deploy] accepted — server build queued.');
	// an app's reply is its version-list row, which the SDK types as a pipeline's
	return (reply?.artifact as { registryVersion?: number } | undefined)?.registryVersion;
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Builds the web IAppBuilderHost for one app document.
 *
 * @param o - See {@link WebHostOptions}.
 * @returns The host adapter AppBuilderScreen mounts.
 */
export function createWebAppBuilderHost(o: WebHostOptions): IAppBuilderHost {
	const { client, appId, folder, hasReviewLadder, previewUrl, session, onReloadPreview, onOpenDebugTab, onSetInheritAuth, prefs } = o;

	return {
		// The SDK half — the brokered client.* ops + realm-local shell:event
		// derivations, shared with every other host (shared/tools/appdev).
		...createBusAppBuilderHost({ bus: ConnectionManager.getInstance(), appId, hasReviewLadder }),

		capabilities: {
			hasNativeFiles: false,
			canDebug: true,
			hasReviewLadder,
		},

		// ── Develop ──────────────────────────────────────────────────────
		// Console/errors/watch ride the dev session: preview consoles and
		// runtime errors forwarded by the embedded shell, linker states as
		// watch status, server build lines merged in by the provider.
		subscribeConsole: session ? (listener) => session.subscribeConsole(listener) : undefined,
		subscribeErrors: session ? (listener) => session.subscribeErrors(listener) : undefined,
		subscribeWatch: session ? (listener) => session.subscribeWatch(listener) : undefined,
		reloadPreview: onReloadPreview,
		// The agent's copy of this app while it uses it, over the Design preview: the same store as the chat's live view.
		agentWatch: watchPlace({ kind: 'design', appId }),
		getPreviewUrl: () => previewUrl,
		// Inherit Auth (parity with the VS Code panel): presence of this
		// member is what makes the shared DesignView render the checkbox.
		setInheritAuth: onSetInheritAuth,
		// Debug = the LINKED preview in a first-class browser tab: the
		// provider adopts the tab as the injection target (same-origin
		// handle), so DevTools debugs the real linked app with sourcemapped
		// VFS frames.
		debug: onOpenDebugTab,
		// App Builder UI prefs — the SAME mechanism every other pref uses
		// (the app's own partition, `appdev` namespace). Reads are
		// synchronous off the mirror, as getPref's contract requires.
		getPref: (key: string) => prefs.get(key),
		setPref: (key: string, value: unknown) => prefs.set(key, value),
		subscribePrefs: (listener: () => void) => prefs.subscribe(listener),

		// ── Deploy — the one SDK member that stays host-specific here:
		// DEPLOY = pack the STORE-VFS source, upload bytes; the server builds
		// the one true bundle (auto-enqueued on receipt). Progress streams
		// back through apaevt_build into the Console pane. ────────────────
		deploy: async (message) => {
			await uploadAppVersion({ client, folder, session }, message);
		},

		// ── Store — the listing IS the .appdev package.json appManifest ──
		loadListing: async () => {
			try {
				return projectListing(await readAppPackage(folder));
			} catch {
				return null;
			}
		},
		saveListing: (draft) => {
			// step: a read that ends after a team switch still writes in the workspace the save started in
			const view = getWorkspace().view;
			return enqueueListingWrite(folder, async () => {
				const pkg = await readAppPackage(folder, view);
				applyListing(pkg, draft);
				await writeAppPackage(folder, pkg, undefined, view);
			});
		},
		runPreflight: async () => {
			// The SHARED tiered bar (one implementation for every host), fed
			// with this host's IO: the deploy pack's own reading of the app +
			// the live dependency probe (the hard gate for Node-only packages).
			const view = getWorkspace().view;
			const io = appPackIO(view, folder);
			let pkg;
			try {
				pkg = await readAppPackage(folder, view);
			} catch {
				return runListingPreflight(null, io);
			}
			return runListingPreflight(projectListing(pkg), {
				...io,
				dependencies: (pkg.dependencies as Record<string, string> | undefined) ?? {},
				probeDependency: (name, range) => probePackage({ name, version: range }),
			});
		},
		// PACKAGE › Assets rides the store VFS: text through the view, images
		// and dropped bytes through the byte escape hatch, the picker is the
		// browser's own dialog, and "Open in editor" is the workspace file tab.
		readAppTextFile: async (relPath) => await readAppText(folder, relPath),
		readAppImageDataUri: async (relPath) => await readAppImageDataUri(folder, relPath),
		writeAppFile: async (relPath, data) => await writeAppFile(folder, relPath, data),
		pickAssetFile: pickLocalFile,
		openAppFile: async (relPath) => {
			if (!(await openWorkspaceFile(`apps/${folder}/${relPath.replace(/^\.\//, '')}`))) throw new Error(`No editor opens ${relPath} in this workspace.`);
		},
	};
}
