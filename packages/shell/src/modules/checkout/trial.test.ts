// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { planTrialDays, postTrialPrice, trialDaysOf, trialHeadline, trialSentence, trialTerms } from './trial';
import type { CheckoutPlan } from './types';

const plan = (metadata: CheckoutPlan['metadata']): CheckoutPlan => ({
	id: 'standard-month',
	appId: 'acme.invoiceReader',
	stripePriceId: 'price_standard_month',
	nickname: 'Standard',
	amountCents: 2000,
	currency: 'usd',
	interval: 'month',
	metadata,
	isActive: true,
	createdAt: null,
});

test('planTrialDays reads the plan metadata, and a plan without the key has no trial', () => {
	assert.equal(planTrialDays(plan({ trialDays: 14 })), 14);
	assert.equal(planTrialDays(plan({})), 0);
	assert.equal(planTrialDays(plan(null)), 0);
});

test('trialDaysOf keeps the length between 0 and 30 whole days', () => {
	assert.equal(trialDaysOf(45), 30);
	assert.equal(trialDaysOf(-1), 0);
	assert.equal(trialDaysOf('7'), 7);
	assert.equal(trialDaysOf('soon'), 0);
	assert.equal(trialDaysOf(undefined), 0);
});

test('the trial is worded in full: length, price after, card, and how to avoid the charge', () => {
	assert.equal(trialHeadline(14), '14-day free trial');
	assert.equal(trialTerms('$20.00/mo'), 'then $20.00/mo; card required; cancel before the trial ends to avoid the charge');
	assert.equal(trialSentence(14, '$20.00/mo'), '14-day free trial, then $20.00/mo; card required; cancel before the trial ends to avoid the charge');
});

test('the price after the trial is the discounted one while a code applies, the list price without one', () => {
	assert.equal(postTrialPrice('$20/mo', '$10/mo', 'forever'), '$10/mo');
	assert.equal(postTrialPrice('$20/mo', '$10/mo', 'repeating'), '$10/mo while the discount lasts, then $20/mo');
	assert.equal(postTrialPrice('$20/mo', '$10/mo', 'once'), '$10/mo while the discount lasts, then $20/mo');
	assert.equal(postTrialPrice('$20/mo', null, 'forever'), '$20/mo');
	assert.equal(trialSentence(14, postTrialPrice('$20/mo', '$10/mo', 'forever')), '14-day free trial, then $10/mo; card required; cancel before the trial ends to avoid the charge');
});
