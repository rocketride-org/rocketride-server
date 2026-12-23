// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The Documents page, mounted on the shell's stand-in document over a fake
 * store: what it asks for, how it pages, and every way a page can not arrive.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import { DOCS, STATS, act, buttons, callsOf, connect, hold, key, openDocuments, press, reason, role, rows, show, text, mountEach, world } from './mount';
import type { ToolCall } from './mount';

const FAQ = { ...DOCS, storeNodeId: 'rrvector_2' };
/** The nth document of the fake store. */
const nth = (n: number) => ({ object_id: `id-${String(n).padStart(4, '0')}`, parent: `/files/${n}.txt`, chunk_count: n + 1 });
/** Answers as the tool does, over a store of so many documents. */
const store = (total: number) => ({ input }: ToolCall) => {
	const { offset, limit } = input as { offset: number; limit: number };
	const documents = Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) => nth(offset + i));
	return { success: true, documents, total, offset, has_more: offset + limit < total };
};
const offsets = (): unknown[] => callsOf('list_documents').map((c) => c.input.offset);
const alerts = (): string[] => role('alert').map((e) => e.textContent);

mountEach();
beforeEach(() => { world.answer = store(250); });

describe('the Documents page', () => {
	it('asks for nothing until it is opened, then for the first page only', async () => {
		await show(DOCS);
		assert.deepEqual(callsOf('list_documents'), []);
		await press('Documents');
		assert.deepEqual(callsOf('list_documents'), [{ address: 'acme.kb', nodeId: 'rrvector_1', tool: 'list_documents', input: { offset: 0, limit: 100 } }]);
		assert.equal(rows().length, 100);
		assert.deepEqual(rows()[0], ['/files/0.txt', 'id-0000', '1']);
		assert.match(text(), /1–100 of 250/);
		assert.equal(getAnnouncement().text, 'Documents 1–100 of 250.');
	});

	it('keeps its page while another tab is shown', async () => {
		await openDocuments();
		await press('Next');
		await press('Overview');
		await press('Documents');
		assert.deepEqual(offsets(), [0, 100]);
		assert.match(text(), /101–200 of 250/);
	});

	it('Next and Previous ask for the neighbouring offsets, up to each end', async () => {
		await openDocuments();
		assert.equal(reason(buttons('Previous')[0]!), 'This is the first page.');
		await press('Next');
		await press('Next');
		assert.deepEqual(offsets(), [0, 100, 200]);
		assert.equal(rows().length, 50);
		assert.match(text(), /201–250 of 250/);
		assert.equal(reason(buttons('Next')[0]!), 'This is the last page.');
		assert.ok(world.page.document.activeElement === buttons('Next')[0], 'the pressed button keeps the focus at the end');
		await press('Previous');
		assert.deepEqual(offsets(), [0, 100, 200, 100]);
	});

	it('while a page is read the rows stay and no second one can be asked for', async () => {
		await openDocuments();
		const pages = hold('list_documents');
		await press('Next');
		for (const name of ['Previous', 'Next', 'Refresh']) assert.equal(reason(buttons(name).at(-1)!), 'Loading…');
		await act(() => buttons('Next')[0]!.click());
		assert.deepEqual(offsets(), [0, 100]);
		assert.match(text(), /1–100 of 250/);
		await act(() => pages[0]!.land(store(250)(callsOf('list_documents')[1]!)));
		assert.match(text(), /101–200 of 250/);
	});

	it('Refresh reads the shown page again', async () => {
		await openDocuments();
		await press('Next');
		world.answer = store(120);
		await press('Refresh');
		assert.deepEqual(offsets(), [0, 100, 100]);
		assert.match(text(), /101–120 of 120/);
	});

	it('a page moved to is a new grid, opened at its top; a refreshed one stays where it was', async () => {
		await openDocuments();
		const first = role('grid')[0];
		await press('Refresh');
		assert.ok(role('grid')[0] === first);
		await press('Next');
		assert.ok(role('grid')[0] !== first);
	});

	it('never counts fewer documents than it shows', async () => {
		// The rows and the count are two reads: documents can arrive between them.
		world.answer = (call) => ({ ...store(12)(call), total: 10 });
		await openDocuments();
		assert.match(text(), /1–12 of 12/);
	});

	it('a page the store no longer reaches says so, and Previous still works', async () => {
		await openDocuments();
		await press('Next');
		world.answer = store(40);
		await press('Refresh');
		assert.match(text(), /0 of 40.*No documents on this page/);
		await press('Previous');
		assert.match(text(), /1–40 of 40/);
	});

	it('Enter on a row says the row', async () => {
		await openDocuments();
		await key(role('row')[2]!, 'Enter');
		assert.equal(getAnnouncement().text, '/files/2.txt, object ID id-0002, 3 chunks.');
	});

	it('Previous never asks for a page before the first', async () => {
		world.answer = (call) => ({ ...store(250)(call), offset: 30 });
		await openDocuments();
		await press('Previous');
		assert.deepEqual(offsets(), [0, 0]);
	});

	it('takes the store\'s word for whether a page follows, not the total\'s', async () => {
		world.answer = (call) => ({ ...store(250)(call), has_more: false });
		await openDocuments();
		assert.equal(reason(buttons('Next')[0]!), 'This is the last page.');
		world.answer = (call) => ({ ...store(100)(call), has_more: true });
		await press('Refresh');
		assert.equal(reason(buttons('Next')[0]!), '');
	});

	it('gives a path and an id their whole value as a tooltip, as text', async () => {
		const path = `<img src=x>/${'long/'.repeat(40)}`;
		const documents = [{ object_id: 'id-a', parent: path, chunk_count: 1 }, { object_id: 'id-b', parent: null, chunk_count: 1 }];
		world.answer = () => ({ success: true, documents, total: 2, offset: 0, has_more: false });
		await openDocuments();
		assert.deepEqual(role('gridcell').map((c) => c.getAttribute('title')), [path, 'id-a', null, '', 'id-b', null]);
		assert.equal(rows()[0]![0], path);
	});

	it('shows an empty store as empty', async () => {
		world.answer = store(0);
		await openDocuments();
		assert.match(text(), /No documentsSend files/);
		assert.deepEqual([role('grid').length, buttons('Next').length], [0, 0]);
	});

	it('says Loading until the first page lands', async () => {
		const pages = hold('list_documents');
		await openDocuments();
		assert.match(text(), /Loading…/);
		await act(() => pages[0]!.land(store(1)(callsOf('list_documents')[0]!)));
		assert.match(text(), /1–1 of 1/);
	});
});

