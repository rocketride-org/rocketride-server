// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The developer-id gate kept current: what useDeveloperIdGate follows.
 *
 * The hook is a thin binding over watchDeveloperGate (DeveloperIdGate.tsx);
 * this suite drives the watch with a fake ConnectionManager shaped like the
 * ROOT realm's (rocket-ui): its own account snapshot is the connect-time
 * one and never changes, while the client's account is what the server's
 * push replaces. Run via `shared:test` (node --import tsx --test).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { DEVELOPER_STATUS_TIMEOUT_MS, watchDeveloperGate } from './developerGateWatch';
import type { DeveloperGateEvent, IDeveloperGateManager } from './developerGateWatch';
import { noteRegistered } from './developerRequired';
import type { IDeveloperGate, IPlayAccount } from './developerRequired';

// =============================================================================
// Fixtures
// =============================================================================

/** A SaaS account whose organization has this developer id (absent: the key is left out). */
function saas(organizationId: string, developerId?: string | null, permissions: string[] = ['org.admin']): IPlayAccount {
	return { capabilities: ['saas'], organization: { id: organizationId, permissions, ...(developerId !== undefined ? { developerId } : {}) } };
}

/** The fake realm: what it holds, and the events it can raise. */
interface IFakeRealm {
	cm: IDeveloperGateManager;
	/** The manager's connection flag. */
	setConnected(connected: boolean): void;
	/** The client's account (the server's push replaces it); the manager's own snapshot is left as it was. */
	setClientAccount(account: IPlayAccount | undefined): void;
	/** Raises one shell event. */
	emit(event: DeveloperGateEvent): void;
	/** The developer_status calls the client received, with their time limits. */
	statusCalls: (number | undefined)[];
	/** How many listeners are subscribed. */
	listenerCount(): number;
}

/**
 * A ConnectionManager shaped like the root realm's.
 *
 * @param start - The connection flag, the client's account, the manager's connect-time snapshot, and the developer_status answer.
 * @returns The fake.
 */
function realm(start: { connected: boolean; clientAccount?: IPlayAccount; snapshot?: IPlayAccount; status?: () => Promise<{ developerId: string | null }> }): IFakeRealm {
	let connected = start.connected;
	let clientAccount = start.clientAccount;
	const snapshot = start.snapshot;
	const statusCalls: (number | undefined)[] = [];
	const listeners = new Map<string, Set<() => void>>();
	const client = {
		getAccountInfo: () => clientAccount,
		developerStatus: (options?: { timeout?: number }) => {
			statusCalls.push(options?.timeout);
			return start.status ? start.status() : Promise.resolve({ developerId: null });
		},
	};
	const cm: IDeveloperGateManager = {
		isConnected: () => connected,
		isStatusKnown: () => true,
		getClient: () => client,
		getAccountInfo: () => snapshot,
		on: (event, listener) => {
			const set = listeners.get(event) ?? new Set<() => void>();
			listeners.set(event, set);
			set.add(listener);
			return () => {
				set.delete(listener);
			};
		},
	};
	return {
		cm,
		setConnected: (next) => {
			connected = next;
		},
		setClientAccount: (next) => {
			clientAccount = next;
		},
		emit: (event) => {
			for (const listener of [...(listeners.get(event) ?? [])]) listener();
		},
		statusCalls,
		listenerCount: () => [...listeners.values()].reduce((n, set) => n + set.size, 0),
	};
}

