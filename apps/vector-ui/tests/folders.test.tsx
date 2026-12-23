// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The folder rail and the filter of the Documents page, mounted on the shell's
 * stand-in document over a fake store: what a choice asks the store, what only
 * opens, and what the filter says it did.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { elementsUnder } from '../../../packages/shell/src/util/testDom';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { foldersOf } from '../src/components/folders';
import type { Folder } from '../src/components/folders';
import { DOCS, STATS, act, buttons, callsOf, elements, hold, openDocuments, press, reason, role, rows, show, text, type, mountEach, world } from './mount';
import type { ToolCall } from './mount';

/** The fake store: a path and how many documents are stored under it. */
let stored: Record<string, number>;
/** Answers `list_documents` as the tool does: by exact path. */
const list = ({ input }: ToolCall) => {
	const { parent, offset, limit } = input as { parent?: string; offset: number; limit: number };
	const all = Object.entries(stored)
		.flatMap(([path, count]) => Array.from({ length: count }, (_, i) => ({ object_id: `${path}#${i}`, parent: path, chunk_count: 1 })))
		.filter((doc) => parent === undefined || doc.parent === parent);
	return { success: true, documents: all.slice(offset, offset + limit), total: all.length, offset, has_more: offset + limit < all.length };
};
const asked = (): Array<Record<string, unknown>> => callsOf('list_documents').map((c) => c.input);
const rail = (): FakeElement | undefined => elements().find((e) => e.getAttribute('aria-label') === 'Folders');
/** The rail's entries as drawn, the chosen one marked. */
const entries = (): string[] => elementsUnder(rail()!)
	.filter((e) => e.tagName === 'BUTTON' && e.textContent !== 'Show more')
	.map((b) => `${b.getAttribute('aria-current') === 'true' ? '> ' : ''}${b.getAttribute('aria-label') ?? b.textContent}`);
const alerts = (): string[] => role('alert').map((e) => e.textContent);
const field = (): FakeElement => elements().find((e) => e.getAttribute('aria-label') === 'Filter loaded rows only')!;

mountEach();
beforeEach(() => {
	stored = { 'long.txt': 1, 'docs/short.txt': 1, 'docs/guides/a.md': 1, '/data/reports': 150, '/data/reports/2026': 2 };
	world.paths = Object.keys(stored).sort();
	world.answer = list;
});

describe('the folder rail', () => {
	it('asks for the paths once, and only when Documents is opened', async () => {
		await show(DOCS);
		assert.deepEqual(callsOf('objdir'), []);
		await press('Documents');
		await press('Overview');
		await press('Documents');
		assert.deepEqual(callsOf('objdir').map((c) => c.input), [{ offset: 0, limit: 1000 }]);
	});

	it('starts at all documents, with the folders closed', async () => {
		await openDocuments();
		assert.deepEqual(entries(), ['> All documents', 'Folders in /data/reports', '/data/reports', 'docs', 'long.txt']);
		assert.deepEqual(asked(), [{ offset: 0, limit: 100 }]);
	});

	it('a path with documents asks the store for exactly that path, from its first page', async () => {
		await openDocuments();
		await press('Next');
		await press('/data/reports');
		assert.deepEqual(asked().at(-1), { parent: '/data/reports', offset: 0, limit: 100 });
		assert.deepEqual(entries().filter((e) => e.startsWith('>')), ['> /data/reports']);
		assert.match(text(), /1–100 of 150/);
		await press('Next');
		assert.deepEqual(asked().at(-1), { parent: '/data/reports', offset: 100, limit: 100 });
		await press('All documents');
		assert.deepEqual(asked().at(-1), { offset: 0, limit: 100 });
		assert.match(text(), /1–100 of 155/);
	});

	it('a folder that no document is stored under opens and closes, and asks for nothing', async () => {
		await openDocuments();
		assert.equal(buttons('docs')[0]!.getAttribute('aria-expanded'), 'false');
		await press('docs');
		assert.equal(buttons('docs')[0]!.getAttribute('aria-expanded'), 'true');
		assert.deepEqual(entries().slice(3), ['docs', 'guides/a.md', 'short.txt', 'long.txt']);
		assert.equal(asked().length, 1);
		await press('short.txt');
		assert.deepEqual(asked().at(-1), { parent: 'docs/short.txt', offset: 0, limit: 100 });
		await press('docs');
		assert.deepEqual(entries().slice(3), ['docs', 'long.txt']);
	});

	it('shows no row of the last path while another is read, nor when that fails', async () => {
		await openDocuments();
		const pages = hold('list_documents');
		await press('long.txt');
		assert.equal(role('row').length, 0);
		assert.match(text(), /Loading…/);
		await act(() => pages[0]!.fail('connection lost'));
		assert.deepEqual([role('row').length, alerts()], [0, ['connection lost']]);
		assert.equal(entries()[0], 'All documents', 'the rail stays');
		world.answer = list;
		await press('Try again');
		assert.deepEqual(rows(), [['long.txt', 'long.txt#0', '1']]);
	});

	it('keeps the rail when going back to all documents fails', async () => {
		await openDocuments();
		await press('long.txt');
		world.answer = () => { throw new Error('connection lost'); };
		await press('All documents');
		assert.deepEqual([alerts(), entries()[0]], [['connection lost'], '> All documents']);
	});

	it('a path that was emptied since says so', async () => {
		await openDocuments();
		delete stored['long.txt'];
		await press('long.txt');
		assert.match(text(), /Nothing is stored under exactly "long\.txt" now\./);
		assert.doesNotMatch(text(), /Send files/);
	});

	it('goes back to all documents when no path is left at all', async () => {
		await openDocuments();
		await press('long.txt');
		stored = {};
		world.paths = [];
		world.answer = (call) => call.input.parent === undefined
			? { success: true, documents: [{ object_id: 'no path', parent: null, chunk_count: 1 }], total: 1, offset: 0, has_more: false }
			: list(call);
		await press('Refresh');
		assert.equal(rail(), undefined);
		assert.deepEqual(asked().at(-1), { offset: 0, limit: 100 });
		assert.deepEqual(rows(), [['', 'no path', '1']]);
	});

	it('Refresh reads the paths again too', async () => {
		await openDocuments();
		world.paths = ['new.txt'];
		await press('Refresh');
		assert.deepEqual(entries(), ['> All documents', 'new.txt']);
	});

	it('a full answer offers the next paths; the last one does not', async () => {
		world.paths = Array.from({ length: 1500 }, (_, i) => `${i}.txt`);
		await openDocuments();
		assert.match(text(), /The first 1,000 paths are shown\./);
		assert.equal(entries().length, 1001);
		const answers: Array<() => void> = [];
		const { objdir } = world;
		world.objdir = (call) => new Promise((resolve) => { answers.push(() => resolve(objdir(call))); });
		await press('Show more');
		assert.equal(reason(buttons('Show more')[0]!), 'Loading…');
		world.objdir = objdir;
		await act(() => answers[0]!());
		assert.equal(callsOf('objdir').at(-1)!.input.offset, 1000);
		assert.equal(entries().length, 1501);
		assert.equal(buttons('Show more').length, 0);
		assert.equal(asked().length, 1, 'the documents are not read again');
	});

	it('paths that cannot be read leave the documents usable, and say why', async () => {
		world.objdir = () => ({ success: false, error: 'the store is busy' });
		await openDocuments();
		assert.deepEqual(alerts(), ['The folders could not be read. the store is busy']);
		assert.match(text(), /1–100 of 155/);
	});

	it('is not drawn for a store without a path, nor for one that lists nothing', async () => {
		world.paths = [''];
		await openDocuments();
		assert.ok(!rail());
		world.paths = ['a.txt'];
		await press('Refresh');
		assert.ok(rail());
		world.stats = () => ({ ...STATS, document_count: null });
		world.answer = () => ({ success: false, error: 'this store does not list documents' });
		await press('Refresh');
		assert.ok(!rail());
	});

	it('does not repeat the refusal of a node whose tools are off', async () => {
		world.objdir = world.answer = () => ({ success: false, error: 'tools are off' });
		await openDocuments();
		assert.deepEqual(alerts(), ['tools are off']);
	});
});

