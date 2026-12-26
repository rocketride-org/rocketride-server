// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Uploading on the Documents page: who offers it, what is sent where, and what is said of each file. */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { elementsUnder, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { DOCS, act, buttons, callsOf, described, elements, mountEach, openDocuments, press, reason, shellEvent, show, signIn, source, text, world } from './mount';
import type { SentFile } from './mount';

const ZONE = 'Drop files here, or click to choose them';
const DONE = 'The pipeline is done with it. The store holds 3 chunks under this name.';
const PART = 'The store may now hold a part of it, or still what it held under this name before.';
const ONE = { documents: [{ object_id: 'o1', parent: 'old.txt', chunk_count: 1 }], total: 1, offset: 0, has_more: false };

/** The place to drop files on, if there is one. */
const zone = (): FakeElement | undefined => elements().find((e) => e.getAttribute('aria-label') === ZONE);

/** Drops files. */
const dropFiles = (...files: File[]): Promise<void> => act(() => {
	propsOf(zone()!).onDrop!({ preventDefault: () => undefined, dataTransfer: { files } });
});

/** Drops files of these names. */
const drop = (...names: string[]): Promise<void> => dropFiles(...names.map((name) => new File(['some text'], name)));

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

	it('an empty store says to upload above only where that can be done', async () => {
		const none = () => ({ success: true, documents: [], total: 0, offset: 0, has_more: false });
		world.interfaces = () => described(source('dropper_1'));
		world.write = () => ({ success: false, error: 'soft_delete requires a non-empty "object_ids" array' });
		world.answer = none;
		await openDocuments();
		assert.match(text(), /Upload files above\./);
		world.write = () => { throw new Error('No handler found for tool "soft_delete" on node "rrvector_1"'); };
		await press('Refresh');
		assert.doesNotMatch(text(), /Upload files above/);
		assert.match(text(), /Send files to the source of this pipeline that feeds the store/);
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
		assert.deepEqual(said(), { 'a b.txt': DONE });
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

	it('names every store the files go to, and the documents that are there already', async () => {
		const files = { nodeId: 'files_1', lanes: ['text'] };
		await open(source('dropper_1', { stores: [{ nodeId: 'rrvector_1', lanes: ['documents'] }, files] }), source('hook'));
		await drop('old.txt', 'new.txt');
		assert.match(text(), /to every store its source feeds\./);
		assert.match(text(), /cancelled or fails part-way may leave that document incomplete\. Already in this store: old\.txt\./);
		await press('dropper_1');
		assert.match(text(), /as shown here to rrvector_1 and files_1\./);
		await press('hook');
		assert.match(text(), /as shown here to rrvector_1\./);
		await press('Remove old.txt');
		assert.ok(!text().includes('Already in this store'));
	});

	it('knows a document by the folders read too, and counts the names past the first five', async () => {
		world.paths = ['1', '2', '3', '4', '5', '6', '7'];
		await open(source('dropper_1'));
		await drop('1', '2', '3', '4', '5', '6', '7', '8');
		assert.match(text(), /Already in this store: 1, 2, 3, 4, 5 and 2 more\./);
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
		assert.match(said()['a.txt']!, /The store holds 3 chunks/);
	});

	it('an empty file has nothing to send, so the pipeline works on it at once', async () => {
		await open(source('dropper_1'));
		const closed = holdStep('close');
		await dropFiles(new File([], 'empty.txt'));
		await press('Upload 1 file');
		assert.deepEqual(world.sent[0]!.steps, ['open', 'close']);
		assert.deepEqual(said(), { 'empty.txt': 'Sent. The pipeline is working on it…' });
		await act(() => closed.get('empty.txt')!({ objectId: 'a' }));
		assert.deepEqual(said(), { 'empty.txt': DONE });
	});

	it('counts one chunk as one, and says where the node stopped counting', async () => {
		await open(source('dropper_1'));
		const answer = world.answer;
		for (const [total, truncated, holds] of [[1, false, '1 chunk'], [0, false, '0 chunks'], [10000, true, 'at least 10,000 chunks']] as const) {
			world.answer = (call) => (call.tool === 'get' ? { success: true, chunks: [], total, truncated } : answer(call));
			await drop('a.txt');
			await press('Upload 1 file');
			assert.deepEqual(said(), { 'a.txt': `The pipeline is done with it. The store holds ${holds} under this name.` });
		}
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
		assert.deepEqual(said(), { 'bad.txt': `too large. ${PART}`, 'a.txt': DONE });
	});

	it('a pipeline that failed on a file says so in its result: that is a failure, and the store is not asked', async () => {
		await open(source('dropper_1'));
		const step = world.step;
		const errors: Record<string, unknown> = { 'a.txt': { message: 'parser exploded', file: 'x.py', line: 3 }, 'b.txt': 'refused', 'c.txt': { code: 3 } };
		world.step = (file, name) => (name === 'close' && errors[file.name] ? { objectId: 'x', error: errors[file.name] } : step(file, name));
		await drop('a.txt', 'b.txt', 'c.txt', 'd.txt');
		await press('Upload 4 files');
		assert.deepEqual(said(), { 'a.txt': `parser exploded. ${PART}`, 'b.txt': `refused. ${PART}`, 'c.txt': `The pipeline failed on it. ${PART}`, 'd.txt': DONE });
		assert.deepEqual(callsOf('get').map(({ input }) => input.object_id), ['id of d.txt']);
	});

	it('reads the list again after a failure in the result, since a part may be stored', async () => {
		await open(source('dropper_1'));
		world.step = (_file, name) => (name === 'close' ? { objectId: 'x', error: 'refused' } : undefined);
		await drop('a.txt');
		const lists = callsOf('list_documents').length;
		await press('Upload 1 file');
		assert.deepEqual(said(), { 'a.txt': `refused. ${PART}` });
		assert.equal(callsOf('list_documents').length, lists + 1);
	});

	it('a document that is not found yet can be looked for again', async () => {
		await open(source('dropper_1'));
		const answer = world.answer;
		world.answer = (call) => (call.tool === 'get' ? { success: false, error: 'no document with this id' } : answer(call));
		await drop('late.txt', 'other.txt');
		await press('Upload 2 files');
		assert.match(said()['late.txt']!, /^The pipeline is done with it\. Its document was not found in the store yet: no document with this id/);
		const lists = callsOf('list_documents').length;
		await press('Check late.txt again');
		assert.match(said()['late.txt']!, /not found in the store yet/);
		assert.equal(callsOf('list_documents').length, lists, 'nothing new to list');
		world.answer = answer;
		await press('Check late.txt again');
		assert.equal(said()['late.txt'], DONE);
		assert.equal(callsOf('get').at(-1)!.input.object_id, 'id of late.txt');
		assert.equal(callsOf('list_documents').length, lists + 1, 'the list is read again');
		assert.equal(buttons('Check late.txt again').length, 0);
		assert.equal(buttons('Check other.txt again').length, 1);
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
		for (const [name, state] of Object.entries(said())) assert.match(state, /^Cancelled\. The store may now hold a part of it, or still what it held/, name);
		assert.equal(callsOf('get').length, 0);
	});

	it('a file cancelled while the pipeline works on it is cancelled, whatever the server calls it', async () => {
		await open(source('dropper_1'));
		const letGo = holdStep('close');
		await drop('a.txt', 'b.txt');
		await press('Upload 2 files');
		await press('Cancel all');
		await act(() => {
			letGo.get('a.txt')!(Promise.reject(new Error('request aborted')));
			letGo.get('b.txt')!({ objectId: 'b', error: { message: 'request aborted' } });
		});
		assert.deepEqual(said(), { 'a.txt': `Cancelled. ${PART}`, 'b.txt': `Cancelled. ${PART}` });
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
		assert.match(text(), /being uploaded now: a\.txt\. Choose it again/);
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

	// The shell keeps one client for all sessions, so only its events tell.
	const ANN = { userId: 'ann', organization: { id: 'acme' } };
	for (const [what, event, payload, stops, at = ANN] of [
		['another person signs in', 'shell:login', { user: { ...ANN, userId: 'bob' } }, true],
		['the organization changes', 'shell:accountUpdate', { ...ANN, organization: { id: 'other' } }, true],
		['the person signs out', 'shell:logout', {}, true],
		['the same person is signed in again', 'shell:login', { user: { ...ANN } }, false],
		['the account is updated', 'shell:accountUpdate', { ...ANN, displayName: 'Ann' }, false],
		['the shell first says who it is', 'shell:accountUpdate', ANN, false, null],
	] as const) {
		it(`${stops ? 'stops' : 'goes on'} when ${what}`, async () => {
			signIn(at ?? undefined);
			await open(source('dropper_1'));
			holdStep('write');
			await drop('1.txt', '2.txt', '3.txt', '4.txt', '5.txt', '6.txt');
			await press('Upload 6 files');
			await drop('next.txt');
			await shellEvent(event, payload);
			assert.deepEqual(world.sent.map(({ steps }) => steps.includes('cancel')), Array(5).fill(stops));
			assert.equal(said()['next.txt'], stops ? undefined : 'Not sent yet', 'what was chosen and not sent');
			assert.equal(Object.keys(said()).length, stops ? 6 : 7, 'what was sent stays listed');
		});
	}

	it('a file stopped while the sources are read is not offered again when they feed no more', async () => {
		await open(source('dropper_1'));
		await drop('a.txt', 'b.txt');
		let answer: (value: unknown) => void = () => undefined;
		world.interfaces = () => new Promise((resolve) => { answer = resolve; });
		await press('Upload 2 files');
		await press('Cancel a.txt');
		await act(() => answer(described(source('dropper_1', { stores: [] }))));
		assert.deepEqual(said(), { 'a.txt': 'Cancelled before it was sent.', 'b.txt': 'Not sent yet' });
		assert.equal(world.sent.length, 0);
	});

	it('a node that stops taking writes takes the button of chosen files away', async () => {
		await open(source('dropper_1'));
		await drop('a.txt');
		assert.equal(buttons('Upload 1 file').length, 1);
		world.write = () => { throw new Error('No handler found for tool "soft_delete" on node "rrvector_1"'); };
		await press('Refresh');
		assert.equal(buttons('Upload 1 file').length, 0);
		assert.match(reason(buttons('Upload files')[0]!), /Allow writes through tools/);
		assert.deepEqual(said(), { 'a.txt': 'Not sent yet' });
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
