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
// out what the Desktop draws from it and the apps the host passes.

import type { DesktopGroup as LayoutGroup, DesktopGroupApp } from 'rocketride';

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
	tooMany: 'A Desktop holds at most 50 groups.',
	editDesktop: 'Edit Desktop',
	doneEditing: 'Done editing',
	saveFailed: "Couldn't save that change. Try again.",
} as const;

/** The longest a group's name may be, in characters (as the server counts them). */
export const NAME_MAX = 40;

/** The most groups a Desktop holds; the server refuses more. */
export const GROUPS_MAX = 50;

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
	const trimmed = Array.from(name.trim()).slice(0, NAME_MAX).join('').trim();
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

		const apps: DesktopGroupApp[] = [];
		for (const app of entry.apps) {
			if (!isObject(app) || typeof app.id !== 'string' || !app.id || appIds.has(app.id)) continue;
			appIds.add(app.id);
			const by = Array.isArray(app.by) && app.by.every((mark) => typeof mark === 'string') ? [...(app.by as string[])] : [];
			apps.push({ id: app.id, by });
		}

		groups.push({
			id: entry.id,
			name: tidyName(entry.name, entry.id === MINE),
			collapsed: typeof entry.collapsed === 'boolean' ? entry.collapsed : false,
			apps,
		});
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

// =============================================================================
// SHOW
// =============================================================================

/**
 * The groups with the host's apps in them, in the document's order.
 *
 * Only ids the host passed are shown: an id it did not pass (an app that no
 * longer reaches the person) stays in the document and is not drawn. An app
 * the host passed that sits in no group goes to the end of My apps, in the
 * host's order, except, when the document says `push`, a team or workspace
 * app: the server places those itself, so one missing from every group was
 * removed by the person and stays off (Find lists it instead).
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
	const pushed = doc.push === true;
	if (mine) for (const app of apps) if (!placed.has(app.id) && !(pushed && placedByServer(app))) mine.apps.push(app);
	return shown;
}

/**
 * The document holding every app it draws: the apps {@link showGroups} adds
 * to the end of My apps without the document holding them are added there
 * (in the host's order, with no marks), so a move among them lands where the
 * tiles show it. Every other entry, drawn or not, keeps its place and marks.
 *
 * @param doc - The tidy document.
 * @param apps - The host's apps, in its order.
 * @returns The document; the same one when it already holds every drawn app.
 */
export function withShownApps(doc: LayoutDoc, apps: readonly { id: string }[]): LayoutDoc {
	const held = new Set(doc.groups.flatMap((group) => group.apps.map((app) => app.id)));
	const extra = (showGroups(doc, apps).find((group) => group.mine)?.apps ?? []).filter((app) => !held.has(app.id));
	if (extra.length === 0) return doc;
	const at = doc.groups.findIndex((group) => group.id === MINE);
	const groups = [...doc.groups];
	groups[at] = { ...groups[at], apps: [...groups[at].apps, ...extra.map((app) => ({ id: app.id, by: [] }))] };
	return { ...doc, groups };
}

/**
 * Runs an edit on {@link withShownApps}'s document. An edit that changes
 * nothing gives back the document it was handed, so nothing is sent.
 *
 * @param doc - The tidy document.
 * @param apps - The host's apps, in its order.
 * @param edit - The edit.
 * @returns What the edit gives.
 */
export function onShownApps<R extends { doc: LayoutDoc } | { error: string }>(doc: LayoutDoc, apps: readonly { id: string }[], edit: (d: LayoutDoc) => R): R {
	const full = withShownApps(doc, apps);
	const result = edit(full);
	return full !== doc && 'doc' in result && result.doc === full ? { ...result, doc } : result;
}

/**
 * Whether the server places this app in the groups itself (a team or
 * workspace app), read structurally from the host's entry.
 *
 * @param app - The host's app.
 * @returns True for a team or workspace app.
 */
