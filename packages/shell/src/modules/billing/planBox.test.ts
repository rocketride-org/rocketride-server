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
 * an admin is offered (a member none), when the box starts minimised, the
 * ring's share, and the room kept clear for the box at the right edge.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { allowanceCaption, isMinimised, planActions, planAlert, planName, railRoom, ringPercent } from './planBox';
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

test('past due wins over being out; 0 or less is out; otherwise no alert', () => {
	assert.equal(planAlert(true, 'past_due', 0, 1000), 'due');
	assert.equal(planAlert(true, 'active', 0, 1000), 'out');
	assert.equal(planAlert(true, 'active', -5, 1000), 'out');
	assert.equal(planAlert(false, 'past_due', 0, null), 'out');
	assert.equal(planAlert(true, 'active', 50, 1000), null);
});

test('the box starts minimised under 1280px wide, and a saved choice wins', () => {
	assert.equal(isMinimised(undefined, 390), true);
	assert.equal(isMinimised(undefined, 1920), false);
	assert.equal(isMinimised(false, 390), false);
	assert.equal(isMinimised(true, 1920), true);
});

test('the ring is the share of the allowance left, full with no allowance, empty at 0 or less', () => {
	assert.equal(ringPercent(880, 1000), 88);
	assert.equal(ringPercent(1500, 1000), 100);
	assert.equal(ringPercent(12, null), 100);
	assert.equal(ringPercent(0, null), 0);
	assert.equal(ringPercent(-5, 1000), 0);
	assert.equal(ringPercent(1, 3), 33.3);
});

test("the plan's name: a held plan's own, else Free plan", () => {
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: '', plan: null }), 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'canceled', plan: 'Pro' }), 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: 'Pro' }), 'Pro plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: 'Team Plan' }), 'Team Plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: null }), `${PLATFORM_APP_NAME} plan`);
});

test('beside the open card the apps move left as far as the window allows, then narrow; minimised they stay', () => {
	// 1440 wide, the 880 column centred: it moves 48px left and keeps its width
	assert.deepEqual(railRoom({ left: 280, right: 1160 }, 1440, 16, true), { shift: 48, pad: 0 });
	// 1100 wide: it moves to the left edge, then gives up the rest at its right
	assert.deepEqual(railRoom({ left: 110, right: 990 }, 1100, 16, true), { shift: 78, pad: 140 });
	assert.deepEqual(railRoom({ left: 32, right: 600 }, 1100, 16, true), { shift: 0, pad: 0 });
	assert.deepEqual(railRoom({ left: 280, right: 1160 }, 1440, 16, false), { shift: 0, pad: 0 });
});

test('the caption says how often the tokens come: a month or a year for a held plan, every so many days for Free', () => {
	assert.equal(allowanceCaption({ tokens: 20000, periodStart: null, periodDays: 30, interval: 'month' }), 'left of 20,000 a month');
	assert.equal(allowanceCaption({ tokens: 240000, periodStart: null, periodDays: 365, interval: 'year' }), 'left of 240,000 a year');
	assert.equal(allowanceCaption({ tokens: 1000, periodStart: null, periodDays: 30 }), 'left of 1,000 every 30 days');
	assert.equal(allowanceCaption(null), 'tokens left');
});
