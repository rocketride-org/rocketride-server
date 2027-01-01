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
// PACK — the browser source packer (fflate zip of the .appdev working copy)
// =============================================================================

/**
 * Packs one app's working copy into the deploy zip: the VFS tree, verbatim
 * (byte-identical to what the user authored — the pack IS the provenance),
 * in the app-at-root layout the server validates (package.json at the zip
 * root carrying appManifest; no metadata.appRoot needed). The server does
 * the one true bundle; this only serves bytes.
 *
 * The Node app-pack (rocketride/app-pack) stays Node-only by design — this
 * is its browser twin over the store VFS, enforcing the same 50 MB zipped
 * cap the server enforces on receipt. It packs the app folder only, never
 * `appManifest.include`. Requirements (webHost.ts) reads the app through the
 * same appPackIO, so the two agree on what a deploy refuses.
 */

import { zipSync } from 'fflate';
import { isNpmrcFile, npmrcHoldsToken } from 'rocketride';
import type { RocketRideClient } from 'shell';
import { envFileKind } from 'shared/modules/vfs/envFiles';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { checkAppSource, projectListing } from 'shared/tools/appdev';
import type { PackageJsonLike, PreflightIO } from 'shared/tools/appdev';
import { appPath } from './appStore';
import { getWorkspace, type Workspace } from '../../workspace/vfs/workspace';

/** The server's receipt cap on zipped bytes (mirrors _ZIP_MAX_ZIPPED). */
const MAX_ZIP_BYTES = 50 * 1024 * 1024;

/** Store subtrees the pack never carries (derived outputs). */
const SKIP_DIRS = new Set(['node_modules', 'dist', 'build', '.git']);

/** The app-folder-relative path of every file the pack carries. */
async function listPackFiles(view: IWorkspaceFileSystem, folder: string): Promise<string[]> {
	const paths: string[] = [];
	const walk = async (rel: string): Promise<void> => {
		for (const entry of await view.list(rel ? `apps/${folder}/${rel}` : `apps/${folder}`)) {
			const childRel = rel ? `${rel}/${entry.name}` : entry.name;
			if (entry.type === 'dir') {
				if (!SKIP_DIRS.has(entry.name)) await walk(childRel);
			} else if (entry.name !== '.dirmarker') {
				paths.push(childRel);
			}
		}
	};
	await walk('');
	return paths;
}

/**
 * Why the pack refuses one of its files: a `.env` or credentials file, or an
 * `.npmrc` holding a registry credential, is never deployed and never left
 * behind silently.
 *
 * @param folder - The app's folder name under .appdev.
 * @param paths - The files the pack carries.
 * @param read - Reads one of them; omitted, only the names are checked.
 * @returns The refusal, naming the file; null when there is none.
 */
async function packRefusal(folder: string, paths: readonly string[], read?: (rel: string) => Promise<Uint8Array>): Promise<string | null> {
	for (const rel of paths) {
		const path = `apps/${folder}/${rel}`;
		const kind = envFileKind(path);
		if (kind === 'credentials') return `${path} is a credentials file: uploads never include it. Credentials live in Agent Connections; remove the file from the app folder.`;
		if (kind === 'env') return `${path} is a .env file: deploys never include .env files. Credentials live in Agent Connections; remove the file from the app folder.`;
		if (read && isNpmrcFile(path) && npmrcHoldsToken(await read(rel))) {
			return `${path} holds a registry credential (_authToken, _auth or _password): deploys never include one. Credentials live in Agent Connections; remove the line or the file.`;
		}
	}
	return null;
}

/**
 * How the source checks (shared preflight) read an app in the workspace, for
 * Requirements and for the deploy pack alike.
 *
 * @param view - The workspace view the app lives in.
 * @param folder - The app's folder name under .appdev.
 */
