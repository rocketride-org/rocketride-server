// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Wire shape of the billing reads: each method sends its `rrext_account_billing`
 * subcommand with exactly the argument names the server reads (`from` / `to`,
 * `groupBy`, `since` / `until`, `appId`), and unwraps the list replies.
 */

import { describe, it, expect, jest } from '@jest/globals';
import { BillingApi } from '../src/client/billing';
import type { RocketRideClient } from '../src/client';

function fakeClient(reply: Record<string, unknown> = {}) {
	const call = jest.fn(async (_command: string, _args?: Record<string, unknown>) => reply);
	const client = { call } as unknown as RocketRideClient;
	return { api: new BillingApi(client), call };
}

describe('BillingApi reads', () => {
	it('getLots sends the resource only when given', async () => {
		const { api, call } = fakeClient({ lots: [{ id: 1 }] });

		expect(await api.getLots('org-1')).toEqual([{ id: 1 }]);
		expect(call.mock.calls[0]).toEqual(['rrext_account_billing', { subcommand: 'lots', orgId: 'org-1' }]);

		await api.getLots('org-1', 'video');
		expect(call.mock.calls[1][1]).toEqual({ subcommand: 'lots', orgId: 'org-1', resource: 'video' });
	});

	it('getUsageDay and getUsageDays send the day arguments', async () => {
		const { api, call } = fakeClient({ day: '2026-11-30', total: { tokens: 0, requests: 0 }, rows: [] });

		await api.getUsageDay('org-1', '2026-11-30', 'detail');
		expect(call.mock.calls[0][1]).toEqual({ subcommand: 'usage_day', orgId: 'org-1', day: '2026-11-30', groupBy: 'detail' });

		await api.getUsageDays('org-1', '2026-11-01', '2026-12-01');
		expect(call.mock.calls[1][1]).toEqual({ subcommand: 'usage_days', orgId: 'org-1', since: '2026-11-01', until: '2026-12-01' });
	});

	it('getUsageMonth and getEarnings send from and to', async () => {
		const { api, call } = fakeClient({ rows: [{ period: 202611 }], totals: {} });

		expect(await api.getUsageMonth('org-1', 202610, 202611, 'user')).toEqual([{ period: 202611 }]);
		expect(call.mock.calls[0][1]).toEqual({ subcommand: 'usage_month', orgId: 'org-1', from: 202610, to: 202611, groupBy: 'user' });

		expect(await api.getEarnings('org-1', 202601, 202612)).toEqual({ rows: [{ period: 202611 }], totals: {} });
		expect(call.mock.calls[1][1]).toEqual({ subcommand: 'earnings', orgId: 'org-1', from: 202601, to: 202612 });
	});

	it('getHistory sends the cursor and limit only when given', async () => {
		const { api, call } = fakeClient({ items: [], next: '50' });

		expect(await api.getHistory('org-1')).toEqual({ items: [], next: '50' });
		expect(call.mock.calls[0][1]).toEqual({ subcommand: 'history', orgId: 'org-1' });

		await api.getHistory('org-1', { cursor: '50', limit: 25 });
		expect(call.mock.calls[1][1]).toEqual({ subcommand: 'history', orgId: 'org-1', cursor: '50', limit: 25 });
	});

	it('getPayouts unwraps the list and getShares asks by name', async () => {
		const payouts = fakeClient({ payouts: [{ id: 7 }] });
		expect(await payouts.api.getPayouts('org-1')).toEqual([{ id: 7 }]);
		expect(payouts.call.mock.calls[0][1]).toEqual({ subcommand: 'payouts', orgId: 'org-1' });

		const shares = fakeClient({ appId: 'acme.docBrain', usageSharePct: 30, developerSharePct: 100 });
		expect((await shares.api.getShares('acme.docBrain')).usageSharePct).toBe(30);
		expect(shares.call.mock.calls[0]).toEqual(['rrext_account_billing', { subcommand: 'shares', appId: 'acme.docBrain' }]);
	});

	it('createCheckoutSession returns the trial fields and confirmPending names the subscription', async () => {
		const reply = { clientSecret: 'seti_x', subscriptionId: 'sub_1', status: 'trialing', intentType: 'setup', trialDays: 14 };
		const subscribe = fakeClient(reply);
		const result = await subscribe.api.createCheckoutSession('org-1', 'acme.app', 'price_1');
		expect(result.intentType).toBe('setup');
		expect(result.trialDays).toBe(14);
		expect(subscribe.call.mock.calls[0][1]).toEqual({ subcommand: 'subscribe', orgId: 'org-1', appId: 'acme.app', priceId: 'price_1' });

		const confirm = fakeClient({ status: 'trialing' });
		expect(await confirm.api.confirmPending('org-1', 'acme.app', 'sub_1')).toEqual({ status: 'trialing' });
		expect(confirm.call.mock.calls[0][1]).toEqual({ subcommand: 'confirm_pending', orgId: 'org-1', appId: 'acme.app', subscriptionId: 'sub_1' });
	});

	it('createTopupCheckout sends credits_checkout with the price id and returns the reply', async () => {
		const { api, call } = fakeClient({ url: 'https://checkout.stripe.com/c/pay/cs_1' });

		expect(await api.createTopupCheckout('org-1', 'price_1', 'https://app.example/back')).toEqual({ url: 'https://checkout.stripe.com/c/pay/cs_1' });
		expect(call.mock.calls).toEqual([['rrext_account_billing', { subcommand: 'credits_checkout', orgId: 'org-1', priceId: 'price_1', returnUrl: 'https://app.example/back' }]]);
	});
});
