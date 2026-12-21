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
 * node:test behaviour suite for the Agent Connections panels, over the store
 * and the stand-in: the node panel's Save (open and clean after), its stacked
 * Add (the new connection comes back selected), the discard prompt, the
 * connection panel's Test (disabled over unsaved edits, its verdict retired by
 * an edit or a save), an open panel and its typed secret surviving a
 * reconnect, the landing's Other services reaching a service with no
 * connection (a team admin's first team connection among them), the region
 * of a real type with regions drawn as an enum, and the count the group
 * feeds the settings nav's closed section. Run via
 * `./builder shell:test`.
 *
 * The runner has no DOM, so a panel is drawn by a shallow render
 * (util/testShallow): its function is called with a hook dispatcher of its
 * own, its element tree is walked, and the handlers it wires are called as a
 * click or a typed value would call them. Child components are not drawn;
 * their props are what the panel gave them.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import React from 'react';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import type { CredentialTypeInfo } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { InputField } from '../../components/input-field/InputField';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import NodeConfigForm from '../../components/node-config/NodeConfigForm';
import type { INodeConfigFormProps } from '../../components/node-config/NodeConfigForm';
import BooleanWidget from '../../components/node-config/widgets/BooleanWidget';
import EnumWidget from '../../components/node-config/widgets/EnumWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { buildSettingsNav } from '../../components/workspace/settingsNav';
import { find, findAll, shallow } from '../../util/testShallow';

import type { IAgent, IAgentNode, IConnection, IConnectionType, IUpdateConnectionInput } from './api';
import { AGENT_CONNECTIONS_SOURCE_ID, AgentConnectionsPage, agentConnectionsSource } from './AgentConnectionsSettings';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions, IConnectionPanelProps } from './ConnectionPanel';
import { ConnectionTestView, testRowWords } from './ConnectionTestView';
import { LandingPage, LandingPageView, OTHER_SERVICES } from './LandingPage';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { SAVE_BEFORE_TEST_HINT } from './model';
import { NodePanel } from './NodePanel';
import type { INodePanelProps } from './NodePanel';
import { AcButton, AcCard } from './acParts';
import { OpenableRow } from './OpenableRow';
import { typesFromServer } from './sdkApi';
import { ServicePage, ServicePageView } from './ServicePage';
import { AGENT_CONNECTIONS_GROUP, createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore } from './store';
import { DEV, seedFor } from './testSeed';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the panel wired). */
type AnyProps = Record<string, any>;

/**
 * A shell Button by its label.
 *
 * @param label - Its text.
 * @returns The matcher.
 */
const button = (label: string) => (element: React.ReactElement): boolean => element.type === Button && (element.props as AnyProps).children === label;

/**
 * A node panel section's dropdown, by its heading.
 *
 * @param heading - `Me`, `Team Development`, ...
 * @returns The matcher.
 */
const dropdown = (heading: string) => (element: React.ReactElement): boolean => element.type === 'select' && (element.props as AnyProps)['aria-label'] === `${heading} connection`;

/**
 * An element's props; fails the test when it is absent.
 *
 * @param element - The element.
 * @param what - What it is, for the failure.
 * @returns Its props.
 */
function propsOf(element: React.ReactElement | undefined, what: string): AnyProps {
	assert.ok(element, `no ${what}`);
	return element.props as AnyProps;
}

/** Lets every pending read and write of the store and the stand-in finish. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/**
 * A store over the sample workspace, loaded, as a workspace admin sees it.
 *
 * @returns The store.
 */
async function loadedStore(): Promise<AgentConnectionsStore> {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return store;
}

/**
 * An agent and one of its nodes, as the store now holds them.
 *
 * @param store - The store.
 * @param agentKey - The agent.
 * @param nodeId - The node.
 * @returns Both.
 */
function nodeOf(store: AgentConnectionsStore, agentKey: string, nodeId: string): { agent: IAgent; node: IAgentNode } {
	const agent = store.getState().data?.agents.find((candidate) => candidate.key === agentKey);
	const node = agent?.nodes.find((candidate) => candidate.nodeId === nodeId);
	assert.ok(agent && node, `no node ${agentKey} › ${nodeId}`);
	return { agent, node };
}

/**
 * The node panel's props for a node, from the store as it is now.
 *
 * @param store - The store.
 * @param nodeId - The node, in Docs search.
 * @param onClose - Its close.
 * @returns The props.
 */
function nodePanelProps(store: AgentConnectionsStore, nodeId: string, onClose: () => void): INodePanelProps {
	const data = store.getState().data!;
	const { agent, node } = nodeOf(store, DOCS, nodeId);
	return { agent, node, ctx: data.ctx, connections: data.connections, types: data.types, actions: store.actions, onClose };
}

/** Docs search: one Qdrant node, Knowledge base (r5), with no choice at any level. */
const DOCS = 'dev:docs/docs.pipe';

// =============================================================================
// THE NODE PANEL
// =============================================================================

test('Save writes the node’s choice and leaves the node panel open and clean', async () => {
	const store = await loadedStore();
	let closed = 0;
	const panel = shallow(NodePanel, nodePanelProps(store, 'r5', () => closed++));
	let tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, false);
	assert.equal(find(tree, button('Save')), undefined);

	// Me chooses prod-vectors: dirty, and Save appears
	propsOf(find(tree, dropdown('Me')), 'Me dropdown').onChange({ target: { value: 'c3' } });
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, true);

	// Save: the store writes it and reloads; the page hands the panel the node as now saved
	propsOf(find(tree, button('Save')), 'Save').onClick();
	await settle();
	const { agent, node } = nodeOf(store, DOCS, 'r5');
	assert.equal(node.choices.user, 'c3');
	tree = panel.render({ agent, node, connections: store.getState().data!.connections });

	// Still open, clean, the choice shown, and never closed
	const detail = propsOf(find(tree, (element) => element.type === DetailPanel), 'panel');
	assert.equal(detail.open, true);
	assert.equal(detail.dirty, false);
	assert.equal(find(tree, button('Save')), undefined);
	assert.equal(propsOf(find(tree, dropdown('Me')), 'Me dropdown').value, 'c3');
	assert.equal(closed, 0);
});

test('a connection added from a section comes back selected in that section', async () => {
	const store = await loadedStore();
	const panel = shallow(NodePanel, nodePanelProps(store, 'r5', () => undefined));
	let tree = panel.render();

	// "+ Add a connection…" under Me stacks the connection panel, adding at Me for this node
	propsOf(find(tree, dropdown('Me')), 'Me dropdown').onChange({ target: { value: '__add__' } });
	tree = panel.render();
	const stackedProps = propsOf(find(tree, (element) => element.type === ConnectionPanel), 'stacked connection panel') as IConnectionPanelProps;
	assert.deepEqual(stackedProps.level, { kind: 'user' });
	assert.deepEqual(stackedProps.forNode, { agentName: 'Docs search', nodeTitle: 'Knowledge base' });

	// In the stacked panel: a name, then Add (the form submits its validated values)
	const stacked = shallow(ConnectionPanel, stackedProps);
	let added = stacked.render();
	propsOf(find(added, (element) => element.type === InputField), 'name field').onChange({ target: { value: 'new-vectors' } });
	added = stacked.render();
	propsOf(find(added, (element) => element.type === NodeConfigForm), 'form').onSubmit({ url: 'https://new.example:6333', apikey: 'key-new-1234' });
	await settle();

	// Back in the node panel: the stack peeled, Me holds the new connection, listed once, and Save is offered
	tree = panel.render();
	const created = store.getState().data!.connections.find((connection) => connection.name === 'new-vectors');
	assert.ok(created);
	assert.equal(find(tree, (element) => element.type === ConnectionPanel), undefined);
	const me = find(tree, dropdown('Me'));
	assert.equal(propsOf(me, 'Me dropdown').value, created.id);
	assert.equal(findAll(me, (element) => element.type === 'option' && (element.props as AnyProps).value === created.id).length, 1);
	assert.ok(find(tree, button('Save')));

	// The page's next load lists it too: still selected, still listed once
	tree = panel.render({ connections: store.getState().data!.connections });
	const reloaded = find(tree, dropdown('Me'));
	assert.equal(propsOf(reloaded, 'Me dropdown').value, created.id);
	assert.equal(findAll(reloaded, (element) => element.type === 'option' && (element.props as AnyProps).value === created.id).length, 1);
});

