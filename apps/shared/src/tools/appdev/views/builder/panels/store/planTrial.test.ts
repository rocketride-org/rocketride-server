// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_TRIAL_DAYS, TRIAL_NOTES, trialDaysOf } from './planTrial';

test('trialDaysOf reads a typed number of days', () => {
	assert.equal(trialDaysOf('14'), 14);
	assert.equal(trialDaysOf(7), 7);
});

test('trialDaysOf treats empty, absent and non-numeric values as no trial', () => {
	assert.equal(trialDaysOf(''), 0);
	assert.equal(trialDaysOf('  '), 0);
	assert.equal(trialDaysOf(undefined), 0);
	assert.equal(trialDaysOf(null), 0);
	assert.equal(trialDaysOf('two weeks'), 0);
});

test('trialDaysOf keeps the length between 0 and the maximum, in whole days', () => {
	assert.equal(MAX_TRIAL_DAYS, 30);
	assert.equal(trialDaysOf('45'), 30);
	assert.equal(trialDaysOf('-3'), 0);
	assert.equal(trialDaysOf('13.9'), 13);
});

test('the trial notes say card, resources and one per customer', () => {
	assert.equal(TRIAL_NOTES.length, 3);
	assert.match(TRIAL_NOTES[0], /card is required/);
	assert.match(TRIAL_NOTES[1], /monthly resources are granted/);
	assert.match(TRIAL_NOTES[2], /One trial per customer/);
});
