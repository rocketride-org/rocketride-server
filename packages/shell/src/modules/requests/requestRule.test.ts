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
import { dayOf, needsAppRequest, requestedLabel, requestLine } from './requestRule';
import type { RequestEntry } from './requestRule';

// =============================================================================
// FIXTURES
// =============================================================================

/** A member of a workspace on a server that takes requests. */
const member = { userId: 'u1', organization: { id: 'o1', name: 'Workspace One', permissions: [] as string[] }, desktopLayout: { push: true } };

/** An admin of the same workspace. */
const admin = { ...member, organization: { ...member.organization, permissions: ['org.admin'] } };

/** A paid app the workspace has not subscribed to. */
const paid: RequestEntry = { id: 'pub.paid', name: 'Paid App', mode: 'subscription', appStatus: 'unsubscribed', rung: 'public' };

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
	createdAt: '2026-12-20T10:00:00Z',
	answeredAt: null,
};

// =============================================================================
// TESTS
// =============================================================================

test('no request when signed out, when requests are off, or for an admin', () => {
	assert.equal(needsAppRequest(paid, null), false);
	assert.equal(needsAppRequest(paid, { ...member, desktopLayout: undefined }), false);
	assert.equal(needsAppRequest(paid, { ...member, desktopLayout: { push: false } }), false);
	assert.equal(needsAppRequest(paid, admin), false);
});

test('free and paywall apps keep their plain Add', () => {
	assert.equal(needsAppRequest({ ...paid, mode: 'free' }, member), false);
	assert.equal(needsAppRequest({ ...paid, mode: 'paywall' }, member), false);
});

test('a subscribed app shared with a team of theirs or the workspace needs no request', () => {
	assert.equal(needsAppRequest({ ...paid, appStatus: 'subscribed', rung: 'team' }, member), false);
	assert.equal(needsAppRequest({ ...paid, appStatus: 'subscribed', rung: 'org' }, member), false);
});

test('a subscribed app already on the Desktop needs no request', () => {
	assert.equal(needsAppRequest({ ...paid, appStatus: 'subscribed', onDesktop: true }, member), false);
});

test('a paid app that does not reach the member needs a request', () => {
	for (const appStatus of ['unsubscribed', 'canceled', 'past_due']) {
		assert.equal(needsAppRequest({ ...paid, appStatus }, member), true, appStatus);
	}
	assert.equal(needsAppRequest({ ...paid, appStatus: 'subscribed', rung: 'public' }, member), true);
});

test('a day reads as day and short month', () => {
	assert.equal(dayOf('2026-12-20T10:00:00Z'), '20 Dec');
	assert.equal(dayOf('2026-09-14T10:00:00Z'), '14 Sep');
	assert.equal(requestedLabel('2026-12-20T10:00:00Z'), 'Requested · 20 Dec');
});

test('a request line names the asker, their team and the day', () => {
	assert.equal(requestLine(record), 'Member One asked · Team A · 20 Dec');
	assert.equal(requestLine({ ...record, teamId: null, teamName: null }), 'Member One asked · 20 Dec');
});

test('no wording holds an em-dash', () => {
	for (const text of [requestedLabel(record.createdAt), requestLine(record), requestLine({ ...record, teamName: null })]) {
		assert.ok(!text.includes('\u2014'), text);
	}
});
