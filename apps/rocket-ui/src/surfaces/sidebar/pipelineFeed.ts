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
// PIPELINE FEED — the Pipelines pane's entries, as VS Code finds them
// =============================================================================
//
// The pane lists every `.pipe` in the workspace, wherever it is, by its
// workspace path: the SHARED discovery (startPipelineDiscovery, the loop the
// VS Code host runs) over this host's workspace view, so staged
// (uncommitted) files and the agent's writes are listed, and every change
// the view announces rescans. Two things are this host's own:
//
//   - dot-directories at the workspace root (`.rocketride/`, the read-only
//     reference) are other surfaces' trees: they are never searched;
//   - the folders under the new-pipeline folder are listed too, empty ones
//     included, so a folder the pane creates shows before a pipe is in it.
//
// The pane's rename and delete act on a collapsed folder whole only when the
// folder is proven its pipeline's bundle (a delete proves it again after the
// question), and change the workspace the user chose the entry in, never one
// a team switch made active meanwhile (a rename's two steps share one).
//
// Builder's sidebar is drawn anew on a mode switch: keptRows holds its last
// lists for that, each under the account and workspace it was read for.
// =============================================================================

import type { Documents, WorkspaceFs } from 'shell';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { startPipelineDiscovery } from 'shared/tools/pipelines/sidebar/discovery';
import type { IPipelineDiscovery } from 'shared/tools/pipelines/sidebar/discovery';
import type { ProjectEntry } from 'shared/tools/pipelines/sidebar/types';
import type { ServiceClassInfo } from 'shared/tools/pipelines/utils/parse';
import { SCAFFOLD_ASSETS, SCAFFOLD_README } from '../pipelines/scaffoldPipe';
import { discardPipelineDocuments } from '../workspace/vfs/openWorkspaceFile';

/**
 * Whether a workspace path is in a dot-directory at the workspace root.
 *
 * @param path - A workspace path ('.rocketride/docs/x.md', 'apps/a/b.pipe').
 * @returns True when its first segment starts with '.'.
 */
export function inRootDotTree(path: string): boolean {
	return path.replace(/^\/+/, '').startsWith('.');
}

/**
 * The workspace capability with the root dot-directories left out of every
 * search. Everything else is the capability's own.
 *
 * @param fs - The workspace capability.
 * @returns The same capability, searching outside the root dot-directories only.
 */
export function withoutRootDotTrees(fs: WorkspaceFs): WorkspaceFs {
	const findFiles = async (include: string, exclude?: string): Promise<string[]> => (await fs.findFiles(include, exclude)).filter((path) => !inRootDotTree(path));
	// A proxy, not a copy: the capability may be a class instance whose
	// methods need their own receiver
	return new Proxy(fs, {
		get: (target, key) => {
			if (key === 'findFiles') return findFiles;
			const value: unknown = Reflect.get(target, key);
			return typeof value === 'function' ? (value as (...args: unknown[]) => unknown).bind(target) : value;
		},
	});
}

/**
 * The folders below a folder, from the view's inventory, as pane entries.
 *
 * @param inventory - The view's entries (files and folders).
 * @param dir - The folder, a workspace path.
 * @returns One `dir` entry per folder strictly below it.
 */
export function foldersUnder(inventory: ReadonlyArray<{ path: string; type: 'file' | 'dir' }>, dir: string): ProjectEntry[] {
	return inventory.filter((e) => e.type === 'dir' && e.path.startsWith(`${dir}/`)).map((e) => ({ path: e.path, type: 'dir' as const }));
}

/**
 * Where the pane creates a new pipeline or folder: a path the tree gave
 * inside a folder stays there (the folder it was invoked on); a bare name,
 * typed with no folder chosen, goes in the new-pipeline folder, as a new
 * pipeline does in VS Code.
 *
 * @param path - The path the tree gave.
 * @param defaultDir - The new-pipeline folder (defaultPipelineDir).
 * @returns The workspace path to create.
 */
