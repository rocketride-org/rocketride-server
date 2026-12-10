// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The host's first-connect window (R526, connection/firstConnect.ts): while
 * the first connect is still to come, the root's initial "disconnected" is
 * published as `connecting`, so a webview's developer-id gate waits instead
 * of passing; the window ends for good at the first real status or when the
 * startup settles it, so a deliberate disconnect later is published as it is.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { FIRST_CONNECT_BACKSTOP_MS, FIRST_CONNECT_PENDING_STATE, FirstConnectWatch } from '../connection/firstConnect';

/** A status as the host's connection manager holds it, with a field the rule does not read. */
function status(state: string, lastError?: string): { state: string; lastError?: string; hasCredentials: boolean } {
	return { state, hasCredentials: true, ...(lastError ? { lastError } : {}) };
}

test('at window start the initial plain disconnected is published as connecting, the other fields kept, the given status unchanged', () => {
	const watch = new FirstConnectWatch();
	const initial = status('disconnected');
	assert.deepEqual(watch.publishable(initial), { state: FIRST_CONNECT_PENDING_STATE, hasCredentials: true });
	assert.equal(FIRST_CONNECT_PENDING_STATE, 'connecting', 'a state the webview ConnectionManager reads as not settled');
	assert.deepEqual(initial, status('disconnected'), 'the host status itself is not changed');
	assert.equal(watch.isPending(), true);
});

for (const [name, first] of [
	['the connect began', status('connecting')],
	['the local engine is starting', status('starting-engine')],
	['it connected', status('connected')],
	['an attempt failed', status('failed')],
	['the key was refused', status('auth-failed')],
	['a disconnect with an error', status('disconnected', 'engine exited')],
] as const) {
	test(`the window ends for good at the first real status (${name}), and a later disconnected is published as it is: a deliberate disconnect is never held behind the gate`, () => {
		const watch = new FirstConnectWatch();
		watch.publishable(status('disconnected'));
		assert.deepEqual(watch.publishable(first), first);
		assert.equal(watch.isPending(), false);
		assert.deepEqual(watch.publishable(status('disconnected')), status('disconnected'));
	});
}

test('settle ends the window (welcome page, no credentials, the reconcile finished, the backstop): it reports true once, then false', () => {
	const watch = new FirstConnectWatch();
	assert.equal(watch.settle(), true, 'this call ended it: the host sends the status again');
	assert.equal(watch.settle(), false, 'already ended: nothing to send');
	assert.deepEqual(watch.publishable(status('disconnected')), status('disconnected'));
});

test('the backstop is bounded: no startup holds the gate longer than a minute', () => {
	assert.ok(FIRST_CONNECT_BACKSTOP_MS > 0 && FIRST_CONNECT_BACKSTOP_MS <= 60_000);
});
