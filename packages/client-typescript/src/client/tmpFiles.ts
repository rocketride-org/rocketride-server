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
 * The layout of `.tmp`, the short-lived folder of the caller's file space an attachment is
 * uploaded to before its question is sent: the same names and behaviour as the Python SDK's
 * `rocketride.mixins.chat` (`ATTACHMENT_FOLDER`, `MEDIA_EXTENSIONS`, `file_extension`,
 * `media_extension`, `tmp_file_name`). Both SDKs' tests pin the table and the name form to the
 * one fixture, `client-python/tests/fixtures/tmp_files.json`.
 */

// Type-only, so erased from the output: no runtime cycle with client.ts, which imports this file
import type { UploadSource } from './client.js';

/** The folder of the caller's file space an attachment is uploaded to before its question is sent. */
export const ATTACHMENT_FOLDER = '.tmp';

/**
 * The file extension a media file in `.tmp` is named with, by its MIME type. One table with the
 * Python SDK, in the same order, so every writer names a file alike on every platform. A type's
 * canonical name comes before its aliases: the first entry of a kind with an extension is the
 * type that extension names.
 */
export const MEDIA_EXTENSIONS: ReadonlyMap<string, string> = new Map([
	['image/png', '.png'],
	['image/jpeg', '.jpg'],
	['image/jpg', '.jpg'],
	['image/gif', '.gif'],
	['image/webp', '.webp'],
	['image/svg+xml', '.svg'],
	['image/bmp', '.bmp'],
	['image/tiff', '.tiff'],
	['image/heic', '.heic'],
	['image/avif', '.avif'],
	['audio/mpeg', '.mp3'],
	['audio/mp3', '.mp3'],
	['audio/wav', '.wav'],
	['audio/x-wav', '.wav'],
	['audio/wave', '.wav'],
	['audio/ogg', '.ogg'],
	['audio/opus', '.opus'],
	['audio/webm', '.webm'],
	['audio/flac', '.flac'],
	['audio/aac', '.aac'],
	['audio/mp4', '.m4a'],
	['video/mp4', '.mp4'],
	['video/webm', '.webm'],
	['video/quicktime', '.mov'],
	['video/ogg', '.ogv'],
	['video/mpeg', '.mpeg'],
	['video/x-msvideo', '.avi'],
	['video/x-matroska', '.mkv'],
]);

/**
 * An extension a stored file's name may carry: a dot and a few letters or digits, so a name given
 * by someone else never puts anything else into a stored path.
 */
const SAFE_EXTENSION = /^\.[a-z0-9]{1,10}$/;

/**
 * The extension of a file name or path (`.png`), lower-cased.
 *
 * @param name - The name, or nothing
 * @returns The extension with its dot; `''` when the name has none, or one that is not a dot and 1 to 10 letters or digits
 */
export function fileExtension(name: string | null | undefined): string {
	const base = (name ?? '').replace(/^.*[\\/]/, '');
	const dot = base.lastIndexOf('.');
	const extension = dot > 0 ? base.slice(dot).toLowerCase() : '';
	return SAFE_EXTENSION.test(extension) ? extension : '';
}

/**
 * The extension a media file of this type is stored with, with its dot (`.png`).
 *
 * @param mimeType - The file's type, parameters allowed (`audio/L16;rate=24000`)
 * @param fileName - The file's own name, used when the table names no extension for the type
 * @returns The table's entry for the type, else the file name's own extension, else `.bin`
 */
export function mediaExtension(mimeType: string | null | undefined, fileName = ''): string {
	const bare = (mimeType ?? '').split(';', 1)[0].trim().toLowerCase();
	return MEDIA_EXTENSIONS.get(bare) || fileExtension(fileName) || '.bin';
}

/**
 * The name of a new file inside `.tmp`: `<32 hex digits><extension>`, directly in the folder.
 *
 * The random id keeps names from colliding; a clean-up clears a file by its own modified time.
 * The id is 16 random bytes as hex (`getRandomValues`, which a browser page served over plain
 * HTTP also has). The client path is `ATTACHMENT_FOLDER + '/' + name`.
 *
 * @param mimeType - The file's type, for the extension (`mediaExtension`)
 * @param fileName - The file's own name, for the extension when the type names none
 * @returns The name inside `.tmp`, such as `0f3c...9a.png`
 */
export function tmpFileName(mimeType: string | null | undefined, fileName = ''): string {
	const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
	const id = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
	return `${id}${mediaExtension(mimeType, fileName)}`;
}

/**
 * A media item's local file as given, refusing a string.
 *
 * A string is never read as a local path: an item can come from someone else's JSON (an app
 * forwarding what it received), and the SDK must not upload whatever file it names. A local
 * file to upload is a `Blob` or `File`, bytes, or a stream of bytes (in Node, a file is
 * `fs.createReadStream(path)`); a file already stored goes in `path`. `addItem` / `setItems`
 * check a value's `file` with this, and `chat()` / `resolveAttachments()` check every item
 * with it before anything is read. The Python SDK's `rocketride.schema.question.check_local_file`
 * refuses a string with the same sentence, naming its own kinds.
 *
 * @param file - The value of a media item's `file`
 * @returns The same value
 * @throws Error when `file` is a string
 */
export function checkLocalFile(file: unknown): Exclude<UploadSource, string> {
	if (typeof file === 'string') {
		throw new Error(
			"a media item's file cannot be a string: pass the local file as a Blob or File, its bytes or a stream of its bytes (in Node, fs.createReadStream(path)), or name a stored file in path",
		);
	}
	// Taken as the caller gave it: the upload (fsUpload) refuses a value that is none of the UploadSource kinds
	return file as Exclude<UploadSource, string>;
}
