// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { publisherOf, type ListingEntry } from './listingPublisher';

test('publisherOf: the public name, else the developer id, which falls back to the id namespace', () => {
	const cases: [Partial<ListingEntry>, ReturnType<typeof publisherOf>][] = [
		[{ publisher: 'acme', publisherName: '  Acme Tools ' }, { name: 'Acme Tools', developerId: 'acme' }],
		[{ publisher: 'zeta', publisherName: '   ' }, { name: 'zeta', developerId: 'zeta' }],
		[{ id: 'zeta.notes', publisher: '  ', publisherName: 'Zeta Labs' }, { name: 'Zeta Labs', developerId: 'zeta' }],
		[{ id: '', publisher: '', publisherName: '' }, null],
	];
	for (const [fields, want] of cases) assert.deepEqual(publisherOf({ id: 'acme.brandy', moduleId: 'acme_brandy', name: 'Brandy', ...fields } as ListingEntry), want);
});
