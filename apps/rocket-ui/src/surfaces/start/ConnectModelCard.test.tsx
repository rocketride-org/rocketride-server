// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The model chip and tray on named connections: the chip says what the tray opens on (a provider that can
// answer, a connection its name finds that cannot), or names the model once one can answer; the tray draws the
// shared model panel (its pills, the provider menu, what a provider needs) and, mounted on the shared test
// document over the real shell, a pick
// there goes through the conversation (its chat model, a media pick, a connection opened), and Escape closes it
// only from inside it and never from the provider menu. The panel's key field, its save and its focus rules are
// the shared ModelPanel suite's: a key field needs connection types, which the shell's store reads from a server.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { elementsUnder, installFakeDom, propsOf, type FakeElement, type FakeNode } from '../../../../../packages/shell/src/util/testDom';
import type { AgentStartModel } from 'shared/modules/agent/host';
import { testMediaSettings, type TestMediaSettings } from 'shared/modules/agent/mediaSettings.testkit';
import type { MediaOffer, OfferConnection, ProviderOffer } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

const load = createRequire(__filename);
const { CONNECT_TITLE, ConnectChip, ConnectTray, chipText } = load('./ConnectModelCard') as typeof import('./ConnectModelCard');
// step: the test document goes in after the federation runtime has loaded, and before react-dom/client
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');

// =============================================================================
// FIXTURES
// =============================================================================

/** A provider as the model menu reads it, its type's standard name its title, with the connection that name finds. */
const offer = (id: string, title: string, connection: OfferConnection | null = null): ProviderOffer => ({
	id,
	service: `rocketride.llm_${id}`,
	title,
	credentialType: id,
	models: { kind: 'listed', offers: [{ model: 'm', title: 'M' }], retired: [], default: 'm' },
	connectionName: title,
	connection,
	connectionText: connection ? `${connection.name} · ${connection.whose}${connection.ready ? '' : ' (disabled)'}` : `No ${title} connection`,
	typeLabel: title,
});
const ANTHROPIC = offer('anthropic', 'Anthropic');
const OPENAI_OFF = offer('openai', 'OpenAI', { id: 'c-openai', name: 'OpenAI', whose: 'your team’s', ready: false });
const GEMINI = offer('gemini', 'Gemini', { id: 'c-gemini', name: 'Gemini', whose: 'yours', ready: true });

/** An image node that takes no connection. */
const LOCAL_IMAGES: MediaOffer = { service: 'rocketride.image_generate_local', kind: 'image', title: 'RocketRide Images', models: { kind: 'listed', offers: [{ model: 'sdxl', title: 'SDXL' }, { model: 'sdxl-turbo', title: 'SDXL Turbo' }], retired: [], default: 'sdxl' }, connection: null, connectionText: 'No connection needed: the engine runs the model' };

/** What the tray asked of the conversation, in order. */
const calls: unknown[][] = [];
/** The provider the conversation's turn would ask; a test sets it. */
let asked: string | undefined;
const MODEL: AgentStartModel = {
	pick: () => (asked ? { provider: asked, model: 'm' } : undefined),
	set: (choice) => void calls.push(['set', choice]),
	openConnection: (type, name, service) => void calls.push(['open', type, name, service]),
};

const html = (setup: ModelSetup): string => renderToStaticMarkup(<ConnectTray setup={setup} model={MODEL} mediaStore={testMediaSettings()} disabled={false} onConnected={() => undefined} onMediaPicked={() => undefined} />);
const KEY_FIELD = /<input[^>]*type="password"[^>]*>/;

// =============================================================================
// THE CHIP
// =============================================================================

