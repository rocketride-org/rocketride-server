// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The connect chip and tray on named connections: which rows the tray offers (a provider that can answer, a
// connection its name finds that cannot), its first markup, and, mounted on the shared stand-in document, that
// Connect adds the key through the conversation and a fix row opens that connection.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { elementsUnder, installFakeDom, propsOf, type FakeElement, type FakeNode } from '../../../../../packages/shell/src/util/testDom';
import type { AgentStartModel } from 'shared/modules/agent/host';
import type { OfferConnection, ProviderOffer } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

const load = createRequire(__filename);
const { CONNECT_TITLE, ConnectTray, chipText, quickRows } = load('./ConnectModelCard') as typeof import('./ConnectModelCard');
// step: the stand-in document goes in after the federation runtime has loaded, and before react-dom/client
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
const KEY_FIELDS = new Map([['anthropic', 'apikey']]);

/** What the tray asked of the conversation, in order. */
const calls: unknown[][] = [];
let addKeyAnswer: () => Promise<void> = async () => undefined;
const MODEL: AgentStartModel = {
	pick: () => undefined,
	set: (choice) => void calls.push(['set', choice]),
	picker: null,
	openConnection: (type, name, service) => void calls.push(['open', type, name, service]),
	addKey: (provider, key) => (calls.push(['addKey', provider.id, key]), addKeyAnswer()),
};

const html = (setup: ModelSetup, preselect?: string, keyFields = KEY_FIELDS): string => renderToStaticMarkup(<ConnectTray setup={setup} keyFields={keyFields} model={MODEL} disabled={false} preselect={preselect} onConnected={() => undefined} />);
const KEY_FIELD = /<input[^>]*type="password"[^>]*>/;

// =============================================================================
// THE ROWS
// =============================================================================

test('a provider that can answer is one press away, a connection its name finds that cannot is a row that opens it, and one with none has no row', () => {
	const setup: ModelSetup = { providers: [ANTHROPIC, OPENAI_OFF, GEMINI], ready: [GEMINI], unread: [] };
	assert.deepEqual(
		quickRows(setup).map((row) => [row.provider.id, row.kind, row.button]),
		[
			['gemini', 'ready', 'Use Gemini'],
			['openai', 'fix', 'Open the OpenAI connection…'],
		]
	);
	assert.equal(quickRows(setup, 'openai')[0].provider.id, 'openai', 'the provider the first turn would ask leads');
	assert.equal(chipText(setup, false), 'Use Gemini');
	assert.equal(chipText({ providers: [ANTHROPIC], ready: [], unread: [] }, false), CONNECT_TITLE);
	assert.equal(chipText(setup, true), 'Connecting...');
});

test("the tray asks for a key where a key alone connects, and nowhere says a connection must be chosen for the agent or asks for an admin", () => {
	const tray = html({ providers: [ANTHROPIC, OPENAI_OFF], ready: [], unread: [] }, 'anthropic');
	assert.match(tray, KEY_FIELD);
	assert.match(tray, /<button[^>]*aria-haspopup="listbox"[^>]*aria-label="Provider"/, 'the provider menu is labelled');
	assert.doesNotMatch(tray, /chosen|admin|Use your|Use workspace|does not use yet/i);
	assert.ok(tray.includes('OpenAI is not ready: OpenAI · your team’s (disabled).'), "the found connection's line, with why it cannot serve");
});

test('a provider whose name finds a connection never gets a key field for a second one, and one that needs more than a key offers its connection screen', () => {
	assert.doesNotMatch(html({ providers: [OPENAI_OFF], ready: [], unread: [] }, 'openai', new Map([['openai', 'apikey']])), KEY_FIELD);
	const more = html({ providers: [offer('bedrock', 'Bedrock')], ready: [], unread: [] }, 'bedrock', new Map());
	assert.doesNotMatch(more, KEY_FIELD);
	assert.ok(more.includes('Add your Bedrock connection…'));
	assert.doesNotMatch(more, /Set up in Agent Connections/);
});

// =============================================================================
// MOUNTED
// =============================================================================

const find = (node: FakeNode, tag: string, text = ''): FakeElement => elementsUnder(node).find((e) => e.tagName === tag && e.textContent.startsWith(text)) as FakeElement;
const act = (fn: () => unknown): Promise<void> => React.act(async () => void (await fn()));
/** Presses a button and lets the step it starts (an awaited addKey) end. */
const press = async (el: FakeElement): Promise<void> => {
	await act(() => propsOf(el).onClick?.({}));
	await act(() => new Promise((resolve) => setImmediate(resolve)));
};

/** Mounts the tray for `setup`, runs the test, and tears down; `connected` lists the providers it said it connected. */
async function withTray(setup: ModelSetup, preselect: string | undefined, run: (t: { root: FakeElement; connected: string[] }) => Promise<void>): Promise<void> {
	const container = doc.body.appendChild(doc.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	const connected: string[] = [];
	calls.length = 0;
	try {
		await act(() => root.render(<ConnectTray setup={setup} keyFields={KEY_FIELDS} model={MODEL} disabled={false} preselect={preselect} onConnected={(p) => connected.push(p)} />));
		await run({ root: container, connected });
	} finally {
		await act(() => root.unmount());
		container.parentNode?.removeChild(container);
		doc.focused = null;
		addKeyAnswer = async () => undefined;
	}
}

test('Connect adds the key through the conversation and says the provider is connected; a refusal shows without the key and keeps the tray', async () => {
	const key = 'sk-ant-secret-0001';
	await withTray({ providers: [ANTHROPIC], ready: [], unread: [] }, 'anthropic', async ({ root, connected }) => {
		await act(() => propsOf(find(root, 'INPUT')).onChange?.({ target: { value: key } }));
		await press(find(root, 'BUTTON', 'Connect'));
		assert.deepEqual(calls, [['addKey', 'anthropic', key]]);
		assert.deepEqual(connected, ['Anthropic']);
	});
	await withTray({ providers: [ANTHROPIC], ready: [], unread: [] }, 'anthropic', async ({ root, connected }) => {
		addKeyAnswer = async () => {
			throw Object.assign(new Error(`Bad key ${key}`), { dapResult: {} });
		};
		await act(() => propsOf(find(root, 'INPUT')).onChange?.({ target: { value: key } }));
		await press(find(root, 'BUTTON', 'Connect'));
		const alert = elementsUnder(root).find((e) => e.getAttribute('role') === 'alert');
		assert.ok(alert, 'the failure is said');
		assert.ok(!alert.textContent.includes(key) && alert.textContent.includes('[your key]'), alert.textContent);
		assert.deepEqual(connected, []);
	});
});

test("a fix row opens the found connection on the connection screen, on the provider's chat node, and sets no model", async () => {
	await withTray({ providers: [OPENAI_OFF], ready: [], unread: [] }, undefined, async ({ root }) => {
		await press(find(root, 'BUTTON', 'Open the OpenAI connection'));
		assert.deepEqual(calls, [['open', 'openai', 'OpenAI', 'rocketride.llm_openai']]);
	});
});
