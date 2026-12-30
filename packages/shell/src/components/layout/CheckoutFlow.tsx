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

// =============================================================================
// CHECKOUT FLOW — Stripe subscription checkout wired to shell events
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import { CheckoutModal } from '../../modules/checkout';
import type { CheckoutPlan, PromoValidation } from '../../modules/checkout';
import { ConnectionManager } from '../../connection/connection';
import type { AppManifestEntry } from '../workspace/types';
import { PLATFORM_APP_ID, holdsPlatformPlan, isPlatformAppId, shownPlan } from '../../modules/billing/platform';
import type { PlatformPlan } from '../../modules/billing/platform';
import { isPlanBoxCheckout, planCheckoutPaid } from '../../modules/billing/planCheckout';
import { formatCount } from '../../modules/account/components/billingReads';
import { CheckoutSummarySheet } from '../../modules/checkout/CheckoutSummarySheet';
import { checkoutSummary, type CheckoutSummary } from '../../modules/checkout/summary';
import { showToast } from '../toast/Toast';
import { openBillingSettings } from '../../modules/billing/components/PlanTokensCard';
import { isOrgAdminOf } from '../../modules/requests/requestRule';

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Props for the CheckoutFlow component.
 */
export interface CheckoutFlowProps {
	/** Stripe publishable key from API config. */
	stripeKey: string;
	/** Organization ID from the authenticated identity. */
	orgId: string;
}

/**
 * The summary sheet's plan and words for a Catalog app: only when it has one
 * plan to buy (a choice of plans keeps the plan picker).
 *
 * @param app - The app.
 * @param team - The team it goes to once paid, if any.
 * @returns The plan and the words, or null.
 */
async function summaryFor(app: AppManifestEntry, team?: string): Promise<{ plan: CheckoutPlan; words: CheckoutSummary } | null> {
	const cm = ConnectionManager.getInstance();
	const client = cm.getClient();
	if (!client) return null;
	let plans: CheckoutPlan[];
	try {
		plans = ((await client.billing.getProductPrices(app.id)) as CheckoutPlan[]).filter((p) => p.metadata?.kind !== 'topup' && p.metadata?.kind !== 'promo_base' && p.isActive !== false);
	} catch (err) {
		console.log('[checkout] could not read the plans:', err);
		return null;
	}
	if (plans.length !== 1 || plans[0].metadata?.action) return null;
	const named = app as AppManifestEntry & { publisherName?: string };
	const publisher = named.publisherName?.trim() || app.publisher?.trim() || app.id.split('.')[0];
	const workspace = cm.getAccountInfo()?.organization?.name || 'Your workspace';
	const renew = app.appStatus === 'canceled' || app.appStatus === 'past_due';
	return { plan: plans[0], words: checkoutSummary({ appName: app.name, publisher, plan: plans[0], workspace, renew, team, now: new Date() }) };
}

/**
 * The Free plan and its tokens, said above the plans to someone on it.
 *
 * @param plan - The sign-in reply's platformPlan.
 * @returns The sentence, or undefined with a plan held, or an allowance unknown.
 */
function freePlanNote(plan: PlatformPlan | undefined): string | undefined {
	const allowance = holdsPlatformPlan(plan) ? null : shownPlan(plan)?.allowance;
	return allowance ? `You are on Free, with up to ${formatCount(allowance.tokens)} tokens every ${allowance.periodDays} days.` : undefined;
}

/**
 * Listens for `shell:subscribe` events and renders the CheckoutModal
 * overlay when a user clicks "Subscribe" on a paid app.
 *
 * Wires up the Stripe checkout flow callbacks to the ConnectionManager's
 * billing API.
 */
