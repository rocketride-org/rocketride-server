// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: the engine map's subscription references and the account watch.
//
// Pins that every reference goes back to the client that took it, also once
// the connection is gone (the client keeps its monitor registry and replays
// it on the next login); that an answer arriving after its subscription was
// given back changes neither the count nor the error of the one that
// followed; when kept history must go because the signed-in account
// changed; and that such a change clears the map and, while the feed runs,
// asks for the new account's snapshot.
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/useEngineMap.test.ts
// The module under test imports the shell barrel, which pulls the shell's
// stylesheets; the preload stubs those, and the shell itself is the real one.
// =============================================================================

import assert from 'node:assert/strict';
import { afterEach, mock, test } from 'node:test';
import { ConnectionManager } from 'shell';

import { MapSubscriptionRefs, NO_PERMISSION, accountKey, engineMapSnapshot, retainEngineMap, setEngineMapConnected, watchAccount } from './useEngineMap';
import type { IAccountEvents, IAccountIdentity, IMapSubscriptionAnswer, MapSubscriber } from './useEngineMap';

// =============================================================================
// HELPERS
// =============================================================================

/** One addMonitor call, answered when the test says. */
interface IPendingAdd {
	resolve(): void;
	reject(err: unknown): void;
}

/** A client whose subscriptions are answered by the test, and which counts what it is given back. */
class StandInClient implements MapSubscriber {
	/** Every add, in call order. */
	readonly adds: IPendingAdd[] = [];
	/** How many references were given back. */
	removes = 0;

	addMonitor(): Promise<void> {
		return new Promise<void>((resolve, reject) => this.adds.push({ resolve, reject }));
	}

	removeMonitor(): Promise<void> {
		this.removes += 1;
		return Promise.resolve();
	}
}

/** What the answers handed to the refs said. */
interface IAnswers extends IMapSubscriptionAnswer {
	/** How many said landed. */
	landings: number;
	/** The refusals, in order. */
	refusals: unknown[];
}

/** An answer sink that records what it is told. */
function answers(): IAnswers {
	const sink: IAnswers = {
		landings: 0,
		refusals: [],
		landed: () => {
			sink.landings += 1;
		},
		refused: (err) => {
			sink.refusals.push(err);
		},
	};
	return sink;
}

