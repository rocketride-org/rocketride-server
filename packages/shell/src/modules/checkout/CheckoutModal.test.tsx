// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Stripe's script reaches the page when a checkout opens, never because the shell was loaded.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

import { elementsUnder, installFakeDom } from '../../util/testDom';
import { shallow } from '../../util/testShallow';

const load = createRequire(__filename);
// The module loads before the page is stood in: Module Federation's runtime, which it brings, cannot start on the stand-in.
// Stripe's own loader looks for the page a tick after its import, so it finds this one.
const { CheckoutModal } = load('./CheckoutModal') as typeof import('./CheckoutModal');
const page = installFakeDom();
// The modal reads the theme's colors for Stripe's form
(globalThis as Record<string, unknown>).getComputedStyle = () => ({ getPropertyValue: () => '' });

/** The scripts on the page that come from Stripe. */
const stripeScripts = () => elementsUnder(page.document).filter((el) => el.tagName === 'SCRIPT' && String((el as unknown as { src?: string }).src).includes('js.stripe.com'));
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('loading the checkout module adds no Stripe script; opening the checkout does', async () => {
	await settle();
	assert.equal(stripeScripts().length, 0);

	const props = { appName: 'Ledger', appId: 'acme.ledger', stripePublishableKey: 'pk_test_example', onFetchPlans: async () => [], onClose: () => undefined };
	shallow(CheckoutModal as never, props as never).render();
	await settle();
	assert.equal(stripeScripts().length, 1);
});
