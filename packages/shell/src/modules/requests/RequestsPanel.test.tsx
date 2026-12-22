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
import { toastStore } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { find, findAll, shallow } from '../../util/testShallow';
import { RequestsPanel } from './RequestsPanel';
import { requestsSource } from './RequestsSettings';
import { approve, takeApproved } from './requestsActions';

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
const buttonOf = (tree: ReactElement, label: string) => find(tree, (element) => element.type === 'button' && (element.props as { children?: unknown }).children === label);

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
	toastStore.clear();
});

// =============================================================================
// TESTS
// =============================================================================

// First in the file: the shallow render never unmounts a pane, so a pane a later test mounts keeps its effects for the
// file's life. Run before any, no pane exists, and only the module's own listener can turn the Approve off.
test('a checkout closed with no Requests screen open turns its Approve off', async () => {
	signIn({ requests: [request] });
	// Stands for the checkout, so the subscribe is not held for a later listener
	const off = ConnectionManager.getInstance().on('shell:subscribe', () => undefined);
	try {
		assert.deepEqual(await approve(request), { state: 'checkout' });

		// Closed unpaid while no panel listens; a later read showing the app subscribed (bought elsewhere) shares nothing
		ConnectionManager.getInstance().emit('shell:checkoutDismissed', { appId: request.appId });
		await settle();
		assert.equal(takeApproved([{ ...request, subscribed: true }]), null);
	} finally {
		off();
	}
});

test('Approve on an unsubscribed request opens the checkout and shares nothing yet', async () => {
	const server = { requests: [request] };
	const client = signIn(server);
	const subscribes: unknown[] = [];
	const off = ConnectionManager.getInstance().on('shell:subscribe', (payload) => subscribes.push(payload));
	try {
		const pane = await mount();
		press(pane.render(), 'Approve');
		await settle();
		assert.deepEqual(subscribes, [{ app: { id: 'pub.paid', name: 'Paid App' }, team: 'Team A' }]);
		assert.equal(client.publishApp.mock.callCount(), 0);

		// The payment lands: the next load shows it subscribed and the share runs with no second press
		server.requests = [{ ...request, subscribed: true }];
		ConnectionManager.getInstance().emit('shell:accountUpdate', admin as never);
		await settle();
		assert.deepEqual(client.publishApp.mock.calls[0].arguments, ['pub.paid', 2, '=team/t1']);
		assert.match(textOf(pane.render()), /No requests right now\./);
		assert.equal(toastStore.get()?.text, 'Shared Paid App with Team A.');
	} finally {
		off();
	}
});

test('a share that leaves the request open says the asker has left that team', async () => {
	const client = signIn({ requests: [{ ...request, subscribed: true }] });
	client.publishApp = mock.fn(async () => ({ publish: {} }));
	const pane = await mount();
	press(pane.render(), 'Approve');
	await settle();
	const banner = find(pane.render(), (element) => element.type === Banner);
	assert.match(String((banner?.props as { children?: unknown }).children), /^Shared Paid App with Team A, but Member One is no longer on it\./);
});

test('a refused share says so and the request stays', async () => {
	signIn({ requests: [{ ...request, subscribed: true }] }, true);
	mock.method(console, 'log', () => undefined);
	const pane = await mount();
	press(pane.render(), 'Approve');
	await settle();
	const tree = pane.render();
	const banner = find(tree, (element) => element.type === Banner);
	assert.equal((banner?.props as { children?: unknown }).children, "Couldn't share Paid App with Team A.");
	assert.ok(buttonOf(tree, 'Approve'));
});

test('Settings > Requests is offered to a workspace admin only, and only when requests are on', () => {
	const sectionsFor = (identity: unknown) => requestsSource(() => identity, () => () => undefined).getSections();
	assert.deepEqual(sectionsFor(member), []);
	assert.deepEqual(sectionsFor({ ...admin, desktopLayout: { push: false } }), []);
	assert.deepEqual(sectionsFor({ ...admin, capabilities: [] }), []);
	assert.deepEqual(sectionsFor(null), []);
	assert.equal(sectionsFor(admin).length, 1);
});
