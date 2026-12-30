// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// DESKTOP TOUR: the stops of the Desktop's guided tour
// =============================================================================
//
// What the mascot guide says about the Desktop, each stop about one real
// thing: the apps on it, the way to the Catalog (the host's own stop), the
// pencil, and the account button (the host's, last). For a person invited
// into a workspace the first stop is their team's apps. Shown again from the
// account menu it is shorter: no account stop, fewer words, nothing about a
// first day.
//
// The words name only the apps that are on the Desktop when they are read.
// A stop whose element is missing is passed over by the guide.

import type { IGuidedTourStop, FirstUseMode } from 'shell';
import type { GuideStop } from '../guide';
import { START_APPS } from './firstUseApps';
import { EDIT_BUTTON } from './headerStyles';
import type { DesktopApp } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The stop that points at a tile's dots; the view shows them while it does. */
export const TILE_MENU_STOP = 'tile-menu';

/** The stop that points at the pencil. */
const EDIT_STOP = 'edit';

/** The first stop: the apps on the Desktop. */
const APPS_STOP = 'apps';

/** Marks the greeting block (set by DesktopView). */
export const HEADER_ATTR = 'data-rr-desktop-header';

/** Marks the box that hugs the greeting and the pencil after it. */
export const GREETING_ATTR = 'data-rr-desktop-greeting';
/** Marks the "Add apps and agents" tile (set by DesktopView). */
export const ADD_ATTR = 'data-rr-desktop-add';

const BUILDER_ID = 'rocketride.pipeBuilder';
const PLAYGROUND_ID = 'rocketride.playground';

/** Taller than this share of the window, the Day 1 block is not one thing to point at: the first tile is. */
const BLOCK_MAX = 0.4;

// =============================================================================
// TYPES
// =============================================================================

/** What {@link desktopTour} is built from. */
export interface IDesktopTourInput {
	/** The first-use answer; undefined on a host that does not ask. */
	mode: FirstUseMode | undefined;
	/** True for a person invited into someone else's workspace: the tour is about what was set up for them. */
	invite?: boolean;
	/** True on the first tour, false when it is shown again. */
	first?: boolean;
	/** True for an admin of the workspace. */
	admin?: boolean;
	/** True on a phone-sized window ("Tap" instead of "Press"). */
	phone?: boolean;
	/** The workspace's name. */
	workspace?: string;
	/** The tiles a team or the workspace put on the Desktop, in Desktop order. */
	teamTiles?: readonly string[];
	/** The tiles on the Desktop now (never one still on its way). */
	apps: readonly DesktopApp[];
	/** The tile whose dots the tour may point at, or null when the desktop has none. */
	menuAppId: string | null;
	/** True when the desktop ends with the "Add apps and agents" tile. */
	canAdd: boolean;
	/** The user's first name. */
	name?: string;
	/** False when the Desktop has no groups, so no edit mode and no pencil stop. Default true. */
	edit?: boolean;
	/** The host's own stops: its Catalog button, and its account button (id 'account'), which comes last. */
	hostStops: readonly IGuidedTourStop[];
	/** Opens RocketRide: offered on the last card of a first tour when its tile is on the Desktop. */
	onOpenBuilder?: () => void;
}

/** A whole tour: what MascotGuide is mounted with. */
export interface IDesktopTour {
	stops: GuideStop[];
	/** Where the mascot rests when the tour ends: the host's account button, when it has a stop for it. */
	dock?: string;
}

/** The part of the first-use record a visit is weighed from. */
export interface IVisitRecord {
	/** True once the workspace file has been read. */
	ready: boolean;
	/** The first-use answer. */
	mode: FirstUseMode | undefined;
	/** True while a key of the record is not set. */
	isFirstUse: (key: string) => boolean;
	/** True when the tour's own flag is there and cleared, which only "Tour" in an account menu writes. */
	asked?: boolean;
}

// =============================================================================
// THE RECORD: a first visit, or the tour shown again
// =============================================================================

/**
 * The record's key for "this Desktop's tour has ended once". It is written
 * once the tour's own flag is set: right after the tour closes, and on load
 * for a record whose tour was seen before the key existed.
 *
 * @param hostAppId - The app hosting the Desktop.
 * @returns The key.
 */
export function tourSeenKey(hostAppId: string): string {
	return `${hostAppId}:replay`;
}

