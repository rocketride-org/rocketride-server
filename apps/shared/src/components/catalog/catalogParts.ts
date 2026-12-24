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
import { catalogActionRoute, isOrgAdminOf } from './catalogAction';
import { publisherOf, ROCKETRIDE_DEVELOPER_ID, type ListingEntry } from './listingPublisher';

// =============================================================================
// TYPES
// =============================================================================

/** What the switch shows: everything, apps only or agents only. */
export type Shelf = 'all' | 'apps' | 'agents';

export type PartsEntry = ListingEntry;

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
	/** Everything else the viewer can add, A to Z. */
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
 * An entry's name, for sorting.
 *
 * @param e - The catalog entry.
 * @returns The name, or the id when it has none.
 */
function nameOf(e: PartsEntry): string {
	return e.name || e.id;
}

/**
 * Whether an entry is ready to use: a free app (entries carry no list of
 * what they need, so agents never count).
 *
 * @param e - The catalog entry.
 * @returns True for a free app.
 */
function isReady(e: PartsEntry): boolean {
	return !isAgentEntry(e) && (e.mode ?? 'free') === 'free';
}

/**
 * Entries A to Z by name.
 *
 * @param list - The entries.
 * @returns A sorted copy.
 */
export function byName<T extends PartsEntry>(list: readonly T[]): T[] {
	return [...list].sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
}

/**
 * Entries ready to use first, then A to Z.
 *
 * @param list - The entries.
 * @returns A sorted copy.
 */
export function readyFirst<T extends PartsEntry>(list: readonly T[]): T[] {
	return [...list].sort((a, b) => Number(isReady(b)) - Number(isReady(a)) || nameOf(a).localeCompare(nameOf(b)));
}

/**
 * Sorts the entries on the chosen shelf into the Catalog's parts: Made here
 * (ready first, then A to Z), Start here (free apps whose action is a plain
 * add, RocketRide's first, at most four, none when fewer than two qualify),
 * the rest A to Z, and what is already on the Desktop (ready first, then A
 * to Z; drawn last, folded).
 *
 * @param entries - The catalog entries, in catalog order.
 * @param opts - The shelf, the viewer and the entries added on this visit.
 * @returns The parts; each entry is in exactly one.
 */
export function catalogParts<T extends PartsEntry>(entries: readonly T[], opts: ICatalogPartsOptions): ICatalogParts<T> {
	const admin = isOrgAdminOf(opts.identity);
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
	const ready = readyFirst(others).filter(readyToUse);
	const picked = [...ready.filter(isRocketRide), ...ready.filter((e) => !isRocketRide(e))].slice(0, START_HERE_MAX);
	const start = picked.length >= START_HERE_MIN ? picked : [];
	const inStart = new Set(start.map((e) => e.id));
	const rest = byName(others.filter((e) => !inStart.has(e.id)));

	return { made: readyFirst(made), start, rest, owned: readyFirst(owned) };
}

// =============================================================================
// SEARCH
// =============================================================================

/**
 * Whether an entry matches a search: every word of the query appears in its
 * name, description, publisher name, developer id, tags or kind ("app
 * apps", "agent agents"). Nothing about a person is searched. An empty query
 * matches nothing (the parts show instead).
 *
 * @param e - The catalog entry.
 * @param q - The query as typed.
 * @returns True when every word appears.
 */
