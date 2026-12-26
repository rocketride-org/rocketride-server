// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The Trash page, mounted on the shell's stand-in document over a fake store:
 * what it lists, what Restore sends, and what is read again after it.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { DOCS, act, box, buttons, callsOf, click, connect, key, mountEach, openDocuments, press, reason, role, row, rows, show, space, tick, world } from './mount';
import type { ToolCall } from './mount';

interface Stored { object_id: string; parent: string | null; chunk_count: number }
/** The fake store: its documents, and the ids of those in the trash. */
let docs: Stored[];
let trash: Set<string>;

/** Answers `list_documents` as the tool does. */
const list = ({ input }: ToolCall) => {
	const { deleted = false, offset, limit } = input as { deleted?: boolean; offset: number; limit: number };
	const all = docs.filter((d) => trash.has(d.object_id) === deleted);
	return { success: true, documents: all.slice(offset, offset + limit), total: all.length, offset, has_more: offset + limit < all.length };
};
/** Answers `soft_delete` and `restore` as the tools of a node that takes writes do. */
const write = ({ tool, input }: ToolCall) => {
	const ids = input.object_ids as string[];
	if (ids.length === 0) return { success: false, error: `${tool} requires a non-empty "object_ids" array` };
	const found = ids.filter((id) => docs.some((d) => d.object_id === id));
	for (const id of found) if (tool === 'restore') trash.delete(id); else trash.add(id);
	return { success: true, object_ids: ids, matched_chunks: found.length };
};
const listed = (): unknown[] => callsOf('list_documents').map((c) => c.input);
const page = (): string => role('tabpanel').at(-1)!.textContent;
const alerts = (): string[] => role('alert').map((e) => e.textContent);
const restoreButton = (): FakeElement => buttons('Restore')[0]!;
const TRASHED = { deleted: true, offset: 0, limit: 100 };

/** Opens a connection on its Trash page. */
async function openTrash(): Promise<void> {
	await show(DOCS);
	await press('Trash');
}

mountEach();
beforeEach(() => {
	docs = ['a', 'b', ' c ', 'd'].map((id) => ({ object_id: id, parent: id === 'd' ? null : `/files/${id}.txt`, chunk_count: 2 }));
	trash = new Set(['b', ' c ', 'd']);
	world.answer = list;
	world.write = write;
});

describe('the Trash page', () => {
	it('asks for the trash only when it is opened, and lists it', async () => {
		await openDocuments();
		assert.deepEqual(listed(), [{ offset: 0, limit: 100 }]);
		await press('Trash');
		assert.deepEqual(listed().slice(1), [TRASHED]);
		assert.match(page(), /1–3 of 3/);
		assert.equal(getAnnouncement().text, 'Documents 1–3 of 3.');
		assert.equal(callsOf('restore').length, 0);
	});

	it('says an empty trash is empty', async () => {
		trash.clear();
		await openTrash();
		assert.match(page(), /The trash is empty/);
		assert.equal(getAnnouncement().text, 'The trash is empty.');
	});

	it('says so for a store that cannot list, with nothing to restore', async () => {
		world.answer = () => ({ success: false, error: 'this store does not list documents' });
		await openTrash();
		assert.match(page(), /This store does not list documents\.$/);
		assert.equal(buttons('Restore').length, 0);
	});

	it('shows why it cannot be read, and Try again reads once more', async () => {
		world.answer = () => { throw new Error('connection lost'); };
		await openTrash();
		assert.deepEqual(alerts(), ['connection lost']);
		world.answer = list;
		await press('Try again');
		assert.match(page(), /1–3 of 3/);
	});

	it('a connection bound to another store starts at that store\'s first page', async () => {
		docs = Array.from({ length: 150 }, (_, i) => ({ object_id: `id-${i}`, parent: null, chunk_count: 1 }));
		trash = new Set(docs.map((d) => d.object_id));
		await openTrash();
		await press('Next');
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.deepEqual(listed().at(-1), TRASHED);
	});

	it('says when there is no connection', async () => {
		connect(null);
		await openTrash();
		assert.match(page(), /Not connected to a server\./);
	});
});

