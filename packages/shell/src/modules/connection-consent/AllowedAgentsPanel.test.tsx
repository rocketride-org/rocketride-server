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
 * node:test suite for "Allowed agents and publishers" (AllowedAgentsPanel):
 * the three groups as drawn, Answer… opening the admin's dialog, Revoke and
 * Stop trusting behind a confirmation that says what revoking does, the
 * level's name where the person may not revoke, and the states before a
 * listing is read. Drawn by a shallow render (util/testShallow). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import type { ConsentListing, ConsentRecord } from 'rocketride';
import { Button } from '../../components/button/Button';
import { EmptyState } from '../../components/empty-state/EmptyState';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { find, findAll, shallow } from '../../util/testShallow';

import { AllowedAgentsPanelOver } from './AllowedAgentsPanel';
import type { IConsentApi } from './api';
import { ConsentDialogOver } from './ConsentDialog';
import { createConsentStore } from './store';

// =============================================================================
// FIXTURES
// =============================================================================

const MEMBER = { user: { id: 'u-1', name: 'Rod' }, homeTeam: null, teamsAdministered: [], workspace: { id: 'org-me', name: 'Northwind' }, workspaceAdmin: false };
const SUBJECT = { kind: 'pipeline' as const, publisherOrgId: 'org-acme', publisher: 'acme', name: 'acme.steak', version: 4 };
const USE = { type: 'mysql', name: 'Sales DB', connectionId: 'c-9', settings: { database: 'sales' }, node: 'db_1', platformNode: true };

/** A record's subject by its ids; the display names are null (none known). */
type SubjectIds = Pick<ConsentRecord['subject'], 'kind' | 'publisherOrgId' | 'publisher' | 'name' | 'version'>;

/** A record. */
function record(id: string, state: ConsentRecord['state'], owner: ConsentRecord['owner'], subject: SubjectIds): ConsentRecord {
	return { id, state, owner, subject: { publisherName: null, title: null, ...subject } as ConsentRecord['subject'], uses: [USE], requestedBy: state === 'waiting' ? 'u-7' : null, answeredBy: null, createdAt: null, updatedAt: null };
}

const LISTING: ConsentListing = {
	requests: [record('r-1', 'waiting', { kind: 'org', id: 'org-me', name: 'Northwind' }, SUBJECT)],
	grants: [
		record('g-1', 'granted', { kind: 'user', id: 'u-1', name: 'Rod' }, { kind: 'publisher', publisherOrgId: 'org-acme', publisher: 'acme', name: '', version: null }),
		record('g-2', 'granted', { kind: 'user', id: 'u-1', name: 'Rod' }, SUBJECT),
		record('g-3', 'granted', { kind: 'org', id: 'org-me', name: 'Northwind' }, { ...SUBJECT, name: 'acme.leads' }),
	],
};

/**
 * The panel over a loaded store and a recording stand-in of `client.consent`.
 *
 * @param listing - What `list` answers.
 * @returns The panel and the calls made.
 */
async function panel(listing: ConsentListing | null) {
	const calls: Array<[string, unknown]> = [];
	const api: IConsentApi = {
		list: async () => {
			calls.push(['list', null]);
			return listing ?? { grants: [], requests: [] };
		},
		answer: async () => ({ grants: [], refused: [] }),
		request: async () => ({ requests: [], refused: [] }),
		revoke: async (id) => {
			calls.push(['revoke', id]);
			return { id, revoked: true };
		},
		refuse: async () => undefined,
	};
	const store = createConsentStore({ getApi: () => (listing ? api : null) });
	store.subscribe(() => undefined);
	await settle();
	const view = shallow(AllowedAgentsPanelOver, { store, api, reader: { context: MEMBER, connections: [] } });
	return { view, calls };
}

