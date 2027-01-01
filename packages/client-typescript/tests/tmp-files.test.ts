/*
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
 * The layout of `.tmp`: the MIME-to-extension table, the extension a file's own name may give,
 * and the name form of a new file.
 *
 * The fixture `tmp_files.json` is the one the Python SDK's `test_tmp_files.py` reads, so the two
 * SDKs cannot drift apart on the table (entry for entry, in order) or on the names they write.
 */

import { readFileSync } from 'fs';
import { join } from 'path';
import { describe, it, expect } from '@jest/globals';
import { MEDIA_EXTENSIONS, fileExtension, mediaExtension, tmpFileName } from '../src/client/tmpFiles';

/** The shared fixture, as `tmp_files.json` holds it. */
interface TmpFilesFixture {
	nameForm: string;
	mediaExtensions: Record<string, string>;
	fileExtensions: Array<{ name: string; extension: string }>;
	mediaFileNames: Array<{ mimeType: string; fileName: string; extension: string }>;
}

const FIXTURES = join(__dirname, '../../client-python/tests/fixtures');
// Parsed JSON: its one type annotation, the fixture's shape above
const FIXTURE: TmpFilesFixture = JSON.parse(readFileSync(join(FIXTURES, 'tmp_files.json'), 'utf8'));

describe('MEDIA_EXTENSIONS', () => {
	it('is the shared table, entry for entry and in order', () => {
		expect(Array.from(MEDIA_EXTENSIONS)).toEqual(Object.entries(FIXTURE.mediaExtensions));
	});
});

describe('fileExtension', () => {
	it.each(FIXTURE.fileExtensions)('reads "$name" as "$extension"', ({ name, extension }) => {
		expect(fileExtension(name)).toBe(extension);
	});

	it('reads no name as no extension', () => {
		expect(fileExtension(undefined)).toBe('');
		expect(fileExtension(null)).toBe('');
	});
});

describe('mediaExtension', () => {
	it.each(FIXTURE.mediaFileNames)('names $mimeType ("$fileName") with "$extension"', ({ mimeType, fileName, extension }) => {
		expect(mediaExtension(mimeType, fileName)).toBe(extension);
	});
});

describe('tmpFileName', () => {
	it('names a new file in the shared form, directly in the folder, with the type\'s extension', () => {
		const name = tmpFileName('video/x-matroska');

		expect(name).toMatch(new RegExp(FIXTURE.nameForm));
		expect(name).not.toMatch(/[\\/]/);
		expect(name.endsWith('.mkv')).toBe(true);
	});

	it('gives every new file its own name', () => {
		const names = new Set(Array.from({ length: 50 }, () => tmpFileName('image/png')));

		expect(names.size).toBe(50);
	});
});
