// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Moving documents to the trash, mounted on the shell's stand-in document over
 * a fake store: what staging keeps, what is asked first, the one call, and what
 * is left when it fails.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { propsOf } from '../../../packages/shell/src/util/testDom';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import { DOCS, act, box, buttons, callsOf, click, elements, key, mountEach, openDocuments, press, reason, role, row, show, space, text, tick, type, world } from './mount';
import type { ToolCall } from './mount';

/** The fake store: its documents' ids, and those in the trash. */
let docs: string[];
let trash: Set<string>;

const list = ({ input }: ToolCall) => {
	const { deleted = false, parent, offset, limit } = input as { deleted?: boolean; parent?: string; offset: number; limit: number };
	const all = docs.filter((id) => trash.has(id) === deleted && (parent === undefined || parent === `/files/${id}`));
	return { success: true, documents: all.slice(offset, offset + limit).map((id) => ({ object_id: id, parent: `/files/${id}`, chunk_count: 1 })), total: all.length, offset, has_more: offset + limit < all.length };
};
const write = ({ tool, input }: ToolCall) => {
	const ids = input.object_ids as string[];
	if (ids.length === 0) return { success: false, error: `${tool} requires a non-empty "object_ids" array` };
	const found = ids.filter((id) => docs.includes(id));
	for (const id of found) if (tool === 'restore') trash.delete(id); else trash.add(id);
	return { success: true, object_ids: ids, matched_chunks: found.length };
};
/** The calls that name a document; the probe names none. */
const sent = (): unknown[] => callsOf('soft_delete').map((c) => c.input.object_ids as string[]).filter((ids) => ids.length > 0);
const bar = (): string => elements().find((e) => e.getAttribute('aria-label') === 'Staged for the trash')?.textContent ?? '';
const dialog = (): string => role('dialog')[0]?.textContent ?? '';
const alerts = (): string[] => role('alert').map((e) => e.textContent);
/** Stages the first documents and asks to move them. */
async function stage(count: number): Promise<void> {
	await openDocuments();
	for (let nth = 0; nth < count; nth++) await tick(nth);
}
/** Presses the bar's button, then the dialog's. */
async function apply(): Promise<void> {
	await press('Move to trash');
	await press('Move to trash');
}

mountEach();
beforeEach(() => {
	docs = ['a', ' b ', 'c', 'd', 'e', 'f', 'g'];
	trash = new Set();
	world.answer = (call) => (call.tool === 'get' ? { success: false, error: 'no chunks here' } : list(call));
	world.write = write;
});

describe('staging', () => {
	it('a box stages a document and nothing is sent; a click or Enter on the row still opens it', async () => {
		await openDocuments();
		assert.equal(bar(), '');
		await tick(0);
		assert.match(bar(), /^1 document staged for the trash/);
		assert.equal(getAnnouncement().text, '1 staged for the trash.');
		await space(2);
		assert.match(bar(), /^2 documents staged/);
		assert.deepEqual([box(0).checked, box(1).checked, box(2).checked], [true, false, true]);
		assert.deepEqual([sent(), callsOf('get').length], [[], 0]);
		await click(row(1));
		assert.equal(callsOf('get').length, 1);
		await tick(0);
		assert.match(bar(), /^1 document staged/);
		assert.equal(getAnnouncement().text, '1 staged for the trash.');
	});

	it('Undo takes the last one back, Undo all takes every one', async () => {
		await stage(3);
		await press('Undo');
		assert.match(bar(), /^2 documents/);
		assert.deepEqual([box(0).checked, box(1).checked, box(2).checked], [true, true, false]);
		assert.equal(getAnnouncement().text, '2 staged for the trash.');
		await press('Undo all');
		assert.deepEqual([bar(), box(0).checked], ['', false]);
		await tick(0);
		assert.equal(buttons('Undo all').length, 0, 'one needs no second way back');
		assert.deepEqual(sent(), []);
	});

	it('stays through pages, folders, the filter, a Refresh and other tabs', async () => {
		docs = Array.from({ length: 150 }, (_, i) => `id-${i}`);
		world.paths = ['/files/id-0', '/files/id-1'];
		await openDocuments();
		await tick(0);
		await press('Next');
		await tick(0);
		await press('Previous');
		assert.equal(box(0).checked, true, 'a row drawn again has its tick');
		await type(elements().find((e) => e.getAttribute('type') === 'search')!, 'nothing');
		await press('Refresh');
		await press('Overview');
		await press('Documents');
		await press('/files');
		await press('id-1');
		assert.match(bar(), /^2 documents/);
		await apply();
		assert.deepEqual(sent(), [['id-0', 'id-100']]);
	});
});