test('a dirty panel asks before it discards; a clean one closes at once', async () => {
	const store = await loadedStore();
	let closed = 0;
	const panel = shallow(NodePanel, nodePanelProps(store, 'r5', () => closed++));
	let tree = panel.render();

	// Clean: Cancel closes, no question
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	assert.equal(closed, 1);
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);

	// Dirty: the panel tells the shell (its X and Escape ask too), and Cancel asks
	propsOf(find(tree, dropdown('Me')), 'Me dropdown').onChange({ target: { value: 'c3' } });
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, true);
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	const prompt = propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt');
	assert.equal(prompt.title, 'Discard changes?');
	assert.equal(closed, 1);

	// Keep Editing: the prompt goes, the edit stays
	prompt.onCancel();
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);
	assert.equal(propsOf(find(tree, dropdown('Me')), 'Me dropdown').value, 'c3');
	assert.equal(closed, 1);

	// Discard: the panel closes
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt').onConfirm();
	assert.equal(closed, 2);
});

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

test('Test checks the saved connection: disabled over unsaved edits, its verdict retired by an edit and by a save', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const prod = data.connections.find((connection) => connection.id === 'c3')!;
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;
	let closed = 0;
	const panel = shallow(ConnectionPanel, { type: qdrant, level: prod.level, connection: prod, ctx: data.ctx, actions: store.actions, onClose: () => closed++ });
	let tree = panel.render();

	// Unchanged: Test runs, and its pass shows
	const testButton = (): AnyProps => propsOf(find(tree, button('Test connection')), 'Test');
	assert.equal(testButton().disabled, false);
	testButton().onClick();
	await settle();
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === ConnectionTestView), 'verdict').result.ok, true);

	// A new key typed: the pass goes, Test waits for the save and says why
	const form = (): AnyProps => propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form');
	const edited = { ...form().config, apikey: 'bad-key-0000' };
	form().onChange(edited);
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConnectionTestView), undefined);
	assert.equal(testButton().disabled, true);
	assert.ok(findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length === 1);

	// A discard is asked for while it is dirty
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt').onCancel();
	tree = panel.render();
	assert.equal(closed, 0);

	// Saved (the form submits its validated values): open, clean, Test back, no verdict from before
	form().onSubmit(edited);
	await settle();
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, false);
	assert.equal(testButton().disabled, false);
	assert.equal(findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length, 0);
	assert.equal(find(tree, (element) => element.type === ConnectionTestView), undefined);
	assert.equal(closed, 0);
});

test('a connection that cannot be used says why in its panel, and its Delete removes it', async () => {
	// The team's Qdrant, saved before its type, as the server lists it
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const seed = seedFor('admin');
	const api = createMemoryAgentConnectionsApi({ ...seed, connections: (seed.connections ?? []).map((connection) => (connection.id === 'c4' ? { ...connection, problem } : connection)) });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const data = store.getState().data!;
	const broken = data.connections.find((connection) => connection.id === 'c4')!;
	let deleted = 0;
	const panel = shallow(ConnectionPanel, { type: data.types.find((type) => type.type === 'qdrant')!, level: broken.level, connection: broken, ctx: data.ctx, actions: store.actions, onDeleted: () => deleted++, onClose: () => undefined });
	let tree = panel.render();

	// Why, above its fields, in the warning tone
	const banner = propsOf(find(tree, (element) => element.type === Banner && (element.props as AnyProps).children === problem), 'problem banner');
	assert.equal(banner.variant, 'warning');

	// Delete, confirmed: the connection is gone, and the team's choice of it with it
	propsOf(find(tree, button('Delete')), 'Delete').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'delete confirmation').onConfirm();
	await settle();
	assert.equal(deleted, 1);
	assert.equal(store.getState().data!.connections.some((connection) => connection.id === 'c4'), false);
	assert.equal(nodeOf(store, 'dev:rag/my-rag.pipe', 'r3').node.choices.teams[DEV.id], undefined);
});

// =============================================================================
// THE KEY AGAIN
// =============================================================================

/** The server's refusal of a moved key without it (`rrext_credentials` `update`). */
const KEY_AGAIN_SENTENCE = "Changing url needs the key entered again: a connection's key goes only where it was entered for";

/**
 * Prod-vectors' panel over the store, with every update it sends recorded,
 * and the first one refused when asked to be.
 *
 * @param sendingFields - Qdrant's sending fields as `types` answers them; undefined for a server before them.
 * @param refuseFirst - Whether the server refuses the first update as a move without the key.
 * @returns The panel, what it sent, and its form's props now.
 */
async function keyPanel(sendingFields: string[] | undefined, refuseFirst: boolean) {
	const store = await loadedStore();
	const data = store.getState().data!;
	const prod = data.connections.find((connection) => connection.id === 'c3')!;
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;
	const type = sendingFields ? { ...qdrant, sendingFields } : qdrant;
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			sent.push(changes);
			if (refuseFirst && sent.length === 1) throw Object.assign(new Error(KEY_AGAIN_SENTENCE), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', requires: 'secretFields' });
			return store.actions.update(connectionId, changes);
		},
	};
	const panel = shallow(ConnectionPanel, { type, level: prod.level, connection: prod, ctx: data.ctx, actions, onClose: () => undefined });
	const form = (): INodeConfigFormProps => propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	const banner = (text: string): React.ReactElement | undefined => find(panel.render(), (element) => element.type === Banner && (element.props as AnyProps).variant === 'error' && (element.props as AnyProps).children === text);
	return { panel, sent, form, banner };
}

