// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The dev-tool lock: one of RocketRide's own dev tools is not usable only when
 * the server sells plans, does not serve it to the org (its sign-in reply says
 * so, or the org holds no plan) and the org is not its publisher; every other
 * module stays usable.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { isModuleUsableOnPlan, mayChoosePlan } from './moduleAccess';
import type { ModuleAccessAccount } from './moduleAccess';

/** A sign-in reply's platformPlan with the given subscription status. */
const planWithStatus = (status: string) => ({ appId: 'rocketride.platform', status, plan: status ? 'builder' : null });

/**
 * A sign-in reply of a customer org (developer id `acme`) on a server that sells plans.
 *
 * @param status - The platform plan's subscription status ('' for no plan).
 * @param extra - Further reply fields (the apps it lists, another org).
 * @returns The reply's fields the lock reads.
 */
const account = (status: string, extra: Partial<ModuleAccessAccount> = {}): ModuleAccessAccount => ({
	platformPlan: planWithStatus(status),
	organization: { developerId: 'acme' },
	...extra,
});

/** A RocketRide dev tool, as the sidebar and the picker ask about it. */
const monitor = { id: 'rocketride.monitor', devTool: true };

test('a RocketRide dev tool is not usable when the org holds no plan (status empty)', () => {
	assert.equal(isModuleUsableOnPlan(monitor, account('')), false);
});

test('a RocketRide dev tool is usable while the org holds its plan: active, trialing, past_due', () => {
	for (const status of ['active', 'trialing', 'past_due']) {
		assert.equal(isModuleUsableOnPlan(monitor, account(status)), true, status);
	}
});

test('a dev tool is usable on a server that sells no plans (platformPlan absent)', () => {
	assert.equal(isModuleUsableOnPlan(monitor, { organization: { developerId: 'acme' } }), true);
	assert.equal(isModuleUsableOnPlan(monitor, { platformPlan: null }), true);
	assert.equal(isModuleUsableOnPlan(monitor, undefined), true);
	assert.equal(isModuleUsableOnPlan(monitor, null), true);
});

test('a module that is not a dev tool, and another publisher\'s dev tool, are usable when the org holds no plan', () => {
	assert.equal(isModuleUsableOnPlan({ id: 'rocketride.monitor', devTool: false }, account('')), true);
	assert.equal(isModuleUsableOnPlan({ id: 'other.inspector', devTool: true }, account('')), true);
});

test('the publisher org is served its own dev tools without a plan (the server exempts the publisher)', () => {
	// The platform's own org: its developer id is the tools' publisher
	assert.equal(isModuleUsableOnPlan(monitor, account('', { organization: { developerId: 'rocketride' } })), true);
	// An org whose developer id only begins the same way is not the publisher
	assert.equal(isModuleUsableOnPlan(monitor, account('', { organization: { developerId: 'rocket' } })), false);
});

test('the sign-in reply\'s own status for the app decides, before the plan is read', () => {
	// Served: the server stated it free (or deployed) for this org, plan or not
	assert.equal(isModuleUsableOnPlan(monitor, account('', { apps: [{ id: 'rocketride.monitor', mode: 'free', appStatus: 'free' }] })), true);
	assert.equal(isModuleUsableOnPlan(monitor, account('', { apps: [{ id: 'rocketride.monitor', mode: 'free', appStatus: 'deployed' }] })), true);
	// Withheld: the server stated it unsubscribed, whatever the plan object says
	assert.equal(isModuleUsableOnPlan(monitor, account('active', { apps: [{ id: 'rocketride.monitor', mode: 'free', appStatus: 'unsubscribed' }] })), false);
	// An entry of another app says nothing about this one
	assert.equal(isModuleUsableOnPlan(monitor, account('', { apps: [{ id: 'rocketride.sql', mode: 'free', appStatus: 'free' }] })), false);
});

test('a RocketRide dev tool tagged freeOnEveryPlan (exact case) is usable without the plan, unless the server stated otherwise', () => {
	const playground = (tag: string) => ({ id: 'rocketride.playground', devTool: true, categories: ['tools', 'devTool', tag] });
	assert.equal(isModuleUsableOnPlan(playground('freeOnEveryPlan'), account('')), true);
	assert.equal(isModuleUsableOnPlan(playground('FreeOnEveryPlan'), account('')), false);
	assert.equal(isModuleUsableOnPlan(playground('freeOnEveryPlan'), account('', { apps: [{ id: 'rocketride.playground', mode: 'free', appStatus: 'unsubscribed' }] })), false);
});

test('only an admin of the organization may choose its plan', () => {
	assert.equal(mayChoosePlan({ organization: { permissions: ['org.admin', 'task.run'] } }), true);
	assert.equal(mayChoosePlan({ organization: { permissions: ['task.run'] } }), false);
	assert.equal(mayChoosePlan({ organization: { permissions: [] } }), false);
	assert.equal(mayChoosePlan({ organization: {} }), false, 'no permissions listed');
	assert.equal(mayChoosePlan({ organization: null }), false, 'no organization');
	assert.equal(mayChoosePlan({}), false);
	assert.equal(mayChoosePlan(null), false, 'no account');
	assert.equal(mayChoosePlan(undefined), false);
});
