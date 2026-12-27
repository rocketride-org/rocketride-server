/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * File-store commands: `store dir/type/write/rm/mkdir/stat`.
 *
 * Thin wrappers over the client's fs* methods with DOS-dir-style listing
 * output (kept byte-compatible with the Python CLI's `store dir`).
 */

import * as fs from 'fs';
import { Command } from 'commander';
import { addConnectionOptions, connectClient, formatWhen, runCliCommand } from '../common';
import type { RocketRideClient } from '../../client/client';

/**
 * Locale the listing's grouped numbers are pinned to. The host locale
 * would render 1234 as '1.234' on a de-DE machine and shift the column
 * widths — the Python CLI's `f"{n:,}"` is always comma-grouped, and this
 * listing is kept byte-compatible with it.
 */
const BYTE_COUNT_LOCALE = 'en-US';

/** Bytes read from the local file and sent per `fsWrite`. */
const UPLOAD_CHUNK = 65536;

/**
 * Upload a local file to a store path through the write-handle API.
 *
 * The store file is replaced only when the handle is committed
 * (`fsClose(handle, 'w')`), and a commit replaces it with whatever the handle
 * received. So the local file is opened, and its first chunk read, before
 * any handle exists: a path that is missing, a folder, or unreadable fails
 * here with the store file untouched. A failure after the open (a read
 * error, a lost connection) sends no commit from here, and a write that is
 * not closed is not saved: the server discards a write handle still open
 * when the client's connection ends, so the store file keeps its previous
 * content (a new file is not created).
 *
 * @param client - The connected client.
 * @param storePath - The store path to write.
 * @param localFile - The local file to upload.
 * @throws Error when the local file cannot be opened or read, or a store call fails (no commit was sent; the server discards the open handle when the connection ends, so the store file keeps its previous content).
 */
async function uploadFile(client: RocketRideClient, storePath: string, localFile: string): Promise<void> {
	const file = await fs.promises.open(localFile, 'r');
	try {
		// Each chunk gets its own buffer: the client may still hold the previous one
		const readChunk = async (): Promise<Uint8Array> => {
			const buffer = Buffer.alloc(UPLOAD_CHUNK);
			const { bytesRead } = await file.read(buffer, 0, UPLOAD_CHUNK, null);
			return buffer.subarray(0, bytesRead);
		};

		// Read before opening the handle: a folder opens on some systems and fails only on read
		let chunk = await readChunk();

		// The source is readable: open the store handle and stream the file through it
		const { handle } = await client.fsOpen(storePath, 'w');
		while (chunk.length > 0) {
			await client.fsWrite(handle, chunk);
			chunk = await readChunk();
		}

		// Every byte was sent: commit, which replaces the store file
		await client.fsClose(handle, 'w');
	} finally {
		await file.close();
	}
}

/**
 * Write a decoded text chunk to stdout, awaiting `'drain'` on backpressure
 * so a slow consumer never causes unbounded in-memory buffering.
 *
 * @param text - Decoded text chunk to write.
 */
async function writeStdout(text: string): Promise<void> {
	if (text.length === 0) return;
	if (process.stdout.destroyed || process.stdout.writableEnded) {
		throw new Error('stdout closed');
	}
	if (process.stdout.write(text) === false) {
		await new Promise<void>((resolve, reject) => {
			const cleanup = () => {
				process.stdout.off('drain', onDrain);
				process.stdout.off('error', onError);
				process.stdout.off('close', onClose);
			};
			const onDrain = () => {
				cleanup();
				resolve();
			};
			const onError = (err: Error) => {
				cleanup();
				reject(err);
			};
			const onClose = () => {
				cleanup();
				reject(new Error('stdout closed'));
			};
			process.stdout.once('drain', onDrain);
			process.stdout.once('error', onError);
			process.stdout.once('close', onClose);
		});
	}
}

/**
 * Stream a store file's UTF-8 text to stdout without buffering the whole file.
 *
 * Uses a streaming `TextDecoder` so multi-byte UTF-8 sequences split across
 * chunk boundaries decode cleanly and files larger than V8's max string length
 * never fail.
 *
 * @param client - The connected client.
 * @param storePath - The store path to read.
 */
async function streamFileToStdout(client: RocketRideClient, storePath: string): Promise<void> {
	const { handle } = await client.fsOpen(storePath, 'r');
	const decoder = new TextDecoder();
	let offset = 0;
	let failed = false;
	try {
		while (true) {
			const chunk = await client.fsRead(handle, offset);
			if (chunk.length === 0) break;
			offset += chunk.length;
			const text = decoder.decode(chunk, { stream: true });
			if (text.length > 0) {
				await writeStdout(text);
			}
		}
		const tail = decoder.decode();
		if (tail.length > 0) {
			await writeStdout(tail);
		}
	} catch (err) {
		failed = true;
		throw err;
	} finally {
		try {
			await client.fsClose(handle, 'r');
		} catch (closeErr) {
			if (!failed) throw closeErr;
		}
	}
}

/**
 * Register the `store` command group on the program.
 *
 * @param program - The root commander program.
 */
export function registerStoreCommands(program: Command): void {
	const storeCmd = program.command('store').description('File store operations');

	// ── store dir ────────────────────────────────────────────────────────
	const dirCmd = storeCmd
		.command('dir [path]')
		.description('List directory contents')
		.action(async (dirPath, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectClient(options);
				const result = await client.fsListDir(dirPath || '');
				const entries = result.entries || [];
				if (entries.length === 0) {
					const stat = dirPath ? await client.fsStat(dirPath) : { exists: true, type: 'dir' as const };
					if (stat.exists && stat.type === 'dir') {
						out.line(`    ${(0).toLocaleString(BYTE_COUNT_LOCALE).padStart(8)} File(s)  ${(0).toLocaleString(BYTE_COUNT_LOCALE).padStart(14)} bytes`);
						out.line(`    ${(0).toLocaleString(BYTE_COUNT_LOCALE).padStart(8)} Dir(s)`);
					} else {
						out.line('File Not Found');
					}
					out.result({ path: dirPath || '', entries: [] });
					return 0;
				}
				let totalSize = 0;
				let fileCount = 0;
				let dirCount = 0;
				for (const e of entries) {
					let dateStr = '                   ';
					if (e.modified) {
						const d = new Date(e.modified * 1000);
						const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
						const dd = String(d.getUTCDate()).padStart(2, '0');
						const yyyy = d.getUTCFullYear();
						let hh = d.getUTCHours();
						const min = String(d.getUTCMinutes()).padStart(2, '0');
						const ampm = hh >= 12 ? 'PM' : 'AM';
						hh = hh % 12 || 12;
						dateStr = `${mm}/${dd}/${yyyy}  ${String(hh).padStart(2, '0')}:${min} ${ampm}`;
					}
					if (e.type === 'dir') {
						out.line(`${dateStr}    <DIR>          ${e.name}`);
						dirCount++;
					} else {
						const size = e.size ?? 0;
						totalSize += size;
						out.line(`${dateStr}    ${size.toLocaleString(BYTE_COUNT_LOCALE).padStart(14)} ${e.name}`);
						fileCount++;
					}
				}
				out.line(`    ${fileCount.toLocaleString(BYTE_COUNT_LOCALE).padStart(8)} File(s)  ${totalSize.toLocaleString(BYTE_COUNT_LOCALE).padStart(14)} bytes`);
				out.line(`    ${dirCount.toLocaleString(BYTE_COUNT_LOCALE).padStart(8)} Dir(s)`);
				out.result({ path: dirPath || '', entries });
				return 0;
			});
		});
	addConnectionOptions(dirCmd);

	// ── store type ───────────────────────────────────────────────────────
	const typeCmd = storeCmd
		.command('type <path>')
		.description('Display file contents')
		.action(async (filePath, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectClient(options);
				if (out.jsonRequested) {
					const text = await client.fsReadString(filePath);
					out.result({ path: filePath, content: text });
				} else {
					await streamFileToStdout(client, filePath);
				}
				return 0;
			});
		});
	addConnectionOptions(typeCmd);

	// ── store write ──────────────────────────────────────────────────────
	const writeCmd = storeCmd
		.command('write <path>')
		.description('Write a file')
		.option('--file <localFile>', 'Local file to upload')
		.option('--content <text>', 'Inline text content')
		.action(async (filePath, options) => {
			// The store path is remote; the one local input is the file --file uploads
			await runCliCommand(options, [options.file], async (out) => {
				if (!options.file && options.content === undefined) {
					return out.fail('Either --file or --content is required');
				}
				const client = await connectClient(options);
				if (options.file) {
					// Stream the local file through the store handle API
					await uploadFile(client, filePath, options.file);
				} else {
					await client.fsWriteString(filePath, options.content);
				}
				out.line(`Written: ${filePath}`);
				out.result({ path: filePath, written: true });
				return 0;
			});
		});
	addConnectionOptions(writeCmd);

	// ── store rm ─────────────────────────────────────────────────────────
	const rmCmd = storeCmd
		.command('rm <path>')
		.description('Delete a file')
		.action(async (filePath, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectClient(options);
				await client.fsDelete(filePath);
				out.line(`Deleted: ${filePath}`);
				out.result({ path: filePath, deleted: true });
				return 0;
			});
		});
	addConnectionOptions(rmCmd);

	// ── store mkdir ──────────────────────────────────────────────────────
	const mkdirCmd = storeCmd
		.command('mkdir <path>')
		.description('Create a directory')
		.action(async (dirPath, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectClient(options);
				await client.fsMkdir(dirPath);
				out.line(`Created: ${dirPath}/`);
				out.result({ path: dirPath, created: true });
				return 0;
			});
		});
	addConnectionOptions(mkdirCmd);

	// ── store stat ───────────────────────────────────────────────────────
	const statCmd = storeCmd
		.command('stat <path>')
		.description('Get file/directory metadata')
		.action(async (filePath, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectClient(options);
				const result = await client.fsStat(filePath);
				if (!result.exists) {
					out.line(`${filePath}: not found`);
				} else {
					const details: string[] = [];
					if (result.size !== undefined) details.push(`size: ${result.size.toLocaleString(BYTE_COUNT_LOCALE)}`);
					if (result.modified) details.push(`modified: ${formatWhen(result.modified)}`);
					out.line(`${filePath}: ${result.type}${details.length ? ` (${details.join(', ')})` : ''}`);
				}
				out.result({ path: filePath, ...result });
				return 0;
			});
		});
	addConnectionOptions(statCmd);
}
