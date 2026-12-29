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
// the test emits. Each test signs in and samples for itself, and signs out
// when it ends (the store's own reset: a sign-out empties the history), so
// any one of them runs alone.
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/components/overview/history.test.ts
// The module under test imports the shell barrel, which pulls the shell's
// stylesheets; the preload stubs those, and the shell itself is the real one.
// =============================================================================

import assert from 'node:assert/strict';
import { afterEach, beforeEach, test, mock } from 'node:test';
import type { ConnectResult } from 'rocketride';
import { ConnectionManager } from 'shell';

import { completionRate, countCompletions, overviewSamples, registerOverviewReader } from './history';
import type { ICompletionCount, IOverviewReading, IOverviewSample } from './history';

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
	return { pipes: 1, completedByTask: {}, cpu, memory: 100, connections: 1 };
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

/** Sign `who` in, with no sign-out before it: with someone already signed in, an account changed in place. */
async function signIn(who: ConnectResult): Promise<void> {
	current = who;
	ConnectionManager.getInstance().emit('shell:connected', {});
	await delivered();
}

beforeEach(() => {
	mock.method(ConnectionManager.getInstance(), 'getAccountInfo', () => current);
});

afterEach(async () => {
	// A sign-out empties the history: the next test starts from nothing, whatever ran before it
	current = undefined;
	ConnectionManager.getInstance().emit('shell:logout', {});
	await delivered();
	mock.restoreAll();
});

// =============================================================================
// TESTS
// =============================================================================

test('a sample taken for one account is not shown to the next after a sign-out', async () => {
	const cm = ConnectionManager.getInstance();
	await signIn(account('user-a', 'org-1'));
	sampleOnce(91);
	assert.deepEqual(
		overviewSamples().map((sample) => sample.cpu),
		[91],
		"A's Overview sampled"
	);

	current = undefined;
	cm.emit('shell:logout', {});
	await delivered();
	await signIn(account('user-b', 'org-1'));
	sampleOnce(5);
	assert.deepEqual(
		overviewSamples().map((sample) => sample.cpu),
		[5],
		"B's Overview must not plot A's CPU"
	);
});

test('another account signed in in place (an API-key sign-in, no sign-out) gets none of the samples either', async () => {
	const cm = ConnectionManager.getInstance();
	await signIn(account('user-b', 'org-1'));
	sampleOnce(5);
	assert.equal(overviewSamples().length, 1, "B's sample is kept");
	current = account('user-c', 'org-1');
	cm.emit('shell:accountUpdate', current);
	await delivered();
	assert.deepEqual(overviewSamples(), [], "B's samples are not C's");
});

test('the same account reconnecting keeps its history', async () => {
	const cm = ConnectionManager.getInstance();
	await signIn(account('user-c', 'org-1'));
	sampleOnce(40);
	const kept = overviewSamples();
	assert.equal(kept.length, 1);
	cm.emit('shell:connected', {});
	current = account('user-c', 'org-1');
	cm.emit('shell:accountUpdate', current);
	await delivered();
	assert.equal(overviewSamples(), kept, 'nothing dropped, nothing copied');
});

test('countCompletions: a task that ends takes nothing away, and one that started meanwhile counts whole', () => {
	// The tasks there when the count begins are the starting point
	let count: ICompletionCount = countCompletions(null, { a: 100, b: 40 });
	assert.equal(count.total, 0);

	// a did 20 more; b ended (it is gone from the map); c started and has done 7
	count = countCompletions(count, { a: 120, c: 7 });
	assert.equal(count.total, 27);

	// Nothing ran: the count stands
	count = countCompletions(count, { a: 120, c: 7 });
	assert.equal(count.total, 27);

	// a was restarted, so its own total began again and reads 5: those 5 count
	count = countCompletions(count, { a: 5, c: 10 });
	assert.equal(count.total, 35);

	// Every task gone: still nothing is taken away
	count = countCompletions(count, {});
	assert.equal(count.total, 35);
});

test('completionRate: tasks ending between samples leave the rate what the others completed', () => {
	// One sample a minute. Each minute the tasks that stay complete 600 between them while others end,
	// so the sum over the tasks on the map would fall; the counted total rises by 600 a minute
	const at = (minute: number, completed: number): IOverviewSample => ({ at: minute * 60_000, pipes: 0, completed, cpu: null, memory: null, connections: 1 });
	let count = countCompletions(null, { a: 5000, b: 5000, c: 5000 });
	const samples = [at(0, count.total)];
	count = countCompletions(count, { a: 5300, b: 5300 });
	samples.push(at(1, count.total));
	count = countCompletions(count, { a: 5900 });
	samples.push(at(2, count.total));
	assert.deepEqual(
		completionRate(samples).map((point) => point.value),
		[600, 600]
	);
});
