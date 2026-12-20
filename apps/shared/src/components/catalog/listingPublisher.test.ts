// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { publisherOf, type ListingEntry } from './listingPublisher';

/** An entry with the given fields over a neutral base. */
function entry(fields: Partial<ListingEntry>): ListingEntry {
	return { id: 'acme.brandy', moduleId: 'acme_brandy', name: 'Brandy', ...fields } as ListingEntry;
}

test('publisherOf gives the public name when the entry carries one', () => {
	assert.deepEqual(publisherOf(entry({ publisher: 'acme', publisherName: 'Acme Tools' })), { name: 'Acme Tools', developerId: 'acme' });
	assert.deepEqual(publisherOf(entry({ publisher: 'acme', publisherName: '  Acme Tools ' })), { name: 'Acme Tools', developerId: 'acme' });
});

test('publisherOf gives the developer id as the name when the public name is absent or blank', () => {
	assert.deepEqual(publisherOf(entry({ publisher: 'zeta' })), { name: 'zeta', developerId: 'zeta' });
	assert.deepEqual(publisherOf(entry({ publisher: 'zeta', publisherName: '   ' })), { name: 'zeta', developerId: 'zeta' });
});

test("publisherOf reads the developer id from the id's namespace when the entry has no publisher", () => {
	assert.deepEqual(publisherOf(entry({ id: 'zeta.notes' })), { name: 'zeta', developerId: 'zeta' });
	assert.deepEqual(publisherOf(entry({ id: 'zeta.notes', publisher: '  ', publisherName: 'Zeta Labs' })), { name: 'Zeta Labs', developerId: 'zeta' });
});

test('publisherOf is null when the entry names no publisher at all', () => {
	assert.equal(publisherOf(entry({ id: '', publisher: '', publisherName: '' })), null);
	assert.equal(publisherOf(entry({ id: '' })), null);
});