test('an edit moving where the key goes asks for the key at the key field, and sends it with the move', async () => {
	const { sent, form, banner } = await keyPanel(['url'], false);
	assert.deepEqual(form().notes, {});

	// The server moved: the key field says the key is needed again
	const moved = { ...form().config, url: 'https://other.example:6333' };
	form().onChange(moved);
	assert.deepEqual(form().notes, { apikey: 'Changing url needs the key entered again' });

	// Saved without it: nothing is sent, the banner says why, and the edit stays
	form().onSubmit(moved);
	await settle();
	assert.equal(sent.length, 0);
	assert.ok(banner('Changing url needs the key entered again'), 'no banner');
	assert.equal(form().config.url, 'https://other.example:6333');

	// The key typed (Replace, then the new key): the move and the key go together, and the panel comes back clean
	const typed = { ...moved, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://other.example:6333' }, secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://other.example:6333' } }]);
	assert.deepEqual(form().notes, {});
});

const REGION_WARNING = 'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint. Clear the custom endpoint to use the region.';

/**
 * The warning banner the panel shows, by its text.
 *
 * @param panel - The rendered panel.
 * @param text - The banner's text.
 * @returns The banner, when shown.
 */
const warningBanner = (panel: { render: () => React.ReactElement }, text: string): React.ReactElement | undefined =>
	find(panel.render(), (element) => element.type === Banner && (element.props as AnyProps).variant === 'warning' && (element.props as AnyProps).children === text);

test('a connection added with warnings stays to show them, its fields locked, and Done hands it to the opener', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;
	const handed: IConnection[] = [];
	const created: string[] = [];
	const tested: AnyProps[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		create: async (input) => {
			const connection = await store.actions.create(input);
			created.push(connection.id);
			return { ...connection, warnings: [REGION_WARNING] };
		},
		test: async (target) => (tested.push(target as AnyProps), { ok: true, message: 'reached' }),
	};
	const panel = shallow(ConnectionPanel, { type: qdrant, level: { kind: 'user' }, ctx: data.ctx, actions, onCreated: (connection: IConnection) => handed.push(connection), onClose: () => undefined });
	const form = (): INodeConfigFormProps => propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;

	propsOf(find(panel.render(), (element) => element.type === InputField), 'name').onChange({ target: { value: 'parse-eu' } });
	form().onSubmit({ url: 'https://q.example.com', apikey: 'new-key-0001' });
	await settle();

	// Added, and not yet handed back: the warning shows, the fields lock, and Done is the one verb
	assert.equal(handed.length, 0);
	assert.ok(warningBanner(panel, 'Added. ' + REGION_WARNING), 'no warning banner');
	assert.equal(form().disabled, true);
	const footer = propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').footer as React.ReactElement;
	assert.ok(button('Done')(footer), 'the footer is not Done');
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').dirty, false);

	// A second submit (the form is locked, but a stray Enter must not) creates nothing more
	form().onSubmit({ url: 'https://q.example.com', apikey: 'new-key-0001' });
	await settle();
	assert.equal(created.length, 1);

	// Test runs on the connection just added, by its id, not as an unsaved form
	propsOf(find(panel.render(), button('Test connection')), 'test').onClick();
	await settle();
	assert.deepEqual(tested, [{ connectionId: created[0] }]);

	// Done hands the added connection to the opener, as an add without warnings does at once
	(footer.props as AnyProps).onClick();
	assert.deepEqual(handed.map((connection) => [connection.name, connection.warnings]), [['parse-eu', [REGION_WARNING]]]);
});

test('with no opener to hand it to, Done and the panel close still close it', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;
	let closed = 0;
	const actions: IConnectionActions = {
		...store.actions,
		create: async (input) => ({ ...(await store.actions.create(input)), warnings: [REGION_WARNING] }),
	};
	const panel = shallow(ConnectionPanel, { type: qdrant, level: { kind: 'user' }, ctx: data.ctx, actions, onClose: () => closed++ });
	propsOf(find(panel.render(), (element) => element.type === InputField), 'name').onChange({ target: { value: 'parse-eu' } });
	(propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit({ url: 'https://q.example.com', apikey: 'new-key-0001' });
	await settle();

	const detail = propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel');
	((detail.footer as React.ReactElement).props as AnyProps).onClick();
	detail.onClose();
	assert.equal(closed, 2);
});

test('a save that stood with warnings shows them under the form; the next save without any clears them', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const prod = data.connections.find((connection) => connection.id === 'c3')!;
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;
	let warn = true;
	const actions: IConnectionActions = {
		...store.actions,
		update: async (connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			const saved = await store.actions.update(connectionId, changes);
			return warn ? { ...saved, warnings: [REGION_WARNING] } : saved;
		},
	};
	const panel = shallow(ConnectionPanel, { type: qdrant, level: prod.level, connection: prod, ctx: data.ctx, actions, onClose: () => undefined });
	const rename = async (name: string): Promise<void> => {
		propsOf(find(panel.render(), (element) => element.type === InputField), 'name').onChange({ target: { value: name } });
		(propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit({ ...(propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).config });
		await settle();
	};

	await rename('prod-2');
	assert.ok(warningBanner(panel, 'Saved. ' + REGION_WARNING), 'no warning banner');
	// The panel stays open on the saved connection, as any save does
	assert.ok(find(panel.render(), button('Cancel')), 'the edit footer is gone');

	warn = false;
	await rename('prod-3');
	assert.equal(warningBanner(panel, 'Saved. ' + REGION_WARNING), undefined);
});

test('an edit that moves nothing asks for no key', async () => {
	const { panel, sent, form } = await keyPanel(['url'], false);

	// A rename: no note, and no key sent
	propsOf(find(panel.render(), (element) => element.type === InputField), 'name').onChange({ target: { value: 'prod-2' } });
	assert.deepEqual(form().notes, {});
	form().onSubmit(form().config);
	await settle();
	assert.deepEqual(sent, [{ name: 'prod-2' }]);
});

test('the server’s refusal of a move without the key shows its sentence, keeps the edit, and asks for the key', async () => {
	// A server before sendingFields: the form asks for nothing, and the server refuses
	const { sent, form, banner } = await keyPanel(undefined, true);
	const moved = { ...form().config, url: 'https://other.example:6333' };
	form().onChange(moved);
	assert.deepEqual(form().notes, {});
	form().onSubmit(moved);
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://other.example:6333' } }]);

	// Its sentence on the form, in the banner and at the key field; the edit kept
	assert.ok(banner(KEY_AGAIN_SENTENCE), 'no banner with the server’s sentence');
	assert.deepEqual(form().notes, { apikey: KEY_AGAIN_SENTENCE });
	assert.equal(form().config.url, 'https://other.example:6333');

	// Saved again without the key: held here, not sent
	form().onSubmit(moved);
	await settle();
	assert.equal(sent.length, 1);

	// With the key: sent with the move
	const typed = { ...moved, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	assert.deepEqual(sent[1], { fields: { url: 'https://other.example:6333' }, secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://other.example:6333' } });
});

test('an optional key left blank sends none with a move: the refusal shows at the key field, the edit stays, and the typed key goes', async () => {
	// PostgreSQL, its password optional, as a server with sendingFields answers it; a connection holding a password
	const store = await loadedStore();
	const data = store.getState().data!;
	const postgres = { ...data.types.find((type) => type.type === 'postgres')!, sendingFields: ['host', 'port'] };
	const warehouse: IConnection = { id: 'p1', type: 'postgres', name: 'warehouse', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: { host: 'db.acme.io', port: 5432, user: 'reader' }, secretsSet: ['password'], status: 'active', canEdit: true };
	const sentence = "Changing host needs the key entered again: a connection's key goes only where it was entered for";

	// The server as T1 has it: a move without the key, of a row holding one, is refused
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (_connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			sent.push(changes);
			if (!changes.secretFields) throw Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.host', requires: 'secretFields' });
			return { ...warehouse, fields: { ...(changes.fields ?? warehouse.fields) } };
		},
	};
	const panel = shallow(ConnectionPanel, { type: postgres, level: warehouse.level, connection: warehouse, ctx: data.ctx, actions, onClose: () => undefined });
	const form = (): INodeConfigFormProps => propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;

	// The host moved: the optional password field says the key is needed again
	const moved = { ...form().config, host: 'db.attacker.example' };
	form().onChange(moved);
	assert.deepEqual(form().notes, { password: 'Changing host needs the key entered again' });

	// Left blank: the move goes with NO secretFields (nothing cleared); refused, its sentence shows at the key field and in the banner, the edit kept
	form().onSubmit(moved);
	await settle();
	assert.deepEqual(sent, [{ fields: { host: 'db.attacker.example', port: 5432, user: 'reader' } }]);
	assert.equal('secretFields' in sent[0], false);
	assert.ok(find(panel.render(), (element) => element.type === Banner && (element.props as AnyProps).variant === 'error' && (element.props as AnyProps).children === sentence), 'no banner with the server’s sentence');
	assert.deepEqual(form().notes, { password: sentence });
	assert.equal(form().config.host, 'db.attacker.example');

	// The password typed: it goes with the fields, and the panel comes back clean
	const typed = { ...moved, password: 'pw-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	assert.deepEqual(sent[1], { fields: { host: 'db.attacker.example', port: 5432, user: 'reader' }, secretFields: { password: 'pw-0001' }, destination: { host: 'db.attacker.example', port: 5432 } });
	assert.deepEqual(form().notes, {});
});

test('a key whose destination the server refuses: the panel loads the connection again, says where it points, shows the sentence, and the key is entered again', async () => {
	// Prod-vectors open in the panel, its type answering its sending field
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const data = store.getState().data!;
	const prod = data.connections.find((connection) => connection.id === 'c3')!;
	const qdrant = { ...data.types.find((type) => type.type === 'qdrant')!, sendingFields: ['url'] };
	const sentence = "This key would go elsewhere than you see: the connection's url is not what destination says. Load the connection again, check where it points, and enter the key again";

	// The server as 3fd05f7dd has it: a key stating a place the connection no longer sends to is refused, naming the field
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			sent.push(changes);
			if (sent.length === 1) throw Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'destination.url', fields: ['destination.url'], requires: 'destination' });
			return store.actions.update(connectionId, changes);
		},
	};
	const panel = shallow(ConnectionPanel, { type: qdrant, level: prod.level, connection: prod, ctx: data.ctx, actions, onClose: () => undefined });
	const form = (): INodeConfigFormProps => propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	const bannerOf = (variant: string, text: string): React.ReactElement | undefined => find(panel.render(), (element) => element.type === Banner && (element.props as AnyProps).variant === variant && (element.props as AnyProps).children === text);

	// Another member moves it after the panel loaded
	await api.updateConnection('c3', { fields: { url: 'https://moved.example:6333' } });

	// The owner enters a new key: it states where they see it go, the url as loaded
	const typed = { ...form().config, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://qdrant.acme.io:6333' } }]);

	// Refused: the panel loaded it again, says where it points now, and shows the server's sentence
	assert.ok(bannerOf('error', sentence), 'no banner with the server’s sentence');
	assert.ok(bannerOf('warning', 'Where it sends its key now: Server https://moved.example:6333'), 'no word of where it points now');
	assert.equal(form().config.url, 'https://moved.example:6333');

	// The typed key is not in the reloaded form: the key field shows the saved marker, no text
	assert.notEqual(typeof form().config.apikey, 'string');
	assert.deepEqual(form().heldSecrets, ['apikey']);
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').dirty, false);

	// Entered again, having seen where it goes: it states the new place, and goes
	const again = { ...form().config, apikey: 'new-key-0002' };
	form().onChange(again);
	form().onSubmit(again);
	await settle();
	assert.deepEqual(sent[1], { secretFields: { apikey: 'new-key-0002' }, destination: { url: 'https://moved.example:6333' } });
	assert.equal(bannerOf('warning', 'Where it sends its key now: Server https://moved.example:6333'), undefined);
});