describe('choosing what to restore', () => {
	it('a box, a click on the row, Enter and Space all tick a row, and once more unticks it', async () => {
		await openTrash();
		assert.equal(reason(restoreButton()), 'Select the documents to restore.');
		await tick(0);
		assert.deepEqual([box(0).checked, reason(restoreButton()), getAnnouncement().text], [true, '', '1 selected.']);
		await click(row(1));
		assert.equal(box(1).checked, true);
		await key(row(2), 'Enter');
		assert.match(page(), /3 selected/);
		await tick(0);
		assert.equal(await space(1), false, 'the page does not scroll');
		await key(row(2), 'Enter');
		assert.deepEqual([0, 1, 2].map((n) => box(n).checked), [false, false, false]);
		assert.match(page(), /0 selected/);
	});

	it('Space on the box itself is left to the box', async () => {
		await openTrash();
		assert.equal(await space(0, box(0)), true);
		assert.match(page(), /0 selected/);
	});

	it('names each box after its document', async () => {
		await openTrash();
		assert.deepEqual([0, 1, 2].map((n) => box(n).getAttribute('aria-label')), ['Select /files/b.txt', 'Select /files/ c .txt', 'Select d']);
		// The Tab key passes a page of boxes by, and the grid leaves a click on one to it.
		assert.equal((box(0) as { tabIndex?: number }).tabIndex, -1);
		assert.equal((box(0).parentNode as FakeElement).getAttribute('data-rr-actions'), 'true');
	});

	it('another page starts with nothing ticked', async () => {
		docs = Array.from({ length: 150 }, (_, i) => ({ object_id: `id-${i}`, parent: null, chunk_count: 1 }));
		trash = new Set(docs.map((d) => d.object_id));
		await openTrash();
		await tick(0);
		await press('Next');
		assert.match(page(), /101–150 of 150.*0 selected/);
	});
});

