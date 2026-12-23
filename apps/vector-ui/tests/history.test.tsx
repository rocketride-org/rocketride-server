// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Question history, over the mounted app and a fake server store: what is
 * kept, what is not, and what happens when it cannot be.
 */

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { Root } from 'react-dom/client';
import type { ShellAppProps } from 'shell';
import { DEFAULT_HISTORY_LIMITS } from 'shared/explorer';
import { elementsUnder, installFakeDom, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement, FakePage } from '../../../packages/shell/src/util/testDom';
import VectorApp from '../src/VectorApp';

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

let page: FakePage;
let root: Root;
let files: Record<string, unknown>;
let readFails: boolean;
let writeFails: boolean;
/** What the next read or write of a file waits on, when a test holds it: `read <path>` or `write <path>`. */
let held: Record<string, Promise<unknown> | undefined>;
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

const CLIENT = {
	fsMkdir: async () => undefined,
	fsReadJson: async (path: string) => {
		await wait(`read ${path}`);
		if (readFails && path === HISTORY) throw new Error('connection lost');
		if (!(path in files)) throw new Error(`File not found: ${path}`);
		return structuredClone(files[path]);
	},
	fsWriteJson: async (path: string, value: unknown) => {
		await wait(`write ${path}`);
		if (writeFails && path === HISTORY) throw new Error('disk full');
		files[path] = structuredClone(value);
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
/** The history's rows, each its question and time. */
const rows = (): FakeElement[] => elements().filter((e) => e.tagName === 'BUTTON' && e.getAttribute('title') === 'Put this question back in the box');
const questions = (): string[] => rows().map((e) => elementsUnder(e)[0]!.textContent);
/** The questions in the file, by connection. */
const stored = (): Record<string, string[]> => Object.fromEntries(
	Object.entries((files[HISTORY] ?? {}) as Record<string, Array<{ question: string }>>).map(([id, list]) => [id, list.map((e) => e.question)]),
);

const settle = (): Promise<unknown> => new Promise((resolve) => setImmediate(resolve));
/** Runs one step and what it renders, then the store's delayed write. */
async function act(step: () => unknown): Promise<void> {
	await React.act(async () => { step(); await settle(); });
	await React.act(async () => { mock.timers.tick(300); await settle(); });
}
const press = (label: string, nth = 0): Promise<void> => {
	const button = buttons(label)[nth];
	assert.ok(button, `a "${label}" button; the page reads: ${text()}`);
	return act(() => button.click());
};
const mount = (): Promise<void> => {
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as unknown as HTMLElement);
	return act(() => root.render(<VectorApp {...({} as ShellAppProps)} />));
};
/** Opens the app on one connection's Ask tab. */
async function open(name = 'Docs'): Promise<void> {
	await mount();
	await press(name);
}
/** Types a question and presses Ask (the last button with the name, after the tab). */
async function ask(question: string): Promise<void> {
	await act(() => propsOf(box()).onChange!({ target: { value: question } }));
	await press('Ask', 1);
}

beforeEach(() => {
	page = installFakeDom();
	mock.timers.enable({ apis: ['setTimeout'] });
	files = { [LIST]: [DOCS, COPY] };
	readFails = false;
	writeFails = false;
	held = {};
	asked = [];
	reply = () => ({ name: 'q', path: '', objectId: 'o', result_types: { reply: 'answers' }, reply: ['Secret answer.'] });
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = CLIENT;
});

afterEach(async () => {
	await act(() => root.unmount());
	mock.timers.reset();
	delete (globalThis as { __shellTestClient?: unknown }).__shellTestClient;
	page.uninstall();
});

describe('what is kept', () => {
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
		const before = Date.now();
		await open();
		await ask('What colour?');
		reply = () => { throw new Error('no Anthropic connection'); };
		await ask('What size?');
		const kept = (files[HISTORY] as Record<string, Array<Record<string, unknown>>>).v1!;
		assert.deepEqual(Object.keys(files[HISTORY] as object), ['v1']);
		for (const item of kept) {
			assert.deepEqual(Object.keys(item).sort(), ['at', 'id', 'kind', 'question']);
			assert.equal(item.kind, 'ask');
			assert.ok((item.at as number) >= before && (item.at as number) <= Date.now());
		}
		assert.doesNotMatch(JSON.stringify(files[HISTORY]), /Secret answer|Anthropic/);
	});

	it('shows the time each question was asked, and only its own connection\'s', async () => {
		files[HISTORY] = { v1: [entry('a', 'Mine?')], v2: [entry('b', 'Theirs?')] };
		await open();
		assert.deepEqual(questions(), ['Mine?']);
		assert.match(rows()[0]!.textContent, /2026/);
	});

	it('keeps the shared layer\'s number of questions, dropping the oldest', async () => {
		const max = DEFAULT_HISTORY_LIMITS.maxEntries;
		files[HISTORY] = { v1: Array.from({ length: max }, (_, i) => entry(`e${i}`, `Question ${i}`, ASKED_AT - i)) };
		await open();
		await ask('Newest?');
		assert.equal(questions().length, max);
		assert.equal(questions()[0], 'Newest?');
		assert.ok(!stored().v1!.includes(`Question ${max - 1}`));
	});

	it('drops what is not a question, and marks one that was cut', async () => {
		files[HISTORY] = { v1: [null, { id: 'x' }, { ...entry('s', 'Search'), kind: 'search' }, { ...entry('t', 'Long'), truncated: true }] };
		await open();
		assert.deepEqual(questions(), ['Long']);
		assert.match(rows()[0]!.textContent, /cut short/);
	});
});

