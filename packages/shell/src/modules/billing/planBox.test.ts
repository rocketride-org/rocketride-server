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
 * an admin is offered and that a member is offered none, and whether the box
 * starts minimised. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { isMinimised, LOW_SHARE, PLAN_ACTION_LABEL, PLAN_CARD_WIDTH, PLAN_GAP, planActions, planAlert, startsMinimised } from './planBox';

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