/** Lets the lookup's promise chain settle. */
function settle(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

// =============================================================================
// Tests
// =============================================================================

test('the account push opens the gate in the root realm: the client is read, not the connect-time snapshot', () => {
	// The connect-time snapshot says none, and keeps saying it: only the client carries the push
	const r = realm({ connected: true, snapshot: saas('org-push', ''), clientAccount: saas('org-push', '') });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	assert.equal(watch.current().state, 'blocked');
	r.setClientAccount(saas('org-push', 'acme_labs'));
	r.emit('shell:accountUpdate');
	assert.deepEqual(seen.map((g) => g.state), ['pass']);
	assert.equal(r.cm.getAccountInfo()?.organization?.developerId, '', 'the snapshot never changed');
	watch.dispose();
});

test('a VS Code webview before its first status delivery shows the loading state, never the product, and goes straight to the gate for a connected organization with no id (R486)', () => {
	const r = realm({ connected: false });
	let known = false;
	const cm: IDeveloperGateManager = { ...r.cm, isStatusKnown: () => known };
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(cm, (gate) => seen.push(gate));
	assert.equal(watch.current().state, 'loading', 'not heard yet is not offline');
	// step: the first delivery: the root is connected, and the account names no id
	known = true;
	r.setConnected(true);
	r.setClientAccount(saas('org-unheard', ''));
	r.emit('shell:statusChange');
	assert.deepEqual(seen.map((g) => g.state), ['blocked'], 'loading went straight to the gate: the product never showed');
	watch.dispose();
});

test('a VS Code webview whose first status delivery says offline passes then (R486)', () => {
	const r = realm({ connected: false });
	let known = false;
	const watch = watchDeveloperGate({ ...r.cm, isStatusKnown: () => known }, () => undefined);
	assert.equal(watch.current().state, 'loading');
	known = true;
	r.emit('shell:statusChange');
	assert.equal(watch.current().state, 'pass');
	watch.dispose();
});

test('a sign-out clears a shown gate on the connection change alone (no account push)', () => {
	const r = realm({ connected: true, clientAccount: saas('org-signout', '') });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	assert.equal(watch.current().state, 'blocked');
	r.setConnected(false);
	r.setClientAccount(undefined);
	r.emit('shell:statusChange');
	assert.deepEqual(seen.map((g) => g.state), ['pass']);
	watch.dispose();
});

test('loading until the account is delivered, then blocked for a SaaS organization with none', () => {
	const r = realm({ connected: true });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	assert.equal(watch.current().state, 'loading');
	r.setClientAccount(saas('org-load-blocked', ''));
	r.emit('shell:accountUpdate');
	assert.deepEqual(seen.map((g) => g.state), ['blocked']);
	watch.dispose();
});

test('loading until the account is delivered, then the product for OSS or an organization with an id', () => {
	for (const account of [{ capabilities: ['oss'], organization: { id: 'local', developerId: 'rocketride', permissions: ['org.admin'] } }, saas('org-load-pass', 'acme')]) {
		const r = realm({ connected: true });
		const seen: IDeveloperGate[] = [];
		const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
		assert.equal(watch.current().state, 'loading');
		r.setClientAccount(account);
		r.emit('shell:login');
		assert.deepEqual(seen.map((g) => g.state), ['pass']);
		watch.dispose();
	}
});

test('the key absent: developer_status is asked once per organization, with its time limit, and none is the gate', async () => {
	const r = realm({ connected: true, clientAccount: saas('org-absent-none'), status: async () => ({ developerId: null }) });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	assert.equal(watch.current().state, 'loading');
	await settle();
	assert.deepEqual(seen.map((g) => g.state), ['blocked']);
	// Another push for the same organization asks nothing more
	r.emit('shell:accountUpdate');
	await settle();
	assert.deepEqual(r.statusCalls, [DEVELOPER_STATUS_TIMEOUT_MS]);
	watch.dispose();
});

test('the key absent: an id from developer_status is the product', async () => {
	const r = realm({ connected: true, clientAccount: saas('org-absent-id'), status: async () => ({ developerId: 'acme' }) });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	await settle();
	assert.deepEqual(seen.map((g) => g.state), ['pass']);
	watch.dispose();
});

test('the key absent: a failed developer_status is the gate (the server decides when Register is pressed)', async () => {
	const r = realm({ connected: true, clientAccount: saas('org-absent-failed'), status: () => Promise.reject(new Error('Request timed out after 10000ms')) });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	await settle();
	assert.deepEqual(seen.map((g) => g.state), ['blocked']);
	watch.dispose();
});

test('a registration made on the gate page opens it on refresh, before the account push', () => {
	const r = realm({ connected: true, clientAccount: saas('org-refresh', '') });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	assert.equal(watch.current().state, 'blocked');
	noteRegistered('org-refresh', 'acme_labs');
	watch.refresh();
	assert.deepEqual(seen.map((g) => g.state), ['pass']);
	watch.dispose();
});

test('an unchanged decision is not reported, and nothing is after dispose', () => {
	const r = realm({ connected: true, clientAccount: saas('org-quiet', '') });
	const seen: IDeveloperGate[] = [];
	const watch = watchDeveloperGate(r.cm, (gate) => seen.push(gate));
	r.emit('shell:accountUpdate');
	r.emit('shell:statusChange');
	assert.deepEqual(seen, []);
	watch.dispose();
	assert.equal(r.listenerCount(), 0);
	r.setConnected(false);
	r.emit('shell:statusChange');
	assert.deepEqual(seen, []);
});
