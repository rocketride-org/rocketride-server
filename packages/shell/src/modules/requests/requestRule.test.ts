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
 * requestRule: who sees Request permission, and the wording of a request.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import type { AppRequestRecord } from 'rocketride';
import { needsAppRequest, requestedLabel, requestLine } from './requestRule';
import type { RequestEntry } from './requestRule';

// =============================================================================
// FIXTURES
// =============================================================================

/** A member of a workspace on a server that takes requests. */
const member = { userId: 'u1', organization: { id: 'o1', name: 'Workspace One', permissions: [] as string[] }, desktopLayout: { push: true } };

/** An admin of the same workspace. */
const admin = { ...member, organization: { ...member.organization, permissions: ['org.admin'] } };

/** A paid app the workspace has not subscribed to. */
const paid: RequestEntry = { id: 'pub.paid', mode: 'subscription', appStatus: 'unsubscribed', rung: 'public' };

/** One open request. */
const record: AppRequestRecord = {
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

// =============================================================================
// TESTS
// =============================================================================

test('who must ask: only a member of a workspace that takes requests, for a paid app that does not reach them', () => {
	const cases: Array<[string, Partial<RequestEntry>, unknown, boolean]> = [
		['signed out', {}, null, false],
		['server without groups', {}, { ...member, desktopLayout: undefined }, false],
		['requests off', {}, { ...member, desktopLayout: { push: false } }, false],
		['admin', {}, admin, false],
		['free', { mode: 'free' }, member, false],
		['paywall', { mode: 'paywall' }, member, false],
		['subscribed, shared with a team', { appStatus: 'subscribed', rung: 'team' }, member, false],
		['subscribed, shared with the workspace', { appStatus: 'subscribed', rung: 'org' }, member, false],
		['subscribed, on the Desktop', { appStatus: 'subscribed', onDesktop: true }, member, false],
		['subscribed, public only', { appStatus: 'subscribed', rung: 'public' }, member, true],
		['unsubscribed', {}, member, true],
		['canceled', { appStatus: 'canceled' }, member, true],
		['past due', { appStatus: 'past_due' }, member, true],
	];
	for (const [name, change, identity, expected] of cases) {
		assert.equal(needsAppRequest({ ...paid, ...change }, identity), expected, name);
	}
});

test('request wording: the first name, the day, and the team only when there is one', () => {
	assert.equal(requestedLabel(new Date(2026, 8, 14, 12).toISOString()), 'Requested · 14 Sep');
	assert.equal(requestLine(record), 'Member asked · Team A · 20 Dec');
	assert.equal(requestLine({ ...record, givenName: 'Alex', teamId: null, teamName: null }), 'Alex asked · 20 Dec');
});
