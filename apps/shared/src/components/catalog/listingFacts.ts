// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The listing page's words that come from the viewer's Desktop and the
 * entry's own facts: where it sits on the Desktop and who put it there, the
 * facts line, the share link and More from. Pure: no React, no DOM. Every
 * fact read here is already on the catalog entry or the sign-in reply.
 */

import { isPublicListing } from './aboutPublisher';
import { listingKey } from './listingAddress';
import { publisherOf, type ListingEntry } from './listingPublisher';

// =============================================================================
// TYPES
// =============================================================================

/** The parts of the sign-in reply read here. */
interface IIdentityLike {
	desktopLayout?: { groups?: { apps?: { id?: string; by?: string[] }[] }[] } | null;
	organization?: { name?: string; teams?: { id: string; name: string }[] } | null;
}

// =============================================================================
// ON THE DESKTOP
// =============================================================================

/**
 * The marks of an entry's tiles on the viewer's Desktop: `me` for their own
 * add, `team:<id>` for a team, `org` for the workspace.
 *
 * @param id - The entry's id.
 * @param identity - The signed-in viewer.
 * @returns Every mark on every tile of the entry, in layout order.
 */
export function marksOf(id: string, identity: unknown): string[] {
	const groups = (identity as IIdentityLike | null)?.desktopLayout?.groups ?? [];
	const marks: string[] = [];
	for (const g of groups) for (const a of g.apps ?? []) if (a.id === id) marks.push(...(a.by ?? []));
	return marks;
}

/**
 * Who put the entry on the viewer's Desktop: "From Team A", "From Team A and
 * 2 more" (teams first, then the workspace). Never a person.
 *
 * @param id - The entry's id.
 * @param identity - The signed-in viewer.
 * @returns The words, or null when only the viewer added it.
 */
export function fromWords(id: string, identity: unknown): string | null {
	const org = (identity as IIdentityLike | null)?.organization;
	const names: string[] = [];
	const marks = marksOf(id, identity);
	for (const mark of marks) {
		if (mark.indexOf('team:') !== 0) continue;
		const name = org?.teams?.find((t) => t.id === mark.slice(5))?.name;
		if (name && names.indexOf(name) === -1) names.push(name);
	}
	if (marks.indexOf('org') !== -1 && org?.name && names.indexOf(org.name) === -1) names.push(org.name);
	if (names.length === 0) return null;
	return `From ${names[0]}${names.length > 1 ? ` and ${names.length - 1} more` : ''}`;
}

/**
 * Whether the viewer put the entry in one of their own groups (so the page
 * offers Remove); not when only a team or the workspace put it there.
 *
 * @param id - The entry's id.
 * @param identity - The signed-in viewer.
 * @returns True when a tile of the entry carries the viewer's own mark.
 */
export function addedByMe(id: string, identity: unknown): boolean {
	return marksOf(id, identity).indexOf('me') !== -1;
}

// =============================================================================
// FACTS
// =============================================================================

/** Short month names, fixed (a locale's own may write "Sept"). */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * A day with its year, as the facts line writes it ("4 Dec 2026").
 *
 * @param at - Seconds or milliseconds since 1970, or an ISO 8601 time.
 * @returns The words, or null when the time cannot be read.
 */
export function dayYear(at: number | string | undefined | null): string | null {
	if (at === undefined || at === null || at === '') return null;
	const ms = typeof at === 'number' ? (at < 1e12 ? at * 1000 : at) : Date.parse(at);
	const d = new Date(ms);
	if (isNaN(d.getTime())) return null;
	return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

/**
 * The facts line: "Version 3", "Updated 4 Dec 2026", and "Only <workspace>"
 * for a listing kept inside the workspace. Only what the entry carries.
 *
 * @param e - The catalog entry.
 * @param workspaceName - The viewer's workspace.
 * @returns The parts, possibly none.
 */
export function factParts(e: ListingEntry, workspaceName?: string): string[] {
	const parts: string[] = [];
	if (typeof e.registryVersion === 'number' && e.registryVersion > 0) parts.push(`Version ${e.registryVersion}`);
	const updated = dayYear(e.publishedAt);
	if (updated) parts.push(`Updated ${updated}`);
	if (!isPublicListing(e) && e.rung !== 'personal' && workspaceName) parts.push(`Only ${workspaceName}`);
	return parts;
}

// =============================================================================
// SHARE
// =============================================================================

/** Where listings live when the page has no web address of its own. */
const CATALOG_ORIGIN = 'https://cloud.rocketride.ai';

/**
 * What Share copies and then says: the listing's address, and the line that
 * says it was copied (a listing kept inside the workspace says who can open it).
 *
 * @param e - The catalog entry.
 * @param origin - The page's own origin, when it is a web address.
 * @param workspaceName - The viewer's workspace.
 * @returns The address and the line.
 */
export function shareOf(e: ListingEntry, origin: string | undefined, workspaceName?: string): { url: string; said: string } {
	const base = origin && /^https?:\/\//.test(origin) ? origin.replace(/\/+$/, '') : CATALOG_ORIGIN;
	const url = `${base}/catalog?app=${listingKey(e)}`;
	const said = isPublicListing(e) ? `Link copied: ${url.replace(/^https?:\/\//, '')}` : `Link copied. Only people at ${workspaceName || 'your workspace'} can open it.`;
	return { url, said };
}

// =============================================================================
// MORE FROM
// =============================================================================

/** The most entries More from shows. */
export const MORE_FROM_MAX = 4;

/**
 * Other entries from the same publisher (its developer id), up to four, in
 * catalog order; the viewer's own work for their own listing.
 *
 * @param e - The listing's entry.
 * @param entries - The catalog entries.
 * @returns The entries.
 */
export function moreFrom<T extends ListingEntry>(e: ListingEntry, entries: readonly T[]): T[] {
	const mine = e.rung === 'personal';
	const dev = publisherOf(e)?.developerId;
	if (!dev) return [];
	return entries.filter((x) => x.id !== e.id && publisherOf(x)?.developerId === dev && (!mine || x.rung === 'personal')).slice(0, MORE_FROM_MAX);
}
