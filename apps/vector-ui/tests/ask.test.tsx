// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Ask, mounted on the shell's stand-in document over a fake client: where a
 * question goes, what an answer may load, and every way it can not arrive.
 */

import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { Root } from 'react-dom/client';
import type { Question } from 'rocketride';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import { elementsUnder, installFakeDom, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement, FakePage } from '../../../packages/shell/src/util/testDom';
import ConnectionView from '../src/components/ConnectionView';

const load = createRequire(__filename);
// These bring in the federation runtime and the highlighter, which must load before a stand-in document is in place.
const shell = load('shell') as typeof import('shell');
void [shell.MarkdownRenderer, shell.TabPanel];

const DOCS = { id: 'v1', name: 'Docs', address: 'acme.kb', storeNodeId: 'rrvector_1' };
const FAQ = { ...DOCS, id: 'v2', name: 'FAQ', address: 'acme.faq' };
const STORE = { nodeId: 'rrvector_1', name: 'Documents' };
/** A pipe's `interfaces()`: its store, a dropper, and a chat source when it has one. */
const pipe = (address: string, chat?: string) => ({
	interfaces: {
		[address]: { store: [STORE], tool: [STORE] },
		[`${address}.dropper_1`]: { source: [{ nodeId: 'dropper_1', name: 'Files' }], dropper: [{ nodeId: 'dropper_1', name: 'Files' }] },
		...(chat && { [`${address}.${chat}`]: { source: [{ nodeId: chat, name: 'Help desk' }], chat: [{ nodeId: chat, name: 'Help desk' }] } }),
	},
});
const answers = (...items: unknown[]) => ({ name: 'q', path: '', objectId: 'o', result_types: { reply: 'answers' }, reply: items });

let page: FakePage;
let root: Root;
let asked: Array<{ token: string; question: string[] }>;
let read: string[];
let interfaces: (address: string) => unknown;
let reply: (token: string) => unknown;
let realFetch: typeof fetch;
let fetched: unknown[];

const CLIENT = {
	tool: async () => ({ success: true, document_count: 4, model: 'm', vector_size: 384 }),
	interfaces: async (address: string) => { read.push(address); return interfaces(address); },
	chat: async ({ token, question }: { token: string; question: Question }) => {
		asked.push({ token, question: question.questions.map((q) => q.text) });
		return reply(token);
	},
};

const elements = (): FakeElement[] => elementsUnder(page.document.body);
const text = (): string => page.document.body.textContent;
const button = (label: string): FakeElement | undefined => elements().find((e) => e.tagName === 'BUTTON' && e.textContent === label);
const box = (): FakeElement | undefined => elements().find((e) => e.tagName === 'TEXTAREA');
/** The Ask button: the last of the two with the name, after the tab. */
const send = (): FakeElement => elements().filter((e) => e.tagName === 'BUTTON' && e.textContent === 'Ask')[1]!;

/** Runs one step and lets the calls it starts settle. */
const act = (step: () => unknown): Promise<void> => React.act(async () => {
	step();
	await new Promise((resolve) => setImmediate(resolve));
});
const show = (conn: typeof DOCS): Promise<void> => act(() => root.render(<ConnectionView conn={conn} />));
const type = (value: string): Promise<void> => act(() => propsOf(box()!).onChange!({ target: { value } }));
/** Types a question and presses Ask. */
async function ask(question: string): Promise<void> {
	await type(question);
	await act(() => send().click());
}

beforeEach(() => {
	page = installFakeDom();
	asked = [];
	read = [];
	fetched = [];
	interfaces = (address) => pipe(address, 'chat_1');
	reply = () => answers('Green.');
	realFetch = globalThis.fetch;
	globalThis.fetch = (async (url: unknown) => { fetched.push(url); throw new Error('no network'); }) as typeof fetch;
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = CLIENT;
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as unknown as HTMLElement);
});

afterEach(async () => {
	await act(() => root.unmount());
	globalThis.fetch = realFetch;
	delete (globalThis as { __shellTestClient?: unknown }).__shellTestClient;
	page.uninstall();
});

