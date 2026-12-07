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
import { awaitsSubscription, checkoutFallback, NOT_SERVED_STATUSES } from './appServing';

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
