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
// =============================================================================

import type { WorkspaceFs } from 'shell';
import { startPipelineDiscovery } from 'shared/tools/pipelines/sidebar/discovery';
import type { IPipelineDiscovery } from 'shared/tools/pipelines/sidebar/discovery';
import type { ProjectEntry } from 'shared/tools/pipelines/sidebar/types';
import type { ServiceClassInfo } from 'shared/tools/pipelines/utils/parse';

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

/**
 * The pipe a rename or delete of a collapsed folder acts on alone, when the
 * folder is not a pipeline bundle. The pane shows any folder holding one
 * pipe as that pipe (the shared collapse), and treats the folder as the
 * pipeline: that holds for a bundle in the pipeline folders (pipelines/, the
 * new-pipeline folder), where the scaffold makes `<id>/<id>.pipe`, but an
 * app's own `pipelines/` folder, or a root holding one pipe, is not the
 * pipeline, and renaming or deleting it would take the app's other files.
 *
 * @param shown - The entries as the pane shows them (collapseBundles).
 * @param path - The path the pane acted on.
 * @param defaultDir - The new-pipeline folder (defaultPipelineDir).
 * @returns The pipe inside, for a collapsed folder outside the pipeline folders; null otherwise (act on the path).
 */
export function pipeOfNonBundle(shown: ProjectEntry[], path: string, defaultDir: string): string | null {
	const entry = shown.find((e) => e.path === path && e.file);
	if (!entry?.file) return null;
	const inPipelineFolders = ['pipelines', defaultDir].some((dir) => path.startsWith(`${dir}/`));
	return inPipelineFolders ? null : entry.file;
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
