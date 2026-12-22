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
 * One part of a key: its case kept (registry names that differ only in case
 * are distinct entries), with only `[A-Za-z0-9._-]` kept.
 *
 * @param part - The raw part.
 * @returns The safe part.
 */
function safePart(part: string): string {
	return part.replace(/[^A-Za-z0-9._-]/g, '');
}

/**
 * The key of an entry's listing: its developer id, a slash, then the entry's
 * id after its first dot (the whole id when it has none), with only
 * `[A-Za-z0-9._-]` kept in each part.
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
 * An address's `app` value with the spaces around it and a trailing slash dropped.
 *
 * @param key - The `app` value of the address.
 * @returns The bare key.
 */
function bareKey(key: string): string {
	return key.trim().replace(/\/+$/, '');
}

/**
 * Whether an address's `app` value names this entry exactly. Spaces around
 * it and a trailing slash are ignored; case is not.
 *
 * @param e - The catalog entry.
 * @param key - The `app` value of the address.
 * @returns True when the key is the entry's.
 */
export function listingMatches(e: ListingEntry, key: string): boolean {
	return listingKey(e) === bareKey(key);
}

// =============================================================================
// WHAT THE PAGE SHOWS
// =============================================================================

/** What a listing address shows: the entry, placeholder rows, the failure and Retry, or "Not in the Catalog". */
export type ListingView<T> = { kind: 'entry'; entry: T } | { kind: 'loading' } | { kind: 'failed' } | { kind: 'missing' };

/**
 * What a listing address shows, from the catalog read as it stands. The entry
 * whose key is the address exactly wins; with none, one that differs only in
 * case is shown (a link typed by hand). An entry that does not exist and one
 * that is not the viewer's to see give the same answer.
 *
 * @param key - The `app` value of the address.
 * @param entries - The catalog entries held.
 * @param read - The read's state: a page still coming, or a failed read.
 * @returns The view.
 */
export function listingView<T extends ListingEntry>(key: string, entries: readonly T[], read: { loading: boolean; failed: boolean }): ListingView<T> {
	const folded = bareKey(key).toLowerCase();
	const entry = entries.find((e) => listingMatches(e, key)) ?? entries.find((e) => listingKey(e).toLowerCase() === folded);
	if (entry) return { kind: 'entry', entry };
	if (read.loading) return { kind: 'loading' };
	return read.failed ? { kind: 'failed' } : { kind: 'missing' };
}
