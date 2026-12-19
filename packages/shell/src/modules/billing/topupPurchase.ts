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
 * Buying a token pack: the one purchase path the Billing page and the desktop's
 * plan box share.
 *
 * An org with a card on file pays with it. An org with none pays on Stripe's
 * Checkout page and comes back: the return URL is host policy and the open is
 * a host op, as for the customer portal. An org with no subscription has no
 * card on file. One with a subscription may have none either (a plan granted
 * by a code collects no card): the server then refuses the charge with
 * NO_CARD_ON_FILE, and the purchase goes to Checkout instead of failing.
 */

import type { RocketRideClient } from 'rocketride';
import { ConnectionManager } from '../../connection/connection';
import { NO_CARD_ON_FILE, TOPUP_OPENED_CHECKOUT } from './components/TopUpModal';

/** How long the "finish the payment" line stays in the status bar. */
const CHECKOUT_NOTICE_MS = 10000;

/**
 * Buys one token pack for the org.
 *
 * @param client - The connected client.
 * @param orgId - The org the tokens belong to.
 * @param priceId - The pack's Stripe price id.
 * @param hasSubscription - Whether the org has a subscription, so a card on file to try first.
 * @returns The purchase status: the server's for a card-on-file charge, or
 *   TOPUP_OPENED_CHECKOUT once Stripe's Checkout page has been opened.
 */
export async function purchaseTopupPack(client: RocketRideClient, orgId: string, priceId: string, hasSubscription: boolean): Promise<{ status: string; clientSecret?: string }> {
	const payOnCheckout = async (): Promise<{ status: string }> => {
		const cm = ConnectionManager.getInstance();
		const { url: returnUrl } = await cm.request('host.stripeReturnUrl', {}) as { url: string };
		const { url } = await client.billing.createTopupCheckout(orgId, priceId, returnUrl);
		await cm.request('host.openExternal', { url });
		// Said in the status bar: the dialog closes, and the tokens arrive only when Stripe confirms the payment
		cm.emit('shell:statusMessage', { message: "Finish the payment on Stripe's page. Your tokens are added when it is confirmed." });
		// Cleared after a while, as the checkout's confirmation is, so it does not stay in the status bar
		setTimeout(() => cm.emit('shell:statusMessage', { message: null }), CHECKOUT_NOTICE_MS);
		return { status: TOPUP_OPENED_CHECKOUT };
	};
	if (!hasSubscription) return payOnCheckout();
	try {
		return await client.billing.purchaseTopup(orgId, priceId);
	} catch (err) {
		if (err instanceof Error && err.message.includes(NO_CARD_ON_FILE)) return payOnCheckout();
		throw err;
	}
}
