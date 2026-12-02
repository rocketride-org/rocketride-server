// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A plan's free trial, in the words the plan card and the checkout show.
 *
 * A plan opts into a trial through its metadata key `trialDays` (0 or absent
 * is none, at most {@link MAX_TRIAL_DAYS}). A trial takes a card up front and
 * charges nothing until it ends, so the customer is told three things in one
 * place: how long it is free, what it costs after, and how to avoid the
 * charge. No React, no DOM, so a node test covers it.
 */

import type { CheckoutPlan } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The longest trial a plan may offer, in days. */
export const MAX_TRIAL_DAYS = 30;

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A trial length as whole days from 0 (no trial) to {@link MAX_TRIAL_DAYS}.
 *
 * @param value - The metadata value, or what the server answered.
 * @returns The trial length in days.
 */
export function trialDaysOf(value: unknown): number {
	const days = typeof value === 'number' ? value : typeof value === 'string' && value.trim() !== '' ? Number(value) : 0;
	if (!Number.isFinite(days)) return 0;
	return Math.min(MAX_TRIAL_DAYS, Math.max(0, Math.floor(days)));
}

/**
 * The trial a plan offers, read from its metadata.
 *
 * @param plan - The plan.
 * @returns The trial length in days; 0 when the plan has no trial.
 */
export function planTrialDays(plan: CheckoutPlan): number {
	return trialDaysOf((plan.metadata as { trialDays?: unknown } | null | undefined)?.trialDays);
}

/**
 * The trial's headline ("14-day free trial").
 *
 * @param days - The trial length in days.
 * @returns The headline.
 */
export function trialHeadline(days: number): string {
	return `${days}-day free trial`;
}

/**
 * What follows the trial: the price, the card, and how to avoid the charge.
 *
 * @param price - The price after the trial, as shown ("$20.00/mo").
 * @returns "then $20.00/mo; card required; cancel before the trial ends to avoid the charge".
 */
export function trialTerms(price: string): string {
	return `then ${price}; card required; cancel before the trial ends to avoid the charge`;
}

/**
 * The price after the trial, with the discount code that applies to it.
 * A code that lasts forever sets the price after the trial; one that ends
 * (once, or for some months) is said to end, since the list price follows.
 *
 * @param list - The list price as shown ("$20/mo").
 * @param discounted - The discounted price as shown ("$10/mo"), or null when no code lowers the price.
 * @param duration - The code's duration: 'forever', 'once' or 'repeating'.
 * @returns "$10/mo", "$10/mo while the discount lasts, then $20/mo", or the list price.
 */
export function postTrialPrice(list: string, discounted: string | null, duration?: string | null): string {
	if (discounted === null) return list;
	return duration === 'forever' ? discounted : `${discounted} while the discount lasts, then ${list}`;
}

/**
 * The whole trial sentence, for the checkout.
 *
 * @param days - The trial length in days.
 * @param price - The price after the trial, as shown.
 * @returns "14-day free trial, then $20.00/mo; card required; cancel before the trial ends to avoid the charge".
 */
export function trialSentence(days: number, price: string): string {
	return `${trialHeadline(days)}, ${trialTerms(price)}`;
}
