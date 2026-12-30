// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What buying or changing one of RocketRide's own plans does, in the words the
 * plan rows show: the line under the rows, the button, and the receipt. The
 * direction follows the server's rule, so the dialog says what the server
 * will do. No React, no DOM, so
 * a node test covers it.
 */

import { formatCount } from '../account/components/billingReads';
import { formatPrice, planAmount, planTokens } from '../checkout/PlanPicker';
import type { CheckoutPlan } from '../checkout/types';

// =============================================================================
// DIRECTION
// =============================================================================

/** What the server answers to a plan change, where the host passes it on. */
export interface PlanChangeResult {
	/** The server's word for the result. */
	status?: string;
	/** 'upgrade' (applied now) or 'downgrade' (waits for the renewal). */
	direction?: string;
	/** When a waiting change starts (ISO). */
	effectiveDate?: string | null;
}

/** A whole number from plan metadata, or null, as the server reads it. */
function wholeNumber(value: unknown): number | null {
	const n = typeof value === 'string' && value.trim() !== '' ? Number(value) : value;
	return typeof n === 'number' && Number.isInteger(n) ? n : null;
}

/** Whether a plan's `metadata.order` ranks it as a tier: a paid, recurring plan that is not a promo base or a token pack. */
function isTier(plan: CheckoutPlan): boolean {
	return plan.amountCents > 0 && (plan.interval === 'month' || plan.interval === 'year') && plan.metadata?.kind !== 'promo_base' && plan.metadata?.kind !== 'topup';
}

/** A plan's price per month, so plans of different periods compare. */
const perMonth = (plan: CheckoutPlan): number => (plan.interval === 'year' ? plan.amountCents / 12 : plan.amountCents);

/** A plan's seats; absent, unreadable or below 1 is 1. */
const seats = (plan: CheckoutPlan): number => Math.max(wholeNumber(plan.metadata?.seats) ?? 1, 1);

/**
 * Whether a change is an upgrade, applied now, or a downgrade, which waits for
 * the renewal. The server's rule.
 *
 * @param current - The plan held now.
 * @param target - The plan chosen.
 * @param trustRank - False for an app RocketRide does not publish: the server does not trust its `metadata.order`.
 * @returns The direction.
 */
export function planChangeDirection(current: CheckoutPlan, target: CheckoutPlan, trustRank = true): 'upgrade' | 'downgrade' {
	const up = (yes: boolean): 'upgrade' | 'downgrade' => (yes ? 'upgrade' : 'downgrade');
	// Fewer seats always waits, whatever the tier says
	if (seats(target) < seats(current)) return 'downgrade';
	if (!isTier(current) || !isTier(target)) return up(perMonth(target) > perMonth(current));
	const from = wholeNumber(current.metadata?.order);
	const to = wholeNumber(target.metadata?.order);
	const ranked = trustRank && from !== null && to !== null;
	if (ranked && from !== to) return up(to > from);
	if (current.interval !== target.interval) return up(ranked && target.interval === 'year');
	return up(target.amountCents > current.amountCents);
}

// =============================================================================
// CHANGE PLAN
// =============================================================================

/** "monthly" or "yearly". */
const cadence = (plan: CheckoutPlan): string => (plan.interval === 'year' ? 'yearly' : 'monthly');

/** "$50 a month" or "$550 a year". */
const priceEach = (plan: CheckoutPlan): string => `${planAmount(plan)} a ${plan.interval === 'year' ? 'year' : 'month'}`;

/** Whether Stripe bills the new plan at once: the period changes, or nothing was paid before. */
const billedNow = (current: CheckoutPlan, target: CheckoutPlan): boolean => current.interval !== target.interval || current.amountCents === 0;

/**
 * What confirming the chosen plan does, for the line under the rows.
 *
 * @param current - The plan held now, or null when it is no longer sold.
 * @param target - The plan chosen.
 * @param day - The renewal day ("Jan 19"), or null when unknown.
 * @returns The line.
 */
export function changeLine(current: CheckoutPlan | null, target: CheckoutPlan, day: string | null): string {
	if (!current) return 'This change starts now or at your next renewal, depending on your current plan.';
	if (current.stripePriceId === target.stripePriceId) return `This is your current plan.${day ? ` It renews on ${day}.` : ''}`;
	const until = day ?? 'your next renewal';
	if (planChangeDirection(current, target) === 'downgrade') {
		if (current.nickname === target.nickname && current.interval !== target.interval) return `Your ${cadence(current)} billing runs until ${until}, then ${priceEach(target)}.`;
		return `You keep ${current.nickname} until ${until}, then ${target.nickname} at ${priceEach(target)}.`;
	}
	if (billedNow(current, target)) {
		return `Starts now. ${target.nickname}'s ${planAmount(target)} ${cadence(target)} price is billed today, less credit for the unused part of your current plan. Your billing date moves to today.`;
	}
	// The server invoices the difference at once, and that payment brings the extra tokens of the period
	const next = planTokens(target);
	const tokens = next === null ? '' : ` and get ${formatCount(next)} tokens a month`;
	return `Starts now. The difference for the rest of this period is charged today, and the extra tokens for it arrive when the payment clears. From ${day ?? 'your next bill'} you pay ${priceEach(target)}${tokens}.`;
}

