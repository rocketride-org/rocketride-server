// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { COST_CAPTION, COST_LABEL, costPer1kValue, costStatOf } from './costPer1k';

test('costPer1kValue writes tokens and about how many dollars', () => {
	assert.equal(costPer1kValue({ tokens: 1240, cents: 1240 }), '1,240 tokens (about $12.40)');
	assert.equal(costPer1kValue({ tokens: 980.4, cents: 98 }), '980 tokens (about $0.98)');
	assert.equal(costPer1kValue({ tokens: 2500000, cents: 2500000 }), '2,500,000 tokens (about $25,000.00)');
});

test('costStatOf builds the stat with its caption', () => {
	const stat = costStatOf({ tokens: 1240, cents: 1240, period: 202610 });
	assert.ok(stat);
	assert.equal(stat.label, COST_LABEL);
	assert.equal(stat.value, '1,240 tokens (about $12.40)');
	assert.equal(stat.caption, COST_CAPTION);
	assert.equal(stat.caption, 'average across all customers, last full month');
});

test('costStatOf leaves the stat out when the entry carries none or a broken one', () => {
	assert.equal(costStatOf(undefined), null);
	assert.equal(costStatOf(null), null);
	assert.equal(costStatOf({ tokens: 1240 }), null);
	assert.equal(costStatOf({ tokens: '1240', cents: 1240 }), null);
	assert.equal(costStatOf({ tokens: Number.NaN, cents: 1 }), null);
});