describe('a page that does not arrive', () => {
	it('shows the refusal, and Try again reads once more', async () => {
		world.answer = () => ({ success: false, error: 'the store could not be opened' });
		await openDocuments();
		assert.deepEqual(alerts(), ['the store could not be opened']);
		assert.doesNotMatch(role('tabpanel')[1]!.textContent, /Loading|No documents/);
		world.answer = store(3);
		await press('Try again');
		assert.deepEqual(alerts(), []);
		assert.match(text(), /1–3 of 3/);
	});

	it('keeps the rows when Next fails, and Try again asks for the failed page', async () => {
		await openDocuments();
		world.answer = () => { throw new Error('connection lost'); };
		await press('Next');
		assert.deepEqual(alerts(), ['connection lost']);
		assert.match(text(), /1–100 of 250/);
		assert.ok(world.page.document.activeElement === buttons('Next')[0]);
		world.answer = store(250);
		await press('Try again');
		assert.deepEqual(offsets(), [0, 100, 100]);
		assert.match(text(), /101–200 of 250/);
	});

	it('a late page for a previous connection is ignored', async () => {
		const pages = hold('list_documents');
		await openDocuments();
		await show(FAQ);
		assert.deepEqual(callsOf('list_documents').map((c) => c.nodeId), ['rrvector_1', 'rrvector_2']);
		await act(() => pages[1]!.land(store(7)(callsOf('list_documents')[1]!)));
		await act(() => pages[0]!.land(store(250)(callsOf('list_documents')[0]!)));
		assert.match(text(), /1–7 of 7/);
		assert.doesNotMatch(text(), /of 250/);
	});

	it('a late answer to an earlier read does not replace a newer one', async () => {
		const pages = hold('list_documents');
		await openDocuments();
		// An edit that keeps the store reads the page again.
		await show({ ...DOCS, name: 'Manuals' });
		await act(() => pages[1]!.land(store(7)(callsOf('list_documents')[1]!)));
		await act(() => pages[0]!.fail('connection lost'));
		assert.match(text(), /1–7 of 7/);
		assert.deepEqual(alerts(), []);
	});

	it('a late page does not replace a newer one', async () => {
		const pages = hold('list_documents');
		await openDocuments();
		await show({ ...DOCS, name: 'Manuals' });
		await act(() => pages[1]!.land(store(7)(callsOf('list_documents')[1]!)));
		await act(() => pages[0]!.land(store(250)(callsOf('list_documents')[0]!)));
		assert.match(text(), /1–7 of 7/);
	});

	it('a connection bound to another store starts at that store\'s first page', async () => {
		await openDocuments();
		await press('Next');
		await show(FAQ);
		assert.deepEqual(callsOf('list_documents').map((c) => [c.nodeId, c.input.offset]), [['rrvector_1', 0], ['rrvector_1', 100], ['rrvector_2', 0]]);
	});

	it('says there is no connection, and reads the same page after a reconnect', async () => {
		await openDocuments();
		await press('Next');
		const client = (globalThis as { __shellTestClient?: unknown }).__shellTestClient;
		connect(null);
		await show(DOCS);
		assert.match(role('tabpanel')[1]!.textContent, /Not connected to a server/);
		connect(client);
		await show(DOCS);
		assert.deepEqual(offsets(), [0, 100, 100]);
	});
});

