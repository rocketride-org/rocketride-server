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
 * RequestsPanel and RequestsSettings: Settings > Requests for a workspace's
 * admins. Approve subscribes first when needed and then shares the app with
 * the asker's team; Decline closes the request.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import type { ReactElement } from 'react';
import type { AppRequestRecord } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { ConnectionManager } from '../../connection/connection';
import { find, findAll, shallow } from '../../util/testShallow';
import { RequestsPanel, resetPendingApprove } from './RequestsPanel';
import { REQUESTS_SECTION_ID, requestsSource } from './RequestsSettings';

// =============================================================================
// FIXTURES
// =============================================================================

/** An admin of a workspace on a server that takes requests, on the cloud. */
const admin = { userId: 'u0', capabilities: ['saas'], organization: { id: 'o1', name: 'Workspace One', permissions: ['org.admin'] }, desktopLayout: { push: true } };

/** A member of the same workspace. */
const member = { ...admin, userId: 'u1', organization: { ...admin.organization, permissions: [] as string[] } };

/** One open request for a paid app the workspace has not subscribed to. */
const request: AppRequestRecord = {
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

/** The app's versions: the newest is not public yet, the one before it is. */
const rail = [
	{ registryVersion: 3, rungs: [] as string[] },
	{ registryVersion: 2, rungs: ['public', 'personal'] },
];

/**
 * Signs the admin in with a client over the given server list.
 *
 * @param server - The open requests the server answers; tests change it between loads.
 * @param publishFails - Whether sharing is refused.
 * @returns The stubbed client.
 */
function signIn(server: { requests: AppRequestRecord[] }, publishFails = false) {
	const client = {
		account: {
			listAppRequests: mock.fn(async () => server.requests),
			declineAppRequest: mock.fn(async () => {
				server.requests = [];
				return { ...request, status: 'declined' };
			}),
		},
		listDeployments: mock.fn(async () => rail),
		publishApp: mock.fn(async () => {
			if (publishFails) throw new Error('refused');
			server.requests = [];
			return { publish: {} };
		}),
	};
	const cm = ConnectionManager.getInstance();
	mock.method(cm, 'getClient', () => client);
	mock.method(cm, 'getAccountInfo', () => admin);
	return client;
}

/** Lets every pending promise settle. */
async function settle(): Promise<void> {
	for (let i = 0; i < 5; i++) await new Promise((resolve) => setImmediate(resolve));
}

/**
 * The button with a label.
 *
 * @param tree - The pane.
 * @param label - Its label.
 * @returns The button, if there is one.
 */
const buttonOf = (tree: ReactElement, label: string) => find(tree, (element) => element.type === Button && (element.props as { children?: unknown }).children === label);

/**
 * Presses a button.
 *
 * @param tree - The pane.
 * @param label - The button's label.
 */
function press(tree: ReactElement, label: string): void {
	const button = buttonOf(tree, label);
	assert.ok(button, `no ${label} button`);
	(button.props as { onClick: () => void }).onClick();
}

/**
 * Every text in a tree, joined.
 *
 * @param tree - The tree.
 * @returns The text.
 */
const textOf = (tree: ReactElement) =>
	findAll(tree, () => true)
		.map((element) => (element.props as { children?: unknown }).children)
		.filter((children) => typeof children === 'string')
		.join('\n');

/**
 * Mounts the pane and lets its first load land.
 *
 * @returns The pane's handle.
 */
async function mount() {
	const pane = shallow(RequestsPanel as (props: object) => ReactElement, {});
	pane.render();
	await settle();
	return pane;
}

afterEach(() => {
	mock.restoreAll();
	resetPendingApprove();
});

// =============================================================================
// TESTS
// =============================================================================

test('Approve on an unsubscribed request opens the checkout and shares nothing yet', async () => {
	const server = { requests: [request] };
	const client = signIn(server);
	const subscribes: unknown[] = [];
	const off = ConnectionManager.getInstance().on('shell:subscribe', (payload) => subscribes.push(payload));
	try {
		const pane = await mount();
		press(pane.render(), 'Approve');
		await settle();
		assert.deepEqual(subscribes, [{ app: { id: 'pub.paid', name: 'Paid App' } }]);
		assert.equal(client.publishApp.mock.callCount(), 0);

		// The payment lands: the next load shows it subscribed and the share runs with no second press
		server.requests = [{ ...request, subscribed: true }];
		ConnectionManager.getInstance().emit('shell:accountUpdate', admin as never);
		await settle();
		assert.equal(client.publishApp.mock.callCount(), 1);
		assert.deepEqual(client.publishApp.mock.calls[0].arguments, ['pub.paid', 2, '=team/t1']);
		assert.match(textOf(pane.render()), /No requests right now\./);
	} finally {
		off();
	}
});

test('Approve on a subscribed request shares with the team, then loads the list again', async () => {
	const server = { requests: [{ ...request, subscribed: true }] };
	const client = signIn(server);
	const pane = await mount();
	assert.equal(client.account.listAppRequests.mock.callCount(), 1);
	press(pane.render(), 'Approve');
	await settle();
	assert.deepEqual(client.publishApp.mock.calls[0].arguments, ['pub.paid', 2, '=team/t1']);
	assert.equal(client.account.listAppRequests.mock.callCount(), 2);
	assert.match(textOf(pane.render()), /No requests right now\./);
});

test('a refused share says so and the request stays', async () => {
	const server = { requests: [{ ...request, subscribed: true }] };
	signIn(server, true);
	mock.method(console, 'log', () => undefined);
	const pane = await mount();
	press(pane.render(), 'Approve');
	await settle();
	const tree = pane.render();
	const banner = find(tree, (element) => element.type === Banner);
	assert.equal((banner?.props as { children?: unknown }).children, "Couldn't share Paid App with Team A.");
	assert.ok(buttonOf(tree, 'Approve'));
	assert.match(textOf(tree), /Member One asked · Team A · 20 Dec/);
});

test('Decline closes the request', async () => {
	const server = { requests: [request] };
	const client = signIn(server);
	const pane = await mount();
	press(pane.render(), 'Decline');
	await settle();
	assert.deepEqual(client.account.declineAppRequest.mock.calls[0].arguments, ['o1', 'req-1']);
	assert.match(textOf(pane.render()), /No requests right now\./);
});

test('with no requests it says so', async () => {
	signIn({ requests: [] });
	const pane = await mount();
	assert.match(textOf(pane.render()), /No requests right now\./);
});

test('Settings > Requests is offered to a workspace admin only, and only when requests are on', () => {
	const sectionsFor = (identity: unknown) => requestsSource(() => identity, () => () => undefined).getSections();
	assert.deepEqual(sectionsFor(member), []);
	assert.deepEqual(sectionsFor({ ...admin, desktopLayout: { push: false } }), []);
	assert.deepEqual(sectionsFor({ ...admin, capabilities: [] }), []);
	assert.deepEqual(sectionsFor(null), []);
	const sections = sectionsFor(admin);
	assert.equal(sections.length, 1);
	assert.equal(sections[0].id, REQUESTS_SECTION_ID);
	assert.equal(sections[0].id, 'account:requests');
	assert.deepEqual(sections[0].group, { id: 'account', label: 'Account' });
});
