// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The parts of the signed-in Catalog page: the switch's shelves, Made here,
 * Start here, the plain list and what is already on the Desktop.
 *
 * Pure: no React, no DOM, so a node test covers it. Every fact read here is
 * already on the catalog entry or the sign-in reply.
 */

import { isAgentEntry } from './agentEntry';
import { catalogActionRoute } from './catalogAction';
import { publisherOf, type ListingEntry } from './listingPublisher';

// =============================================================================
// TYPES
// =============================================================================

/** What the switch shows: everything, apps only or agents only. */
export type Shelf = 'all' | 'apps' | 'agents';

/**
 * A catalog entry as the parts read it: the listing entry plus the rung of
 * the walk that reached the viewer (`personal`, `team`, `org`, `public`).
 */
export type PartsEntry = ListingEntry & {
	/** The rung that reached the viewer; `personal` is the viewer's own publication. */
	rung?: string;
};

/** What {@link catalogParts} sorts by. */
export interface ICatalogPartsOptions {
	/** The shelf the switch shows. */
	shelf: Shelf;
	/** The signed-in viewer (the sign-in reply). */
	identity: unknown;
	/** Ids added on this visit: they stay where they were pressed, now with Open. */
	kept: ReadonlySet<string>;
	/** The viewer's workspace's developer id; absent until the workspace claims one. */
	ownDeveloperId?: string;
}

