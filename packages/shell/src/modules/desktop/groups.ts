// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP GROUPS: the person's own groups of apps on the Desktop
// =============================================================================
//
// The Desktop's layout document, as the sign-in reply carries it
// (`desktopLayout`): an ordered list of groups, each an ordered list of app
// ids. The first group, My apps (id "mine"), is built in: always there and
// always first. Groups belong to the person and have nothing to do with
// teams.
//
// This file is pure: no React, no fetch, no state. It reads the stored
// document into a tidy one (never writing anything back on read) and works
// out what the Desktop draws from it and the apps the host passes. The types
// are structural, so the shell reads the field without depending on the
// client's own layout types.

// =============================================================================
// TYPES AND WORDS
// =============================================================================

/** The id of the built-in first group, My apps. */
export const MINE = 'mine';

/** The words the groups show. */
export const COPY = {
	myApps: 'My apps',
	newGroup: 'New group',
	dropHere: 'Drop here',
	dropNew: 'Drop here to make a new group',
	cantDeleteMine: "My apps can't be deleted.",
	nameEmpty: 'Give the group a name.',
	nameLong: 'Use 40 characters or fewer.',
	editDesktop: 'Edit Desktop',
	doneEditing: 'Done editing',
	saveFailed: "Couldn't save that change. Try again.",
} as const;

/** The longest a group's name may be. */
export const NAME_MAX = 40;

/** One app in a group: its id, and who put it there. */
export interface LayoutApp {
	id: string;
	by: string[];
}

/** One group as stored. The order of `apps` is the tile order. */
export interface LayoutGroup {
	id: string;
	name: string;
	collapsed: boolean;
	apps: LayoutApp[];
	x?: number | null;
	y?: number | null;
	width?: number | null;
	height?: number | null;
}

/**
 * The stored layout. The order of `groups` is the order on screen. Top-level
 * fields other than `version`, `rev` and `groups` are kept on read (so other
 * readers can use them) and are never sent back.
 */
export interface LayoutDoc {
	version: 1;
	rev?: number;
	groups: LayoutGroup[];
	[extra: string]: unknown;
}

/** A group as the Desktop draws it: the apps the host passed, in the group's order. */
export interface ShownGroup<A extends { id: string }> {
	id: string;
	name: string;
	collapsed: boolean;
	/** Whether this is My apps. */
	mine: boolean;
	apps: A[];
}

// =============================================================================
// READ
// =============================================================================

/** The optional screen-position keys a group keeps (stored, not drawn). */
const POSITION_KEYS = ['x', 'y', 'width', 'height'] as const;

/**
 * Whether a value is a plain object (not null, not an array).
 *
 * @param value - Anything.
 * @returns True for an object.
 */
function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * A group's name, trimmed and cut to {@link NAME_MAX}; an empty one takes
 * the group's default.
 *
 * @param name - The stored name.
 * @param mine - Whether the group is My apps.
 * @returns The name to use.
 */
function tidyName(name: string, mine: boolean): string {
	const trimmed = name.trim().slice(0, NAME_MAX).trim();
	return trimmed || (mine ? COPY.myApps : COPY.newGroup);
}

/**
 * Reads the stored layout into a tidy document.
 *
 * Gives null unless it is an object with `version` 1 and a `groups` list.
 * Drops groups that are not `{ id, name, apps }`, repeated group ids and
 * repeated app ids across the document (the first wins each time). My apps
 * is always there and always first. Names are trimmed and cut to 40; an app
 * whose `by` is not a list of strings gets `[]`. A group keeps only its known
 * keys. Pure: the stored document is never changed and nothing is written.
 *
 * @param raw - The sign-in reply's `desktopLayout`, as received.
 * @returns The tidy document, or null when there is no usable layout.
 */