export function placeNewEntry(path: string, defaultDir: string): string {
	return path.includes('/') ? path : `${defaultDir}/${path}`;
}

/** One entry of a folder's own listing (the view's list). */
export interface IListedEntry {
	name: string;
	type: 'file' | 'dir';
}

/**
 * Whether a folder is its pipeline's own bundle: the evidence a rename or
 * delete of the whole folder needs. It is named for its pipe
 * (`<id>/<id>.pipe`, as scaffoldPipe makes it), it is not a root, and it
 * holds nothing beside the pipe that the scaffold does not write (README.md,
 * assets/). Where the folder is proves nothing: an app's `pipelines/` folder
 * holding one pipe is the app's, even when it is the new-pipeline folder, and
 * its other files are not the pipeline's.
 *
 * @param folder - The folder, a workspace path.
 * @param pipe - The pipe the pane shows the folder as, a workspace path.
 * @param listing - The folder's own entries.
 * @returns True only for a folder shaped as the scaffold makes a bundle.
 */
export function isPipelineBundle(folder: string, pipe: string, listing: ReadonlyArray<IListedEntry>): boolean {
	const slash = folder.lastIndexOf('/');
	const pipeName = `${folder.slice(slash + 1)}.pipe`;
	if (slash <= 0 || pipe !== `${folder}/${pipeName}`) return false;
	if (!listing.some((e) => e.type === 'file' && e.name === pipeName)) return false;
	return listing.every((e) => (e.type === 'file' ? e.name === pipeName || e.name === SCAFFOLD_README : e.name === SCAFFOLD_ASSETS));
}

/**
 * The pipe a rename or delete of a collapsed folder acts on alone, when the
 * folder is not its pipeline's bundle. The pane shows any folder holding one
 * pipe as that pipe (the shared collapse); only a folder the listing proves a
 * bundle (isPipelineBundle) is renamed or deleted whole. A listing that fails
 * proves nothing, so the pipe alone is acted on.
 *
 * @param shown - The entries as the pane shows them (collapseBundles).
 * @param path - The path the pane acted on.
 * @param list - Lists one folder of the workspace the action is in.
 * @returns The pipe inside, for a collapsed folder that is not a bundle; null otherwise (act on the path).
 */
export async function pipeOfNonBundle(shown: ProjectEntry[], path: string, list: (dir: string) => Promise<ReadonlyArray<IListedEntry>>): Promise<string | null> {
	const entry = shown.find((e) => e.path === path && e.file);
	if (!entry?.file) return null;
	const listing = await list(path).catch(() => null);
	return listing && isPipelineBundle(path, entry.file, listing) ? null : entry.file;
}

// =============================================================================
// WORKSPACE BINDING — a pane action changes the workspace it started in
// =============================================================================

/** The workspace a pane action started in: the view it changes and the Documents over that view. */
export interface IBoundWorkspace {
	view: IWorkspaceFileSystem;
	docs: Documents | null;
}

/**
 * Refuses a change when the workspace it was chosen in is no longer the
 * active one (a team switch while a confirmation or a listing was pending):
 * the same path may name another entry in the new workspace.
 *
 * @param bound - The workspace the action started in.
 * @param current - The active workspace now, or null while a switch is under way.
 * @param action - The action, for the message ('delete', 'rename').
 * @throws Error saying nothing was changed, when the workspace changed.
 */
export function requireSameWorkspace(bound: IBoundWorkspace, current: IBoundWorkspace | null, action: string): void {
	if (!current || current.view !== bound.view || current.docs !== bound.docs) {
		throw new Error(`The workspace changed while the ${action} was waiting, so nothing was changed. Try again in this workspace.`);
	}
}

/** What the pane's delete of an entry acts on, as the user is asked to confirm it. */
export interface IDeleteScope {
	/** The workspace path to delete: a pipe, a plain path, or a bundle's folder. */
	target: string;
	/** For a collapsed folder deleted whole: the pipe it was proven the bundle of. */
	bundleOf?: string;
}

