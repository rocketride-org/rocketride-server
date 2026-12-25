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
 * node:test suite for the node screen's Connection field (ConnectionField),
 * over a store on the in-memory seam: one row per name available for the
 * type with View (someone else's) or Edit (one the person may change), then
 * "Add connection…"; the trigger's words and its wrong state; choosing a row;
 * a read-only canvas; a node that takes only some credential modes. Drawn by
 * a shallow render (util/testShallow). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { Button } from '../../components/button/Button';
import { SelectMenu } from '../../components/select-menu/SelectMenu';
import type { ISelectMenuProps } from '../../components/select-menu/SelectMenu';
import { find, shallow } from '../../util/testShallow';

import type { ConnectionPaneRequest } from './api';
import { ConnectionFieldOver } from './ConnectionField';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { sampleFor, sampleWithModes } from './sampleWorkspace';
import { createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore } from './store';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A store over the sample workspace, loaded, as its member sees it.
 *
 * @returns The store.
 */
async function memberStore(): Promise<AgentConnectionsStore> {
	const api = createMemoryAgentConnectionsApi(sampleFor('member'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return store;
}

/**
 * The field for a type and value, with what it hands back recorded.
 *
 * @param store - The store.
 * @param type - The node's credential type.
 * @param value - The name the node gives.
 * @param readOnly - A read-only canvas.
 * @returns Its tree, and the names and pane requests it handed back.
 */
function field(store: AgentConnectionsStore, type: string, value: string | undefined, readOnly = false, description?: string) {
	const changed: string[] = [];
	const opened: ConnectionPaneRequest[] = [];
	const tree = shallow(ConnectionFieldOver, { store, type, value, onChange: (name: string) => changed.push(name), onOpenPane: (request: ConnectionPaneRequest) => opened.push(request), readOnly, ...(description ? { description } : {}) }).render();
	// The field frame holds the control; the shallow finder would read SelectMenu's `footer` (verbs, not elements) as children
	const control = (tree.props as { children?: React.ReactElement }).children;
	const menu = control?.type === SelectMenu ? (control.props as ISelectMenuProps) : undefined;
	return { tree, menu, changed, opened };
}

// =============================================================================
// ROWS
// =============================================================================

test('one row per name available, labelled name · whose, with Edit on one the person may change', async () => {
	const store = await memberStore();
	const { menu, opened } = field(store, 'anthropic', 'claude');
	assert.ok(menu);
	// Claude at three levels is one name: the person's own, which the name finds
	assert.deepEqual(
		menu.options.map((option) => [option.label, option.selected, option.action?.label]),
		[['Claude · mine', true, 'Edit']],
	);
	assert.equal(menu.value, 'Claude · mine');
	assert.equal(menu.invalid, false);
	menu.options[0].action!.onClick();
	assert.deepEqual(opened, [{ mode: 'edit', connectionId: 'c1' }]);
});

test('someone else connection has View', async () => {
	const store = await memberStore();
	const { menu, opened } = field(store, 'qdrant', 'team-vectors');
	assert.deepEqual(
		menu!.options.map((option) => [option.label, option.action?.label]),
		[['team-vectors · Development', 'View']],
	);
	menu!.options[0].action!.onClick();
	assert.deepEqual(opened, [{ mode: 'view', connectionId: 'c5' }]);
});

test('the list ends with Add connection…, which asks for the pane to add one of the type', async () => {
	const store = await memberStore();
	const { menu, opened } = field(store, 'anthropic', undefined);
	assert.deepEqual(
		menu!.footer!.map((row) => row.label),
		['Add connection…'],
	);
	menu!.footer![0].onClick();
	assert.deepEqual(opened, [{ mode: 'add', type: 'anthropic' }]);
});

test('with none of the type available the list says so, and a name that finds none reads as wrong', async () => {
	const store = await memberStore();
	const { menu } = field(store, 'openai', 'Work');
	assert.deepEqual(
		menu!.options.map((option) => [option.label, option.disabled]),
		[['No OpenAI connection is available to you', true]],
	);
	assert.deepEqual([menu!.value, menu!.invalid], ['Work (not available to you)', true]);
});

test('a node that names none, with none of its type, says plainly to add one, with the button there', async () => {
	const store = await memberStore();
	const { tree, menu, opened } = field(store, 'openai', undefined);
	assert.equal(menu, undefined, 'no list to open first');
	const add = find(tree, (element) => element.type === Button);
	assert.ok(add, 'an Add button in the field');
	assert.equal((add.props as { children?: unknown }).children, 'Add connection…');
	assert.ok(find(tree, (element) => (element.props as { children?: unknown }).children === 'You have no OpenAI connection yet.'));
	(add.props as { onClick: () => void }).onClick();
	assert.deepEqual(opened, [{ mode: 'add', type: 'openai' }]);
});

test('a node that names none takes the only connection of its type the person has, without asking', async () => {
	const store = await memberStore();
	assert.deepEqual(field(store, 'tavily', undefined).changed, ['acme-tavily']);
	// Not on a read-only canvas, and not over a name already given
	assert.deepEqual(field(store, 'tavily', undefined, true).changed, []);
	assert.deepEqual(field(store, 'tavily', 'acme-tavily').changed, []);
});

test('with several connections of its type and none of the standard name, a node that names none is asked', async () => {
	const seeded = sampleFor('member');
	const api = createMemoryAgentConnectionsApi({ ...seeded, connections: [...seeded.connections!, { id: 'q2', name: 'my-vectors', type: 'qdrant', level: { kind: 'user' }, ownerName: 'Rod', fields: { url: 'https://q.local:6333' }, scopes: {}, status: 'active', secrets: { apikey: 'k' } }] });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const { menu, changed } = field(store, 'qdrant', undefined);
	assert.deepEqual(changed, []);
	assert.deepEqual(menu!.options.map((option) => option.id), ['my-vectors', 'team-vectors']);
});

test('a read-only canvas whose node names none reads "No connection"', async () => {
	const store = await memberStore();
	const { tree } = field(store, 'openai', undefined, true);
	const shown = find(tree, (element) => element.type === 'span');
	assert.equal((shown?.props as { children?: unknown }).children, 'No connection');
});

test('the field is one whole field: its own frame titled Connection, carrying the caller description', async () => {
	const store = await memberStore();
	const { tree } = field(store, 'anthropic', 'claude', false, 'The record names it and stores no password.');
	const frame = tree.props as { title?: string; required?: boolean; description?: string };
	assert.deepEqual([frame.title, frame.required, frame.description], ['Connection', true, 'The record names it and stores no password.']);
});

test('a name that finds nothing reads as not available, and as wrong', async () => {
	const store = await memberStore();
	const { menu } = field(store, 'anthropic', 'orders-test');
	assert.deepEqual([menu!.value, menu!.invalid], ['orders-test (not available to you)', true]);
});

test('choosing a row hands its name on; the line saying none is never chosen', async () => {
	const store = await memberStore();
	const { menu, changed } = field(store, 'tavily', 'acme-tavily');
	menu!.onSelect('acme-tavily');
	menu!.onSelect('');
	assert.deepEqual(changed, ['acme-tavily']);
});

// =============================================================================
// A CONNECTION THAT CANNOT SERVE: SAID IN THE FIELD
// =============================================================================

/**
 * A store over the sample workspace as its member sees it, with the person's own Claude turned off and the
 * Development team's DeepSeek turned off.
 *
 * @returns The store.
 */
async function storeWithOff(): Promise<AgentConnectionsStore> {
	const seeded = sampleFor('member');
	const teamId = seeded.connections!.find((row) => row.id === 'c5')!.level;
	const connections = seeded.connections!.map((row) => (row.id === 'c1' ? { ...row, status: 'disabled' as const } : row));
	connections.push({ id: 'd1', name: 'DeepSeek', type: 'deepseek', level: teamId, ownerName: 'Development', fields: {}, scopes: {}, status: 'disabled', secrets: { apikey: 'k' } });
	const api = createMemoryAgentConnectionsApi({ ...seeded, connections });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return store;
}

/**
 * The first element under the field's frame that matches, beside the list: the list itself is not
 * opened (its `footer` holds verbs, not elements).
 *
 * @param node - The tree, or a child of it.
 * @param match - The test.
 * @returns The element, or undefined.
 */
function beside(node: unknown, match: (element: React.ReactElement) => boolean): React.ReactElement | undefined {
	if (Array.isArray(node)) {
		for (const child of node) {
			const hit = beside(child, match);
			if (hit) return hit;
		}
		return undefined;
	}
	if (!React.isValidElement(node)) return undefined;
	if (match(node)) return node;
	if (node.type === SelectMenu) return undefined;
	return beside((node.props as { children?: unknown }).children, match);
}

/**
 * The words of an element whose only child is text, beside the list.
 *
 * @param tree - The field's tree.
 * @param pattern - What the words match.
 * @returns The words, or undefined.
 */
function wordsLike(tree: React.ReactElement, pattern: RegExp): string | undefined {
	const hit = beside(tree, (element) => typeof (element.props as { children?: unknown }).children === 'string' && pattern.test((element.props as { children: string }).children));
	return hit ? (hit.props as { children: string }).children : undefined;
}

/**
 * The button with these words, beside the list.
 *
 * @param tree - The field's tree.
 * @param words - Its words.
 * @returns The button, or undefined.
 */
function buttonOf(tree: React.ReactElement, words?: string): React.ReactElement | undefined {
	return beside(tree, (element) => element.type === Button && (words === undefined || (element.props as { children?: unknown }).children === words));
}

test('the person own connection turned off: the field says so, with Turn it on right there', async () => {
	const store = await storeWithOff();
	const { tree } = field(store, 'anthropic', 'Claude');
	assert.equal(wordsLike(tree, /turned off/), 'Claude (yours) is turned off.');
	const button = buttonOf(tree, 'Turn it on');
	assert.ok(button, 'a Turn it on button in the field');
	await (button.props as { onClick: () => Promise<void> }).onClick();
	assert.equal(store.getState().data!.connections.find((row) => row.id === 'c1')!.status, 'active');
});

test('a team connection turned off: the field says which team admin can turn it on, with no button to press', async () => {
	const store = await storeWithOff();
	const { tree } = field(store, 'deepseek', 'DeepSeek');
	assert.equal(wordsLike(tree, /turned off/), "DeepSeek (your team's) is turned off. An admin of Development can turn it on.");
	assert.equal(buttonOf(tree), undefined);
});

test('the person own sign-in connection signed out: the field says so, with Sign in again opening its screen', async () => {
	const store = await memberStore();
	const { tree, opened } = field(store, 'google', 'Google');
	assert.equal(wordsLike(tree, /signing in/), 'Google (yours) needs signing in again.');
	const button = buttonOf(tree, 'Sign in again');
	assert.ok(button, 'a Sign in again button in the field');
	(button.props as { onClick: () => void }).onClick();
	assert.deepEqual(opened, [{ mode: 'edit', connectionId: 'c4' }]);
});

test('a read-only canvas shows the name and nothing to click', async () => {
	const store = await memberStore();
	const { tree, menu } = field(store, 'qdrant', 'team-vectors', true);
	assert.equal(menu, undefined);
	const shown = find(tree, (element) => element.type === 'span');
	assert.equal((shown?.props as { children?: unknown }).children, 'team-vectors · Development');
	assert.equal(find(tree, (element) => typeof element.type !== 'string' && element.type !== React.Fragment && (element.props as Record<string, unknown>).onClick !== undefined), undefined);
});

// =============================================================================
// A NODE THAT TAKES SOME CREDENTIAL MODES
// =============================================================================

/**
 * A store over the sample workspace with Google as a type with credential
 * modes, loaded, as its member sees it.
 *
 * @returns The store.
 */
async function modesStore(): Promise<AgentConnectionsStore> {
	const api = createMemoryAgentConnectionsApi(sampleWithModes('member'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return store;
}

/**
 * The field for a node that takes only some credential modes.
 *
 * @param store - The store.
 * @param value - The name the node gives.
 * @param credentialModes - The modes the node takes.
 * @returns Its tree, its list (inside the frame, or above the line under it), and what it handed back.
 */
function modesField(store: AgentConnectionsStore, value: string | undefined, credentialModes: string[]) {
	const changed: string[] = [];
	const opened: ConnectionPaneRequest[] = [];
	const tree = shallow(ConnectionFieldOver, { store, type: 'google', credentialModes, value, onChange: (name: string) => changed.push(name), onOpenPane: (request: ConnectionPaneRequest) => opened.push(request) }).render();
	const control = (tree.props as { children?: React.ReactElement }).children;
	const stacked = control?.type === SelectMenu ? control : React.Children.toArray((control?.props as { children?: React.ReactNode } | undefined)?.children).find((child): child is React.ReactElement => React.isValidElement(child) && child.type === SelectMenu);
	return { tree, menu: stacked ? (stacked.props as ISelectMenuProps) : undefined, changed, opened };
}

test('a node that takes some credential modes lists only connections in them, and Add connection… offers only them', async () => {
	const store = await modesStore();
	const { menu, opened } = modesField(store, 'Gemini', ['apiKey']);
	// The person's sign-in (user mode) is not Gemini's to pick; the API key connection is
	assert.deepEqual(
		menu!.options.map((option) => option.label),
		['Gemini · mine'],
	);
	assert.equal(menu!.invalid, false);
	menu!.footer![0].onClick();
	assert.deepEqual(opened, [{ mode: 'add', type: 'google', credentialModes: ['apiKey'] }]);
});

test('a node that takes some credential modes starts on a connection in them, never on one in another mode', async () => {
	const store = await modesStore();
	// The standard name (Google) finds the sign-in, which Gemini does not take: its only API key connection instead
	assert.deepEqual(modesField(store, undefined, ['apiKey']).changed, ['Gemini']);
	assert.deepEqual(modesField(store, undefined, ['user']).changed, ['Google']);
});

test("a name that finds a connection in a mode the node does not take reads as wrong, in the server's words, with no verb", async () => {
	const store = await modesStore();
	// A node that signs in (user mode) naming the person's Gemini key (API key mode)
	const { tree, menu } = modesField(store, 'Gemini', ['user']);
	assert.deepEqual([menu!.value, menu!.invalid], ['Gemini · mine', true]);
	// The line under the list (the finder would read the list's footer verbs as children, so the line is read directly)
	const stack = (tree.props as { children?: React.ReactElement }).children!;
	const line = React.Children.toArray((stack.props as { children?: React.ReactNode }).children)[1] as React.ReactElement;
	assert.ok(find(line, (element) => (element.props as { children?: unknown }).children === 'Gemini (yours) is not in a credential mode this node takes (user).'));
	assert.equal(find(line, (element) => element.type === Button), undefined, 'no Turn it on or Sign in again for a mode');
});

test('a connection in a mode the node does not take that is also signed out or turned off reads as the mode, with no verb; one in a mode it takes keeps its verb', async () => {
	// The person's Google sign-in (user mode) is signed out in the sample; an API key node naming it
	const signedOut = modesField(await modesStore(), 'Google', ['apiKey']);
	assert.equal(wordsLike(signedOut.tree, /credential mode/), 'Google (yours) is not in a credential mode this node takes (apiKey).');
	assert.equal(buttonOf(signedOut.tree), undefined, 'Sign in again cannot make it serve this node');

	// The same sign-in turned off
	const seeded = sampleWithModes('member');
	const api = createMemoryAgentConnectionsApi({ ...seeded, connections: seeded.connections!.map((row) => (row.id === 'c4' ? { ...row, status: 'disabled' as const } : row)) });
	const off = createAgentConnectionsStore({ getApi: () => api });
	await off.reload();
	const turnedOff = modesField(off, 'Google', ['apiKey']);
	assert.equal(wordsLike(turnedOff.tree, /credential mode/), 'Google (yours) is not in a credential mode this node takes (apiKey).');
	assert.equal(buttonOf(turnedOff.tree), undefined, 'Turn it on cannot make it serve this node');

	// A node that signs in takes its mode: the repair stays
	assert.ok(buttonOf(modesField(await modesStore(), 'Google', ['user']).tree, 'Sign in again'));
	assert.ok(buttonOf(modesField(off, 'Google', ['user']).tree, 'Turn it on'));
});
