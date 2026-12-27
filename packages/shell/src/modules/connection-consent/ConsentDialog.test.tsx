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
 * node:test suite for the consent dialog (ConsentDialog): each button's
 * calls through `client.consent` with their exact arguments, the run started
 * again after an answer and never after Cancel, the waiting state after
 * "Ask an admin", "Add my own…" in the dialog's place and its answer, a
 * refused use kept on screen, and the admin's Refuse. Drawn by a shallow
 * render (util/testShallow). Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import type { ConsentRecord, ConsentUse } from 'rocketride';
import { Button } from '../../components/button/Button';
import { Modal } from '../../components/modal/Modal';
import { find, findAll, shallow } from '../../util/testShallow';

import { ConnectionPane } from '../agent-connections/ConnectionPane';
import type { IConsentApi } from './api';
import { ConsentDialogOver } from './ConsentDialog';
import type { IConsentDialogOverProps } from './ConsentDialog';
import type { ConsentAsk } from './words';

// =============================================================================
// FIXTURES
// =============================================================================

const SUBJECT = { kind: 'pipeline' as const, publisherOrgId: 'org-acme', publisher: 'acme', name: 'acme.steak', version: 4 };
const MINE: ConsentUse = { node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-2', settings: { model: 'claude-sonnet-4-6' }, platformNode: true, answerable: true, granted: false };
const ORG: ConsentUse = { node: 'db_1', type: 'mysql', label: 'MySQL', name: 'Sales DB', level: 'org', connectionId: 'c-9', settings: { database: 'sales' }, platformNode: true, answerable: false, granted: false };
const CONTEXT = { user: { id: 'u-1', name: 'Rod' }, homeTeam: null, teamsAdministered: [], workspace: { id: 'org-me', name: 'Northwind' }, workspaceAdmin: true };

/** What the stand-in recorded. */
interface IRecorded {
	calls: Array<[string, unknown]>;
	runs: number;
	closes: number;
	dones: number;
}

/**
 * The dialog over a recording stand-in of `client.consent`.
 *
 * @param ask - The question or the request.
 * @param extra - Other props, and what the stand-in's answer refuses.
 * @returns The dialog and what it did.
 */
function dialog(ask: ConsentAsk, extra: Partial<IConsentDialogOverProps> & { refuse?: boolean; requests?: ConsentRecord[] } = {}) {
	const recorded: IRecorded = { calls: [], runs: 0, closes: 0, dones: 0 };
	const refused = extra.refuse ? [{ type: 'anthropic', name: 'Claude', connectionId: 'c-2', text: 'Claude (yours) cannot be allowed here' }] : [];
	const api: IConsentApi = {
		answer: async (params) => {
			recorded.calls.push(['answer', params]);
			return { grants: [], refused };
		},
		request: async (params) => {
			recorded.calls.push(['request', params]);
			return { requests: extra.requests ?? [], refused: [] };
		},
		list: async () => ({ grants: [], requests: [] }),
		revoke: async (id) => {
			recorded.calls.push(['revoke', id]);
			return { id, revoked: true };
		},
		refuse: async (id) => void recorded.calls.push(['refuse', id]),
	};
	const { refuse: _refuse, requests: _requests, ...props } = extra;
	void _refuse;
	void _requests;
	const view = shallow(ConsentDialogOver, {
		ask,
		api,
		reader: { context: CONTEXT, connections: [] },
		agentName: 'Steak company info',
		onRun: () => void recorded.runs++,
		onClose: () => void recorded.closes++,
		onDone: () => void recorded.dones++,
		...props,
	} as IConsentDialogOverProps);
	return { view, recorded };
}

/**
 * Presses a button by its words, lets the calls settle, and draws again.
 *
 * @param view - The dialog.
 * @param label - The button's words.
 * @returns The tree after.
 */
async function press(view: ReturnType<typeof dialog>['view'], label: string): Promise<React.ReactElement> {
	const button = find(view.render(), (element) => element.type === Button && (element.props as { children?: unknown }).children === label);
	assert.ok(button, `the dialog offers "${label}"`);
	(button.props as { onClick: () => void }).onClick();
	await new Promise((resolve) => setImmediate(resolve));
	return view.render();
}

/** Every text of a tree, joined. */
function textOf(node: React.ReactNode): string {
	const parts: string[] = [];
	const walk = (child: React.ReactNode): void => {
		if (typeof child === 'string' || typeof child === 'number') parts.push(String(child));
		else if (Array.isArray(child)) child.forEach(walk);
		else if (React.isValidElement(child)) {
			const props = child.props as { children?: React.ReactNode; title?: unknown; footer?: React.ReactNode };
			if (typeof props.title === 'string') parts.push(props.title);
			walk(props.children);
			walk(props.footer);
		}
	};
	walk(node);
	return parts.join(' ');
}

// =============================================================================
// THE PERSON'S FORM
// =============================================================================

test('Allow for this agent answers for the person\'s uses, then the host starts the run again', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [MINE] } });
	await press(view, 'Allow for this agent');
	assert.deepEqual(recorded.calls, [['answer', { subject: SUBJECT, uses: [{ type: 'anthropic', name: 'Claude', connectionId: 'c-2', settings: { model: 'claude-sonnet-4-6' }, node: 'llm_1', label: 'Anthropic', platformNode: true }], scope: 'subject' }]]);
	assert.equal(recorded.runs, 1);
	assert.equal(recorded.closes, 0);
});

