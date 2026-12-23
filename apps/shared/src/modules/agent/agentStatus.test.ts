// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { afterEach, beforeEach, mock, test } from 'node:test';

import { DONE_HOLD_MS, getAgentSessionState, getAgentStatus, openAgentSession, reportAgentSession } from './agentStatus';
import type { AgentMascotState } from './agentStatus';

beforeEach(() => {
	delete (globalThis as unknown as Record<symbol, unknown>)[Symbol.for('rocketride.agent.status')];
	mock.timers.enable({ apis: ['setTimeout', 'Date'] });
});
afterEach(() => {
	mock.timers.reset();
});

/** Opens each session (held to the end of the test) and reports its state. */
function open(states: Record<string, AgentMascotState>): void {
	for (const [id, state] of Object.entries(states)) {
		openAgentSession(id);
		reportAgentSession(id, { state });
	}
}

test('idle with nothing open, else the most urgent session wins', () => {
	// most urgent opened first, so a "most recent wins" rule would get every step wrong
	const ladder: AgentMascotState[] = ['needs-you', 'stuck', 'thinking', 'done', 'listening', 'ready'];
	const closes = ladder.map((state) => {
		const close = openAgentSession(state);
		reportAgentSession(state, { state });
		mock.timers.tick(1);
		return close;
	});
	for (const [i, state] of ladder.entries()) {
		assert.equal(getAgentStatus(), state);
		closes[i]!();
	}
	assert.equal(getAgentStatus(), 'idle');
});

test("'done' turns to 'ready' after the hold, unless something newer was reported", () => {
	open({ a: 'done', b: 'done' });
	reportAgentSession('b', { state: 'listening' });
	mock.timers.tick(DONE_HOLD_MS - 1);
	assert.equal(getAgentSessionState('a'), 'done');
	mock.timers.tick(1);
	assert.equal(getAgentSessionState('a'), 'ready');
	assert.equal(getAgentSessionState('b'), 'listening');
});

test('a session is open while any view holds it; a late report or an old hold never reopens or closes it', () => {
	const first = openAgentSession('a');
	const second = openAgentSession('a');
	reportAgentSession('a', { state: 'thinking' });
	first();
	assert.equal(getAgentStatus(), 'thinking');
	second();
	assert.equal(getAgentStatus(), 'idle');
	reportAgentSession('a', { state: 'thinking' });
	assert.equal(getAgentStatus(), 'idle', 'a report from a view already gone');
	// a close drops every hold, so one released after the session reopened closes nothing
	const old = openAgentSession('a');
	reportAgentSession('a', { closed: true });
	openAgentSession('a');
	reportAgentSession('a', { state: 'listening' });
	old();
	assert.equal(getAgentStatus(), 'listening');
});
