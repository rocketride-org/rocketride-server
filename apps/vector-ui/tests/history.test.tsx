// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Question history, over the mounted app and a fake server store that keeps
 * versions as the server does: what is kept, what is not, what another window
 * changes meanwhile, and what happens when it cannot be kept.
 */

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { Root } from 'react-dom/client';
import type { ShellAppProps } from 'shell';
import { DEFAULT_HISTORY_LIMITS, MAX_HISTORY_BAG_CHARS } from 'shared/explorer';
import { elementsUnder, installFakeDom, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement, FakePage } from '../../../packages/shell/src/util/testDom';
import VectorApp from '../src/VectorApp';
import AskPanel from '../src/components/AskPanel';

const load = createRequire(__filename);
// These bring in the federation runtime and the highlighter, which must load before a stand-in document is in place.
const shell = load('shell') as typeof import('shell');
void [shell.Documents, shell.MarkdownRenderer, shell.TabPanel];

const LIST = '.workspace/rocketride.vector.json';
const HISTORY = '.workspace/rocketride.vector.history.json';
const DOCS = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };
const COPY = { ...DOCS, id: 'v2', name: 'Copy' };
const ASKED_AT = Date.UTC(2026, 11, 1, 12);
const entry = (id: string, question: string, at = ASKED_AT) => ({ id, question, at, kind: 'ask' });
type Entries = Record<string, unknown[]>;

let page: FakePage;
let root: Root;
let files: Record<string, unknown>;
let versions: Record<string, number>;
let readFails: boolean;
let writeFails: boolean;
/** What the next read or write of a file waits on, when a test holds it: `read <path>` or `write <path>`. */
let held: Record<string, Promise<unknown> | undefined>;
let writes: number;
let asked: string[];
let reply: () => unknown;

/** Holds the next call of one kind; the result lets it go on, or fail. */
function hold(call: string): { release: () => void; fail: (err: Error) => void } {
	let release!: () => void;
	let fail!: (err: Error) => void;
	held[call] = new Promise<void>((resolve, reject) => { release = resolve; fail = reject; });
	return { release, fail };
}
async function wait(call: string): Promise<void> {
	const gate = held[call];
	held[call] = undefined;
	await gate;
}
/** Stores a file under its next version. */
function put(path: string, value: unknown): string {
	files[path] = structuredClone(value);
	versions[path] = (versions[path] ?? 0) + 1;
	return `v${versions[path]}`;
}
async function read(path: string): Promise<unknown> {
	await wait(`read ${path}`);
	if (readFails && path === HISTORY) throw new Error('connection lost');
	if (!(path in files)) throw new Error(`File not found: ${path}`);
	return structuredClone(files[path]);
}

const CLIENT = {
	fsMkdir: async () => undefined,
	fsReadJson: read,
	fsReadJsonVersioned: async (path: string): Promise<{ value: unknown; version?: string }> => ({ value: await read(path), version: `v${versions[path] ?? 0}` }),
	fsWriteJson: async (path: string, value: unknown) => { await wait(`write ${path}`); put(path, value); },
	fsWriteJsonVersioned: async (path: string, value: unknown, { ifVersion }: { ifVersion?: string | null }) => {
		await wait(`write ${path}`);
		if (writeFails) throw new Error('disk full');
		const now = path in files ? `v${versions[path] ?? 0}` : null;
		if (ifVersion !== undefined && ifVersion !== now) throw Object.assign(new Error('changed'), { code: 'STORE_VERSION_MISMATCH' });
		writes += 1;
		return put(path, value);
	},
	tool: async () => ({ success: true, document_count: 4, model: 'm', vector_size: 384 }),
	interfaces: async (address: string) => ({ interfaces: { [`${address}.chat_1`]: { chat: [{ nodeId: 'chat_1', name: 'Help desk' }] } } }),
	chat: async ({ question }: { question: { questions: Array<{ text: string }> } }) => {
		asked.push(question.questions[0]!.text);
		return reply();
	},
};