export function catalogMatches(e: PartsEntry, q: string): boolean {
	const words = q.toLowerCase().trim().split(/\s+/).filter(Boolean);
	if (words.length === 0) return false;
	const publisher = publisherOf(e);
	const text = [
		e.name,
		e.description,
		e.publisherName,
		publisher?.developerId,
		...(e.tags ?? []),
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
 * list, names that start with the query come first, then ready to use, then
 * A to Z.
 *
 * @param entries - The catalog entries, in catalog order.
 * @param q - The query as typed.
 * @param kept - Entries added from this page: they stay where they were pressed, as in {@link catalogParts}.
 * @returns The matches, split by whether they are on the Desktop.
 */
export function searchResults<T extends PartsEntry>(entries: readonly T[], q: string, kept: ReadonlySet<string> = new Set()): ISearchResults<T> {
	const lead = q.toLowerCase().trim();
	const matches = readyFirst(entries.filter((e) => catalogMatches(e, q)));
	const startsWith = (e: T): boolean => (e.name ?? '').toLowerCase().startsWith(lead);
	const ordered = [...matches.filter(startsWith), ...matches.filter((e) => !startsWith(e))];
	const onDesk = (e: T): boolean => !!e.onDesktop && !kept.has(e.id);
	return { desk: ordered.filter(onDesk), cat: ordered.filter((e) => !onDesk(e)) };
}

// =============================================================================
// ROW WORDS
// =============================================================================

/** The name of the Desktop's first group when the layout gives none. */
export const FIRST_GROUP = 'My apps';

/** The Desktop layout as the sign-in reply carries it (only what the Catalog reads). */
interface ILayoutLike {
	groups?: { id?: string; name?: string; apps?: { id?: string; by?: string[] }[] }[];
}

/** The viewer's workspace as the sign-in reply carries it (only what the Catalog reads). */
interface IIdentityLike {
	desktopLayout?: ILayoutLike | null;
	organization?: { name?: string; teams?: { id: string; name: string }[] } | null;
}

/**
 * The name of the viewer's first Desktop group, where an add lands.
 *
 * @param identity - The signed-in viewer.
 * @returns Its name, or "My apps".
 */
export function firstGroupName(identity: unknown): string {
	const groups = (identity as IIdentityLike | null)?.desktopLayout?.groups;
	const first = Array.isArray(groups) ? groups[0] : undefined;
	return first?.name?.trim() || FIRST_GROUP;
}

/**
 * Joins names as words: "A", "A and B", "A, B and C".
 *
 * @param names - The names.
 * @returns The words.
 */
function andList(names: readonly string[]): string {
	return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : (names[0] ?? '');
}

/**
 * Where a Made here entry lives: the teams (and the workspace) that put it on
 * the viewer's Desktop ("In Team A and Team B"), else the first group when it
 * is there ("In My apps"), else "Public" for a public listing.
 *
 * @param e - The catalog entry.
 * @param identity - The signed-in viewer (its layout, teams and workspace).
 * @returns The words, or '' when there is nothing to say.
 */
export function livesWords(e: PartsEntry, identity: unknown): string {
	const who = identity as IIdentityLike | null;
	const groups = who?.desktopLayout?.groups ?? [];
	const org = who?.organization;
	const names: string[] = [];
	let inFirst = '';
	groups.forEach((g, i) => {
		const tile = (g.apps ?? []).find((a) => a.id === e.id);
		if (!tile) return;
		for (const mark of tile.by ?? []) {
			const name = mark === 'org' ? org?.name : mark.indexOf('team:') === 0 ? org?.teams?.find((t) => t.id === mark.slice(5))?.name : undefined;
			if (name && names.indexOf(name) === -1) names.push(name);
		}
		if (i === 0 && !inFirst) inFirst = g.name?.trim() || FIRST_GROUP;
	});
	if (names.length) return `In ${andList(names)}`;
	if (inFirst) return `In ${inFirst}`;
	return e.public ? 'Public' : '';
}

/**
 * Whose a row is: "You" for the viewer's own publication, "Your workspace" for one shared inside it, else nothing.
 * The publisher is named on the app's own page, at checkout and in consent.
 *
 * @param e - The catalog entry.
 * @returns The words.
 */
export function makerWords(e: PartsEntry): string {
	if (e.rung === 'personal') return 'You';
	return e.rung === 'team' || e.rung === 'org' ? 'Your workspace' : '';
}

/**
 * The plan words on a row's status line: "Plan ended" once a paid plan has
 * lapsed; nothing otherwise (the button already says the price).
 *
 * @param e - The catalog entry.
 * @returns The words, or null.
 */
export function planWords(e: PartsEntry): string | null {
	if (e.mode !== 'subscription') return null;
	if (e.appStatus === 'past_due') return 'Payment past due';
	return e.appStatus === 'canceled' ? 'Plan ended' : null;
}
