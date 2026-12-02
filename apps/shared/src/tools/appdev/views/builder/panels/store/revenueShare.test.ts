// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { revenueShareLines, shareText } from './revenueShare';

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

test('revenueShareLines lists usage, then subscriptions', () => {
	assert.deepEqual(revenueShareLines({ appId: 'acme.invoiceReader', usageSharePct: 30, developerSharePct: 100 }), [
		{ label: 'Usage', text: '30% of net to you, 70% of net to RocketRide' },
		{ label: 'Subscriptions', text: '100% of net to you' },
	]);
});