const elements = (): FakeElement[] => elementsUnder(page.document.body);
const text = (): string => page.document.body.textContent;
const buttons = (label: string): FakeElement[] => elements().filter((e) => e.tagName === 'BUTTON' && (e.getAttribute('aria-label') ?? e.textContent) === label);
const box = (): FakeElement => elements().find((e) => e.tagName === 'TEXTAREA')!;
const focused = (): FakeElement => page.document.activeElement;
/** The history's rows, each its question and time. */
const rows = (): FakeElement[] => elements().filter((e) => e.tagName === 'BUTTON' && e.getAttribute('title') === 'Put this question back in the box');
const questions = (): string[] => rows().map((e) => elementsUnder(e)[0]!.textContent);
/** What the history file holds. */
const saved = (): Entries => (files[HISTORY] as { entries: Entries } | undefined)?.entries ?? {};
/** The questions in the file, by connection. */
const stored = (): Record<string, unknown[]> => Object.fromEntries(Object.entries(saved()).map(([id, list]) => [id, list.map((e) => (e as { question?: string }).question)]));
/** Writes the history file, as another window or an earlier visit did. */
const putHistory = (entries: Entries): unknown => put(HISTORY, { version: 1, entries });

/** Runs one step and lets the calls it starts settle. */
const act = (step: () => unknown): Promise<void> => React.act(async () => {
	step();
	await new Promise((resolve) => setImmediate(resolve));
});
const press = (label: string, nth = 0): Promise<void> => {
	const button = buttons(label)[nth];
	assert.ok(button, `a "${label}" button; the page reads: ${text()}`);
	return act(() => button.click());
};
const render = (): void => root.render(<VectorApp {...({} as ShellAppProps)} />);
const mount = (app = render): Promise<void> => {
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as unknown as HTMLElement);
	return act(app);
};
const connect = (client: object): void => { (globalThis as { __shellTestClient?: unknown }).__shellTestClient = client; };
/** Opens the app on one connection's Ask tab. */
async function open(name = 'Docs'): Promise<void> {
	await mount();
	await press(name);
}
/** Types a question and presses Ask (the last button with the name, after the tab). */
async function ask(question: string): Promise<void> {
	await act(() => propsOf(box()).onChange!({ target: { value: question } }));
	await press('Ask', buttons('Ask').length - 1);
}

beforeEach(() => {
	page = installFakeDom();
	files = { [LIST]: [DOCS, COPY] };
	versions = {};
	readFails = false;
	writeFails = false;
	held = {};
	writes = 0;
	asked = [];
	reply = () => ({ name: 'q', path: '', objectId: 'o', result_types: { reply: 'answers' }, reply: ['Secret answer.'] });
	connect(CLIENT);
});

afterEach(async () => {
	await act(() => root.unmount());
	delete (globalThis as { __shellTestClient?: unknown }).__shellTestClient;
	page.uninstall();
});