describe('moving to the trash', () => {
	it('asks first, and says that they can be restored', async () => {
		await stage(7);
		await press('Move to trash');
		assert.equal(role('dialog')[0]!.getAttribute('aria-label'), 'Move 7 documents to the trash?');
		assert.match(dialog(), /\/files\/aa\/files\/ b {2}b \/files\/cc\/files\/dd\/files\/ee\/files\/ff\/files\/gg.*chunks are kept.*restore them from the Trash tab/);
		assert.deepEqual(sent(), []);
		await press('Cancel');
		assert.deepEqual([dialog(), sent()], ['', []]);
		assert.match(bar(), /^7 documents/);
	});

	it('names every document as plain text, with its id, in a list the keyboard can scroll', async () => {
		docs = ['1', '/<b>same</b>.txt'];
		world.answer = () => ({ success: true, documents: docs.map((id) => ({ object_id: id, parent: '/<b>same</b>.txt', chunk_count: 1 })), total: 2, offset: 0, has_more: false });
		await stage(2);
		await press('Move to trash');
		const names = elements().find((e) => e.tagName === 'UL' && e.getAttribute('aria-label') === 'Documents')!;
		assert.equal(names.textContent, '/<b>same</b>.txt1/<b>same</b>.txt');
		assert.equal(propsOf(names).tabIndex, 0);
	});

	it('the key that opened the question, held down, does not answer it', async () => {
		await stage(1);
		await press('Move to trash');
		let above = role('dialog')[0]!.parentNode as FakeElement;
		while (!propsOf(above).onKeyDownCapture) above = above.parentNode as FakeElement;
		const stopped = (repeat: boolean): boolean => {
			let was = false;
			propsOf(above).onKeyDownCapture!({ key: 'Enter', repeat, preventDefault: () => { was = true; } });
			return was;
		};
		assert.deepEqual([stopped(true), stopped(false)], [true, false]);
	});

	it('sends every staged id in one soft_delete, as listed, and reads the lists again', async () => {
		await openDocuments();
		await press('Trash');
		await press('Documents');
		await tick(0);
		await tick(1);
		const read = callsOf('list_documents').length;
		await apply();
		assert.deepEqual(sent(), [['a', ' b ']]);
		assert.ok(!world.calls.some((c) => c.tool === 'delete' || (c.tool === 'purge' && (c.input.object_ids as string[]).length > 0)));
		assert.match(role('tabpanel')[1]!.textContent, /1–5 of 5.*2 documents moved to the trash\. You can restore from the Trash tab\./);
		assert.match(role('tabpanel').at(-1)!.textContent, /1–2 of 2/);
		assert.equal(callsOf('list_documents').length, read + 2);
		assert.equal(getAnnouncement().text, '2 documents moved to the trash.');
		assert.equal(bar(), '');
	});

	it('a failure keeps the staged documents and says why', async () => {
		await stage(2);
		world.write = () => ({ success: false, error: 'the store is busy' });
		await apply();
		assert.deepEqual(alerts(), ['the store is busy']);
		assert.match(bar(), /^2 documents/);
		assert.deepEqual([box(0).checked, box(1).checked, callsOf('list_documents').length], [true, true, 1]);
		world.write = write;
		await apply();
		assert.deepEqual([alerts(), bar(), [...trash]], [[], '', ['a', ' b ']]);
	});

	it('Undo takes the failure away with the document it was about', async () => {
		await stage(2);
		world.write = () => ({ success: false, error: 'the store is busy' });
		await apply();
		await press('Undo');
		assert.deepEqual(alerts(), []);
	});

	it('an outcome goes when the next move starts', async () => {
		await stage(1);
		await apply();
		await tick(0);
		world.write = () => ({ success: false, error: 'the store is busy' });
		await apply();
		let land = (): void => undefined;
		world.write = () => new Promise((resolve) => { land = () => resolve({ success: false, error: 'still busy' }); });
		await apply();
		assert.deepEqual(alerts(), []);
		await act(() => land());
		await press('Undo');
		assert.doesNotMatch(text(), /moved to the trash|busy/);
	});

	it('does not claim a move when the store found none of them', async () => {
		await stage(1);
		docs = docs.filter((id) => id !== 'a');
		await apply();
		assert.match(alerts()[0]!, /Nothing was moved/);
		assert.match(bar(), /^1 document/);
		assert.match(text(), /1–6 of 6/, 'the list is read again');
	});

	it('is one call at a time, and nothing is staged or paged meanwhile', async () => {
		await stage(2);
		let land = (): void => undefined;
		world.write = (call) => new Promise((resolve) => { land = () => resolve(write(call)); });
		await apply();
		for (const name of ['Undo', 'Undo all', 'Move to trash']) assert.equal(reason(buttons(name)[0]!), 'Moving…');
		assert.equal(reason(buttons('Refresh').at(-1)!), '');
		assert.equal(reason(buttons('Next').at(-1)!), 'Loading…');
		assert.deepEqual([box(0), box(4)].map((b) => (b as { disabled?: boolean }).disabled), [true, true]);
		await space(4);
		assert.match(bar(), /^2 documents/);
		await act(() => land());
		assert.equal(bar(), '');
		assert.equal((box(0) as { disabled?: boolean }).disabled, false);
		assert.deepEqual(sent(), [['a', ' b ']]);
	});

	it('an outcome does not come back once something else was staged', async () => {
		await stage(1);
		await apply();
		await tick(0);
		await press('Undo');
		assert.doesNotMatch(text(), /moved to the trash/);
	});

	it('an outcome goes when the lists are read again', async () => {
		await stage(1);
		await apply();
		assert.match(text(), /1 document moved to the trash/);
		await press('Refresh');
		assert.doesNotMatch(text(), /moved to the trash/);
		await tick(0);
		await apply();
		await press('Trash');
		await tick(0);
		await press('Restore');
		assert.doesNotMatch(text(), /moved to the trash/);
	});

	it('stays where it is when the page was moved whole and the next rows move up', async () => {
		docs = Array.from({ length: 350 }, (_, i) => `id-${i}`);
		await openDocuments();
		await press('Next');
		for (let nth = 0; nth < 100; nth++) await tick(nth);
		await apply();
		assert.match(text(), /101–200 of 250/);
	});

	it('stays on the page of a folder that keeps rows, whatever left other folders', async () => {
		docs = Array.from({ length: 107 }, (_, i) => `id-${i}`);
		const parentOf = (id: string): string => (Number(id.slice(3)) < 5 ? '/other' : '/big');
		world.paths = ['/big', '/other'];
		world.answer = ({ input }) => {
			const { parent, offset, limit } = input as { parent?: string; offset: number; limit: number };
			const all = docs.filter((id) => !trash.has(id) && (parent === undefined || parentOf(id) === parent));
			return { success: true, documents: all.slice(offset, offset + limit).map((id) => ({ object_id: id, parent: parentOf(id), chunk_count: 1 })), total: all.length, offset, has_more: offset + limit < all.length };
		};
		await stage(5);
		await press('/big');
		await press('Next');
		await tick(0);
		await apply();
		assert.match(text(), /101–101 of 101/);
	});

	it('a folder chosen meanwhile opens at its first page', async () => {
		docs = Array.from({ length: 202 }, (_, i) => `id-${i}`);
		world.paths = ['/files/id-0', '/files/id-1'];
		await openDocuments();
		await press('/files');
		await press('Next');
		await press('Next');
		await tick(0);
		await tick(1);
		let land = (): void => undefined;
		world.write = (call) => new Promise((resolve) => { land = () => resolve(write(call)); });
		await apply();
		await press('id-1');
		const read = callsOf('list_documents').length;
		await act(() => land());
		assert.deepEqual(callsOf('list_documents').slice(read).map((c) => c.input), [{ parent: '/files/id-1', offset: 0, limit: 100 }]);
	});

	it('goes to the page before when nothing is left of the last one', async () => {
		docs = Array.from({ length: 202 }, (_, i) => `id-${i}`);
		await openDocuments();
		await press('Next');
		await press('Next');
		await tick(0);
		await apply();
		assert.match(text(), /201–201 of 201/);
		await tick(0);
		await apply();
		assert.match(text(), /101–200 of 200/);
	});

	it('the focus goes to what became of it', async () => {
		await stage(1);
		await apply();
		assert.match((world.page.document.activeElement).textContent, /^1 document moved to the trash/);
	});

	it('the focus stays where the person took it meanwhile', async () => {
		await stage(1);
		let land = (): void => undefined;
		world.write = (call) => new Promise((resolve) => { land = () => resolve(write(call)); });
		await apply();
		const refresh = buttons('Refresh').at(-1)!;
		refresh.focus();
		await act(() => land());
		assert.ok(world.page.document.activeElement === refresh);
	});

	it('another store starts with nothing staged', async () => {
		await stage(2);
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.equal(bar(), '');
	});
});

describe('a node that takes no writes', () => {
	it('cannot move documents, and the button says why until a Refresh finds writes on', async () => {
		world.write = ({ tool }) => { throw new Error(`No handler found for tool "${tool}" on node "rrvector_1"`); };
		await stage(1);
		assert.match(reason(buttons('Move to trash')[0]!), /takes no writes.*Allow writes through tools/);
		await act(() => buttons('Move to trash')[0]!.click());
		assert.equal(dialog(), '');
		assert.equal(reason(buttons('Undo')[0]!), '');
		world.write = write;
		await press('Refresh');
		assert.equal(reason(buttons('Move to trash')[0]!), '');
	});

	it('Enter still opens a document there', async () => {
		await openDocuments();
		await key(row(0), 'Enter');
		assert.equal(callsOf('get').length, 1);
	});
});
