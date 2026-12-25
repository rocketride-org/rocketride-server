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
// SCAFFOLD PIPE — the browser scaffold of a new pipeline (plan §9)
// =============================================================================
//
// The browser twin of the SDK's Node-only `scaffoldPipe`, over the workspace
// view (workspace paths; the folder is the defaultPipelinePath setting's,
// pipelines/ unless set): `<dir>/<pipeId>/` holding `<pipeId>.pipe` (the id,
// the display name, the default store block), `README.md` (the SDK's stub)
// and an empty `assets/` — the same files the CLI and VS Code write, so a
// pipeline looks the same wherever it was born. No icon file is written: the
// default block names none.
// =============================================================================

import { defaultStoreBlock, normalizePosixPath, PIPELINE_FORMAT_SCHEMA, pipeReadmeStub } from 'rocketride';
import { getWorkspaceVfs } from '../workspace/vfs/workspace';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The README the scaffold writes beside the pipe, in the pipeline's folder. */
export const SCAFFOLD_README = 'README.md';

/** The folder the scaffold makes beside the pipe for the pipeline's files. */
export const SCAFFOLD_ASSETS = 'assets';

// =============================================================================
// TYPES
// =============================================================================

/** What the scaffold wrote, as workspace paths. */
export interface ScaffoldedPipe {
	/** The pipeline's folder. */
	folder: string;
	/** The `.pipe` file. */
	pipePath: string;
	/** Every file written, in write order. */
	files: string[];
}

// =============================================================================
// SCAFFOLD
// =============================================================================

/**
 * Scaffolds a new pipeline folder in the workspace store.
 *
 * @param dir - The parent folder, a workspace path (e.g. 'pipelines').
 * @param pipeId - The pipeline's short id: the folder and file name AND `project_id`.
 * @param displayName - The pipeline's display name (`name`, the README title).
 * @param project - The untitled document's content; its components ride along.
 * @returns The folder, the pipe's path and the files written.
 * @throws Error when a write fails; the folder THIS call made is removed if it is still empty.
 */
export async function scaffoldPipe(dir: string, pipeId: string, displayName: string, project: unknown): Promise<ScaffoldedPipe> {
	const view = getWorkspaceVfs();
	const folder = dir ? `${dir}/${pipeId}` : pipeId;
	const pipePath = `${folder}/${pipeId}.pipe`;
	const files: string[] = [];
	// Step 1: the folder
	await view.mkdir(folder);
	try {
		// Step 2: the pipe — the untitled document's components stay; the
		// identity and the store block are the scaffold's
		const base = project && typeof project === 'object' && !Array.isArray(project) ? (project as Record<string, unknown>) : {};
		const pipe = { ...base, schema: PIPELINE_FORMAT_SCHEMA, project_id: pipeId, name: displayName, store: defaultStoreBlock(), components: Array.isArray(base.components) ? base.components : [] };
		await view.write(pipePath, `${JSON.stringify(pipe, null, 2)}\n`);
		files.push(pipePath);
		// Step 3: what the block points at — the README — and assets/
		await view.write(`${folder}/${SCAFFOLD_README}`, pipeReadmeStub(displayName));
		files.push(`${folder}/${SCAFFOLD_README}`);
		await view.mkdir(`${folder}/${SCAFFOLD_ASSETS}`);
	} catch (err) {
		// A failed write must leave the name retryable: the folder THIS call
		// made goes if it is still empty (never anyone else's content).
		const left = await view.list(folder).catch(() => null);
		if (left && left.length === 0) await view.delete(folder).catch(() => undefined);
		throw err;
	}
	return { folder, pipePath, files };
}

// =============================================================================
// STARTER README (beside a pipe that was just given the default block)
// =============================================================================

/**
 * Writes the starter README beside a pipe that was just given the default
 * store block outside the scaffold (the Explorer's inline create, a save that
 * stamps a pipe which had none), unless the folder already has that file.
 * The block names `./README.md`, and the file it names exists from the
 * start; an author who wants no README removes the path from the block and
 * deletes the file. A README that is already there is never replaced: two
 * pipes may share a folder and its README.
 *
 * @param pipePath - The pipe's workspace path (`<dir>/<name>.pipe`), wherever it is.
 * @param displayName - The README's title: the pipeline's name, or its file stem.
 * @returns The README's path when this call wrote it, null when one was there.
 * @throws Error when the store refuses the read or the write.
 */
export async function ensurePipeReadme(pipePath: string, displayName: string): Promise<string | null> {
	const rel = normalizePosixPath(defaultStoreBlock().readme ?? '');
	if (!rel) return null;
	const view = getWorkspaceVfs();
	const slash = pipePath.lastIndexOf('/');
	const readme = slash >= 0 ? `${pipePath.slice(0, slash)}/${rel}` : rel;
	if ((await view.stat(readme)) !== null) return null;
	await view.write(readme, pipeReadmeStub(displayName));
	return readme;
}