export function readLayout(raw: unknown): LayoutDoc | null {
	if (!isObject(raw) || raw.version !== 1 || !Array.isArray(raw.groups)) return null;

	const groupIds = new Set<string>();
	const appIds = new Set<string>();
	const groups: LayoutGroup[] = [];
	for (const entry of raw.groups) {
		if (!isObject(entry) || typeof entry.id !== 'string' || !entry.id || typeof entry.name !== 'string' || !Array.isArray(entry.apps)) continue;
		if (groupIds.has(entry.id)) continue;
		groupIds.add(entry.id);

		const apps: LayoutApp[] = [];
		for (const app of entry.apps) {
			if (!isObject(app) || typeof app.id !== 'string' || !app.id || appIds.has(app.id)) continue;
			appIds.add(app.id);
			const by = Array.isArray(app.by) && app.by.every((mark) => typeof mark === 'string') ? [...(app.by as string[])] : [];
			apps.push({ id: app.id, by });
		}

		const group: LayoutGroup = {
			id: entry.id,
			name: tidyName(entry.name, entry.id === MINE),
			collapsed: typeof entry.collapsed === 'boolean' ? entry.collapsed : false,
			apps,
		};
		for (const key of POSITION_KEYS) {
			const value = entry[key];
			if (value === null || (typeof value === 'number' && Number.isFinite(value))) group[key] = value;
		}
		groups.push(group);
	}

	// My apps first, and never missing
	const mineAt = groups.findIndex((group) => group.id === MINE);
	if (mineAt > 0) groups.unshift(...groups.splice(mineAt, 1));
	else if (mineAt < 0) groups.unshift({ id: MINE, name: COPY.myApps, collapsed: false, apps: [] });

	// Top-level extras are kept for other readers; version, rev and groups are set here
	const doc: LayoutDoc = { ...raw, version: 1, groups };
	if (typeof raw.rev === 'number' && Number.isFinite(raw.rev)) doc.rev = raw.rev;
	else delete doc.rev;
	return doc;
}

/**
 * Whether a document may be written: exactly one My apps, and it first.
 *
 * @param doc - The document.
 * @returns True when it may be sent.
 */
export function isWritable(doc: LayoutDoc): boolean {
	return doc.groups.length > 0 && doc.groups[0].id === MINE && doc.groups.filter((group) => group.id === MINE).length === 1;
}

// =============================================================================
// SHOW
// =============================================================================

/**
 * The groups with the host's apps in them, in the document's order.
 *
 * Only ids the host passed are shown: an id it did not pass (an app that no
 * longer reaches the person) stays in the document and is not drawn. An app
 * the host passed that sits in no group goes to the end of My apps, in the
 * host's order.
 *
 * @param doc - The tidy document.
 * @param apps - The host's apps, in its order.
 * @returns Every group, with its apps.
 */
export function showGroups<A extends { id: string }>(doc: LayoutDoc, apps: readonly A[]): ShownGroup<A>[] {
	const byId = new Map(apps.map((app) => [app.id, app] as const));
	const placed = new Set<string>();
	const shown = doc.groups.map((group) => {
		const own: A[] = [];
		for (const entry of group.apps) {
			const app = byId.get(entry.id);
			if (!app || placed.has(entry.id)) continue;
			placed.add(entry.id);
			own.push(app);
		}
		return { id: group.id, name: group.name, collapsed: group.collapsed, mine: group.id === MINE, apps: own };
	});

	const mine = shown.find((group) => group.mine) ?? shown[0];
	if (mine) for (const app of apps) if (!placed.has(app.id)) mine.apps.push(app);
	return shown;
}

/**
 * The groups the Desktop draws: My apps always; another group when it has
 * apps, while editing, or during a drag of an app it does not hold.
 *
 * @param shown - The groups from {@link showGroups}.
 * @param state - Whether the Desktop is being edited, and the app being dragged.
 * @returns The groups to draw, in order.
 */
export function drawnGroups<A extends { id: string }>(shown: readonly ShownGroup<A>[], state: { editing: boolean; dragging: string | null }): ShownGroup<A>[] {
	const { editing, dragging } = state;
	return shown.filter((group) => group.mine || group.apps.length > 0 || editing || (dragging !== null && !group.apps.some((app) => app.id === dragging)));
}

/**
 * Whether groups show their headings: once more than one is drawn, and
 * always while editing.
 *
 * @param drawnCount - How many groups are drawn.
 * @param editing - Whether the Desktop is being edited.
 * @returns True when headings show.
 */
export function showHeadings(drawnCount: number, editing: boolean): boolean {
	return drawnCount > 1 || editing;
}

/**
 * How many apps a group holds, in words.
 *
 * @param n - The count.
 * @returns "1 app" or "<n> apps".
 */
export function appCount(n: number): string {
	return n === 1 ? '1 app' : `${n} apps`;
}