export const CheckoutFlow: React.FC<CheckoutFlowProps> = ({ stripeKey, orgId }) => {
	/** App the user wants to subscribe to; null when modal is closed. */
	const [checkoutApp, setCheckoutApp] = useState<AppManifestEntry | null>(null);
	/** Optional plan preselected by the caller (e.g. the web pricing page) to
	 *  skip the picker and go straight to payment; null = show the picker. */
	const [presetPlan, setPresetPlan] = useState<CheckoutPlan | null>(null);
	/** Optional validated discount code passed alongside the preselected plan
	 *  (e.g. from the web pricing page) so it rides into the auto-advanced
	 *  checkout; null = no promo. Cleared whenever presetPlan is cleared. */
	const [presetPromo, setPresetPromo] = useState<PromoValidation | null>(null);
	/** The team the app goes to once paid (an admin approving a request); null = none named. */
	const [team, setTeam] = useState<string | null>(null);
	/** A Catalog app with one plan: its summary sheet, shown before the card step. */
	const [summary, setSummary] = useState<{ appId: string; plan: CheckoutPlan; words: CheckoutSummary; open: boolean } | null>(null);
	/** True when the Desktop's plan box asked for the checkout: it shows the result itself. */
	const [fromPlanBox, setFromPlanBox] = useState(false);
	/** Pending timer that clears the post-purchase welcome status message. */
	const statusClearTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
	/** Number of the latest subscribe request; a summary read answers only while its number is still the latest. */
	const subscribeRequest = useRef(0);

	// Cancel the pending status-message clear if we unmount first (e.g. logout
	// or navigation) so it doesn't emit after the component is gone.
	useEffect(() => () => {
		if (statusClearTimer.current) clearTimeout(statusClearTimer.current);
	}, []);

	// --- Listen for subscribe events -----------------------------------------
	useEffect(() => {
		const off = ConnectionManager.getInstance().on(
			'shell:subscribe',
			({ app, plan, promo, team: forTeam }: { app: unknown; plan?: CheckoutPlan; promo?: PromoValidation | null; team?: string }) => {
				// A newer request (or unmount) makes any summary read still in flight stale
				const request = ++subscribeRequest.current;
				const entry = app as AppManifestEntry;
				// A past-due payment is fixed in Billing, not bought again (the server refuses it)
				const cm = ConnectionManager.getInstance();
				const account = cm.getAccountInfo();
				if (entry.appStatus === 'past_due' || (isPlatformAppId(entry.id) && account?.platformPlan?.status === 'past_due')) {
					cm.emit('shell:checkoutDismissed', { appId: entry.id });
					if (isOrgAdminOf(account)) {
						openBillingSettings();
						return;
					}
					// They stay where they are, as after the summary sheet: a toast, not the status bar
					showToast(`Payment for ${entry.name} is past due. A workspace admin fixes it in Settings › Billing.`);
					return;
				}
				setSummary(null);
				setPresetPlan(plan ?? null);
				setPresetPromo(promo ?? null);
				setTeam(forTeam ?? null);
				setFromPlanBox(entry.id === PLATFORM_APP_ID && isPlanBoxCheckout());
				// A Catalog app with one plan opens its summary first; anything else goes straight to the checkout
				if (plan || isPlatformAppId(entry.id)) {
					setCheckoutApp(entry);
					return;
				}
				void summaryFor(entry, forTeam).then((found) => {
					if (request !== subscribeRequest.current) return;
					setSummary(found ? { appId: entry.id, ...found, open: true } : null);
					setCheckoutApp(entry);
				});
			},
		);
		return () => {
			subscribeRequest.current += 1;
			off();
		};
	}, []);

	// --- Listen for unsubscribe events ---------------------------------------
	useEffect(() => {
		return ConnectionManager.getInstance().on('shell:unsubscribe', ({ appId }: { appId: string }) => {
			const client = ConnectionManager.getInstance().getClient();
			if (orgId && client) {
				client.billing.cancelSubscription(orgId, appId)
					.then(() => console.log('[unsubscribe] canceled', appId))
					.catch((err) => console.error('[unsubscribe] error', err));
			}
		});
	}, [orgId]);

	// --- Don't render if no checkout or missing config -----------------------
	if (!checkoutApp || !stripeKey || !orgId) return null;

	// --- Render CheckoutModal ------------------------------------------------
	// Engine access is the realm's own client, so this flow renders in any
	// realm (the real client at the cloud root; the realm client — requests
	// over the bridge — in a page webview).
	const cm = ConnectionManager.getInstance();
	const sheet = summary && summary.appId === checkoutApp.id ? summary : null;
	if (sheet?.open) {
		return (
			<CheckoutSummarySheet
				summary={sheet.words}
				icon={checkoutApp.icon}
				onConfirm={() => {
					setPresetPlan(sheet.plan);
					setSummary({ ...sheet, open: false });
				}}
				onClose={() => {
					const dismissedId = checkoutApp.id;
					setCheckoutApp(null);
					setSummary(null);
					setPresetPlan(null);
					setPresetPromo(null);
					cm.emit('shell:checkoutDismissed', { appId: dismissedId });
				}}
			/>
		);
	}
	const needClient = () => {
		const client = cm.getClient();
		if (!client || !cm.isConnected()) throw new Error('Not connected to a server.');
		return client;
	};

	return (
		<CheckoutModal
			appName={checkoutApp.name}
			appDescription={checkoutApp.description}
			team={team ?? undefined}
			appId={checkoutApp.id}
			stripePublishableKey={stripeKey}
			preselectedPlan={presetPlan ?? undefined}
			preselectedPromo={presetPromo ?? undefined}
			planNote={checkoutApp.id === PLATFORM_APP_ID ? freePlanNote(cm.getAccountInfo()?.platformPlan) : undefined}
			noReceipt={fromPlanBox}
			onFetchPlans={async () => {
				return needClient().billing.getProductPrices(checkoutApp.id) as Promise<CheckoutPlan[]>;
			}}
			onCreateCheckout={async (priceId: string, promotionCode?: string) => {
				return needClient().billing.createCheckoutSession(orgId, checkoutApp.id, priceId, promotionCode);
			}}
			onValidatePromoCode={async (code: string, priceId?: string) => {
				return needClient().billing.validatePromoCode(orgId, code, priceId) as Promise<PromoValidation>;
			}}
			onRedeemPromoCode={async (code: string) => {
				return needClient().billing.redeemPromoCode(orgId, code) as Promise<never>;
			}}
			onConfirmPending={async (subscriptionId: string, priceId: string) => {
				// No SDK method exists for confirm_pending (the old direct-client
				// path called a phantom `dapRequest`); wrap the public call()
				// exactly as BillingApi wraps its other verbs.
				await needClient().call('rrext_account_billing', { subcommand: 'confirm_pending', appId: checkoutApp.id, subscriptionId, priceId });
			}}
			onSuccess={(told) => {
				// New purchase complete: drop the user into the app they just bought
				// and confirm briefly, rather than leaving them on the pricing grid.
				// (Upgrades keep their own inline confirmation in UpgradeModal.)
				const appId = checkoutApp.id;
				const appName = checkoutApp.name;
				setCheckoutApp(null);
				setPresetPlan(null);
				setPresetPromo(null);
				setSummary(null);
				// From the summary: the app is on the buyer's Desktop (or renewed), and they stay where they are
				if (sheet) {
					showToast(sheet.words.done);
					return;
				}
				// The plan box shows the plan and its tokens as they arrive
				if (fromPlanBox && planCheckoutPaid(cm.getAccountInfo()?.organization?.id ?? '')) return;
				// The receipt said it, and the plan is not active until Stripe confirms the payment
				if (told) return;
				// The platform app is open to billing staff only: its buyer has no app to switch to and stays where they are.
				if (appId !== PLATFORM_APP_ID) cm.emit('shell:switchApp', { appId });
				cm.emit('shell:statusMessage', { message: appId === PLATFORM_APP_ID ? 'Your plan is now active.' : `Welcome to ${appName}. Your plan is now active.` });
				// Auto-clear so the confirmation doesn't linger in the status bar.
				// Tracked in a ref so it's cancelled if we unmount before it fires.
				if (statusClearTimer.current) clearTimeout(statusClearTimer.current);
				statusClearTimer.current = setTimeout(() => cm.emit('shell:statusMessage', { message: null }), 5000);
			}}
			onClose={() => {
				const dismissedId = checkoutApp.id;
				setCheckoutApp(null);
				setPresetPlan(null);
				setPresetPromo(null);
				setSummary(null);
				// Say which app's checkout was dismissed without a purchase.
				// This flow renders outside the workspace and cannot know the
				// active app: the layout, which can, leaves an app that has
				// no bundle to show (ShellLayout's subscription gate).
				cm.emit('shell:checkoutDismissed', { appId: dismissedId });
			}}
		/>
	);
};
