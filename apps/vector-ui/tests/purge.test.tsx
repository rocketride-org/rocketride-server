// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Removing trashed documents for good, mounted on the shell's stand-in document
 * over a fake store: when it is offered, what is asked first, the one call, and
 * what is said of its answer.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { elementsUnder } from '../../../packages/shell/src/util/testDom';
import { DOCS, act, box, buttons, callsOf, click, connect, mountEach, press, reason, role, row, shellEvent, show, signIn, text, tick, type, unmount, world } from './mount';
import type { ToolCall } from './mount';

/** The fake store: its documents' ids, and those in the trash. */
let docs: string[];
let trash: Set<string>;

const list = ({ input }: ToolCall) => {
	const { deleted = false, offset, limit } = input as { deleted?: boolean; offset: number; limit: number };
	const all = docs.filter((id) => trash.has(id) === deleted);
	return { success: true, documents: all.slice(offset, offset + limit).map((id) => ({ object_id: id, parent: id === 'd' ? null : `/files/${id}`, chunk_count: 1 })), total: all.length, offset, has_more: offset + limit < all.length };
};
const write = ({ tool, input }: ToolCall) => {
	const ids = input.object_ids as string[];
	if (ids.length === 0) return { success: false, error: `${tool} requires a non-empty "object_ids" array` };
	for (const id of ids) if (tool === 'restore') trash.delete(id); else trash.add(id);
	return { success: true, object_ids: ids, matched_chunks: ids.length };
};
/** Answers `purge` as the tool does: it removes only what is in the trash, and names what is still stored. */
const purge = ({ input }: ToolCall) => {
	const ids = input.object_ids as string[];
	if (ids.length === 0) return { success: false, error: 'purge requires a non-empty "object_ids" array' };
	docs = docs.filter((id) => !(ids.includes(id) && trash.has(id)));
	return { success: true, object_ids: ids, kept: ids.filter((id) => docs.includes(id)) };
};
/** The ids of each call that names a document; the question whether it is offered names none. */
const sent = (): unknown[] => callsOf('purge').map((c) => c.input.object_ids as string[]).filter((ids) => ids.length > 0);
const page = (): string => role('tabpanel').at(-1)!.textContent;
const alerts = (): string[] => role('alert').map((e) => e.textContent);
const statuses = (): string[] => role('status').map((e) => e.textContent);
const removeButton = (): FakeElement | undefined => buttons('Remove for good')[0];
const dialog = (): FakeElement | undefined => role('dialog')[0];
const field = (): FakeElement => elementsUnder(dialog()!).find((e) => e.tagName === 'INPUT')!;
/** Whether the dialog's button can be pressed. */
const confirmable = (): boolean => buttons('Remove for good').at(-1)!.getAttribute('disabled') === null;

async function openTrash(): Promise<void> {
	await show(DOCS);
	await press('Trash');
}
/** Ticks rows and opens the question. */
async function ask(...rows: number[]): Promise<void> {
	await openTrash();
	for (const nth of rows) await tick(nth);
	await press('Remove for good');
}
/** Types the number and confirms. */
async function confirm(count: number): Promise<void> {
	await type(field(), String(count));
	await press('Remove for good');
}

/** Holds the answer of every purge that names a document, and gives what lets each go, in order. */
function holdPurge(answer: (call: ToolCall) => unknown): Array<() => void> {
	const held: Array<() => void> = [];
	world.purge = (call) => (call.input.object_ids as string[]).length === 0 ? purge(call) : new Promise((resolve, reject) => {
		held.push(() => { try { resolve(answer(call)); } catch (err) { reject(err as Error); } });
	});
	return held;
}

const ANN = { userId: 'ann', organization: { id: 'acme' } };
/** What makes the session another one. The shell keeps its one client through all of them. */
const CHANGES: Record<string, () => Promise<void>> = {
	'another person signs in': () => shellEvent('shell:login', { user: { ...ANN, userId: 'bob' } }),
	'the organization changes': () => shellEvent('shell:accountUpdate', { ...ANN, organization: { id: 'other' } }),
	'the person signs out': () => shellEvent('shell:logout', {}),
};

mountEach();
beforeEach(() => {
	docs = ['a', 'b', ' c ', 'd'];
	trash = new Set(['b', ' c ', 'd']);
	world.answer = list;
	world.write = write;
	world.purge = purge;
});