function placedByServer(app: { id: string }): boolean {
	const rung = (app as { rung?: unknown }).rung;
	return rung === 'team' || rung === 'org';
}

/**
 * The groups as Day 1 weighs and draws them: a group the person did not make
 * (its id is not one {@link newGroupId} gives) that holds only team or
 * workspace apps is not a group of their own, so its apps join My apps.
 *
 * @param shown - The groups from {@link showGroups}.
 * @returns The groups, My apps first, with such groups folded into it.
 */
export function day1Groups<A extends { id: string }>(shown: readonly ShownGroup<A>[]): ShownGroup<A>[] {
	const carried = (group: ShownGroup<A>): boolean => !group.mine && !group.id.startsWith('g_') && group.apps.length > 0 && group.apps.every(placedByServer);
	const extra = shown.filter(carried).flatMap((group) => group.apps);
	if (extra.length === 0) return [...shown];
	return shown.filter((group) => !carried(group)).map((group) => (group.mine ? { ...group, apps: [...group.apps, ...extra] } : group));
}

/**
 * The groups the Desktop draws: a group with apps; every group while
 * editing; during a drag, every group that does not hold the dragged app.
 * An empty group (My apps included) is otherwise left out. When nothing would
 * be drawn, My apps is, so the Desktop is never blank.
 *
 * @param shown - The groups from {@link showGroups}.
 * @param state - Whether the Desktop is being edited, the app being dragged, and whether My apps holds more than apps (an add tile) and so is always drawn.
 * @returns The groups to draw, in order.
 */