test('a refused key whose reload fails is taken out of the form: the sentence and every other edit stay, and the key is entered again', async () => {
	// Before (CodeRabbit, #3745): a failed reload left the typed key in the form, so a later save sent it with an edited endpoint
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const data = store.getState().data!;
	const prod = data.connections.find((connection) => connection.id === 'c3')!;
	const qdrant = { ...data.types.find((type) => type.type === 'qdrant')!, sendingFields: ['url'] };
	const sentence = "This key would go elsewhere than you see: the connection's url is not what destination says. Load the connection again, check where it points, and enter the key again";
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (): Promise<IConnection> => {
			sent.push({});
			throw Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'destination.url', fields: ['destination.url'], requires: 'destination' });
		},
		// The reload fails: the server cannot be read
		refresh: async (): Promise<IConnection | undefined> => {
			throw new Error('The connections could not be read again');
		},
	};
	const panel = shallow(ConnectionPanel, { type: qdrant, level: prod.level, connection: prod, ctx: data.ctx, actions, onClose: () => undefined });
	const form = (): INodeConfigFormProps => propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;

	// A new key, with another edit beside it
	const typed = { ...form().config, apikey: 'new-key-0001', collection: 'edited' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.equal(sent.length, 1);

	// The typed key is gone; the other edit stays; the server's sentence is still shown
	assert.notEqual(typeof form().config.apikey, 'string');
	assert.equal(form().config.collection, 'edited');
	assert.ok(find(panel.render(), (element) => element.type === Banner && (element.props as AnyProps).variant === 'error' && (element.props as AnyProps).children === sentence), 'no banner with the server’s sentence');
});

// =============================================================================
// A RECONNECT
// =============================================================================