/**
 * What a delete of a pane entry acts on: a collapsed folder proven its
 * pipeline's bundle is deleted whole and carries the pipe it was proven for,
 * so the delete can prove it again after the question; a collapsed folder
 * that is not a bundle is its pipe alone; anything else is itself.
 *
 * @param shown - The entries as the pane shows them (collapseBundles).
 * @param path - The path the pane acted on.
 * @param list - Lists one folder of the workspace the delete is in.
 * @returns The target, with the bundle's pipe when the target is a bundle's folder.
 */
export async function deleteScope(shown: ProjectEntry[], path: string, list: (dir: string) => Promise<ReadonlyArray<IListedEntry>>): Promise<IDeleteScope> {
	const pipeOnly = await pipeOfNonBundle(shown, path, list);
	if (pipeOnly) return { target: pipeOnly };
	const collapsed = shown.find((e) => e.path === path && e.file);
	return collapsed?.file ? { target: path, bundleOf: collapsed.file } : { target: path };
}

/**
 * Refuses a whole-folder delete when the folder is no longer the bundle the
 * user confirmed: a file another editor, the agent or a workspace operation
 * added while the question was open is not the pipeline's, and is never
 * deleted with it. A listing that fails proves nothing, so it refuses too.
 *
 * @param list - Lists one folder of the workspace the delete is in.
 * @param folder - The folder the user confirmed deleting, a workspace path.
 * @param pipe - The pipe it was proven the bundle of, a workspace path.
 * @throws Error saying nothing was deleted, when the folder is not that bundle now.
 */
export async function requireStillBundle(list: (dir: string) => Promise<ReadonlyArray<IListedEntry>>, folder: string, pipe: string): Promise<void> {
	const listing = await list(folder).catch(() => null);
	if (!listing || !isPipelineBundle(folder, pipe, listing)) {
		throw new Error(`"${folder}" changed while the delete was waiting: it no longer holds only its pipeline's files, so nothing was deleted. Look at the folder and try again.`);
	}
}

/**
 * The pane's delete: asks first, then deletes through the view the user chose
 * the entry in and closes its tabs in that view's Documents. A workspace that
 * changed while the question was open is refused, never the new one's entry
 * at the same path deleted; so is a bundle's folder that no longer holds
 * only what the user confirmed deleting.
 *
 * @param bound - The workspace the delete started in.
 * @param target - The workspace path to delete (a file, or a bundle's folder).
 * @param confirm - Asks the user; resolves true to go ahead.
 * @param current - The active workspace now, or null while a switch is under way.
 * @param bundleOf - When `target` is a bundle's folder: the pipe it was proven the bundle of (deleteScope).
 * @returns True when it deleted, false when the user declined.
 * @throws Error when the workspace changed, the folder is no longer that bundle, or the view refuses the delete.
 */
export async function deleteInWorkspace(bound: IBoundWorkspace, target: string, confirm: () => Promise<boolean>, current: () => IBoundWorkspace | null, bundleOf?: string): Promise<boolean> {
	if (!(await confirm())) return false;
	requireSameWorkspace(bound, current(), 'delete');
	if (bundleOf !== undefined) {
		// The folder is proven again, through the view it is deleted in, after
		// the question: what the user confirmed is what goes, or nothing does
		await requireStillBundle((dir) => bound.view.list(dir), target, bundleOf);
		requireSameWorkspace(bound, current(), 'delete');
	}
	// The view routes by actual kind (files delete, folders remove
	// recursively): one verb covers both
	await bound.view.delete(target);
	// Every open tab at or under the path goes, dirty or not, so stale content
	// does not come back if a new file takes the name; the Documents is the
	// deleted workspace's own, whatever is active now
	discardPipelineDocuments(bound.docs, target);
	return true;
}

/**
 * What a collapsed rename's first step (the pipe) leaves for its second (the
 * folder). The pane renames a collapsed bundle in two host calls; this record
 * binds the second to the first: the folder is renamed only when the pipe
 * was, only when the folder was proven the pipeline's bundle, and only in the
 * workspace the pipe was renamed in.
 */
