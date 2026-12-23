// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The app, mounted on the shell's stand-in document over a fake client: the
 * list it loads, a connection's Overview, the add form, and tabs that follow
 * the saved list.
 */

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { Root } from 'react-dom/client';
import type { ShellAppProps } from 'shell';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import { elementsUnder, installFakeDom, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement, FakePage } from '../../../packages/shell/src/util/testDom';
import VectorApp from '../src/VectorApp';

const load = createRequire(__filename);
// These bring in the federation runtime and the highlighter, which must load before a stand-in document is in place.
const shell = load('shell') as typeof import('shell');
void [shell.Documents, shell.MarkdownRenderer, shell.TabPanel];
const PATH = '.workspace/rocketride.vector.json';
const DOCS = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };
const COPY = { ...DOCS, id: 'v2', name: 'Copy' };
const FAQ = { ...DOCS, id: 'v3', name: 'FAQ', storeNodeId: 'rrvector_2' };
// What a live rocketride_vector node answers: `count` is rows, one of them the store's own.
const STATS = { success: true, count: 1235, document_count: 1234, model: 'multi-qa-MiniLM', vector_size: 384 };
const WRITES_ON = { success: false, error: 'soft_delete requires a non-empty "object_ids" array' };
const VECTORS = [{ nodeId: 'rrvector_1', name: 'Documents' }, { nodeId: 'rrvector_2', name: 'Questions' }];

interface ToolCall { address: string; nodeId: string; tool: string; input: unknown }

let page: FakePage;
let root: Root;
let file: unknown;
let writeFails: boolean;
/** What a write waits on, when a test holds it. */
let writeGate: Promise<void> | undefined;
let calls: ToolCall[];
let answer: (call: ToolCall) => unknown;

const CLIENT = {
	fsMkdir: async () => undefined,
	fsReadJson: async (path: string) => {
		if (path !== PATH) throw new Error(`File not found: ${path}`);
		return structuredClone(file);
	},
	fsWriteJson: async (path: string, value: unknown) => {
		assert.equal(path, PATH);
		await writeGate;
		if (writeFails) throw new Error('disk full');
		file = structuredClone(value);
	},
	call: async () => ({ apps: [{ kind: 'pipe', id: 'acme.kb', pipe: 'acme.kb', name: 'Knowledge base', rung: 'me' }], total: 1 }),
	interfaces: async () => ({ interfaces: { 'acme.kb': { store: [...VECTORS, { nodeId: 'filestore_1', name: 'File Store' }], tool: [...VECTORS, { nodeId: 'mcp_1', name: 'MCP' }] } } }),
	tool: async (call: ToolCall) => { calls.push(call); return answer(call); },
};

const elements = (): FakeElement[] => elementsUnder(page.document.body);
const text = (): string => page.document.body.textContent;
const tabs = (): string[] => elements().filter((e) => e.getAttribute('role') === 'tab').map((e) => e.textContent);
const dialogs = (): FakeElement[] => elements().filter((e) => e.getAttribute('role') === 'dialog');
/** The names in the sidebar's list, read from each row's edit button. */
const rows = (): string[] => elements().map((e) => e.getAttribute('aria-label') ?? '').filter((label) => label.startsWith('Edit ')).map((label) => label.slice('Edit '.length));
const buttons = (label: string): FakeElement[] => elements().filter((e) => e.tagName === 'BUTTON' && (e.getAttribute('aria-label') ?? e.textContent) === label);

/** Runs one step and lets the calls it starts settle. */
const act = (step: () => void): Promise<void> => React.act(async () => {
	step();
	await new Promise((resolve) => setImmediate(resolve));
});

/** Presses the nth button with this accessible name. */
const press = (label: string, nth = 0): Promise<void> => {
	const button = buttons(label)[nth];
	assert.ok(button, `a "${label}" button; the page reads: ${text()}`);
	return act(() => button.click());
};

/** The nodes `stats` was asked of, in order. */
const statsCalls = (): string[] => calls.filter((c) => c.tool === 'stats').map((c) => c.nodeId);

/** The connection form's name field: the one text field that is not the picker's. */
const nameField = (): FakeElement => elements().find((e) => e.tagName === 'INPUT' && e.getAttribute('placeholder') === 'Defaults to the node name')!;

/** Mounts the app over a stored list. */
async function open(stored: unknown[]): Promise<void> {
	file = stored;
	await act(() => root.render(<VectorApp {...({} as ShellAppProps)} />));
}

