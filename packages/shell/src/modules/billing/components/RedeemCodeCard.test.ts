// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test for the Redeem a code card's rule: a discount code is never
 * redeemed. Run via `./builder shell:test`.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DISCOUNT_HINT, redeemCode } from './RedeemCodeCard';

test('a discount code is never redeemed; a credit code is', async () => {
	let redeemed = 0;
	const billing = (appId?: string) => ({
		validatePromoCode: async () => ({ valid: true, code: 'CODE', ...(appId ? { appId } : {}) }),
		redeemPromoCode: async () => {
			redeemed++;
			return { redeemed: true, mode: 'credits_only' as const, appId: 'app.a', credits: { tokens: 15000 } };
		},
	});

	assert.deepEqual(await redeemCode(billing() as never, 'org-1', 'CODE'), { kind: 'hint', text: DISCOUNT_HINT });
	assert.equal(redeemed, 0);

	assert.deepEqual(await redeemCode(billing('app.a') as never, 'org-1', 'CODE'), { kind: 'done', text: 'Added 15,000 tokens.' });
	assert.equal(redeemed, 1);
});
