// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A document's chunks, in the shell's real record panel over a fake store:
 * what a row asks for, how the chunks page, how their text is drawn, and every
 * way they can not arrive.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { titleOf } from '../src/components/ChunkDrawer';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import { elementsUnder } from '../../../packages/shell/src/util/testDom';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { DOCS, act, buttons, callsOf, click, connect, hold, key, mountEach, openDocuments, press, reason, role, show, world } from './mount';
import type { ToolCall } from './mount';

const DOCUMENTS = [
	{ object_id: 'id-a', parent: '/files/a.txt', chunk_count: 45 },
	{ object_id: 'id-b', parent: null, chunk_count: 2 },
];
const HTML = '# Title\n<img src="http://example.test/x.png"><b>bold</b>';
/** Answers as `get` does, over a document of so many chunks. */
const chunksOf = (total: number, more: Record<string, unknown> = {}) => ({ input }: ToolCall) => {
	const { object_id: id, offset, limit } = input as { object_id: string; offset: number; limit: number };
	const chunks = Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) => ({ content: `${id} text ${offset + i}.`, chunkId: offset + i, metadata: {} }));
	return { success: true, chunks, total, offset, has_more: offset + limit < total, truncated: false, ...more };
};
let get: (call: ToolCall) => unknown;

const panel = (): FakeElement | undefined => role('dialog')[0];
/** What the drawer reads under the document's path and id. */
const read = (): string => role('region')[0]!.textContent.slice(whose().length);
/** The document's path and id. */
const whose = (): string => role('region')[0]!.firstChild!.textContent;
const offsets = (): unknown[] => callsOf('get').map((c) => c.input.offset);
const alerts = (): string[] => role('alert').map((e) => e.textContent);
/** Opens a document as the keyboard does. */
const enter = (nth: number): Promise<void> => key(role('row')[nth]!, 'Enter');

mountEach();
beforeEach(() => {
	get = chunksOf(45);
	world.answer = (call) => (call.tool === 'get' ? get(call) : { success: true, documents: DOCUMENTS, total: 2, offset: 0, has_more: false });
});

