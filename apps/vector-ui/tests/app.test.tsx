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
const WRITES_OFF = { success: false, error: 'writes through tools are off' };
const VECTORS = [{ nodeId: 'rrvector_1', name: 'Documents' }, { nodeId: 'rrvector_2', name: 'Questions' }];

interface ToolCall { address: string; nodeId: string; tool: string; input: unknown }

let page: FakePage;
let root: Root;
let file: unknown;
let writeFails: boolean;
/** What a write waits on, when a test holds it. */
let writeGate: Promise<void> | undefined;
let writes: number;
let calls: ToolCall[];
let answer: (call: ToolCall) => unknown;

const CLIENT = {
	fsMkdir: async () => undefined,
	fsReadJson: async () => structuredClone(file),
	fsReadJsonVersioned: async (path: string) => { throw new Error(`File not found: ${path}`); },
	fsWriteJsonVersioned: async () => 'v1',
	fsWriteJson: async (path: string, value: unknown) => {
		assert.equal(path, PATH);
		writes++;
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

const isDisabled = (button: FakeElement | undefined): boolean => button!.getAttribute('disabled') !== null;
const alerts = (): string[] => elements().filter((e) => e.getAttribute('role') === 'alert').map((e) => e.textContent);

/** Holds every write until the test fails it or lets it land. */
function holdWrites(): { fail: () => void; land: () => void } {
	let fail = (): void => undefined;
	let land = (): void => undefined;
	writeGate = new Promise((resolve, reject) => {
		land = resolve;
		fail = () => reject(new Error('disk full'));
	});
	return { fail, land };
}

/** Runs one step and lets the calls it starts settle. */
const act = (step: () => void): Promise<void> => React.act(async () => {
	step();
	await new Promise((resolve) => setImmediate(resolve));
});

/** Presses the nth button with this accessible name. */
const press = (label: string, nth = 0): Promise<void> => {
	const button = buttons(label)[nth];
	assert.ok(button, `a "${label}" button; the page reads: ${text()}`);
	assert.ok(!isDisabled(button), `the "${label}" button is enabled`);
	return act(() => button.click());
};

/** The nodes `stats` was asked of, in order. */
const statsCalls = (): string[] => calls.filter((c) => c.tool === 'stats').map((c) => c.nodeId);

/** The write probes, in order. */
const probes = (): ToolCall[] => calls.filter((c) => c.tool === 'soft_delete');
const badge = (): boolean => /Read-only/.test(text());
/** A node with its figures whose write tools are off. */
const readOnly = (call: ToolCall): unknown => (call.tool === 'stats' ? STATS : WRITES_OFF);
/** Binds Docs to the pipeline's other store node. */
async function rebind(): Promise<void> {
	await press('Edit Docs');
	await press('Select');
	await press('Use', 1);
	await press('Save');
}

/** The connection form's name field: the one text field that is not the picker's. */
const nameField = (): FakeElement => elements().find((e) => e.tagName === 'INPUT' && e.getAttribute('placeholder') === 'Defaults to the node name')!;

/** Connects the mounted app to another client, which loads the list again. */
const reconnect = (client: Partial<typeof CLIENT>): Promise<void> => act(() => {
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = { ...CLIENT, ...client };
	root.render(<VectorApp {...({} as ShellAppProps)} />);
});

/** Mounts the app over a stored list. */
async function open(stored: unknown[]): Promise<void> {
	file = stored;
	await act(() => root.render(<VectorApp {...({} as ShellAppProps)} />));
}

beforeEach(() => {
	page = installFakeDom();
	writeFails = false;
	writeGate = undefined;
	writes = 0;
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

	it('says Not known, not Not set yet, when the store has rows but could not read its model and size', async () => {
		answer = (call) => (call.tool === 'stats' ? { ...STATS, model: '', vector_size: 0 } : WRITES_ON);
		await open([DOCS]);
		await press('Docs');
		assert.match(text(), /1,234Documents.*Not knownEmbedding model.*Not knownVector size/);
	});

	it('Read-only follows the node: each read asks again, with an empty list', async () => {
		answer = readOnly;
		await open([DOCS]);
		await press('Docs');
		assert.ok(badge());
		answer = (call) => (call.tool === 'stats' ? STATS : WRITES_ON);
		await press('Refresh');
		assert.ok(!badge(), 'writes were turned on');
		answer = readOnly;
		await press('Refresh');
		assert.ok(badge(), 'and off again');
		assert.deepEqual(probes().map((c) => c.input), Array(3).fill({ object_ids: [] }));
	});

	it('a node that could not say is asked again on Refresh', async () => {
		answer = (call) => { if (call.tool === 'stats') return STATS; throw new Error('timed out'); };
		await open([DOCS]);
		await press('Docs');
		assert.ok(!badge());
		answer = readOnly;
		await press('Refresh');
		assert.ok(badge());
	});

	it('a failed Refresh takes the badge and the figures with it, also while Try again reads', async () => {
		answer = readOnly;
		await open([DOCS]);
		await press('Docs');
		answer = () => { throw new Error('gone'); };
		await press('Refresh');
		assert.deepEqual(alerts(), ['gone']);
		assert.ok(!badge());
		answer = () => new Promise(() => undefined);
		await press('Try again');
		assert.ok(!badge());
		assert.match(text(), /Loading…/);
		assert.doesNotMatch(text(), /1,234/);
	});

	it('the badge is never shown beside figures it was not asked after, nor by a late answer', async () => {
		const probe: Array<(value: unknown) => void> = [];
		answer = (call) => (call.tool === 'stats' ? STATS : new Promise((resolve) => probe.push(resolve)));
		await open([DOCS]);
		await press('Docs');
		await act(() => probe[0]!(WRITES_OFF));
		assert.ok(badge());
		await press('Refresh');
		assert.ok(!badge(), 'new figures wait for their own answer');
		await press('Refresh');
		await act(() => probe[2]!(WRITES_OFF));
		await act(() => probe[1]!(WRITES_ON));
		assert.ok(badge(), 'the earlier question answers last and changes nothing');
	});

	it('a connection bound to another node shows nothing of the old one', async () => {
		answer = (call) => (call.nodeId === 'rrvector_1' ? readOnly(call) : new Promise(() => undefined));
		await open([DOCS]);
		await press('Docs');
		assert.ok(badge());
		await rebind();
		assert.deepEqual(statsCalls(), ['rrvector_1', 'rrvector_2']);
		assert.ok(!badge());
		assert.match(text(), /Loading…/);
		assert.doesNotMatch(text(), /1,234/);
	});

	it('a late failure of the old node is not shown for the new one', async () => {
		let fail!: (err: Error) => void;
		answer = (call) => {
			if (call.nodeId !== 'rrvector_1') return call.tool === 'stats' ? STATS : WRITES_ON;
			return new Promise((_resolve, reject) => { fail = reject; });
		};
		await open([DOCS]);
		await press('Docs');
		await rebind();
		await act(() => fail(new Error('old node gone')));
		assert.deepEqual(alerts(), []);
		assert.match(text(), /1,234Documents/);
	});

	it('Refresh is disabled while it reads, then has the focus back unless it moved on', async () => {
		await open([DOCS]);
		await press('Docs');
		let land!: (stats: unknown) => void;
		answer = (call) => (call.tool === 'stats' ? new Promise((resolve) => { land = resolve; }) : WRITES_ON);
		await press('Refresh');
		assert.ok(isDisabled(buttons('Refresh')[0]));
		// A browser takes the focus from a button that is disabled; the stand-in document does not.
		page.document.focused = null;
		await act(() => land(STATS));
		assert.ok(!isDisabled(buttons('Refresh')[0]));
		assert.ok(page.document.activeElement === buttons('Refresh')[0]);

		await press('Refresh');
		buttons('Edit Docs')[0]!.focus();
		await act(() => land(STATS));
		assert.ok(page.document.activeElement === buttons('Edit Docs')[0]);

		// A read nobody pressed for takes none.
		page.document.focused = null;
		await reconnect({});
		await act(() => land(STATS));
		assert.ok(page.document.activeElement === page.document.body);
	});

	it('the first read takes no focus, and one document is announced as one', async () => {
		answer = (call) => (call.tool === 'stats' ? { ...STATS, document_count: 1 } : WRITES_ON);
		await open([DOCS]);
		await press('Docs');
		assert.equal(getAnnouncement().text, 'Docs: 1 document.');
		assert.ok(page.document.activeElement === page.document.body);
	});

	it('a failed read shows the reason, and Try again reads once more', async () => {
		answer = () => ({ success: false, error: 'tools are off' });
		await open([DOCS]);
		await press('Docs');
		assert.deepEqual(alerts(), ['tools are off']);
		assert.deepEqual(calls.map((c) => c.tool), ['stats'], 'no probe of a node that did not answer');
		answer = (call) => (call.tool === 'stats' ? STATS : WRITES_ON);
		await press('Try again');
		assert.match(text(), /1,234Documents/);
		assert.doesNotMatch(text(), /tools are off/);
		assert.equal(buttons('Try again').length, 0);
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
		await rebind();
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

	it('an editor tab is named for its connection, and follows a name changed elsewhere', async () => {
		await open([DOCS]);
		await press('New Connection');
		await press('Docs');
		await press('Edit Docs');
		assert.deepEqual(tabs(), ['New Connection', 'Docs', 'Edit Docs']);
		file = [{ ...DOCS, name: 'Manuals' }];
		await reconnect({});
		assert.deepEqual(tabs(), ['New Connection', 'Manuals', 'Edit Manuals']);
	});
});

describe('deleting', () => {
	it('is not offered while the list loads', async () => {
		await open([DOCS]);
		await press('Delete Docs');
		await reconnect({ fsReadJson: () => new Promise(() => undefined) });
		assert.ok(isDisabled(buttons('Delete')[0]));
		await press('Cancel');
		assert.ok(isDisabled(buttons('Delete Docs')[0]));
	});

	it('a failure in the open dialog moves the focus to Cancel', async () => {
		await open([DOCS]);
		const write = holdWrites();
		await press('Delete Docs');
		buttons('Delete')[0]!.focus();
		await press('Delete');
		await act(write.fail);
		assert.deepEqual(alerts(), ['"Docs" could not be deleted: disk full']);
		assert.ok(page.document.activeElement === buttons('Cancel')[0], 'Cancel has the focus');
		await press('Cancel');
		assert.deepEqual(alerts(), []);
	});

	it('failures after their dialogs were dismissed show in the sidebar, one line each, and open no dialog', async () => {
		await open([DOCS, COPY]);
		const write = holdWrites();
		for (const name of ['Docs', 'Copy']) {
			await press(`Delete ${name}`);
			await press('Delete');
			await press('Cancel');
		}
		await act(write.fail);
		assert.equal(dialogs().length, 0);
		assert.equal(alerts().length, 1);
		assert.match(alerts()[0]!, /"Docs" could not be deleted: disk full.*"Copy" could not be deleted: disk full/);
		assert.deepEqual(rows(), ['Docs', 'Copy']);

		// Asking for one again takes its line away; Dismiss takes the rest.
		await press('Delete Docs');
		assert.doesNotMatch(text(), /"Docs" could not be deleted/);
		await press('Cancel');
		await press('Dismiss');
		assert.deepEqual(alerts(), []);
	});

	for (const outcome of ['fail', 'land'] as const) {
		it(`a delete that ${outcome}s leaves another connection's open dialog alone`, async () => {
			await open([DOCS, COPY]);
			const write = holdWrites();
			await press('Delete Docs');
			await press('Delete');
			await press('Cancel');
			await press('Delete Copy');
			await act(write[outcome]);
			assert.equal(dialogs().length, 1);
			assert.match(dialogs()[0]!.textContent, /"Copy" is removed from your list/);
			assert.doesNotMatch(dialogs()[0]!.textContent, /Docs/);
			assert.deepEqual(alerts(), outcome === 'fail' ? ['"Docs" could not be deleted: disk fullDismiss'] : []);
		});
	}

	it('is sent once, however often it is confirmed while pending', async () => {
		await open([DOCS, COPY]);
		const write = holdWrites();
		await press('Delete Docs');
		const confirm = buttons('Delete')[0]!;
		await act(() => { confirm.click(); confirm.click(); });
		assert.ok(isDisabled(buttons('Deleting…')[0]));
		await press('Cancel');
		assert.ok(isDisabled(buttons('Delete Docs')[0]));
		assert.ok(!isDisabled(buttons('Delete Copy')[0]));
		await act(write.land);
		assert.equal(writes, 1);
		assert.deepEqual(file, [COPY]);
	});

	it('keeps the open editor from saving the connection back', async () => {
		await open([DOCS]);
		await press('Edit Docs');
		const write = holdWrites();
		await press('Delete Docs');
		await press('Delete');
		await press('Cancel');
		assert.ok(isDisabled(buttons('Save')[0]));
		assert.match(text(), /This connection is being deleted, so it cannot be saved\./);
		const enter = (): Promise<void> => act(() => { propsOf(nameField()).onKeyDown!({ key: 'Enter', nativeEvent: { isComposing: false } }); });
		await enter();
		await act(write.fail);
		assert.equal(writes, 1);

		// The connection is still there, so it can be saved again.
		writeGate = undefined;
		assert.ok(!isDisabled(buttons('Save')[0]));
		await enter();
		assert.equal(writes, 2);
		assert.deepEqual(tabs(), []);
	});
});