describe('using the list', () => {
	it('choosing a question puts it back in the box and sends nothing', async () => {
		files[HISTORY] = { v1: [entry('a', 'What colour?')] };
		await open();
		await act(() => rows()[0]!.click());
		assert.equal(propsOf(box()).value as unknown, 'What colour?');
		assert.deepEqual(asked, []);
	});

	it('deletes one question', async () => {
		files[HISTORY] = { v1: [entry('a', 'One?'), entry('b', 'Two?')] };
		await open();
		await press('Delete question: One?');
		assert.deepEqual(questions(), ['Two?']);
		assert.deepEqual(stored(), { v1: ['Two?'] });
	});

	it('clears a connection\'s questions once confirmed, and no other\'s', async () => {
		files[HISTORY] = { v1: [entry('a', 'One?'), entry('b', 'Two?')], v2: [entry('c', 'Three?')] };
		await open();
		await press('Clear all');
		await press('Cancel');
		assert.deepEqual(questions(), ['One?', 'Two?']);
		await press('Clear all');
		await press('Clear');
		assert.deepEqual(questions(), []);
		assert.deepEqual(stored(), { v2: ['Three?'] });
	});
});

describe('a deleted connection', () => {
	it('takes its questions with it', async () => {
		files[HISTORY] = { v1: [entry('a', 'One?')] };
		await open('Copy');
		await ask('Four?');
		await press('Delete Copy');
		await press('Delete');
		assert.deepEqual(stored(), { v1: ['One?'] });
	});

	it('keeps its questions until the delete is written, and for good when that fails', async () => {
		files[HISTORY] = { v1: [entry('a', 'One?')], v2: [entry('c', 'Three?')] };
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

	for (const [first, second] of [[LIST, HISTORY], [HISTORY, LIST]] as const) {
		it(`only a deleted connection's go, when ${second} is read last`, async () => {
			files[HISTORY] = { v1: [entry('a', 'One?')], gone: [entry('c', 'Three?')] };
			const last = hold(`read ${second}`);
			await mount();
			assert.deepEqual(stored(), { v1: ['One?'], gone: ['Three?'] }, `nothing is dropped knowing only ${first}`);
			await act(last.release);
			assert.deepEqual(stored(), { v1: ['One?'] });
		});
	}

	it('leaves none behind when it was deleted elsewhere', async () => {
		files[HISTORY] = { v1: [entry('a', 'One?')], gone: [entry('c', 'Three?')] };
		await mount();
		assert.deepEqual(stored(), { v1: ['One?'] });
	});
});

describe('when the history cannot be kept', () => {
	it('a failed write says so quietly, asking goes on, and the next write that lands carries both', async () => {
		writeFails = true;
		await open();
		await ask('One?');
		assert.match(text(), /Secret answer/);
		assert.match(text(), /could not be saved: disk full/);
		assert.equal(elements().filter((e) => e.getAttribute('role') === 'alert').length, 0);
		writeFails = false;
		await ask('Two?');
		assert.deepEqual(asked, ['One?', 'Two?']);
		assert.deepEqual(stored(), { v1: ['Two?', 'One?'] });
		assert.doesNotMatch(text(), /could not be saved/);
	});

	it('a history that could not be read is not written over, and the page says so', async () => {
		files[HISTORY] = { v1: [entry('a', 'Old?')] };
		readFails = true;
		await open();
		await ask('New?');
		assert.match(text(), /Secret answer/);
		assert.match(text(), /not being saved.*connection lost/);
		assert.deepEqual(stored(), { v1: ['Old?'] });
	});

	it('writes land in order, so a slow one cannot undo the next', async () => {
		await open();
		const slow = hold(`write ${HISTORY}`);
		await ask('One?');
		await ask('Two?');
		await act(slow.release);
		assert.deepEqual(stored(), { v1: ['Two?', 'One?'] });
	});

	it('what the closed app was still reading or writing says nothing about the open one', async () => {
		const read = hold(`read ${HISTORY}`);
		await open();
		await act(() => root.unmount());
		await open();
		await act(() => read.fail(new Error('connection lost')));
		assert.doesNotMatch(text(), /not being saved/);

		const write = hold(`write ${HISTORY}`);
		await ask('One?');
		await act(() => root.unmount());
		await open();
		await act(() => write.fail(new Error('disk full')));
		assert.doesNotMatch(text(), /could not be saved/);

		const late = hold(`read ${HISTORY}`);
		await act(() => root.unmount());
		await open();
		await act(() => root.unmount());
		readFails = true;
		await open();
		readFails = false;
		await act(late.release);
		assert.match(text(), /not being saved/);
	});

	it('nothing is written once the app is closed: another user may be signed in by then', async () => {
		await open();
		await React.act(async () => { propsOf(box()).onChange!({ target: { value: 'One?' } }); });
		await React.act(async () => { buttons('Ask')[1]!.click(); await settle(); });
		assert.deepEqual(questions(), ['One?']);
		await React.act(async () => root.unmount());
		await act(() => undefined);
		assert.equal(files[HISTORY], undefined);
	});

	it('another server\'s history does not carry over', async () => {
		await open();
		await ask('One?');
		await act(() => root.unmount());
		files = { [LIST]: [DOCS] };
		await open();
		await ask('Two?');
		assert.deepEqual(stored(), { v1: ['Two?'] });
	});
});
