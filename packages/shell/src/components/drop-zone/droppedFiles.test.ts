// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { collectDropSources, droppedFilesFromList, walkDropSources, type IDropEntry } from './droppedFiles';

// =============================================================================
// FAKES
// =============================================================================

/** A file entry whose `file()` yields a File of the same name, or fails when asked to. */
function fileEntry(name: string, fails = false): IDropEntry {
	return {
		name,
		isFile: true,
		isDirectory: false,
		file: (success: (file: File) => void, error?: (err: unknown) => void) => {
			if (fails) error?.(new Error('denied'));
			else success(new File([name], name));
		},
	} as IDropEntry;
}

/** A directory entry whose reader hands out its children `batchSize` at a time, then an empty batch. */
function dirEntry(name: string, children: IDropEntry[], batchSize = 100): IDropEntry & { reads: number } {
	const dir = {
		name,
		isFile: false,
		isDirectory: true,
		reads: 0,
		createReader: () => {
			let offset = 0;
			return {
				readEntries: (success: (entries: IDropEntry[]) => void) => {
					dir.reads++;
					const batch = children.slice(offset, offset + batchSize);
					offset += batch.length;
					success(batch);
				},
			};
		},
	};
	return dir as IDropEntry & { reads: number };
}

const paths = (files: { path: string }[]): string[] => files.map((f) => f.path);

// =============================================================================
// walkDropSources
// =============================================================================

test('a loose file is reported under its own name', async () => {
	const files = await walkDropSources([fileEntry('a.txt')]);
	assert.deepEqual(paths(files), ['a.txt']);
	assert.equal(files[0].file.name, 'a.txt');
});

test('a nested folder yields every file with its path relative to the drop', async () => {
	const tree = dirEntry('docs', [fileEntry('readme.md'), dirEntry('img', [fileEntry('logo.png'), dirEntry('deep', [fileEntry('x.svg')])]), fileEntry('notes.txt')]);
	const files = await walkDropSources([tree]);
	assert.deepEqual(paths(files), ['docs/readme.md', 'docs/img/logo.png', 'docs/img/deep/x.svg', 'docs/notes.txt']);
});

test('a folder read in several batches yields all of its files', async () => {
	const children = Array.from({ length: 250 }, (_, i) => fileEntry(`f${i}.txt`));
	const tree = dirEntry('big', children, 100);
	const files = await walkDropSources([tree]);
	assert.equal(files.length, 250);
	assert.equal(files[0].path, 'big/f0.txt');
	assert.equal(files[249].path, 'big/f249.txt');
	// Three full batches (100, 100, 50) and the empty one that ends the read.
	assert.equal(tree.reads, 4);
});

test('an empty folder yields nothing', async () => {
	assert.deepEqual(await walkDropSources([dirEntry('empty', [])]), []);
});

test('a file that cannot be read is skipped and the rest are kept', async () => {
	const files = await walkDropSources([dirEntry('d', [fileEntry('ok1'), fileEntry('locked', true), fileEntry('ok2')])]);
	assert.deepEqual(paths(files), ['d/ok1', 'd/ok2']);
});

test('a folder whose reader fails keeps the files read before the failure', async () => {
	let calls = 0;
	const broken = {
		name: 'broken',
		isFile: false,
		isDirectory: true,
		createReader: () => ({
			readEntries: (success: (entries: IDropEntry[]) => void, error?: (err: unknown) => void) => {
				calls++;
				if (calls === 1) success([fileEntry('first')]);
				else error?.(new Error('gone'));
			},
		}),
	} as IDropEntry;
	const files = await walkDropSources([broken, fileEntry('after')]);
	assert.deepEqual(paths(files), ['broken/first', 'after']);
});

test('a folder whose reader throws is skipped and the rest are kept', async () => {
	const noReader = {
		name: 'noReader',
		isFile: false,
		isDirectory: true,
		createReader: () => {
			throw new Error('boom');
		},
	} as IDropEntry;
	const missingReader = { name: 'missingReader', isFile: false, isDirectory: true } as IDropEntry;
	let calls = 0;
	const throwsLater = {
		name: 'throwsLater',
		isFile: false,
		isDirectory: true,
		createReader: () => ({
			readEntries: (success: (entries: IDropEntry[]) => void) => {
				calls++;
				if (calls === 1) success([fileEntry('first')]);
				else throw new Error('gone');
			},
		}),
	} as IDropEntry;
	const files = await walkDropSources([fileEntry('before'), noReader, missingReader, throwsLater, fileEntry('after')]);
	assert.deepEqual(paths(files), ['before', 'throwsLater/first', 'after']);
});

test('a file entry that throws or has no file() is skipped', async () => {
	const throws = {
		name: 'throws',
		isFile: true,
		isDirectory: false,
		file: () => {
			throw new Error('boom');
		},
	} as IDropEntry;
	const missing = { name: 'missing', isFile: true, isDirectory: false } as IDropEntry;
	const files = await walkDropSources([throws, missing, fileEntry('ok')]);
	assert.deepEqual(paths(files), ['ok']);
});

test('plain Files and entries mix in drop order', async () => {
	const loose = new File(['x'], 'loose.csv');
	const files = await walkDropSources([loose, dirEntry('d', [fileEntry('in.txt')])]);
	assert.deepEqual(paths(files), ['loose.csv', 'd/in.txt']);
	assert.equal(files[0].file, loose);
});

// =============================================================================
// collectDropSources
// =============================================================================

test('entries are taken from file items; other items are ignored', () => {
	const entry = fileEntry('a.txt');
	const items = [
		{ kind: 'string', webkitGetAsEntry: () => null, getAsFile: () => null },
		{ kind: 'file', webkitGetAsEntry: () => entry, getAsFile: () => null },
	];
	assert.deepEqual(collectDropSources({ items, files: [] }), [entry]);
});

test('an item with no entry falls back to its File', () => {
	const file = new File(['x'], 'x.bin');
	const items = [{ kind: 'file', webkitGetAsEntry: () => null, getAsFile: () => file }];
	assert.deepEqual(collectDropSources({ items, files: [file] }), [file]);
});

test('without the entries API the plain file list is used', () => {
	const file = new File(['x'], 'x.bin');
	assert.deepEqual(collectDropSources({ items: [{ kind: 'file', getAsFile: () => file }], files: [file] }), [file]);
	assert.deepEqual(collectDropSources({ files: [file] }), [file]);
});

// =============================================================================
// droppedFilesFromList
// =============================================================================

test('picked files use their relative path when the browser gives one, else their name', () => {
	const plain = new File(['x'], 'plain.txt');
	const nested = new File(['y'], 'n.txt');
	Object.defineProperty(nested, 'webkitRelativePath', { value: 'dir/n.txt' });
	assert.deepEqual(paths(droppedFilesFromList([plain, nested])), ['plain.txt', 'dir/n.txt']);
});
