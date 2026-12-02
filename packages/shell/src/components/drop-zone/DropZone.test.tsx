// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { DropZone, type IDropZoneProps } from './DropZone';
import type { IDropEntry, IDroppedFile } from './droppedFiles';

/** Renders a DropZone and returns its root element's drop handler. */
function dropHandler(props: IDropZoneProps): (event: unknown) => void {
	let element: React.ReactElement | null = null;
	function Probe(): React.ReactElement {
		element = DropZone(props);
		return element;
	}
	renderToStaticMarkup(<Probe />);
	return (element as unknown as React.ReactElement<{ onDrop: (event: unknown) => void }>).props.onDrop;
}

const folder: IDropEntry = {
	name: 'docs',
	isFile: false,
	isDirectory: true,
	createReader: () => {
		let done = false;
		return {
			readEntries: (success: (entries: IDropEntry[]) => void) => {
				success(done ? [] : [{ name: 'a.md', isFile: true, isDirectory: false, file: (ok: (f: File) => void) => ok(new File(['a'], 'a.md')) } as IDropEntry]);
				done = true;
			},
		};
	},
} as IDropEntry;

/** A drop event carrying one folder, plus the bogus folder File browsers also put in `files`. */
function folderDrop(): { preventDefault: () => void; dataTransfer: unknown } {
	const files = [new File([], 'docs')];
	return {
		preventDefault: () => {},
		dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => folder, getAsFile: () => files[0] }], files },
	};
}

test('with onDroppedFiles a dropped folder arrives as its files', async () => {
	let received: IDroppedFile[] = [];
	let onFilesCalls = 0;
	dropHandler({ title: 'Drop', onFiles: () => onFilesCalls++, onDroppedFiles: (files) => (received = files) })(folderDrop());
	// The fakes answer at once, so the walk settles within the current turn's promise jobs.
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(received.map((f) => f.path), ['docs/a.md']);
	assert.equal(onFilesCalls, 0);
});

test('without onDroppedFiles the drop goes to onFiles as before', () => {
	const event = folderDrop();
	let received: unknown = null;
	dropHandler({ title: 'Drop', onFiles: (files) => (received = files) })(event);
	assert.equal(received, (event.dataTransfer as { files: unknown }).files);
});
