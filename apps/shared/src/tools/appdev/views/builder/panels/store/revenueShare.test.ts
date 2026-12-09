// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { shareText } from './revenueShare';

test('shareText words the split of net, and a full share names no second party', () => {
	assert.equal(shareText(30), '30% of net to you, 70% of net to RocketRide');
	assert.equal(shareText(100), '100% of net to you');
	assert.equal(shareText(0), '0% of net to you, 100% of net to RocketRide');
});

test('shareText keeps a share between 0 and 100', () => {
	assert.equal(shareText(140), '100% of net to you');
	assert.equal(shareText(-5), '0% of net to you, 100% of net to RocketRide');
	assert.equal(shareText(Number.NaN), '0% of net to you, 100% of net to RocketRide');
});