describe('a store that cannot list', () => {
	const SENTENCE = /This store does not list documents\.$/;
	const noTool = (): never => { throw new Error('No handler found for tool "list_documents" on node "rrvector_1"'); };

	it('says so when its node offers no such tool', async () => {
		world.answer = noTool;
		world.stats = () => ({ ...STATS, document_count: null });
		await openDocuments();
		assert.match(role('tabpanel')[1]!.textContent, SENTENCE);
		assert.deepEqual([alerts(), role('grid').length, buttons('Next').length], [[], 0, 0]);
		assert.equal(getAnnouncement().text, 'This store does not list documents.');
	});

	it('is not what any other failure of the call says', async () => {
		world.answer = () => { throw new Error('connection lost'); };
		world.stats = () => ({ ...STATS, document_count: null });
		await openDocuments();
		assert.deepEqual(alerts(), ['connection lost']);
		assert.doesNotMatch(role('tabpanel')[1]!.textContent, SENTENCE);
	});

	it('says so when its tool refuses', async () => {
		world.answer = () => ({ success: false, error: 'rrvector.list_documents is not available: this store does not list documents' });
		await openDocuments();
		assert.match(role('tabpanel')[1]!.textContent, SENTENCE);
	});

	it('is told apart from a node whose tools are off, and from one that counts documents', async () => {
		world.answer = noTool;
		world.stats = () => { throw new Error('No handler found for tool "stats" on node "rrvector_1"'); };
		await openDocuments();
		assert.match(alerts().at(-1)!, /Expose as tools/);
		assert.doesNotMatch(role('tabpanel')[1]!.textContent, SENTENCE);
		world.stats = () => STATS;
		await press('Try again');
		assert.match(alerts().at(-1)!, /No handler found/);
	});
});