test('while no model can answer, the chip says what the tray opens on: a provider that can answer, a connection its name finds that cannot, else Connect a model', () => {
	const setup: ModelSetup = { providers: [ANTHROPIC, OPENAI_OFF, GEMINI], ready: [GEMINI], unread: [], media: [] };
	assert.equal(chipText(setup, false, undefined), 'Use Gemini', 'nothing asked: the first provider that can answer');
	assert.equal(chipText(setup, false, { provider: 'openai', model: 'm' }), 'Open the OpenAI connection…', 'the provider the first turn would ask leads');
	assert.equal(chipText({ providers: [ANTHROPIC], ready: [], unread: [], media: [] }, false, undefined), CONNECT_TITLE);
	assert.equal(chipText(setup, true, undefined), 'Connecting...');
});

test("once the first turn's model can answer, the chip names it as its node does, a retired one marked so", () => {
	const aging: ProviderOffer = { ...GEMINI, models: { kind: 'listed', offers: [{ model: 'g-2', title: 'Gemini Two' }], retired: [{ model: 'g-1', title: 'Gemini One' }], default: 'g-2' } };
	const setup: ModelSetup = { providers: [ANTHROPIC, aging], ready: [aging], unread: [], media: [] };
	assert.equal(chipText(setup, false, { provider: 'gemini', model: 'g-2' }), 'Gemini Two');
	assert.equal(chipText(setup, false, { provider: 'gemini', model: 'g-1' }), 'Gemini One (deprecated)');
	assert.equal(chipText(setup, true, { provider: 'gemini', model: 'g-2' }), 'Connecting...', 'a key being saved says so first');
});

test('the chip is one shell button in both states: brand-outlined while it is the step left, plain once the model can answer, the tour anchor on it in both and marked ready in the second', () => {
	const chip = (ready: boolean): string => renderToStaticMarkup(<ConnectChip text="x" open={false} trayId="t" ready={ready} busy={false} disabled={false} onToggle={() => undefined} />);
	const step = chip(false);
	const plain = chip(true);
	for (const markup of [step, plain]) assert.match(markup, /data-rr-tour="builder-connect"/);
	assert.match(step, /border-color:var\(--rr-brand\)/, 'the shell secondary look');
	assert.doesNotMatch(step, /data-rr-model-ready/);
	assert.match(plain, /border-color:var\(--rr-border\)/, 'the shell ghost look');
	assert.match(plain, /data-rr-model-ready=""/, "so the tour's connect stop leaves it out");
});

// =============================================================================
// THE TRAY'S FIRST MARKUP
// =============================================================================

test('the tray draws the model panel: the four pills, the labelled provider menu and the link to Settings, and nowhere says a connection must be chosen for the agent or asks for an admin', () => {
	asked = 'openai';
	const tray = html({ providers: [ANTHROPIC, OPENAI_OFF], ready: [], unread: [], media: [] });
	for (const pill of ['Coding', 'Image', 'Audio', 'Video']) assert.ok(tray.includes(`>${pill}<`), pill);
	assert.match(tray, /<button[^>]*aria-haspopup="listbox"[^>]*aria-label="Provider"/, 'the provider menu is labelled');
	assert.ok(tray.includes('Manage connections in Settings'));
	assert.doesNotMatch(tray, /chosen|admin|Use your|Use workspace|does not use yet/i);
	assert.ok(tray.includes('OpenAI · your team’s (disabled)'), "the found connection's line, with why it cannot serve");
});

test('a provider whose name finds a connection never gets a key field for a second one, and one that needs more than a key offers its connection screen', () => {
	asked = 'openai';
	const found = html({ providers: [OPENAI_OFF], ready: [], unread: [], media: [] });
	assert.doesNotMatch(found, KEY_FIELD);
	assert.ok(found.includes('Open connection…'));
	assert.ok(found.includes('OpenAI cannot run: OpenAI · your team’s (disabled). Open its connection to fix it.'), 'the status line says which');
	asked = 'bedrock';
	const more = html({ providers: [offer('bedrock', 'Bedrock')], ready: [], unread: [], media: [] });
	assert.doesNotMatch(more, KEY_FIELD);
	assert.ok(more.includes('Add connection…'));
	assert.ok(more.includes('Bedrock needs more than an API key, such as a region or a sign-in. Add its connection.'));
	assert.doesNotMatch(more, /Set up in Agent Connections/);
});