beforeEach(() => {
	page = installFakeDom();
	writeFails = false;
	writeGate = undefined;
	calls = [];
	answer = (call) => (call.tool === 'stats' ? STATS : WRITES_ON);
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = CLIENT;
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as unknown as HTMLElement);
});

afterEach(async () => {
	await act(() => root.unmount());
	delete (globalThis as { __shellTestClient?: unknown }).__shellTestClient;
	page.uninstall();
});

describe('the app', () => {
	it('loads the saved list, and opening a connection asks its node for `stats`', async () => {
		await open([DOCS]);
		await press('Docs');
		assert.deepEqual(calls[0], { address: 'acme.kb', nodeId: 'rrvector_1', tool: 'stats', input: {} });
		assert.match(text(), /1,234Documents/);
	});

	it('offers only the stores that answer tool calls, and saves and opens the chosen one', async () => {
		await open([]);
		await press('New Connection');
		await press('Select');
		assert.match(text(), /Questions/);
		assert.doesNotMatch(text(), /File Store|MCP/);
		await press('Use', 1);
		await press('Save');
		const [saved] = file as Array<typeof DOCS>;
		assert.deepEqual(file, [{ id: saved!.id, name: 'Questions', address: 'acme.kb', storeNodeId: 'rrvector_2' }]);
		assert.deepEqual(tabs(), ['Questions']);
	});

	it('keeps the form open with the reason when the save fails', async () => {
		writeFails = true;
		await open([DOCS]);
		await press('Edit Docs');
		await press('Save');
		assert.match(text(), /could not be saved: disk full/);
		assert.ok(nameField());
	});

	it('after a failed save the list is what the file has', async () => {
		await open([DOCS, COPY]);
		await press('Docs');
		await press('Edit Docs');
		await act(() => { propsOf(nameField()).onChange!({ target: { value: 'Manuals' } }); });
		writeFails = true;
		await press('Save');
		assert.deepEqual(rows(), ['Docs', 'Copy']);
		await press('Cancel');
		assert.deepEqual(rows(), ['Docs', 'Copy']);
		assert.deepEqual(tabs(), ['Docs']);

		// The next write that lands does not carry the failed one.
		writeFails = false;
		await press('Delete Copy');
		await press('Delete');
		assert.deepEqual(file, [DOCS]);
	});
});

describe('the overview', () => {
	it('shows the document count, the model and the vector size, never the row count', async () => {
		await open([DOCS]);
		await press('Docs');
		assert.match(text(), /1,234Documents.*multi-qa-MiniLMEmbedding model.*384Vector size/);
		assert.doesNotMatch(text(), /1,?235|No documents|Read-only/);
	});

	it('an empty collection says how to fill it, and shows the model and size as not set yet', async () => {
		answer = (call) => (call.tool === 'stats' ? { success: true, count: 0, document_count: 0, model: '', vector_size: 0 } : WRITES_ON);
		await open([DOCS]);
		await press('Docs');
		assert.match(text(), /0Documents.*Not set yetEmbedding model.*Not set yetVector size/);
		assert.match(text(), /No documents.*source/);
	});

	it('a store that lists no documents shows one line instead of a count', async () => {
		answer = (call) => (call.tool === 'stats' ? { ...STATS, document_count: undefined } : WRITES_ON);
		await open([DOCS]);
		await press('Docs');
		assert.match(text(), /does not list documents/);
		assert.match(text(), /multi-qa-MiniLM/);
		assert.doesNotMatch(text(), /1,?235|No documents/);
	});

	it('shows Read-only when the write tools are absent, asking once with an empty list', async () => {
		answer = (call) => {
			if (call.tool === 'stats') return STATS;
			throw new Error('No handler found for tool "soft_delete" on node "rrvector_1"');
		};
		await open([DOCS]);
		await press('Docs');
		assert.match(text(), /Read-only/);
		await press('Refresh');
		assert.deepEqual(calls.filter((c) => c.tool !== 'stats').map((c) => [c.tool, c.input]), [['soft_delete', { object_ids: [] }]]);
		assert.match(text(), /Read-only/);
	});

	it('a failed read shows the reason, and Try again reads once more', async () => {
		answer = () => ({ success: false, error: 'tools are off' });
		await open([DOCS]);
		await press('Docs');
		assert.match(text(), /tools are off/);
		assert.deepEqual(calls.map((c) => c.tool), ['stats'], 'no probe of a node that did not answer');
		answer = (call) => (call.tool === 'stats' ? STATS : WRITES_ON);
		await press('Try again');
		assert.match(text(), /1,234Documents/);
		assert.doesNotMatch(text(), /tools are off/);
	});

	it('Refresh reads again, keeping the figures until the new ones land', async () => {
		await open([DOCS]);
		await press('Docs');
		let land!: (stats: unknown) => void;
		answer = () => new Promise((resolve) => { land = resolve; });
		await press('Refresh');
		assert.deepEqual(statsCalls(), ['rrvector_1', 'rrvector_1']);
		assert.match(text(), /1,234Documents/);
		await act(() => land({ ...STATS, document_count: 9 }));
		assert.match(text(), /9Documents/);
		assert.equal(getAnnouncement().text, 'Docs: 9 documents.');
	});

	it('ignores a late answer for the node a connection was bound to before', async () => {
		const land = new Map<string, (stats: unknown) => void>();
		answer = (call) => (call.tool === 'stats' ? new Promise((resolve) => land.set(call.nodeId, resolve)) : WRITES_ON);
		await open([DOCS]);
		await press('Docs');
		await press('Edit Docs');
		await press('Select');
		await press('Use', 1);
		await press('Save');
		await act(() => land.get('rrvector_2')!({ ...STATS, document_count: 7 }));
		await act(() => land.get('rrvector_1')!(STATS));
		assert.match(text(), /7Documents/);
		assert.doesNotMatch(text(), /1,234/);
	});

	it('says nothing about a connection whose tab was closed before it answered', async () => {
		let land!: (stats: unknown) => void;
		answer = () => new Promise((resolve) => { land = resolve; });
		await open([DOCS, FAQ]);
		await press('Docs');
		await press('Delete Docs');
		await press('Delete');
		const before = getAnnouncement().revision;
		await act(() => land(STATS));
		assert.equal(getAnnouncement().revision, before);
	});
});

