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
// PIPE PACKAGE — a workspace pipeline and its README, zipped as deploy.add takes them
// =============================================================================

/**
 * The server makes a pipeline version live only when it holds a real README (`readme_refusal`,
 * packages/ai/src/ai/account/pipe_bundle.py), and the README travels in a zip beside the pipeline.
 * This packs that zip from the run's workspace view, unsaved edits included, and refuses first what
 * the server would refuse at go-live, so a refusal leaves no version behind.
 *
 * The view holds text only (vfsTypes.ts), so a file it could not carry intact, such as a photo, is refused by name.
 */

import { strToU8, zipSync, type Zippable } from 'fflate';
import { defaultStoreBlock, normalizePosixPath, pipeReadmeStub, pipeStoreFiles, validateStoreBlock, type PipeStoreBlock } from 'rocketride';

import { isEnvFile } from '../../vfs/envFiles';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { RefusedError } from '../tools';
import { messageOf, type JsonObject } from './common';
import { envRefusal } from './filesystem';

/** What a refusal over the README tells the model to write. */
const WRITE_README = 'Write it with write_file: what the pipeline does, what to send, what comes back and an example call. Then call deploy.add again.';

/** The files beside the README that are sure to be text, so the view reads them intact. */
const TEXT_FILE = /\.(svg|md|txt|json|csv)$/i;

/** Whether a README is the scaffold's starter text for any title (`_is_starter_readme`, pipe_bundle.py). `text` has `\n` line ends and no outer whitespace. */
function isStarterReadme(text: string): boolean {
	const title = text.split('\n', 1)[0];
	return title.startsWith('# ') && text === pipeReadmeStub(title.slice(2)).trim();
}

/**
 * Packs a pipeline with the README its store block names, and any text file the block or the README names.
 * A pipeline with no store block gets the default one, which names README.md, as the Deploy card's packer gives it.
 *
 * @param path - The `.pipe` file, spelled as `workspacePath` spells it.
 * @param pipeline - What that file holds.
 * @returns The pipeline as it goes into the zip (the server refuses one that differs), and the zip.
 * @throws When the server would refuse to make the version live, or a named file cannot be packed; the message says what to write and where.
 */
export async function packWorkspacePipe(vfs: IWorkspaceFileSystem, path: string, pipeline: JsonObject): Promise<{ pipeline: JsonObject; data: Uint8Array }> {
	const slash = path.lastIndexOf('/');
	const inFolder = (rel: string): string => path.slice(0, slash + 1) + rel;
	const packed: JsonObject = pipeline.store === undefined ? { ...pipeline, store: defaultStoreBlock() } : pipeline;

	let store: PipeStoreBlock;
	try {
		store = validateStoreBlock(packed.store);
	} catch (err) {
		throw new Error(`Nothing was stored: ${messageOf(err)}. Fix the "store" block in ${path}, then call deploy.add again.`);
	}
	if (!store.readme) throw new Error(`Nothing was stored: a pipeline needs a README to go live, and the store block in ${path} names none. Add "readme": "README.md" to that block. If ${inFolder('README.md')} does not exist: ${WRITE_README}`);

	/** One file of the folder as text; a `.env` file is never read, since what is packed is published. */
	const read = async (rel: string, missing: string): Promise<string> => {
		if (isEnvFile(rel)) throw new RefusedError(`deploy.add refused: ${envRefusal(inFolder(rel))}`);
		const content = await vfs.read(inFolder(rel)).catch((err: unknown) => {
			throw new Error(`Nothing was stored: ${inFolder(rel)} could not be read (${messageOf(err)}). ${missing}`);
		});
		if (typeof content !== 'string') throw new Error(`Nothing was stored: ${inFolder(rel)} is not text. ${missing}`);
		return content;
	};

	const readmePath = normalizePosixPath(store.readme);
	const readme = await read(readmePath, `A pipeline needs a README to go live. ${WRITE_README}`);
	const text = readme.replace(/\r\n/g, '\n').trim();
	if (!text || isStarterReadme(text)) throw new Error(`Nothing was stored: a pipeline needs a real README to go live, and ${inFolder(readmePath)} is ${text ? 'still the starter text' : 'empty'}. ${WRITE_README}`);

	const tree: Zippable = { [path.slice(slash + 1)]: strToU8(`${JSON.stringify(packed, null, 2)}\n`), [readmePath]: strToU8(readme) };
	const { declared, referenced } = pipeStoreFiles(store, readme, readmePath);
	for (const rel of [...declared, ...referenced]) {
		if (Object.hasOwn(tree, rel)) continue;
		const drop = `Take ${rel} out of the README or the store block, then call deploy.add again.`;
		if (rel.startsWith('..')) throw new Error(`Nothing was stored: ${rel} is outside the pipeline's folder. ${drop}`);
		if (!isEnvFile(rel) && !TEXT_FILE.test(rel)) throw new Error(`Nothing was stored: ${inFolder(rel)} can't be uploaded from here, only text files can. ${drop}`);
		tree[rel] = strToU8(await read(rel, drop));
	}
	// A fixed entry time, as packNodeFiles has: the same files zip to the same bytes
	return { pipeline: packed, data: zipSync(tree, { level: 6, mtime: new Date(2020, 0, 1) }) };
}