export interface IPipeRenameRecord {
	/** The collapsed folder the pipe is in, a workspace path. */
	folder: string;
	/** The pipe's new path once it was renamed; null until then (a pipe rename that failed or was refused). */
	pipe: string | null;
	/** Whether the folder was proven the pipeline's bundle, in the workspace the pipe was renamed in. */
	bundle: boolean;
	/** The workspace the pipe was renamed in; null until it was. */
	bound: IBoundWorkspace | null;
}

/**
 * The second step of a collapsed rename (the folder), from the record its
 * first step (the pipe) left. The record is the first step's and no one
 * else's: the caller takes it once, before this call, whatever this returns.
 *
 * @param record - The record the first step left, or null.
 * @param path - The path this call renames.
 * @param current - The active workspace now, or null while a switch is under way.
 * @returns null when the record is not this call's (none, or another folder): the call is judged as itself;
 *   'skip' when the folder keeps its name (not a bundle, or the pipe was not renamed);
 *   otherwise the workspace the pipe was renamed in, which the folder is renamed in.
 * @throws Error saying the pipe was renamed but its folder was not, when that workspace is no longer the active one.
 */
export function folderStepOfRename(record: IPipeRenameRecord | null, path: string, current: IBoundWorkspace | null): IBoundWorkspace | 'skip' | null {
	if (!record || record.folder !== path) return null;
	if (!record.bundle || !record.pipe || !record.bound) return 'skip';
	const bound = record.bound;
	if (!current || current.view !== bound.view || current.docs !== bound.docs) {
		throw new Error(`The pipe was renamed to "${record.pipe}", but its folder "${record.folder}" was not: the workspace changed between the two steps. Switch back to that workspace and rename the folder to finish.`);
	}
	return bound;
}

/**
 * Whose lists the sidebar shows: the person, their organization and the workspace (a team's, or their own).
 *
 * @param account - The connected account.
 * @param workspaceKey - The workspace's scopeKey.
 * @returns The key their rows are kept under; null while there is no account, when none are kept.
 */
export function rowsKeyOf(account: { userId?: string; organization?: { id?: string } | null } | null | undefined, workspaceKey: string): string | null {
	return account?.userId ? JSON.stringify([account.userId, account.organization?.id ?? '', workspaceKey]) : null;
}

/** The last rows of one list, under the key they were read for: another key's are never answered. */
export function keptRows<T>(): { read(key: string | null): T | null; keep(key: string | null, rows: T): void } {
	let kept: { key: string; rows: T } | null = null;
	return {
		read: (key) => (kept && kept.key === key ? kept.rows : null),
		keep: (key, rows) => {
			if (key !== null) kept = { key, rows };
		},
	};
}

/** What the feed needs beyond the workspace capability. */
export interface IPipelineFeedOptions {
	/** The current service catalog (source detection, titles); undefined until it arrives. */
	getServices(): Record<string, ServiceClassInfo> | undefined;
	/** The folder entries to list beside the pipes, read when each scan lands. */
	folders(): ProjectEntry[];
}

/**
 * Starts the pane's feed: the shared discovery over the workspace, root
 * dot-directories left out, with the folder entries added to each result.
 *
 * @param fs - The workspace capability (the staged view, over the host's fs ops).
 * @param options - The catalog accessor and the folder entries.
 * @param onEntries - Receives each fresh entry list, sorted by path.
 * @returns The discovery's handle: refresh (a catalog-only refresh passes reparse false) and stop.
 */
export function startPipelineFeed(fs: WorkspaceFs, options: IPipelineFeedOptions, onEntries: (entries: ProjectEntry[]) => void): IPipelineDiscovery {
	return startPipelineDiscovery(withoutRootDotTrees(fs), { getServices: () => options.getServices() }, (files) => {
		const listed = new Set(files.map((e) => e.path));
		const folders = options.folders().filter((e) => !listed.has(e.path));
		onEntries([...files, ...folders].sort((a, b) => a.path.localeCompare(b.path, undefined, { sensitivity: 'base' })));
	});
}
