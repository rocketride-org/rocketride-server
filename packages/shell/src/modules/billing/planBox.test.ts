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
 * an admin is offered (a member none), the ring's share, and its words.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { allowanceCaption, compactCount, planActions, planAlert, planName, ringPercent } from './planBox';
import { changeBlocked, changeLine, changeReceipt, planChangeDirection } from './planChange';
import { PLATFORM_APP_ID, PLATFORM_APP_NAME } from './platform';
import type { CheckoutPlan } from '../checkout/types';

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

test('the ring is the share of the allowance left, full with no allowance, empty at 0 or less', () => {
	assert.equal(ringPercent(880, 1000), 88);
	assert.equal(ringPercent(1500, 1000), 100);
	assert.equal(ringPercent(12, null), 100);
	assert.equal(ringPercent(0, null), 0);
	assert.equal(ringPercent(-5, 1000), 0);
	assert.equal(ringPercent(1, 3), 33.3);
});

test('the short count is rounded down, never up', () => {
	assert.deepEqual([-5, 7, 978, 3599, 26999, 999999, 1290000].map(compactCount), ['0', '7', '978', '3.5K', '26K', '999K', '1.2M']);
});

test("the plan's name: a held plan's own, else Free plan", () => {
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: '', plan: null }), 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'canceled', plan: 'Pro' }), 'Free plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: '', plan: null, allowance: null }), 'No plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: 'Pro' }), 'Pro plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: 'Team Plan' }), 'Team Plan');
	assert.equal(planName({ appId: PLATFORM_APP_ID, status: 'active', plan: null }), `${PLATFORM_APP_NAME} plan`);
});

test('the caption says how often the tokens come: a month or a year for a held plan, every so many days for Free', () => {
	assert.equal(allowanceCaption({ tokens: 20000, periodStart: null, periodDays: 30, interval: 'month' }), 'left of 20,000 a month');
	assert.equal(allowanceCaption({ tokens: 240000, periodStart: null, periodDays: 365, interval: 'year' }), 'left of 240,000 a year');
	assert.equal(allowanceCaption({ tokens: 1000, periodStart: null, periodDays: 30 }), 'left of 1,000 every 30 days');
	assert.equal(allowanceCaption(null), 'tokens left');
});

/** One of RocketRide's plans. */
const tier = (nickname: string, order: number, interval: 'month' | 'year', amountCents: number, tokens: number): CheckoutPlan => ({
	id: `${nickname}-${interval}`,
	appId: PLATFORM_APP_ID,
	stripePriceId: `price_${nickname}_${interval}`,
	nickname,
	amountCents,
	currency: 'usd',
	interval,
	metadata: { order, credits: { recurring: { tokens } } },
	isActive: true,
	createdAt: null,
});

test('a plan change goes by tier, then period, as the server decides it, never by the raw amount', () => {
	const pro = tier('Pro', 300, 'month', 25000, 15000);
	const proYearly = tier('Pro', 300, 'year', 275000, 15000);
	assert.equal(planChangeDirection(proYearly, tier('Team', 400, 'month', 75000, 30000)), 'upgrade');
	assert.equal(planChangeDirection(pro, tier('Builder', 200, 'year', 55000, 2500)), 'downgrade');
	assert.equal(planChangeDirection(pro, proYearly), 'upgrade');
	assert.equal(planChangeDirection(proYearly, pro), 'downgrade');
	assert.equal(planChangeDirection(pro, proYearly, false), 'downgrade');
});

test('an upgrade at the same period says the difference is charged today; one that changes the period says what is billed', () => {
	const builder = tier('Builder', 200, 'month', 5000, 2500);
	assert.equal(changeLine(builder, tier('Pro', 300, 'month', 25000, 15000), 'Jan 19'), 'Starts now. The difference for the rest of this period is charged today, and the extra tokens for it arrive when the payment clears. From Jan 19 you pay $250 a month and get 15,000 tokens a month.');
	assert.match(changeLine(builder, tier('Pro', 300, 'year', 275000, 15000), 'Jan 19'), /\$2,750 yearly price is billed today/);
});

test('fewer seats always waits; a plan that is not a tier goes by price; the receipt follows the server', () => {
	const builder = tier('Builder', 200, 'month', 5000, 2500);
	const pro = tier('Pro', 300, 'month', 25000, 15000);
	assert.equal(planChangeDirection({ ...pro, metadata: { order: 300, seats: 5 } }, tier('Team', 400, 'month', 75000, 30000)), 'downgrade');
	assert.equal(planChangeDirection(tier('Free', 900, 'month', 0, 100), builder), 'upgrade');
	assert.equal(changeReceipt(builder, pro, 'Jan 19', 'downgrade'), 'Change scheduled. You keep Builder until Jan 19.');
});

test('a past-due, ending or trial plan cannot be changed, and says why', () => {
	assert.equal(changeBlocked('past_due', true, 'Jan 19'), 'Fix the payment first.');
	assert.equal(changeBlocked('active', true, 'Jan 19'), 'Your plan ends on Jan 19. Resume it to change plans.');
	assert.equal(changeBlocked('trialing', false, null), 'Plan changes open when your trial ends.');
});
