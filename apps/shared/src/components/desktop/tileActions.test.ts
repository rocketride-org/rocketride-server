// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { listedByPin, removeNeedsConfirm, tileActions } from './tileActions';

const BOTH = { remove: true, unsubscribe: true };

test('a tile the server lists by pin offers no Remove: an @me/@team deploy or a local dev registration', () => {
	const pinned = { kind: 'app' as const, public: false };
	assert.equal(listedByPin(pinned), true);
	assert.deepEqual(tileActions(pinned, 'free', BOTH, true), { remove: false, unsubscribe: false, any: false });
	// A pinned paid app still offers its own Cancel, so its Remove row stays
	assert.deepEqual(tileActions(pinned, 'subscribed', BOTH, true), { remove: false, unsubscribe: true, any: true });
});

test('a public app and an agent keep Remove', () => {
	assert.deepEqual(tileActions({ public: true }, 'free', BOTH, true), { remove: true, unsubscribe: false, any: true });
	// An agent is listed by its desktop row whatever its audience
	const agent = { kind: 'pipe' as const, public: false };
	assert.equal(listedByPin(agent), false);
	assert.deepEqual(tileActions(agent, 'free', BOTH, true), { remove: true, unsubscribe: false, any: true });
	// An entry with no audience flag (signed-out inventory) is not taken for a pin
	assert.equal(listedByPin({}), false);
});

test('past due offers Cancel and never Remove; the Remove row shows only while an action remains', () => {
	assert.deepEqual(tileActions({ public: true }, 'past_due', BOTH, true), { remove: false, unsubscribe: true, any: true });
	assert.deepEqual(tileActions({ public: true }, 'free', { remove: false, unsubscribe: true }, true), {
		remove: false,
		unsubscribe: false,
		any: false,
	});
	assert.deepEqual(tileActions({ public: true }, 'subscribed', BOTH, false), {
		remove: false,
		unsubscribe: false,
		any: false,
	});
});

test('a pinned tile offers Remove when the Remove sticks; past due still hides it', () => {
	const pinned = { kind: 'app' as const, public: false };
	assert.deepEqual(tileActions(pinned, 'free', BOTH, true, true), { remove: true, unsubscribe: false, any: true });
	assert.deepEqual(tileActions(pinned, 'past_due', BOTH, true, true), { remove: false, unsubscribe: true, any: true });
});

test('Remove runs at once; it asks first only when it would cancel a paid subscription', () => {
	assert.equal(removeNeedsConfirm(tileActions({ public: true }, 'subscribed', BOTH, true)), false);
	assert.equal(removeNeedsConfirm(tileActions({ public: true }, 'past_due', BOTH, true)), true);
	assert.equal(removeNeedsConfirm(tileActions({ public: false }, 'subscribed', BOTH, true)), true);
});
