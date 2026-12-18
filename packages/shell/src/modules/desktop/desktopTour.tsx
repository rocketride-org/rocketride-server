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
// DESKTOP TOUR — the stops of the desktop's first-run guided tour
// =============================================================================
//
// What the shared GuidedTour says about the desktop: its greeting, its tiles,
// the card a tile opens on hover, and the way to add more. The host appends
// stops for its own chrome (its nav, its account menu).
//
// The stops depend only on the first-use answer, never on which tiles happen
// to be on the page: a stop whose tile is missing is passed over by the tour
// itself, so tiles that arrive a moment after the answer do not reshuffle a
// tour already under way.

import React from 'react';
import { Activity, Check, Home, LayoutGrid, MousePointer2, PlusCircle } from 'lucide-react';
import { RocketRideMark } from '../../components/RocketRideMark';
import type { IGuidedTourCard, IGuidedTourStop } from '../../components/guided-tour/GuidedTour';
import type { FirstUseMode } from '../../components/workspace/firstUse';
import { START_APPS, startAppName } from './firstUseApps';
import type { DesktopApp } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The stop that points at a tile's hover card; the view holds that card open while it shows. */
export const TILE_MENU_STOP = 'tile-menu';

/** Marks the greeting block (set by DesktopView). */
export const HEADER_ATTR = 'data-rr-desktop-header';
/** Marks the "Add apps and agents" tile (set by DesktopView). */
export const ADD_ATTR = 'data-rr-desktop-add';

const ICON = 22;

/** What the tour says about each app a builder's desktop starts with, and the name to use until its tile is on the page. */
const BUILDER_TILES: Record<string, { name: string; text: string; icon: React.ReactNode }> = {
	'rocketride.pipeBuilder': {
		name: startAppName('rocketride.pipeBuilder'),
		text: 'Where you design, run and deploy your agents. Click the tile to open it.',
		icon: <RocketRideMark size={ICON} color="var(--rr-text-primary)" />,
	},
	'rocketride.monitor': {
		name: startAppName('rocketride.monitor'),
		text: 'Your dashboard: connections, tasks and activity as they happen. Click the tile to open it.',
		icon: <Activity size={ICON} />,
	},
};

// =============================================================================
// TYPES
// =============================================================================

/** What {@link desktopTour} is built from. */
export interface IDesktopTourInput {
	/** The first-use answer; undefined on a host that does not ask. */
	mode: FirstUseMode | undefined;
	/** The tiles on the desktop (names only are read, for the stops' headings). */
	apps: readonly DesktopApp[];
	/** The tile whose hover card the tour opens, or null when the desktop has none. */
	menuAppId: string | null;
	/** True when the desktop ends with the "Add apps and agents" tile. */
	canAdd: boolean;
	/** The user's first name, for the welcome card. */
	name?: string;
	/** The host's own stops, shown last. */
	hostStops: readonly IGuidedTourStop[];
}

/** A whole tour: what GuidedTour is mounted with. */
export interface IDesktopTour {
	stops: IGuidedTourStop[];
	welcome: IGuidedTourCard;
	finish: IGuidedTourCard;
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
 * The first tile a desktop's tour opens the hover card of: the first app the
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
 * Builds the desktop's tour.
 *
 * @param input - {@link IDesktopTourInput}.
 * @returns The stops and the two cards.
 */
export function desktopTour({ mode, apps, menuAppId, canAdd, name, hostStops }: IDesktopTourInput): IDesktopTour {
	const nameOf = (appId: string, fallback: string): string => apps.find((a) => a.id === appId)?.name ?? fallback;
	const stops: IGuidedTourStop[] = [
		{
			id: 'header',
			selector: `[${HEADER_ATTR}]`,
			title: 'Your desktop',
			text: 'This is your home page. Everything you can open sits below as a tile.',
			icon: <Home size={ICON} />,
		},
	];

	if (mode === 'builder') {
		// A builder is walked through each tile their desktop starts with.
		for (const appId of START_APPS.builder) {
			const tile = BUILDER_TILES[appId];
			if (tile) stops.push({ id: `tile:${appId}`, selector: tileSelector(appId), title: nameOf(appId, tile.name), text: tile.text, icon: tile.icon });
		}
	} else {
		// Everyone else gets one stop over all the tiles.
		stops.push({
			id: 'tiles',
			selector: '[data-rr-desktop-tile]',
			title: 'Your apps and agents',
			text:
				mode === 'user'
					? 'We put a sample app here to get you started. Each tile is an app or an agent: click one to open it.'
					: 'Each tile is an app or an agent. Click one to open it.',
			icon: <LayoutGrid size={ICON} />,
		});
	}

	if (menuAppId) {
		stops.push({
			id: TILE_MENU_STOP,
			selector: `${tileSelector(menuAppId)} [data-rr-desktop-tile-menu]`,
			title: 'Point at a tile for more',
			text: 'Pointing at a tile shows the version you are running. Remove takes the tile off your desktop.',
			icon: <MousePointer2 size={ICON} />,
		});
	}
	if (canAdd) {
		stops.push({
			id: 'add',
			selector: `[${ADD_ATTR}]`,
			title: 'Add apps and agents',
			text: 'Opens the Catalog, where you pick more apps and agents to put on this desktop.',
			icon: <PlusCircle size={ICON} />,
		});
	}
	stops.push(...hostStops);

	const builderId = START_APPS.builder[0];
	const hasBuilder = mode === 'builder' && !!builderId && apps.some((a) => a.id === builderId);
	return {
		stops,
		welcome: {
			title: name ? `Welcome to RocketRide, ${name}` : 'Welcome to RocketRide',
			text: 'A one-minute look around your desktop, so you know where everything is.',
			icon: <RocketRideMark size={46} />,
			chips: ['Your apps', 'The tile menu', 'Adding more'],
			action: 'Show me around',
			dismiss: 'Skip the tour',
		},
		finish: {
			title: 'You\u2019re all set',
			text: hasBuilder
				? `Open ${nameOf(builderId, startAppName(builderId))} to start your first agent.`
				: canAdd
					? 'Pick any tile to begin. Add more from the Catalog whenever you like.'
					: 'Pick any tile to begin.',
			icon: <Check size={40} color="var(--rr-brand)" />,
			action: 'Get started',
		},
	};
}