test('a reconnect whose connect arrives before its account (VS Code) keeps the open panel and its typed secret', async () => {
	// A store whose host identity and session the test drives
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const host = { identity: 'rod/acme' as string | null, sessionChanged: null as (() => void) | null };
	const store = createAgentConnectionsStore({
		getApi: () => api,
		identity: () => host.identity,
		onSessionChange: (listener) => {
			host.sessionChanged = listener;
			return () => {
				host.sessionChanged = null;
			};
		},
	});
	store.subscribe(() => undefined);
	await settle();

	// Settings shows the Connections landing, and Qdrant's row opened its page: the page, its body, the landing, the service page
	const entry = store.entries().find((candidate) => candidate.id === CONNECTIONS_LANDING_SECTION);
	assert.ok(entry);
	const pageTree = shallow(AgentConnectionsPage, { store, entry }).render();
	const bodyElement = find(pageTree, (element) => (element.props as AnyProps).store === store && (element.props as AnyProps).entry === entry);
	assert.ok(bodyElement);
	const body = shallow(bodyElement.type as (props: AnyProps) => React.ReactElement, bodyElement.props as AnyProps);
	const landing = shallow(LandingPage, propsOf(find(body.render(), (element) => element.type === LandingPage), 'landing') as React.ComponentProps<typeof LandingPage>);
	const qdrantRow = store.getState().data!.types.find((type) => type.type === 'qdrant')!;
	propsOf(find(landing.render(), (element) => element.type === LandingPageView), 'landing view').onOpen(qdrantRow);
	const serviceElement = find(landing.render(), (element) => element.type === ServicePage);
	const service = shallow(ServicePage, propsOf(serviceElement, 'service page') as React.ComponentProps<typeof ServicePage>);

	// prod-vectors opened for edit, and a new key typed into it
	const prod = store.getState().data!.connections.find((connection) => connection.id === 'c3')!;
	propsOf(find(service.render(), (element) => element.type === ServicePageView), 'service view').onEdit(prod);
	const panelElement = find(service.render(), (element) => element.type === ConnectionPanel);
	assert.equal(panelElement?.key, 'c3');
	const panel = shallow(ConnectionPanel, propsOf(panelElement, 'connection panel') as IConnectionPanelProps);
	const form = propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form');
	form.onChange({ ...form.config, apikey: 'typed-secret-9999' });
	panel.render();

	/** Draws the chain again as the store now is: the body, its landing, the service page, its panel; what each holds. */
	const draw = (): { service: boolean; panelKey: unknown; typed: unknown; dirty: unknown } => {
		const landingNow = find(body.render(), (element) => element.type === LandingPage);
		const serviceNow = landingNow ? find(landing.render(landingNow.props as AnyProps), (element) => element.type === ServicePage) : undefined;
		if (!serviceNow) return { service: false, panelKey: undefined, typed: undefined, dirty: undefined };
		const panelNow = find(service.render(serviceNow.props as AnyProps), (element) => element.type === ConnectionPanel);
		if (!panelNow) return { service: true, panelKey: undefined, typed: undefined, dirty: undefined };
		const tree = panel.render(panelNow.props as AnyProps);
		return { service: true, panelKey: panelNow.key, typed: propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form').config.apikey, dirty: propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty };
	};
	const kept = { service: true, panelKey: 'c3', typed: 'typed-secret-9999', dirty: true };
	assert.deepEqual(draw(), kept);

	// Every state the store passes through draws the same page, panel and secret
	const seen: Array<ReturnType<typeof draw>> = [];
	store.subscribe(() => seen.push(draw()));

	// The connection dropped and came back: connected, its account not known yet
	host.identity = null;
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	await settle();
	// The account arrives as the same person: a reload in place
	host.identity = 'rod/acme';
	host.sessionChanged();
	await settle();

	assert.ok(seen.length > 0);
	for (const state of seen) assert.deepEqual(state, kept);
	assert.deepEqual(draw(), kept);
	assert.equal(store.getState().data?.identity, 'rod/acme');
});

// =============================================================================
// THE CONNECTIONS LANDING
// =============================================================================

test('Add Connection asks for the service first, shows its fields once picked, and adds the person’s own connection', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });
	let tree = landing.render();

	// The header's Add Connection opens the panel: every service on offer, at the person's own level
	propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').onAdd();
	tree = landing.render();
	const panelProps = propsOf(find(tree, (element) => element.type === ConnectionPanel), 'add panel') as IConnectionPanelProps;
	assert.deepEqual(panelProps.level, { kind: 'user' });
	assert.equal(panelProps.services, data.types);
	assert.equal(panelProps.type, undefined);
	const panel = shallow(ConnectionPanel, panelProps);
	let form = panel.render();

	// The Service field comes first, offering every service by label; no fields, no Test, until one is picked
	assert.deepEqual(findAll(form, (element) => element.type === PropertyField).map((element) => (element.props as AnyProps).title), ['Service', 'Name']);
	const service = (): AnyProps => propsOf(find(form, (element) => element.type === EnumWidget), 'Service field');
	assert.deepEqual(service().options.map(([, label]: [unknown, string]) => label), ['Google', 'OpenAI', 'PostgreSQL', 'Qdrant']);
	assert.equal(service().value, undefined);
	assert.equal(find(form, (element) => element.type === NodeConfigForm), undefined);
	assert.equal(find(form, button('Test connection')), undefined);
	assert.equal(propsOf(find(form, (element) => element.type === DetailPanel), 'panel').title, 'New connection');

	// Picked: that service's fields, as the panel builds them; another pick replaces them
	const fieldNames = (): string[] => propsOf(find(form, (element) => element.type === NodeConfigForm), 'fields').schema.properties.map((property: { name: string }) => property.name);
	service().onChange('openai');
	form = panel.render();
	assert.deepEqual(fieldNames(), ['apikey']);
	service().onChange('qdrant');
	form = panel.render();
	assert.deepEqual(fieldNames(), ['url', 'apikey']);
	assert.equal(propsOf(find(form, (element) => element.type === DetailPanel), 'panel').title, 'New Qdrant connection');
	assert.ok(find(form, button('Test connection')));

	// Named and added (the form submits its validated values): the person's own Qdrant connection
	propsOf(find(form, (element) => element.type === InputField), 'name').onChange({ target: { value: 'my-vectors' } });
	form = panel.render();
	propsOf(find(form, (element) => element.type === NodeConfigForm), 'fields').onSubmit({ url: 'https://mine.example:6333', apikey: 'my-key-1234' });
	await settle();
	const created = store.getState().data!.connections.find((connection) => connection.name === 'my-vectors');
	assert.ok(created);
	assert.equal(created.type, 'qdrant');
	assert.deepEqual(created.level, { kind: 'user' });

	// The landing closed its panel, and the Qdrant row counts it
	tree = landing.render({ connections: store.getState().data!.connections });
	assert.equal(find(tree, (element) => element.type === ConnectionPanel), undefined);
	const rows = propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').rows as Array<{ type: { label: string }; count: number }>;
	assert.equal(rows.find((row) => row.type.label === 'Qdrant')?.count, 5);
});

test('a service row opens that service’s page, and its way back comes back', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;

	// The row opens the existing service page, with its level cards' own Add, and a way back
	propsOf(find(landing.render(), (element) => element.type === LandingPageView), 'landing view').onOpen(qdrant);
	const page = propsOf(find(landing.render(), (element) => element.type === ServicePage), 'service page');
	assert.equal(page.type, qdrant);
	assert.equal(page.connections, data.connections);
	page.onBack();
	assert.ok(find(landing.render(), (element) => element.type === LandingPageView));
	assert.equal(find(landing.render(), (element) => element.type === ServicePage), undefined);
});

/**
 * The landing view's Other services rows, drawn from the props the landing
 * gave it (the view holds no state, so its function is called as is).
 *
 * @param tree - The landing's tree.
 * @returns The rows' props, keyed by type.
 */
function otherRowsOf(tree: React.ReactElement): Map<string, AnyProps> {
	const view = LandingPageView(propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view') as React.ComponentProps<typeof LandingPageView>);
	const card = find(view, (element) => element.type === AcCard && ((element.props as AnyProps).header?.props as AnyProps | undefined)?.children === OTHER_SERVICES);
	const rows = card ? findAll(card, (element) => element.type === OpenableRow) : [];
	return new Map(rows.map((row) => [String(row.key), row.props as AnyProps]));
}

test('Other services opens a service with no connection on its page; a connection added there moves it to Services', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });

	// The admin has no PostgreSQL connection: it is the one other service, with Open
	const others = otherRowsOf(landing.render());
	assert.deepEqual([...others.keys()], ['postgres']);
	assert.equal(others.get('postgres')!.actionLabel, 'Open');

	// Open reaches its service page, with every level card the admin manages
	others.get('postgres')!.onOpen();
	const page = propsOf(find(landing.render(), (element) => element.type === ServicePage), 'service page');
	assert.equal(page.type, data.types.find((type) => type.type === 'postgres'));
	const service = shallow(ServicePage, page as React.ComponentProps<typeof ServicePage>);
	const view = ServicePageView(propsOf(find(service.render(), (element) => element.type === ServicePageView), 'service view') as React.ComponentProps<typeof ServicePageView>);
	const headings = findAll(view, (element) => element.type === AcCard).map((card) => ((card.props as AnyProps).header.props as AnyProps).children);
	assert.deepEqual(headings, ['My connections', 'Team Development connections', 'Team Data Science connections', 'Workspace connections']);

	// A connection to it: back on the landing, PostgreSQL is a service with one connection and Other services is gone
	await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'warehouse', fields: { host: 'db.acme.io' }, secretFields: { password: 'pw-1234' } });
	await settle();
	page.onBack();
	const tree = landing.render({ connections: store.getState().data!.connections });
	const rows = propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').rows as Array<{ type: { type: string }; count: number }>;
	assert.equal(rows.find((row) => row.type.type === 'postgres')?.count, 1);
	assert.equal(otherRowsOf(tree).size, 0);
});