export function appPackIO(view: IWorkspaceFileSystem, folder: string): PreflightIO {
	// step: one walk serves every check of a run
	let files: Promise<string[]> | undefined;
	const listed = (): Promise<string[]> => (files ??= listPackFiles(view, folder));
	return {
		fileKind: (rel) => view.stat(`apps/${folder}/${rel}`),
		packs: async (rel) => (await listed()).includes(rel),
		packRefusal: async () => packRefusal(folder, await listed(), async (rel) => new TextEncoder().encode(String(await view.read(`apps/${folder}/${rel}`)))),
		includeExists: async (entry) => (await view.stat(entry)) !== null,
		skipsIncludes: true,
	};
}

/**
 * Packs the app folder into a zip (all files, text and binary — the pack
 * carries user truth verbatim, not just what the design loop edits). An app
 * whose source checks fail (a `.env` file outside the skipped build trees, a
 * declared icon the pack does not carry, a missing include entry) stops the
 * pack with an error naming the fault.
 *
 * @param client - The connected RocketRide client.
 * @param folder - The app's folder name under .appdev.
 * @param ws - The workspace the app lives in (default: the current one; the agent passes its own).
 * @returns The zip bytes, ready for client.deploy.add.
 */
export async function packAppSource(client: RocketRideClient, folder: string, ws: Workspace = getWorkspace()): Promise<Uint8Array> {
	// step: walk through the workspace VIEW (identical to the base once the
	// commit-first gate below holds; one inventory path either way)
	const view = ws.view;
	const paths = await listPackFiles(view, folder);
	const refused = await packRefusal(folder, paths);
	if (refused) throw new Error(refused);
	if (!paths.includes('package.json')) {
		throw new Error('The app folder has no package.json — nothing deployable.');
	}

	// step: D2 — pack operates on COMMITTED files only. With the gate held,
	// the view and the base agree, so the whole tree bulk-reads from the
	// store in one path (binaries included; the raw batch is the documented
	// binary escape hatch — the view contract is text-only).
	const pendingCount = [...view.changedPaths().keys()]
		.filter((vp) => vp === `apps/${folder}` || vp.startsWith(`apps/${folder}/`)).length;
	if (pendingCount > 0) {
		throw new Error(`${pendingCount} uncommitted change(s) in this app — commit them first (status bar: Commit all), then deploy.`);
	}

	const tree: Record<string, Uint8Array> = {};
	for (let i = 0; i < paths.length; i += 256) {
		const chunk = paths.slice(i, i + 256);
		const results = await client.fsReadMany(chunk.map((p) => appPath(folder, p, ws.scope)));
		results.forEach((entry, idx) => {
			if (entry.ok && entry.data) tree[chunk[idx]] = entry.data;
			else throw new Error(`Cannot read ${chunk[idx]}: ${entry.error ?? 'unreadable'}.`);
		});
	}

	// step: the checks Requirements shows, on the bytes the zip carries: the view would answer with an editor's
	// unsaved text, which is not what is deployed. Nothing has been uploaded yet
	const pkg = JSON.parse(new TextDecoder().decode(tree['package.json'])) as PackageJsonLike;
	const packed = new Set(paths);
	const live = appPackIO(view, folder);
	const io: PreflightIO = {
		...live,
		// The view may have changed since the files were listed: the zip carries that list
		fileKind: async (rel) => (packed.has(rel) ? 'file' : live.fileKind(rel)),
		packs: async (rel) => packed.has(rel),
		packRefusal: () => packRefusal(folder, paths, async (rel) => tree[rel]),
	};
	const failed = (await checkAppSource(projectListing(pkg), io)).filter((row) => row.state === 'fail');
	if (failed.length > 0) throw new Error(failed.map((row) => `${row.label}: ${row.note}`).join(' '));

	// step: zip + enforce the transport cap BEFORE any upload
	const zipped = zipSync(tree, { level: 6 });
	if (zipped.byteLength > MAX_ZIP_BYTES) {
		throw new Error(`Packed source is ${(zipped.byteLength / (1024 * 1024)).toFixed(1)} MB zipped — over the 50 MB deploy cap.`);
	}
	return zipped;
}
