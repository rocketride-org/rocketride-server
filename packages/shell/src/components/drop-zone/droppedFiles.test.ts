// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { collectDropSources, droppedFilesFromList, walkDropSources, type IDropEntry } from './droppedFiles';

/** A file entry whose `file()` yields a File of the same name, or fails when asked to. */
function fileEntry(name: string, fails = false): IDropEntry {
	return {
		name,
		isFile: true,
		isDirectory: false,
		file: (success: (file: File) => void, error?: (err: unknown) => void) => (fails ? error?.(new Error('denied')) : success(new File([name], name))),
	} as IDropEntry;
}

/** A directory entry whose reader hands out its children `batchSize` at a time, then an empty batch. */
function dirEntry(name: string, children: IDropEntry[], batchSize = 100): IDropEntry {
	return {
		name,
		isFile: false,
		isDirectory: true,
		createReader: () => {
			let offset = 0;
			return {
				readEntries: (success: (entries: IDropEntry[]) => void) => {
					const batch = children.slice(offset, offset + batchSize);
					offset += batch.length;
					success(batch);
				},
			};
		},
	} as IDropEntry;
}

const paths = (files: { path: string }[]): string[] => files.map((f) => f.path);

test('nested folders, batched reads and loose Files yield every file in drop order with its relative path', async () => {
	const loose = new File(['x'], 'loose.csv');
	const tree = dirEntry('docs', [fileEntry('readme.md'), dirEntry('img', [fileEntry('logo.png'), dirEntry('deep', [fileEntry('x.svg')])]), fileEntry('notes.txt')], 2);
	const files = await walkDropSources([loose, tree]);
	assert.deepEqual(paths(files), ['loose.csv', 'docs/readme.md', 'docs/img/logo.png', 'docs/img/deep/x.svg', 'docs/notes.txt']);
	assert.equal(files[0].file, loose);
});

test('an unreadable file or folder is skipped and the rest are kept', async () => {
	let calls = 0;
	const failsMidway = {
		name: 'broken',
		isFile: false,
		isDirectory: true,
		createReader: () => ({
			readEntries: (success: (entries: IDropEntry[]) => void, error?: (err: unknown) => void) => (++calls === 1 ? success([fileEntry('first')]) : error?.(new Error('gone'))),
		}),
	} as IDropEntry;
	const noReader = {
		name: 'noReader',
		isFile: false,
		isDirectory: true,
		createReader: () => {
			throw new Error('boom');
		},
	} as IDropEntry;
	const files = await walkDropSources([dirEntry('d', [fileEntry('ok1'), fileEntry('locked', true)]), failsMidway, noReader, fileEntry('after')]);
	assert.deepEqual(paths(files), ['d/ok1', 'broken/first', 'after']);
});

test('collectDropSources takes entries from file items, falls back to the File, and to the file list without the entries API', () => {
	const entry = fileEntry('a.txt');
	const file = new File(['x'], 'x.bin');
	const items = [
		{ kind: 'string', webkitGetAsEntry: () => fileEntry('not-a-file'), getAsFile: () => null },
		{ kind: 'file', webkitGetAsEntry: () => entry, getAsFile: () => null },
		{ kind: 'file', webkitGetAsEntry: () => null, getAsFile: () => file },
	];
	assert.deepEqual(collectDropSources({ items, files: [] }), [entry, file]);
	assert.deepEqual(collectDropSources({ items: [{ kind: 'file', getAsFile: () => null }], files: [file] }), [file]);
});

test('picked files use their relative path when the browser gives one, else their name', () => {
	const nested = new File(['y'], 'n.txt');
	Object.defineProperty(nested, 'webkitRelativePath', { value: 'dir/n.txt' });
	assert.deepEqual(paths(droppedFilesFromList([new File(['x'], 'plain.txt'), nested])), ['plain.txt', 'dir/n.txt']);
});