describe('Restore', () => {
	it('sends the ticked ids in one call, as they were listed, and reads the lists again', async () => {
		await openDocuments();
		await press('Trash');
		const before = [listed().length, callsOf('objdir').length];
		await tick(1);
		await tick(0);
		await press('Restore');
		assert.deepEqual(callsOf('restore').map((c) => c.input), [{ object_ids: [' c ', 'b'] }]);
		assert.deepEqual(rows().slice(-1).map((r) => r[1]), ['d']);
		assert.match(page(), /1–1 of 1.*0 selected.*2 documents restored\./);
		assert.match(role('tabpanel')[1]!.textContent, /1–3 of 3/, 'they are back on the Documents page');
		assert.deepEqual([listed().length, callsOf('objdir').length], [before[0]! + 2, before[1]! + 1]);
		assert.equal(getAnnouncement().text, '2 documents restored.', 'the lists read again do not talk over it');
	});

	it('is one call at a time', async () => {
		await openTrash();
		await tick(0);
		let land = (): void => undefined;
		world.write = (call) => new Promise((resolve) => { land = () => resolve(write(call)); });
		await press('Restore');
		assert.equal(reason(restoreButton()), 'Restoring…');
		await act(() => land());
		assert.match(page(), /1 document restored\./);
		assert.equal(callsOf('restore').length, 1);
	});

	it('goes to the page before when nothing is left of the last one, and stays otherwise', async () => {
		docs = Array.from({ length: 202 }, (_, i) => ({ object_id: `id-${i}`, parent: null, chunk_count: 1 }));
		trash = new Set(docs.map((d) => d.object_id));
		await openTrash();
		await press('Next');
		await press('Next');
		await tick(0);
		await press('Restore');
		assert.match(page(), /201–201 of 201/);
		await tick(0);
		await press('Restore');
		assert.match(page(), /101–200 of 200/);
		await press('Previous');
		assert.equal(getAnnouncement().text, 'Documents 1–100 of 200.', 'a page moved to is said again');
	});

	it('stays where it is when the page was restored whole and the next rows move up', async () => {
		docs = Array.from({ length: 350 }, (_, i) => ({ object_id: `id-${i}`, parent: null, chunk_count: 1 }));
		trash = new Set(docs.map((d) => d.object_id));
		await openTrash();
		await press('Next');
		for (let nth = 0; nth < 100; nth++) await tick(nth);
		await press('Restore');
		assert.match(page(), /101–200 of 250/);
	});

	it('does not page while it restores, so its page is still the one shown when it is done', async () => {
		docs = Array.from({ length: 350 }, (_, i) => ({ object_id: `id-${i}`, parent: null, chunk_count: 1 }));
		trash = new Set(docs.map((d) => d.object_id));
		await openTrash();
		await tick(0);
		let land = (): void => undefined;
		world.write = (call) => new Promise((resolve) => { land = () => resolve(write(call)); });
		await press('Restore');
		assert.equal(reason(buttons('Next').at(-1)!), 'Loading…');
		await act(() => land());
		assert.equal(reason(buttons('Next').at(-1)!), '');
	});

	it('a failure keeps the ticks and says why', async () => {
		await openTrash();
		await tick(0);
		world.write = () => ({ success: false, error: 'the store is busy' });
		await press('Restore');
		assert.deepEqual(alerts(), ['the store is busy']);
		assert.equal(box(0).checked, true);
		assert.equal(listed().length, 1, 'nothing changed, so nothing is read again');
		world.write = write;
		await press('Restore');
		assert.deepEqual([alerts(), trash.has('b')], [[], false]);
	});

	it('does not claim a restore when the store found none of them', async () => {
		await openTrash();
		await tick(0);
		docs = docs.filter((d) => d.object_id !== 'b');
		await press('Restore');
		assert.match(alerts()[0]!, /Nothing was restored/);
		assert.doesNotMatch(page(), /document restored/);
		assert.match(page(), /1–2 of 2/, 'the list is read again');
	});

	it('leaves nothing ticked, also when the list cannot be read again', async () => {
		await openTrash();
		await tick(0);
		world.answer = () => { throw new Error('connection lost'); };
		await press('Restore');
		assert.deepEqual([alerts(), box(0).checked], [['connection lost'], false]);
		assert.match(page(), /1 document restored\./);
	});

	it('takes a store that does not count what it found at its word', async () => {
		await openTrash();
		await tick(0);
		world.write = (call) => ({ ...write(call), matched_chunks: null });
		await press('Restore');
		assert.match(page(), /1 document restored\./);
	});

	it('Refresh takes the last outcome away', async () => {
		await openTrash();
		await tick(0);
		await press('Restore');
		await press('Refresh');
		assert.doesNotMatch(page(), /restored\./);
	});
});

describe('a node that takes no writes', () => {
	it('cannot restore, and the button says why until a Refresh finds writes on', async () => {
		world.write = ({ tool }) => { throw new Error(`No handler found for tool "${tool}" on node "rrvector_1"`); };
		await openTrash();
		await tick(0);
		assert.match(reason(restoreButton()), /takes no writes.*Allow writes through tools/);
		await act(() => restoreButton().click());
		assert.equal(callsOf('restore').length, 0);
		world.write = write;
		await press('Refresh');
		await tick(0);
		assert.equal(reason(restoreButton()), '');
	});

	it('a late word on writes does not replace a newer one', async () => {
		const probes: Array<(value: unknown) => void> = [];
		world.write = () => new Promise((resolve) => { probes.push(resolve); });
		await openTrash();
		await press('Refresh');
		await tick(0);
		// The Overview asks too, first.
		await act(() => probes.at(-1)!({ success: false, error: 'requires a non-empty "object_ids" array' }));
		await act(() => probes.forEach((land) => land({ success: false, error: 'writes through tools are off' })));
		assert.equal(reason(restoreButton()), '');
	});

	it('that was not found out is not guessed at: the restore is refused, and says what to turn on', async () => {
		world.write = () => { throw new Error('connection lost'); };
		await openTrash();
		await tick(0);
		assert.equal(reason(restoreButton()), '');
		world.write = () => { throw new Error('No handler found for tool "restore" on node "rrvector_1"'); };
		await press('Restore');
		assert.match(alerts()[0]!, /offers no restore tool\. Turn on "Allow writes through tools"/);
	});
});