test('while an answer is on its way, Escape does not close the dialog: the buttons wait, and so does it', async () => {
	let settle: (value: { grants: []; refused: [] }) => void = () => undefined;
	const pending = dialog({ question: { subject: SUBJECT, uses: [MINE] } }, { api: { answer: () => new Promise((resolve) => (settle = resolve)), request: async () => ({ requests: [], refused: [] }), list: async () => ({ grants: [], requests: [] }), revoke: async (id: string) => ({ id, revoked: true }), refuse: async () => undefined } as unknown as IConsentApi });
	const modal = (): { closeOnEscape?: boolean } => find(pending.view.render(), (element) => element.type === Modal)!.props as { closeOnEscape?: boolean };
	assert.notEqual(modal().closeOnEscape, false);
	await press(pending.view, 'Allow for this agent');
	assert.equal(modal().closeOnEscape, false);
	settle({ grants: [], refused: [] });
	await new Promise((resolve) => setImmediate(resolve));
	assert.notEqual(modal().closeOnEscape, false);
});

test('a request to the admins tells the host it is on its way before its reply comes: an answer may arrive first', async () => {
	const order: string[] = [];
	let reply: (value: { requests: []; refused: [] }) => void = () => undefined;
	const api = { answer: async () => ({ grants: [], refused: [] }), request: () => new Promise((resolve) => (reply = resolve)), list: async () => ({ grants: [], requests: [] }), revoke: async (id: string) => ({ id, revoked: true }), refuse: async () => undefined } as unknown as IConsentApi;
	const { view } = dialog({ question: { subject: SUBJECT, uses: [ORG] } }, { api, onAsking: () => void order.push('asking'), onWaiting: () => void order.push('waiting') });
	await press(view, 'Ask an admin');
	assert.deepEqual(order, ['asking']);
	reply({ requests: [], refused: [] });
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(order, ['asking', 'waiting']);
});

test('Trust answers for the whole publisher, then the run starts again', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [MINE] } });
	await press(view, 'Trust acme');
	assert.equal((recorded.calls[0][1] as { scope: string }).scope, 'publisher');
	assert.equal(recorded.runs, 1);
});

test('Cancel calls nothing and runs nothing', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [MINE] } });
	await press(view, 'Cancel');
	assert.deepEqual(recorded.calls, []);
	assert.equal(recorded.runs, 0);
	assert.equal(recorded.closes, 1);
});

test('Ask an admin sends the request, runs nothing, and says the request is waiting', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [ORG] } });
	const after = await press(view, 'Ask an admin');
	assert.equal(recorded.calls[0][0], 'request');
	assert.equal(recorded.runs, 0);
	assert.match(textOf(after), /Asked: waiting for an admin\. Nothing runs until one allows it; then it goes ahead by itself\./);
	await press(view, 'Close');
	assert.equal(recorded.closes, 1);
	assert.equal(recorded.runs, 0);
});

test('the waiting form says when it was asked and whose admins can answer, and tells the host it waits', async () => {
	const waited: string[] = [];
	const asked = (owner: ConsentRecord['owner']): ConsentRecord => ({ id: `r-${owner.id}`, state: 'waiting', owner, subject: { ...SUBJECT, publisherName: 'Acme', title: 'Steak company info' }, uses: [], requestedBy: 'u-1', answeredBy: null, createdAt: '2026-12-21T00:40:00', updatedAt: '2026-12-21T00:42:00' }) as ConsentRecord;
	const requests = [asked({ kind: 'team', id: 't-1', name: 'Analysts' }), asked({ kind: 'org', id: 'org-me', name: 'Northwind' })];
	const { view } = dialog({ question: { subject: SUBJECT, uses: [ORG] } }, { requests, onWaiting: (text: string) => void waited.push(text) });
	const after = await press(view, 'Ask an admin');
	const words = 'Asked on 21 Dec at 00:42: waiting for an admin of Analysts and a workspace admin. Nothing runs until one allows it; then it goes ahead by itself.';
	assert.match(textOf(after), new RegExp(words.replace(/\./g, '\\.')));
	assert.deepEqual(waited, [words]);
});

