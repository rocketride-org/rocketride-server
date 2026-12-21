// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A listing's price line and its "Sold by" line.
 *
 * The line is a list of parts ("$12 a month", "Billed to Acme Tools"); the
 * panel draws each part so the line wraps between parts, never inside one.
 * Pure: no React, no DOM.
 */

import { publisherOf, ROCKETRIDE_DEVELOPER_ID, type ListingEntry } from './listingPublisher';

// =============================================================================
// PRICE
// =============================================================================

/**
 * One price in words: "$12 a month", "$12.50 a year", "$5" once, "$12 a seat
 * a month" for a plan billed per seat (the amount is the plan's, split over
 * its seats). Cents show only when the amount is not whole. A currency other
 * than USD shows its code ("12 EUR a month").
 *
 * @param price - One of the entry's prices.
 * @returns The price in words.
 */
function onePrice(price: { amountCents: number; currency: string; interval: string; seats?: number }): string {
	const seats = typeof price.seats === 'number' && price.seats > 1 ? Math.floor(price.seats) : 1;
	const cents = Math.round(price.amountCents / seats);
	const amount = cents % 100 === 0 ? String(cents / 100) : (cents / 100).toFixed(2);
	const currency = (price.currency || 'usd').toUpperCase();
	const money = (currency === 'USD' ? `$${amount}` : `${amount} ${currency}`) + (seats > 1 ? ' a seat' : '');
	// A one-time price has no interval to say
	return price.interval && price.interval !== 'one_time' ? `${money} a ${price.interval}` : money;
}

/**
 * The entry's price in words: "$12 a month" for one price, "From $9 a month"
 * (the lowest) for several.
 *
 * @param e - The catalog entry.
 * @returns The words, or null when the entry sent no prices.
 */
export function priceWords(e: ListingEntry): string | null {
	const prices = (e.appPrices ?? []).filter((p) => typeof p.amountCents === 'number');
	if (prices.length === 0) return null;
	const lowest = prices.reduce((low, p) => (p.amountCents < low.amountCents ? p : low));
	return prices.length === 1 ? onePrice(lowest) : `From ${onePrice(lowest)}`;
}

/** Who reads the price line, and what the button beside it already says. */
export interface IPriceLineOptions {
	/** A member of a workspace (not its admin): the workspace pays, and says it has the app. */
	member?: boolean;
	/** Signed out: the price and the trial only. */
	signedOut?: boolean;
	/** The button already says the price (Subscribe · $12 a month): the line leaves it out. */
	priceOnButton?: boolean;
}

/**
 * The free days of the entry's plan, when it has a trial.
 *
 * @param e - The catalog entry.
 * @returns The days, or 0.
 */
export function trialDaysOf(e: ListingEntry): number {
	const days = (e.appPrices ?? []).map((p) => (typeof p.trialDays === 'number' ? Math.floor(p.trialDays) : 0));
	return days.length ? Math.max(...days) : 0;
}

/**
 * The parts of the entry's price line, by its mode, the viewer's status and
 * role: `['Free']`; `['Free', 'Paid extras from $9 a month']`; unsubscribed
 * `['$12 a month', 'First 14 days free', 'Billed to Acme']` (a member:
 * `'Acme pays for it'`); `['Subscribed · $12 a month']` (a member: `['Acme
 * has this']`); `['Free trial, then $12 a month']`; `['Plan ended · $12 a
 * month']`. A plan whose payment is being retried (past due) still reads as
 * subscribed. A paid entry that sent no prices reads "Paid".
 *
 * @param e - The catalog entry.
 * @param workspaceName - The viewer's workspace, which pays for a subscription; absent signed out.
 * @param opts - Who reads it, and whether the button says the price.
 * @returns The parts, in order.
 */
export function priceLine(e: ListingEntry, workspaceName?: string, opts: IPriceLineOptions = {}): string[] {
	const mode = e.mode ?? 'free';
	const words = priceWords(e);
	if (mode === 'paywall') {
		const from = words ? words.replace(/^From /, '') : null;
		return ['Free', from ? `Paid extras from ${from}` : 'Paid extras'];
	}
	if (mode !== 'subscription') return ['Free'];
	const price = words ?? 'Paid';
	const days = trialDaysOf(e);
	const trial = days > 0 ? [`First ${days} days free`] : [];
	if (opts.signedOut) return [price, ...trial];
	const ws = workspaceName || 'Your workspace';
	switch (e.appStatus) {
		case 'subscribed':
		case 'past_due':
			return [opts.member ? `${ws} has this` : `Subscribed · ${price}`];
		case 'trialing':
			return [words ? `Free trial, then ${words}` : 'Free trial'];
		case 'canceled':
			return [`Plan ended · ${price}`];
		case 'unsubscribed':
			return [...(opts.priceOnButton ? [] : [price]), ...trial, ...(workspaceName ? [opts.member ? `${ws} pays for it` : `Billed to ${ws}`] : [])];
		default:
			return [price];
	}
}

/**
 * The "Sold by" line of a paid entry RocketRide sells for another publisher.
 *
 * @param e - The catalog entry.
 * @returns "Sold by RocketRide on behalf of <publisher>.", or null for a free entry or RocketRide's own.
 */
export function soldByLine(e: ListingEntry): string | null {
	if (e.mode !== 'subscription' && e.mode !== 'paywall') return null;
	const publisher = publisherOf(e);
	if (!publisher || publisher.developerId === ROCKETRIDE_DEVELOPER_ID) return null;
	return `Sold by RocketRide on behalf of ${publisher.name}.`;
}
