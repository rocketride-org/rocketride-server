// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { afterEach, beforeEach, mock, test } from 'node:test';

import { DONE_HOLD_MS, getAgentSessionState, getAgentStatus, openAgentSession, reportAgentSession, setAgentConnection } from './agentStatus';
import type { AgentMascotState } from './agentStatus';

const shellStub = createRequire(__filename)('shell') as Record<string, unknown>;
const realManager = shellStub.ConnectionManager;
let managerConnected = false;
/** Publishes on the manager's `host:connection` topic. */
let publish: (snapshot: unknown) => void = () => undefined;

beforeEach(() => {
	delete (globalThis as unknown as Record<symbol, unknown>)[Symbol.for('rocketride.agent.status')];
	managerConnected = false;
	shellStub.ConnectionManager = { getInstance: () => ({ isConnected: () => managerConnected, subscribe: (_topic: string, cb: typeof publish) => ((publish = cb), () => undefined) }) };
	mock.timers.enable({ apis: ['setTimeout', 'Date'] });
});
afterEach(() => {
	mock.timers.reset();
	shellStub.ConnectionManager = realManager;
});

/** Opens each session (held to the end of the test) and reports its state. */
function open(states: Record<string, AgentMascotState>): void {
	for (const [id, state] of Object.entries(states)) {
		openAgentSession(id);
		reportAgentSession(id, { state });
	}
}

test('offline while disconnected, idle with nothing open, else the most urgent session wins', () => {
	open({ a: 'thinking' });
	assert.equal(getAgentStatus().state, 'offline');
	assert.equal(getAgentSessionState('a'), 'offline');
	setAgentConnection(true);
	reportAgentSession('a', { closed: true });
	// most urgent opened first, so a "most recent wins" rule would get every step wrong
	const ladder: AgentMascotState[] = ['needs-you', 'stuck', 'thinking', 'done', 'listening', 'ready'];
	const closes = ladder.map((state) => {
		const close = openAgentSession(state);
		reportAgentSession(state, { state });
		mock.timers.tick(1);
		return close;
	});
	for (const [i, state] of ladder.entries()) {
		assert.deepEqual([getAgentStatus().state, getAgentStatus().sessionId], [state, state]);
		closes[i]!();
	}
	assert.equal(getAgentStatus().state, 'idle');
});

test('a tie goes to the focused session, then to the most recent change', () => {
	setAgentConnection(true);
	open({ a: 'thinking' });
	mock.timers.tick(1);
	open({ b: 'thinking' });
	assert.equal(getAgentStatus().sessionId, 'b');
	reportAgentSession('a', { focused: true });
	assert.equal(getAgentStatus().sessionId, 'a');
	reportAgentSession('a', { focused: false });
	assert.equal(getAgentStatus().sessionId, 'b');
});

test("'done' turns to 'ready' after the hold, unless something newer was reported", () => {
	setAgentConnection(true);
	open({ a: 'done', b: 'done' });
	reportAgentSession('b', { state: 'listening' });
	mock.timers.tick(DONE_HOLD_MS - 1);
	assert.equal(getAgentSessionState('a'), 'done');
	mock.timers.tick(1);
	assert.equal(getAgentSessionState('a'), 'ready');
	assert.equal(getAgentSessionState('b'), 'listening');
});

test('a session is open while any view holds it; a late report or an old hold never reopens or closes it', () => {
	setAgentConnection(true);
	const first = openAgentSession('a');
	const second = openAgentSession('a');
	reportAgentSession('a', { state: 'thinking' });
	first();
	assert.equal(getAgentStatus().state, 'thinking');
	second();
	assert.equal(getAgentStatus().state, 'idle');
	reportAgentSession('a', { state: 'thinking' });
	assert.equal(getAgentStatus().state, 'idle', 'a report from a view already gone');
	// a close drops every hold, so one released after the session reopened closes nothing
	const old = openAgentSession('a');
	reportAgentSession('a', { closed: true });
	openAgentSession('a');
	reportAgentSession('a', { state: 'listening' });
	old();
	assert.equal(getAgentStatus().state, 'listening');
});

test('the level seeds from the connection manager and follows host:connection; a retraction keeps the last level', () => {
	managerConnected = true;
	open({ a: 'listening' });
	assert.equal(getAgentStatus().state, 'listening');
	publish({ connected: false });
	publish(undefined);
	assert.equal(getAgentStatus().state, 'offline');
	publish({ connected: true });
	publish(undefined);
	assert.equal(getAgentStatus().state, 'listening');
});
