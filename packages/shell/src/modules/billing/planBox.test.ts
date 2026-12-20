// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * node:test suite for the plan box's rules: which alert shows, which actions
 * an admin is offered and that a member is offered none, whether the box
 * starts minimised, the ring's arc and the words around it, and the room
 * the Desktop keeps clear for a box hung at the window's right edge. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { alertWords, allowanceCaption, isMinimised, LOW_SHARE, NO_PLAN, PLAN_ACTION_LABEL, PLAN_CARD_WIDTH, PLAN_GAP, PLAN_RAIL_TOP_GAP, PLAN_RING_MINIMISED, PLAN_RING_OPEN, planActions, planAlert, planName, planRoom, planSummary, RAIL_MIN_WIDTH, railOn, railReserve, ringPercent, ringValueText, showPlanLabel, startsMinimised } from './planBox';
import { PLATFORM_APP_ID, PLATFORM_APP_NAME } from './platform';

test('a member is offered nothing, on any plan and in any state', () => {
	for (const [held, alert] of [
		[false, null],
		[true, null],
		[true, 'due'],
		[true, 'out'],
		[false, 'out'],
	] as const) {
		assert.deepEqual(planActions(held, alert, false), { big: null, links: [] }, `${held} ${alert}`);
	}
});

test('an admin is offered one big action and quiet links by state', () => {
	assert.deepEqual(planActions(false, null, true), { big: 'choose', links: ['tokens'] });
	assert.deepEqual(planActions(false, 'out', true), { big: 'choose', links: ['tokens'] });
	assert.deepEqual(planActions(true, 'due', true), { big: 'manage', links: ['tokens'] });
	assert.deepEqual(planActions(true, 'out', true), { big: 'tokens', links: ['manage'] });
	assert.deepEqual(planActions(true, 'low', true), { big: 'tokens', links: ['manage'] });
	assert.deepEqual(planActions(true, null, true), { big: null, links: ['manage', 'tokens'] });
});

test('the action labels', () => {
	assert.deepEqual(PLAN_ACTION_LABEL, { choose: 'Choose a plan', manage: 'Manage plan', tokens: 'Buy tokens' });
});

test('past due wins over being out; 0 or less is out; low counts only once a threshold is set', () => {
	assert.equal(planAlert(true, 'past_due', 0, 1000), 'due');
	assert.equal(planAlert(true, 'active', 0, 1000), 'out');
	assert.equal(planAlert(true, 'active', -5, 1000), 'out');
	assert.equal(planAlert(false, 'past_due', 0, null), 'out');
	assert.equal(LOW_SHARE, null);
	assert.equal(planAlert(true, 'active', 50, 1000), null);
	assert.equal(planAlert(false, '', 12, null), null);
});

test('the box starts minimised under 1280px wide, and a saved choice wins', () => {
	assert.equal(startsMinimised(390), true);
	assert.equal(startsMinimised(1279), true);
	assert.equal(startsMinimised(1280), false);
	assert.equal(startsMinimised(1920), false);
	assert.equal(isMinimised(undefined, 390), true);
	assert.equal(isMinimised(undefined, 1920), false);
	assert.equal(isMinimised(false, 390), false);
	assert.equal(isMinimised(true, 1920), true);
});

test('the sizes other Desktop parts lay out around', () => {
	assert.equal(PLAN_CARD_WIDTH, 288);
	assert.equal(PLAN_GAP, 24);
});

test('the ring sizes', () => {
	assert.equal(PLAN_RING_OPEN, 80);
	assert.equal(PLAN_RING_MINIMISED, 44);
});

test('the ring is the share of the allowance left, full with no allowance, empty at 0 or less', () => {
	assert.equal(ringPercent(0, 1000), 0);
	assert.equal(ringPercent(500, 1000), 50);
	assert.equal(ringPercent(880, 1000), 88);
	assert.equal(ringPercent(1500, 1000), 100);
	assert.equal(ringPercent(12, null), 100);
	assert.equal(ringPercent(0, null), 0);
	assert.equal(ringPercent(-5, 1000), 0);
	assert.equal(ringPercent(1, 3), 33.3);
});

test("the plan's name: a held plan's own, else Free plan", () => {
	assert.equal(NO_PLAN, 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: '', plan: null }), 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'canceled', plan: 'Pro' }), 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: 'Pro' }), 'Pro');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: null }), PLATFORM_APP_NAME);
});

test('the caption says what the ring measures against', () => {
	assert.equal(allowanceCaption(false, { tokens: 1000, periodStart: null, periodDays: 30 }), 'left of 1,000 every 30 days');
	assert.equal(allowanceCaption(true, { tokens: 20000, periodStart: null, periodDays: 30 }), 'left of 20,000 a month');
	assert.equal(allowanceCaption(false, undefined), 'tokens left');
	assert.equal(allowanceCaption(true, null), 'tokens left');
});

test('the alert words', () => {
	assert.equal(alertWords('due'), 'Payment past due');
	assert.equal(alertWords('out'), 'Out of tokens');
	assert.equal(alertWords('low'), 'Running low');
	assert.equal(alertWords(null), '');
});

test("the ring's words for a screen reader", () => {
	assert.equal(ringValueText(880, 1000, null), '880 of 1,000 left');
	assert.equal(ringValueText(880, null, null), '880 tokens left');
	assert.equal(ringValueText(50, 1000, 'low'), '50 of 1,000 left, running low');
	assert.equal(ringValueText(-5, null, 'out'), '0 tokens left, out of tokens');
	assert.equal(ringValueText(12500, null, 'due'), '12,500 tokens left, payment past due');
});

test("the minimised ring's label and summary", () => {
	assert.equal(showPlanLabel('Free plan', 880, 1000, 'low'), 'Free plan, 880 tokens left of 1,000. Running low. Show plan');
	assert.equal(showPlanLabel('Free plan', 880, null, null), 'Free plan, 880 tokens left. Show plan');
	assert.equal(showPlanLabel('Pro', -5, null, 'out'), 'Pro, 0 tokens left. Out of tokens. Show plan');
	assert.equal(planSummary('Free plan', 880, 1000, null), 'Free plan, 880 tokens left of 1,000.');
});

test("the box hangs at the right edge from 760px wide, when the host says where", () => {
	assert.equal(RAIL_MIN_WIDTH, 760);
	assert.equal(PLAN_RAIL_TOP_GAP, 12);
	assert.equal(railOn(undefined, 1440), false);
	assert.equal(railOn({ right: 40, top: 74 }, 759), false);
	assert.equal(railOn({ right: 40, top: 74 }, 760), true);
});

test('the apps keep clear only of as much of the open card as they reach into', () => {
	assert.equal(planRoom(40), 352);
	assert.equal(railReserve(1400, 1440, 40, true), 312);
	assert.equal(railReserve(1000, 1440, 40, true), 0);
	assert.equal(railReserve(1400, 1440, 40, false), 0);
	assert.equal(railReserve(1400.4, 1440, 40, true), 312);
});
