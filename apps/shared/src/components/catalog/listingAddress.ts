// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A listing's address: `/catalog?app=<developer id>/<name>`.
 *
 * A query on the Catalog page, never a path, so a reload and a pasted link
 * boot the Catalog page and open the listing. Pure: no React, no DOM.
 */

import { publisherOf, type ListingEntry } from './listingPublisher';

// =============================================================================
// ADDRESS
// =============================================================================

/**
 * One part of a key: lowercased, with only `[a-z0-9._-]` kept.
 *
 * @param part - The raw part.
 * @returns The safe part.
 */
function safePart(part: string): string {
	return part.toLowerCase().replace(/[^a-z0-9._-]/g, '');
}

/**
 * The key of an entry's listing: its developer id, a slash, then the entry's
 * id after its first dot (the whole id when it has none), lowercased, with
 * only `[a-z0-9._-]` kept in each part.
 *
 * @param e - The catalog entry.
 * @returns The key, for example `acme/chat` for `acme.chat`.
 */
export function listingKey(e: ListingEntry): string {
	const id = e.id ?? '';
	const dot = id.indexOf('.');
	const rest = dot < 0 ? id : id.slice(dot + 1);
	return `${safePart(publisherOf(e)?.developerId ?? '')}/${safePart(rest)}`;
}

/**
 * The address of an entry's listing. Every character of the key, the slash
 * included, is legal in a query, so nothing is encoded.
 *
 * @param e - The catalog entry.
 * @returns The address, for example `/catalog?app=acme/chat`.
 */
export function listingHref(e: ListingEntry): string {
	return `/catalog?app=${listingKey(e)}`;
}

/**
 * Whether an address's `app` value names this entry. Spaces around it, a
 * trailing slash and case are ignored.
 *
 * @param e - The catalog entry.
 * @param key - The `app` value of the address.
 * @returns True when the key is the entry's.
 */
export function listingMatches(e: ListingEntry, key: string): boolean {
	return listingKey(e) === key.trim().toLowerCase().replace(/\/+$/, '');
}

// =============================================================================
// WHAT THE PAGE SHOWS
// =============================================================================

/** What a listing address shows: the entry, placeholder rows, the failure and Retry, or "Not in the Catalog". */
export type ListingView<T> = { kind: 'entry'; entry: T } | { kind: 'loading' } | { kind: 'failed' } | { kind: 'missing' };

/**
 * What a listing address shows, from the catalog read as it stands. An entry
 * that does not exist and one that is not the viewer's to see give the same
 * answer.
 *
 * @param key - The `app` value of the address.
 * @param entries - The catalog entries held.
 * @param read - The read's state: a page still coming, or a failed read.
 * @returns The view.
 */
export function listingView<T extends ListingEntry>(key: string, entries: readonly T[], read: { loading: boolean; failed: boolean }): ListingView<T> {
	const entry = entries.find((e) => listingMatches(e, key));
	if (entry) return { kind: 'entry', entry };
	if (read.loading) return { kind: 'loading' };
	return read.failed ? { kind: 'failed' } : { kind: 'missing' };
}
