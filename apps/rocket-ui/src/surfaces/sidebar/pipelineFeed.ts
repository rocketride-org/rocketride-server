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
// folder is proven its pipeline's bundle, and change the workspace the user
// chose the entry in, never one a team switch made active meanwhile.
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

/**
 * The pane's delete: asks first, then deletes through the view the user chose
 * the entry in and closes its tabs in that view's Documents. A workspace that
 * changed while the question was open is refused, never the new one's entry
 * at the same path deleted.
 *
 * @param bound - The workspace the delete started in.
 * @param target - The workspace path to delete (a file, or a bundle's folder).
 * @param confirm - Asks the user; resolves true to go ahead.
 * @param current - The active workspace now, or null while a switch is under way.
 * @returns True when it deleted, false when the user declined.
 * @throws Error when the workspace changed, or the view refuses the delete.
 */
export async function deleteInWorkspace(bound: IBoundWorkspace, target: string, confirm: () => Promise<boolean>, current: () => IBoundWorkspace | null): Promise<boolean> {
	if (!(await confirm())) return false;
	requireSameWorkspace(bound, current(), 'delete');
	// The view routes by actual kind (files delete, folders remove
	// recursively): one verb covers both
	await bound.view.delete(target);
	// Every open tab at or under the path goes, dirty or not, so stale content
	// does not come back if a new file takes the name; the Documents is the
	// deleted workspace's own, whatever is active now
	discardPipelineDocuments(bound.docs, target);
	return true;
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
