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
 * node:test suite for the model panel (ModelPanel), the one panel the composer's
 * model button and the start screen's connect tray draw. Its four rows are the
 * same on every pill and in every state: the pills, the provider row (the menu
 * and what the provider needs: its model menu, the key field and Connect, Open
 * or Add connection, or nothing for a kind turned off), one status line saying
 * the state in one sentence, and the foot (the link to Settings, and the kinds
 * that cannot run). Coding is this chat's model; Image, Audio and Video are the
 * person's settings, shared by every view that reads the same store, each with
 * Disabled first in its node menu. The panel is mounted with react-dom/client
 * into the shell's test document (packages/shell/src/util/testDom) over the
 * shell test stub (scripts/stub-shell.cjs), and its controls' handlers are
 * called as a click or a typed value would. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

import type { IConnectionType } from 'shell';
import { elementsUnder, FakeElement, installFakeDom, propsOf } from '../../../../../packages/shell/src/util/testDom';
import { testMediaSettings, type TestMediaSettings } from '../../modules/agent/mediaSettings.testkit';
import type { MediaOffer, MediaSettings, ModelChoice, ProviderOffer } from '../../modules/agent/model';
import type { ModelKind, ModelPanelProps } from './ModelPanel';

const load = createRequire(__filename);

// =============================================================================
// THE SHELL, FOR THESE TESTS
// =============================================================================