/**
 * Whether this Desktop's tour has ended before, finished or skipped.
 *
 * @param record - The first-use record.
 * @param hostAppId - The app hosting the Desktop.
 * @returns True when it has: the tour is then a replay.
 */
export function tourSeen(record: IVisitRecord, hostAppId: string): boolean {
	return !!record.asked || !record.isFirstUse(tourSeenKey(hostAppId)) || !record.isFirstUse(`${hostAppId}:finished`);
}

/**
 * Whether this is the person's first visit: no answer, and the tour never
 * ended or asked for again. "Tour" in the account menu clears only the
 * tour's own flag, so a record with no answer (an invited person, an account
 * older than the question) is not a first visit again: only the tour replays.
 *
 * @param record - The first-use record.
 * @param hostAppId - The app hosting the Desktop.
 * @returns True on a first visit.
 */
export function firstVisit(record: IVisitRecord, hostAppId: string): boolean {
	if (!record.ready || !hostAppId || record.mode) return false;
	return record.isFirstUse(hostAppId) && !tourSeen(record, hostAppId);
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The tile of one app.
 *
 * @param appId - The app id (an agent's is its address).
 * @returns The CSS selector of that tile.
 */
function tileSelector(appId: string): string {
	return `[data-rr-desktop-tile="${appId.replace(/["\\]/g, '\\$&')}"]`;
}

/**
 * The first tile whose dots a desktop's tour points at: the first app the
 * answer started the desktop with, when it is there, else the first tile.
 *
 * @param mode - The first-use answer.
 * @param apps - The tiles on the desktop.
 * @returns The app id, or null on an empty desktop.
 */
export function tourMenuApp(mode: FirstUseMode | undefined, apps: readonly DesktopApp[]): string | null {
	const preferred = mode ? START_APPS[mode].find((id) => apps.some((a) => a.id === id)) : undefined;
	return preferred ?? apps[0]?.id ?? null;
}

/**
 * What the apps stop points at: on Day 1 the block of tiles, when it is one
 * small thing; else the first of the given tiles; on an empty Desktop the
 * greeting. A phone gets the named tiles together when they are small enough, so the card never covers one.
 *
 * @param ids - The tiles the words are about, first choice first.
 * @param phone - True on a phone-sized window.
 * @returns The element getter.
 */
function appsTarget(ids: readonly string[], phone: boolean): () => Element | null {
	return () => {
		if (typeof document === 'undefined') return null;
		// A tile still inside its reserved slot is not on the Desktop yet
		const landed = (el: Element): boolean => !el.closest('[data-rr-desktop-slot]');
		const named = ids.map((id) => [...document.querySelectorAll(tileSelector(id))].find(landed)).filter((el): el is Element => !!el);
		const tile = named[0] ?? [...document.querySelectorAll('[data-rr-desktop-tile]')].find(landed) ?? null;
		if (!tile) return document.querySelector(`[${HEADER_ATTR}]`);
		const small = (el: Element | null): el is Element => !!el && el.getBoundingClientRect().height <= window.innerHeight * BLOCK_MAX;
		const block = phone ? null : tile.closest('[data-rr-desktop-day1]');
		if (small(block)) return block;
		// The tiles the words name, together: the nearest box that holds them all, when it is small enough
		// for the card to sit clear of it (on a phone the card would otherwise cover the second tile).
		if (named.length > 1) {
			let box: Element | null = tile.parentElement;
			while (box && !named.every((el) => box?.contains(el))) box = box.parentElement;
			if (small(box)) return box;
		}
		return tile;
	};
}

/**
 * The first stop's words on a first tour: the starter apps that are on the
 * Desktop, in start order, and what each is for.
 *
 * @param mode - The first-use answer.
 * @param apps - The tiles on the Desktop.
 * @returns The sentence.
 */
function startWords(mode: FirstUseMode | undefined, apps: readonly DesktopApp[]): string {
	const has = (id: string): boolean => apps.some((a) => a.id === id);
	const start = mode ? START_APPS[mode] : [];
	const builder = start.includes(BUILDER_ID) && has(BUILDER_ID);
	const playground = start.includes(PLAYGROUND_ID) && has(PLAYGROUND_ID);
	if (builder && playground) return 'This is your Desktop. You start with RocketRide, where you build apps and agents, and Playground, where you talk to them.';
	if (builder) return 'This is your Desktop. You start with RocketRide, where you build apps and agents.';
	if (playground) return 'This is your Desktop. You start with Playground, where you talk to agents.';
	if (apps.length === 0) return 'This is your Desktop. Apps and agents you add from the Catalog appear here.';
	return 'This is your Desktop. Your apps live here, and only you see it.';
}

/**
 * A host's stop, as the guide takes it.
 *
 * @param stop - The host's stop.
 * @returns The guide's stop.
 */
function fromHost(stop: IGuidedTourStop): GuideStop {
	return { id: stop.id, target: stop.selector, title: stop.title, body: stop.text };
}

// =============================================================================
// TOUR
// =============================================================================

/**
 * Builds the desktop's tour.
 *
 * @param input - {@link IDesktopTourInput}.
 * @returns The stops, and where the mascot rests afterwards.
 */
export function desktopTour({ mode, invite = false, first = true, admin = false, phone = false, teamTiles = [], apps, edit = true, hostStops, onOpenBuilder }: IDesktopTourInput): IDesktopTour {
	// The host's account stop, and any after it, come last; its others (the Catalog) before the pencil
	const accountAt = hostStops.findIndex((stop) => stop.id === 'account');
	const hostBefore = (accountAt < 0 ? hostStops : hostStops.slice(0, accountAt)).map(fromHost);
	// Shown again, the tour was opened from the account menu: it does not point back at it
	const hostAfter = accountAt < 0 || !first ? [] : hostStops.slice(accountAt).map(fromHost);
	const dock = accountAt < 0 ? undefined : hostStops[accountAt].selector;
	const starters = (mode ? START_APPS[mode] : []).filter((id) => apps.some((a) => a.id === id));
	const press = phone ? 'Tap' : 'Press';
	const stops: GuideStop[] = [];

	// Everything on an invited person's Desktop came from their team: the tour opens on that
	const teamOnly = invite && teamTiles.length > 0 && apps.every((a) => teamTiles.includes(a.id));
	if (!teamOnly) {
		stops.push({
			id: APPS_STOP,
			target: appsTarget(starters, phone),
			title: apps.length > 0 ? 'Your apps' : 'Your Desktop',
			body: !first
				? apps.length > 0
					? 'Open an app from here. Only you see this Desktop.'
					: 'Apps and agents you add from the Catalog appear here.'
				: invite
					? apps.length > 0
						? 'This is your Desktop. Your team\u2019s apps are here, next to anything you add.'
						: 'This is your Desktop. Apps your team adds will appear here.'
					: startWords(mode, apps),
			side: 'bottom',
		});
	}
	if (invite && teamTiles.length > 0) {
		stops.push({
			id: 'team',
			target: appsTarget(teamTiles, phone),
			title: 'Your team\u2019s apps',
			body: first ? 'Added for your team, so everyone on it has them. You can move them wherever suits you.' : 'Added for your team. Open one from here.',
			side: 'bottom',
		});
	}
	stops.push(...hostBefore);
	if (edit) {
		stops.push({
			id: EDIT_STOP,
			// The greeting with its pencil, not the pencil alone: beside so small a button the mascot would
			// stand on the name. Beside this box it stands clear of the words, and the card goes under them.
			target: (): Element | null => {
				if (typeof document === 'undefined') return null;
				const pencil = document.querySelector(`.${EDIT_BUTTON}`);
				return pencil?.closest(`[${GREETING_ATTR}]`) ?? pencil;
			},
			side: 'bottom',
			title: 'Edit your Desktop',
			body: first ? `${press} the pencil to move apps around, group them and pick a wallpaper.` : 'The pencil moves apps, groups them and picks a wallpaper.',
		});
	}
	// An admin whose Desktop has a team's apps: how to give an app to a team
	if (first && !invite && admin && teamTiles.length > 0) {
		stops.push({
			id: 'share',
			target: tileSelector(teamTiles[0]),
			title: 'Share with your team',
			body: 'To give an app to a team, open its menu and choose Share with. It goes on the Desktop of everyone on that team.',
		});
	}
	stops.push(...hostAfter);
	// The last card of a first tour offers the next step
	const last = stops[stops.length - 1];
	if (first && onOpenBuilder && last && apps.some((a) => a.id === BUILDER_ID)) {
		stops[stops.length - 1] = { ...last, action: { label: 'Open RocketRide', run: onOpenBuilder } };
	}
	return { stops, dock };
}