/** Let every answer already given run its callbacks (ordered by the event loop, not by a clock). */
function settle(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

/** A connection manager whose account and events the test sets. */
class StandInManager implements IAccountEvents {
	account: IAccountIdentity | undefined;
	private readonly handlers = new Map<string, Set<() => void>>();

	constructor(account?: IAccountIdentity) {
		this.account = account;
	}

	on(event: 'shell:login' | 'shell:connected' | 'shell:accountUpdate' | 'shell:logout', handler: () => void): () => void {
		const set = this.handlers.get(event) ?? new Set();
		set.add(handler);
		this.handlers.set(event, set);
		return () => set.delete(handler);
	}

	getAccountInfo(): IAccountIdentity | undefined {
		return this.account;
	}

	/** Deliver one event to its handlers. */
	emit(event: 'shell:login' | 'shell:connected' | 'shell:accountUpdate' | 'shell:logout'): void {
		this.handlers.get(event)?.forEach((handler) => handler());
	}
}

const A = { userId: 'user-a', organization: { id: 'org-1' } };
const B = { userId: 'user-b', organization: { id: 'org-1' } };

// =============================================================================
// SUBSCRIPTION REFERENCES
// =============================================================================

test('every reference goes back to the client that took it, also once the connection is gone', async () => {
	const refs = new MapSubscriptionRefs();
	const client = new StandInClient();
	refs.add(client, answers());
	client.adds[0].resolve();
	await settle();

	// The connection dropped: nothing in this test connected the shell, so it reads offline
	assert.equal(ConnectionManager.getInstance().isConnected(), false);
	refs.releaseAll();
	assert.equal(client.removes, 1, 'the client keeps its registry offline and replays it on login: the reference must still go back');
	assert.equal(refs.count, 0);
});

test('an answer that arrives after its subscription was given back changes neither the count nor the error of the one that followed', async () => {
	const refs = new MapSubscriptionRefs();
	const client = new StandInClient();
	const said = answers();

	refs.add(client, said); // A, still unanswered
	refs.releaseAll(); // every consumer unmounted
	refs.add(client, said); // B, after a remount
	client.adds[1].resolve();
	await settle();
	assert.equal(said.landings, 1, 'B landed');

	client.adds[0].reject(new Error('A refused'));
	await settle();
	assert.equal(refs.count, 1, "A's refusal must not take B's reference");
	assert.deepEqual(said.refusals, [], "A's refusal must not show as B's error");

	client.adds[0].resolve();
	refs.releaseAll();
	assert.equal(client.removes, 2, "B's reference goes back on the next stop");
});

test("an ended subscription's success is not reported either", async () => {
	const refs = new MapSubscriptionRefs();
	const client = new StandInClient();
	const said = answers();
	refs.add(client, said);
	refs.releaseAll();
	client.adds[0].resolve();
	await settle();
	assert.equal(said.landings, 0);
});

test('a refusal of the live subscription gives its reference back and is reported', async () => {
	const refs = new MapSubscriptionRefs();
	const client = new StandInClient();
	const said = answers();
	const refusal = new Error('permission denied');
	refs.add(client, said);
	client.adds[0].reject(refusal);
	await settle();
	assert.equal(refs.count, 0);
	assert.deepEqual(said.refusals, [refusal]);
	refs.releaseAll();
	assert.equal(client.removes, 0, 'a refused add holds no reference to give back');
});

// =============================================================================
// ACCOUNT
// =============================================================================

test('accountKey: the person in their workspace, null when no one is signed in', () => {
	assert.equal(accountKey(A), 'user-a/org-1');
	assert.equal(accountKey({ userId: 'user-a', organization: null }), 'user-a/');
	assert.equal(accountKey({ userId: '' }), null);
	assert.equal(accountKey(undefined), null);
});

test('watchAccount: a sign-out drops the history', () => {
	const manager = new StandInManager(A);
	let drops = 0;
	watchAccount(manager, () => (drops += 1));
	manager.account = undefined;
	manager.emit('shell:logout');
	assert.equal(drops, 1);
});

test('watchAccount: another person signing in in place (no sign-out) drops the history, on any of the edges that bring the account', () => {
	for (const edge of ['shell:login', 'shell:connected', 'shell:accountUpdate'] as const) {
		const manager = new StandInManager(A);
		let drops = 0;
		watchAccount(manager, () => (drops += 1));
		manager.account = B;
		manager.emit(edge);
		assert.equal(drops, 1, edge);
	}
});

test('watchAccount: the same person in another workspace is another account', () => {
	const manager = new StandInManager(A);
	let drops = 0;
	watchAccount(manager, () => (drops += 1));
	manager.account = { userId: 'user-a', organization: { id: 'org-2' } };
	manager.emit('shell:accountUpdate');
	assert.equal(drops, 1);
});

test('watchAccount: the same person reconnecting, or their profile changing, keeps the history', () => {
	const manager = new StandInManager(A);
	let drops = 0;
	watchAccount(manager, () => (drops += 1));
	manager.emit('shell:connected');
	manager.account = { ...A, organization: { id: 'org-1' } };
	manager.emit('shell:accountUpdate');
	assert.equal(drops, 0);
});

test('watchAccount: an account cleared without a sign-out judges nothing until the next one is read', () => {
	const manager = new StandInManager(A);
	let drops = 0;
	watchAccount(manager, () => (drops += 1));
	manager.account = undefined;
	manager.emit('shell:accountUpdate');
	assert.equal(drops, 0, 'no one known: nothing to compare');
	manager.account = A;
	manager.emit('shell:connected');
	assert.equal(drops, 0, 'the same person came back');
	manager.account = B;
	manager.emit('shell:connected');
	assert.equal(drops, 1, 'someone else came back');
});

test('watchAccount: after a sign-out the next account starts a history of its own, which it keeps', () => {
	const manager = new StandInManager(A);
	let drops = 0;
	watchAccount(manager, () => (drops += 1));
	manager.account = undefined;
	manager.emit('shell:logout');
	manager.account = B;
	manager.emit('shell:connected');
	manager.emit('shell:accountUpdate');
	assert.equal(drops, 1, 'only the sign-out dropped');
});

test('watchAccount: unsubscribing stops the watch', () => {
	const manager = new StandInManager(A);
	let drops = 0;
	const off = watchAccount(manager, () => (drops += 1));
	off();
	manager.emit('shell:logout');
	assert.equal(drops, 0);
});

// =============================================================================
// THE FEED ACROSS AN ACCOUNT CHANGE
// =============================================================================
//
// Driven through the module's own store (retainEngineMap, as a mounted hook
// counts itself in) and the shell's real connection manager, whose account,
// client and connection state the test stands in for and whose events it
// emits. Each test signs out when it ends, which empties the store, so every
// test starts from nothing whatever ran before it.

/** Whose account the stand-in getAccountInfo answers with. */
let current: IAccountIdentity | undefined;

/** Stops the feed the running test started. */
let stopFeed: (() => void) | null = null;

/** Let the connection manager deliver what was emitted (it dispatches on a microtask). */
function delivered(): Promise<void> {
	return new Promise((resolve) => setImmediate(resolve));
}

/** Sign `who` in, with no sign-out before it: with someone already signed in, an account changed in place (an API-key sign-in). */
async function signIn(who: IAccountIdentity): Promise<void> {
	current = who;
	ConnectionManager.getInstance().emit('shell:connected', {});
	await delivered();
}

/** Sign `who` in, mount one consumer and connect: the feed subscribes on the returned client. */
async function startFeed(who: IAccountIdentity): Promise<StandInClient> {
	const cm = ConnectionManager.getInstance();
	const client = new StandInClient();
	mock.method(cm, 'getAccountInfo', () => current);
	mock.method(cm, 'isConnected', () => true);
	mock.method(cm, 'getClient', () => client);
	await signIn(who);
	const release = retainEngineMap();
	setEngineMapConnected(true);
	stopFeed = () => {
		release();
		setEngineMapConnected(false);
	};
	return client;
}

/** Deliver a snapshot holding one engine, as the server sends it on the DASHBOARD stream. */
async function deliverSnapshot(engineId: string): Promise<void> {
	const body = {
		action: 'engine_map',
		timestamp: 1_800_000_000,
		seq: 0,
		controls: [],
		engines: [{ id: engineId, kind: 'private', shape: ['rocketride.chat'], state: 'running', startTime: 1_800_000_000 }],
		globalSets: [],
	};
	ConnectionManager.getInstance().emit('shell:event', { event: { type: 'event', seq: 1, event: 'apaevt_dashboard', body } });
	await delivered();
}

/** Deliver the empty map the server sends a subscriber whose permission lapsed. */
async function deliverLapsedSnapshot(): Promise<void> {
	const body = { action: 'engine_map', timestamp: 1_800_000_000, seq: 0, controls: [], engines: [], globalSets: [], lapsed: true };
	ConnectionManager.getInstance().emit('shell:event', { event: { type: 'event', seq: 1, event: 'apaevt_dashboard', body } });
	await delivered();
}

/** The engine ids on the map the hook would draw. */
function enginesShown(): string[] {
	return Object.keys(engineMapSnapshot().state.engines);
}

afterEach(async () => {
	stopFeed?.();
	stopFeed = null;
	// A sign-out empties every kept thing, so the next test starts from nothing
	current = undefined;
	ConnectionManager.getInstance().emit('shell:logout', {});
	await delivered();
	mock.restoreAll();
});

test("an account changed in place while the feed runs: the last account's map is cleared and the new one's snapshot asked for", async () => {
	const client = await startFeed(A);
	assert.equal(client.adds.length, 1, 'the feed subscribed');
	client.adds[0].resolve();
	await settle();
	await deliverSnapshot('engine-a');
	assert.deepEqual(enginesShown(), ['engine-a'], "A's map is shown to A");

	await signIn(B);
	assert.equal(engineMapSnapshot().state.ready, false, "A's map must not be shown to B");
	assert.deepEqual(enginesShown(), []);
	assert.equal(client.adds.length, 2, "subscribed again, so B's own snapshot comes");
	assert.equal(client.removes, 1, "A's reference went back first: one subscription is held, not two");

	client.adds[1].resolve();
	await settle();
	await deliverSnapshot('engine-b');
	assert.deepEqual(enginesShown(), ['engine-b'], "B's snapshot is drawn");
});

test("a late answer to the last account's subscribe is not the new account's", async () => {
	const client = await startFeed(A);
	await signIn(B);
	client.adds[0].reject(new Error('permission denied'));
	await settle();
	assert.equal(engineMapSnapshot().error, null, "A's refusal must not show as B's error");
	assert.equal(client.adds.length, 2, "B's subscription was asked for");
	client.adds[1].resolve();
	await settle();
	assert.equal(engineMapSnapshot().error, null);
});

test('an account change while the feed is stopped empties the map and does not start the feed', async () => {
	const client = await startFeed(A);
	client.adds[0].resolve();
	await settle();
	await deliverSnapshot('engine-a');

	// Every consumer unmounted, the shell still connected
	stopFeed?.();
	stopFeed = () => setEngineMapConnected(false);
	assert.equal(client.removes, 1, 'the stop gave the reference back');

	await signIn(B);
	assert.deepEqual(enginesShown(), []);
	assert.equal(client.adds.length, 1, 'no subscription while no one is mounted');
	assert.equal(client.removes, 1);
});

test('a permission that lapses while the feed runs: the map is cleared with the reason, and comes back without it', async () => {
	const client = await startFeed(A);
	client.adds[0].resolve();
	await settle();
	await deliverSnapshot('engine-a');
	assert.equal(engineMapSnapshot().error, null);

	await deliverLapsedSnapshot();
	assert.deepEqual(enginesShown(), [], 'the cleared map is drawn');
	assert.equal(engineMapSnapshot().error, NO_PERMISSION, 'empty because the permission lapsed, not because nothing runs');

	await deliverSnapshot('engine-a');
	assert.deepEqual(enginesShown(), ['engine-a'], 'the map came back with the permission');
	assert.equal(engineMapSnapshot().error, null);
});
