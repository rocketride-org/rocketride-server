// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * An engine start that ends without a connection settles the connection
 * status (R567, connection/engineStartFailure.ts): a FIRST start that fails
 * publishes "disconnected" with the error instead of leaving the start's
 * `connecting` for good, so the first-connect window ends and a webview's
 * developer-id gate decides (it no longer shows "Loading your account…" for
 * good); a later successful start still connects.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { engineReadyWithoutAddressStatus, engineStartEndStatus } from '../connection/engineStartFailure';
import { FirstConnectWatch } from '../connection/firstConnect';

/** The states a webview's ConnectionManager reads as not settled (the shell's TRANSITIONAL_ROOT_STATES, #3787). */
const UNSETTLED = new Set(['connecting', 'starting-engine']);

test('a first engine start that fails publishes disconnected with the error: the first-connect window ends, and the gate reads it as settled', () => {
	// step: the start's progress showed connecting; nothing is connected yet
	const ended = engineStartEndStatus({ phase: 'error', mode: 'local', error: 'download failed: 403' }, { targetMode: 'local', state: 'connecting' });
	assert.deepEqual(ended, { state: 'disconnected', lastError: 'download failed: 403' });
	const watch = new FirstConnectWatch();
	const published = watch.publishable({ ...ended!, hasCredentials: true });
	assert.equal(published.state, 'disconnected', 'not republished as connecting');
	assert.equal(watch.isPending(), false, 'an error ends the first-connect window');
	assert.equal(UNSETTLED.has(published.state), false, "the webview reads it as settled: the gate decides instead of loading for good");
});

test('a failed start with no error text still names a failure', () => {
	assert.deepEqual(engineStartEndStatus({ phase: 'error', mode: 'local', message: 'Engine exited during startup' }, { targetMode: 'local', state: 'connecting' }), { state: 'disconnected', lastError: 'Engine exited during startup' });
	assert.deepEqual(engineStartEndStatus({ phase: 'error', mode: 'local' }, { targetMode: 'local', state: 'connecting' }), { state: 'disconnected', lastError: 'The engine failed to start' });
});

test("an idle during a start (the local engine's 'Engine installed' before its server starts) does not settle the status: the start goes on to connect", () => {
	assert.equal(engineStartEndStatus({ phase: 'idle', mode: 'local', message: 'Engine installed' }, { targetMode: 'local', state: 'connecting' }), null);
	assert.equal(engineStartEndStatus({ phase: 'idle', mode: 'docker', message: 'Container not installed' }, { targetMode: 'docker', state: 'disconnected' }), null);
});

test("another mode's engine, or an engine this manager is connected to, is not this rule's: the connected-engine handling applies", () => {
	assert.equal(engineStartEndStatus({ phase: 'error', mode: 'docker', error: 'x' }, { targetMode: 'local', state: 'connecting' }), null, 'another mode');
	assert.equal(engineStartEndStatus({ phase: 'error', mode: 'local', error: 'x' }, { targetMode: 'local', connectedMode: 'local', state: 'connected' }), null, 'connected: the existing teardown handles it');
});

test('a later successful start still connects: after the failure, its progress and connection are published as they are', () => {
	const watch = new FirstConnectWatch();
	watch.publishable({ state: 'disconnected', lastError: 'download failed: 403' });
	assert.deepEqual(watch.publishable({ state: 'connecting' }), { state: 'connecting' });
	assert.deepEqual(watch.publishable({ state: 'connected' }), { state: 'connected' });
	// step: the rule never touches a status once something is connected
	assert.equal(engineStartEndStatus({ phase: 'idle', mode: 'local' }, { targetMode: 'local', connectedMode: 'local', state: 'connected' }), null);
});

test("a 'ready' with no address settles a status the start left at connecting (it cannot be connected to), and only then", () => {
	assert.deepEqual(engineReadyWithoutAddressStatus({ mode: 'local' }, { targetMode: 'local', state: 'connecting' }), { state: 'disconnected', lastError: 'The engine reported ready without an address' });
	assert.equal(engineReadyWithoutAddressStatus({ mode: 'local', uri: 'http://localhost:5' }, { targetMode: 'local', state: 'connecting' }), null, 'an address: the connect starts');
	assert.equal(engineReadyWithoutAddressStatus({ mode: 'local' }, { targetMode: 'local', state: 'disconnected' }), null, 'already settled');
	assert.equal(engineReadyWithoutAddressStatus({ mode: 'local' }, { targetMode: 'local', connectedMode: 'local', state: 'connected' }), null, 'connected');
});