// =============================================================================
// MOUNTED
// =============================================================================

/** The first element under `node` with the tag whose text starts with `text`; the test fails when there is none. */
const find = (node: FakeNode, tag: string, text = ''): FakeElement => {
	const found = elementsUnder(node).find((e) => e.tagName === tag && e.textContent.startsWith(text));
	assert.ok(found, `a ${tag} reading "${text}"`);
	return found;
};

const act = (fn: () => unknown): Promise<void> => React.act(async () => void (await fn()));
/** Presses an element and lets the step it starts end. */
const press = async (el: FakeElement): Promise<void> => {
	await act(() => propsOf(el).onClick?.({ currentTarget: el, target: el, preventDefault() {}, stopPropagation() {} }));
	await act(() => new Promise((resolve) => setImmediate(resolve)));
};

/** A menu's trigger (the shell's SelectMenu), found by its accessible name; the test fails when it is not drawn. */
const menu = (node: FakeNode, name: string): FakeElement => {
	const found = elementsUnder(node).find((e) => e.tagName === 'BUTTON' && e.getAttribute('aria-haspopup') === 'listbox' && e.getAttribute('aria-label') === name);
	assert.ok(found, `the ${name} menu is drawn`);
	return found;
};
/** What a menu's trigger shows: the chosen row's label, or its placeholder. */
const shownBy = (node: FakeNode, name: string): string => menu(node, name).textContent;
/** The list a menu's trigger has open; it is drawn at the end of the page, outside the tray. The test fails when it is not open. */
const listOf = (trigger: FakeElement): FakeElement => {
	const id = trigger.getAttribute('aria-controls');
	assert.ok(id && trigger.getAttribute('aria-expanded') === 'true', 'the menu is open');
	const list = doc.getElementById(id);
	assert.ok(list && list.getAttribute('role') === 'listbox', 'its list is drawn');
	return list;
};
/** Opens a menu as a press on its trigger does, and lets its list take the focus (a frame after it opens). */
const openMenu = async (node: FakeNode, name: string): Promise<FakeElement> => {
	const trigger = menu(node, name);
	await press(trigger);
	await act(page.frame);
	return listOf(trigger);
};
/** Opens a menu and presses the row that reads `label`; the test fails when there is no such row. */
const chooseIn = async (node: FakeNode, name: string, label: string): Promise<void> => {
	const row = elementsUnder(await openMenu(node, name)).find((e) => e.getAttribute('role') === 'option' && e.textContent === label);
	assert.ok(row, `the ${name} menu has a row "${label}"`);
	const body = elementsUnder(row).find((e) => e.getAttribute('role') === 'button');
	assert.ok(body, `the row "${label}" can be chosen`);
	await press(body);
};

/** Mounts the tray for `setup`, runs the test, and tears down; it records what the tray told the start screen. */
async function withTray(setup: ModelSetup, run: (t: { root: FakeElement; connected: string[]; mediaPicked: () => number; closed: () => number; store: TestMediaSettings }) => Promise<void>): Promise<void> {
	const container = doc.body.appendChild(doc.createElement('div'));
	// the test document's element is what react-dom renders into here: the one boundary where it stands for a DOM element
	const root = createRoot(container as unknown as HTMLElement);
	const connected: string[] = [];
	const store = testMediaSettings();
	let media = 0;
	let closes = 0;
	calls.length = 0;
	try {
		await act(() => root.render(<ConnectTray setup={setup} model={MODEL} mediaStore={store} disabled={false} onConnected={(p) => connected.push(p)} onMediaPicked={() => void (media += 1)} onClose={() => void (closes += 1)} />));
		await run({ root: container, connected, mediaPicked: () => media, closed: () => closes, store });
	} finally {
		await act(() => root.unmount());
		container.parentNode?.removeChild(container);
		doc.focused = null;
		asked = undefined;
	}
}

