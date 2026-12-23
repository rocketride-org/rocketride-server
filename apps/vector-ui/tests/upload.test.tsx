// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Uploading on the Documents page: who offers it, what is sent where, and what is said of each file. */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { elementsUnder, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { DOCS, act, buttons, callsOf, connect, described, elements, mountEach, openDocuments, press, reason, show, source, text, world } from './mount';
import type { SentFile } from './mount';

const ZONE = 'Drop files here, or click to choose them';
const ONE = { documents: [{ object_id: 'o1', parent: 'old.txt', chunk_count: 1 }], total: 1, offset: 0, has_more: false };

/** The place to drop files on, if there is one. */
const zone = (): FakeElement | undefined => elements().find((e) => e.getAttribute('aria-label') === ZONE);

/** Drops files of these names. */
const drop = (...names: string[]): Promise<void> => act(() => {
	const files = names.map((name) => new File(['some text'], name));
	propsOf(zone()!).onDrop!({ preventDefault: () => undefined, dataTransfer: { files } });
});

/** What is said of each file, by its name. */
const said = (): Record<string, string> => {
	const list = elements().find((e) => e.getAttribute('aria-label') === 'Files');
	return Object.fromEntries((list ? elementsUnder(list) : []).filter((e) => e.tagName === 'LI').map((li) => {
		const [name, state] = elementsUnder(li).filter((e) => e.tagName === 'SPAN' && e.parentNode === li);
		return [name!.textContent, state!.textContent];
	}));
};

/** Holds one step of every file until the test lets it go. */
function holdStep(held: string): Map<string, (value?: unknown) => void> {
	const letGo = new Map<string, (value?: unknown) => void>();
	const before = world.step;
	world.step = (file, step) => (step === held ? new Promise((resolve) => letGo.set(file.name, resolve)) : before(file, step));
	return letGo;
}

/** Opens the page of a store fed by these sources, on a node that takes writes. */
async function open(...sources: Array<Record<string, unknown>>): Promise<void> {
	world.interfaces = () => described(...sources);
	world.write = () => ({ success: false, error: 'soft_delete requires a non-empty "object_ids" array' });
	world.answer = ({ tool }) => (tool === 'get' ? { success: true, chunks: [], total: 3, offset: 0, has_more: false, truncated: false } : { success: true, ...ONE });
	await openDocuments();
}

describe('who offers an upload', () => {
	mountEach();

	it('a server that does not say which source feeds the store: a sentence, nothing to send with', async () => {
		await open(source('dropper_1', { stores: undefined }));
		assert.equal(zone(), undefined);
		assert.match(text(), /this server does not say which source of the pipeline feeds the store/);
	});

	it('a pipeline none of whose sources feeds this store: a sentence, nothing to send with', async () => {
		await open(source('dropper_1', { stores: [] }));
		assert.equal(zone(), undefined);
		assert.match(text(), /no source of this pipeline that takes files feeds this store/);
	});

	it('a node that takes no writes: a button that is off and says which setting it is', async () => {
		world.interfaces = () => described(source('dropper_1'));
		world.answer = () => ({ success: true, ...ONE });
		await openDocuments();
		assert.equal(zone(), undefined);
		assert.match(reason(buttons('Upload files')[0]!), /Allow writes through tools/);
	});

	it('Refresh asks again', async () => {
		await open(source('dropper_1', { stores: [] }));
		world.interfaces = () => described(source('dropper_1'));
		await press('Refresh');
		assert.ok(zone());
	});
});