export function drawnGroups<A extends { id: string }>(shown: readonly ShownGroup<A>[], state: { editing: boolean; dragging: string | null; keepMine?: boolean }): ShownGroup<A>[] {
	const { editing, dragging, keepMine = false } = state;
	const drawn = shown.filter((group) => (keepMine && group.mine) || group.apps.length > 0 || editing || (dragging !== null && !group.apps.some((app) => app.id === dragging)));
	return drawn.length > 0 ? drawn : shown.filter((group) => group.mine);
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

// =============================================================================
// EDIT
// =============================================================================
//
// Every edit is pure: it takes the document and gives a new one, or the same
// one when nothing changes (so nothing is sent), or a sentence saying why
// not. None changes an app's marks (`by`), the document's `rev`, or drops an
// entry the Desktop does not show. None takes a person or a permission:
// anyone may arrange their own groups.

/** What an edit gives: the new document (and a sentence to show, for a delete), or why it was refused. */
export type EditResult = { doc: LayoutDoc; text?: string } | { error: string };

/**
 * A new group id: "g_" then ten random base-36 characters.
 *
 * @returns The id.
 */
export function newGroupId(): string {
	return 'g_' + Array.from(crypto.getRandomValues(new Uint8Array(10)), (byte) => (byte % 36).toString(36)).join('');
}

/**
 * Adds a group named "New group" at the end, so never above My apps; with
 * an app, moves that app into it.
 *
 * @param doc - The document.
 * @param id - The new group's id (from {@link newGroupId}).
 * @param appId - An app to move into it, if any.
 * @returns The new document; the same one when the id is taken; an error at {@link GROUPS_MAX}.
 */
export function createGroup(doc: LayoutDoc, id: string, appId?: string): EditResult {
	if (doc.groups.some((group) => group.id === id)) return { doc };
	if (doc.groups.length >= GROUPS_MAX) return { error: COPY.tooMany };
	const made: LayoutDoc = { ...doc, groups: [...doc.groups, { id, name: COPY.newGroup, collapsed: false, apps: [] }] };
	return appId ? moveApp(made, appId, id) : { doc: made };
}

/**
 * Renames a group. My apps can be renamed too; its id never changes.
 *
 * @param doc - The document.
 * @param gid - The group.
 * @param name - The new name, as typed.
 * @returns The new document, or why the name cannot be used.
 */
export function renameGroup(doc: LayoutDoc, gid: string, name: string): EditResult {
	const trimmed = name.trim();
	if (!trimmed) return { error: COPY.nameEmpty };
	if (Array.from(trimmed).length > NAME_MAX) return { error: COPY.nameLong };
	const at = doc.groups.findIndex((group) => group.id === gid);
	if (at < 0 || doc.groups[at].name === trimmed) return { doc };
	const groups = [...doc.groups];
	groups[at] = { ...groups[at], name: trimmed };
	return { doc: { ...doc, groups } };
}

/**
 * Folds a group away or opens it. My apps can be collapsed too.
 *
 * @param doc - The document.
 * @param gid - The group.
 * @param collapsed - True to fold it away.
 * @returns The new document.
 */
export function setCollapsed(doc: LayoutDoc, gid: string, collapsed: boolean): EditResult {
	const at = doc.groups.findIndex((group) => group.id === gid);
	if (at < 0 || doc.groups[at].collapsed === collapsed) return { doc };
	const groups = [...doc.groups];
	groups[at] = { ...groups[at], collapsed };
	return { doc: { ...doc, groups } };
}

/**
 * The drawn group a group would step past when moved up or down, if any.
 * My apps never moves and nothing goes above it.
 *
 * @param doc - The document.
 * @param gid - The group to move.
 * @param dir - -1 for up, 1 for down.
 * @param drawnIds - The groups on screen, so a hidden empty group is stepped over.
 * @returns The id of the group it steps past, or null when it cannot move that way.
 */
function moveTarget(doc: LayoutDoc, gid: string, dir: -1 | 1, drawnIds: readonly string[]): string | null {
	if (gid === MINE) return null;
	const drawn = doc.groups.filter((group) => group.id === gid || drawnIds.includes(group.id)).map((group) => group.id);
	const at = drawn.indexOf(gid);
	const next = drawn[at + dir];
	if (at < 0 || next === undefined || next === MINE) return null;
	return next;
}

/**
 * Moves a group one place up or down among the groups on screen.
 *
 * @param doc - The document.
 * @param gid - The group to move (never My apps).
 * @param dir - -1 for up, 1 for down.
 * @param drawnIds - The groups on screen.
 * @returns The new document; the same one when it cannot move that way.
 */
export function moveGroup(doc: LayoutDoc, gid: string, dir: -1 | 1, drawnIds: readonly string[]): EditResult {
	const past = moveTarget(doc, gid, dir, drawnIds);
	if (past === null) return { doc };
	const moving = doc.groups.find((group) => group.id === gid) as LayoutGroup;
	const groups = doc.groups.filter((group) => group.id !== gid);
	const at = groups.findIndex((group) => group.id === past);
	groups.splice(dir < 0 ? at : at + 1, 0, moving);
	return { doc: { ...doc, groups } };
}

/**
 * Puts a group before another (or last). My apps never moves and nothing goes above it.
 *
 * @param doc - The document.
 * @param gid - The group to move.
 * @param beforeGid - The group it goes before, or null for the end.
 * @returns The new document; the same one when nothing changes.
 */
export function placeGroup(doc: LayoutDoc, gid: string, beforeGid: string | null): EditResult {
	if (gid === MINE || beforeGid === MINE || beforeGid === gid) return { doc };
	const moving = doc.groups.find((group) => group.id === gid);
	if (!moving) return { doc };
	const groups = doc.groups.filter((group) => group.id !== gid);
	const at = beforeGid === null ? -1 : groups.findIndex((group) => group.id === beforeGid);
	groups.splice(at < 0 ? groups.length : at, 0, moving);
	if (groups.every((group, i) => group === doc.groups[i])) return { doc };
	return { doc: { ...doc, groups } };
}

/**
 * Which ways a group can move, for its menu.
 *
 * @param doc - The document.
 * @param gid - The group.
 * @param drawnIds - The groups on screen.
 * @returns Whether it can move up and down.
 */
export function canMoveGroup(doc: LayoutDoc, gid: string, drawnIds: readonly string[]): { up: boolean; down: boolean } {
	return { up: moveTarget(doc, gid, -1, drawnIds) !== null, down: moveTarget(doc, gid, 1, drawnIds) !== null };
}

/**
 * Deletes a group. Its apps go to the end of the first group (My apps),
 * skipping any already there. My apps cannot be deleted.
 *
 * @param doc - The document.
 * @param gid - The group.
 * @returns The new document and the sentence to show, or why not.
 */
export function deleteGroup(doc: LayoutDoc, gid: string): EditResult {
	if (gid === MINE) return { error: COPY.cantDeleteMine };
	const gone = doc.groups.find((group) => group.id === gid);
	if (!gone) return { doc };
	const rest = doc.groups.filter((group) => group.id !== gid);
	const first = rest[0];
	const held = new Set(first.apps.map((app) => app.id));
	rest[0] = { ...first, apps: [...first.apps, ...gone.apps.filter((app) => !held.has(app.id))] };
	const text = gone.apps.length > 0 ? `Deleted ${gone.name}. Its apps are in ${first.name}.` : `Deleted ${gone.name}.`;
	return { doc: { ...doc, groups: rest }, text };
}

// =============================================================================
// MOVE AN APP
// =============================================================================

/**
 * Moves an app to another group (or another place in its own): before
 * `beforeId` there, or at the end (before itself: it stays). Its marks (`by`) go with it. An app the
 * document does not hold yet (a push still on its way) is placed with no
 * marks. The target's collapsed flag never changes.
 *
 * @param doc - The document.
 * @param appId - The app.
 * @param toGid - The group it goes to.
 * @param beforeId - The app it goes before, or null for the end.
 * @returns The new document; the same one when it is already there.
 */
export function moveApp(doc: LayoutDoc, appId: string, toGid: string, beforeId: string | null = null): EditResult {
	const to = doc.groups.findIndex((group) => group.id === toGid);
	// Dropped on itself: it stays where it is
	if (to < 0 || beforeId === appId) return { doc };
	const entry = doc.groups.flatMap((group) => group.apps).find((app) => app.id === appId) ?? { id: appId, by: [] };

	const groups = doc.groups.map((group) => (group.apps.some((app) => app.id === appId) ? { ...group, apps: group.apps.filter((app) => app.id !== appId) } : group));
	const apps = [...groups[to].apps];
	const before = beforeId === null ? -1 : apps.findIndex((app) => app.id === beforeId);
	apps.splice(before < 0 ? apps.length : before, 0, entry);

	// Already there: nothing changes
	const was = doc.groups[to].apps;
	if (was.length === apps.length && was.every((app, i) => app.id === apps[i].id)) return { doc };
	groups[to] = { ...groups[to], apps };
	return { doc: { ...doc, groups } };
}

/** Where a dragged tile is dropped: before a tile (or at the end) of a group, or on the "New group" well. */
export type DropTarget = { gid: string; before: string | null } | { well: true };

/**
 * What a drop does. On a group: the app goes there (a collapsed group stays
 * collapsed). On the well: a new group holding the app, whose name opens
 * for typing.
 *
 * @param doc - The document.
 * @param dragId - The dragged app.
 * @param target - Where it was dropped.
 * @returns The new document, and the new group to rename when one was made.
 */
export function dropResult(doc: LayoutDoc, dragId: string, target: DropTarget): { doc: LayoutDoc; renaming?: string } | { error: string } {
	if ('well' in target) {
		const id = newGroupId();
		const made = createGroup(doc, id, dragId);
		return 'doc' in made ? { doc: made.doc, renaming: id } : made;
	}
	return moveApp(doc, dragId, target.gid, target.before);
}
