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
// PIPE PACK — the publish unit of a pipeline (plan §9)
// =============================================================================
//
// A pipeline publishes PER PIPE, BY REFERENCE: `packPipe` takes the path of
// one `.pipe` and builds the zip the deploy door takes as `data` beside the
// pipeline dict. The zip holds the pipe itself at the root under its own
// basename, the readme and icon the pipe's `store` block declares, and every
// file the README references (markdown images and links, HTML `<img src>`),
// laid out as they sit relative to the pipe file's directory. There is no
// folder rule: two pipes in one folder are two pipes and may share files.
// Nothing unreferenced is packed; every packed file must really live inside
// the pipe file's directory tree. Every packed pipe carries a `store` block:
// a pipe written without one is packed WITH the default block (its `readme`
// kept only when README.md sits beside the pipe), and the file on disk is
// left as it is. Node.js only, like the app packer; the rules themselves are
// the pure `client/pipe-store.ts`.
// =============================================================================

import * as fs from 'fs';
import * as path from 'path';
import AdmZip from 'adm-zip';
import { refuseUnsafeIntegers } from '../client/json-integers.js';
import { defaultStoreBlock, normalizePosixPath, pipeReadmeStub, pipeStoreFiles, validateStoreBlock } from '../client/pipe-store.js';
import type { PipeStoreBlock } from '../client/pipe-store.js';
import { PIPELINE_FORMAT_SCHEMA } from '../client/types/pipeline.js';
import { envFileRefusal, isEnvFile, isNpmrcFile, npmrcHoldsToken, npmrcTokenRefusal } from './env-files.js';
import { MAX_ICON_BYTES, MAX_README_IMAGE_BYTES } from './scan.js';

// =============================================================================
// TYPES
// =============================================================================

/** The result of {@link packPipe}. */
export interface PackedPipe {
	/** The pipeline dict (the packed `.pipe` JSON, display `name` filled). */
	pipeline: Record<string, unknown>;
	/** The validated store block, always set: the pipe's own, or the default block the packer added. */
	store: PipeStoreBlock | null;
	/** Paths packed, relative to the pipe file's directory, in zip order. */
	files: string[];
	/** The zip bytes to pass as `deploy.add({ kind: 'pipe', pipeline, data })`. */
	data: Uint8Array;
	/** Advisory notes (an undeclared readme). */
	warnings: string[];
}

