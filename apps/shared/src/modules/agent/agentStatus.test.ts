// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The agent-status store: one aggregate state for the rail, derived from the
// open sessions' own states. Not connected is 'offline' whatever the sessions
// say; connected with nothing open is 'idle'; otherwise the most urgent
// session state wins (needs-you > stuck > working > thinking > done >
// listening > ready), ties going to the focused session, then the most recent
// change. 'done' holds for DONE_HOLD_MS and then turns to 'ready' by itself.
// A session is open while any view holds it (openAgentSession), and only a
// held session's reports count. The connection level seeds from the realm's
// ConnectionManager and follows the retained `host:connection` topic.
//
// The store lives on globalThis, so each test starts from a fresh one by
// dropping that record. The shell is the test stub (scripts/stub-shell.cjs);
// each test installs its own ConnectionManager stand-in, whose topic a test
// can publish on.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { afterEach, beforeEach, test } from 'node:test';

import { DONE_HOLD_MS, getAgentSessionState, getAgentStatus, openAgentSession, reportAgentSession, setAgentConnection, subscribeAgentStatus } from './agentStatus';

const load = createRequire(__filename);
const shellStub = load('shell') as Record<string, unknown>;
const STORE_KEY = Symbol.for('rocketride.agent.status');

/** A ConnectionManager stand-in: a connection level, and retained topics a test publishes on. */
class FakeConnection {
	connected = false;
	readonly topics = new Map<string, Set<(snapshot: unknown) => void>>();
	isConnected(): boolean {
		return this.connected;
	}
	subscribe(topic: string, cb: (snapshot: unknown) => void): () => void {
		const subs = this.topics.get(topic) ?? new Set();
		subs.add(cb);
		this.topics.set(topic, subs);
		return () => subs.delete(cb);
	}
	publish(topic: string, snapshot: unknown): void {
		for (const cb of [...(this.topics.get(topic) ?? [])]) cb(snapshot);
	}
}

let cm: FakeConnection;
const realManager = shellStub.ConnectionManager;

/** Drops the realm's store so the next call creates a fresh one. */
function freshStore(): void {
	delete (globalThis as unknown as Record<symbol, unknown>)[STORE_KEY];
}

/** Waits `ms` of real time. */
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Opens sessions (held for the rest of the test) and reports each one's state. */
function open(states: Record<string, Parameters<typeof reportAgentSession>[1]['state']>): void {
	for (const [id, state] of Object.entries(states)) {
		openAgentSession(id);
		reportAgentSession(id, { state });
	}
}

beforeEach(() => {
	freshStore();
	cm = new FakeConnection();
	shellStub.ConnectionManager = { getInstance: () => cm };
});
afterEach(() => {
	freshStore();
	shellStub.ConnectionManager = realManager;
});

// =============================================================================
// DERIVATION
// =============================================================================

test('not connected is offline, whatever the sessions say', () => {
	open({ a: 'thinking' });
	assert.equal(getAgentStatus().state, 'offline');
	assert.equal(getAgentStatus().sessionId, undefined);
	assert.equal(getAgentSessionState('a'), 'offline');
});

test('connected with no open session is idle', () => {
	setAgentConnection(true);
	assert.equal(getAgentStatus().state, 'idle');
});

test('the most urgent session state wins', () => {
	setAgentConnection(true);
	open({ a: 'ready', b: 'listening' });
	assert.deepEqual([getAgentStatus().state, getAgentStatus().sessionId], ['listening', 'b']);
	open({ c: 'thinking' });
	assert.equal(getAgentStatus().state, 'thinking');
	reportAgentSession('a', { state: 'needs-you' });
	assert.deepEqual([getAgentStatus().state, getAgentStatus().sessionId], ['needs-you', 'a']);
	reportAgentSession('b', { state: 'stuck' });
	assert.deepEqual([getAgentStatus().state, getAgentStatus().sessionId], ['needs-you', 'a'], 'a question is never hidden behind an error');
	reportAgentSession('a', { state: 'thinking' });
	assert.deepEqual([getAgentStatus().state, getAgentStatus().sessionId], ['stuck', 'b'], 'answered: the error shows');
});

test("'working' ranks between needs-you and thinking, 'done' between thinking and listening", () => {
	setAgentConnection(true);
	open({ t: 'thinking', w: 'working' });
	assert.equal(getAgentStatus().state, 'working');
	open({ n: 'needs-you' });
	assert.equal(getAgentStatus().state, 'needs-you');
	freshStore();
	setAgentConnection(true);
	open({ l: 'listening', d: 'done' });
	assert.equal(getAgentStatus().state, 'done');
	open({ t: 'thinking' });
	assert.equal(getAgentStatus().state, 'thinking');
});

test('a tie goes to the focused session, then to the most recent change', async () => {
	setAgentConnection(true);
	open({ a: 'thinking' });
	await sleep(2);
	open({ b: 'thinking' });
	assert.equal(getAgentStatus().sessionId, 'b');
	reportAgentSession('a', { focused: true });
	assert.equal(getAgentStatus().sessionId, 'a');
	reportAgentSession('a', { focused: false });
	assert.equal(getAgentStatus().sessionId, 'b');
});