describe('what is kept', () => {
	it('says that questions are saved before the first one is asked', async () => {
		await open();
		assert.match(text(), /Questions you ask here are saved with their time in your workspace on the server\. Answers are not saved\./);
	});

	it('a page outside the app keeps questions in memory, writes nothing and says so', async () => {
		await mount(() => root.render(<AskPanel conn={DOCS} />));
		assert.match(text(), /Questions you ask here are not saved: they are gone when this page is reloaded\./);
		await ask('What colour?');
		assert.deepEqual(questions(), ['What colour?']);
		assert.doesNotMatch(text(), /are saved with|not being saved|could not be saved/);
		assert.deepEqual(Object.keys(files), [LIST]);
	});

	it('keeps a question that was answered and one that failed, and both survive a reload', async () => {
		await open();
		await ask('What colour?');
		reply = () => { throw new Error('no Anthropic connection'); };
		await ask('What size?');
		assert.deepEqual(questions(), ['What size?', 'What colour?']);
		await act(() => root.unmount());
		await open();
		assert.deepEqual(questions(), ['What size?', 'What colour?']);
	});

	it('stores the text, the time and the kind, and neither the answer nor the failure', async () => {
		await open();
		await ask('What colour?');
		reply = () => { throw new Error('no Anthropic connection'); };
		await ask('What size?');
		assert.equal((files[HISTORY] as { version: unknown }).version, 1);
		assert.deepEqual(Object.keys(saved()), ['v1']);
		for (const item of saved().v1 as Array<Record<string, unknown>>) {
			assert.deepEqual(Object.keys(item).sort(), ['at', 'id', 'kind', 'question']);
			assert.equal(item.kind, 'ask');
		}
		assert.doesNotMatch(JSON.stringify(files[HISTORY]), /Secret answer|Anthropic/);
	});

	it('the time is when the question was asked, not when the answer came', async () => {
		let land!: () => void;
		reply = () => new Promise((resolve) => { land = () => resolve({ name: 'q', path: '', objectId: 'o' }); });
		await open();
		const clock = mock.method(Date, 'now', () => ASKED_AT);
		try {
			await ask('Slow?');
			clock.mock.mockImplementation(() => ASKED_AT + 60_000);
			assert.deepEqual(stored(), {}, 'nothing is kept while it waits');
			await act(land);
		} finally { clock.mock.restore(); }
		assert.equal((saved().v1![0] as { at: number }).at, ASKED_AT);
	});

	it('a question whose tab was closed before the answer is not kept', async () => {
		let land!: () => void;
		reply = () => new Promise((resolve) => { land = () => resolve({ name: 'q', path: '', objectId: 'o' }); });
		await open();
		await ask('Closed?');
		await press('Close Docs');
		assert.equal(box(), undefined);
		await act(land);
		assert.equal(files[HISTORY], undefined);
	});

	it('shows the time each question was asked, and only its own connection\'s', async () => {
		putHistory({ v1: [entry('a', 'Mine?')], v2: [entry('b', 'Theirs?')] });
		await open();
		assert.deepEqual(questions(), ['Mine?']);
		assert.match(rows()[0]!.textContent, /2026/);
	});

	it('keeps the shared layer\'s number of questions, dropping the oldest', async () => {
		const max = DEFAULT_HISTORY_LIMITS.maxEntries;
		putHistory({ v1: Array.from({ length: max }, (_, i) => entry(`e${i}`, `Question ${i}`, ASKED_AT - i)) });
		await open();
		await ask('Newest?');
		assert.equal(questions().length, max);
		assert.equal(questions()[0], 'Newest?');
		assert.ok(!stored().v1!.includes(`Question ${max - 1}`));
	});

	it('keeps the whole within the shared layer\'s characters, dropping the oldest of any connection', async () => {
		const long = (n: number): string => `${n} ${'x'.repeat(8000)}`;
		const other = { id: 'o', kind: 'search', note: 'y'.repeat(9000) };
		putHistory({ v1: Array.from({ length: 15 }, (_, i) => entry(`a${i}`, long(i), ASKED_AT - i)), v2: [...Array.from({ length: 16 }, (_, i) => entry(`b${i}`, long(100 + i), ASKED_AT - 100 - i)), other] });
		await open();
		await ask(long(500));
		const size = JSON.stringify(saved()).length;
		assert.ok(size <= MAX_HISTORY_BAG_CHARS && size > MAX_HISTORY_BAG_CHARS - 9000, String(size));
		assert.equal(saved().v1!.length, 16);
		assert.deepEqual(saved().v2!.at(-1), other);
		assert.ok(!stored().v2!.includes(long(115)));
	});
});

describe('what this version does not know', () => {
	for (const [name, file] of Object.entries({
		'a newer version': { version: 2, entries: { v1: [entry('a', 'Old?')] } },
		'no version': { v1: [entry('a', 'Old?')] },
		'an entry list that is no list': { version: 1, entries: { v1: { a: 1 } } },
		'entries that are a list': { version: 1, entries: [[entry('a', 'Old?')]] },
		'a list': [entry('a', 'Old?')],
		'nothing': null,
	})) {
		it(`${name}: the file is left as it is, and the page says so`, async () => {
			put(HISTORY, file);
			await open();
			assert.match(text(), /not being saved.*not a history this version of the app knows/);
			await ask('New?');
			await press('Delete Copy');
			await press('Delete');
			assert.deepEqual(files[HISTORY], file);
		});
	}

	it('an entry of another kind, or with more fields, is carried through every change', async () => {
		const search = { ...entry('s', 'Search?'), kind: 'search', vector: [1, 2] };
		const noted = { ...entry('n', 'Noted?'), note: 'later' };
		putHistory({ v1: [entry('a', 'One?'), search, noted, 7], v2: [search] });
		await open();
		assert.deepEqual(questions(), ['One?', 'Noted?']);
		await ask('Two?');
		assert.deepEqual(saved().v1!.slice(1), [entry('a', 'One?'), noted, search, 7]);
		await press('Delete question: One?');
		await press('Clear all');
		await press('Clear');
		assert.deepEqual(saved(), { v1: [search, 7], v2: [search] });
	});

	it('a connection list that is no list costs no history', async () => {
		putHistory({ v1: [entry('a', 'One?')] });
		files[LIST] = { version: 2, connections: [DOCS] };
		await mount();
		assert.deepEqual(stored(), { v1: ['One?'] });
	});
});

