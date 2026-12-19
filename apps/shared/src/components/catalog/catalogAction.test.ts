// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The catalog picker's action for an entry: a RocketRide dev tool the server
 * does not serve the viewer's org is listed by the catalog as free, so the
 * picker asks the sidebar's lock (isModuleUsableOnPlan) and offers the plan,
 * never the add. Every other entry keeps the action its status gives.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { AppManifestEntry } from 'shell';

import { catalogActionLabel, catalogActionRoute, needsPlatformPlan } from './catalogAction';

/**
 * A signed-in viewer of a customer org (developer id `acme`) on a server that sells plans.
 *
 * @param status - The platform plan's subscription status ('' for no plan).
 * @param developerId - The viewer org's developer id.
 * @returns The sign-in reply's fields the picker reads.
 */
const viewer = (status: string, developerId = 'acme') => ({
	platformPlan: { appId: 'rocketride.platform', status, plan: status ? 'builder' : null },
	organization: { developerId },
	apps: [],
});

/**
 * A catalog entry; the catalog lists a public dev tool as free whether or not the org holds a plan.
 *
 * @param fields - The entry's fields over a free, off-desktop app.
 * @returns The entry.
 */
const entry = (fields: Partial<AppManifestEntry> & { id: string }): AppManifestEntry =>
	({ moduleId: fields.id.replace('.', '_'), name: fields.id, mode: 'free', appStatus: 'free', onDesktop: false, ...fields }) as AppManifestEntry;

const monitor = entry({ id: 'rocketride.monitor', categories: ['devTool'] });

test('a RocketRide dev tool listed free is offered the plan, not the add, to an org without a plan', () => {
	assert.equal(needsPlatformPlan(monitor, viewer('')), true);
	assert.equal(catalogActionLabel(monitor, viewer('')), 'Needs a plan');
	assert.equal(catalogActionRoute(monitor, viewer('')), 'checkout');
	// On the desktop too: the click checks out the plan rather than opening a tool the server withholds
	const pinned = { ...monitor, onDesktop: true };
	assert.equal(catalogActionLabel(pinned, viewer('')), 'Needs a plan');
	assert.equal(catalogActionRoute(pinned, viewer('')), 'checkout');
});

test('the same dev tool is added for an org that holds a plan, and for the publisher org without one', () => {
	assert.equal(catalogActionLabel(monitor, viewer('active')), 'Get App');
	assert.equal(catalogActionRoute(monitor, viewer('active')), 'add');
	assert.equal(catalogActionLabel(monitor, viewer('', 'rocketride')), 'Get App');
	assert.equal(catalogActionRoute(monitor, viewer('', 'rocketride')), 'add');
});

test('on a server that sells no plans (no platformPlan) nothing is locked', () => {
	const oss = { organization: { developerId: 'rocketride' }, apps: [] };
	assert.equal(catalogActionLabel(monitor, oss), 'Get App');
	assert.equal(catalogActionRoute(monitor, oss), 'add');
});

test("another publisher's dev tool and a non-dev-tool app keep their own action without a plan", () => {
	const other = entry({ id: 'acme2.inspector', categories: ['devTool'] });
	assert.equal(catalogActionRoute(other, viewer('')), 'add');
	const app = entry({ id: 'rocketride.chat', categories: ['tools'] });
	assert.equal(catalogActionRoute(app, viewer('')), 'add');
});

test('signed out, the action is a sign-in whatever the entry says', () => {
	assert.equal(catalogActionLabel(monitor, null), 'Get App');
	assert.equal(catalogActionRoute(monitor, null), 'signin');
});

test('a subscription app keeps its own subscribe, open and add routes', () => {
	const paid = entry({ id: 'acme2.paid', mode: 'subscription', appStatus: 'unsubscribed', categories: ['tools'] });
	assert.equal(catalogActionLabel(paid, viewer('active')), 'Subscribe');
	assert.equal(catalogActionRoute(paid, viewer('active')), 'checkout');
	assert.equal(catalogActionRoute({ ...paid, appStatus: 'subscribed', onDesktop: true }, viewer('active')), 'open');
	assert.equal(catalogActionRoute({ ...paid, appStatus: 'subscribed' }, viewer('active')), 'add');
	assert.equal(catalogActionRoute({ ...paid, appStatus: 'canceled', mode: 'free' }, viewer('active')), 'none');
});