test('each session keeps its own state', () => {
	setAgentConnection(true);
	open({ a: 'stuck', b: 'listening' });
	assert.equal(getAgentSessionState('a'), 'stuck');
	assert.equal(getAgentSessionState('b'), 'listening');
	assert.equal(getAgentSessionState('never-reported'), 'ready');
});

test("'done' holds, then turns to 'ready' by itself", async () => {
	setAgentConnection(true);
	open({ a: 'done' });
	assert.equal(getAgentStatus().state, 'done');
	await sleep(DONE_HOLD_MS + 50);
	assert.equal(getAgentStatus().state, 'ready');
	assert.equal(getAgentSessionState('a'), 'ready');
});

test("a newer report replaces a held 'done'", async () => {
	setAgentConnection(true);
	open({ a: 'done' });
	reportAgentSession('a', { state: 'listening' });
	await sleep(DONE_HOLD_MS + 50);
	assert.equal(getAgentStatus().state, 'listening');
});

test('the snapshot is stable between changes, and subscribers hear each change', () => {
	setAgentConnection(true);
	let heard = 0;
	const off = subscribeAgentStatus(() => heard++);
	const before = getAgentStatus();
	assert.equal(getAgentStatus(), before);
	openAgentSession('a');
	reportAgentSession('a', { state: 'ready' });
	assert.equal(heard, 1);
	assert.notEqual(getAgentStatus(), before);
	off();
	reportAgentSession('a', { state: 'thinking' });
	assert.equal(heard, 1);
});

// =============================================================================
// OPEN SESSIONS
// =============================================================================

test('a session stays open while any view holds it', () => {
	setAgentConnection(true);
	const first = openAgentSession('a');
	const second = openAgentSession('a');
	assert.equal(getAgentStatus().state, 'ready');
	reportAgentSession('a', { state: 'thinking' });
	first();
	first();
	assert.equal(getAgentStatus().state, 'thinking', 'a release counts once');
	second();
	assert.equal(getAgentStatus().state, 'idle');
});

test('a report for a session no view holds is ignored, so a late one cannot open it again', () => {
	setAgentConnection(true);
	reportAgentSession('never-held', { state: 'thinking' });
	assert.equal(getAgentStatus().state, 'idle');
	const release = openAgentSession('a');
	release();
	reportAgentSession('a', { state: 'listening' });
	assert.equal(getAgentStatus().state, 'idle');
	assert.equal(getAgentSessionState('a'), 'ready', 'not open: nothing reported');
});

test('a close forgets the session and its holds; an old hold released later closes nothing new', () => {
	setAgentConnection(true);
	const old = openAgentSession('a');
	reportAgentSession('a', { state: 'thinking' });
	reportAgentSession('a', { closed: true });
	assert.equal(getAgentStatus().state, 'idle');
	reportAgentSession('a', { state: 'thinking' });
	assert.equal(getAgentStatus().state, 'idle', 'its holds went with it');
	openAgentSession('a');
	reportAgentSession('a', { state: 'listening' });
	old();
	assert.equal(getAgentStatus().state, 'listening', 'the new hold keeps it open');
});

test('closing the focused session keeps the focus, which counts again when it reopens', async () => {
	setAgentConnection(true);
	open({ b: 'thinking' });
	await sleep(2);
	const release = openAgentSession('a');
	reportAgentSession('a', { state: 'thinking', focused: true });
	release();
	assert.deepEqual([getAgentStatus().state, getAgentStatus().sessionId], ['thinking', 'b'], 'a closed session never drives the rail');
	open({ c: 'thinking' });
	assert.equal(getAgentStatus().sessionId, 'c');
	open({ a: 'thinking' });
	assert.equal(getAgentStatus().sessionId, 'a', 'the sidebar still fronts it');
});

// =============================================================================
// CONNECTION
// =============================================================================

test('the level seeds from the connection manager', () => {
	cm.connected = true;
	open({ a: 'listening' });
	assert.equal(getAgentStatus().state, 'listening');
});

test('the host:connection topic moves offline and back to the derived state', () => {
	open({ a: 'thinking' });
	assert.equal(getAgentStatus().state, 'offline');
	assert.equal(cm.topics.get('host:connection')?.size, 1, 'bound once, on the host connection topic');
	let heard = 0;
	subscribeAgentStatus(() => heard++);
	cm.publish('host:connection', { connected: true });
	assert.equal(getAgentStatus().state, 'thinking');
	assert.equal(heard, 1);
	cm.publish('host:connection', { connected: false });
	assert.equal(getAgentStatus().state, 'offline');
	assert.equal(getAgentSessionState('a'), 'offline');
});

test('a retraction of the topic keeps the last level', () => {
	open({ a: 'ready' });
	cm.publish('host:connection', { connected: true });
	cm.publish('host:connection', undefined);
	assert.equal(getAgentStatus().state, 'ready');
	cm.publish('host:connection', { connected: false });
	cm.publish('host:connection', undefined);
	assert.equal(getAgentStatus().state, 'offline');
});

test('setAgentConnection and reportAgentSession bind the topic first, so a later seed never undoes them', () => {
	cm.connected = true;
	setAgentConnection(false);
	assert.equal(cm.topics.get('host:connection')?.size, 1);
	assert.equal(getAgentStatus().state, 'offline', 'the explicit level stands');
});
