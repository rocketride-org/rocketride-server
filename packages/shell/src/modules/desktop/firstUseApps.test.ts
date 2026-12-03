// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { SIGNUP_DESKTOP, START_APPS, startChanges } from './firstUseApps';

test('a builder keeps what sign-up put there and gains the dashboard', () => {
	assert.deepEqual(startChanges('builder', [...SIGNUP_DESKTOP]), { add: ['rocketride.monitor'], remove: [] });
});

test('a user on an untouched desktop swaps the builder for their start app', () => {
	assert.deepEqual(startChanges('user', [...SIGNUP_DESKTOP]), { add: ['rocketride.world'], remove: ['rocketride.pipeBuilder'] });
});

test('an empty desktop gets the whole start set and loses nothing', () => {
	assert.deepEqual(startChanges('builder', []), { add: [...START_APPS.builder], remove: [] });
	assert.deepEqual(startChanges('user', []), { add: [...START_APPS.user], remove: [] });
});

test('a desktop the user has changed is only ever added to', () => {
	const mine = ['rocketride.pipeBuilder', 'acme.finance'];
	assert.deepEqual(startChanges('user', mine), { add: ['rocketride.world'], remove: [] });
	assert.deepEqual(startChanges('builder', mine), { add: ['rocketride.monitor'], remove: [] });
});

test('an app already on the desktop is not added twice', () => {
	assert.deepEqual(startChanges('builder', [...START_APPS.builder, 'acme.finance']), { add: [], remove: [] });
});
