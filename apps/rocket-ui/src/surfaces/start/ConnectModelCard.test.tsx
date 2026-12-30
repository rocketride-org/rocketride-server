// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The model chip and tray on named connections: the chip says what the tray opens on (a provider that can
// answer, a connection its name finds that cannot), or names the model once one can answer; the tray draws the
// shared model panel in two panes (the kinds, their providers, what a provider needs) and, mounted on the shared test
// document over the real shell, a pick
// there goes through the conversation (its chat model, a media pick, a connection opened), and Escape closes it
// only from inside it. The panel's key field, its save and its focus rules are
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
const { CONNECT_TITLE, ConnectChip, ConnectTray, chipText, keyOwner } = load('./ConnectModelCard') as typeof import('./ConnectModelCard');
// step: the test document goes in after the federation runtime has loaded, and before react-dom/client
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
const { BuilderStart } = load('./BuilderStart') as typeof import('./BuilderStart');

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
const LOCAL_IMAGES: MediaOffer = { service: 'rocketride.image_generate_local', kind: 'image', title: 'Built-in Images', models: { kind: 'listed', offers: [{ model: 'sdxl', title: 'SDXL' }, { model: 'sdxl-turbo', title: 'SDXL Turbo' }], retired: [], default: 'sdxl' }, connection: null, connectionText: 'No connection needed: the engine runs the model' };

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

test('the tray draws the model panel: the four kinds as tabs, the providers as rows and the link to Settings, and nowhere says a connection must be chosen for the agent or asks for an admin', () => {
	asked = 'openai';
	const tray = html({ providers: [ANTHROPIC, OPENAI_OFF], ready: [], unread: [], media: [] });
	for (const kind of ['Coding', 'Image', 'Audio', 'Video']) assert.match(tray, new RegExp(`<button[^>]*role="tab"[^>]*>.*?${kind}<`), kind);
	assert.match(tray, /<button[^>]*aria-expanded="true"[^>]*>(?:(?!<\/button>).)*>OpenAI</, "the asked model's provider is open");
	assert.ok(tray.includes('Manage connections'));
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

/** The elements that show with `role`, in order: none in a part that is folding away. */
const roled = (node: FakeNode, role: string): FakeElement[] => elementsUnder(node).filter((e) => e.getAttribute('role') === role && !e.closest('[inert]'));
/** A provider's row, found by its title; the test fails when it is not listed. */
const provider = (node: FakeNode, title: string): FakeElement => {
	const found = elementsUnder(node).find((e) => e.tagName === 'BUTTON' && e.getAttribute('aria-expanded') !== null && e.textContent.startsWith(title));
	assert.ok(found, `${title} is listed`);
	return found;
};
/** The open provider's models, and the one checked. */
const models = (node: FakeNode): string[] => roled(node, 'radio').map((e) => e.textContent);
const checked = (node: FakeNode): string | undefined => roled(node, 'radio').find((e) => e.getAttribute('aria-checked') === 'true')?.textContent;
/** Presses the model that reads `label`; the test fails when it is not listed. */
const chooseModel = async (node: FakeNode, label: string): Promise<void> => {
	const row = roled(node, 'radio').find((e) => e.textContent === label);
	assert.ok(row, `a model "${label}"`);
	await press(row);
};
/** The tab of a kind. */
const tab = (node: FakeNode, label: string): FakeElement => {
	const found = roled(node, 'tab').find((e) => e.textContent.startsWith(label));
	assert.ok(found, `the ${label} kind`);
	return found;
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
		assert.ok(tab(root, 'Coding').textContent.endsWith('Choose a model'), 'the kind asks for a model');
		assert.deepEqual([models(root), checked(root)], [['M'], undefined], "the first provider that can answer is open: nothing is picked by itself");
		assert.deepEqual(calls, []);
		await chooseModel(root, 'M');
		assert.deepEqual(calls, [['set', { provider: 'gemini', model: 'm' }]]);
		assert.deepEqual(connected, ['Gemini']);
	});
});

