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

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { awaitsSubscription, checkoutAppOf, checkoutFallback, NOT_SERVED_STATUSES } from './appServing';
import { PLATFORM_APP_ID, PLATFORM_APP_NAME } from '../modules/billing/platform';

test('a subscription app is withheld for every status the server does not serve', () => {
	for (const appStatus of ['unsubscribed', 'past_due', 'canceled', 'incomplete']) {
		assert.equal(awaitsSubscription({ mode: 'subscription', appStatus }), true, appStatus);
	}
	assert.deepEqual([...NOT_SERVED_STATUSES].sort(), ['canceled', 'incomplete', 'past_due', 'unsubscribed']);
});

test('a subscribed or trialing subscription app is served', () => {
	for (const appStatus of ['subscribed', 'trialing']) {
		assert.equal(awaitsSubscription({ mode: 'subscription', appStatus }), false, appStatus);
	}
});

test('a free or paywall app is always served, whatever its subscription says', () => {
	for (const mode of ['free', 'paywall', undefined]) {
		for (const appStatus of ['free', 'unsubscribed', 'past_due', 'canceled', undefined]) {
			assert.equal(awaitsSubscription({ mode, appStatus }), false, `${mode}/${appStatus}`);
		}
	}
});

test('an app under development, a deployed pin and an unknown app are not withheld', () => {
	assert.equal(awaitsSubscription({ mode: 'subscription', appStatus: 'dev' }), false);
	assert.equal(awaitsSubscription({ mode: 'subscription', appStatus: 'deployed' }), false);
	assert.equal(awaitsSubscription({ mode: 'subscription' }), false);
	assert.equal(awaitsSubscription(undefined), false);
});

test('a free RocketRide dev tool the server says is unsubscribed is withheld until the org holds a plan', () => {
	assert.equal(awaitsSubscription({ id: 'rocketride.monitor', mode: 'free', appStatus: 'unsubscribed', categories: ['devTool'] }), true);
	// The category is matched in any case, as apps/shared's isDevToolEntry matches it
	assert.equal(awaitsSubscription({ id: 'rocketride.monitor', mode: 'free', appStatus: 'unsubscribed', categories: ['devtool'] }), true);
	assert.equal(awaitsSubscription({ id: 'rocketride.sql', appStatus: 'unsubscribed', categories: ['tools', 'devTool'] }), true);
});

test('a RocketRide dev tool the server says is free (the org holds a plan, or open source) is served', () => {
	assert.equal(awaitsSubscription({ id: 'rocketride.monitor', mode: 'free', appStatus: 'free', categories: ['devTool'] }), false);
	assert.equal(awaitsSubscription({ id: 'rocketride.monitor', mode: 'free', categories: ['devTool'] }), false);
});

test("another publisher's app tagged devTool follows its own mode, not the platform plan", () => {
	// Free: never withheld, whatever its status says, and never sold by the platform
	const free = { id: 'acme.inspector', name: 'Inspector', mode: 'free', appStatus: 'unsubscribed', categories: ['devTool'] };
	assert.equal(awaitsSubscription(free), false);
	assert.equal(checkoutAppOf(free), free);
	// Subscription: withheld by its own subscription, and its checkout is its own
	const paid = { id: 'acme.profiler', name: 'Profiler', mode: 'subscription', appStatus: 'unsubscribed', categories: ['devTool'] };
	assert.equal(awaitsSubscription(paid), true);
	assert.equal(checkoutAppOf(paid), paid);
	// An entry with no id is nobody's dev tool
	assert.equal(awaitsSubscription({ mode: 'free', appStatus: 'unsubscribed', categories: ['devTool'] }), false);
});

test('a free app that is not a dev tool is served whatever its status says', () => {
	assert.equal(awaitsSubscription({ mode: 'free', appStatus: 'unsubscribed', categories: ['tools'] }), false);
	assert.equal(awaitsSubscription({ mode: 'free', appStatus: 'unsubscribed', categories: [] }), false);
});

test('a subscription app is withheld by its own status, with or without categories', () => {
	assert.equal(awaitsSubscription({ mode: 'subscription', appStatus: 'unsubscribed', categories: ['tools'] }), true);
	assert.equal(awaitsSubscription({ mode: 'subscription', appStatus: 'subscribed', categories: ['tools'] }), false);
});

test('a RocketRide dev tool is sold by the platform plan; any other app by itself', () => {
	assert.deepEqual(checkoutAppOf({ id: 'rocketride.monitor', name: 'Monitor', mode: 'free', appStatus: 'unsubscribed', categories: ['devTool'] }), { id: PLATFORM_APP_ID, name: PLATFORM_APP_NAME });
	const paid = { id: 'acme.paid', name: 'Paid', mode: 'subscription', appStatus: 'unsubscribed', categories: ['tools'] };
	assert.equal(checkoutAppOf(paid), paid);
	const plain = { id: 'acme.plain', name: 'Plain' };
	assert.equal(checkoutAppOf(plain), plain);
});

test('a dismissed checkout goes back to an app still served, else home', () => {
	const apps = [
		{ id: 'acme.free', mode: 'free' },
		{ id: 'acme.paid', mode: 'subscription', appStatus: 'subscribed' },
		{ id: 'acme.lapsed', mode: 'subscription', appStatus: 'past_due' },
	];
	assert.equal(checkoutFallback('acme.free', 'acme.lapsed', apps), 'acme.free');
	assert.equal(checkoutFallback('acme.paid', 'acme.lapsed', apps), 'acme.paid');
	// The withheld app itself, an app withheld since, an app gone from the manifest, or none: home.
	assert.equal(checkoutFallback('acme.lapsed', 'acme.lapsed', apps), '$HOME');
	assert.equal(checkoutFallback('acme.lapsed', 'acme.other', apps), '$HOME');
	assert.equal(checkoutFallback('acme.gone', 'acme.lapsed', apps), '$HOME');
	assert.equal(checkoutFallback(null, 'acme.lapsed', apps), '$HOME');
});
