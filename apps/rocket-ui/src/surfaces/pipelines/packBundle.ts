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
// PACK PIPE — the browser packer of one pipeline (plan §9)
// =============================================================================
//
// The browser twin of the SDK's Node-only `packPipe`: packs ONE pipeline from
// the workspace store (wherever the pipe is: pipelines/ is `.projects/` in the
// user's or team's tree, an app's folder is under `.projects/.appdev/`) into
// the deploy zip the DEPLOY card sends beside the pipeline
// dict. Packing is PER PIPE, BY REFERENCE: the pipe file at the zip root
// under its basename, the readme and icon its `store` block declares, and
// every file the README references (markdown images and links, HTML
// `<img src>`), laid out relative to the PIPE's directory. Nothing else in
// the folder is packed; two pipes in one folder are two pipes. Every packed
// pipe carries a `store` block: a pipe saved without one is packed WITH the
// default block (its `readme` kept only when README.md is in the store beside
// the pipe), and the stored file is left as it is. The server reads and
// guards the zip again; this only serves bytes, like the app packer.
// =============================================================================

import { zipSync } from 'fflate';
import type { Zippable } from 'fflate';
import type { RocketRideClient } from 'shell';
import { defaultStoreBlock, normalizePosixPath, pipeStoreFiles, validateStoreBlock } from 'rocketride';
import type { PipeStoreBlock } from 'rocketride';
import { isEnvFile } from 'shared/modules/vfs/envFiles';
import { getStagedWorkspace, workspaceStorePath } from '../workspace/vfs/workspace';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The server's receipt cap on zipped bytes (mirrors _ZIP_MAX_ZIPPED). */
const MAX_ZIP_BYTES = 50 * 1024 * 1024;

/** The readme cap (a store page, not a book) — the Node packer's. */
const MAX_README_BYTES = 1024 * 1024;

/** The icon cap — the Node packer's. */
const MAX_ICON_BYTES = 256 * 1024;

/** The cap on each file the README references — the Node packer's. */
const MAX_REFERENCED_BYTES = 10 * 1024 * 1024;

/** Fixed entry timestamp: two packs of one pipe hash the same. */
const ZIP_EPOCH = new Date(1980, 0, 1, 0, 0, 0);

// =============================================================================
// TYPES
// =============================================================================

