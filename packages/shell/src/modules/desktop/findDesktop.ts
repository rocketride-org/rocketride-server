// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FIND ON THE DESKTOP: which tiles a search keeps, and what else matches
// =============================================================================
//
// The Desktop's search field matches app names only: a plain,
// case-insensitive substring of the name, never the description. Every group
// is searched, collapsed or not; a collapsed group with a match is opened for
// the search only (the group itself is never changed, so nothing is saved).
//
// Under the tiles, team and workspace apps that reach the person but sit in
// none of their groups are listed by the same rule, each with the one action
// it allows: Add, or Request permission for a paid app that does not reach
// them yet (the requests rule decides).
//
// Pure: no React, no DOM, no client.

import { HOME_APP_ID } from '../../constants';
import { needsAppRequest } from '../requests/requestRule';

// =============================================================================
// TYPES
// =============================================================================

/** A group as Find reads it; with no stored groups, the whole grid is one group. */
export interface FindGroup {
	id: string;
	collapsed?: boolean;
	appIds: readonly string[];
}

/** What a search keeps on the Desktop. */
export interface FindTilesResult {
	/** Whether a search is on (the text is not blank). */
	active: boolean;
	/** The tiles that stay drawn (every tile while no search is on). */
	visibleIds: ReadonlySet<string>;
	/** The groups with no match (none while no search is on). */
	hiddenGroupIds: ReadonlySet<string>;
	/** Collapsed groups with a match, open for the search only. */
	openGroupIds: ReadonlySet<string>;
	/** The first match, in group order then tile order: what Enter opens. */
	firstId: string | null;
}

/** An app that reaches the person, as the sign-in reply lists it. AppManifestEntry fits it as it is. */
export interface FindEntry {
	id: string;
	name: string;
	moduleId?: string;
	/** The nearest audience it reaches the person through: 'personal' | 'team' | 'org' | 'public'. */
	rung?: string;
	/** Its monetization model: 'free' | 'paywall' | 'subscription'. */
	mode?: string;
	/** This account's relationship to it, as the server stated it. */
	appStatus?: string;
	icon?: string;
	/** The manifest entry's audience flag: false on an app made inside the workspace (its icon is drawn ink). */
	public?: boolean;
	/** The answering team's id, on a team entry. */
	teamId?: string;
}

/** One app in the "Not on your Desktop" list. */
export interface OffDesktopRow {
	entry: FindEntry;
	/** Where it reaches the person from: the workspace or a team. */
	source: 'org' | 'team';
	/** The team's name, on a team row the person knows the team of. */
	teamName?: string;
	/** Its one button: Add to my Desktop, or Request permission. */
	action: 'add' | 'request';
}

// =============================================================================
// THE RULES
// =============================================================================

/**
 * The search text as it is compared: trimmed and lower case.
 *
 * @param query - The text in the field.
 * @returns The text to look for ('' for none).
 */
function needle(query: string): string {
	return query.trim().toLocaleLowerCase();
}

/**
 * Whether an app's name matches the search. Names only.
 *
 * @param name - The app's name.
 * @param query - The text in the field.
 * @returns True when the name holds the text, or the text is blank.
 */
export function matchesName(name: string | undefined, query: string): boolean {
	const q = needle(query);
	if (!q) return true;
	return (name ?? '').toLocaleLowerCase().includes(q);
}

/**
 * What a search keeps on the Desktop, over every group.
 *
 * @param groups - The groups in screen order, each with its tiles in order.
 * @param nameOf - An app's name by id.
 * @param query - The text in the field.
 * @returns The tiles and groups to draw, and the first match.
 */
export function findTiles(groups: readonly FindGroup[], nameOf: (id: string) => string | undefined, query: string): FindTilesResult {
	const active = needle(query) !== '';
	const visibleIds = new Set<string>();
	const hiddenGroupIds = new Set<string>();
	const openGroupIds = new Set<string>();
	let firstId: string | null = null;

	for (const group of groups) {
		let matched = false;
		for (const id of group.appIds) {
			if (active && !matchesName(nameOf(id), query)) continue;
			visibleIds.add(id);
			matched = true;
			if (active && firstId === null) firstId = id;
		}
		if (!active) continue;
		if (!matched) hiddenGroupIds.add(group.id);
		else if (group.collapsed) openGroupIds.add(group.id);
	}

	return { active, visibleIds, hiddenGroupIds, openGroupIds, firstId };
}

/**
 * The team and workspace apps that reach the person, sit in none of their
 * groups, and match the search.
 *
 * @param entries - The apps the sign-in reply lists.
 * @param groups - The person's groups.
 * @param query - The text in the field.
 * @param identity - The sign-in reply, for the Request permission rule.
 * @param teamName - The name of a team by id, or undefined for one the person does not know.
 * @returns One row per app, sorted by name ([] while no search is on).
 */
export function offDesktopRows(
	entries: readonly FindEntry[],
	groups: readonly FindGroup[],
	query: string,
	identity: unknown,
	teamName: (id: string) => string | undefined = () => undefined,
): OffDesktopRow[] {
	if (!needle(query)) return [];

	const placed = new Set<string>();
	for (const group of groups) for (const id of group.appIds) placed.add(id);

	const seen = new Set<string>();
	const rows: OffDesktopRow[] = [];
	for (const entry of entries) {
		if (!entry?.id || seen.has(entry.id)) continue;
		if (entry.rung !== 'team' && entry.rung !== 'org') continue;
		if (entry.id === HOME_APP_ID || placed.has(entry.id) || !matchesName(entry.name, query)) continue;
		seen.add(entry.id);
		const team = entry.rung === 'team' && entry.teamId ? teamName(entry.teamId) : undefined;
		rows.push({ entry, source: entry.rung, ...(team ? { teamName: team } : null), action: needsAppRequest(entry, identity) ? 'request' : 'add' });
	}

	return rows.sort((a, b) => a.entry.name.localeCompare(b.entry.name));
}

/**
 * The line under an off-Desktop app's name: where it reaches the person from.
 *
 * @param row - The row.
 * @param workspaceName - The workspace's name.
 * @returns e.g. "In Team A", "In Acme".
 */
export function sourceLine(row: Pick<OffDesktopRow, 'source' | 'teamName'>, workspaceName: string | undefined): string {
	if (row.source === 'team') return row.teamName ? `In ${row.teamName}` : 'In a team';
	return workspaceName ? `In ${workspaceName}` : 'In your workspace';
}
