// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { priceLine, priceWords, soldByLine } from './catalogPrice';
import type { ListingEntry } from './listingPublisher';

/** A month's price in USD. */
const month = (amountCents: number) => ({ amountCents, currency: 'usd', interval: 'month' });

/** An entry with the given fields over a neutral base. */
function entry(fields: Partial<ListingEntry> = {}): ListingEntry {
	return { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', publisher: 'acme', publisherName: 'Acme Tools', ...fields } as ListingEntry;
}

/** A subscription entry at $12 a month, in the given status. */
const paid = (appStatus?: string) => entry({ mode: 'subscription', appStatus, appPrices: [month(1200)] });

test('price in words: the lowest price, its interval and currency', () => {
	assert.equal(priceWords(entry({ appPrices: [month(1250)] })), '$12.50 a month');
	assert.equal(priceWords(entry({ appPrices: [{ amountCents: 9900, currency: 'usd', interval: 'year' }] })), '$99 a year');
	assert.equal(priceWords(entry({ appPrices: [{ amountCents: 1200, currency: 'eur', interval: 'month' }] })), '12 EUR a month');
	assert.equal(priceWords(entry({ appPrices: [{ amountCents: 500, currency: 'usd', interval: 'one_time' }] })), '$5');
	assert.equal(priceWords(entry({ appPrices: [month(1900), month(900), month(1500)] })), 'From $9 a month');
	assert.equal(priceWords(entry()), null);
	// A plan billed per seat says the price of one seat
	assert.equal(priceWords(entry({ appPrices: [{ ...month(6000), seats: 5 }] })), '$12 a seat a month');
});

test('the price line by mode, viewer status and role', () => {
	const trial = entry({ mode: 'subscription', appStatus: 'unsubscribed', appPrices: [{ ...month(6000), seats: 5, trialDays: 14 }] });
	assert.deepEqual(priceLine(entry({ mode: 'free' }), 'Team A'), ['Free']);
	assert.deepEqual(priceLine(entry({ mode: 'paywall', appPrices: [month(900), month(1900)] })), ['Free', 'Paid extras from $9 a month']);
	assert.deepEqual(priceLine(entry({ mode: 'paywall' })), ['Free', 'Paid extras']);
	// The admin's Subscribe button says the price; a member's line says it and who pays
	assert.deepEqual(priceLine(trial, 'Team A', { priceOnButton: true }), ['First 14 days free', 'Billed to Team A']);
	assert.deepEqual(priceLine(trial, 'Team A', { member: true }), ['$12 a seat a month', 'First 14 days free', 'Team A pays for it']);
	assert.deepEqual(priceLine(trial, undefined, { signedOut: true }), ['$12 a seat a month', 'First 14 days free']);
	assert.deepEqual(priceLine(paid('subscribed'), 'Team A'), ['Subscribed · $12 a month']);
	assert.deepEqual(priceLine(paid('subscribed'), 'Team A', { member: true }), ['Team A has this']);
	// A payment being retried keeps the plan open
	assert.deepEqual(priceLine(paid('past_due'), 'Team A'), ['Subscribed · $12 a month']);
	assert.deepEqual(priceLine(paid('trialing')), ['Free trial, then $12 a month']);
	assert.deepEqual(priceLine(paid('canceled')), ['Plan ended · $12 a month']);
	assert.deepEqual(priceLine(entry({ mode: 'subscription', appStatus: 'unsubscribed' })), ['Paid']);
});

test('Sold by names the publisher of a paid third-party entry only', () => {
	assert.equal(soldByLine(paid('unsubscribed')), 'Sold by RocketRide on behalf of Acme Tools.');
	assert.equal(soldByLine(entry({ mode: 'paywall', publisherName: undefined })), 'Sold by RocketRide on behalf of acme.');
	assert.equal(soldByLine(entry({ mode: 'free' })), null);
	assert.equal(soldByLine(entry({ mode: 'subscription', id: 'rocketride.pro', publisher: 'rocketride', publisherName: 'RocketRide' })), null);
});