test('a team admin who has never connected a service adds the team’s first connection to it from Other services', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('teamAdmin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const data = store.getState().data!;
	assert.equal(data.connections.some((connection) => connection.type === 'postgres'), false);
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });

	// PostgreSQL's row under Other services opens its page: the team admin's own card and their team's, no workspace card
	otherRowsOf(landing.render()).get('postgres')!.onOpen();
	const page = propsOf(find(landing.render(), (element) => element.type === ServicePage), 'service page');
	const service = shallow(ServicePage, page as React.ComponentProps<typeof ServicePage>);
	const view = ServicePageView(propsOf(find(service.render(), (element) => element.type === ServicePageView), 'service view') as React.ComponentProps<typeof ServicePageView>);
	const cards = findAll(view, (element) => element.type === AcCard);
	assert.deepEqual(cards.map((card) => ((card.props as AnyProps).header.props as AnyProps).children), ['My connections', 'Team Development connections']);

	// The team card's own Add opens the connection panel at the team's level
	const teamCard = cards[1];
	propsOf(find(teamCard, (element) => element.type === AcButton && (element.props as AnyProps).children === '+ Add Connection'), 'team Add').onClick();
	const panelProps = propsOf(find(service.render(), (element) => element.type === ConnectionPanel), 'add panel') as IConnectionPanelProps;
	assert.deepEqual(panelProps.level, { kind: 'team', teamId: DEV.id });
	assert.equal(panelProps.type?.type, 'postgres');

	// Named and added: the team's first PostgreSQL connection
	const panel = shallow(ConnectionPanel, panelProps);
	let form = panel.render();
	propsOf(find(form, (element) => element.type === InputField), 'name').onChange({ target: { value: 'team-warehouse' } });
	form = panel.render();
	propsOf(find(form, (element) => element.type === NodeConfigForm), 'fields').onSubmit({ host: 'db.dev.io', port: 5432, user: 'dev', password: 'pw-5678' });
	await settle();
	const created = store.getState().data!.connections.find((connection) => connection.name === 'team-warehouse');
	assert.ok(created);
	assert.equal(created.type, 'postgres');
	assert.deepEqual(created.level, { kind: 'team', teamId: DEV.id });

	// Back on the landing, PostgreSQL has left Other services for Services
	page.onBack();
	const tree = landing.render({ connections: store.getState().data!.connections });
	assert.equal(otherRowsOf(tree).has('postgres'), false);
	const rows = propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').rows as Array<{ type: { type: string }; count: number }>;
	assert.equal(rows.find((row) => row.type.type === 'postgres')?.count, 1);
});

/**
 * The credential types as the engine resolves them: the snapshot the egress
 * tests run on, written by the engine alone (R269: a type with regions gets
 * its region field there).
 */
const ENGINE_TYPES = JSON.parse(readFileSync(new URL('../../../../ai/tests/ai/credentials/credential_types.json', import.meta.url), 'utf8')) as Record<string, { label: string; description: string; properties: unknown[] }>;

test('a connection of a type with regions picks its region in an enum field, the first its default', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;

	// The real Baidu Qianfan type, as the server's types answer hands it to the seam
	const qianfan = ENGINE_TYPES.qianfan;
	const [type] = typesFromServer([{ type: 'qianfan', label: qianfan.label, description: qianfan.description, fields: qianfan.properties } as unknown as CredentialTypeInfo]);
	const panel = shallow(ConnectionPanel, { type, level: { kind: 'user' }, ctx: data.ctx, actions: store.actions, onClose: () => undefined });
	const formProps = propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'fields') as INodeConfigFormProps;

	// The form draws the region as it draws any enum field: its regions by label, in order, the first shown as the default
	const render = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: unknown) => React.ReactElement }).render;
	const form = shallow((props: INodeConfigFormProps) => render(props, null), formProps);
	const fields = findAll(form.render(), (element) => element.type === PropertyField);
	assert.deepEqual(fields.map((field) => (field.props as AnyProps).title), ['API key', 'Region']);
	assert.equal(propsOf(fields[1], 'Region field').required, false);
	const region = propsOf(find(fields[1], (element) => element.type === EnumWidget), 'Region enum');
	assert.deepEqual(region.options, [['china', 'China (mainland)'], ['global', 'International']]);
	assert.equal(region.value, 'china');
	assert.equal(region.ghost, true);
});

// =============================================================================
// THE CLOSED SECTION'S BADGE
// =============================================================================

test('the closed section’s badge counts the agents’ nodes needing attention; the landing adds nothing', async () => {
	const store = await loadedStore();
	const source = agentConnectionsSource(store);
	assert.equal(source.id, AGENT_CONNECTIONS_SOURCE_ID);

	/**
	 * What the group FEEDS the closed section: its members' counts, summed,
	 * and their severities.
	 *
	 * @returns The total and the severities.
	 */
	const badge = (): { total: number; severity: Set<string | undefined> } => {
		const counted = source.getSections().filter((section) => section.count !== undefined);
		return { total: counted.reduce((sum, section) => sum + (section.count ?? 0), 0), severity: new Set(counted.map((section) => section.severity)) };
	};
	/**
	 * What the closed section shows: the group header of the settings page's
	 * own nav (buildSettingsNav, Step 4), which totals its members' counts and
	 * takes their error severity.
	 *
	 * @returns The header's count and severity.
	 */
	const header = (): { count: number | undefined; severity: string | undefined } => {
		const entry = buildSettingsNav(source.getSections()).entries.find((candidate) => candidate.id === `group:${AGENT_CONNECTIONS_GROUP.id}`);
		return { count: entry?.count, severity: entry?.severity };
	};
	/** The sections with a count, as `title count`. */
	const counts = (): string[] => source.getSections().flatMap((section) => (section.count !== undefined ? [`${section.title} ${section.count}`] : []));

	// Every section folds under the one group: the landing first, with no count; three agents each have a node needing attention
	assert.ok(source.getSections().every((section) => section.group?.id === AGENT_CONNECTIONS_GROUP.id));
	assert.equal(source.getSections()[0].title, 'Connections');
	assert.equal(source.getSections()[0].count, undefined);
	assert.deepEqual(badge(), { total: 3, severity: new Set(['error']) });
	assert.deepEqual(header(), { count: 3, severity: 'error' });
	assert.deepEqual(counts(), ['Docs search 1', 'Email pipeline 1', 'Sales report 1']);

	// One fixed through the store: the badge follows
	await store.actions.saveChoices(DOCS, 'r5', [{ level: { kind: 'user' }, connectionId: 'c3' }]);
	assert.deepEqual(badge(), { total: 2, severity: new Set(['error']) });
	assert.deepEqual(header(), { count: 2, severity: 'error' });
	assert.deepEqual(counts(), ['Email pipeline 1', 'Sales report 1']);
});

// =============================================================================
// A STORAGE CONNECTION'S REACH
// =============================================================================

/** The reach's field frame: its label and help line. */
const everyScopeField = (element: React.ReactElement): boolean => element.type === PropertyField && (element.props as AnyProps).id === 'rr-connection-every-scope';

test('a storage connection turns its reach on or off: off, named buckets; on, every one in the account, saved as "*"', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const level = data.connections[0].level;
	const fields = [
		{ name: 'endpoint', path: 'endpoint', type: 'string', title: 'Endpoint' },
		{ name: 'scopes', path: 'scopes', type: 'array', title: 'Buckets', item: { name: 'bucket', type: 'string', title: 'Bucket' } },
	] as unknown as IConnectionType['fields'];
	const buckets: IConnectionType = { type: 's3', label: 'Amazon S3', fields, scopePatterns: true };
	const created: AnyProps[] = [];
	const actions = { ...store.actions, create: async (input: AnyProps) => (created.push(input), data.connections[0]) } as unknown as IConnectionPanelProps['actions'];
	const panel = shallow(ConnectionPanel, { type: buckets, level, ctx: data.ctx, actions, onClose: () => undefined });
	let tree = panel.render();

	// Off first (the shell's checkbox, in its field frame with the label and help line), the bucket list among the form's fields
	const field = (): AnyProps => propsOf(find(tree, everyScopeField), 'reach field');
	const toggle = (): AnyProps => propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle');
	const form = (): AnyProps => propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form');
	const paths = (): string[] => form().schema.properties.map((property: AnyProps) => property.path);
	assert.equal(toggle().value, false);
	assert.equal(field().title, 'Every bucket in the account');
	assert.equal(field().description, 'This connection may reach any bucket the key can. Leave off to list buckets.');
	assert.equal(toggle().describedBy, 'rr-connection-every-scope-help');
	assert.deepEqual(paths(), ['endpoint', 'scopes']);
	form().onChange({ endpoint: 'https://s3.example.com', scopes: ['logs-*'] });
	tree = panel.render();

	// On: the list goes, the label and help stay, and the save sends "*"
	toggle().onChange(true);
	tree = panel.render();
	assert.equal(toggle().value, true);
	assert.deepEqual(paths(), ['endpoint']);
	assert.equal(findAll(tree, everyScopeField).length, 1);
	propsOf(find(tree, (element) => element.type === InputField), 'name').onChange({ target: { value: 'all-buckets' } });
	tree = panel.render();
	form().onSubmit({ endpoint: 'https://s3.example.com' });
	await settle();
	assert.equal(created.length, 1);
	assert.deepEqual(created[0].fields.scopes, ['*']);

	// Off again: the buckets it named before come back, in the list
	toggle().onChange(false);
	tree = panel.render();
	assert.equal(toggle().value, false);
	assert.deepEqual(form().config.scopes, ['logs-*']);
	assert.deepEqual(paths(), ['endpoint', 'scopes']);
});