describe('a document\'s chunks', () => {
	it('Enter on a row opens the drawer with that object\'s first chunk page', async () => {
		await openDocuments();
		assert.deepEqual(callsOf('get'), []);
		await enter(0);
		assert.deepEqual(callsOf('get'), [{ address: 'acme.kb', nodeId: 'rrvector_1', tool: 'get', input: { object_id: 'id-a', offset: 0, limit: 20 } }]);
		assert.equal(panel()!.getAttribute('aria-label'), 'a.txt');
		assert.equal(role('region')[0]!.getAttribute('aria-label'), 'Chunks of /files/a.txt');
		assert.equal(whose(), '/files/a.txtObject ID: id-a');
		assert.match(read(), /^Chunk 0id-a text 0\..*Chunk 19id-a text 19\.$/);
		assert.match(panel()!.textContent, /1–20 of 45/);
		assert.equal(getAnnouncement().text, 'Chunks 1–20 of 45.');
	});

	it('a click opens it too, and a document without a path goes by its id', async () => {
		await openDocuments();
		await click(role('row')[1]!);
		assert.equal(callsOf('get')[0]!.input.object_id, 'id-b');
		assert.equal(panel()!.getAttribute('aria-label'), 'id-b');
		assert.equal(whose(), 'Object ID: id-b');
	});

	it('Next asks for the next offset, up to the last chunk, and Previous goes back', async () => {
		await openDocuments();
		await enter(0);
		const first = role('region')[0];
		await press('Next');
		assert.ok(role('region')[0] !== first, 'the next page opens at its top');
		await press('Next');
		assert.deepEqual(offsets(), [0, 20, 40]);
		assert.match(read(), /^Chunk 40.*text 44\.$/);
		assert.match(panel()!.textContent, /41–45 of 45/);
		assert.equal(reason(buttons('Next').at(-1)!), 'This is the last page.');
		await press('Previous');
		assert.deepEqual(offsets(), [0, 20, 40, 20]);
		assert.equal(callsOf('list_documents').length, 1, 'the documents behind it stay on their page');
	});

	it('shows a chunk as the text it is, never as HTML or Markdown', async () => {
		get = (call) => ({ ...(chunksOf(1)(call)), chunks: [{ content: HTML, chunkId: 0, metadata: {} }] });
		await openDocuments();
		await enter(0);
		assert.equal(read(), `Chunk 0${HTML}`);
		assert.ok(!elementsUnder(role('region')[0]!).some((e) => ['IMG', 'B', 'H1'].includes(e.tagName) || e.innerHTML), 'no element comes from a chunk');
	});

	it('shows both chunks of a number stored twice, and one without a number', async () => {
		get = (call) => ({ ...(chunksOf(3)(call)), chunks: [{ content: 'one', chunkId: 4 }, { content: 'two', chunkId: 4 }, { content: 'three', chunkId: null }] });
		await openDocuments();
		await enter(0);
		assert.equal(read(), 'Chunk 4oneChunk 4twoChunk without a numberthree');
	});

	it('says so when the store does not read all of a document', async () => {
		get = chunksOf(10000, { truncated: true });
		await openDocuments();
		await enter(0);
		assert.match(read(), /stops at 10,000 chunks of a document, so this one may have more/);
	});

	it('does not say so of a document read whole', async () => {
		get = chunksOf(10000);
		await openDocuments();
		await enter(0);
		assert.doesNotMatch(read(), /may have more/);
	});

	it('Escape closes it and gives the focus back to the row', async () => {
		await openDocuments();
		const row = role('row')[0]!;
		row.focus();
		await enter(0);
		await act(() => world.page.frame());
		assert.ok(panel()!.contains(world.page.document.activeElement), 'the panel has the focus');
		await act(() => world.page.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {}, stopPropagation() {} } as { type: string }));
		assert.ok(!panel());
		assert.ok(world.page.document.activeElement === row);
	});
});

describe('the title of the drawer', () => {
	it('is the last part of the path, short enough for the header, with the file\'s ending', () => {
		assert.equal(titleOf('/mnt/share/finance/Q3_2026_consolidated_financial_statement_final_signed_v2.pdf'), 'Q3_2026_consol…ed_v2.pdf');
		assert.equal(titleOf('reports\\a.txt'), 'reports\\a.txt', 'only a slash divides a path, as in the folder rail');
		assert.equal(titleOf('/files/docs/'), 'docs');
		assert.equal(titleOf('x'.repeat(24)), 'x'.repeat(24));
	});

	it('is short for a path of slashes and does not cut a character in two', () => {
		assert.equal(titleOf('/'.repeat(300)), `${'/'.repeat(14)}…${'/'.repeat(9)}`);
		assert.equal(titleOf('😀'.repeat(30)), `${'😀'.repeat(14)}…${'😀'.repeat(9)}`);
	});
});