/** The packed pipeline: the pipe dict, its listing and the zip. */
export interface PackedPipe {
	/** The packed pipe's JSON (WITH its `store` block) and its display name filled. */
	pipeline: Record<string, unknown> & { name: string };
	/** The validated store block: the pipe's own, or the default block the packer added. */
	store: PipeStoreBlock;
	/** Zip entry paths in zip order: the pipe first, then code-point order. */
	files: string[];
	/** The zip bytes for `client.deploy.add({ pipeline, data })`. */
	data: Uint8Array;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The store path of one file beside the pipe, refused when the file carries
 * a pending change.
 *
 * The pack operates on COMMITTED files only (the app packer's commit-first
 * gate): in manual commit mode a save stages the change in the workspace
 * layer while the store keeps the committed text, so a file with a pending
 * change is refused by name instead of packed stale.
 *
 * @param pipeDir - The pipe's workspace directory (e.g. 'pipelines/chat').
 * @param rel - The file's path relative to the pipe's directory.
 * @returns The file's store path in the active scope.
 * @throws Error naming the file when it carries an uncommitted change.
 */
function committedStorePath(pipeDir: string, rel: string): string {
	const full = pipeDir ? `${pipeDir}/${rel}` : rel;
	if (getStagedWorkspace().changedPaths().has(full)) {
		throw new Error(`${rel} has an uncommitted change — commit it first (status bar: Commit all), then deploy.`);
	}
	return workspaceStorePath(full);
}

/**
 * Reads ONE store file raw (binaries included). The listing carries no sizes
 * and one fsReadMany call is capped at 32 MiB in total while a referenced
 * file may be 10 MiB, so every file goes in a call of its own.
 *
 * @param client - The connected client.
 * @param pipeDir - The pipe's workspace directory.
 * @param rel - The file's path relative to the pipe's directory.
 * @returns The bytes.
 * @throws Error naming the file when it is a `.env` file (never read: what is packed is published), carries an uncommitted change or cannot be read.
 */
async function readOne(client: RocketRideClient, pipeDir: string, rel: string): Promise<Uint8Array> {
	if (isEnvFile(rel)) throw new Error(`${rel} is a .env file: deploys never include one. Take it out of the README or the store block.`);
	const [entry] = await client.fsReadMany([committedStorePath(pipeDir, rel)]);
	if (!entry?.ok || !entry.data) throw new Error(`The pipeline's store listing names ${rel}, but there is no such file beside the pipe (${entry?.error ?? 'unreadable'}).`);
	return entry.data;
}

/**
 * The store block the packer adds to a pipe that has none: the default
 * block, its `readme` kept only when the store holds that file beside the
 * pipe (nobody declared it, so its absence is not an error). It names no
 * icon. The commit-first gate applies to the README as to every packed file.
 *
 * @param client - The connected client.
 * @param pipeDir - The pipe's workspace directory.
 * @returns The block to add.
 * @throws Error naming the README when it carries an uncommitted change.
 */
async function addedStoreBlock(client: RocketRideClient, pipeDir: string): Promise<PipeStoreBlock> {
	const block = defaultStoreBlock();
	if (block.readme !== undefined) {
		const stat = await client.fsStat(committedStorePath(pipeDir, normalizePosixPath(block.readme)));
		if (!stat.exists || stat.type !== 'file') delete block.readme;
	}
	return block;
}

/**
 * Checks a listing path stays inside the pipe's directory tree. The store VFS
 * has no realpath, so containment is judged on the normalised path alone: a
 * leading `..` after normalisation is an escape.
 *
 * @param rel - The normalised path relative to the pipe's directory.
 * @throws Error naming the file when it leaves the directory.
 */
function requireContained(rel: string): void {
	if (rel === '' || rel.split('/')[0] === '..') throw new Error(`${rel || '.'} resolves outside the pipeline's directory; every listed file must sit beside the pipe or below it.`);
}

/**
 * Checks one file against its cap.
 *
 * @param rel - The file's path, for the error.
 * @param bytes - The bytes read.
 * @param cap - The cap in bytes.
 * @throws Error naming the file when it is over the cap.
 */
function requireUnderCap(rel: string, bytes: Uint8Array, cap: number): void {
	if (bytes.byteLength > cap) throw new Error(`${rel} is ${(bytes.byteLength / 1024).toFixed(0)} KB, over the ${(cap / 1024).toFixed(0)} KB cap.`);
}

/**
 * The README as text, refused by name when it is not UTF-8: the SDK packers'
 * rule and sentence. One leading byte-order mark is dropped.
 *
 * @param rel - The file's path, for the error.
 * @param bytes - The bytes read.
 * @returns The text.
 * @throws Error when the bytes are not UTF-8 text (a NUL never is).
 */
function readmeTextOf(rel: string, bytes: Uint8Array): string {
	try {
		if (!bytes.includes(0)) return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
	} catch {
		// Not UTF-8: refused below, by name
	}
	throw new Error(`${rel} is not UTF-8 text: save it as UTF-8 and deploy again`);
}

// =============================================================================
// PACK
// =============================================================================

/**
 * Packs one open pipeline document for deploy.
 *
 * A pipe with a `store` block is packed as its stored bytes. A pipe without
 * one is packed with the default block appended as its last key, serialized
 * with two-space indentation and a trailing newline; the returned dict
 * carries the same block, so the dict and the zip's `.pipe` are one pipeline.
 *
 * @param client - The connected client (raw store reads).
 * @param pipePath - The document's workspace path (`<dir>/<name>.pipe`), under pipelines/ or an app's folder.
 * @returns The pipe dict, its store block and the zip.
 * @throws Error when the pipe is not valid JSON, its `store` block is malformed,
 *   a packed file carries an uncommitted change (manual commit mode), a listed
 *   file is missing, is a `.env` file, escapes the pipe's directory or breaches its cap, the
 *   README is not UTF-8 text, or the zip is over the deploy cap.
 */
export async function packPipe(client: RocketRideClient, pipePath: string): Promise<PackedPipe> {
	// Step 1: the pipe, parsed (the artifact the server snapshots)
	const slash = pipePath.lastIndexOf('/');
	const pipeDir = slash >= 0 ? pipePath.slice(0, slash) : '';
	const pipeName = pipePath.slice(slash + 1);
	const stem = pipeName.endsWith('.pipe') ? pipeName.slice(0, -'.pipe'.length) : pipeName;
	const pipeBytes = await readOne(client, pipeDir, pipeName);
	let parsed: unknown;
	try {
		parsed = JSON.parse(new TextDecoder().decode(pipeBytes));
	} catch (err) {
		throw new Error(`${pipeName} is not valid JSON: ${err instanceof Error ? err.message : String(err)}`);
	}
	if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error(`${pipeName} must hold a JSON object`);
	const pipe = parsed as Record<string, unknown>;

	// Step 2: the store block — every packed pipe carries one. An authored
	// block rides in the stored bytes; a pipe without one is packed with the
	// default block appended, so the zip's .pipe and the dict sent beside it
	// are the same pipeline (the display-name fill stays the dict's alone:
	// the server fills the bundle's name before it compares)
	const authored = pipe.store !== undefined;
	const packedPipe = authored ? pipe : { ...pipe, store: await addedStoreBlock(client, pipeDir) };
	const packedBytes = authored ? pipeBytes : new TextEncoder().encode(`${JSON.stringify(packedPipe, null, 2)}\n`);
	const store = validateStoreBlock(packedPipe.store);
	const pipeline = { ...packedPipe, name: String(pipe.name || stem) } as Record<string, unknown> & { name: string };

	// Step 3: the README (one read) and the files it and the block name
	const readmeRel = store.readme ? normalizePosixPath(store.readme) : null;
	const bytes = new Map<string, Uint8Array>();
	let readmeText: string | null = null;
	if (readmeRel !== null) {
		requireContained(readmeRel);
		const readme = await readOne(client, pipeDir, readmeRel);
		requireUnderCap(readmeRel, readme, MAX_README_BYTES);
		bytes.set(readmeRel, readme);
		readmeText = readmeTextOf(readmeRel, readme);
	}
	const { declared, referenced } = pipeStoreFiles(store, readmeText, readmeRel);
	const iconRel = store.icon ? normalizePosixPath(store.icon) : null;
	for (const rel of [...declared, ...referenced]) {
		if (rel === pipeName || bytes.has(rel)) continue;
		requireContained(rel);
		const data = await readOne(client, pipeDir, rel);
		requireUnderCap(rel, data, rel === iconRel ? MAX_ICON_BYTES : MAX_REFERENCED_BYTES);
		bytes.set(rel, data);
	}

	// Step 4: zip — the pipe first, then code-point order (the Python packer's
	// `sorted()`): two packs of one pipe hash the same in both languages
	const files = [pipeName, ...[...bytes.keys()].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))];
	const tree: Zippable = {};
	tree[pipeName] = [packedBytes, { mtime: ZIP_EPOCH }];
	for (const rel of files.slice(1)) tree[rel] = [bytes.get(rel) as Uint8Array, { mtime: ZIP_EPOCH }];
	const data = zipSync(tree, { level: 6 });
	if (data.byteLength > MAX_ZIP_BYTES) {
		throw new Error(`The pipeline packs to ${(data.byteLength / (1024 * 1024)).toFixed(1)} MB zipped — over the 50 MB deploy cap.`);
	}
	return { pipeline, store, files, data };
}