/**
 * The confirm button's words.
 *
 * @param current - The plan held now, or null when it is no longer sold.
 * @param target - The plan chosen.
 * @returns The label.
 */
export function changeLabel(current: CheckoutPlan | null, target: CheckoutPlan): string {
	if (!current) return `Change to ${target.nickname}`;
	if (current.stripePriceId === target.stripePriceId) return 'Current plan';
	const moved = current.interval !== target.interval;
	if (moved && current.nickname === target.nickname) return `Switch to ${cadence(target)}`;
	return `${planChangeDirection(current, target) === 'upgrade' ? 'Upgrade' : 'Downgrade'} to ${target.nickname}${moved ? ` ${cadence(target)}` : ''}`;
}

/**
 * What was done, once the server accepted the change.
 *
 * @param current - The plan held before, or null when it is no longer sold.
 * @param target - The plan chosen.
 * @param day - The day a waiting change starts, or null when unknown.
 * @param direction - The server's direction; without it, the one its rule gives.
 * @returns The receipt.
 */
export function changeReceipt(current: CheckoutPlan | null, target: CheckoutPlan, day: string | null, direction?: string): string {
	const way = direction ?? (current ? planChangeDirection(current, target) : null);
	const until = day ?? 'your next renewal';
	if (way === null) return `Your change to ${target.nickname} was accepted.`;
	if (way === 'downgrade') {
		// The plan stays and only its billing changes: "you keep Pro until" would say Pro ends
		if (current && current.nickname === target.nickname && current.interval !== target.interval) return `Change scheduled. Your ${cadence(current)} billing runs until ${until}.`;
		return `Change scheduled. You keep ${current?.nickname ?? 'your current plan'} until ${until}.`;
	}
	if (current && billedNow(current, target)) return `Your plan is now ${target.nickname}, billed ${cadence(target)}. New tokens arrive when the payment clears.`;
	return `You are now on ${target.nickname}.`;
}

/**
 * Why the plan cannot be changed now, or null when it can.
 *
 * @param status - The subscription's status.
 * @param ending - True when the plan is set to end.
 * @param day - The day it ends, or null when unknown.
 * @returns The reason.
 */
export function changeBlocked(status: string | undefined, ending: boolean, day: string | null): string | null {
	if (status === 'past_due') return 'Fix the payment first.';
	if (ending) return `Your plan ${day ? `ends on ${day}` : 'is set to end'}. Resume it to change plans.`;
	return status === 'trialing' ? 'Plan changes open when your trial ends.' : null;
}

// =============================================================================
// FIRST PURCHASE
// =============================================================================

/** The tokens the first payment brings: a yearly plan's first grant is larger (`credits.initial`). */
const firstTokens = (plan: CheckoutPlan): number => plan.metadata?.credits?.initial?.tokens ?? planTokens(plan) ?? 0;

/**
 * What buying a plan costs and gives, for the line under the rows.
 *
 * @param plan - The plan chosen.
 * @param promo - The code applied, if any: what is due today, and how long the code lasts.
 * @returns The line.
 */
export function purchaseLine(plan: CheckoutPlan, promo?: { cents: number; duration?: string | null } | null): string {
	const today = promo ? formatPrice(promo.cents, plan.currency) : planAmount(plan);
	// The regular price follows at once only without a code, or with one that lasts a single payment
	const then = !promo || promo.duration === 'once' ? `, then ${priceEach(plan)}` : '';
	const first = firstTokens(plan);
	const monthly = planTokens(plan) ?? 0;
	const clears = promo?.cents === 0 ? '' : ' when payment clears';
	const tokens = first === monthly ? `${formatCount(monthly)} tokens each month${clears && `, starting${clears}`}` : `${formatCount(first)} tokens${clears || ' to start'}, then ${formatCount(monthly)} a month`;
	return `${today} today${then}. You get ${tokens}.`;
}

/**
 * What was done, once the payment was submitted. The plan and its tokens come
 * with Stripe's confirmation, so neither is said to be there yet.
 *
 * @param plan - The plan bought.
 * @param charged - False when a code brought the first payment to $0.
 * @returns The receipt.
 */
export function purchaseReceipt(plan: CheckoutPlan, charged: boolean): string {
	if (!charged) return `${plan.nickname} is starting. Nothing was charged.`;
	return `Payment submitted. ${plan.nickname} and ${formatCount(firstTokens(plan))} tokens arrive when Stripe confirms it.`;
}