test("a model of a provider that can answer is picked through the conversation, and the start screen hears which provider is connected", async () => {
	asked = undefined;
	await withTray({ providers: [ANTHROPIC, GEMINI], ready: [GEMINI], unread: [], media: [] }, async ({ root, connected }) => {
		assert.equal(shownBy(root, 'Gemini model'), 'Choose a model', 'the model menu asks for a model: nothing is picked by itself');
		assert.deepEqual(calls, []);
		await chooseIn(root, 'Gemini model', 'M');
		assert.deepEqual(calls, [['set', { provider: 'gemini', model: 'm' }]]);
		assert.deepEqual(connected, ['Gemini']);
	});
});

test("a media pick in the tray is written as the person's setting, not the conversation's, and the start screen reads again", async () => {
	await withTray({ providers: [ANTHROPIC], ready: [], unread: [], media: [LOCAL_IMAGES] }, async ({ root, connected, mediaPicked, store }) => {
		await press(find(root, 'BUTTON', 'Image'));
		assert.equal(shownBy(root, 'Image node'), 'Disabled', 'with nothing set, Disabled: nothing is picked for the person');
		await chooseIn(root, 'Image node', LOCAL_IMAGES.title);
		assert.equal(shownBy(root, `${LOCAL_IMAGES.title} model`), 'Choose a model', 'the node asks for a model');
		await chooseIn(root, `${LOCAL_IMAGES.title} model`, 'SDXL Turbo');
		assert.deepEqual(store.writes, [['image', { service: LOCAL_IMAGES.service, model: 'sdxl-turbo' }]]);
		assert.deepEqual(calls, [], 'nothing is set on the conversation');
		assert.equal(mediaPicked(), 1);
		assert.deepEqual(connected, [], 'the chat model is still to connect');
	});
});

test("the found connection opens on the connection screen, on the provider's chat node, and sets no model", async () => {
	asked = 'openai';
	await withTray({ providers: [OPENAI_OFF], ready: [], unread: [], media: [] }, async ({ root }) => {
		await press(find(root, 'BUTTON', 'Open connection…'));
		assert.deepEqual(calls, [['open', 'openai', 'OpenAI', 'rocketride.llm_openai']]);
	});
});

test('Escape closes the tray from inside it, never from the provider menu, nor from an element outside it', async () => {
	asked = 'openai';
	await withTray({ providers: [OPENAI_OFF], ready: [], unread: [], media: [] }, async ({ root, closed }) => {
		const tray = find(root, 'SECTION');
		/**
		 * Escape on `target` as the page delivers it: React's handlers first (they reach the tray through a portal
		 * too), then, unless one stopped it, the document's, where an open menu's list listens.
		 */
		const escape = async (target: FakeElement): Promise<void> => {
			let stopped = false;
			await act(() => propsOf(tray).onKeyDown?.({ key: 'Escape', target, currentTarget: tray, defaultPrevented: false, preventDefault() {}, stopPropagation: () => void (stopped = true) }));
			const event = { type: 'keydown', key: 'Escape', target, stopPropagation: () => void (stopped = true) };
			if (!stopped) await act(() => doc.dispatchEvent(event));
		};
		const provider = menu(root, 'Provider');
		const list = await openMenu(root, 'Provider');
		assert.ok(doc.activeElement === list, "the key goes to the menu's list");
		await escape(doc.activeElement);
		assert.equal(provider.getAttribute('aria-expanded'), 'false', 'Escape on the provider menu dismisses its own list');
		assert.equal(doc.getElementById(list.id), null, 'the list is gone');
		assert.ok(doc.activeElement === provider, 'the focus is back on the menu');
		assert.equal(closed(), 0, 'and the tray stays open');
		await escape(doc.body);
		assert.equal(closed(), 0, 'a key from a popup drawn elsewhere');
		await escape(find(root, 'BUTTON', 'Open connection…'));
		assert.equal(closed(), 1);
	});
});
