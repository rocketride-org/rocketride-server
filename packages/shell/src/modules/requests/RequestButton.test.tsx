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
 * RequestButton: Request permission, then Requested · <day> with Cancel
 * request, and nothing for an app the rule leaves out.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import type { ReactElement } from 'react';
import type { AppRequestRecord } from 'rocketride';
import { Button } from '../../components/button/Button';
import { toastStore } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, shallow } from '../../util/testShallow';
import * as myRequests from './myRequests';
import { RequestButton } from './RequestButton';
import type { IRequestButtonProps } from './RequestButton';
import type { RequestEntry } from './requestRule';

// =============================================================================
// FIXTURES
// =============================================================================

/** A member of a workspace on a server that takes requests. */
const member = { userId: 'u1', organization: { id: 'o1', name: 'Workspace One', permissions: [] as string[] }, desktopLayout: { push: true } };

/** A paid app the workspace has not subscribed to. */
const paid: RequestEntry = { id: 'pub.paid', mode: 'subscription', appStatus: 'unsubscribed', rung: 'public' };

/** The member's open request for it. */
const open: AppRequestRecord = {
	id: 'req-1',
	orgId: 'o1',
	userId: 'u1',
	displayName: 'Member One',
	appId: 'pub.paid',
	appName: 'Paid App',
	teamId: 't1',
	teamName: 'Team A',
	status: 'open',
	subscribed: false,
	// Midday where the test runs: the day shown is the viewer's, so 20 Dec in every timezone
	createdAt: new Date(2026, 11, 20, 12).toISOString(),
	answeredAt: null,
};

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

/**
 * Signs the member in with a client whose open requests are the given ones.
 *
 * @param requests - The member's open requests on the server.
 * @returns The stubbed account API.
 */
function signIn(requests: AppRequestRecord[]) {
	const account = {
		listMyAppRequests: mock.fn(async () => requests),
		askForApp: mock.fn(async () => {
			requests.push(open);
			return open;
		}),
	};
	const cm = ConnectionManager.getInstance();
	mock.method(cm, 'getClient', () => ({ account }));
	mock.method(cm, 'getAccountInfo', () => member);
	identity._currentValue = member;
	return account;
}

/**
 * Draws the button.
 *
 * @param entry - The app.
 * @returns The tree, or null.
 */
function draw(entry: RequestEntry): ReactElement | null {
	return shallow(RequestButton as (props: IRequestButtonProps) => ReactElement, { entry }).render();
}

/**
 * The text of a button in a tree.
 *
 * @param tree - The tree.
 * @param label - The button's label.
 * @returns The button, if there is one.
 */
const buttonOf = (tree: ReactElement | null, label: string) => find(tree, (element) => element.type === Button && (element.props as { children?: unknown }).children === label);

/** Lets every pending promise settle. */
const settle = () => new Promise((resolve) => setImmediate(resolve));

afterEach(() => {
	mock.restoreAll();
	toastStore.clear();
	identity._currentValue = null;
	myRequests.clear();
});

// =============================================================================
// TESTS
// =============================================================================

test('Request permission until asked, then Requested · <day> with Cancel request', async () => {
	const requests: AppRequestRecord[] = [];
	signIn(requests);
	await myRequests.load();
	assert.ok(buttonOf(draw(paid), 'Request permission'));

	requests.push(open);
	await myRequests.load();
	const tree = draw(paid);
	assert.ok(find(tree, (element) => element.type === 'span' && (element.props as { children?: unknown }).children === 'Requested · 20 Dec'));
	assert.ok(buttonOf(tree, 'Cancel request'));
	assert.equal(buttonOf(tree, 'Request permission'), undefined);
});

test('pressing Request permission asks once and says the request went to the workspace', async () => {
	const account = signIn([]);
	await myRequests.load();
	(buttonOf(draw(paid), 'Request permission')?.props as { onClick: () => void }).onClick();
	await settle();
	await settle();
	assert.deepEqual(account.askForApp.mock.calls.map((c) => c.arguments), [['o1', 'pub.paid']]);
	assert.equal(toastStore.get()?.text, 'Request sent to Workspace One.');
	assert.equal(myRequests.get('pub.paid')?.id, 'req-1');
});

test('the store: a slow answer never lands over a newer one, and another workspace starts empty', async () => {
	const answers: Array<(list: AppRequestRecord[]) => void> = [];
	const account = signIn([]);
	account.listMyAppRequests.mock.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
	const first = myRequests.load();
	const second = myRequests.load();
	answers[1]([open]);
	answers[0]([]);
	await Promise.all([first, second]);
	assert.equal(myRequests.get('pub.paid'), open);

	// Another workspace whose read fails: workspace One's request is not shown there
	mock.method(ConnectionManager.getInstance(), 'getAccountInfo', () => ({ ...member, organization: { ...member.organization, id: 'o2' } }));
	mock.method(console, 'log', () => undefined);
	account.listMyAppRequests.mock.mockImplementation(async () => Promise.reject(new Error('down')));
	await myRequests.load();
	assert.equal(myRequests.get('pub.paid'), undefined);
});

test('the store: an ask answered after a workspace switch never lands in the new workspace', async () => {
	const account = signIn([]);
	await myRequests.load();
	let answer: (request: AppRequestRecord) => void = () => undefined;
	account.askForApp.mock.mockImplementation(() => new Promise<AppRequestRecord>((resolve) => {
		answer = resolve;
	}));
	const asked = myRequests.ask('pub.paid');

	// Switch to workspace Two, then its reads fail
	mock.method(ConnectionManager.getInstance(), 'getAccountInfo', () => ({ ...member, organization: { ...member.organization, id: 'o2' } }));
	await myRequests.load();
	mock.method(console, 'log', () => undefined);
	account.listMyAppRequests.mock.mockImplementation(async () => Promise.reject(new Error('down')));

	// Workspace One's ask is answered: Two still shows no request
	answer(open);
	await asked;
	assert.equal(myRequests.get('pub.paid'), undefined);
});