describe('whether removing for good is offered', () => {
	it('is found out without naming a document', async () => {
		await openTrash();
		assert.deepEqual(callsOf('purge').map((c) => c.input), [{ object_ids: [] }]);
		assert.equal(reason(removeButton()!), 'Select the documents to remove.');
		assert.doesNotMatch(page(), /cannot be removed for good/);
	});

	for (const [name, answer] of Object.entries({
		'a node without the tool': () => { throw new Error('No handler found for tool "purge" on node "rrvector_1"'); },
		'a store that says it cannot': () => ({ success: false, error: 'vectordb.purge is not available: this store does not purge the trash' }),
	})) {
		it(`${name} shows no button, and one sentence why`, async () => {
			world.purge = answer;
			await openTrash();
			await tick(0);
			assert.equal(removeButton(), undefined);
			assert.match(page(), /Documents cannot be removed for good from here: this node offers no purge tool, because its store or its server does not support it\./);
			await press('Restore');
			assert.ok(!world.calls.some((c) => c.tool === 'delete'));
		});
	}

	it('that was not found out is said, and Refresh asks again', async () => {
		world.purge = () => { throw new Error('connection lost'); };
		await openTrash();
		assert.equal(removeButton(), undefined);
		assert.match(page(), /Could not find out whether this node can remove documents for good: press Refresh to ask again\./);
		assert.doesNotMatch(page(), /cannot be removed for good/);
		world.purge = purge;
		await press('Refresh');
		assert.ok(removeButton());
		assert.doesNotMatch(page(), /Could not find out/);
	});

	it('says nothing before the node has answered', async () => {
		let answer = (): void => undefined;
		world.purge = (call) => new Promise((resolve) => { answer = () => resolve(purge(call)); });
		await openTrash();
		assert.equal(removeButton(), undefined);
		assert.doesNotMatch(page(), /Could not find out|cannot be removed for good/);
		await act(() => answer());
		assert.ok(removeButton());
	});

	it('says nothing of it for a store that cannot list its trash', async () => {
		world.answer = () => ({ success: false, error: 'this store does not list documents' });
		world.purge = () => { throw new Error('No handler found for tool "purge" on node "rrvector_1"'); };
		await openTrash();
		assert.doesNotMatch(page(), /cannot be removed for good/);
	});

	it('a node that takes no writes disables the button and says which setting', async () => {
		world.write = ({ tool }) => { throw new Error(`No handler found for tool "${tool}" on node "rrvector_1"`); };
		world.purge = world.write;
		await openTrash();
		await tick(0);
		assert.match(reason(removeButton()!), /takes no writes.*Allow writes through tools/);
		assert.doesNotMatch(page(), /cannot be removed for good/);
		world.purge = () => { throw new Error('connection lost'); };
		await press('Refresh');
		assert.doesNotMatch(page(), /Could not find out/, 'the button says enough');
		await click(removeButton()!);
		assert.equal(dialog(), undefined);
	});
});

describe('the question', () => {
	it('names the count and every document, and says that it cannot be undone', async () => {
		await ask(0, 1, 2);
		assert.equal(dialog()!.getAttribute('aria-label'), 'Remove 3 documents for good?');
		assert.match(dialog()!.textContent, /\/files\/bb\/files\/ c {2}c d.*This cannot be undone/);
		assert.deepEqual(sent(), []);
	});

	it('takes only the typed number', async () => {
		await ask(0, 1);
		assert.equal(confirmable(), false);
		for (const [typed, can] of [['1', false], ['22', false], ['remove', false], [' 2 ', true]] as const) {
			await type(field(), typed);
			assert.equal(confirmable(), can, typed);
		}
		await press('Cancel');
		assert.deepEqual([dialog(), sent(), box(0).checked], [undefined, [], true]);
		await press('Remove for good');
		assert.equal(confirmable(), false, 'the number is typed anew');
	});

	it('goes with the tab it was asked on, and does not wait there', async () => {
		await ask(0);
		await press('Documents');
		assert.equal(dialog(), undefined);
		await press('Trash');
		assert.equal(dialog(), undefined);
	});

	it('goes with the document it was asked on', async () => {
		await ask(0);
		await show(DOCS, false);
		await show(DOCS);
		assert.equal(dialog(), undefined);
	});

	it('goes when the connection is bound to another store, or the server is lost', async () => {
		await ask(0);
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.equal(dialog(), undefined);
		await tick(0);
		await press('Remove for good');
		assert.ok(dialog());
		connect(null);
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.equal(dialog(), undefined);
		assert.deepEqual(sent(), []);
	});

	it('goes when the page is read again under it', async () => {
		await ask(0);
		await show({ ...DOCS, name: 'Renamed' });
		assert.equal(dialog(), undefined);
		assert.match(page(), /0 selected/);
	});

	for (const [what, change] of Object.entries(CHANGES)) {
		it(`goes when ${what}, and the ticks with it`, async () => {
			signIn(ANN);
			await ask(0);
			await change();
			assert.ok(!dialog(), 'no question');
			assert.match(page(), /0 selected/);
		});
	}
});

