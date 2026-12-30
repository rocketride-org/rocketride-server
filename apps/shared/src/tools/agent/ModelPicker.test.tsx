// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * node:test suite for the conversation's model button and its tray
 * (useModelPicker): it reads the chat providers and the media nodes on mount
 * and on each open, the newest read winning; it warns when a kind's current
 * choice cannot run; its tray holds the model panel, and a pick there of any
 * kind (from the model menu or a typed name) sets it, closes the tray and tells
 * the conversation, which gives the message box the focus; opening a
 * connection closes it too, a key being saved keeps it, and a turn starting
 * closes it. The agent's ask opens it on the kind's pill; only a model chosen
 * for the kind, or Disabled, answers the ask; closing it answers nothing. The
 * button and the tray are mounted side by side, as the composer draws them,
 * with react-dom/client into the shell's test document
 * (packages/shell/src/util/testDom) over the shell test stub. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

import { elementsUnder, installFakeDom, propsOf, type FakeElement } from '../../../../../packages/shell/src/util/testDom';
import { testMediaSettings } from '../../modules/agent/mediaSettings.testkit';
import { modelAmong, type MediaOffer, type ModelChoice, type ProviderOffer } from '../../modules/agent/model';
import type { ModelPickerProps, ModelPickerSession } from './ModelPicker';

const load = createRequire(__filename);