describe('using the list', () => {
	it('choosing a question puts it back in the box, with the focus, and sends nothing', async () => {
		putHistory({ v1: [entry('a', 'What colour?')] });
		await open();
		await act(() => rows()[0]!.click());
		assert.equal(propsOf(box()).value as unknown, 'What colour?');
		assert.ok(focused() === box());
		assert.deepEqual(asked, []);
	});

	it('deletes one question; the focus goes to the next, the one before, then the box', async () => {
		putHistory({ v1: [entry('a', 'One?'), entry('b', 'Two?'), entry('c', 'Three?')] });
		await open();
		await press('Delete question: Two?');
		assert.deepEqual(questions(), ['One?', 'Three?']);
		assert.deepEqual(stored(), { v1: ['One?', 'Three?'] });
		assert.ok(focused() === buttons('Delete question: Three?')[0]);
		await press('Delete question: Three?');
		assert.ok(focused() === buttons('Delete question: One?')[0]);
		await press('Delete question: One?');
		assert.ok(focused() === box());
		assert.deepEqual(stored(), {});
	});

	it('names a long question briefly, and puts all of it back', async () => {
		const long = 'word '.repeat(100).trim();
		putHistory({ v1: [entry('a', long)] });
		await open();
		assert.equal(buttons(`Delete question: ${long.slice(0, 40)}…`).length, 1);
		assert.equal(questions()[0]!.length, 201);
		await act(() => rows()[0]!.click());
		assert.equal(propsOf(box()).value as unknown, long);
	});

	it('clears a connection\'s questions once confirmed, and no other\'s', async () => {
		putHistory({ v1: [entry('a', 'One?'), entry('b', 'Two?')], v2: [entry('c', 'Three?')] });
		await open();
		await press('Clear all');
		await press('Cancel');
		assert.deepEqual(questions(), ['One?', 'Two?']);
		await press('Clear all');
		await press('Clear');
		assert.deepEqual(questions(), []);
		assert.deepEqual(stored(), { v2: ['Three?'] });
		assert.ok(focused() === box());
	});
});

describe('a deleted connection', () => {
	it('takes all its history with it', async () => {
		putHistory({ v1: [entry('a', 'One?')], v2: [{ id: 's', kind: 'search' }] });
		await open('Copy');
		await ask('Four?');
		await press('Delete Copy');
		await press('Delete');
		assert.deepEqual(stored(), { v1: ['One?'] });
	});

	it('takes a question asked before the history was read', async () => {
		putHistory({ v1: [entry('a', 'One?')] });
		const first = hold(`read ${HISTORY}`);
		await open('Copy');
		assert.match(text(), /are saved with their time/);
		await ask('Early?');
		assert.deepEqual(questions(), ['Early?'], 'shown before the file was read');
		await press('Delete Copy');
		await press('Delete');
		await act(first.release);
		assert.deepEqual(stored(), { v1: ['One?'] });
	});

	it('keeps its questions until the delete is written, and for good when that fails', async () => {
		putHistory({ v1: [entry('a', 'One?')], v2: [entry('c', 'Three?')] });
		await open('Copy');
		const write = hold(`write ${LIST}`);
		await press('Delete Copy');
		await press('Delete');
		assert.deepEqual(stored(), { v1: ['One?'], v2: ['Three?'] }, 'the write is still on its way');
		await act(() => write.fail(new Error('disk full')));
		assert.match(text(), /"Copy" could not be deleted: disk full/);
		assert.deepEqual(questions(), ['Three?']);
		assert.deepEqual(stored(), { v1: ['One?'], v2: ['Three?'] });

		await press('Delete');
		assert.deepEqual(stored(), { v1: ['One?'] });
	});
});

describe('another window', () => {
	it('what it cleared stays cleared, and what it added is kept and shown', async () => {
		putHistory({ v1: [entry('a', 'Cleared?')] });
		await open();
		putHistory({ v1: [entry('n', 'Theirs?')], v3: [entry('x', 'New connection?')] });
		await ask('Mine?');
		assert.deepEqual(stored(), { v1: ['Mine?', 'Theirs?'], v3: ['New connection?'] });
		assert.deepEqual(questions(), ['Mine?', 'Theirs?']);
	});

	it('a change it makes between this one\'s read and write is read again, not written over', async () => {
		putHistory({ v1: [entry('a', 'One?'), entry('b', 'Two?')], v2: [entry('c', 'Three?')] });
		await open();
		const write = hold(`write ${HISTORY}`);
		await press('Delete question: One?');
		putHistory({ v1: [entry('n', 'Theirs?'), entry('a', 'One?'), entry('b', 'Two?')] });
		await act(write.release);
		assert.deepEqual(stored(), { v1: ['Theirs?', 'Two?'] }, 'deleted here, cleared and added there');
		assert.equal(writes, 1);
	});

	it('its first question is not written over by this one\'s', async () => {
		await open();
		const write = hold(`write ${HISTORY}`);
		await ask('Mine?');
		putHistory({ v1: [entry('n', 'Theirs, later?', Date.now() + 60_000)] });
		await act(write.release);
		assert.deepEqual(stored(), { v1: ['Theirs, later?', 'Mine?'] });
	});

	it('that never stops writing ends in the line that says so', async () => {
		await open();
		connect({ ...CLIENT, fsWriteJsonVersioned: async () => { writes += 1; throw Object.assign(new Error('changed'), { code: 'STORE_VERSION_MISMATCH' }); } });
		await act(render);
		await ask('Mine?');
		assert.match(text(), /could not be saved: changed/);
		assert.equal(writes, 5);
	});

	it('a server without versions still gets each change on a fresh read', async () => {
		connect({ ...CLIENT, fsReadJsonVersioned: async (path: string) => ({ value: await read(path) }) });
		putHistory({ v1: [entry('a', 'Cleared?')] });
		await open();
		putHistory({ v3: [entry('x', 'Theirs?')] });
		await ask('Mine?');
		assert.deepEqual(stored(), { v1: ['Mine?'], v3: ['Theirs?'] });
	});
});

