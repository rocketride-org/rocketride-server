// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { checkoutSummary } from './summary';
import type { CheckoutPlan } from './types';

const plan: CheckoutPlan = {
	id: 'team-month',
	appId: 'acme.invoiceReader',
	stripePriceId: 'price_team_month',
	nickname: 'Team',
	amountCents: 6000,
	currency: 'usd',
	interval: 'month',
	metadata: { seats: 5, trialDays: 14 },
	isActive: true,
	createdAt: null,
};

test('a Catalog plan reads its price per seat, its trial or a renewal, and who sells it', () => {
	const base = { appName: 'Invoice Reader', publisher: 'Acme', plan, workspace: 'Team A Inc', now: new Date(2026, 11, 1) };
	const sub = checkoutSummary({ ...base, renew: false, team: 'Team A' });
	assert.deepEqual(
		sub.rows.map((r) => `${r.label}: ${r.text}`),
		[
			'Price: $12 a seat a month. Plus tax where it applies.',
			'Seats: 5 ($60 a month). Each person who opens it uses one. When all are in use, the next person sees No seats left.',
			'Trial: Free until 15 Dec. Your card is saved now and nothing is charged today.',
			'Billed to: Team A Inc',
		],
	);
	assert.equal(sub.scope, 'Then it goes on the Desktops of Team A.');
	assert.equal(sub.action, 'Start the free trial');
	assert.match(sub.fine, /^Sold by RocketRide on behalf of Acme\./);

	const renew = checkoutSummary({ ...base, renew: true });
	assert.equal(renew.title, 'Renew Invoice Reader');
	assert.equal(renew.rows[2].text, 'Billed today, then monthly. No trial this time: one per workspace.');
	assert.equal(renew.scope, null);
	assert.equal(renew.action, 'Renew');
	assert.equal(renew.done, 'Invoice Reader is renewed.');
});
