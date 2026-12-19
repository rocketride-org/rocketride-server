// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: the listing form helpers.
//
// A form that stays mounted while hidden (the App Builder's Package view and
// its Store side tab) saves only the fields its draft changed, and carries
// those edits onto a fresh read of package.json; an untouched field always
// takes what is on disk.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { applyListing, changedListingFields, projectListing, rebaseListingDraft } from './listing';
import type { ListingField } from './listing';
import type { ListingDraft } from './types';

/** The Package form's fields. */
const PACKAGE: readonly ListingField[] = ['name', 'description', 'typecheck', 'include'];

/** The Store form's fields. */
const STORE: readonly ListingField[] = ['mode', 'plans'];

/**
 * A listing; fields default to a free app with one include path.
 *
 * @param overrides - Fields to set.
 * @returns The listing.
 */
function listing(overrides: Partial<ListingDraft> = {}): ListingDraft {
	return { appId: 'acme.brandy', mode: 'free', name: 'Brandy', description: '', plans: [], icon: '', readme: '', include: ['src'], ...overrides };
}

test('changedListingFields carries only the form fields the draft changed', () => {
	const base = listing();
	assert.deepEqual(changedListingFields(base, base, PACKAGE), {}, 'a clean draft changes nothing');
	const draft = listing({ description: 'New words', mode: 'paywall' });
	assert.deepEqual(changedListingFields(base, draft, PACKAGE), { description: 'New words' }, 'mode is not a Package field');
	assert.deepEqual(changedListingFields(base, draft, STORE), { mode: 'paywall' });
});

test('changedListingFields reads an absent value as its default', () => {
	const base = listing({ typecheck: undefined, include: undefined });
	assert.deepEqual(changedListingFields(base, listing({ typecheck: true, include: [] }), PACKAGE), {}, 'no typecheck flag is true; no include list is []');
	assert.deepEqual(changedListingFields(base, listing({ typecheck: false, include: [] }), PACKAGE), { typecheck: false });
});

test('a description-only save leaves an include list changed on disk after the form loaded', () => {
	const pkg = { name: 'brandy', appManifest: { id: 'acme.brandy', name: 'Brandy', include: ['src'] } as Record<string, unknown> };
	const base = projectListing(pkg);
	const draft = { ...base, description: 'New words' };
	// step: the workspace editor adds an include path while the form holds its draft
	pkg.appManifest.include = ['src', 'assets'];
	applyListing(pkg, changedListingFields(base, draft, PACKAGE));
	assert.deepEqual(pkg.appManifest.include, ['src', 'assets']);
	assert.equal(pkg.appManifest.description, 'New words');
});

test('rebaseListingDraft keeps the changed fields and takes every other one from the fresh read', () => {
	const base = listing();
	const draft = listing({ description: 'New words' });
	const fresh = listing({ name: 'Renamed', include: ['src', 'assets'], icon: 'icon.png' });
	assert.deepEqual(rebaseListingDraft(base, draft, fresh, PACKAGE), listing({ name: 'Renamed', description: 'New words', include: ['src', 'assets'], icon: 'icon.png' }));
});

test('rebaseListingDraft returns the fresh read for a clean draft, before a first load, and for another app', () => {
	const base = listing();
	const fresh = listing({ name: 'Renamed' });
	assert.deepEqual(rebaseListingDraft(base, base, fresh, PACKAGE), fresh, 'a clean draft is the fresh read');
	assert.equal(rebaseListingDraft(null, null, fresh, PACKAGE), fresh, 'no draft yet');
	assert.equal(rebaseListingDraft(base, listing({ description: 'x' }), listing({ appId: 'acme.other' }), PACKAGE).description, '', "another app's read carries no edit");
});
