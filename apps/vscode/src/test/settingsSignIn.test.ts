// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS SIGN-IN RETURN — the Settings tab hands the host's return to the shell
// =============================================================================
//
// A connection sign-in from Settings › Agent Connections returns on the
// extension host's deep link; the host publishes it on a retained topic and
// the Settings page hands it to the sign-in waiting for it (the shell's
// deliverSignInReturn), once. The page itself cannot be rendered under this
// runner, so the reader it mounts is tested over a retained bus stand-in
// that replays the held value to a new subscriber, as the real one does.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { SETTINGS_SIGN_IN_TOPIC, handSignInReturns } from '../shared/util/settingsSignIn';
import type { SettingsSignInReturn, ISignInReturnBus } from '../shared/util/settingsSignIn';

/**
 * A retained bus: each topic holds its last value, replayed to a new subscriber.
 *
 * @returns The bus, and what each topic holds now.
 */
function retainedBus(): { bus: ISignInReturnBus; held: Map<string, unknown> } {
	const held = new Map<string, unknown>();
	const handlers = new Map<string, Set<(snapshot: unknown) => void>>();
	const bus: ISignInReturnBus = {
		subscribe(topic, handler) {
			const set = handlers.get(topic) ?? new Set();
			handlers.set(topic, set);
			set.add(handler);
			if (held.has(topic)) handler(held.get(topic));
			return () => set.delete(handler);
		},
		publish(topic, snapshot) {
			if (snapshot === undefined) held.delete(topic);
			else held.set(topic, snapshot);
			for (const handler of [...(handlers.get(topic) ?? [])]) handler(snapshot);
		},
	};
	return { bus, held };
}

test('a return the host publishes is handed to the sign-in waiting for it, once, and retracted', () => {
	const { bus, held } = retainedBus();
	const delivered: SettingsSignInReturn[] = [];
	handSignInReturns(bus, (params) => delivered.push(params));
	bus.publish(SETTINGS_SIGN_IN_TOPIC, { tokens: '{"access_token":"a"}', state: '{"node_id":""}' });
	assert.deepEqual(delivered, [{ tokens: '{"access_token":"a"}', state: '{"node_id":""}' }]);
	assert.equal(held.has(SETTINGS_SIGN_IN_TOPIC), false);
});

test('a return held while the page reloaded is handed over when the page reads it', () => {
	const { bus, held } = retainedBus();
	bus.publish(SETTINGS_SIGN_IN_TOPIC, { tokens: '{"access_token":"b"}', state: '' });
	const delivered: SettingsSignInReturn[] = [];
	handSignInReturns(bus, (params) => delivered.push(params));
	assert.deepEqual(delivered, [{ tokens: '{"access_token":"b"}', state: '' }]);
	assert.equal(held.has(SETTINGS_SIGN_IN_TOPIC), false);
});

test('a retraction or a value without tokens hands nothing over; a stopped reader reads nothing', () => {
	const { bus } = retainedBus();
	const delivered: SettingsSignInReturn[] = [];
	const stop = handSignInReturns(bus, (params) => delivered.push(params));
	bus.publish(SETTINGS_SIGN_IN_TOPIC, { state: 'only' });
	bus.publish(SETTINGS_SIGN_IN_TOPIC, { tokens: '', state: 'x' });
	bus.publish(SETTINGS_SIGN_IN_TOPIC, undefined);
	assert.deepEqual(delivered, []);
	stop();
	bus.publish(SETTINGS_SIGN_IN_TOPIC, { tokens: '{"access_token":"c"}', state: '' });
	assert.deepEqual(delivered, []);
});