/** The result of {@link scaffoldPipe}. */
export interface CreatedPipe {
	/** Workspace-relative POSIX path of the created folder. */
	folder: string;
	/** Workspace-relative POSIX path of the `.pipe` file. */
	pipePath: string;
	/** Workspace-relative POSIX paths of the files written. */
	files: string[];
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The readme cap (a store page, not a book). */
export const MAX_PIPE_README_BYTES = 1024 * 1024;

/** Maximum zip entries in a pipe bundle (matches server `_ZIP_MAX_FILES`). */
export const MAX_PIPE_BUNDLE_FILES = 2000;

/** Maximum total unpacked bytes in a pipe bundle (matches server `_ZIP_MAX_UNPACKED`). */
export const MAX_PIPE_BUNDLE_BYTES = 100 * 1024 * 1024;

/** Fixed entry timestamp: two packs of one pipe hash the same. */
const ZIP_EPOCH = new Date(1980, 0, 1, 0, 0, 0);

/** Pipe id grammar: one dot-free address segment (the developer id is attached at deploy). */
const PIPE_ID_RE = /^[A-Za-z0-9_-]+$/;

// =============================================================================
// READS
// =============================================================================

/**
 * Reads one file of the pipe's tree, refusing a path whose real location
 * leaves the pipe file's directory.
 *
 * `fs.readFileSync` follows symlinks: a link inside the tree pointing at a
 * file outside it would pack that file, and a `..` reference would read a
 * sibling's. Every read resolves the real path and requires it under the
 * real directory of the pipe. The size is checked BEFORE the read, so an
 * oversized file is reported, never loaded.
 *
 * @param pipeDir - The pipe file's directory.
 * @param rel - The path relative to it (posix).
 * @param cap - The role's byte cap (readme, icon, or any referenced file).
 * @param remaining - Remaining unpacked-byte budget for the bundle, if enforced.
 * @returns The bytes.
 * @throws Error naming the path when it is missing, not a file, outside, or over its cap (or the bundle's unpacked-byte cap).
 */
function readContained(pipeDir: string, rel: string, cap: number, remaining?: number): Buffer {
	if (rel.split('/')[0] === '..') throw new Error(`${rel} resolves outside the pipe file's directory`);
	if (isEnvFile(rel)) throw new Error(envFileRefusal(rel));
	const root = fs.realpathSync(pipeDir);
	const abs = path.join(pipeDir, ...rel.split('/'));
	if (!fs.existsSync(abs)) throw new Error(`${rel} does not exist beside the pipe`);
	const real = fs.realpathSync(abs);
	if (!real.startsWith(root + path.sep)) throw new Error(`${rel} resolves outside the pipe file's directory`);
	const realRel = path.relative(root, real).split(path.sep).join('/');
	if (isEnvFile(realRel)) throw new Error(envFileRefusal(realRel));
	const stat = fs.statSync(real);
	if (!stat.isFile()) throw new Error(`${rel} is not a file`);
	if (stat.size > cap) throw new Error(`${rel} exceeds ${cap} bytes`);
	if (remaining !== undefined && stat.size > remaining) throw new Error(`pipe bundle exceeds the ${MAX_PIPE_BUNDLE_BYTES}-byte unpacked limit`);
	const data = fs.readFileSync(real);
	const npmrcName = isNpmrcFile(realRel) ? realRel : isNpmrcFile(rel) ? rel : undefined;
	if (npmrcName !== undefined && npmrcHoldsToken(data)) throw new Error(npmrcTokenRefusal(npmrcName));
	return data;
}

/**
 * The README as text, refused by name when it is not UTF-8. The three packers
 * (this one, Python's and the web editor's) refuse the same bytes with the
 * same sentence. A NUL is valid UTF-8 and never text: it is what UTF-16 looks
 * like when read as UTF-8. One leading byte-order mark is dropped, so a
 * `[label]: path` on the first line still counts as a reference.
 *
 * @param rel - The path relative to the pipe file's directory, for the error.
 * @param data - The file's bytes.
 * @returns The text.
 * @throws Error when the bytes are not UTF-8 text.
 */
function readmeTextOf(rel: string, data: Buffer): string {
	try {
		if (!data.includes(0)) return new TextDecoder('utf-8', { fatal: true }).decode(data);
	} catch {
		// Not UTF-8: refused below, by name
	}
	throw new Error(`${rel} is not UTF-8 text: save it as UTF-8 and deploy again`);
}

// =============================================================================
// PACK
// =============================================================================

/**
 * The store block the packer adds to a pipe that has none: the default
 * block, its `readme` kept only when that file sits beside the pipe (nobody
 * declared it, so its absence is not an error). It names no icon.
 *
 * @param pipeDir - The pipe file's directory.
 * @returns The block to add.
 */
function addedStoreBlock(pipeDir: string): PipeStoreBlock {
	const block = defaultStoreBlock();
	if (block.readme !== undefined) {
		const readme = path.join(pipeDir, ...normalizePosixPath(block.readme).split('/'));
		if (!fs.existsSync(readme) || !fs.statSync(readme).isFile()) delete block.readme;
	}
	return block;
}

/**
 * Packs one pipeline into the deploy zip.
 *
 * Entries: the `.pipe` at the root under its own basename, then — in
 * code-point order — the declared readme and icon and every file the README
 * references, each at its path relative to the pipe file's directory.
 *
 * A pipe with a `store` block is packed as its bytes on disk. A pipe without
 * one is packed with the default block appended as its last key, serialized
 * with two-space indentation and a trailing newline; the returned dict
 * carries the same block, so the dict and the zip's `.pipe` are one pipeline.
 *
 * @param pipePath - The `.pipe` file.
 * @returns The pipeline dict, the store block, the zip, and any warnings.
 * @throws Error when the path is not a `.pipe`, the JSON is invalid, the
 *   store block is invalid, a declared or referenced file is missing or
 *   resolves outside the pipe's directory, the README is not UTF-8 text, or
 *   a cap is breached.
 */
export function packPipe(pipePath: string): PackedPipe {
	// Step 1: the pipe, parsed (the artifact the server snapshots)
	const base = path.basename(pipePath);
	if (!base.endsWith('.pipe')) throw new Error(`${pipePath} is not a .pipe file`);
	if (!fs.existsSync(pipePath) || !fs.statSync(pipePath).isFile()) throw new Error(`${pipePath} does not exist`);
	const pipeDir = path.dirname(pipePath);
	const pipeBytes = fs.readFileSync(pipePath);
	let pipeText: string;
	let parsed: unknown;
	try {
		pipeText = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(pipeBytes);
		parsed = JSON.parse(pipeText);
	} catch (err) {
		throw new Error(`${base} is not valid JSON: ${err instanceof Error ? err.message : String(err)}`);
	}
	// An integer JSON.parse cannot hold exactly is refused rather than rounded. The zip carries
	// the pipe's OWN BYTES while the dict sent beside it is parsed from those bytes, so a rounded
	// literal makes the two disagree about the pipeline they describe -- and the zip, with the
	// exact digits, is what the server snapshots. Checked on the text, because after the parse
	// the original digits are gone.
	refuseUnsafeIntegers(pipeText, base);
	if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error(`${base} must hold a JSON object`);
	const pipe = parsed as Record<string, unknown>;
	const stem = base.slice(0, -'.pipe'.length);

	// Step 2: the store block — every packed pipe carries one. An authored
	// block rides in the file's own bytes; a pipe without one is packed with
	// the default block appended, so the zip's .pipe and the dict sent beside
	// it are the same pipeline (the display-name fill stays the dict's alone:
	// the server fills the bundle's name before it compares)
	const authored = pipe.store !== undefined;
	const packedPipe = authored ? pipe : { ...pipe, store: addedStoreBlock(pipeDir) };
	const packedBytes = authored ? pipeBytes : Buffer.from(`${JSON.stringify(packedPipe, null, 2)}\n`, 'utf8');
	const store = validateStoreBlock(packedPipe.store);
	const pipeline: Record<string, unknown> = { ...packedPipe, name: String(pipe.name || stem) };
	const warnings: string[] = [];
	if (!store.readme) warnings.push('store.readme is not declared, so the listing has no page');

	// Step 3: the declared files, each under its cap (checked before the read),
	// while enforcing the deploy door's whole-bundle entry and unpacked-byte caps
	let totalBytes = packedBytes.length;
	if (totalBytes > MAX_PIPE_BUNDLE_BYTES) throw new Error(`pipe bundle exceeds the ${MAX_PIPE_BUNDLE_BYTES}-byte unpacked limit`);
	const entries = new Map<string, Buffer>();
	const stage = (rel: string, cap: number): Buffer => {
		const existing = entries.get(rel);
		if (existing === undefined && 1 + entries.size >= MAX_PIPE_BUNDLE_FILES) {
			throw new Error(`pipe bundle contains too many files (> ${MAX_PIPE_BUNDLE_FILES})`);
		}
		const prevSize = existing?.length ?? 0;
		const remaining = MAX_PIPE_BUNDLE_BYTES - (totalBytes - prevSize);
		const bytes = readContained(pipeDir, rel, cap, remaining);
		const newTotal = totalBytes - prevSize + bytes.length;
		if (newTotal > MAX_PIPE_BUNDLE_BYTES) {
			throw new Error(`pipe bundle exceeds the ${MAX_PIPE_BUNDLE_BYTES}-byte unpacked limit`);
		}
		entries.set(rel, bytes);
		totalBytes = newTotal;
		return bytes;
	};

	const readmeRel = store.readme ? normalizePosixPath(store.readme) : null;
	let readmeText: string | null = null;
	if (readmeRel) {
		const readme = stage(readmeRel, MAX_PIPE_README_BYTES);
		readmeText = readmeTextOf(readmeRel, readme);
	}
	if (store.icon) {
		const iconRel = normalizePosixPath(store.icon);
		stage(iconRel, MAX_ICON_BYTES);
	}

	// Step 4: the README's references, resolved against the README and laid
	// out relative to the pipe; a reference that escapes upward is refused
	// by the containment read, by name, and so is another .pipe at the root
	// (the door takes exactly one)
	for (const rel of pipeStoreFiles(store, readmeText, readmeRel).referenced) {
		if (entries.has(rel) || rel === base) continue;
		if (rel.endsWith('.pipe') && !rel.includes('/')) throw new Error(`${rel} is another pipeline at the root: a README may not reference a sibling .pipe`);
		stage(rel, MAX_README_IMAGE_BYTES);
	}

	// Step 5: the zip — pipe first, then code-point order (the Python
	// packer's `sorted()`), fixed timestamps: identical bytes on every pack.
	// Without `noSort` the library writes the entries in the computer's own
	// language order, whatever order they were added in
	const zip = new AdmZip(undefined, { noSort: true });
	const files: string[] = [];
	const add = (rel: string, bytes: Buffer): void => {
		zip.addFile(rel, bytes);
		const entry = zip.getEntry(rel);
		if (entry) entry.header.time = ZIP_EPOCH;
		files.push(rel);
	};
	add(base, packedBytes);
	// `<` compares UTF-16 units, which puts an emoji before U+FF5E; the bytes of UTF-8 sort by code point
	for (const rel of [...entries.keys()].sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)))) add(rel, entries.get(rel) as Buffer);
	return { pipeline, store, files, data: new Uint8Array(zip.toBuffer()), warnings };
}