/** The Catalog's parts; each entry on the shelf is in exactly one. */
export interface ICatalogParts<T> {
	/** Made here: what the viewer's workspace (for an admin) or the viewer published. */
	made: T[];
	/** Start here: a few free apps that are ready to use. */
	start: T[];
	/** Everything else the viewer can add, in catalog order. */
	rest: T[];
	/** Already on the Desktop (and not added on this visit). */
	owned: T[];
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The most tiles Start here shows. */
export const START_HERE_MAX = 4;

/** Fewer qualifying apps than this and Start here is not shown. */
export const START_HERE_MIN = 2;

/** The developer id of RocketRide's own entries, which lead Start here. */
const ROCKETRIDE_DEVELOPER_ID = 'rocketride';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The shelf an entry belongs to. Entries carry no input types, so the shelf
 * is the kind only.
 *
 * @param e - The catalog entry.
 * @returns `'agents'` for an agent, else `'apps'`.
 */
export function shelfOf(e: Pick<PartsEntry, 'kind'>): Exclude<Shelf, 'all'> {
	return isAgentEntry(e) ? 'agents' : 'apps';
}

/**
 * Whether the viewer is an admin of their workspace.
 *
 * @param identity - The sign-in reply; null or undefined while signed out.
 * @returns True when the workspace grants the viewer `org.admin`.
 */
export function isWorkspaceAdmin(identity: unknown): boolean {
	const permissions = (identity as { organization?: { permissions?: unknown } } | null | undefined)?.organization?.permissions;
	return Array.isArray(permissions) && permissions.includes('org.admin');
}

/**
 * Whether an entry belongs in Made here: the viewer's own publication, or,
 * for an admin, anything their workspace published. The maker is never read.
 *
 * @param e - The catalog entry.
 * @param admin - Whether the viewer is a workspace admin.
 * @param ownDeveloperId - The viewer's workspace's developer id, if any.
 * @returns True when the entry is in Made here.
 */
function isMadeHere(e: PartsEntry, admin: boolean, ownDeveloperId: string | undefined): boolean {
	if (e.rung === 'personal') return true;
	return admin && !!ownDeveloperId && publisherOf(e)?.developerId === ownDeveloperId;
}

// =============================================================================
// PARTS
// =============================================================================

/**
 * Sorts the entries on the chosen shelf into the Catalog's parts, in this
 * order: Made here, then what is already on the Desktop, then Start here
 * (free apps whose action is a plain add, RocketRide's first, at most four,
 * none when fewer than two qualify), then the rest in catalog order.
 *
 * @param entries - The catalog entries, in catalog order.
 * @param opts - The shelf, the viewer and the entries added on this visit.
 * @returns The parts; each entry is in exactly one.
 */
export function catalogParts<T extends PartsEntry>(entries: readonly T[], opts: ICatalogPartsOptions): ICatalogParts<T> {
	const admin = isWorkspaceAdmin(opts.identity);
	const made: T[] = [];
	const owned: T[] = [];
	const others: T[] = [];

	for (const e of entries) {
		if (opts.shelf !== 'all' && shelfOf(e) !== opts.shelf) continue;
		if (isMadeHere(e, admin, opts.ownDeveloperId)) made.push(e);
		else if (e.onDesktop && !opts.kept.has(e.id)) owned.push(e);
		else others.push(e);
	}

	// An entry added on this visit is judged as it was before the add, so it keeps its place
	const readyToUse = (e: T): boolean => {
		if (isAgentEntry(e) || (e.mode ?? 'free') !== 'free') return false;
		const before = opts.kept.has(e.id) ? { ...e, onDesktop: false } : e;
		return catalogActionRoute(before, opts.identity) === 'add';
	};
	const isRocketRide = (e: T): boolean => publisherOf(e)?.developerId === ROCKETRIDE_DEVELOPER_ID;
	const ready = others.filter(readyToUse);
	const picked = [...ready.filter(isRocketRide), ...ready.filter((e) => !isRocketRide(e))].slice(0, START_HERE_MAX);
	const start = picked.length >= START_HERE_MIN ? picked : [];
	const inStart = new Set(start.map((e) => e.id));
	const rest = others.filter((e) => !inStart.has(e.id));

	return { made, start, rest, owned };
}

// =============================================================================
// SEARCH
// =============================================================================

/**
 * The words of a query: lowercased, trimmed, split on spaces.
 *
 * @param q - The query as typed.
 * @returns The words; none for an empty query.
 */
function queryWords(q: string): string[] {
	return q.toLowerCase().trim().split(/\s+/).filter(Boolean);
}

/**
 * Whether an entry matches a search: every word of the query appears in its
 * name, description, publisher name, developer id or kind ("app apps",
 * "agent agents"). Nothing about a person is searched. An empty query
 * matches nothing (the parts show instead).
 *
 * @param e - The catalog entry.
 * @param q - The query as typed.
 * @returns True when every word appears.
 */
export function catalogMatches(e: PartsEntry, q: string): boolean {
	const words = queryWords(q);
	if (words.length === 0) return false;
	const publisher = publisherOf(e);
	const text = [
		e.name,
		e.description,
		e.publisherName,
		publisher?.developerId,
		shelfOf(e) === 'agents' ? 'agent agents' : 'app apps',
	]
		.filter(Boolean)
		.join(' ')
		.toLowerCase();
	return words.every((w) => text.includes(w));
}

/** What a search found: on the Desktop, and the rest of the Catalog. */
export interface ISearchResults<T> {
	/** Matches already on the Desktop. */
	desk: T[];
	/** Every other match. */
	cat: T[];
}

/**
 * Every entry that matches a search, whatever the switch shows. In each
 * list, names that start with the query come first, then catalog order.
 *
 * @param entries - The catalog entries, in catalog order.
 * @param q - The query as typed.
 * @returns The matches, split by whether they are on the Desktop.
 */
export function searchResults<T extends PartsEntry>(entries: readonly T[], q: string): ISearchResults<T> {
	const lead = q.toLowerCase().trim();
	const matches = entries.filter((e) => catalogMatches(e, q));
	const startsWith = (e: T): boolean => (e.name ?? '').toLowerCase().startsWith(lead);
	const ordered = [...matches.filter(startsWith), ...matches.filter((e) => !startsWith(e))];
	return { desk: ordered.filter((e) => e.onDesktop), cat: ordered.filter((e) => !e.onDesktop) };
}