describe('chunks that do not arrive', () => {
	it('shows the node\'s sentence for a document in the trash, and Try again reads once more', async () => {
		const sentence = "get: document 'id-a' is soft-deleted; restore it to read it";
		get = () => ({ success: false, error: sentence, object_id: 'id-a' });
		await openDocuments();
		await enter(0);
		assert.deepEqual(alerts(), [sentence]);
		assert.equal(read(), sentence);
		get = chunksOf(3);
		await press('Try again');
		assert.deepEqual(alerts(), []);
		assert.match(read(), /text 2\.$/);
	});

	it('shows the sentence for a document that is gone, and what to turn on when tools are off', async () => {
		get = () => ({ success: false, error: "get: no document with object_id 'id-a'" });
		await openDocuments();
		await enter(0);
		assert.deepEqual(alerts(), ["get: no document with object_id 'id-a'"]);
		get = () => { throw new Error('No handler found for tool "get" on node "rrvector_1"'); };
		await press('Try again');
		assert.match(alerts()[0]!, /offers no get tool.*Expose as tools/);
	});

	it('keeps the chunks when Next fails, and Try again asks for the failed page', async () => {
		await openDocuments();
		await enter(0);
		get = () => { throw new Error('connection lost'); };
		await press('Next');
		assert.deepEqual(alerts(), ['connection lost']);
		assert.match(read(), /text 19\.$/);
		get = chunksOf(45);
		await press('Try again');
		assert.deepEqual(offsets(), [0, 20, 20]);
		assert.match(read(), /^Chunk 20/);
	});

	it('drops the chunks when the node refuses the next read, and they do not come back with a later failure', async () => {
		await openDocuments();
		await enter(0);
		get = () => ({ success: false, error: 'it is in the trash' });
		await press('Next');
		assert.equal(read(), 'it is in the trash');
		assert.equal(buttons('Next').length, 1, 'only the documents behind it still page');
		assert.ok(world.page.document.activeElement === role('region')[0], 'the focus stays in the panel');
		get = () => { throw new Error('connection lost'); };
		await press('Try again');
		assert.equal(read(), 'connection lost');
	});

	it('drops them too when the node\'s tools were turned off, and leaves the focus on the button pressed', async () => {
		await openDocuments();
		await enter(0);
		get = () => { throw new Error('No handler found for tool "get" on node "rrvector_1"'); };
		await press('Refresh');
		assert.doesNotMatch(read(), /Chunk/);
		assert.ok(world.page.document.activeElement === buttons('Try again').at(-1));
	});

	it('says Loading until they land, and that a page past the end holds none', async () => {
		const pages = hold('get');
		await openDocuments();
		await enter(0);
		assert.equal(read(), 'Loading…');
		assert.equal(reason(buttons('Refresh').at(-1)!), 'Loading…');
		await act(() => pages[0]!.land({ success: true, chunks: [], total: 0, offset: 0, has_more: false, truncated: false }));
		assert.equal(read(), 'No chunks on this page.');
	});

	it('ignores a late answer after another document is opened', async () => {
		const pages = hold('get');
		await openDocuments();
		await enter(0);
		await enter(1);
		assert.equal(read(), 'Loading…');
		await act(() => pages[1]!.land(chunksOf(2)(callsOf('get')[1]!)));
		await act(() => pages[0]!.land(chunksOf(45)(callsOf('get')[0]!)));
		assert.equal(read(), 'Chunk 0id-b text 0.Chunk 1id-b text 1.');
		assert.equal(getAnnouncement().text, 'Chunks 1–2 of 2.');
	});

	it('another document starts at its first page, with nothing of the one before', async () => {
		await openDocuments();
		await enter(0);
		await press('Next');
		hold('get');
		await enter(1);
		assert.deepEqual(callsOf('get').at(-1)!.input, { object_id: 'id-b', offset: 0, limit: 20 });
		assert.equal(read(), 'Loading…');
	});

	it('ignores a late answer after it is closed', async () => {
		const pages = hold('get');
		await openDocuments();
		await enter(0);
		await click(elementsUnder(panel()!).find((e) => e.getAttribute('aria-label') === 'Close')!);
		const before = getAnnouncement().revision;
		await act(() => pages[0]!.land(chunksOf(45)(callsOf('get')[0]!)));
		assert.ok(!panel());
		assert.equal(getAnnouncement().revision, before);
	});

	it('a connection bound to another store closes the drawer', async () => {
		await openDocuments();
		await enter(0);
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.ok(!panel());
		assert.equal(callsOf('get').length, 1);
	});

	it('says when the connection to the server is lost', async () => {
		await openDocuments();
		await enter(0);
		connect(null);
		await show(DOCS);
		assert.equal(read(), 'Not connected to a server.');
	});
});
