// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { listingKey, listingMatches, listingView } from './listingAddress';
import type { ListingEntry } from './listingPublisher';

/** An entry with the given fields over a neutral base. */
function entry(fields: Partial<ListingEntry> = {}): ListingEntry {
	return { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', ...fields } as ListingEntry;
}

test('the key is publisher/name, case kept, with unsafe characters dropped', () => {
	const cases: [Partial<ListingEntry>, string][] = [
		[{}, 'acme/chat'],
		[{ id: 'acme.notes', publisher: 'zeta' }, 'zeta/notes'],
		[{ id: 'Acme.Chat_Bot', publisher: 'ACME' }, 'ACME/Chat_Bot'],
		[{ id: 'chat', publisher: 'acme' }, 'acme/chat'],
		[{ id: 'acme.my chat?x=1&y#z/é', publisher: 'ac me' }, 'acme/mychatx1yz'],
		[{ id: 'acme.v1.2-beta' }, 'acme/v1.2-beta'],
	];
	for (const [fields, key] of cases) assert.equal(listingKey(entry(fields)), key);
});

test('listingMatches ignores a trailing slash and spaces, not case', () => {
	assert.ok(listingMatches(entry(), ' acme/chat/ '));
	assert.ok(!listingMatches(entry(), 'ACME/Chat'));
	assert.ok(!listingMatches(entry(), 'acme/chats'));
	assert.ok(!listingMatches(entry(), 'zeta/chat'));
});

test('two names that differ only in case each open their own listing; a mis-cased link finds the one entry', () => {
	const lower = entry();
	const upper = entry({ id: 'acme.Chat', moduleId: 'acme_Chat', name: 'Chat too' });
	const read = { loading: false, failed: false };
	assert.deepEqual(listingView(listingKey(upper), [lower, upper], read), { kind: 'entry', entry: upper });
	assert.deepEqual(listingView(listingKey(lower), [upper, lower], read), { kind: 'entry', entry: lower });
	assert.deepEqual(listingView(' ACME/CHAT/ ', [lower], read), { kind: 'entry', entry: lower });
});

test('a listing address shows the entry, placeholders while loading, the failure, or not found', () => {
	const entries = [entry(), entry({ id: 'zeta.notes', moduleId: 'zeta_notes', name: 'Notes' })];
	assert.deepEqual(listingView('zeta/notes', entries, { loading: false, failed: false }), { kind: 'entry', entry: entries[1] });
	assert.deepEqual(listingView('acme/other', entries, { loading: true, failed: false }), { kind: 'loading' });
	assert.equal(listingView('acme/chat', entries, { loading: true, failed: false }).kind, 'entry');
	assert.deepEqual(listingView('acme/other', entries, { loading: false, failed: true }), { kind: 'failed' });
	assert.deepEqual(listingView('acme/other', entries, { loading: false, failed: false }), { kind: 'missing' });
});