describe('removing for good', () => {
	it('sends the ids in one purge, as they were listed, and reads the lists again', async () => {
		await openTrash();
		await press('Documents');
		await press('Trash');
		await tick(1);
		await tick(0);
		await press('Remove for good');
		const read = callsOf('list_documents').length;
		await confirm(2);
		assert.deepEqual(sent(), [[' c ', 'b']]);
		assert.ok(callsOf('purge').every((c) => c.nodeId === DOCS.storeNodeId && c.address === DOCS.address));
		assert.ok(!world.calls.some((c) => c.tool === 'delete'));
		assert.match(page(), /1–1 of 1.*0 selected.*2 documents removed for good\./);
		assert.equal(getAnnouncement().text, '2 documents removed for good.');
		assert.equal(callsOf('list_documents').length, read + 2);
		assert.deepEqual(docs, ['a', 'd']);
	});

	it('names what the store kept, and counts only the rest as removed', async () => {
		await ask(0, 1, 2);
		trash.delete('b');
		await confirm(3);
		assert.match(page(), /2 documents removed for good\./);
		assert.match(statuses().join(), /Not removed: \/files\/b \(b\)\. The store holds it outside the trash too, because it was restored or stored again\. Any of its chunks still in the trash are gone\./);
		assert.match(getAnnouncement().text, /^2 documents removed for good\. Not removed: \/files\/b \(b\)\./);
		assert.ok(docs.includes('b'));
	});

	it('claims nothing when the store kept them all', async () => {
		await ask(0, 2);
		trash.clear();
		await confirm(2);
		assert.match(statuses().join(), /Not removed: \/files\/b \(b\), d\. The store holds them outside/);
		assert.doesNotMatch(page(), /removed for good\./);
		assert.match(page(), /The trash is empty/);
	});

	it('a refusal keeps the ticks and says why', async () => {
		await ask(0);
		world.purge = () => ({ success: false, error: 'the store is busy' });
		await confirm(1);
		assert.deepEqual([alerts(), box(0).checked, dialog()], [['the store is busy'], true, undefined]);
		world.purge = purge;
		await press('Remove for good');
		await confirm(1);
		assert.deepEqual([alerts(), docs.includes('b')], [[], false]);
	});

	it('a call that did not come back is not said to have done nothing', async () => {
		await ask(0);
		for (const why of ['connection lost', 'The connection was lost.']) {
			world.purge = () => { throw new Error(why); };
			await confirm(1);
			assert.deepEqual(alerts(), [`${why.replace(/\.$/, '')}. The documents may be gone all the same: press Refresh to see.`]);
			assert.equal(box(0).checked, true);
			await press('Remove for good');
		}
	});

	it('an answer that does not say what the store kept is not taken for all removed', async () => {
		await ask(0);
		for (const kept of [undefined, null, 'b']) {
			world.purge = () => ({ success: true, kept });
			await confirm(1);
			assert.deepEqual(alerts(), ['The store did not say which documents it kept. The documents may be gone all the same: press Refresh to see.']);
			assert.doesNotMatch(page(), /removed for good\./);
			assert.equal(box(0).checked, true);
			await press('Remove for good');
		}
	});

	it('is one call at a time, with the ticks held', async () => {
		await ask(0);
		let land = (): void => undefined;
		world.purge = (call) => new Promise((resolve) => { land = () => resolve(purge(call)); });
		await confirm(1);
		assert.deepEqual([reason(removeButton()!), reason(buttons('Restore')[0]!)], ['Removing…', 'Removing…']);
		assert.equal((box(1) as { disabled?: boolean }).disabled, true);
		await click(row(1));
		assert.match(page(), /1 selected/);
		await act(() => land());
		assert.match(page(), /1 document removed for good\./);
		assert.deepEqual(sent(), [['b']]);
	});

	it('an answer that comes after the connection was bound to another store is not taken', async () => {
		for (const answer of [(call: ToolCall) => purge(call), () => ({ success: false, error: 'the store is busy' })]) {
			docs = ['b', 'd'];
			trash = new Set(docs);
			await ask(0);
			let land = (): void => undefined;
			world.purge = (call) => (call.input.object_ids as string[]).length === 0 ? purge(call) : new Promise((resolve) => { land = () => resolve(answer(call)); });
			await confirm(1);
			await show({ ...DOCS, storeNodeId: 'rrvector_2' });
			const [read, said] = [callsOf('list_documents').length, getAnnouncement().text];
			await act(() => land());
			assert.deepEqual([callsOf('list_documents').length, getAnnouncement().text, alerts()], [read, said, []]);
			assert.doesNotMatch(text(), /removed for good\./);
			await show(DOCS);
		}
	});

	const LOST = () => { throw new Error('connection lost'); };
	for (const [what, change] of Object.entries(CHANGES)) {
		it(`an outcome that comes after ${what} is not shown, and the buttons do not wait for it`, async () => {
			for (const answer of [purge, () => ({ success: false, error: 'the store is busy' }), LOST]) {
				docs = ['b', 'd'];
				trash = new Set(docs);
				signIn(ANN);
				await ask(0);
				const land = holdPurge(answer);
				await confirm(1);
				await change();
				await tick(1);
				assert.equal(reason(removeButton()!), '');
				const [read, said] = [callsOf('list_documents').length, getAnnouncement().text];
				await act(() => land[0]!());
				assert.deepEqual([callsOf('list_documents').length, getAnnouncement().text, alerts()], [read, said, []]);
				assert.doesNotMatch(page(), /removed for good\./);
				assert.match(page(), /1 selected/);
				await unmount();
			}
		});
	}

	it('an outcome that comes after the session changed does not end the next one', async () => {
		signIn(ANN);
		await ask(0);
		const land = holdPurge(purge);
		await confirm(1);
		await CHANGES['another person signs in']!();
		await tick(1);
		await press('Remove for good');
		await confirm(1);
		await act(() => land[0]!());
		assert.equal(reason(removeButton()!), 'Removing…');
		await act(() => land[1]!());
		assert.match(page(), /1 document removed for good\./);
	});

	it('a restore that ends in another session is not shown either', async () => {
		signIn(ANN);
		await openTrash();
		await tick(0);
		let land = (): void => undefined;
		world.write = (call) => new Promise((resolve) => { land = () => resolve(write(call)); });
		await press('Restore');
		await CHANGES['another person signs in']!();
		const said = getAnnouncement().text;
		await act(() => land());
		assert.equal(getAnnouncement().text, said);
		assert.doesNotMatch(page(), /restored\./);
	});

	for (const [what, stay] of Object.entries({
		'the same person is signed in again': () => shellEvent('shell:login', { user: { ...ANN } }),
		'the account is updated': () => shellEvent('shell:accountUpdate', { ...ANN, displayName: 'Ann' }),
	})) {
		it(`the outcome is shown when ${what} meanwhile`, async () => {
			signIn(ANN);
			await ask(0);
			const land = holdPurge(purge);
			await confirm(1);
			await stay();
			assert.equal(reason(removeButton()!), 'Removing…');
			await act(() => land[0]!());
			assert.match(page(), /1 document removed for good\./);
		});
	}

	it('the outcome is shown when the shell only then says who is signed in', async () => {
		await ask(0);
		const land = holdPurge(purge);
		await confirm(1);
		await shellEvent('shell:login', { user: ANN });
		await act(() => land[0]!());
		assert.match(page(), /1 document removed for good\./);
	});

	it('what became of the last removal goes with the session', async () => {
		signIn(ANN);
		await ask(0);
		await confirm(1);
		assert.match(page(), /1 document removed for good\./);
		await CHANGES['another person signs in']!();
		assert.doesNotMatch(page(), /removed for good\./);
	});

	it('Refresh takes the last outcome away', async () => {
		await ask(0, 1);
		trash.delete('b');
		await confirm(2);
		await press('Refresh');
		assert.doesNotMatch(page(), /removed for good\.|Not removed/);
	});
});
