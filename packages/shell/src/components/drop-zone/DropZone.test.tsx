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

/** Renders a DropZone and returns its hidden file input's change handler. */
function pickHandler(props: IDropZoneProps): (event: unknown) => void {
	const input = React.Children.toArray(renderZone(props).props.children).find((child) => React.isValidElement(child) && child.type === 'input');
	return (input as React.ReactElement<{ onChange: (event: unknown) => void }>).props.onChange;
}

/** A folder entry holding `children`, read in one batch. */
function folder(name: string, children: IDropEntry[]): IDropEntry {
	return { name, isFile: false, isDirectory: true, createReader: () => ({ readEntries: (ok: (e: IDropEntry[]) => void) => ok(children.splice(0)) }) } as IDropEntry;
}

/** A drop event carrying one folder, plus the bogus folder File browsers also put in `files`. */
function folderDrop(entry: IDropEntry): { preventDefault: () => void; dataTransfer: { items: unknown[]; files: File[] } } {
	const files = [new File([], entry.name)];
	return { preventDefault: () => {}, dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => entry, getAsFile: () => files[0] }], files } };
}

const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test('with onDroppedFiles a dropped folder arrives as its files, even after the browser empties the drop', async () => {
	let received: IDroppedFile[] = [];
	let onFilesCalls = 0;
	const file = { name: 'a.md', isFile: true, isDirectory: false, file: (ok: (f: File) => void) => ok(new File(['a'], 'a.md')) } as IDropEntry;
	const event = folderDrop(folder('docs', [file]));
	renderZone({ title: 'Drop', onFiles: () => onFilesCalls++, onDroppedFiles: (files) => (received = files) }).props.onDrop(event);
	event.dataTransfer.items.length = 0;
	event.dataTransfer.files.length = 0;
	await settle();
	assert.deepEqual(
		received.map((f) => f.path),
		['docs/a.md']
	);
	assert.equal(onFilesCalls, 0);
});

test('with onDroppedFiles a drop of an empty folder fires neither callback', async () => {
	let calls = 0;
	renderZone({ title: 'Drop', onFiles: () => calls++, onDroppedFiles: () => calls++ }).props.onDrop(folderDrop(folder('empty', [])));
	await settle();
	assert.equal(calls, 0);
});

test('with onDroppedFiles picked files arrive there and onFiles is not called', () => {
	let received: IDroppedFile[] = [];
	let onFilesCalls = 0;
	pickHandler({ title: 'Drop', onFiles: () => onFilesCalls++, onDroppedFiles: (files) => (received = files) })({ target: { files: [new File(['a'], 'a.txt')], value: 'picked' } });
	assert.deepEqual(
		received.map((f) => f.path),
		['a.txt']
	);
	assert.equal(onFilesCalls, 0);
});

test('without onDroppedFiles drops and picks go to onFiles as before', () => {
	const received: unknown[] = [];
	const drop = folderDrop(folder('docs', []));
	renderZone({ title: 'Drop', onFiles: (files) => received.push(files) }).props.onDrop(drop);
	const pick = { target: { files: [new File(['a'], 'a.txt')], value: 'picked' } };
	pickHandler({ title: 'Drop', onFiles: (files) => received.push(files) })(pick);
	assert.deepEqual(received, [drop.dataTransfer.files, pick.target.files]);
});