// =============================================================================
// SCAFFOLD (a new pipeline)
// =============================================================================

/**
 * Scaffolds a new pipeline — the ONE scaffold behind `rocketride pipe new`
 * and `client.deploy.createPipe()`. Writes `<dir>/<pipeId>/<pipeId>.pipe`
 * with the default `store` block, a `README.md` stub, and an empty `assets/`
 * directory. No icon file is written: the default block names none.
 *
 * @param workspaceRoot - The workspace folder that owns `<dir>`.
 * @param pipeId - The pipeline id: one dot-free segment of letters, digits,
 *   `_` or `-` (the deploying organization's developer id is attached at
 *   deploy, never written into the file).
 * @param options.name - Display name (default, and when empty: the id).
 * @param options.dir - The pipelines directory, relative to the workspace
 *   (default `pipelines`).
 * @returns The created folder, pipe path and files, workspace-relative.
 * @throws Error on an invalid id, a `dir` that resolves outside the
 *   workspace, or an output file that already exists.
 */
export function scaffoldPipe(workspaceRoot: string, pipeId: string, options: { name?: string; dir?: string } = {}): CreatedPipe {
	// step: identity — validate before touching disk
	if (!PIPE_ID_RE.test(pipeId)) throw new Error(`Pipeline id "${pipeId}" is invalid — one dot-free segment of letters, digits, _ or -.`);
	const dir = normalizePosixPath(options.dir ?? 'pipelines') || 'pipelines';
	const folderRel = `${dir}/${pipeId}`;
	const folderAbs = path.join(path.resolve(workspaceRoot), ...folderRel.split('/'));
	// step: containment — `dir` is workspace-relative by contract; a `..` or
	// a symlink that leaves the workspace is refused before any write
	const rootReal = realpathOfTarget(path.resolve(workspaceRoot));
	const folderReal = realpathOfTarget(folderAbs);
	if (folderReal === rootReal || !folderReal.startsWith(rootReal + path.sep)) throw new Error(`"${folderRel}" must resolve to a folder inside the workspace.`);
	const pipeRel = `${folderRel}/${pipeId}.pipe`;

	// step: the files — components first (the layout the editor expects),
	// identity and the listing block after
	// An empty name falls back to the id too, as in the Python scaffold: a blank name would leave the README heading empty
	const name = options.name || pipeId;
	const pipe = { components: [], schema: PIPELINE_FORMAT_SCHEMA, project_id: pipeId, name, description: '', store: defaultStoreBlock() };
	const files: Array<[string, string]> = [
		[`${pipeId}.pipe`, `${JSON.stringify(pipe, null, 2)}\n`],
		['README.md', pipeReadmeStub(name)],
	];
	// step: every output is checked before the first write, and each is
	// created exclusively — an existing README is never replaced (two pipes
	// may share a folder; a fresh scaffold in an empty one is fine)
	for (const [rel] of files) {
		if (fs.existsSync(path.join(folderAbs, rel))) throw new Error(`"${folderRel}/${rel}" already exists — pick another id or remove the file.`);
	}
	fs.mkdirSync(path.join(folderAbs, 'assets'), { recursive: true });
	for (const [rel, content] of files) fs.writeFileSync(path.join(folderAbs, rel), content, { flag: 'wx' });
	return { folder: folderRel, pipePath: pipeRel, files: files.map(([rel]) => `${folderRel}/${rel}`) };
}

/**
 * The real path of a target that may not exist yet: the real path of its
 * nearest existing ancestor, plus the part below it (what Python's
 * `os.path.realpath` does for a missing tail).
 *
 * @param target - An absolute path.
 * @returns The resolved absolute path.
 */
function realpathOfTarget(target: string): string {
	let existing = target;
	while (!fs.existsSync(existing)) {
		const parent = path.dirname(existing);
		if (parent === existing) return target;
		existing = parent;
	}
	return path.join(fs.realpathSync(existing), path.relative(existing, target));
}
