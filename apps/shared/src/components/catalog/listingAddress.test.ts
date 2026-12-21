// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { listingHref, listingKey, listingMatches, listingView } from './listingAddress';
import type { ListingEntry } from './listingPublisher';

/** An entry with the given fields over a neutral base. */
function entry(fields: Partial<ListingEntry> = {}): ListingEntry {
	return { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', ...fields } as ListingEntry;
}

test('an entry gives its key and its address', () => {
	assert.equal(listingKey(entry()), 'acme/chat');
	assert.equal(listingHref(entry()), '/catalog?app=acme/chat');
	assert.equal(listingKey(entry({ id: 'acme.notes', publisher: 'zeta' })), 'zeta/notes');
});

test('the key folds case', () => {
	assert.equal(listingKey(entry({ id: 'Acme.Chat_Bot', publisher: 'ACME' })), 'acme/chat_bot');
});

test('an id with no dot is the name whole', () => {
	assert.equal(listingKey(entry({ id: 'chat', publisher: 'acme' })), 'acme/chat');
});

test('unsafe characters are dropped, so the address needs no encoding', () => {
	const e = entry({ id: 'acme.my chat?x=1&y#z/é', publisher: 'ac me' });
	assert.equal(listingKey(e), 'acme/mychatx1yz');
	const href = listingHref(e);
	assert.equal(href, '/catalog?app=acme/mychatx1yz');
	assert.equal(new URLSearchParams(href.split('?')[1]).get('app'), 'acme/mychatx1yz');
	assert.equal(listingKey(entry({ id: 'acme.v1.2-beta' })), 'acme/v1.2-beta');
});

test('listingMatches ignores a trailing slash, spaces and case', () => {
	assert.ok(listingMatches(entry(), 'acme/chat'));
	assert.ok(listingMatches(entry(), ' ACME/Chat/ '));
	assert.ok(!listingMatches(entry(), 'acme/chats'));
	assert.ok(!listingMatches(entry(), 'zeta/chat'));
});

test('a listing address shows the entry, placeholders while loading, the failure, or not found', () => {
	const entries = [entry(), entry({ id: 'zeta.notes', moduleId: 'zeta_notes', name: 'Notes' })];
	assert.deepEqual(listingView('zeta/notes', entries, { loading: false, failed: false }), { kind: 'entry', entry: entries[1] });
	// a later page may still hold it
	assert.deepEqual(listingView('acme/other', entries, { loading: true, failed: false }), { kind: 'loading' });
	// found wins over a page still coming
	assert.equal(listingView('acme/chat', entries, { loading: true, failed: false }).kind, 'entry');
	assert.deepEqual(listingView('acme/other', entries, { loading: false, failed: true }), { kind: 'failed' });
	assert.deepEqual(listingView('acme/other', entries, { loading: false, failed: false }), { kind: 'missing' });
});
