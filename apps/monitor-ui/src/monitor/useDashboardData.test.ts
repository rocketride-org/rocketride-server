// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: the dashboard store across a change of the signed-in account.
//
// Pins that a running store fetches for the new account at once instead of
// leaving the page empty until the next poll, that the last account's request
// still in flight lands nowhere, and that a stopped store stays stopped.
// Driven through the module's own store (retainDashboardData, as a mounted
// hook counts itself in) and the shell's real connection manager, whose
// account, client and connection state the test stands in for and whose
// events it emits. The poll timer is the runner's mock, so nothing here
// waits on a clock: a poll happens only when a test ticks it.
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/useDashboardData.test.ts
// The module under test imports the shell barrel, which pulls the shell's
// stylesheets; the preload stubs those, and the shell itself is the real one.
// =============================================================================

import assert from 'node:assert/strict';
import { afterEach, mock, test } from 'node:test';
import { ConnectionManager } from 'shell';

import type { DashboardResponse } from './types';
import { dashboardDataSnapshot, retainDashboardData, setDashboardDataConnected } from './useDashboardData';
import type { IAccountIdentity } from './useEngineMap';

// =============================================================================
// HELPERS
// =============================================================================

/** One getDashboard call, answered when the test says. */
interface IPendingDashboard {
	resolve(dashboard: DashboardResponse): void;
	reject(err: unknown): void;
}

/** A client whose dashboard requests are answered by the test. */
class StandInClient {
	/** Every request, in call order. */
	readonly asks: IPendingDashboard[] = [];

	getDashboard(): Promise<DashboardResponse> {
		return new Promise<DashboardResponse>((resolve, reject) => this.asks.push({ resolve, reject }));
	}
}

/** A dashboard whose connection count names whose it was. */
function dashboard(totalConnections: number): DashboardResponse {
	return { overview: { totalConnections, activeTasks: 0, serverUptime: 60 }, connections: [], tasks: [] };
}

/** The connection count on the dashboard the hook would draw, or null with none. */
function shownConnections(): number | null {
	return dashboardDataSnapshot().data?.overview.totalConnections ?? null;
}

/** Let answered requests and emitted events run their callbacks (ordered by the event loop, not by a clock). */
function delivered(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

const A = { userId: 'user-a', organization: { id: 'org-1' } };
const B = { userId: 'user-b', organization: { id: 'org-1' } };

/** Whose account the stand-in getAccountInfo answers with. */
let current: IAccountIdentity | undefined;

/** Stops the store the running test started. */
let stopStore: (() => void) | null = null;

/** Sign `who` in, with no sign-out before it: with someone already signed in, an account changed in place (an API-key sign-in). */
async function signIn(who: IAccountIdentity): Promise<void> {
	current = who;
	ConnectionManager.getInstance().emit('shell:connected', {});
	await delivered();
}

/** Sign `who` in, mount one consumer and connect: the store's first request goes to the returned client. */
async function startStore(who: IAccountIdentity): Promise<StandInClient> {
	const cm = ConnectionManager.getInstance();
	const client = new StandInClient();
	mock.timers.enable({ apis: ['setInterval'] });
	mock.method(cm, 'getAccountInfo', () => current);
	mock.method(cm, 'isConnected', () => true);
	mock.method(cm, 'getClient', () => client);
	await signIn(who);
	const release = retainDashboardData();
	setDashboardDataConnected(true);
	stopStore = () => {
		release();
		setDashboardDataConnected(false);
	};
	return client;
}

afterEach(async () => {
	stopStore?.();
	stopStore = null;
	// A sign-out empties every kept thing, so the next test starts from nothing
	current = undefined;
	ConnectionManager.getInstance().emit('shell:logout', {});
	await delivered();
	mock.timers.reset();
	mock.restoreAll();
});

// =============================================================================
// TESTS
// =============================================================================

test('an account changed in place while the store runs: the new account is fetched for at once, not at the next poll', async () => {
	const client = await startStore(A);
	assert.equal(client.asks.length, 1, 'the store fetched on start');
	client.asks[0].resolve(dashboard(1));
	await delivered();
	assert.equal(shownConnections(), 1, "A's dashboard is shown to A");

	await signIn(B);
	assert.equal(shownConnections(), null, "A's dashboard must not be shown to B");
	assert.equal(client.asks.length, 2, "B's dashboard must be asked for at once, not after the next poll");
	client.asks[1].resolve(dashboard(2));
	await delivered();
	assert.equal(shownConnections(), 2, "B's dashboard is shown");
});

test("the last account's request still in flight lands nowhere", async () => {
	const client = await startStore(A);
	client.asks[0].resolve(dashboard(1));
	await delivered();

	// A poll for A is on its way when B signs in
	mock.timers.tick(3000);
	assert.equal(client.asks.length, 2, 'the poll asked');
	await signIn(B);
	client.asks[1].resolve(dashboard(1));
	await delivered();
	assert.equal(shownConnections(), null, "A's late answer must not be shown to B");

	assert.equal(client.asks.length, 3, "B's request was not left waiting on A's");
	client.asks[2].resolve(dashboard(2));
	await delivered();
	assert.equal(shownConnections(), 2);

	// The next poll asks again: A's request did not end B's, nor B's leave one stranded
	mock.timers.tick(3000);
	assert.equal(client.asks.length, 4);
	client.asks[3].resolve(dashboard(3));
	await delivered();
	assert.equal(shownConnections(), 3);
});

test("the last account's late failure is not the new account's error", async () => {
	const client = await startStore(A);
	await signIn(B);
	client.asks[0].reject(new Error('permission denied'));
	await delivered();
	assert.equal(dashboardDataSnapshot().error, null, "A's denial must not show as B's");
	client.asks[1].resolve(dashboard(2));
	await delivered();
	assert.equal(shownConnections(), 2);
});

test('an account change while the store is stopped empties it and fetches nothing', async () => {
	const client = await startStore(A);
	client.asks[0].resolve(dashboard(1));
	await delivered();

	// Every consumer unmounted, the shell still connected
	stopStore?.();
	stopStore = () => setDashboardDataConnected(false);
	await signIn(B);
	assert.equal(shownConnections(), null);
	assert.equal(client.asks.length, 1, 'no request while no one is mounted');
});