describe('when the history cannot be kept', () => {
	it('a failed write says so in a status line, asking goes on, and the next write that lands carries both', async () => {
		writeFails = true;
		await open();
		await ask('One?');
		assert.match(text(), /Secret answer/);
		const line = elements().find((e) => e.getAttribute('role') === 'status' && /The history could not be saved: disk full/.test(e.textContent));
		assert.ok(line);
		assert.equal(elements().filter((e) => e.getAttribute('role') === 'alert').length, 0);
		assert.deepEqual(questions(), ['One?']);
		writeFails = false;
		await ask('Two?');
		assert.deepEqual(asked, ['One?', 'Two?']);
		assert.deepEqual(stored(), { v1: ['Two?', 'One?'] });
		assert.doesNotMatch(text(), /could not be saved/);
	});

	it('a write whose answer was lost is made again without a second entry', async () => {
		await open();
		connect({ ...CLIENT, fsWriteJsonVersioned: async (...args: Parameters<typeof CLIENT.fsWriteJsonVersioned>) => {
			await CLIENT.fsWriteJsonVersioned(...args);
			if (writes === 1) throw new Error('connection lost');
			return null;
		} });
		await act(render);
		await ask('One?');
		await ask('Two?');
		assert.deepEqual(stored(), { v1: ['Two?', 'One?'] });
	});

	it('a history that could not be read is not written over; once it can, the question is added', async () => {
		putHistory({ v1: [entry('a', 'Old?')] });
		readFails = true;
		await open();
		await ask('New?');
		assert.match(text(), /Secret answer/);
		assert.match(text(), /not being saved.*connection lost/);
		assert.deepEqual(stored(), { v1: ['Old?'] });
		readFails = false;
		await ask('Newer?');
		assert.deepEqual(stored(), { v1: ['Newer?', 'New?', 'Old?'] });
	});

	it('writes land in order, so a slow one cannot undo the next', async () => {
		await open();
		const slow = hold(`write ${HISTORY}`);
		await ask('One?');
		await ask('Two?');
		assert.equal(writes, 0);
		await act(slow.release);
		assert.deepEqual(stored(), { v1: ['Two?', 'One?'] });
	});

	it('is read again on a reconnect, and nothing unsaved is carried to that server', async () => {
		writeFails = true;
		await open();
		await ask('Unsaved?');
		writeFails = false;
		putHistory({ v1: [entry('a', 'Their server?')] });
		connect({ ...CLIENT });
		await act(render);
		assert.deepEqual(questions(), ['Their server?']);
		await ask('Mine?');
		assert.deepEqual(stored(), { v1: ['Mine?', 'Their server?'] });
	});

	it('what the closed app was still reading or writing says nothing about the open one', async () => {
		const first = hold(`read ${HISTORY}`);
		await open();
		await act(() => root.unmount());
		await open();
		await act(() => first.fail(new Error('connection lost')));
		assert.doesNotMatch(text(), /not being saved/);

		const write = hold(`write ${HISTORY}`);
		await ask('One?');
		await act(() => root.unmount());
		await open();
		await act(() => write.fail(new Error('disk full')));
		assert.doesNotMatch(text(), /could not be saved/);
	});

	it('nothing more is written once the app is closed: another user may be signed in by then', async () => {
		await open();
		const reading = hold(`read ${HISTORY}`);
		await ask('One?');
		await act(() => root.unmount());
		await act(reading.release);
		assert.equal(files[HISTORY], undefined);
	});
});