describe('uploading', () => {
	mountEach();

	it('sends nothing until the button is pressed, and says what the names mean', async () => {
		await open(source('dropper_1'), source('dropper_2', { stores: [] }));
		await drop('a b.txt', 'c.pdf');
		assert.equal(world.sent.length, 0);
		assert.deepEqual(said(), { 'a b.txt': 'Not sent yet', 'c.pdf': 'Not sent yet' });
		assert.match(text(), /in the trash too, the file takes its place/);
		await press('Remove c.pdf');
		await press('Upload 1 file');
		assert.deepEqual(world.sent, [{ address: 'acme.kb.dropper_1', name: 'a b.txt', steps: ['open', 'write', 'close'] }]);
		assert.deepEqual(said(), { 'a b.txt': 'In the store, with 3 chunks.' });
		assert.deepEqual(callsOf('get').map(({ input }) => input.object_id), ['id of a b.txt']);
	});

	it('reads the lists again once all files are through', async () => {
		await open(source('dropper_1'));
		await press('Trash');
		await press('Documents');
		const letGo = holdStep('close');
		await drop('a.txt', 'b.txt');
		await press('Upload 2 files');
		const [lists, paths] = [callsOf('list_documents').length, callsOf('objdir').length];
		await act(() => letGo.get('a.txt')!({ objectId: 'a' }));
		assert.equal(callsOf('list_documents').length, lists, 'one of them is still on its way');
		await act(() => letGo.get('b.txt')!({ objectId: 'b' }));
		// Documents and Trash.
		assert.equal(callsOf('list_documents').length, lists + 2);
		assert.equal(callsOf('objdir').length, paths + 1);
	});

	it('of several sources that feed the store, waits for one to be chosen', async () => {
		await open(source('dropper_1', { name: 'Letters' }), source('hook', { name: 'Invoices' }));
		await drop('a.txt');
		assert.match(reason(buttons('Upload 1 file')[0]!), /Choose the source/);
		await press('Invoices');
		await press('Upload 1 file');
		assert.deepEqual(world.sent.map(({ address }) => address), ['acme.kb.hook']);
	});

	it('shows how far a file is, and that the pipeline works on it', async () => {
		await open(source('dropper_1'));
		const written = holdStep('write');
		const closed = holdStep('close');
		await drop('a.txt');
		await press('Upload 1 file');
		assert.equal(said()['a.txt'], 'Sending… 0%');
		assert.equal(propsOf(elements().find((e) => e.tagName === 'PROGRESS')!).value, 0);
		await act(() => written.get('a.txt')!());
		assert.match(said()['a.txt']!, /working on it/);
		await act(() => closed.get('a.txt')!({ objectId: 'a' }));
		assert.match(said()['a.txt']!, /In the store/);
	});

	it('a file that fails says why, and the others go through', async () => {
		await open(source('dropper_1'));
		const step = world.step;
		world.step = (file, name) => {
			if (file.name === 'bad.txt' && name === 'write') throw new Error('too large');
			return step(file, name);
		};
		await drop('bad.txt', 'a.txt');
		await press('Upload 2 files');
		assert.deepEqual(said(), { 'bad.txt': 'too large', 'a.txt': 'In the store, with 3 chunks.' });
	});

	it('a file the pipeline took and stored nothing of is not called stored', async () => {
		await open(source('dropper_1'));
		const answer = world.answer;
		world.answer = (call) => (call.tool === 'get' ? { success: false, error: 'no document with this id' } : answer(call));
		await drop('empty.png');
		await press('Upload 1 file');
		assert.match(said()['empty.png']!, /the store shows no document for it: no document with this id/);
	});

	it('a check that does not get through claims neither', async () => {
		await open(source('dropper_1'));
		const answer = world.answer;
		world.answer = (call) => { if (call.tool === 'get') throw new Error('timed out'); return answer(call); };
		await drop('a.txt');
		await press('Upload 1 file');
		assert.match(said()['a.txt']!, /Whether the store holds it could not be read: timed out/);
	});

	it('Cancel stops one file, and Cancel all the rest', async () => {
		await open(source('dropper_1'));
		const letGo = holdStep('write');
		await drop('a.txt', 'b.txt', 'c.txt');
		await press('Upload 3 files');
		const step = world.step;
		world.step = (file, name) => { if (name === 'close' && file.steps.includes('cancel')) throw new Error('cancelled'); return step(file, name); };
		await press('Cancel a.txt');
		const stepsOf = (name: string): string[] => world.sent.find((file: SentFile) => file.name === name)!.steps;
		assert.ok(stepsOf('a.txt').includes('cancel'));
		assert.ok(!stepsOf('b.txt').includes('cancel'));
		await press('Cancel all');
		await act(() => { for (const go of letGo.values()) go(); });
		for (const [name, state] of Object.entries(said())) assert.match(state, /^Cancelled\. What was stored of it before stays/, name);
		assert.equal(callsOf('get').length, 0);
	});

	it('keeps the focus on the panel when the pressed button goes with its file', async () => {
		await open(source('dropper_1'));
		await drop('a.txt', 'b.txt');
		await press('Remove a.txt');
		assert.equal((world.page.document.activeElement as unknown as FakeElement).getAttribute('aria-label'), 'Upload');
	});

	it('starts a new upload without the files of the last one', async () => {
		await open(source('dropper_1'));
		await drop('a.txt');
		await press('Upload 1 file');
		await drop('b.txt');
		assert.deepEqual(Object.keys(said()), ['a.txt', 'b.txt']);
		await press('Upload 1 file');
		assert.deepEqual(Object.keys(said()), ['b.txt']);
		assert.equal(world.sent.length, 2);
	});

	it('a file with the name of a listed one takes its place, unless that one is on its way', async () => {
		await open(source('dropper_1'));
		await drop('a.txt', 'a.txt');
		await drop('a.txt', 'b.txt');
		assert.ok(!text().includes('Not added'));
		assert.deepEqual(Object.keys(said()), ['a.txt', 'b.txt']);
		assert.equal(buttons('Upload 2 files').length, 1);
		const letGo = holdStep('close');
		await press('Upload 2 files');
		await drop('a.txt', 'c.txt');
		assert.match(text(), /being uploaded now: a\.txt/);
		assert.deepEqual(Object.keys(said()), ['a.txt', 'b.txt', 'c.txt']);
		assert.match(reason(buttons('Upload 1 file')[0]!), /Uploading/);
		await act(() => { for (const go of letGo.values()) go({ objectId: 'x' }); });
		assert.equal(world.sent.length, 2);
	});

	it('sends nothing through a source that stopped feeding the store meanwhile, and keeps the files', async () => {
		await open(source('dropper_1'), source('hook', { name: 'Hook' }));
		await drop('a.txt');
		await press('dropper_1');
		world.interfaces = () => described(source('dropper_1', { stores: [] }), source('hook'));
		await press('Upload 1 file');
		assert.equal(world.sent.length, 0);
		assert.match(text(), /Nothing was sent: dropper_1 no longer feeds this store/);
		assert.deepEqual(said(), { 'a.txt': 'Not sent yet' });
	});

	it('goes on while another tab is shown, and stops with the connection it was started on', async () => {
		await open(source('dropper_1'));
		const letGo = holdStep('write');
		await drop('a.txt');
		await press('Upload 1 file');
		await press('Overview');
		assert.deepEqual(world.sent[0]!.steps, ['open', 'write']);
		// The connection turns to another store: what was started for the first does not follow it there.
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.ok(world.sent[0]!.steps.includes('cancel'));
		const lists = callsOf('list_documents').length;
		await act(() => letGo.get('a.txt')!());
		assert.equal(callsOf('list_documents').length, lists);
		assert.deepEqual(said(), {});
	});

	it('stops when another client takes the place of the one it was started on', async () => {
		await open(source('dropper_1'));
		holdStep('write');
		await drop('a.txt');
		await press('Upload 1 file');
		connect(null);
		await show(DOCS);
		assert.ok(world.sent[0]!.steps.includes('cancel'));
	});

	it('an upload cut off before a file was open reads nothing again', async () => {
		await open(source('dropper_1'));
		world.step = () => { throw new Error('no connection allowed'); };
		await drop('a.txt');
		const lists = callsOf('list_documents').length;
		await press('Upload 1 file');
		assert.deepEqual(said(), { 'a.txt': 'no connection allowed' });
		assert.equal(callsOf('list_documents').length, lists);
	});
});