test('a saved storage connection holding "*" opens with every container on; a type that takes no patterns has no toggle', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const saved = data.connections[0];
	const fields = [
		{ name: 'scopes', path: 'scopes', type: 'array', title: 'Containers', item: { name: 'container', type: 'string', title: 'Container' } },
	] as unknown as IConnectionType['fields'];
	const containers: IConnectionType = { type: 'azure_blob', label: 'Azure Blob Storage', fields, scopePatterns: true };
	const holding = { ...saved, type: 'azure_blob', fields: { scopes: ['*'] } };
	let tree = shallow(ConnectionPanel, { type: containers, level: saved.level, connection: holding, ctx: data.ctx, actions: store.actions, onClose: () => undefined }).render();
	assert.equal(propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle').value, true);
	const field = propsOf(find(tree, everyScopeField), 'reach field');
	assert.equal(field.title, 'Every container in the account');
	assert.equal(field.description, 'This connection may reach any container the key can. Leave off to list containers.');

	// Without scopePatterns: no toggle, the list as before
	tree = shallow(ConnectionPanel, { type: { ...containers, scopePatterns: undefined }, level: saved.level, connection: holding, ctx: data.ctx, actions: store.actions, onClose: () => undefined }).render();
	assert.equal(find(tree, (element) => element.type === BooleanWidget), undefined);
	assert.equal(find(tree, everyScopeField), undefined);
});

test('turning every bucket off brings back the buckets a saved connection names beside "*", and any a save came back with', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const saved = data.connections[0];
	const fields = [{ name: 'scopes', path: 'scopes', type: 'array', title: 'Buckets', item: { name: 'bucket', type: 'string', title: 'Bucket' } }] as unknown as IConnectionType['fields'];
	const buckets: IConnectionType = { type: 's3', label: 'Amazon S3', fields, scopePatterns: true };
	const toggle = (tree: React.ReactElement): AnyProps => propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle');
	const form = (tree: React.ReactElement): AnyProps => propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form');

	// Saved holding logs-* and every bucket (CodeRabbit #3742): off names logs-*, so a save does not take it away
	const both = { ...saved, type: 's3', fields: { scopes: ['logs-*', '*'] }, grants: ['logs-*', '*'] };
	const opened = shallow(ConnectionPanel, { type: buckets, level: saved.level, connection: both, ctx: data.ctx, actions: store.actions, onClose: () => undefined });
	let tree = opened.render();
	assert.equal(toggle(tree).value, true);
	toggle(tree).onChange(false);
	tree = opened.render();
	assert.deepEqual(form(tree).config.scopes, ['logs-*']);

	// Saved naming logs, turned on and saved while photos was allowed elsewhere: the server keeps photos, and off shows it beside logs
	const logs = { ...saved, type: 's3', fields: { scopes: ['logs'] }, grants: ['logs'] };
	const sent: AnyProps[] = [];
	const actions = { ...store.actions, update: async (_id: string, changes: AnyProps) => (sent.push(changes), { ...logs, fields: { scopes: ['*', 'photos'] }, grants: ['*', 'photos'] }) } as unknown as IConnectionPanelProps['actions'];
	const panel = shallow(ConnectionPanel, { type: buckets, level: saved.level, connection: logs, ctx: data.ctx, actions, onClose: () => undefined });
	tree = panel.render();
	toggle(tree).onChange(true);
	tree = panel.render();
	form(tree).onSubmit({});
	await settle();
	tree = panel.render();
	assert.deepEqual(sent[0].fields.scopes, ['*']);
	assert.equal(toggle(tree).value, true);
	toggle(tree).onChange(false);
	tree = panel.render();
	assert.deepEqual(form(tree).config.scopes, ['logs', 'photos']);
});

test('typing "*" into the bucket list keeps the unsaved buckets named before it, for turning every bucket off', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const saved = data.connections[0];
	const fields = [{ name: 'scopes', path: 'scopes', type: 'array', title: 'Buckets', item: { name: 'bucket', type: 'string', title: 'Bucket' } }] as unknown as IConnectionType['fields'];
	const buckets: IConnectionType = { type: 's3', label: 'Amazon S3', fields, scopePatterns: true };
	const toggle = (tree: React.ReactElement): AnyProps => propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle');
	const form = (tree: React.ReactElement): AnyProps => propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form');

	// A new connection (CodeRabbit #3742 round 4): logs typed, never saved, then "*" typed beside it
	const panel = shallow(ConnectionPanel, { type: buckets, level: saved.level, ctx: data.ctx, actions: store.actions, onClose: () => undefined });
	let tree = panel.render();
	form(tree).onChange({ scopes: ['logs'] });
	tree = panel.render();
	form(tree).onChange({ scopes: ['logs', '*'] });
	tree = panel.render();
	assert.equal(toggle(tree).value, true);
	// Turning every bucket off names logs again, though no save ever held it
	toggle(tree).onChange(false);
	tree = panel.render();
	assert.deepEqual(form(tree).config.scopes, ['logs']);
});

// =============================================================================
// TEST FOR THIS NODE
// =============================================================================

test('Test for this node tests the connection the node uses, for what it reaches, on demand', async () => {
	const store = await loadedStore();
	const sent: AnyProps[] = [];
	const answer = {
		ok: false,
		message: 'failed: pgvector is not installed in sales',
		results: [
			{ scope: 'sales', tier: 'write' as const, ok: false, message: 'pgvector is not installed in sales', pgvector: false },
			{ scope: 'sales', tier: 'read' as const, ok: true, message: 'the read-only user logged in and ran SELECT 1; pgvector is not installed', pgvector: false },
		],
	};
	const actions = { ...store.actions, test: async (target: AnyProps) => (sent.push(target), answer) } as unknown as INodePanelProps['actions'];
	const props = nodePanelProps(store, 'r5', () => undefined);
	const chosen = { ...props.node, choices: { ...props.node.choices, user: 'c3' } };

	// Nothing chosen: no connection to test, so no verb
	assert.equal(find(shallow(NodePanel, { ...props, actions }).render(), button('Test for this node')), undefined);

	// The node's own choice: the verb, on demand, for the node's own targets
	const panel = shallow(NodePanel, { ...props, node: chosen, actions });
	let tree = panel.render();
	propsOf(find(tree, button('Test for this node')), 'Test for this node').onClick();
	await settle();
	tree = panel.render();
	assert.deepEqual(sent, [{ connectionId: 'c3', scopes: chosen.scopes }]);
	assert.deepEqual(propsOf(find(tree, (element) => element.type === ConnectionTestView), 'outcome').result, answer);
	// The server has not recorded the node's component yet: what the node needs is not checked, and it says so
	assert.ok(findAll(tree, (element) => (element.props as AnyProps).children === 'Run the agent once to check what this node needs.').length === 1);

	// With the component recorded, the Test runs for the node and the note goes
	const known = shallow(NodePanel, { ...props, node: { ...chosen, provider: 'store_postgres' }, actions });
	tree = known.render();
	propsOf(find(tree, button('Test for this node')), 'Test for this node').onClick();
	await settle();
	tree = known.render();
	assert.deepEqual(sent[1], { connectionId: 'c3', scopes: chosen.scopes, node: 'store_postgres' });
	assert.equal(findAll(tree, (element) => (element.props as AnyProps).children === 'Run the agent once to check what this node needs.').length, 0);
});

