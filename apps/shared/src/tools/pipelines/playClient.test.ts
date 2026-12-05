// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

// =============================================================================
// Unit tests: which client a developer's own Play goes through.
//
// The Builder's Play names the run under the developer's own id only when it
// goes through the shell's shared client (no app id). An account with no
// developer id keeps the app's client: the server refuses an unstamped run
// from it, and it could Play before.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { playClientOf } from './playClient';

const APP = { name: 'the app client (stamped rocketride.pipeBuilder)' };
const SHARED = { name: 'the shared client (no app id)' };

test("an account with a developer id plays through the shared client: the run is the developer's", () => {
	assert.equal(playClientOf(APP, SHARED, 'acme'), SHARED);
});

test('an account with no developer id keeps the app client: it can still Play, under the publisher as before', () => {
	assert.equal(playClientOf(APP, SHARED, ''), APP);
	assert.equal(playClientOf(APP, SHARED, null), APP);
	assert.equal(playClientOf(APP, SHARED, undefined), APP);
});

test('with no shared client the app client is all there is', () => {
	assert.equal(playClientOf(APP, null, 'acme'), APP);
	assert.equal(playClientOf(APP, undefined, 'acme'), APP);
});
