// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PLATFORM PLAN: what the Settings Account section and the sidebar's Subscribe
// item follow
// =============================================================================
//
// Running a pipeline needs no subscription: the server refuses a run when the
// org has no tokens. What is left in the extension is the plan OFFER, and it
// follows the sign-in reply's `platformPlan`, never the app list: the platform
// app is not in that list, and Rocket Builder (once the paid app) is free.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import type { RocketRideClient } from 'rocketride';
import { clientHoldsPlatformPlan, holdsPlatformPlan } from '../shared/util/subscriptionGate';

/** A SaaS sign-in reply whose app list holds no subscription to anything. */
const saasAccount = (platformPlan?: { appId: string; status: string; plan: string | null }) => ({
	capabilities: ['saas'],
	apps: [{ id: 'rocketride.pipeBuilder', appStatus: 'none' }],
	...(platformPlan ? { platformPlan } : {}),
});

/** A client whose cached sign-in reply is `info`. */
const clientWith = (info: unknown): RocketRideClient => ({ getAccountInfo: () => info }) as unknown as RocketRideClient;

test('an org holding a platform plan is not offered one, though no app in its list is subscribed', () => {
	for (const status of ['active', 'trialing', 'past_due']) {
		assert.equal(holdsPlatformPlan(saasAccount({ appId: 'rocketride.platform', status, plan: 'Builder' })), true, status);
	}
});

test('an org with no platform plan is offered one', () => {
	assert.equal(holdsPlatformPlan(saasAccount({ appId: 'rocketride.platform', status: '', plan: null })), false);
	assert.equal(holdsPlatformPlan(saasAccount({ appId: 'rocketride.platform', status: 'canceled', plan: 'Builder' })), false);
});

test('a server that sells no plans (no platformPlan in the reply) offers none', () => {
	assert.equal(holdsPlatformPlan(saasAccount()), true);
	assert.equal(holdsPlatformPlan({}), true);
	assert.equal(holdsPlatformPlan(null), true);
	assert.equal(holdsPlatformPlan(undefined), true);
});

test('the extension host asks its client the same question', () => {
	assert.equal(clientHoldsPlatformPlan(undefined), true, 'disconnected: nothing to offer');
	assert.equal(clientHoldsPlatformPlan(clientWith(saasAccount({ appId: 'rocketride.platform', status: 'active', plan: 'Pro' }))), true);
	assert.equal(clientHoldsPlatformPlan(clientWith(saasAccount({ appId: 'rocketride.platform', status: '', plan: null }))), false);
	assert.equal(clientHoldsPlatformPlan(clientWith(saasAccount())), true);
});