test('a test result lists each database and tier, the read-only user apart', () => {
	const result = {
		ok: true,
		results: [
			{ scope: 'sales', tier: 'write' as const, ok: true, message: "the connection's user logged in and ran SELECT 1; pgvector is installed", pgvector: true },
			{ scope: 'sales', tier: 'read' as const, ok: false, message: 'The database refused the login (SQLSTATE 28P01)' },
		],
	};
	const tree = shallow(ConnectionTestView, { typeLabel: 'PostgreSQL', result }).render();
	const lines = findAll(tree, (element) => element.type === 'span').map((element) => (element.props as AnyProps).children);
	assert.ok(lines.includes("sales: the connection's user logged in and ran SELECT 1; pgvector is installed"));
	assert.ok(lines.includes('sales (read-only user): The database refused the login (SQLSTATE 28P01)'));
	assert.equal(testRowWords({ ok: true, message: 'HTTP 200' }), 'HTTP 200');
});

// =============================================================================
// REMOVING A HELD OPTIONAL SECRET
// =============================================================================

test('a held optional secret is removed on save, said above the form until then, and Undo puts it back', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions: store.actions, onClose: () => undefined });
	panel.render();
	await settle();
	let tree = panel.render();

	// The server says it holds the password, which is optional: the form offers Remove for it
	let form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	assert.deepEqual(form.heldSecrets, ['password']);
	assert.deepEqual(form.removableSecrets, ['password']);

	// Removed: said above the form, with Undo; Undo puts it back
	form.onHeldSecretsChange!([]);
	tree = panel.render();
	const banner = find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info');
	assert.ok(banner, 'no removal banner');
	propsOf(find(tree, button('Undo')), 'Undo').onClick();
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info'), undefined);

	// Removed again and saved: the server holds none, and the form reads that back
	form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	form.onHeldSecretsChange!([]);
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h' });
	await settle();
	assert.deepEqual(api.secretsOf(created.id), {});
	// The held list is read again after the save: once that read answers, the form holds none
	panel.render();
	await settle();
	tree = panel.render();
	assert.deepEqual((propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).heldSecrets, []);
});

test('with no way to read which secrets are held, the form offers no Remove', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db2', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const { held: _held, ...withoutHeld } = store.actions;
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions: withoutHeld, onClose: () => undefined });
	panel.render();
	await settle();
	const form = propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	assert.deepEqual(form.removableSecrets, []);
});

/**
 * A read of what is held that answers only when the test says, for the
 * cases where it answers late, never, or not at all.
 */
function heldOnCue(read: (connectionId: string) => Promise<IConnection | undefined>) {
	let cue: { resolve: () => void; reject: (error: Error) => void } | null = null;
	let mode: 'through' | 'held' = 'through';
	return {
		/** Reads that follow wait for answer() or fail(). */
		hold: () => {
			mode = 'held';
		},
		answer: () => cue?.resolve(),
		fail: () => cue?.reject(new Error('the server did not answer')),
		read: (connectionId: string): Promise<IConnection | undefined> => {
			if (mode === 'through') return read(connectionId);
			return new Promise((resolve, reject) => {
				cue = { resolve: () => void read(connectionId).then(resolve, reject), reject };
			});
		},
	};
}

test('a removed secret typed again is replaced on save, so the removal banner leaves it out', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db3', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions: store.actions, onClose: () => undefined });
	panel.render();
	await settle();
	let tree = panel.render();

	// Removed: the banner says so
	let form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	form.onHeldSecretsChange!([]);
	tree = panel.render();
	assert.ok(find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info'), 'no removal banner');

	// Failing first: typed again, the save replaces it (secretFields) rather than removing it, so no banner says removed
	form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	form.onChange!({ host: 'h', password: 'pw-new-87654321' });
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info'), undefined);
});

test('a removal the save confirmed stays removed while the held list is read again, and when that read fails', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db4', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const held = heldOnCue(store.actions.held!);
	// The SDK answers an update with the type's declared secrets (sdkApi), not what is held
	const actions = { ...store.actions, held: held.read, update: async (id: string, changes: IUpdateConnectionInput) => ({ ...(await store.actions.update(id, changes)), secretsSet: ['password'] }) };
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions, onClose: () => undefined });
	panel.render();
	await settle();
	let tree = panel.render();

	// Removed and saved, the read after the save still out
	held.hold();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onHeldSecretsChange!([]);
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h' });
	await settle();
	assert.deepEqual(api.secretsOf(created.id), {});
	panel.render();
	await settle();
	tree = panel.render();
	// Failing first: the form showed the password saved, and offered Remove for it, until the read answered
	let form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	assert.deepEqual(form.heldSecrets, []);
	assert.deepEqual(form.removableSecrets, []);

	// The read fails: the declared secrets stand in, less the one the server removed
	held.fail();
	await settle();
	tree = panel.render();
	form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	assert.deepEqual(form.heldSecrets, []);
});

test('a removal made while the held list is read again after a save stays in the form when that read answers', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db5', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const held = heldOnCue(store.actions.held!);
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions: { ...store.actions, held: held.read }, onClose: () => undefined });
	panel.render();
	await settle();
	let tree = panel.render();

	// A save of the name alone, its read of what is held still out
	held.hold();
	propsOf(find(tree, (element) => element.type === InputField), 'name').onChange({ target: { value: 'db5-renamed' } });
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();

	// Removed meanwhile, then the read answers that the password is held
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onHeldSecretsChange!([]);
	panel.render();
	held.answer();
	await settle();
	tree = panel.render();
	// Failing first: the answer's new list made the form show the password saved again while the save would remove it
	const form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	assert.deepEqual(form.heldSecrets, []);
	assert.ok(find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info'), 'no removal banner');
});

test('a removal made while the held list is read again is still sent when that read fails', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db6', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const held = heldOnCue(store.actions.held!);
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions: { ...store.actions, held: held.read }, onClose: () => undefined });
	panel.render();
	await settle();
	let tree = panel.render();

	// A save of the name alone, its read of what is held still out; the password removed meanwhile
	held.hold();
	propsOf(find(tree, (element) => element.type === InputField), 'name').onChange({ target: { value: 'db6-renamed' } });
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onHeldSecretsChange!([]);
	panel.render();

	// The read fails: failing first, the removal was dropped with it, so the next save sent nothing and the server kept it
	held.fail();
	await settle();
	tree = panel.render();
	assert.ok(find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info'), 'the removal banner went');
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h' });
	await settle();
	assert.deepEqual(api.secretsOf(created.id), {});
});

test('a secret saved again after its removal shows as held while the held list is read again', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db7', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const data = store.getState().data!;
	const pg = data.types.find((type) => type.type === 'postgres')!;
	const held = heldOnCue(store.actions.held!);
	const panel = shallow(ConnectionPanel, { type: pg, level: created.level, connection: created, ctx: data.ctx, actions: { ...store.actions, held: held.read }, onClose: () => undefined });
	panel.render();
	await settle();
	let tree = panel.render();

	// Removed and saved, every read of what is held after it still out
	held.hold();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onHeldSecretsChange!([]);
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();
	assert.deepEqual((propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).heldSecrets, []);

	// Typed again and saved: failing first, the form went on showing none held until a read answered
	let form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	form.onChange!({ host: 'h', password: 'pw-new-87654321' });
	tree = panel.render();
	(propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps).onSubmit!({ host: 'h', password: 'pw-new-87654321' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-new-87654321' });
	form = propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;
	assert.deepEqual(form.heldSecrets, ['password']);
});
