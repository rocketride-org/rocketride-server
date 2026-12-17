// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The dev-tool lock: a dev tool is not usable only when the server sells plans
 * and the org holds none; every other module stays usable.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { isModuleUsableOnPlan } from './moduleAccess';

/** A sign-in reply's platformPlan with the given subscription status. */
const planWithStatus = (status: string) => ({ appId: 'rocketride.platform', status, plan: status ? 'builder' : null });

test('a dev tool is not usable when the org holds no plan (status empty)', () => {
	assert.equal(isModuleUsableOnPlan(true, planWithStatus('')), false);
});

test('a dev tool is usable while the org holds its plan: active, trialing, past_due', () => {
	for (const status of ['active', 'trialing', 'past_due']) {
		assert.equal(isModuleUsableOnPlan(true, planWithStatus(status)), true, status);
	}
});

test('a dev tool is usable on a server that sells no plans (platformPlan absent)', () => {
	assert.equal(isModuleUsableOnPlan(true, undefined), true);
	assert.equal(isModuleUsableOnPlan(true, null), true);
});

test('a module that is not a dev tool is usable when the org holds no plan', () => {
	assert.equal(isModuleUsableOnPlan(false, planWithStatus('')), true);
});