describe('the tabs', () => {
	it('two connections to one node open apart, and a rename saved with Enter retitles its own tab', async () => {
		await open([DOCS, COPY]);
		await press('Docs');
		await press('Copy');
		assert.deepEqual(tabs(), ['Docs', 'Copy']);
		await press('Edit Docs');
		await act(() => { propsOf(nameField()).onChange!({ target: { value: 'Manuals' } }); });
		await act(() => { propsOf(nameField()).onKeyDown!({ key: 'Enter', nativeEvent: { isComposing: false } }); });
		assert.deepEqual(file, [{ ...DOCS, name: 'Manuals' }, COPY]);
		assert.deepEqual(tabs(), ['Manuals', 'Copy']);
	});

	it('a connection bound to another node keeps its tab, which asks the new node', async () => {
		await open([DOCS]);
		await press('Docs');
		await press('Edit Docs');
		await press('Select');
		await press('Use', 1);
		await press('Save');
		assert.deepEqual(tabs(), ['Docs']);
		assert.deepEqual(statsCalls(), ['rrvector_1', 'rrvector_2']);
	});

	it('deleting a connection closes its tab and its editor', async () => {
		await open([DOCS, COPY]);
		await press('Docs');
		await press('Copy');
		await press('Edit Docs');
		await press('Delete Docs');
		await press('Delete');
		assert.deepEqual(file, [COPY]);
		assert.deepEqual(tabs(), ['Copy']);
		assert.equal(dialogs().length, 0);
	});

	it('a failed delete tells the user and keeps the row and its tab', async () => {
		await open([DOCS, COPY]);
		await press('Docs');
		writeFails = true;
		await press('Delete Docs');
		await press('Delete');
		assert.match(text(), /"Docs" could not be deleted: disk full/);
		assert.deepEqual(rows(), ['Docs', 'Copy']);
		assert.deepEqual(tabs(), ['Docs']);

		// The dialog is still open, so the delete can be tried again.
		writeFails = false;
		await press('Delete');
		assert.deepEqual(file, [COPY]);
		assert.deepEqual(rows(), ['Copy']);
		assert.deepEqual(tabs(), []);
		assert.equal(dialogs().length, 0);
	});

	it('a delete that fails after its dialog was dismissed still tells the user', async () => {
		await open([DOCS]);
		let failWrite = (): void => undefined;
		writeGate = new Promise((_resolve, reject) => { failWrite = () => reject(new Error('disk full')); });
		await press('Delete Docs');
		await press('Delete');
		assert.equal(buttons('Deleting…').length, 1);
		await press('Cancel');
		assert.equal(dialogs().length, 0);
		await act(() => failWrite());
		assert.match(text(), /"Docs" could not be deleted: disk full/);
		assert.deepEqual(rows(), ['Docs']);
	});
});