describe('asking', () => {
	it('opens on the Overview; the Ask tab shows the question box, and switching back keeps it', async () => {
		const shown = (): string[] => elements().filter((e) => e.getAttribute('role') === 'tabpanel' && e.getAttribute('aria-hidden') === 'false').map((e) => e.textContent);
		await show(DOCS);
		assert.match(shown().join(), /Documents/);
		await act(() => button('Ask')!.click());
		assert.match(shown().join(), /Help desk/);
		assert.doesNotMatch(shown().join(), /Embedding model/);
		await type('Draft');
		await act(() => button('Overview')!.click());
		assert.equal(propsOf(box()!).value as unknown, 'Draft');
	});

	it('sends the question to the chat source address read on connect, and shows the answer', async () => {
		await show(DOCS);
		assert.deepEqual(read, ['acme.kb']);
		await ask('  What colour is it?  ');
		assert.deepEqual(asked, [{ token: 'acme.kb.chat_1', question: ['What colour is it?'] }]);
		assert.match(text(), /What colour is it\?.*Green\./);
		assert.match(text(), /Help desk/);
		assert.equal(getAnnouncement().text, 'Docs answered.');
	});

	it('an answer with a remote image renders no img request', async () => {
		reply = () => answers('![a cat](https://example.test/cat.png)\n\n<img src="https://example.test/raw.png">\n\n**bold**');
		await show(DOCS);
		await ask('Show me');
		assert.match(text(), /a cat/);
		assert.ok(elements().some((e) => e.tagName === 'STRONG'), 'the answer is rendered as Markdown');
		assert.deepEqual(elements().filter((e) => ['IMG', 'IFRAME', 'SCRIPT'].includes(e.tagName) || e.getAttribute('src') !== null), []);
		assert.deepEqual(fetched, []);
	});

	it('Enter asks; Shift+Enter, a blank question and a second press while waiting do not', async () => {
		const enter = (shiftKey: boolean): Promise<void> => act(() => propsOf(box()!).onKeyDown!({ key: 'Enter', shiftKey, nativeEvent: { isComposing: false }, preventDefault() {} }));
		reply = () => new Promise(() => undefined);
		await show(DOCS);
		await enter(false);
		await type('One?');
		await enter(true);
		assert.equal(asked.length, 0);
		await enter(false);
		assert.match(text(), /Waiting for the answer/);
		await enter(false);
		assert.equal(asked.length, 1);
	});

	it('shows every answer, a JSON one as code, and says when there is none', async () => {
		reply = () => answers('First.', { colour: 'green' });
		await show(DOCS);
		await ask('Both?');
		assert.match(text(), /First\..*"colour": "green"/s);
		reply = () => ({ name: 'q', path: '', objectId: 'o' });
		await ask('And now?');
		assert.match(text(), /returned no answer/);
		assert.doesNotMatch(text(), /First\./);
	});

	it('takes the text lane of a pipeline that returns no answers lane', async () => {
		reply = () => ({ name: 'q', path: '', objectId: 'o', result_types: { text: 'text' }, text: ['Plain.'] });
		await show(DOCS);
		await ask('Text?');
		assert.match(text(), /Plain\./);
	});
});

describe('when nothing can be asked or answered', () => {
	it('a pipe with no chat source says so and sends nothing', async () => {
		interfaces = (address) => pipe(address);
		await show(DOCS);
		assert.match(text(), /no chat source/);
		assert.equal(box(), undefined);
		assert.equal(button('Try again'), undefined);
		assert.deepEqual(asked, []);
	});

	it('a failed look for the chat source shows the reason, and Try again looks once more', async () => {
		interfaces = () => { throw new Error('not published'); };
		await show(DOCS);
		assert.match(text(), /not published/);
		interfaces = (address) => pipe(address, 'chat_1');
		await act(() => button('Try again')!.click());
		assert.deepEqual(read, ['acme.kb', 'acme.kb']);
		assert.ok(box());
		assert.doesNotMatch(text(), /not published/);
	});

	it('a refused or failed chat shows the reason and Try again resends the same question', async () => {
		reply = () => { throw new Error('no Anthropic connection'); };
		await show(DOCS);
		await ask('First?');
		assert.match(text(), /no Anthropic connection/);
		await type('Something else');
		reply = () => answers('Green.');
		await act(() => button('Try again')!.click());
		assert.deepEqual(asked.map((a) => a.question[0]), ['First?', 'First?']);
		assert.match(text(), /Green\./);
		assert.doesNotMatch(text(), /no Anthropic connection/);
	});

	it('a late answer for a previous connection is ignored', async () => {
		let land!: (result: unknown) => void;
		reply = () => new Promise((resolve) => { land = resolve; });
		await show(DOCS);
		await ask('Colour?');
		await show(FAQ);
		const before = getAnnouncement().revision;
		await act(() => land(answers('Green.')));
		assert.doesNotMatch(text(), /Green|Colour\?|Waiting/);
		assert.equal(getAnnouncement().revision, before);
		reply = () => answers('Blue.');
		await ask('Here?');
		assert.deepEqual(asked.map((a) => a.token), ['acme.kb.chat_1', 'acme.faq.chat_1']);
		assert.match(text(), /Blue\./);
	});

	it('an answer that lands after the page closed is not announced', async () => {
		let land!: (result: unknown) => void;
		reply = () => new Promise((resolve) => { land = resolve; });
		await show(DOCS);
		await ask('Colour?');
		await act(() => root.render(null));
		const before = getAnnouncement().revision;
		await act(() => land(answers('Green.')));
		assert.equal(getAnnouncement().revision, before);
	});
});
