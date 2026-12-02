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

type ZoneElement = React.ReactElement<{ onDrop: (event: unknown) => void; children: React.ReactNode }>;

/** Renders a DropZone and returns its root element. */
function renderZone(props: IDropZoneProps): ZoneElement {
	let element: React.ReactElement | null = null;
	function Probe(): React.ReactElement {
		element = DropZone(props);
		return element;
	}
	renderToStaticMarkup(<Probe />);
	return element as unknown as ZoneElement;
}

/** Renders a DropZone and returns its root element's drop handler. */
function dropHandler(props: IDropZoneProps): (event: unknown) => void {
	return renderZone(props).props.onDrop;
}

/** Renders a DropZone and returns its hidden file input's change handler. */
function pickHandler(props: IDropZoneProps): (event: unknown) => void {
	const input = React.Children.toArray(renderZone(props).props.children).find((child) => React.isValidElement(child) && child.type === 'input');
	return (input as React.ReactElement<{ onChange: (event: unknown) => void }>).props.onChange;
}

/** A change event from the picker carrying `files`. */
function pickEvent(files: File[]): { target: { files: File[]; value: string } } {
	return { target: { files, value: 'picked' } };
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

test('with onDroppedFiles a folder still arrives when the browser empties the drop once the handler returns', async () => {
	let received: IDroppedFile[] = [];
	const event = folderDrop();
	dropHandler({ title: 'Drop', onFiles: () => {}, onDroppedFiles: (files) => (received = files) })(event);
	// A real browser empties DataTransfer.items and .files as soon as the drop handler returns.
	const data = event.dataTransfer as { items: unknown[]; files: File[] };
	data.items.length = 0;
	data.files.length = 0;
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(received.map((f) => f.path), ['docs/a.md']);
});

test('with onDroppedFiles a drop of an empty folder fires neither callback', async () => {
	const empty = { name: 'empty', isFile: false, isDirectory: true, createReader: () => ({ readEntries: (success: (entries: IDropEntry[]) => void) => success([]) }) } as IDropEntry;
	const files = [new File([], 'empty')];
	const event = { preventDefault: () => {}, dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => empty, getAsFile: () => files[0] }], files } };
	let droppedCalls = 0;
	let onFilesCalls = 0;
	dropHandler({ title: 'Drop', onFiles: () => onFilesCalls++, onDroppedFiles: () => droppedCalls++ })(event);
	// The fakes answer at once, so the walk settles within the current turn's promise jobs.
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(droppedCalls, 0);
	assert.equal(onFilesCalls, 0);
});

test('without onDroppedFiles the drop goes to onFiles as before', () => {
	const event = folderDrop();
	let received: unknown = null;
	dropHandler({ title: 'Drop', onFiles: (files) => (received = files) })(event);
	assert.equal(received, (event.dataTransfer as { files: unknown }).files);
});

test('with onDroppedFiles picked files arrive there and onFiles is not called', () => {
	let received: IDroppedFile[] = [];
	let onFilesCalls = 0;
	const event = pickEvent([new File(['a'], 'a.txt'), new File(['b'], 'b.txt')]);
	pickHandler({ title: 'Drop', onFiles: () => onFilesCalls++, onDroppedFiles: (files) => (received = files) })(event);
	assert.deepEqual(received.map((f) => f.path), ['a.txt', 'b.txt']);
	assert.equal(onFilesCalls, 0);
	assert.equal(event.target.value, '');
});

test('without onDroppedFiles picked files go to onFiles', () => {
	const event = pickEvent([new File(['a'], 'a.txt')]);
	let received: unknown = null;
	pickHandler({ title: 'Drop', onFiles: (files) => (received = files) })(event);
	assert.equal(received, event.target.files);
});
