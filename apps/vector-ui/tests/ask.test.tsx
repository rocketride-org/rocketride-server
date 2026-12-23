// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Ask, mounted on the shell's stand-in document over a fake client: where a
 * question goes, what an answer may load, and every way it can not arrive.
 */

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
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
const connect = (client: typeof CLIENT | null): void => { (globalThis as { __shellTestClient?: unknown }).__shellTestClient = client; };
/** Runs a step whose error is caught on the page: React prints it as well. */
async function quietly(step: () => Promise<void>): Promise<void> {
	const print = mock.method(console, 'error', () => undefined);
	try { await step(); } finally { print.mock.restore(); }
}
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
	connect(CLIENT);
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
		const enter = (shiftKey: boolean, isComposing = false): Promise<void> => act(() => propsOf(box()!).onKeyDown!({ key: 'Enter', shiftKey, nativeEvent: { isComposing }, preventDefault() {} }));
		reply = () => new Promise(() => undefined);
		await show(DOCS);
		await enter(false);
		await type('One?');
		await enter(true);
		await enter(false, true);
		assert.equal(asked.length, 0, 'an Enter that picks a character of an input method is not a send');
		await enter(false);
		assert.match(text(), /Waiting for the answer/);
		assert.equal(getAnnouncement().text, 'Waiting for the answer…');
		await enter(false);
		await type('Two?');
		await enter(false);
		assert.ok(send().getAttribute('disabled') !== null, 'nor does the button');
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
		assert.equal(getAnnouncement().text, 'Docs returned no answer.');
		assert.doesNotMatch(text(), /First\./);
	});

	it('takes the text lane of a pipeline that returns no answers lane', async () => {
		reply = () => ({ name: 'q', path: '', objectId: 'o', result_types: { text: 'text' }, text: ['Plain.'] });
		await show(DOCS);
		await ask('Text?');
		assert.match(text(), /Plain\./);
	});

	it('prefers the answers lane to the text lane, and drops empty answers', async () => {
		reply = () => ({ name: 'q', path: '', objectId: 'o', result_types: { text: 'text', reply: 'answers' }, text: ['Input.'], reply: ['Green.'] });
		await show(DOCS);
		await ask('Both lanes?');
		assert.match(text(), /Green\./);
		assert.doesNotMatch(text(), /Input\./);
		reply = () => answers('', '  ');
		await ask('Blank?');
		assert.match(text(), /returned no answer/);
	});

	it('asks the first of several chat sources', async () => {
		interfaces = (address) => ({ interfaces: { ...pipe(address, 'chat_1').interfaces, ...pipe(address, 'chat_2').interfaces } });
		await show(DOCS);
		await ask('Who?');
		assert.deepEqual(asked.map((a) => a.token), ['acme.kb.chat_1']);
	});

	it('a sent question leaves the box; one typed meanwhile stays', async () => {
		let land!: (result: unknown) => void;
		reply = () => new Promise((resolve) => { land = resolve; });
		await show(DOCS);
		await ask('One?');
		assert.equal(propsOf(box()!).value as unknown, '');
		assert.ok(page.document.activeElement === box(), 'the box has the focus, not the disabled button');
		await type('Two?');
		await act(() => land(answers('Green.')));
		assert.equal(propsOf(box()!).value as unknown, 'Two?');
	});

	it('a question over 8,192 characters is not sent, and the page says why', async () => {
		await show(DOCS);
		await type(` ${'x'.repeat(8193)} `);
		assert.match(text(), /too long: 8,193 characters, and at most 8,192 are sent/);
		assert.ok(send().getAttribute('disabled') !== null);
		await act(() => propsOf(box()!).onKeyDown!({ key: 'Enter', shiftKey: false, nativeEvent: { isComposing: false }, preventDefault() {} }));
		assert.equal(asked.length, 0);
		await type(` ${'x'.repeat(8192)} `);
		assert.doesNotMatch(text(), /too long/);
		await act(() => send().click());
		assert.equal(asked.length, 1);
	});

	it('an answer nested past 100 levels is shown as plain text without being drawn', async () => {
		await show(DOCS);
		for (const nested of ['>'.repeat(5000), '>'.repeat(101), `Text\n\n${'- '.repeat(101)}a`, `${'1. > '.repeat(51)}a`]) {
			reply = () => answers(nested);
			await ask('Nest?');
			assert.match(text(), /could not be formatted/);
			assert.ok(text().includes(nested));
			// The history's own list items hold buttons.
			assert.ok(!elements().some((e) => ['BLOCKQUOTE', 'LI'].includes(e.tagName) && !elementsUnder(e).some((inner) => inner.tagName === 'BUTTON')));
		}
		reply = () => answers(`${'>'.repeat(100)}a\n\n${'-'.repeat(300)}`);
		await ask('Less?');
		assert.doesNotMatch(text(), /could not be formatted/);
	});

	it('an answer the renderer fails on shows as plain text, and the page goes on', async () => {
		const nested = `${'*'.repeat(5000)}a${'*'.repeat(5000)}`;
		reply = () => answers(nested, 'Fine.');
		await show(DOCS);
		await quietly(() => ask('Nest?'));
		assert.match(text(), /could not be formatted/);
		assert.ok(text().includes(nested));
		assert.match(text(), /Fine\./);
		reply = () => answers('**Green.**');
		await ask('Again?');
		assert.doesNotMatch(text(), /could not be formatted/);
		assert.ok(elements().some((e) => e.tagName === 'STRONG'));
	});
});

describe('when nothing can be asked or answered', () => {
	for (const outcome of ['answer', 'failure'] as const) {
		it(`looks for the chat source again after a reconnect, and a late ${outcome} from before does not count`, async () => {
			let late!: { answer: () => void; failure: () => void };
			interfaces = () => new Promise((resolve, reject) => {
				late = { answer: () => resolve(pipe('acme.kb', 'chat_1')), failure: () => reject(new Error('gone')) };
			});
			await show(DOCS);
			connect(null);
			await show(DOCS);
			assert.match(text(), /Not connected/);
			interfaces = (address) => pipe(address);
			connect(CLIENT);
			await show(DOCS);
			assert.deepEqual(read, ['acme.kb', 'acme.kb']);
			await act(late[outcome]);
			assert.match(text(), /no chat source/);
			assert.doesNotMatch(text(), /gone/);
		});
	}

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
		assert.equal(propsOf(box()!).value as unknown, 'Something else');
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
