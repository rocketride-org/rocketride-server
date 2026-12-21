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

test('one price in words', () => {
	assert.equal(priceWords(entry({ appPrices: [month(1200)] })), '$12 a month');
	assert.equal(priceWords(entry({ appPrices: [month(1250)] })), '$12.50 a month');
	assert.equal(priceWords(entry({ appPrices: [{ amountCents: 9900, currency: 'usd', interval: 'year' }] })), '$99 a year');
	assert.equal(priceWords(entry({ appPrices: [{ amountCents: 1200, currency: 'eur', interval: 'month' }] })), '12 EUR a month');
	assert.equal(priceWords(entry({ appPrices: [] })), null);
	assert.equal(priceWords(entry()), null);
});

test('several prices give the lowest, with From', () => {
	assert.equal(priceWords(entry({ appPrices: [month(1900), month(900), month(1500)] })), 'From $9 a month');
});

test('a free entry reads Free', () => {
	assert.deepEqual(priceLine(entry()), ['Free']);
	assert.deepEqual(priceLine(entry({ mode: 'free' }), 'Acme Tools'), ['Free']);
});

test('a paywall entry reads Free, then its paid extras', () => {
	assert.deepEqual(priceLine(entry({ mode: 'paywall', appPrices: [month(900), month(1900)] })), ['Free', 'Paid extras from $9 a month']);
	assert.deepEqual(priceLine(entry({ mode: 'paywall', appPrices: [month(900)] })), ['Free', 'Paid extras from $9 a month']);
	assert.deepEqual(priceLine(entry({ mode: 'paywall' })), ['Free', 'Paid extras']);
});

test('a subscription entry reads by the viewer status', () => {
	assert.deepEqual(priceLine(paid('unsubscribed'), 'Acme Tools'), ['$12 a month', 'Billed to Acme Tools']);
	assert.deepEqual(priceLine(paid('unsubscribed')), ['$12 a month']);
	assert.deepEqual(priceLine(paid('subscribed'), 'Acme Tools'), ['Subscribed', '$12 a month']);
	assert.deepEqual(priceLine(paid('trialing')), ['Trial, then $12 a month']);
	assert.deepEqual(priceLine(paid('past_due')), ['Plan ended', '$12 a month']);
	assert.deepEqual(priceLine(paid('canceled')), ['Plan ended', '$12 a month']);
	assert.deepEqual(priceLine(paid('auth'), 'Acme Tools'), ['$12 a month']);
});

test('a subscription entry that sent no prices reads Paid', () => {
	assert.deepEqual(priceLine(entry({ mode: 'subscription', appStatus: 'unsubscribed' })), ['Paid']);
	assert.deepEqual(priceLine(entry({ mode: 'subscription', appStatus: 'auth' })), ['Paid']);
});

test('Sold by names the publisher of a paid third-party entry only', () => {
	assert.equal(soldByLine(paid('unsubscribed')), 'Sold by RocketRide on behalf of Acme Tools.');
	assert.equal(soldByLine(entry({ mode: 'paywall', publisherName: undefined })), 'Sold by RocketRide on behalf of acme.');
	assert.equal(soldByLine(entry()), null);
	assert.equal(soldByLine(entry({ mode: 'free' })), null);
	assert.equal(soldByLine(entry({ mode: 'subscription', id: 'rocketride.pro', publisher: 'rocketride', publisherName: 'RocketRide' })), null);
});