/** Lets pending promises settle. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/** Every text of a tree, joined. */
function textOf(node: React.ReactNode): string {
	const parts: string[] = [];
	const walk = (child: React.ReactNode): void => {
		if (typeof child === 'string' || typeof child === 'number') parts.push(String(child));
		else if (Array.isArray(child)) child.forEach(walk);
		else if (React.isValidElement(child)) {
			const props = child.props as { children?: React.ReactNode; label?: unknown; title?: unknown };
			if (typeof props.label === 'string') parts.push(props.label);
			if (typeof props.title === 'string') parts.push(props.title);
			walk(props.children);
		}
	};
	walk(node);
	return parts.join(' | ');
}

/** The button with these words. */
function button(tree: React.ReactElement, label: string, at = 0): React.ReactElement | undefined {
	return findAll(tree, (element) => element.type === Button && (element.props as { children?: unknown }).children === label)[at];
}

// =============================================================================
// TESTS
// =============================================================================

test('the three groups, in order, each row with whose it is and its verb or the level that may act', async () => {
	const { view } = await panel(LISTING);
	const text = textOf(view.render());
	const order = ['Waiting for your answer', 'Trusted publishers', 'Allowed agents'].map((heading) => text.indexOf(heading));
	assert.ok(order.every((at) => at >= 0), 'every group is drawn');
	assert.deepEqual([...order].sort((a, b) => a - b), order, 'in order');
	assert.match(text, /A member asks to use Sales DB \(database sales\)/);
	assert.match(text, /workspace admins/, 'the workspace\'s grant names who may revoke it');
	const tree = view.render();
	assert.ok(button(tree, 'Answer…'));
	assert.ok(button(tree, 'Stop trusting'));
	assert.equal(findAll(tree, (element) => element.type === Button && (element.props as { children?: unknown }).children === 'Revoke').length, 1, 'only the person\'s own agent grant');
});

test('Answer… opens the admin\'s form of the dialog for that request; its answer reads the list again', async () => {
	const { view, calls } = await panel(LISTING);
	const answer = button(view.render(), 'Answer…');
	assert.ok(answer, 'the request offers Answer…');
	(answer.props as { onClick: () => void }).onClick();
	const dialog = find(view.render(), (element) => element.type === ConsentDialogOver);
	assert.ok(dialog, 'the dialog opens');
	assert.deepEqual((dialog.props as { ask: unknown }).ask, { request: LISTING.requests[0] });
	(dialog.props as { onDone: () => void }).onDone();
	await settle();
	assert.equal(calls.filter(([name]) => name === 'list').length, 2);
});

test('Revoke asks first, saying the runs it allowed are ended; confirming revokes and reads the list again', async () => {
	const { view, calls } = await panel(LISTING);
	const revoke = button(view.render(), 'Revoke');
	assert.ok(revoke, 'the person\'s own grant offers Revoke');
	(revoke.props as { onClick: () => void }).onClick();
	const confirm = find(view.render(), (element) => element.type === ConfirmDialog);
	assert.ok(confirm, 'a confirmation shows');
	assert.equal((confirm.props as { message: unknown }).message, 'Runs of acme.steak that rely on this to use your connections are ended, and their next start will ask again.');
	assert.equal((confirm.props as { title: unknown }).title, 'Revoke "acme.steak"?');
	(confirm.props as { onConfirm: () => void }).onConfirm();
	await settle();
	assert.deepEqual(calls.filter(([name]) => name === 'revoke'), [['revoke', 'g-2']]);
	assert.equal(calls.filter(([name]) => name === 'list').length, 2);
});

test('nothing allowed yet, or no server to ask, says so', async () => {
	const empty = await panel({ grants: [], requests: [] });
	assert.ok(find(empty.view.render(), (element) => element.type === EmptyState), 'an empty listing says nothing is allowed yet');
	const offline = await panel(null);
	const state = find(offline.view.render(), (element) => element.type === EmptyState);
	assert.ok(state);
	assert.equal((state.props as { title: unknown }).title, 'Not connected');
});