// step: the person's connections and the types, from one store: one answer for every render, as the shell's
// store keeps it (a new list is a change, read again); Anthropic takes a key alone
const shell = load('shell') as Record<string, unknown>;
const CONNECTIONS = { status: 'ready', connections: [], types: [{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', fields: [] }] };
shell.useConnections = () => CONNECTIONS;
shell.keyFieldOf = () => 'apikey';
/** What a key save answers; a test holds it open. */
let saveAnswer: () => Promise<void> = async () => undefined;
shell.addKeyConnection = () => saveAnswer();

// step: the button loads only after the test values above are in place
const { useModelPicker } = load('./ModelPicker') as typeof import('./ModelPicker');

/** The button and its tray side by side, as the composer draws them (the bar's end, the box's tray). */
const Composer: React.FC<ModelPickerProps> = (props) => {
	const { button, tray } = useModelPicker(props);
	return (
		<>
			{button}
			{tray}
		</>
	);
};

// step: the test document goes in after the button's modules have loaded, and before react-dom/client
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');

// =============================================================================
// FIXTURES
// =============================================================================

/** The person's own OpenAI connection, which can serve. */
const OPENAI: ProviderOffer = {
	id: 'openai',
	service: 'rocketride.llm_openai',
	title: 'OpenAI',
	credentialType: 'openai',
	models: { kind: 'listed', offers: [{ model: 'gpt-a', title: 'GPT A' }, { model: 'gpt-b', title: 'GPT B' }], retired: [], default: 'gpt-a' },
	connectionName: 'OpenAI',
	connection: { id: 'c1', name: 'OpenAI', whose: 'yours', ready: true },
	connectionText: 'OpenAI · yours',
	typeLabel: 'OpenAI',
};

/** No Anthropic connection: a key alone connects it. */
const ANTHROPIC: ProviderOffer = { ...OPENAI, id: 'anthropic', service: 'rocketride.llm_anthropic', title: 'Anthropic', credentialType: 'anthropic', models: { kind: 'listed', offers: [{ model: 'claude-x', title: 'Claude X' }], retired: [], default: 'claude-x' }, connectionName: 'Anthropic', connection: null, connectionText: 'No Anthropic connection', typeLabel: 'Anthropic' };

/** A connection its name finds, disabled. */
const MISTRAL: ProviderOffer = { ...OPENAI, id: 'mistral', service: 'rocketride.llm_mistral', title: 'Mistral', credentialType: 'mistral', connectionName: 'Mistral', connection: { id: 'c2', name: 'Mistral', whose: 'yours', ready: false }, connectionText: 'Mistral · yours (disabled)', typeLabel: 'Mistral' };

/** A server of the person's own that takes any model name (J30: the OpenAI-compatible test server at 127.0.0.1:5599). */
const TYPED: ProviderOffer = {
	id: 'openai_compatible',
	service: 'rocketride.llm_openai_api',
	title: 'OpenAI-Compatible API',
	credentialType: 'openai_compatible',
	models: { kind: 'typed' },
	connectionName: 'OpenAI-compatible server',
	connection: { id: 'c3', name: 'OpenAI-compatible server', whose: 'yours', ready: true },
	connectionText: 'OpenAI-compatible server · yours',
	typeLabel: 'OpenAI-Compatible API',
};

/** An image node that takes no connection. */
const LOCAL_IMAGES: MediaOffer = { service: 'rocketride.image_generate_local', kind: 'image', title: 'RocketRide Images', models: { kind: 'listed', offers: [{ model: 'sdxl', title: 'SDXL' }, { model: 'sdxl-turbo', title: 'SDXL Turbo' }], retired: [], default: 'sdxl' }, connection: null, connectionText: 'No connection needed: the engine runs the model' };

/** An audio node whose connection is not there. */
const SPEECH: MediaOffer = { service: 'rocketride.audio_generate_gemini', kind: 'audio', title: 'Gemini Speech', credentialType: 'google', models: { kind: 'listed', offers: [{ model: 'speech-1', title: 'Speech 1' }], retired: [], default: 'speech-1' }, connectionName: 'Google', connection: null, connectionText: 'No Google connection' };

/**
 * A conversation's chat model, as the session holds it: its own (none until a pick, unless given) by the turn's
 * rule (modelAmong). The media models are the person's settings, apart (testMediaSettings).
 *
 * @param own - The conversation's own model.
 * @returns The session and the picks it saw.
 */
function testSession(own?: ModelChoice): { session: ModelPickerSession; picks: unknown[][] } {
	const picks: unknown[][] = [];
	const listeners = new Set<() => void>();
	let model = own;
	const changed = (): void => listeners.forEach((listener) => listener());
	const session: ModelPickerSession = {
		get model() {
			return model;
		},
		modelAmong: (providers, ready) => modelAmong(providers, [model, undefined], ready) ?? model,
		setModel: (next) => {
			model = next;
			picks.push(['model', next]);
			changed();
		},
		subscribe: (listener) => {
			listeners.add(listener);
			return () => {
				listeners.delete(listener);
			};
		},
	};
	return { session, picks };
}

// =============================================================================
// MOUNTING
// =============================================================================

const act = (fn: () => unknown): Promise<void> => React.act(async () => void (await fn()));

/** Lets the reads and steps a press started land. */
const settle = (): Promise<void> => act(() => new Promise((resolve) => setImmediate(resolve)));

/**
 * Mounts the button over `props`, runs the test, and always unmounts, so one failure stays one red test.
 *
 * @param props - What differs from the defaults (OpenAI and the typed provider, the two media nodes).
 * @param run - The test, with the container, how many times the conversation was told of a pick, the
 * connections opened, and a render over changed props (a turn starting, a new ask).
 */
async function withButton(props: Partial<ModelPickerProps> & Pick<ModelPickerProps, 'session'>, run: (at: { root: FakeElement; picked: () => number; opened: string[][]; rerender: (next: Partial<ModelPickerProps>) => Promise<void> }) => Promise<void>): Promise<void> {
	const container = doc.body.appendChild(doc.createElement('div'));
	// the test document's element is what react-dom renders into here: the one boundary where it stands for a DOM element
	const root = createRoot(container as unknown as HTMLElement);
	let picked = 0;
	const opened: string[][] = [];
	const all: ModelPickerProps = {
		mediaStore: testMediaSettings(),
		disabled: false,
		offers: async () => [OPENAI, TYPED],
		mediaOffers: async () => [LOCAL_IMAGES, SPEECH],
		refreshKey: 0,
		onOpenConnection: (type, name, service) => void opened.push([type, name, service]),
		onPicked: () => void (picked += 1),
		...props,
	};
	let shown = all;
	const rerender = async (next: Partial<ModelPickerProps>): Promise<void> => {
		shown = { ...shown, ...next };
		await act(() => root.render(<Composer {...shown} />));
		await settle();
	};
	try {
		await rerender({});
		await run({ root: container, picked: () => picked, opened, rerender });
	} finally {
		await act(() => root.unmount());
		container.parentNode?.removeChild(container);
		saveAnswer = async () => undefined;
	}
}

/** The model button: the first button, before the tray. */
const modelButton = (root: FakeElement): FakeElement => elementsUnder(root).find((e) => e.tagName === 'BUTTON')!;

/** The tray: the band named Models; undefined while it is closed. */
const trayOf = (root: FakeElement): FakeElement | undefined => elementsUnder(root).find((e) => e.tagName === 'SECTION' && e.getAttribute('aria-label') === 'Models');

/** The first element under `root` with the tag whose text starts with `text`. */
const find = (root: FakeElement, tag: string, text = ''): FakeElement | undefined => elementsUnder(root).find((e) => e.tagName === tag && e.textContent.startsWith(text));

/** Presses an element and lets what it started land. */
const press = async (el: FakeElement | undefined): Promise<void> => {
	assert.ok(el, 'the control is drawn');
	await act(() => propsOf(el).onClick?.({ preventDefault() {} }));
	await settle();
};

/**
 * Chooses a row of the panel's menu at `at` (the row's first menu, provider or node; its second, the model), as
 * a press on the row does.
 */
const chooseIn = async (root: FakeElement, at: 0 | 1, id: string): Promise<void> => {
	const menu = elementsUnder(root).filter((e) => e.getAttribute('data-select-menu') !== null)[at];
	assert.ok(menu, `the menu ${at} is drawn`);
	const row = elementsUnder(menu).find((e) => e.getAttribute('role') === 'option' && e.getAttribute('data-id') === id);
	assert.ok(row, `a row ${id}`);
	await act(() => propsOf(row).onClick?.({}));
	await settle();
};

/** Chooses an entry of the panel's provider or node menu. */
const chooseNode = (root: FakeElement, id: string): Promise<void> => chooseIn(root, 0, id);

/** Chooses a model in the panel's model menu. */
const chooseModel = (root: FakeElement, id: string): Promise<void> => chooseIn(root, 1, id);

/** Whether the tray is open. */
const isOpen = (root: FakeElement): boolean => trayOf(root) !== undefined;

/** Escape pressed on `target`, as the tray hears it. */
const escape = async (root: FakeElement, target: FakeElement): Promise<void> => {
	const tray = trayOf(root);
	assert.ok(tray, 'the tray is open');
	await act(() => propsOf(tray).onKeyDown?.({ key: 'Escape', target, currentTarget: tray, defaultPrevented: false, preventDefault() {}, stopPropagation() {} }));
	await settle();
};

/** Whether the button draws the warning mark (lucide's svg before the label). */
const warns = (root: FakeElement): boolean => elementsUnder(modelButton(root)).filter((e) => e.tagName === 'svg').length > 1;

// =============================================================================
// TESTS
// =============================================================================

test('the providers and the media nodes are read on mount and again on each open', async () => {
	let providerReads = 0;
	let mediaReads = 0;
	await withButton(
		{
			session: testSession().session,
			offers: async () => (providerReads++, [OPENAI]),
			mediaOffers: async () => (mediaReads++, [LOCAL_IMAGES]),
		},
		async ({ root }) => {
			assert.deepEqual([providerReads, mediaReads], [1, 1], 'read on mount');
			await press(modelButton(root));
			assert.deepEqual([providerReads, mediaReads], [2, 2], 'and on the open');
			assert.ok(isOpen(root));
		}
	);
});

test('only the newest read lands: a slow older read cannot bring back what a newer one replaced', async () => {
	const answers: Array<(offers: readonly ProviderOffer[]) => void> = [];
	await withButton(
		{
			session: testSession({ provider: 'mistral', model: 'gpt-a' }).session,
			offers: () => new Promise<readonly ProviderOffer[]>((resolve) => void answers.push(resolve)),
		},
		async ({ root }) => {
			await press(modelButton(root));
			assert.equal(answers.length, 2, 'the mount read and the open read are both waiting');
			// step: the open's read answers first: the connection was fixed; the mount's slow read still says disabled
			await act(() => answers[1]([{ ...MISTRAL, connection: { id: 'c2', name: 'Mistral', whose: 'yours', ready: true }, connectionText: 'Mistral · yours' }, OPENAI]));
			await act(() => answers[0]([MISTRAL, OPENAI]));
			await settle();
			assert.equal(warns(root), false, 'the old read does not bring the warning back');
		}
	);
});

test("the button warns, and says why, while the chat model's provider cannot serve it or a media setting's node cannot run; a kind turned off is no blocker; else it says what it is", async () => {
	await withButton({ session: testSession({ provider: 'mistral', model: 'gpt-a' }).session, offers: async () => [MISTRAL, OPENAI] }, async ({ root }) => {
		assert.equal(warns(root), true);
		assert.equal(modelButton(root).getAttribute('title'), `Mistral: ${MISTRAL.connectionText}`);
	});
	const speech = testMediaSettings({ audio: { service: SPEECH.service, model: 'speech-1' } });
	await withButton({ session: testSession().session, mediaStore: speech }, async ({ root }) => {
		assert.equal(warns(root), true);
		assert.equal(modelButton(root).getAttribute('title'), `Gemini Speech: ${SPEECH.connectionText}`);
		// step: the setting changes in another view: the button follows at once
		await act(() => speech.write('audio', undefined));
		assert.equal(warns(root), false, 'a kind turned off runs nothing, so nothing is in its way');
	});
	await withButton({ session: testSession().session }, async ({ root }) => {
		assert.equal(warns(root), false);
		assert.equal(modelButton(root).getAttribute('title'), 'The models this chat uses');
		assert.ok(modelButton(root).textContent.includes('GPT A'), "the button shows the chat model a turn would ask, by its node's title");
	});
});

test('a chat model chosen in the model menu is picked, closes the popup and hands the focus back to the conversation, once', async () => {
	const { session, picks } = testSession();
	await withButton({ session }, async ({ root, picked }) => {
		await press(modelButton(root));
		await chooseModel(root, 'gpt-b');
		assert.deepEqual(picks, [['model', { provider: 'openai', model: 'gpt-b' }]]);
		assert.equal(isOpen(root), false, 'the popup is closed');
		assert.equal(picked(), 1);
	});
});

test("in Builder mode the tray offers the Builder's providers and the one in use, under the providers' names; any other host's offers every one", async () => {
	const { setAgentHost } = load('../../modules/agent/host') as typeof import('../../modules/agent/host');
	const offers = async (): Promise<ProviderOffer[]> => [MISTRAL, OPENAI, ANTHROPIC, TYPED];
	const listed = async (root: FakeElement): Promise<Array<string | null>> => {
		await press(modelButton(root));
		const menu = elementsUnder(root).find((e) => e.getAttribute('data-select-menu') !== null);
		assert.ok(menu);
		return elementsUnder(menu).filter((e) => e.getAttribute('role') === 'option').map((e) => e.getAttribute('data-id'));
	};
	const speech = testMediaSettings({ audio: { service: SPEECH.service, model: 'speech-1' } });
	const host = (shown: boolean): void => setAgentHost({ startScreen: { shown: () => shown, subscribe: () => () => undefined, View: () => null } } as unknown as Parameters<typeof setAgentHost>[0]);
	try {
		host(true);
		await withButton({ session: testSession({ provider: 'openai', model: 'gpt-a' }).session, offers, mediaStore: speech }, async ({ root }) => {
			assert.deepEqual(await listed(root), ['anthropic', 'openai']);
			assert.equal(modelButton(root).getAttribute('title'), `Gemini: ${SPEECH.connectionText}`);
		});
		await withButton({ session: testSession({ provider: 'mistral', model: 'gpt-a' }).session, offers }, async ({ root }) => assert.deepEqual(await listed(root), ['anthropic', 'openai', 'mistral']));
		host(false);
		await withButton({ session: testSession({ provider: 'openai', model: 'gpt-a' }).session, offers }, async ({ root }) => assert.deepEqual(await listed(root), ['anthropic', 'openai', 'mistral', 'openai_compatible']));
	} finally {
		host(false);
	}
});

test('Use on a typed model name picks it, closes the popup and hands the focus back to the conversation', async () => {
	const { session, picks } = testSession();
	await withButton({ session, offers: async () => [TYPED] }, async ({ root, picked }) => {
		await press(modelButton(root));
		const name = elementsUnder(root).find((e) => e.tagName === 'INPUT' && e.getAttribute('aria-label') === 'Model name');
		assert.ok(name, 'the panel shows the model name field');
		await act(() => propsOf(name).onChange?.({ target: { value: 'mock-model' } }));
		await press(find(root, 'BUTTON', 'Use'));
		assert.deepEqual(picks, [['model', { provider: 'openai_compatible', model: 'mock-model' }]]);
		assert.equal(isOpen(root), false, 'the popup is closed');
		assert.equal(picked(), 1, 'the conversation is told once, so the message box takes the focus');
	});
});

test("a media pick, on its pill, writes the person's setting, closes the popup and hands the focus back too", async () => {
	const { session, picks } = testSession();
	const store = testMediaSettings();
	await withButton({ session, mediaStore: store }, async ({ root, picked }) => {
		await press(modelButton(root));
		await press(find(root, 'BUTTON', 'Image'));
		await chooseNode(root, LOCAL_IMAGES.service);
		await chooseModel(root, 'sdxl-turbo');
		assert.deepEqual(store.writes, [['image', { service: LOCAL_IMAGES.service, model: 'sdxl-turbo' }]]);
		assert.deepEqual(picks, [], 'the chat model is untouched');
		assert.equal(isOpen(root), false);
		assert.equal(picked(), 1);
	});
});

test("the agent's ask opens the popup by itself on that kind's pill, its question the line; a model chosen for the kind ends the ask chosen", async () => {
	const ended: boolean[] = [];
	const ask = { kind: 'image' as const, question: 'Rocket needs an image model to make this. Choose one, or leave Images off.' };
	const store = testMediaSettings();
	await withButton({ session: testSession().session, mediaStore: store, ask, onAskEnded: (chosen) => void ended.push(chosen) }, async ({ root, picked }) => {
		assert.equal(isOpen(root), true, 'the popup opened with no press');
		assert.equal(find(root, 'BUTTON', 'Image')?.getAttribute('aria-pressed'), 'true');
		assert.ok(root.textContent.includes(ask.question));
		await chooseNode(root, LOCAL_IMAGES.service);
		await chooseModel(root, 'sdxl');
		assert.deepEqual(ended, [true]);
		assert.equal(isOpen(root), false);
		assert.equal(picked(), 1);
	});
});

test("an ask's tray closed with the kind still off answers nothing, as one left for the connection screen does; Disabled chosen ends it declined", async () => {
	const ask = { kind: 'audio' as const, question: 'Rocket needs an audio model to make this. Choose one, or leave Audio off.' };
	const ended: boolean[] = [];
	await withButton({ session: testSession().session, ask, onAskEnded: (chosen) => void ended.push(chosen) }, async ({ root }) => {
		// step: the model button pressed again closes the tray; the request stays open for its card, so a stray close declines nothing
		await press(modelButton(root));
		assert.equal(isOpen(root), false);
		assert.deepEqual(ended, [], 'closing the tray answers nothing');
	});
	ended.length = 0;
	await withButton({ session: testSession().session, ask, onAskEnded: (chosen) => void ended.push(chosen) }, async ({ root }) => {
		await chooseNode(root, 'disabled');
		assert.deepEqual(ended, [false]);
	});
	ended.length = 0;
	await withButton({ session: testSession().session, ask, onAskEnded: (chosen) => void ended.push(chosen) }, async ({ root, opened }) => {
		await chooseNode(root, SPEECH.service);
		await press(find(root, 'BUTTON', 'Add connection…'));
		assert.deepEqual(opened, [['google', 'Google', SPEECH.service]]);
		assert.deepEqual(ended, [], 'the request stays open for its card');
		assert.equal(isOpen(root), false);
	});
});

test("Open… closes the popup for the connection screen, on the provider's chat node", async () => {
	await withButton({ session: testSession({ provider: 'mistral', model: 'gpt-a' }).session, offers: async () => [MISTRAL, OPENAI] }, async ({ root, opened }) => {
		await press(modelButton(root));
		await press(find(root, 'BUTTON', 'Open connection…'));
		assert.deepEqual(opened, [['mistral', 'Mistral', 'rocketride.llm_mistral']]);
		assert.equal(isOpen(root), false);
	});
});

test('the popup stays while a key is saved, so its answer is shown; once saved it closes and hands the focus back', async () => {
	let finish: () => void = () => undefined;
	saveAnswer = () => new Promise<void>((resolve) => (finish = resolve));
	const { session, picks } = testSession({ provider: 'anthropic', model: 'claude-x' });
	await withButton({ session, offers: async () => [ANTHROPIC, OPENAI] }, async ({ root, picked }) => {
		await press(modelButton(root));
		await act(() => propsOf(find(root, 'INPUT')!).onChange?.({ target: { value: 'sk-ant-1' } }));
		await press(find(root, 'BUTTON', 'Connect'));
		await press(modelButton(root));
		assert.equal(isOpen(root), true, 'a press on the button while the key is saved keeps the popup');
		await act(() => finish());
		await settle();
		assert.deepEqual(picks, [['model', { provider: 'anthropic', model: 'claude-x' }]], "the provider's default model is picked");
		assert.equal(isOpen(root), false);
		assert.equal(picked(), 1);
	});
});

test('a conversation whose own model is not offered now says which model it uses instead', async () => {
	await withButton({ session: testSession({ provider: 'gone', model: 'old-model' }).session }, async ({ root }) => {
		assert.equal(modelButton(root).getAttribute('title'), 'old-model is not offered now, so this chat uses GPT A.');
		await press(modelButton(root));
		assert.ok(root.textContent.includes('old-model is not offered now, so this chat uses GPT A.'));
	});
});
