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
// DESKTOP TOUR: the stops of the Desktop's first-run guided tour
// =============================================================================
//
// What the shared GuidedTour says about the Desktop: the apps on it, the
// RocketRide and Playground tiles when they are there (or, for a person
// invited into a workspace, their team's apps), the way to add more, and the
// way to make it yours. The host adds stops for its own chrome: its Catalog
// button before "Make it yours", its account button last. No welcome or
// finish card: the tour opens on its first stop.
//
// A stop whose element is missing is passed over by the tour.

import { LayoutGrid, MessageSquare, Palette, PlusCircle, Users } from 'lucide-react';
import { RocketRideMark } from '../../components/RocketRideMark';
import type { IGuidedTourCard, IGuidedTourStop } from '../../components/guided-tour/GuidedTour';
import type { FirstUseMode } from '../../components/workspace/firstUse';
import { START_APPS } from './firstUseApps';
import { EDIT_BUTTON } from './headerStyles';
import { listNames } from './tileFrom';
import type { DesktopApp } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The stop that points at a tile's dots; the view shows them while it does. */
export const TILE_MENU_STOP = 'tile-menu';

/** The stop that puts the Desktop into edit mode while it shows (not for an invited person). */
export const EDIT_STOP = 'edit';

/** Marks the greeting block (set by DesktopView). */
export const HEADER_ATTR = 'data-rr-desktop-header';
/** Marks the "Add apps and agents" tile (set by DesktopView). */
export const ADD_ATTR = 'data-rr-desktop-add';

const ICON = 18;

const BUILDER_ID = 'rocketride.pipeBuilder';
const PLAYGROUND_ID = 'rocketride.playground';

/** Counts said as words, for "We've started you with three: ...". */
const COUNT = ['', 'one', 'two', 'three', 'four', 'five', 'six'];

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
	/** The tiles on the desktop (their names, for the stops' words, and whether there are any). */
	apps: readonly DesktopApp[];
	/** The tile whose dots the tour may point at, or null when the desktop has none. */
	menuAppId: string | null;
	/** True when the desktop ends with the "Add apps and agents" tile. */
	canAdd: boolean;
	/** The user's first name. */
	name?: string;
	/** False when the Desktop has no groups, so no edit mode and no "Make it yours" stop. Default true. */
	edit?: boolean;
	/** The host's own stops, shown last. */
	hostStops: readonly IGuidedTourStop[];
}

