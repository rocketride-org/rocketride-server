// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: the Overview's sample history follows the signed-in account.
//
// The store is module-level and outlives every Overview, and the shell signs
// out and signs in again without reloading the page: a sample taken for one
// account must never be handed to the next. Driven through the store's own
// reader registration and the shell's real connection manager, whose events
// the test emits.
//
// Run with: node --import tsx --test ../monitor-ui/src/monitor/components/overview/history.test.ts
// (from apps/shared, where tsx resolves)
// =============================================================================

import assert from 'node:assert/strict';
import { afterEach, test, mock } from 'node:test';
import type { ConnectResult } from 'rocketride';
import { ConnectionManager } from 'shell';

import { overviewSamples, registerOverviewReader } from './history';
import type { IOverviewReading } from './history';

// =============================================================================
// HELPERS
// =============================================================================

/** A signed-in account: the person and their workspace, the rest as the server fills it. */
function account(userId: string, orgId: string): ConnectResult {
	return {
		userToken: `rr_${userId}`,
		userId,
		displayName: userId,
		givenName: '',
		familyName: '',
		preferredUsername: userId,
		email: `${userId}@example.com`,
		emailVerified: true,
		phoneNumber: '',
		phoneNumberVerified: false,
		locale: 'en-US',
		devTeam: '',
		organization: { id: orgId, name: orgId, permissions: [], teams: [] },
		apps: [],
		capabilities: [],
	};
}

/** A reading whose CPU figure names whose it was. */
function reading(cpu: number): IOverviewReading {
	return { pipes: 1, completed: 0, cpu, memory: 100, connections: 1 };
}

/** Register a reader for one sample (the first reader samples at once when the last sample is not recent) and unregister it. */
function sampleOnce(cpu: number): void {
	const off = registerOverviewReader(() => reading(cpu));
	off();
}

/** Let the connection manager deliver what was emitted (it dispatches on a microtask; ordered by the event loop, not by a clock). */
function delivered(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

/** Whose account the stand-in getAccountInfo answers with. */
let current: ConnectResult | undefined;

afterEach(() => mock.restoreAll());

// =============================================================================
// TESTS
// =============================================================================

test('a sample taken for one account is not shown to the next after a sign-out', async () => {
	const cm = ConnectionManager.getInstance();
	mock.method(cm, 'getAccountInfo', () => current);
	current = account('user-a', 'org-1');
	sampleOnce(91);
	assert.deepEqual(
		overviewSamples().map((sample) => sample.cpu),
		[91],
		"A's Overview sampled"
	);

	current = undefined;
	cm.emit('shell:logout', {});
	await delivered();
	current = account('user-b', 'org-1');
	cm.emit('shell:connected', {});
	await delivered();
	sampleOnce(5);
	assert.deepEqual(
		overviewSamples().map((sample) => sample.cpu),
		[5],
		"B's Overview must not plot A's CPU"
	);
});

test('another account signed in in place (an API-key sign-in, no sign-out) gets none of the samples either', async () => {
	const cm = ConnectionManager.getInstance();
	mock.method(cm, 'getAccountInfo', () => current);
	assert.equal(overviewSamples().length, 1, "B's sample is kept");
	current = account('user-c', 'org-1');
	cm.emit('shell:accountUpdate', current);
	await delivered();
	assert.deepEqual(overviewSamples(), [], "B's samples are not C's");
});

test('the same account reconnecting keeps its history', async () => {
	const cm = ConnectionManager.getInstance();
	mock.method(cm, 'getAccountInfo', () => current);
	current = account('user-c', 'org-1');
	sampleOnce(40);
	const kept = overviewSamples();
	assert.equal(kept.length, 1);
	cm.emit('shell:connected', {});
	current = account('user-c', 'org-1');
	cm.emit('shell:accountUpdate', current);
	await delivered();
	assert.equal(overviewSamples(), kept, 'nothing dropped, nothing copied');
});
