// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { isPublicListing, reportHref, showsReport, supportLinkOf } from './aboutPublisher';
import type { ListingEntry } from './listingPublisher';

/** An entry with the given fields over a neutral base. */
function entry(fields: Partial<ListingEntry> = {}): ListingEntry {
	return { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', publisher: 'acme', publisherName: 'Acme Tools', ...fields } as ListingEntry;
}

test('the support link comes from a Support or Help label', () => {
	assert.deepEqual(supportLinkOf(entry({ links: { Website: 'https://acme.example', Support: 'https://acme.example/help' } })), { href: 'https://acme.example/help', text: 'acme.example/help' });
	assert.deepEqual(supportLinkOf(entry({ links: { HELP: 'mailto:help@acme.example' } })), { href: 'mailto:help@acme.example', text: 'help@acme.example' });
});

test('without a support label, the first mailto: link is the support link', () => {
	assert.deepEqual(supportLinkOf(entry({ links: { Website: 'https://acme.example', Contact: 'mailto:team@acme.example?subject=Hi' } })), {
		href: 'mailto:team@acme.example?subject=Hi',
		text: 'team@acme.example',
	});
});

test("RocketRide's own entries use RocketRide's support page; others with no link have none", () => {
	assert.deepEqual(supportLinkOf(entry({ id: 'rocketride.chat', publisher: 'rocketride' })), { href: 'https://rocketride.ai/support', text: 'rocketride.ai/support' });
	assert.equal(supportLinkOf(entry()), null);
	assert.equal(supportLinkOf(entry({ links: { Website: 'https://acme.example' } })), null);
});

test('only https: and mailto: links are used', () => {
	assert.equal(supportLinkOf(entry({ links: { Support: 'javascript:alert(1)' } })), null);
	assert.equal(supportLinkOf(entry({ links: { Support: 'http://acme.example/help' } })), null);
	assert.equal(supportLinkOf(entry({ links: { Contact: 'data:text/html,x' } })), null);
});

test('the report email names the listing and the publisher', () => {
	const href = reportHref(entry(), 'reports@example.com');
	assert.ok(href.startsWith('mailto:reports@example.com?subject='));
	const query = new URLSearchParams(href.slice(href.indexOf('?') + 1));
	assert.equal(query.get('subject'), 'Report: Chat (acme.chat)');
	assert.equal(
		query.get('body'),
		'Listing: Chat (acme.chat)\nPublisher: Acme Tools (acme)\n\nWhat is wrong:\n\n\nYour name:\n\nI believe this report is accurate and complete.',
	);
	assert.doesNotMatch(href, / /);
});

test('a public listing is the store rung, or a public entry with no rung', () => {
	assert.ok(isPublicListing(entry()));
	assert.ok(isPublicListing(entry({ rung: 'public' })));
	assert.ok(!isPublicListing(entry({ rung: 'team' })));
	assert.ok(!isPublicListing(entry({ public: false })));
});

test('Report this listing shows on a public third-party listing only', () => {
	assert.ok(showsReport(entry(), 'zeta'));
	assert.ok(showsReport(entry()));
	assert.ok(!showsReport(entry({ rung: 'team' }), 'zeta'));
	assert.ok(!showsReport(entry({ rung: 'org' }), 'zeta'));
	assert.ok(!showsReport(entry({ public: false }), 'zeta'));
	assert.ok(!showsReport(entry({ id: 'rocketride.chat', publisher: 'rocketride' }), 'zeta'));
	assert.ok(!showsReport(entry(), 'acme'));
});
