// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test for the Redeem a code card's rule: a discount code is never
 * redeemed. Run via `./builder shell:test`.
 */

import { afterEach, mock, test } from 'node:test';
import assert from 'node:assert/strict';
import type { ReactElement } from 'react';
import { ConnectionManager } from '../../../connection/connection';
import { find, shallow } from '../../../util/testShallow';
import { InputField } from '../../../components/input-field/InputField';
import { DISCOUNT_HINT, RedeemCodeCard, redeemCode } from './RedeemCodeCard';

afterEach(() => {
	mock.restoreAll();
});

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

test('a code typed while another is redeemed stays in the field', async () => {
	// The redeem answers only when the test says so
	let finish: () => void = () => undefined;
	const billing = {
		validatePromoCode: async () => ({ valid: true, code: 'A', appId: 'app.a' }),
		redeemPromoCode: () =>
			new Promise((resolve) => {
				finish = () => resolve({ redeemed: true, mode: 'credits_only', appId: 'app.a', credits: { tokens: 1 } });
			}),
	};
	const cm = ConnectionManager.getInstance();
	mock.method(cm, 'getClient', () => ({ billing }) as never);
	mock.method(cm, 'getAccountInfo', () => ({ userId: 'u1', organization: { id: 'o1' } }) as never);

	const card = shallow(RedeemCodeCard as (props: object) => ReactElement, {});
	const input = () => find(card.render(), (element) => element.type === InputField)?.props as { value: string; onChange: (e: { target: { value: string } }) => void };
	const settle = () => new Promise((resolve) => setImmediate(resolve));

	// Redeem A; while it is out, type B
	input().onChange({ target: { value: 'A' } });
	const form = find(card.render(), (element) => element.type === 'form')?.props as { onSubmit: (e: { preventDefault: () => void }) => Promise<void> };
	const submitted = form.onSubmit({ preventDefault: () => undefined });
	await settle();
	input().onChange({ target: { value: 'B' } });

	// A lands: B is still there
	finish();
	await submitted;
	assert.equal(input().value, 'B');
});