/** The connection types the server serves: Anthropic and Google take a key alone, AWS needs more. */
const TYPES: IConnectionType[] = [
	{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', fields: [] },
	{ type: 'google', label: 'Google', standardName: 'Google', fields: [] },
	{ type: 'aws', label: 'AWS', standardName: 'AWS', fields: [] },
];

// step: the person's connections and the types, from one store: one answer for every render, as the shell's store keeps it
const shell = load('shell') as Record<string, unknown>;
const CONNECTIONS = { status: 'ready', connections: [], types: TYPES };
shell.useConnections = () => CONNECTIONS;
// step: the shell's rule, as these types answer it: a key alone for Anthropic and Google
shell.keyFieldOf = (type: IConnectionType) => (type.type === 'anthropic' || type.type === 'google' ? 'apikey' : null);
/** The keys saved as the person's connections: type, key and the modes asked. */
const saved: Array<[string, string, readonly string[] | undefined]> = [];
/** What a save answers; a test sets a refusal or a wait of its own. */
let saveAnswer: () => Promise<void> = async () => undefined;
shell.addKeyConnection = async (type: IConnectionType, key: string, modes?: readonly string[]) => {
	saved.push([type.type, key, modes]);
	await saveAnswer();
};
/** What the panel asked the shell's bus to open. */
const emitted: unknown[][] = [];
shell.ConnectionManager = { getInstance: () => ({ emit: (...args: unknown[]) => void emitted.push(args) }) };

// step: the panel loads only after the test values above are in place
const { ADVANCED_LINK, DISABLED_ENTRY, KEY_SAVED_TEXT, ModelPanel, mediaOffText, noMediaNodeText } = load('./ModelPanel') as typeof import('./ModelPanel');

// step: the test document goes in after the panel's modules have loaded, and before react-dom/client
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');

// =============================================================================
// FIXTURES
// =============================================================================

/** A chat provider as the model menu reads it, with the connection its name finds. */
const provider = (id: string, title: string, o: Partial<ProviderOffer> = {}): ProviderOffer => ({
	id,
	service: `rocketride.llm_${id}`,
	title,
	credentialType: id,
	models: { kind: 'listed', offers: [{ model: `${id}-1`, title: `${title} One` }, { model: `${id}-2`, title: `${title} Two` }], retired: [], default: `${id}-1` },
	connectionName: title,
	connection: null,
	connectionText: `No ${title} connection`,
	typeLabel: title,
	...o,
});

/** No connection; a key alone connects it. */
const ANTHROPIC = provider('anthropic', 'Anthropic');
/** The person's own connection, which can serve. */
const OPENAI = provider('openai', 'OpenAI', { connection: { id: 'c-openai', name: 'OpenAI', whose: 'yours', ready: true }, connectionText: 'OpenAI · yours' });
/** A connection its name finds, disabled. */
const GEMINI = provider('gemini', 'Gemini', { credentialType: 'google', credentialModes: ['apiKey'], connectionName: 'Google API key', connection: { id: 'c-google', name: 'Google API key', whose: 'your team’s', ready: false }, connectionText: 'Google API key · your team’s (disabled)', typeLabel: 'Google' });
/** No connection; it needs more than a key. */
const BEDROCK = provider('bedrock', 'Bedrock', { credentialType: 'aws', typeLabel: 'AWS' });
/** A server of the person's own that takes any model name, connected. */
const COMPATIBLE = provider('openai_compatible', 'OpenAI-Compatible API', { models: { kind: 'typed' }, connection: { id: 'c-own', name: 'My server', whose: 'yours', ready: true }, connectionText: 'My server · yours' });

/** The chat providers as readModelOffers serves them, by title. */
const PROVIDERS: readonly ProviderOffer[] = [ANTHROPIC, BEDROCK, GEMINI, COMPATIBLE, OPENAI];

/** An image node on the person's own OpenAI connection, which can serve. */
const OPENAI_IMAGES: MediaOffer = {
	service: 'rocketride.image_generate_openai',
	kind: 'image',
	title: 'OpenAI Images',
	credentialType: 'openai',
	models: { kind: 'listed', offers: [{ model: 'image-model-2', title: 'Image Model 2' }, { model: 'image-model-1', title: 'Image Model 1' }], retired: [], default: 'image-model-2' },
	connectionName: 'OpenAI',
	connection: { id: 'c-openai', name: 'OpenAI', whose: 'yours', ready: true },
	connectionText: 'OpenAI · yours',
};

/** An image node that takes no connection: the engine runs the model. */
const LOCAL_IMAGES: MediaOffer = {
	service: 'rocketride.image_generate_local',
	kind: 'image',
	title: 'RocketRide Images',
	models: { kind: 'listed', offers: [{ model: 'sdxl-base', title: 'SDXL Base' }], retired: [], default: 'sdxl-base' },
	connection: null,
	connectionText: 'No connection needed: the engine runs the model',
};

/** An audio node on a Google connection in its API key mode, which the person does not have: a key alone connects it. */
const GEMINI_SPEECH: MediaOffer = {
	service: 'rocketride.audio_generate_gemini',
	kind: 'audio',
	title: 'Gemini Speech',
	credentialType: 'google',
	credentialModes: ['apiKey'],
	models: { kind: 'listed', offers: [{ model: 'speech-1', title: 'Speech 1' }], retired: [], default: 'speech-1' },
	connectionName: 'Google API key',
	connection: null,
	connectionText: 'No Google connection',
};

/** The media nodes as readMediaOffers serves them, by title; no node makes video. */
const MEDIA: readonly MediaOffer[] = [GEMINI_SPEECH, OPENAI_IMAGES, LOCAL_IMAGES];

// =============================================================================
// MOUNTING
// =============================================================================

const act = (fn: () => unknown): Promise<void> => React.act(async () => void (await fn()));

/** The mounted panel: its root, what it said, and a way to draw it again with other props. */
interface Mounted {
	root: FakeElement;
	picked: Array<[ModelKind, string]>;
	models: ModelChoice[];
	opened: Array<[string, string, string]>;
	busy: boolean[];
	left: number;
	draw: (over?: Partial<ModelPanelProps>) => Promise<void>;
	unmount: () => Promise<void>;
}

/**
 * Mounts a panel over `props` (every provider and media node, no chat model, a media store of its own unless one
 * is given).
 *
 * @param props - What differs from the defaults.
 * @returns The mounted panel.
 */
async function mount(props: Partial<ModelPanelProps>): Promise<Mounted> {
	const container = doc.body.appendChild(doc.createElement('div'));
	// the test document's element is what react-dom renders into here: the one boundary where it stands for a DOM element
	const reactRoot = createRoot(container as unknown as HTMLElement);
	const mounted: Mounted = {
		root: container,
		picked: [],
		models: [],
		opened: [],
		busy: [],
		left: 0,
		draw: async () => undefined,
		unmount: async () => {
			await act(() => reactRoot.unmount());
			container.parentNode?.removeChild(container);
		},
	};
	let current: ModelPanelProps = {
		providers: PROVIDERS,
		media: MEDIA,
		model: undefined,
		setModel: (choice) => void mounted.models.push(choice),
		mediaStore: testMediaSettings(),
		disabled: false,
		onOpenConnection: (type, name, service) => void mounted.opened.push([type, name, service]),
		onPicked: (kind, title) => void mounted.picked.push([kind, title]),
		onBusy: (busy) => void mounted.busy.push(busy),
		onLeave: () => void (mounted.left += 1),
		...props,
	};
	mounted.draw = async (over = {}) => {
		current = { ...current, ...over };
		await act(() => reactRoot.render(<ModelPanel {...current} />));
	};
	await mounted.draw();
	return mounted;
}

/**
 * Mounts the panel over `props`, runs the test, and always unmounts, so one failure stays one red test.
 *
 * @param props - What differs from the defaults.
 * @param run - The test.
 */
async function withPanel(props: Partial<ModelPanelProps>, run: (panel: Mounted) => Promise<void>): Promise<void> {
	saved.length = 0;
	emitted.length = 0;
	const panel = await mount(props);
	try {
		await run(panel);
	} finally {
		await panel.unmount();
		doc.focused = null;
		saveAnswer = async () => undefined;
	}
}

/** The first element under `root` with the tag whose text starts with `text`. */
const find = (root: FakeElement, tag: string, text = ''): FakeElement | undefined => elementsUnder(root).find((e) => e.tagName === tag && e.textContent.startsWith(text));

/** Presses an element and lets the step it starts (an awaited save) end. */
const press = async (el: FakeElement | undefined): Promise<void> => {
	assert.ok(el, 'the control is drawn');
	await act(() => propsOf(el).onClick?.({ preventDefault() {} }));
	await act(() => new Promise((resolve) => setImmediate(resolve)));
};

/** Chooses a pill. */
const pill = (root: FakeElement, label: string): Promise<void> => press(find(root, 'BUTTON', label));

/**
 * One of the row's menus: the provider's (the first) or the model's (the second); the test fails when it is not drawn.
 *
 * @param root - Where to look.
 * @param at - 0 for the provider menu, 1 for the model menu.
 */
const menuAt = (root: FakeElement, at: 0 | 1): FakeElement => {
	const menu = menusOf(root)[at];
	assert.ok(menu, at === 0 ? 'the provider menu is drawn' : 'the model menu is drawn');
	return menu;
};

/** The row's menus: the shell's SelectMenu (the test stub draws its trigger and its rows). */
const menusOf = (root: FakeElement): FakeElement[] => elementsUnder(root).filter((e) => e.getAttribute('data-select-menu') !== null);

/** The rows of a menu. */
const rowsOfMenu = (menu: FakeElement): FakeElement[] => elementsUnder(menu).filter((e) => e.getAttribute('role') === 'option');

/** Chooses a row of a menu, as a press on it does; the test fails when the row is not there. */
const chooseIn = (menu: FakeElement, id: string): Promise<void> => {
	const row = rowsOfMenu(menu).find((e) => e.getAttribute('data-id') === id);
	assert.ok(row, `a row ${id}`);
	return act(() => propsOf(row).onClick?.({}));
};

/** Chooses an entry of the provider menu. */
const choose = (root: FakeElement, value: string): Promise<void> => chooseIn(menuAt(root, 0), value);

/** Chooses a model in the model menu. */
const chooseModel = (root: FakeElement, value: string): Promise<void> => chooseIn(menuAt(root, 1), value);

/** What a menu's trigger shows: the chosen row's label, or its placeholder. */
const shownBy = (root: FakeElement, at: 0 | 1): string => find(menuAt(root, at), 'BUTTON')?.textContent ?? '';

/** Whether a menu is off. */
const menuOff = (root: FakeElement, at: 0 | 1): boolean => find(menuAt(root, at), 'BUTTON')?.getAttribute('disabled') !== null;

/** Types into the key field. */
const typeKey = (root: FakeElement, key: string): Promise<void> => {
	const field = find(root, 'INPUT');
	assert.ok(field, 'the key field is drawn');
	return act(() => propsOf(field).onChange?.({ target: { value: key } }));
};

/** A menu's entries: each row's id and text, and the heading of the group it sits under ('' for none). */
const entriesOf = (menu: FakeElement): Array<[string | null, string, string]> => rowsOfMenu(menu).map((e) => [e.getAttribute('data-id'), e.textContent, e.getAttribute('data-group') ?? '']);

/** The model menu's entries: each row's id and text, and whether it can be chosen. */
const modelEntries = (root: FakeElement): Array<[string | null, string, boolean]> => rowsOfMenu(menuAt(root, 1)).map((e) => [e.getAttribute('data-id'), e.textContent, e.getAttribute('aria-disabled') === null]);

/** The entry a menu has chosen: its row's id; '' for none (its trigger then shows the placeholder). */
const valueOf = (root: FakeElement, at: 0 | 1): string => rowsOfMenu(menuAt(root, at)).find((e) => e.getAttribute('aria-selected') === 'true')?.getAttribute('data-id') ?? '';

/** The status line; the test fails when it is not drawn. */
const statusLine = (root: FakeElement): FakeElement => {
	const line = elementsUnder(root).find((e) => e.getAttribute('data-rr-status') !== null);
	assert.ok(line, 'the status line is drawn');
	return line;
};

/** The panel's rows, by what each is: the pills, the provider row, the status line and the foot. */
const rowsOf = (root: FakeElement): string[] => {
	const panel = root.firstChild;
	assert.ok(panel instanceof FakeElement, 'the panel is drawn');
	return panel.childNodes.map((row) => {
		if (!(row instanceof FakeElement)) return 'text';
		if (row.getAttribute('aria-label') === 'Model kind') return 'pills';
		if (row.getAttribute('data-rr-row') !== null) return 'row';
		if (row.getAttribute('data-rr-status') !== null) return 'status';
		return row.textContent.startsWith(ADVANCED_LINK) ? 'foot' : row.tagName;
	});
};

/** The foot; the test fails when it is not drawn. */
const foot = (root: FakeElement): FakeElement => {
	const panel = root.firstChild;
	assert.ok(panel instanceof FakeElement);
	const last = panel.childNodes[panel.childNodes.length - 1];
	assert.ok(last instanceof FakeElement && last.textContent.startsWith(ADVANCED_LINK), 'the foot is the last row');
	return last;
};

/** The settings the store holds now. */
const settingsOf = (store: TestMediaSettings): MediaSettings => store.read();

// =============================================================================
// THE FOUR ROWS
// =============================================================================

test('the panel has the same four rows on every pill and in every state: the pills, the provider row, one status line and the foot, with nothing between the pills and the row', async () => {
	const states: Array<[string, Partial<ModelPanelProps>]> = [
		['ready, current', { model: { provider: 'openai', model: 'openai-1' } }],
		['key', { model: { provider: 'anthropic', model: 'anthropic-1' } }],
		['found, cannot serve', { model: { provider: 'gemini', model: 'gemini-1' } }],
		['needs more than a key', { model: { provider: 'bedrock', model: 'bedrock-1' } }],
		['reading', { providers: 'reading', media: 'reading' }],
		['unreadable', { providers: 'unreadable', media: 'unreadable' }],
		['media set', { mediaStore: testMediaSettings({ image: { service: OPENAI_IMAGES.service, model: 'image-model-1' }, audio: { service: GEMINI_SPEECH.service, model: 'speech-1' } }) }],
	];
	for (const [state, props] of states) {
		await withPanel(props, async ({ root }) => {
			for (const label of ['Coding', 'Image', 'Audio', 'Video']) {
				await pill(root, label);
				assert.deepEqual(rowsOf(root), ['pills', 'row', 'status', 'foot'], `${state}, ${label}`);
			}
		});
	}
});

test("the pills are Coding, Image, Audio and Video; Coding's menu lists the providers in the start screen's order, under its headings, with no Disabled entry", () =>
	withPanel({ model: { provider: 'openai', model: 'openai-2' } }, async ({ root }) => {
		const pills = elementsUnder(root).find((e) => e.getAttribute('aria-label') === 'Model kind');
		assert.ok(pills);
		assert.deepEqual(
			elementsUnder(pills).map((e) => e.textContent),
			['Coding', 'Image', 'Audio', 'Video']
		);
		assert.deepEqual(entriesOf(menuAt(root, 0)), [
			['anthropic', 'Anthropic', ''],
			['openai', 'OpenAI (connected)', ''],
			['gemini', 'Gemini', ''],
			['bedrock', 'Bedrock', 'More providers'],
			['openai_compatible', 'OpenAI-Compatible API (connected)', 'Your own server'],
		]);
	}));

// =============================================================================
// CODING: EACH STATE'S ROW AND STATUS LINE
// =============================================================================

test("a provider that can run is [provider] [model]: its models are the menu beside it, the current one chosen, and the line says this chat's model on its connection", () =>
	withPanel({ model: { provider: 'openai', model: 'openai-2' } }, async ({ root }) => {
		assert.equal(valueOf(root, 0), 'openai', 'the menu starts on the current provider');
		assert.deepEqual(modelEntries(root), [
			['openai-1', 'OpenAI One', true],
			['openai-2', 'OpenAI Two', true],
		]);
		assert.equal(valueOf(root, 1), 'openai-2');
		assert.equal(statusLine(root).textContent, 'This chat codes with OpenAI, OpenAI Two, on the connection OpenAI · yours.');
	}));

test("the model menu of a provider that is not the current choice's picks nothing until the person chooses a model, then sets the chat model and says on which provider", () =>
	withPanel({}, async ({ root, picked, models }) => {
		// step: nothing asked: the menu starts on the first provider that can run, and its model menu asks
		assert.equal(valueOf(root, 0), 'openai');
		assert.equal(valueOf(root, 1), '', 'no model chosen');
		assert.equal(shownBy(root, 1), 'Choose a model', 'the menu says to choose one');
		assert.ok(modelEntries(root).every(([id]) => id !== ''), 'and offers no empty row to pick');
		assert.equal(statusLine(root).textContent, 'Choose a model to code with OpenAI, on the connection OpenAI · yours.');
		assert.deepEqual(models, [], 'nothing is picked by itself');
		await chooseModel(root, 'openai-2');
		assert.deepEqual(models, [{ provider: 'openai', model: 'openai-2' }]);
		assert.deepEqual(picked, [['coding', 'OpenAI']]);
	}));

test('a chat on a model its node marks deprecated shows that model chosen, marked so, above the models offered', () => {
	const aging: ProviderOffer = { ...OPENAI, models: { kind: 'listed', offers: [{ model: 'openai-1', title: 'OpenAI One' }], retired: [{ model: 'openai-0', title: 'OpenAI Zero' }], default: 'openai-1' } };
	return withPanel({ providers: [aging], model: { provider: 'openai', model: 'openai-0' } }, async ({ root }) => {
		assert.deepEqual(modelEntries(root), [
			['openai-0', 'OpenAI Zero (deprecated)', true],
			['openai-1', 'OpenAI One', true],
		]);
		assert.equal(valueOf(root, 1), 'openai-0');
		assert.equal(statusLine(root).textContent, 'This chat codes with OpenAI, OpenAI Zero (deprecated), on the connection OpenAI · yours.');
	});
});

test('a provider that takes any model name is [provider] [Model name][Use]; Use picks the typed name', () =>
	withPanel({}, async ({ root, picked, models }) => {
		await choose(root, 'openai_compatible');
		assert.equal(statusLine(root).textContent, 'Type the model name to code with OpenAI-Compatible API, on the connection My server · yours.');
		const name = elementsUnder(root).find((e) => e.tagName === 'INPUT' && e.getAttribute('aria-label') === 'Model name');
		assert.ok(name, 'the model name box is beside the menu');
		await act(() => propsOf(name).onChange?.({ target: { value: 'mock-model' } }));
		await press(find(root, 'BUTTON', 'Use'));
		assert.deepEqual(models, [{ provider: 'openai_compatible', model: 'mock-model' }]);
		assert.deepEqual(picked, [['coding', 'OpenAI-Compatible API']]);
	}));

test("a provider a key alone connects is [provider] [key][Connect]: the key is saved as the person's connection of its type, then its default model is picked", () =>
	withPanel({ model: { provider: 'anthropic', model: 'anthropic-1' } }, async ({ root, picked, busy, models }) => {
		const field = find(root, 'INPUT');
		assert.ok(field && field.getAttribute('type') === 'password', 'the key field');
		assert.equal(propsOf(field).autoComplete, 'new-password', 'never filled from a login');
		assert.equal(statusLine(root).textContent, `Paste your Anthropic key and press Connect. ${KEY_SAVED_TEXT}`);
		await typeKey(root, 'sk-ant-1');
		await press(find(root, 'BUTTON', 'Connect'));
		assert.deepEqual(saved, [['anthropic', 'sk-ant-1', undefined]]);
		assert.deepEqual(busy, [true, false], 'the host hears the save start and end');
		assert.deepEqual(models, [{ provider: 'anthropic', model: 'anthropic-1' }]);
		assert.deepEqual(picked, [['coding', 'Anthropic']]);
	}));

test('a refused key takes the status line as an alert without the key, nothing is picked, the key field takes the focus back, and editing the key clears it', async () => {
	const key = 'sk-ant-secret-0001';
	saveAnswer = async () => {
		throw Object.assign(new Error(`Bad key ${key}`), { dapResult: {} });
	};
	await withPanel({ model: { provider: 'anthropic', model: 'anthropic-1' } }, async ({ root, picked, models }) => {
		await typeKey(root, key);
		await press(find(root, 'BUTTON', 'Connect'));
		const line = statusLine(root);
		assert.equal(line.getAttribute('role'), 'alert', 'the failure is said');
		assert.ok(!line.textContent.includes(key) && line.textContent.includes('[your key]'), line.textContent);
		assert.equal(line.getAttribute('title'), line.textContent, 'the whole text is its title, should it be cut');
		assert.deepEqual([models, picked], [[], []]);
		assert.equal(doc.activeElement, find(root, 'INPUT'), 'the key field has the focus, to fix the key');
		await typeKey(root, 'sk-ant-2');
		assert.equal(statusLine(root).getAttribute('role'), null, 'a new key is a new try');
		assert.equal(statusLine(root).textContent, `Paste your Anthropic key and press Connect. ${KEY_SAVED_TEXT}`);
	});
});

test('a refused key leaves the focus where the person went while it was saved', async () => {
	let refuse: (err: unknown) => void = () => undefined;
	saveAnswer = () => new Promise<void>((_resolve, reject) => (refuse = reject));
	const elsewhere = doc.body.appendChild(doc.createElement('button'));
	try {
		await withPanel({ model: { provider: 'anthropic', model: 'anthropic-1' } }, async ({ root }) => {
			await typeKey(root, 'sk-ant-2');
			await press(find(root, 'BUTTON', 'Connect'));
			const waiting = find(root, 'BUTTON', 'Connecting...');
			assert.ok(waiting, 'Connect says it is connecting');
			assert.notEqual(waiting.getAttribute('disabled'), null, 'and cannot be pressed again');
			elsewhere.focus();
			await act(() => refuse(Object.assign(new Error('Refused'), { dapResult: {} })));
			await act(() => new Promise((resolve) => setImmediate(resolve)));
			assert.equal(statusLine(root).getAttribute('role'), 'alert');
			assert.equal(doc.activeElement, elsewhere, 'the focus stays where the person went');
		});
	} finally {
		elsewhere.parentNode?.removeChild(elsewhere);
	}
});

test('a connection the name finds that cannot serve is [provider] [Open connection…], never a key field for a second one, and the line says why', () =>
	withPanel({ model: { provider: 'gemini', model: 'gemini-1' } }, async ({ root, opened }) => {
		assert.equal(find(root, 'INPUT'), undefined, 'no key field');
		assert.equal(statusLine(root).textContent, `Gemini cannot run: ${GEMINI.connectionText}. Open its connection to fix it.`);
		assert.ok(elementsUnder(statusLine(root)).some((e) => e.tagName === 'svg'), 'with the warning mark');
		await press(find(root, 'BUTTON', 'Open connection…'));
		assert.deepEqual(opened, [['google', 'Google API key', 'rocketride.llm_gemini']]);
	}));

test('a provider that needs more than a key is [provider] [Add connection…], and the line says what it needs', () =>
	withPanel({ model: { provider: 'bedrock', model: 'bedrock-1' } }, async ({ root, opened }) => {
		assert.equal(find(root, 'INPUT'), undefined, 'no key field');
		assert.equal(statusLine(root).textContent, 'Bedrock needs more than an API key, such as a region or a sign-in. Add its connection.');
		await press(find(root, 'BUTTON', 'Add connection…'));
		assert.deepEqual(opened, [['aws', 'Bedrock', 'rocketride.llm_bedrock']]);
	}));

test('the menu follows the current model when it changes elsewhere, over a provider the person had chosen in it', () =>
	withPanel({ model: { provider: 'openai', model: 'openai-1' } }, async ({ root, draw }) => {
		await choose(root, 'bedrock');
		assert.equal(valueOf(root, 0), 'bedrock', "the person's choice holds");
		await draw({ model: { provider: 'anthropic', model: 'anthropic-1' } });
		assert.equal(valueOf(root, 0), 'anthropic', 'a pick elsewhere moves the menu onto it');
	}));

// =============================================================================
// MEDIA: THE PERSON'S SETTINGS
// =============================================================================

test("a media pill's menu starts with Disabled, then the kind's nodes by title; with nothing set, Disabled is chosen though a node could run: nothing is picked for the person", () =>
	withPanel({}, async ({ root }) => {
		await pill(root, 'Image');
		assert.deepEqual(
			entriesOf(menuAt(root, 0)).map(([value, text]) => [value, text]),
			[
				['disabled', DISABLED_ENTRY],
				[OPENAI_IMAGES.service, 'OpenAI Images (connected)'],
				[LOCAL_IMAGES.service, 'RocketRide Images'],
			],
			'Disabled, then the image nodes, and no audio node'
		);
		assert.equal(valueOf(root, 0), 'disabled');
		assert.equal(menusOf(root).length, 1, 'nothing to choose beside it');
		assert.equal(statusLine(root).textContent, 'Images are turned off. Your agent will ask you to choose a model if it needs one.');
		for (const label of ['Audio', 'Video']) {
			await pill(root, label);
			if (label === 'Video') assert.equal(shownBy(root, 0), 'No video node', 'no node: the menu, off, says so');
			else assert.equal(entriesOf(menuAt(root, 0))[0]?.[1], DISABLED_ENTRY);
		}
	}));

test("the setting's node is shown with its model, and the line says the person's choice on its connection", () =>
	withPanel({ mediaStore: testMediaSettings({ image: { service: OPENAI_IMAGES.service, model: 'image-model-2' } }) }, async ({ root }) => {
		await pill(root, 'Image');
		assert.equal(valueOf(root, 0), OPENAI_IMAGES.service);
		assert.equal(valueOf(root, 1), 'image-model-2');
		assert.equal(statusLine(root).textContent, 'Images are made with OpenAI Images, Image Model 2, on the connection OpenAI · yours.');
	}));

test("the agent's ask opens the panel on that kind's pill, its question the line while the kind is off; a model chosen then says what it uses", () => {
	const ask = { kind: 'image' as const, question: 'Rocket needs an image model to make this. Choose one, or leave Images off.' };
	return withPanel({ ask }, async ({ root }) => {
		assert.equal(find(root, 'BUTTON', 'Image')?.getAttribute('aria-pressed'), 'true', 'the Image pill is shown');
		assert.equal(statusLine(root).textContent, ask.question);
		assert.deepEqual(rowsOf(root), ['pills', 'row', 'status', 'foot'], 'in the same four rows');
		await choose(root, LOCAL_IMAGES.service);
		await chooseModel(root, 'sdxl-base');
		assert.equal(statusLine(root).textContent, 'Images are made with RocketRide Images, SDXL Base. No connection needed.');
	});
});

test("a new ask of the same kind (the card's Choose a model pressed again) shows that kind's pill again; a redraw of the same ask keeps the pill the person chose", () => {
	const ask = { kind: 'image' as const, question: 'Rocket needs an image model to make this. Choose one, or leave Images off.' };
	return withPanel({ ask }, async ({ root, draw }) => {
		const shown = (label: string): string | null | undefined => find(root, 'BUTTON', label)?.getAttribute('aria-pressed');
		await pill(root, 'Coding');
		await draw({ ask });
		assert.equal(shown('Coding'), 'true', 'the same ask drawn again keeps the pill the person chose');
		await draw({ ask: { ...ask } });
		assert.equal(shown('Image'), 'true', 'a new ask opens on its kind');
		assert.equal(statusLine(root).textContent, ask.question);
	});
});

test("a new ask that came while a key was being saved leaves a refused key's failure and the key in view, so the person can fix it", async () => {
	const ask = { kind: 'audio' as const, question: 'Rocket needs an audio model to say this. Choose one, or leave Audio off.' };
	let refuse: (err: unknown) => void = () => undefined;
	saveAnswer = () => new Promise<void>((_resolve, reject) => (refuse = reject));
	await withPanel({ ask }, async ({ root, draw }) => {
		await choose(root, GEMINI_SPEECH.service);
		await typeKey(root, 'speech-key-1');
		await press(find(root, 'BUTTON', 'Connect'));
		// step: the card's Choose a model pressed again while the save waits
		await draw({ ask: { ...ask } });
		await act(() => refuse(Object.assign(new Error('Refused'), { dapResult: {} })));
		await act(() => new Promise((resolve) => setImmediate(resolve)));
		assert.equal(statusLine(root).getAttribute('role'), 'alert', 'the failure is still said');
		assert.equal(find(root, 'INPUT')?.value, 'speech-key-1', 'the key is still there to fix');
		assert.equal(find(root, 'BUTTON', 'Audio')?.getAttribute('aria-pressed'), 'true');
		await draw();
		assert.equal(statusLine(root).getAttribute('role'), 'alert', 'the ask that waited is spent: a later redraw clears nothing');
	});
});

test("a media model chosen in the menu is written as the person's setting and says so; a node that takes no connection says it needs none", () => {
	const store = testMediaSettings();
	return withPanel({ mediaStore: store }, async ({ root, picked }) => {
		await pill(root, 'Image');
		await choose(root, LOCAL_IMAGES.service);
		assert.equal(valueOf(root, 1), '', 'another node than the current one asks for a model');
		assert.equal(statusLine(root).textContent, 'Choose a model to make images with RocketRide Images. No connection needed.');
		await chooseModel(root, 'sdxl-base');
		assert.deepEqual(store.writes, [['image', { service: LOCAL_IMAGES.service, model: 'sdxl-base' }]]);
		assert.deepEqual(picked, [['image', 'RocketRide Images']]);
		assert.equal(statusLine(root).textContent, 'Images are made with RocketRide Images, SDXL Base. No connection needed.');
	});
});

test('a media node a key alone connects takes the key in its mode, then its default model is written for the kind', () => {
	const store = testMediaSettings();
	return withPanel({ mediaStore: store }, async ({ root, picked }) => {
		await pill(root, 'Audio');
		await choose(root, GEMINI_SPEECH.service);
		assert.equal(statusLine(root).textContent, `Paste your Gemini Speech key and press Connect. ${KEY_SAVED_TEXT}`);
		await typeKey(root, 'goog-key-1');
		await press(find(root, 'BUTTON', 'Connect'));
		assert.deepEqual(saved, [['google', 'goog-key-1', ['apiKey']]]);
		assert.deepEqual(store.writes, [['audio', { service: GEMINI_SPEECH.service, model: 'speech-1' }]]);
		assert.deepEqual(picked, [['audio', 'Gemini Speech']]);
	});
});

test('Disabled turns the kind off for the person by clearing the setting: nothing to choose beside it, the line says it is off, and it is no blocker', () => {
	const store = testMediaSettings({ audio: { service: GEMINI_SPEECH.service, model: 'speech-1' } });
	return withPanel({ mediaStore: store, model: { provider: 'openai', model: 'openai-1' } }, async ({ root, picked }) => {
		// step: the audio setting's node cannot run, so its pill warns until the kind is turned off
		assert.equal(find(root, 'BUTTON', 'Audio')?.getAttribute('title'), `Gemini Speech: ${GEMINI_SPEECH.connectionText}`);
		await pill(root, 'Audio');
		await choose(root, 'disabled');
		assert.deepEqual(store.writes, [['audio', undefined]], 'the setting is cleared: off is the default, which is never stored');
		assert.deepEqual(settingsOf(store), {});
		assert.deepEqual(picked, [['audio', DISABLED_ENTRY]]);
		assert.equal(valueOf(root, 0), 'disabled');
		assert.equal(menusOf(root).length, 1, 'no model menu');
		assert.equal(find(root, 'INPUT'), undefined, 'no key field');
		assert.equal(statusLine(root).textContent, mediaOffText('audio'));
		assert.equal(statusLine(root).textContent, 'Audio is turned off. Your agent will ask you to choose a model if it needs one.');
		assert.equal(find(root, 'BUTTON', 'Audio')?.getAttribute('title'), null, 'a kind turned off is no blocker');
		await pill(root, 'Coding');
		assert.ok(!foot(root).textContent.includes('Cannot run'), 'nor named in the foot');
	});
});

test("a kind that is off is turned on by a model chosen on a node: the node shows asking for a model, and only the model's pick writes the setting", () => {
	const store = testMediaSettings();
	return withPanel({ mediaStore: store }, async ({ root }) => {
		await pill(root, 'Image');
		assert.equal(statusLine(root).textContent, 'Images are turned off. Your agent will ask you to choose a model if it needs one.');
		await choose(root, OPENAI_IMAGES.service);
		assert.equal(valueOf(root, 0), OPENAI_IMAGES.service);
		assert.equal(valueOf(root, 1), '', 'Choose a model');
		assert.deepEqual(store.writes, [], 'choosing the node alone turns nothing on');
		await chooseModel(root, 'image-model-1');
		assert.deepEqual(store.writes, [['image', { service: OPENAI_IMAGES.service, model: 'image-model-1' }]]);
		assert.equal(statusLine(root).textContent, 'Images are made with OpenAI Images, Image Model 1, on the connection OpenAI · yours.');
	});
});

test('a kind no node offers keeps its row, its menu off, and the line says no node makes it', () =>
	withPanel({}, async ({ root }) => {
		await pill(root, 'Video');
		assert.ok(menuOff(root, 0), 'the menu is there and off');
		assert.equal(statusLine(root).textContent, noMediaNodeText('video'));
		assert.equal(
			elementsUnder(root).find((e) => e.getAttribute('data-empty') === 'true'),
			undefined,
			'no tall empty state'
		);
	}));

test('the media settings are one store: a choice written in one view is what every other view shows at once', async () => {
	const store = testMediaSettings();
	const one = await mount({ mediaStore: store });
	const other = await mount({ mediaStore: store });
	try {
		await pill(one.root, 'Image');
		await pill(other.root, 'Image');
		await choose(one.root, LOCAL_IMAGES.service);
		await chooseModel(one.root, 'sdxl-base');
		assert.equal(statusLine(other.root).textContent, 'Images are made with RocketRide Images, SDXL Base. No connection needed.', 'the other view follows');
		assert.equal(valueOf(other.root, 0), LOCAL_IMAGES.service);
		await choose(other.root, 'disabled');
		assert.equal(statusLine(one.root).textContent, 'Images are turned off. Your agent will ask you to choose a model if it needs one.');
		assert.deepEqual(settingsOf(store), {}, 'Disabled clears the one setting');
	} finally {
		await one.unmount();
		await other.unmount();
	}
});

test("a node the person was looking at on a pill not shown is dropped once that kind's setting changes elsewhere, even when it changes back; a kind whose setting held keeps the node the person was looking at", () => {
	const local = { service: LOCAL_IMAGES.service, model: 'sdxl-base' };
	const store = testMediaSettings({ image: local });
	return withPanel({ mediaStore: store }, async ({ root }) => {
		await pill(root, 'Image');
		await choose(root, OPENAI_IMAGES.service);
		assert.equal(valueOf(root, 0), OPENAI_IMAGES.service, 'the person looks at OpenAI Images, choosing no model');
		await pill(root, 'Audio');
		await choose(root, GEMINI_SPEECH.service);
		await pill(root, 'Coding');
		// step: another view turns Images off, then picks RocketRide Images again, while the Coding pill is shown
		await act(() => store.write('image', undefined));
		await act(() => store.write('image', local));
		await pill(root, 'Image');
		assert.equal(valueOf(root, 0), LOCAL_IMAGES.service, 'the menu is back on the setting, not on the node looked at before it changed');
		assert.equal(valueOf(root, 1), 'sdxl-base');
		await pill(root, 'Audio');
		assert.equal(valueOf(root, 0), GEMINI_SPEECH.service, 'the audio setting never changed, so the node looked at there holds');
	});
});

// =============================================================================
// WHAT CANNOT RUN, READS, THE FOOT
// =============================================================================

test("a pill whose kind's current choice cannot run says why as its hover text, and the foot names the other kinds that cannot run, cut to fit with the whole line as its title", () => {
	const store = testMediaSettings({ audio: { service: GEMINI_SPEECH.service, model: 'speech-1' } });
	return withPanel({ model: { provider: 'gemini', model: 'gemini-1' }, mediaStore: store }, async ({ root }) => {
		const pillTitle = (label: string): string | null | undefined => find(root, 'BUTTON', label)?.getAttribute('title');
		assert.equal(pillTitle('Coding'), `Gemini: ${GEMINI.connectionText}`);
		assert.equal(pillTitle('Audio'), `Gemini Speech: ${GEMINI_SPEECH.connectionText}`);
		assert.equal(pillTitle('Image'), null, 'a kind that can run says nothing');
		const warning = (): FakeElement | undefined => elementsUnder(foot(root)).find((e) => e.getAttribute('title')?.startsWith('Cannot run now'));
		assert.equal(warning()?.textContent, 'Cannot run now: Audio.', 'the kind shown says why on its status line; the others are named in the foot');
		await pill(root, 'Image');
		assert.equal(warning()?.textContent, 'Cannot run now: Coding, Audio.');
		assert.equal(warning()?.getAttribute('title'), 'Cannot run now: Coding, Audio.');
	});
});

test('offers not read yet, or unreadable, keep the row with its menu off and say so on the status line', () =>
	withPanel({ providers: 'reading', media: 'unreadable' }, async ({ root }) => {
		assert.equal(statusLine(root).textContent, 'Reading the models…');
		assert.ok(menuOff(root, 0));
		await pill(root, 'Image');
		assert.equal(statusLine(root).textContent, 'The media nodes could not be read.');
	}));

test('Manage connections opens the Connections page in Settings and tells the host the panel sent the person there', () =>
	withPanel({}, async (panel) => {
		await press(find(panel.root, 'BUTTON', ADVANCED_LINK));
		assert.deepEqual(emitted, [['shell:openOverlay', { id: 'settings', section: 'agent-connections:agents' }]]);
		assert.equal(panel.left, 1);
	}));

test('while a key is being saved, Manage connections cannot be pressed, so the panel is never closed before it can say the save failed', async () => {
	let refuse: (err: unknown) => void = () => undefined;
	saveAnswer = () => new Promise<void>((_resolve, reject) => (refuse = reject));
	await withPanel({ model: { provider: 'anthropic', model: 'anthropic-1' } }, async (panel) => {
		await typeKey(panel.root, 'sk-ant-3');
		await press(find(panel.root, 'BUTTON', 'Connect'));
		const link = find(panel.root, 'BUTTON', ADVANCED_LINK);
		assert.ok(link, 'the foot link is drawn');
		assert.notEqual(link.getAttribute('disabled'), null, 'the link is off while the key is saved');
		await act(() => propsOf(link).onClick?.({ preventDefault() {} }));
		assert.deepEqual([emitted, panel.left], [[], 0], 'a press that gets through anyway goes nowhere');
		await act(() => refuse(Object.assign(new Error('Refused'), { dapResult: {} })));
		await act(() => new Promise((resolve) => setImmediate(resolve)));
		assert.equal(statusLine(panel.root).getAttribute('role'), 'alert', 'the failure is said in the panel');
		assert.equal(find(panel.root, 'BUTTON', ADVANCED_LINK)?.getAttribute('disabled'), null, 'the link is back once the save ends');
	});
});

test("a host that tells whose key was typed (the start screen): a sure owner takes the Coding row with the key kept, a guess is offered in the status line with its button, and the key line says the host's words", () => {
	const gemini = provider('gemini', 'Gemini', { credentialType: 'google', credentialModes: ['apiKey'], connectionName: 'Google API key', typeLabel: 'Google' });
	const providers = [ANTHROPIC, gemini, OPENAI];
	// the host's rule, as this test needs it: a Google-shaped key is Gemini's for sure, any other is a guess at the first other provider
	const keyOwner: ModelPanelProps['keyOwner'] = (all, picked, key) => {
		const owner = key.startsWith('AIza') ? gemini : all.find((candidate) => candidate.id !== picked.id);
		return owner && owner.id !== picked.id ? { provider: owner, sure: owner === gemini } : undefined;
	};
	const kept = 'Your key is kept somewhere safe.';
	return withPanel({ providers, model: { provider: 'anthropic', model: 'anthropic-1' }, keyOwner, keySavedText: kept }, async ({ root, models }) => {
		assert.equal(statusLine(root).textContent, `Paste your Anthropic key and press Connect. ${kept}`);
		await typeKey(root, 'AIza-key');
		assert.equal(shownBy(root, 0), 'Gemini', 'the row moved to the provider the key belongs to');
		assert.equal(propsOf(find(root, 'INPUT') as FakeElement).value, 'AIza-key', 'with the key kept');
		await typeKey(root, 'another-key');
		assert.equal(shownBy(root, 0), 'Gemini', 'a guess moves nothing');
		assert.ok(statusLine(root).textContent.startsWith('This looks like an Anthropic key.'));
		await press(find(statusLine(root), 'BUTTON', 'Use Anthropic'));
		assert.equal(shownBy(root, 0), 'Anthropic');
		assert.equal(propsOf(find(root, 'INPUT') as FakeElement).value, 'another-key');
		assert.deepEqual(models, [], 'nothing is picked until the key connects');
	});
});