test("a media pick in the tray is written as the person's setting, not the conversation's, and the start screen reads again", async () => {
	await withTray({ providers: [ANTHROPIC], ready: [], unread: [], media: [LOCAL_IMAGES] }, async ({ root, connected, mediaPicked, store }) => {
		await press(tab(root, 'Image'));
		assert.equal(find(root, 'BUTTON', 'No images').getAttribute('aria-pressed'), 'true', 'with nothing set, off: nothing is picked for the person');
		await press(provider(root, LOCAL_IMAGES.title));
		assert.equal(checked(root), 'SDXL', 'choosing the node keeps it at once, on its default model');
		assert.deepEqual(store.writes, [['image', { service: LOCAL_IMAGES.service, model: 'sdxl' }]]);
		assert.equal(mediaPicked(), 1);
		await chooseModel(root, 'SDXL Turbo');
		assert.deepEqual(store.writes[1], ['image', { service: LOCAL_IMAGES.service, model: 'sdxl-turbo' }]);
		assert.deepEqual(calls, [], 'nothing is set on the conversation');
		assert.equal(mediaPicked(), 2);
		assert.deepEqual(connected, [], 'the chat model is still to connect');
		assert.ok(tab(root, 'Image').getAttribute('data-saved') !== null && tab(root, 'Coding').getAttribute('data-saved') === null, 'the kind, and only it, says its choice was saved');
		assert.equal(roled(root, 'status')[0].textContent, 'Saved. Image: SDXL Turbo.');
		await press(find(root, 'BUTTON', 'No images'));
		assert.deepEqual(store.writes[2], ['image', undefined], 'the first row turns the kind off');
	});
});

test("the found connection opens on the connection screen, on the provider's chat node, and sets no model", async () => {
	asked = 'openai';
	await withTray({ providers: [OPENAI_OFF], ready: [], unread: [], media: [] }, async ({ root }) => {
		await press(find(root, 'BUTTON', 'Open connection…'));
		assert.deepEqual(calls, [['open', 'openai', 'OpenAI', 'rocketride.llm_openai']]);
	});
});

test('the tray offers the four Builder providers in their order, under the provider names in every kind; another provider only while it is the one in use', async () => {
	const all = ['mistral:Mistral', 'deepseek:Deepseek', 'gemini:Gemini', 'openai:OpenAI', 'anthropic:Anthropic'].map((pair) => offer(pair.split(':')[0], pair.split(':')[1], GEMINI.connection));
	const node = (kind: MediaOffer['kind'], service: string, title: string): MediaOffer => ({ ...LOCAL_IMAGES, kind, service: `rocketride.${service}`, title });
	const media = [LOCAL_IMAGES, node('image', 'image_generate_gemini', 'Gemini Images'), node('image', 'image_generate_openai', 'OpenAI Images'), node('audio', 'audio_generate_gemini', 'Gemini Speech'), node('video', 'video_generate_gemini', 'Gemini Video')];
	const listed = (root: FakeNode): string[] => elementsUnder(root).filter((e) => e.getAttribute('class') === 'rr-panes-title rr-panes-cut' && e.parentNode?.getAttribute?.('aria-expanded') !== null && !e.closest('[inert]')).map((e) => e.textContent);
	const four = ['Anthropic', 'OpenAI', 'Gemini', 'DeepSeek'];
	asked = 'gemini';
	await withTray({ providers: all, ready: all, unread: [], media }, async ({ root }) => {
		assert.deepEqual(listed(root), four);
		await press(tab(root, 'Image'));
		assert.deepEqual(listed(root), ['Built-in Images', 'Gemini', 'OpenAI']);
		await press(tab(root, 'Audio'));
		assert.deepEqual(listed(root), ['Gemini']);
		await press(tab(root, 'Video'));
		assert.deepEqual(listed(root), ['Gemini']);
	});
	asked = 'mistral';
	await withTray({ providers: all, ready: all, unread: [], media }, async ({ root }) => {
		assert.deepEqual(listed(root), [...four, 'Mistral']);
		assert.equal(checked(root), 'M', 'its model stays the one in use');
	});
});

