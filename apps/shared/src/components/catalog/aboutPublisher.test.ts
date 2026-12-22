// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { reportHref, showsReport, supportLinkOf } from './aboutPublisher';
import type { ListingEntry } from './listingPublisher';

/** An entry with the given fields over a neutral base. */
function entry(fields: Partial<ListingEntry> = {}): ListingEntry {
	return { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', publisher: 'acme', publisherName: 'Acme Tools', ...fields } as ListingEntry;
}

test('the support link is a Support or Help label, else the first mailto:, else RocketRide for its own entries', () => {
	assert.deepEqual(supportLinkOf(entry({ links: { Website: 'https://acme.example', Support: 'https://acme.example/help' } })), { href: 'https://acme.example/help', text: 'acme.example/help' });
	assert.deepEqual(supportLinkOf(entry({ links: { HELP: 'mailto:help@acme.example' } })), { href: 'mailto:help@acme.example', text: 'help@acme.example' });
	assert.deepEqual(supportLinkOf(entry({ links: { Website: 'https://acme.example', Contact: 'mailto:team@acme.example?subject=Hi' } })), { href: 'mailto:team@acme.example?subject=Hi', text: 'team@acme.example' });
	assert.deepEqual(supportLinkOf(entry({ id: 'rocketride.chat', publisher: 'rocketride' })), { href: 'https://rocketride.ai/support', text: 'rocketride.ai/support' });
	assert.equal(supportLinkOf(entry({ links: { Website: 'https://acme.example' } })), null);
});

test('only https: and mailto: links are used', () => {
	for (const bad of ['javascript:alert(1)', 'http://acme.example/help', 'data:text/html,x']) assert.equal(supportLinkOf(entry({ links: { Support: bad } })), null, bad);
});

test('the report email names the listing and the publisher', () => {
	const href = reportHref(entry(), 'reports@example.com');
	assert.ok(href.startsWith('mailto:reports@example.com?subject='));
	const query = new URLSearchParams(href.slice(href.indexOf('?') + 1));
	assert.equal(query.get('subject'), 'Report: Chat (acme.chat)');
	assert.match(query.get('body') ?? '', /^Listing: Chat \(acme\.chat\)\nPublisher: Acme Tools \(acme\)\n/);
});

test('Report this listing shows on a public third-party listing only', () => {
	assert.ok(showsReport(entry(), 'zeta'));
	assert.ok(showsReport(entry({ rung: 'public' })));
	assert.ok(!showsReport(entry({ rung: 'team' }), 'zeta'));
	assert.ok(!showsReport(entry({ public: false }), 'zeta'));
	assert.ok(!showsReport(entry({ id: 'rocketride.chat', publisher: 'rocketride' }), 'zeta'));
	assert.ok(!showsReport(entry(), 'acme'));
});