/** A whole tour: what GuidedTour is mounted with. */
export interface IDesktopTour {
	stops: IGuidedTourStop[];
	welcome?: IGuidedTourCard;
	finish?: IGuidedTourCard;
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

// =============================================================================
// TOUR
// =============================================================================

/**
 * Builds the desktop's tour.
 *
 * @param input - {@link IDesktopTourInput}.
 * @returns The stops.
 */
export function desktopTour({ mode, invite = false, first = true, admin = false, phone = false, workspace = '', teamTiles = [], apps, canAdd, edit = true, hostStops }: IDesktopTourInput): IDesktopTour {
	const has = (appId: string): boolean => apps.some((a) => a.id === appId);
	const press = phone ? 'tap' : 'press';
	// The host's account stop, and any after it, come last; its others (the Catalog) before "Make it yours"
	const accountAt = hostStops.findIndex((stop) => stop.id === 'account');
	const hostBefore = accountAt < 0 ? hostStops : hostStops.slice(0, accountAt);
	const hostAfter = accountAt < 0 ? [] : hostStops.slice(accountAt);
	// The first stop points at the tiles; an empty Desktop has none, so the header instead
	const deskSelector = apps.length > 0 ? '[data-rr-desktop-tile]' : `[${HEADER_ATTR}]`;

	if (invite) {
		const stops: IGuidedTourStop[] = [
			{
				id: 'desk',
				selector: deskSelector,
				title: 'Your Desktop',
				text: first
					? `${workspace || 'Your workspace'} has been set up for you. Your team\u2019s apps are here and ready, with nothing to connect.`
					: 'Your team\u2019s apps are here, next to anything you\u2019ve added.',
				icon: <LayoutGrid size={ICON} />,
			},
		];
		if (teamTiles.length > 0) {
			stops.push({
				id: 'team',
				selector: teamTiles.map(tileSelector).join(', '),
				title: 'Your team\u2019s apps',
				text: 'Added for your team, so everyone on it has them. You can still move them wherever suits you.',
				icon: <Users size={ICON} />,
			});
		}
		stops.push(...hostBefore);
		if (edit) {
			stops.push({
				id: EDIT_STOP,
				selector: `.${EDIT_BUTTON}`,
				title: 'Make it yours',
				text: `${phone ? 'Tap' : 'Press'} the pencil to move things between groups and pick a wallpaper.`,
				icon: <Palette size={ICON} />,
			});
		}
		stops.push(...hostAfter);
		return { stops };
	}

	// First run names the apps the answer started the desktop with, as their tiles name them
	const starters = mode && first ? apps.filter((a) => START_APPS[mode].includes(a.id) || a.id === PLAYGROUND_ID) : [];
	const names = starters.map((a) => a.name);
	const started = names.length > 1 && COUNT[names.length] ? `${COUNT[names.length]}: ${listNames(names)}` : listNames(names);

	const stops: IGuidedTourStop[] = [
		{
			id: 'desk',
			selector: deskSelector,
			title: 'Your Desktop',
			text: started
				? `This is where your apps live. Only you see these. We\u2019ve started you with ${started}.`
				: mode === 'user'
					? 'This is where your apps live, ready to open whenever you need them.'
					: 'This is where your apps live. Open one, move them around, or add more from the Catalog.',
			icon: <LayoutGrid size={ICON} />,
		},
	];

	const rocketride: IGuidedTourStop = {
		id: `tile:${BUILDER_ID}`,
		selector: tileSelector(BUILDER_ID),
		title: mode && first ? 'This is RocketRide' : 'RocketRide',
		text: 'Where you build, monitor and publish your apps and agents.',
		icon: <RocketRideMark size={ICON} color="var(--rr-text-primary)" />,
	};
	const playground: IGuidedTourStop = {
		id: `tile:${PLAYGROUND_ID}`,
		selector: tileSelector(PLAYGROUND_ID),
		title: mode && first ? 'This is Playground' : 'Playground',
		text:
			mode === 'builder'
				? 'An interface to try out and use agents you build or add from the Catalog, right in your browser.'
				: 'Where you talk to agents. Pick one, ask it something, and see what it does.',
		icon: <MessageSquare size={ICON} />,
	};
	const tiles = mode === 'builder' ? [rocketride, playground] : [playground, rocketride];
	for (const stop of tiles) if (has(stop.id.slice(5))) stops.push(stop);

	if (canAdd) {
		stops.push({
			id: 'add',
			selector: `[${ADD_ATTR}]`,
			title: 'Add apps and agents',
			text: 'Opens the Catalog, where you pick more apps and agents to put on this desktop.',
			icon: <PlusCircle size={ICON} />,
		});
	}
	stops.push(...hostBefore);
	// The Desktop goes into edit mode for this stop (the view turns it on), so the light takes in the groups and the edit bar
	if (edit) {
		stops.push({
			id: EDIT_STOP,
			selector: `[${HEADER_ATTR}], [data-rr-group], [data-rr-well], [data-rr-edit-bar]`,
			title: 'Make it yours',
			text: `Drag a shortcut to move it between groups. Pick a wallpaper and how tiles look below, then ${press} Done.`,
			icon: <Palette size={ICON} />,
		});
	}
	// An admin whose Desktop has a team's apps: how to give an app to a team
	if (admin && teamTiles.length > 0) {
		stops.push({
			id: 'share',
			selector: tileSelector(teamTiles[0]),
			title: 'Share with your team',
			text: 'To give an app to a team, open its menu and choose Share with. It goes on the Desktop of everyone on that team.',
			icon: <Users size={ICON} />,
		});
	}
	stops.push(...hostAfter);
	return { stops };
}