describe('the filter over the rows', () => {
	it('hides loaded rows by path or id without asking the store, and says so', async () => {
		await openDocuments();
		assert.match(text(), /Filters the loaded rows only\./);
		await type(field(), ' DOCS/ ');
		assert.deepEqual(rows().map((r) => r[0]), ['docs/short.txt', 'docs/guides/a.md']);
		assert.match(text(), /2 of 100 loaded rows\. The store was not searched\./);
		assert.match(text(), /1–100 of 155/, 'the page still says what was read');
		await type(field(), 'txt#0');
		assert.deepEqual(rows().map((r) => r[1]), ['long.txt#0', 'docs/short.txt#0']);
		assert.equal(asked().length, 1);
	});

	it('never says the store has no match', async () => {
		await openDocuments();
		await type(field(), 'nothing like it');
		assert.match(role('grid')[0]!.textContent, /No loaded row matches/);
	});

	it('takes a document without a path', async () => {
		world.answer = () => ({ success: true, documents: [{ object_id: 'Id-A', parent: null, chunk_count: 1 }], total: 1, offset: 0, has_more: false });
		await openDocuments();
		await type(field(), 'id-a');
		assert.equal(rows().length, 1);
	});
});

describe('the tree of paths', () => {
	/** The tree as lists: a stored path is marked. */
	const draw = (folders: Folder[]): unknown[] => folders.map((f) => [`${f.name}${f.stored ? '*' : ''}`, ...draw(f.children)]);

	it('divides at slashes, folders first, numbers in order', () => {
		assert.deepEqual(draw(foldersOf(['b.txt', 'q/10.txt', 'q/9.txt', 'a.txt'])), [['q', ['9.txt*'], ['10.txt*']], ['a.txt*'], ['b.txt*']]);
	});

	it('draws a folder that leads to one entry as one with it, unless it holds documents itself', () => {
		assert.deepEqual(draw(foldersOf(['/srv/data/a', '/srv/data/b'])), [['/srv/data', ['a*'], ['b*']]]);
		assert.deepEqual(draw(foldersOf(['x', 'x/y'])), [['x*', ['y*']]]);
	});

	it('keeps every path as it is stored, whatever its slashes', () => {
		const odd = ['/', 'docs', 'docs/', '//host/a', 'https://host/a', 'https://host/b//c', ' spaced '];
		const keys = (folders: Folder[]): string[] => folders.flatMap((f) => [...(f.stored ? [f.key] : []), ...keys(f.children)]);
		assert.deepEqual(keys(foldersOf(odd)).sort(), [...odd].sort());
	});
});
