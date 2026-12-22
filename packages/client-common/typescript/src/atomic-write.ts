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
 * Whole-or-nothing file writes shared by the client-common modules (the
 * services-catalog sync and the `.env` writer).
 *
 * Behavioral twin of `client-common/python`'s `atomic_write.py`.
 */

import * as crypto from 'crypto';
import * as fs from 'fs';
import * as path from 'path';

/** How {@link writeFileAtomic} creates the file. */
export interface WriteFileAtomicOptions {
	/** The temporary file's mode when created (before the umask); default 0o644. */
	mode?: number;
	/** A mode set on the temporary file before the rename, not narrowed by the umask (an existing file's mode). */
	chmod?: number;
	/** The temporary file's name ends with this (callers' cleanups match it). */
	tempSuffix: string;
}

/**
 * The temporary file's path for a target: beside it, named after it, with
 * the process id and a random part. A target whose name starts with a dot
 * keeps it (`.env` gives `.env.<pid>-<hex><suffix>`), so a pattern that
 * ignores the target's siblings (`.env.*`) also ignores its temporary file.
 *
 * @param target - The file's path.
 * @param tempSuffix - The name's ending.
 * @returns The temporary file's path.
 */
export function atomicTempPath(target: string, tempSuffix: string): string {
	const base = path.basename(target);
	const stem = base.startsWith('.') ? base : `.${base}`;
	return path.join(path.dirname(target), `${stem}.${process.pid}-${crypto.randomBytes(4).toString('hex')}${tempSuffix}`);
}

/**
 * Write a file whole or not at all, never through a link.
 *
 * The content goes to a new temporary file beside the target, created
 * exclusively (never following a link) and flushed to disk, which is then
 * renamed over the target. The rename replaces whatever has the target's
 * name (a symlink, a hard link shared with a file elsewhere) instead of
 * writing through it, and a write that fails, or a crash before the
 * rename, leaves the previous file whole.
 *
 * @param target - The file's path (its folder exists).
 * @param content - The bytes.
 * @param options - The temporary file's mode, suffix, and a mode to set before the rename.
 * @throws Error when the write or the rename failed; the temporary file is gone and the target is as it was.
 */
export function writeFileAtomic(target: string, content: Buffer, options: WriteFileAtomicOptions): void {
	const temp = atomicTempPath(target, options.tempSuffix);
	const flags = fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | (fs.constants.O_NOFOLLOW ?? 0);
	const fd = fs.openSync(temp, flags, options.mode ?? 0o644);
	try {
		try {
			if (options.chmod !== undefined) fs.fchmodSync(fd, options.chmod);
			// writeSync may take only part of the buffer (a full disk, a file-size limit): the rest is written
			// until every byte is, and a call that takes none fails the file
			for (let offset = 0; offset < content.length; ) {
				const count = fs.writeSync(fd, content, offset, content.length - offset);
				if (count <= 0) throw new Error(`could not write ${path.basename(target)}: the write took no bytes`);
				offset += count;
			}
			fs.fsyncSync(fd);
		} finally {
			fs.closeSync(fd);
		}
		fs.renameSync(temp, target);
	} catch (err) {
		try {
			fs.unlinkSync(temp);
		} catch {
			// Already gone
		}
		throw err;
	}
}
