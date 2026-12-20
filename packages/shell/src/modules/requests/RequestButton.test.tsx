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
const paid: RequestEntry = { id: 'pub.paid', name: 'Paid App', mode: 'subscription', appStatus: 'unsubscribed', rung: 'public' };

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
	createdAt: '2026-12-20T10:00:00Z',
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
		cancelAppRequest: mock.fn(async () => {
			requests.length = 0;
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
	identity._currentValue = null;
	myRequests.clear();
});

// =============================================================================
// TESTS
// =============================================================================

test('with no open request it offers Request permission', async () => {
	signIn([]);
	await myRequests.load();
	const tree = draw(paid);
	assert.ok(buttonOf(tree, 'Request permission'));
	assert.equal(buttonOf(tree, 'Cancel request'), undefined);
});

test('with an open request it shows the day it was asked and Cancel request', async () => {
	signIn([open]);
	await myRequests.load();
	const tree = draw(paid);
	assert.ok(find(tree, (element) => element.type === 'span' && (element.props as { children?: unknown }).children === 'Requested · 20 Dec'));
	assert.ok(buttonOf(tree, 'Cancel request'));
	assert.equal(buttonOf(tree, 'Request permission'), undefined);
});

test('a free app renders nothing', async () => {
	signIn([]);
	await myRequests.load();
	assert.equal(draw({ ...paid, mode: 'free' }), null);
});

test('pressing Request permission asks once and says the request went to the workspace', async () => {
	// The line's clear is five seconds out: held, so the run does not wait on it
	const clears: Array<() => void> = [];
	mock.method(globalThis, 'setTimeout', ((fn: () => void) => {
		clears.push(fn);
		return 0;
	}) as never);
	const account = signIn([]);
	await myRequests.load();
	const messages: Array<string | null> = [];
	const off = ConnectionManager.getInstance().on('shell:statusMessage', ({ message }) => messages.push(message));
	try {
		const button = buttonOf(draw(paid), 'Request permission');
		(button?.props as { onClick: () => void }).onClick();
		await settle();
		await settle();
		assert.equal(account.askForApp.mock.callCount(), 1);
		assert.deepEqual(account.askForApp.mock.calls[0].arguments, ['o1', 'pub.paid']);
		assert.deepEqual(messages, ['Request sent to Workspace One.']);
		assert.equal(myRequests.get('pub.paid')?.id, 'req-1');

		// Five seconds on, the line clears
		assert.equal(clears.length, 1);
		clears[0]();
		await settle();
		assert.deepEqual(messages, ['Request sent to Workspace One.', null]);
	} finally {
		off();
	}
});