test('Add my own… opens the pane in place of the dialog; once it saves, that use is answered on the new connection and the run is tried again', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [ORG, MINE] } });
	const after = await press(view, 'Add my own Sales DB…');
	const pane = findAll(after, (element) => element.type === ConnectionPane)[0];
	assert.ok(pane, 'the pane opens');
	assert.equal(findAll(after, (element) => element.type === Modal).length, 0, 'the dialog gives way to the pane');
	assert.deepEqual((pane.props as { request: unknown }).request, { mode: 'override', connectionId: 'c-9' });
	(pane.props as { onSaved: (connection: unknown) => void }).onSaved({ id: 'c-new', type: 'mysql', name: 'Sales DB', level: { kind: 'user' } });
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(recorded.calls, [['answer', { subject: SUBJECT, uses: [{ type: 'mysql', name: 'Sales DB', connectionId: 'c-new', settings: { database: 'sales' }, node: 'db_1', label: 'MySQL', platformNode: true }], scope: 'subject' }]], 'only the use the connection was added for');
	assert.equal(recorded.runs, 1);
});

test('closed without saving, the pane gives the dialog back and nothing is answered', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [ORG] } });
	const after = await press(view, 'Add my own Sales DB…');
	const pane = findAll(after, (element) => element.type === ConnectionPane)[0];
	(pane.props as { onClose: () => void }).onClose();
	assert.equal(findAll(view.render(), (element) => element.type === Modal).length, 1, 'the dialog is back');
	assert.deepEqual(recorded.calls, []);
	assert.equal(recorded.runs, 0);
});

test('a use asked of an admin already says so; a widened use says what was granted', () => {
	const asked = { ...ORG, requested: { at: new Date(2026, 11, 19, 9).toISOString(), of: 'org' } } as ConsentUse;
	const asking = textOf(dialog({ question: { subject: SUBJECT, uses: [asked] } }).view.render());
	assert.match(asking, /Asked on 19 Dec: waiting for a workspace admin/);
	assert.match(asking, /Ask again/);
	const widened = { ...MINE, settings: { model: 'mock-model-2' }, grantedSettings: { model: 'mock-model' } } as ConsentUse;
	assert.match(textOf(dialog({ question: { subject: SUBJECT, uses: [widened] } }).view.render()), /was: model mock-model/);
});

test('a use the server refused stays on screen in its words, and nothing runs', async () => {
	const { view, recorded } = dialog({ question: { subject: SUBJECT, uses: [MINE] } }, { refuse: true });
	const after = await press(view, 'Allow for this agent');
	assert.equal(recorded.runs, 0);
	assert.match(textOf(after), /Claude \(yours\) cannot be allowed here\./);
});

// =============================================================================
// THE ADMIN'S FORM
// =============================================================================

const REQUEST: ConsentRecord = {
	id: 'r-1',
	state: 'waiting',
	owner: { kind: 'org', id: 'org-me', name: 'Northwind' },
	subject: { ...SUBJECT, publisherName: null, title: null } as ConsentRecord['subject'],
	uses: [{ type: 'mysql', name: 'Sales DB', connectionId: 'c-9', settings: { database: 'sales' }, node: 'db_1', platformNode: true }],
	requestedBy: 'u-7',
	answeredBy: null,
	createdAt: null,
	updatedAt: null,
};

test('the admin\'s Refuse refuses the request; the list reads again and nothing runs', async () => {
	const { view, recorded } = dialog({ request: REQUEST });
	await press(view, 'Refuse');
	assert.deepEqual(recorded.calls, [['refuse', 'r-1']]);
	assert.equal(recorded.dones, 1);
	assert.equal(recorded.runs, 0);
});

test('the admin\'s Allow answers with the request\'s uses for this agent', async () => {
	const { view, recorded } = dialog({ request: REQUEST });
	await press(view, 'Allow for this agent');
	assert.deepEqual(recorded.calls, [['answer', { subject: SUBJECT, uses: REQUEST.uses, scope: 'subject' }]]);
	assert.equal(recorded.dones, 1);
});