test('the ideas under the prompt box stay while the person types', async () => {
	const container = doc.body.appendChild(doc.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	try {
		await act(() => root.render(<BuilderStart sessionId="s" disabled={false} onSend={() => undefined} model={MODEL} />));
		const shown = (): number => elementsUnder(container).filter((e) => e.tagName === 'LI' && e.getAttribute('data-hidden') === null).length;
		// the ideas show once the workspace's apps are read
		for (let i = 0; i < 50 && shown() === 0; i++) await act(() => new Promise((resolve) => setImmediate(resolve)));
		const before = shown();
		assert.ok(before > 0, 'the apps are read');
		await act(() => propsOf(find(container, 'TEXTAREA')).onChange?.({ target: { value: 'My own app' } }));
		assert.equal(shown(), before);
	} finally {
		await act(() => root.unmount());
		container.parentNode?.removeChild(container);
	}
});

test('Escape closes the tray from inside it, never from an element outside it', async () => {
	asked = 'openai';
	await withTray({ providers: [OPENAI_OFF], ready: [], unread: [], media: [] }, async ({ root, closed }) => {
		const tray = find(root, 'SECTION');
		/** Escape on `target` as React hands it to the tray (from a portal too). */
		const escape = (target: FakeElement): Promise<void> => act(() => propsOf(tray).onKeyDown?.({ key: 'Escape', target, currentTarget: tray, defaultPrevented: false, preventDefault() {}, stopPropagation() {} }));
		await escape(doc.body);
		assert.equal(closed(), 0, 'a key from a popup drawn elsewhere');
		await escape(find(root, 'BUTTON', 'Open connection…'));
		assert.equal(closed(), 1);
	});
});

test('pressing another provider that can answer shows its models and picks nothing; pressing it again closes it', async () => {
	asked = 'gemini';
	const other = offer('openai', 'OpenAI', { id: 'c-openai', name: 'OpenAI', whose: 'yours', ready: true });
	await withTray({ providers: [GEMINI, other], ready: [GEMINI, other], unread: [], media: [] }, async ({ root }) => {
		assert.equal(checked(root), 'M');
		await press(provider(root, 'OpenAI'));
		assert.equal(provider(root, 'Gemini').getAttribute('aria-expanded'), 'false', 'one is open at a time');
		assert.deepEqual([models(root), checked(root), calls], [['M'], undefined, []]);
		await press(provider(root, 'OpenAI'));
		assert.equal(provider(root, 'OpenAI').getAttribute('aria-expanded'), 'false');
	});
});

// =============================================================================
// WHOSE KEY WAS PASTED
// =============================================================================

test("a pasted key of one provider's own shape is that provider's for sure; a plain sk- key is a guess, and only where the picked provider's keys look different", () => {
	const openai = offer('openai', 'OpenAI');
	const deepseek = offer('deepseek', 'DeepSeek');
	const gemini: ProviderOffer = { ...offer('gemini', 'Gemini'), credentialType: 'google', credentialModes: ['apiKey'] };
	const providers = [ANTHROPIC, openai, deepseek, gemini];
	const plain = `sk-${'a'.repeat(32)}`;
	const own = `sk-ant-${'a'.repeat(32)}`;
	assert.equal(keyOwner(providers, deepseek, plain), undefined, 'other providers copy the plain shape: it says nothing here');
	assert.deepEqual(keyOwner(providers, deepseek, own), { provider: ANTHROPIC, sure: true });
	assert.deepEqual(keyOwner(providers, ANTHROPIC, plain), { provider: openai, sure: false });
	assert.equal(keyOwner(providers, ANTHROPIC, own), undefined, "the picked provider's own key");
	assert.deepEqual(keyOwner(providers, ANTHROPIC, `AIza${'a'.repeat(35)}`), { provider: gemini, sure: true }, 'a Google API key, by its connection type');
});
